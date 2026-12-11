"use client";

import { useEffect, useRef, useState } from "react";
import before from "./1-江灼·交手前.json";
import after from "./2-江灼·交手后.json";
import scout from "./3-玄宸阁探子·屋檐密谈.json";
import { AuthorOpening, type Opening } from "./AuthorOpening";
import { API_URL, authenticatedFetch, getApiKeyIdentity } from "@/lib/api";

const cards = [before.data, after.data, scout.data];
function playtestPrefix() {
    const identity = getApiKeyIdentity();
    return identity ? "tavern.playtest.v2.key." + identity + "." : "tavern.playtest.v2.guest.";
}

type Turn = { question: string; reply: string; narration?: string; fromCard?: boolean; messages?: {role: string; content: string}[] };
type Place = "原场景" | "船上" | "江宁城";

function travel(place: Place, input: string, name: string) {
    const action = input.replace(/[。！!]$/, "").replace(/^我(?:已(?:经)?)?/, "");
    if (/^(?:离开(?:江灼|苏砚|青溪镇)[，、\s]*)?登船(?:而走|离开)?$/.test(action)) {
        return place === "原场景"
            ? {place: "船上" as const, text: "船已离岸，原先的长街渐渐远去。你可以观察河面，也可以前往江宁城。"}
            : {place, text: "此处无法再次登船。"};
    }
    if (/^(?:来到|前往|抵达|到达|去)江宁城$/.test(action)) {
        if (place === "原场景") return {place, text: "江宁城与此处隔着一段水路。你得先登船。"};
        return {place: "江宁城" as const, text: place === "船上" ? "船靠上江宁城码头，岸边传来脚步声。你已结束青溪镇的这一场。" : "你已经在江宁城码头。"};
    }
    if (place !== "原场景") return {place, text: /^(?:观察|查看|看看)/.test(action)
        ? (place === "船上" ? "船边水声不断，青溪镇已落在身后。" : "眼前是江宁城码头，来船正靠在岸边。")
        : `你在${place}，${name}仍在原场，听不到你说的话。`};
}

function placement(q: string) {
    const match = /^我把(?:手里的|手中的)?([\p{Script=Han}]{1,8}?)(?:放到|放在|移到)(桌上|窗边|柜台上|椅子上)[。！!]?$/u.exec(q);
    return match ? {item: match[1], location: match[2]} : undefined;
}

function modelQuestion(question: string) {
    return question.replace(/怎么杨(?=[？?！!。\s]*$)/g, "怎么样");
}

function identityReply(question: string, name: string) {
    const subject = question.replace(/^那/, "").replace(/[？?。\s]+$/, "").match(/^(你|我|黑衣少年)是谁$/)?.[1];
    if (subject === "你") return name === "江灼" ? "我是江灼，江湖人叫我赤焰女。" : "我是玄宸阁的探子。";
    if (subject === "我") return name === "江灼" ? "你是街边的见证人。你的名字，我还不知道。" : "你是和我一同盯梢的探子。";
    if (subject === "黑衣少年") return "他叫苏砚，江湖人称雪痕客。";
}
export default function TavernPage() {
    const [scene, setScene] = useState(0);
    const [place, setPlace] = useState<Place>("原场景");
    const [debug, setDebug] = useState(false);
    const [question, setQuestion] = useState("");
    const [turns, setTurns] = useState<Turn[]>([]);
    const [pending, setPending] = useState(false);
    const [error, setError] = useState("");
    const [saved, setSaved] = useState<Opening[]>([]);
    const session = useRef("");
    const sequence = useRef(0);
    const positions = useRef(new Map<string, string>());
    const [logStatus, setLogStatus] = useState("");
    function exportLogs() {
        try {
            const prefix = playtestPrefix();
            const keys = Object.keys(localStorage).filter(k => k.startsWith(prefix)).sort();
            if (!keys.length) { setLogStatus("还没有试玩记录。"); return; }
            const url = URL.createObjectURL(new Blob(keys.map(k => localStorage.getItem(k) + "\n"), {type: "application/x-ndjson"}));
            const link = document.createElement("a");
            link.href = url;
            link.download = "tavern-playtest-" + Date.now() + ".jsonl";
            link.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
            setLogStatus("已导出 " + keys.length + " 条记录。");
        } catch { setLogStatus("读取试玩记录失败。"); }
    }
    const draft = saved[scene - cards.length];
    const card = draft ? {...before.data, name: draft.name, description: "", personality: "",
        scenario: "在场人物：" + draft.cast + "。玩家身份：" + draft.player,
        first_mes: draft.greeting, character_book: {...before.data.character_book, entries: []}} : cards[scene];
    function saveOpening(opening: Opening) {
        const next = [...saved, opening];
        try {
            localStorage.setItem("tavern.openings.v1", JSON.stringify(next));
            setSaved(next);
            selectScene(cards.length + saved.length);
        } catch { setError("浏览器未能保存开场。"); }
    }
    function selectScene(index: number) {
        session.current = "";
        sequence.current = 0;
        positions.current.clear();
        setError("");
        setScene(index);
        setPlace("原场景");
        setTurns([]);
        setQuestion("");
    }
    async function send() {
        const q = question.trim();
        if (!q || pending) return;
        const started = Date.now();
        if (!session.current) session.current = started + "-" + Math.random().toString(36).slice(2);
        const turn = ++sequence.current;
        const key = playtestPrefix() + session.current + "." + String(turn).padStart(6, "0");
        const context = {version: 1, session: session.current, turn, started, scene: draft?.source || card.creator_notes, character: card.name, question};
        function record(data: Record<string, unknown>) {
            try { localStorage.setItem(key, JSON.stringify({...context, elapsedMs: Date.now() - started, ...data})); }
            catch { setLogStatus("试玩记录保存失败，请检查浏览器存储空间。"); }
        }
        setError("");
        const move = !draft && card.name === "江灼" ? travel(place, q, card.name) : undefined;
        if (move) {
            record({source: "scene", status: "ok", scene_id: scene, action: q, narration: move.text, dialogue: null,
                state_delta: move.place === place ? {} : {location: move.place, present: false}});
            setPlace(move.place);
            setTurns(previous => [...previous, {question: q, reply: "", narration: move.text}]);
            setQuestion("");
            return;
        }
        const identity = draft ? undefined : identityReply(q, card.name);
        if (identity) {
            record({source: "card", status: "ok", reply: identity});
            setTurns(previous => [...previous, {question: q, reply: identity, fromCard: true}]);
            setQuestion("");
            return;
        }
        setPending(true);
        const activeSession = session.current;
        const nextPositions = new Map(positions.current);
        const action = placement(q);
        const change = action && nextPositions.get(action.item) !== action.location ? action : undefined;
        if (change) nextPositions.set(change.item, change.location);
        const narration = change ? `${change.item}放在了${change.location}。` : undefined;
        const hits = card.character_book.entries.filter(entry => entry.keys.some(key => q.includes(key)));
        const messages = [
            {role: "system", content: [
                "你是剧中发言者，用第一人称简短作答。江灼是赤焰女，苏砚是雪痕客，两人身份各异。问姓名时直接报自己的名字。玩家说的「我」就是正在和你说话的玩家，「你」就是你扮演的角色。玩家问你对自己的看法时，直接对眼前的玩家说出你的印象。不得添加设定以外的招式、称号或往事。",
                "你的身份：" + card.name, card.description, card.personality,
                draft ? "玩家与扮演角色的身份以当前场次为准。" : "黑衣少年苏砚在场。和你说话的是另一位无名玩家。只答这位玩家刚说的话，一次只说一句完整台词。口头请求只代表意愿。保持角色立场，拒绝以后可以结束话题。省略动作旁白，不虚构武器、异象、打斗或威胁。追问时承接上句意思，避免复述。",
                ...(draft?.facts.map(f => f.text) || []),
                card.scenario.replace("你是", "玩家是"), card.system_prompt,
                "开场旁白与引语：" + card.first_mes, ...hits.map(entry => entry.content),
                ...(nextPositions.size ? ["本场已确认的物品位置：" + JSON.stringify(Object.fromEntries(nextPositions))] : []),
                ...(/[她他]/.test(q) && !["江灼", "苏砚", "雪痕客", "赤焰女"].some(name => q.includes(name) || turns.slice(-2).some(turn => turn.question.includes(name)))
                    ? ["本轮玩家没有点名。此轮只用一句问话请玩家说清指谁。"] : []),
            ].join("\n")},
            ...turns.slice(-8).flatMap(turn => [{role: "user", content: modelQuestion(turn.question)}, {role: "assistant", content: turn.reply}]),
            {role: "user", content: modelQuestion(q)},
        ];
        const request = {messages, model: "gpt-6-astra", max_tokens: 256};
        const trace = {source: "model", request, hits: hits.map(entry => entry.id)};
        record({...trace, status: "pending"});
        try {
            const response = await authenticatedFetch(`${API_URL}/agent/tavern/chat`, {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({messages}),
                signal: AbortSignal.timeout(90000),
            });
            if (!response.ok) throw new Error("HTTP " + response.status);
            const result = await response.json();
            const reply = result.reply?.trim();
            if (!reply) throw new Error("Empty reply");
            if (activeSession !== session.current) return;
            positions.current = nextPositions;
            record({...trace, status: "ok", reply, narration, changes: change ? [change] : [], positions: Object.fromEntries(nextPositions), model: result.model, usage: result.usage});
            setTurns(previous => [...previous, {question: q, reply, narration, messages}]);
            setQuestion("");
        } catch (cause) {
            record({...trace, status: "error", error: cause instanceof Error ? cause.message : "Request failed"});
            setError("模型暂未返回回复，请重试。");
        } finally {
            setPending(false);
        }
    }
    useEffect(() => {
        try {
            const data = JSON.parse(localStorage.getItem("tavern.openings.v1") || "[]");
            if (Array.isArray(data)) setSaved(data.filter(d => d && typeof d.name === "string" && typeof d.source === "string" && typeof d.greeting === "string" && Array.isArray(d.facts)));
        } catch { setError("无法读取已保存的开场。"); }
        const chooseOpening = () => selectScene(window.location.hash === "#scout" ? 2 : window.location.hash === "#after" ? 1 : 0);
        chooseOpening();
        window.addEventListener("hashchange", chooseOpening);
        return () => window.removeEventListener("hashchange", chooseOpening);
    }, []);
    const transcript = useRef<HTMLElement>(null);
    useEffect(() => {
        const pane = transcript.current;
        if (pane) pane.scrollTop = pane.scrollHeight;
    }, [turns.length]);
    return <main className="mx-auto flex h-[100dvh] max-w-6xl flex-col overflow-hidden md:flex-row">
        <aside className="max-h-[35dvh] shrink-0 space-y-3 overflow-y-auto border-b border-glass-border p-4 md:max-h-full md:w-72 md:border-b-0 md:border-r">
        <h1 className="text-2xl font-semibold">武林传 · 青溪镇酒馆</h1>
        <label><input type="checkbox" checked={debug} onChange={e => setDebug(e.target.checked)} /> 开发者模式</label>
        <p className="text-sm">试玩对话和模型调试记录保存在此浏览器。<button type="button" onClick={exportLogs}>导出试玩记录</button></p>
        {logStatus && <p role="status">{logStatus}</p>}
        <fieldset disabled={pending}><AuthorOpening onSave={saveOpening} /></fieldset>
        <label className="flex items-center gap-3">试玩开场
            <select className="rounded border border-glass-border bg-surface p-2" disabled={pending} value={scene} onChange={e => selectScene(Number(e.target.value))}>
                {cards.map((c, i) => <option key={i} value={i}>{c.creator_notes}</option>)}
                {saved.map((d,i) => <option key={cards.length+i} value={cards.length+i}>{d.source} · {d.name}</option>)}
            </select>
        </label>
        </aside>
        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <section ref={transcript} aria-label="对话记录" tabIndex={0} aria-live="polite" className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain break-words p-4 md:p-6">
            <p>{card.first_mes}</p>
            {turns.map(({question: q, reply, narration, fromCard, messages}, i) => {
                const hits = card.character_book.entries.filter(entry => entry.keys.some(key => q.includes(key)));
                return <article key={i} className="border-t border-glass-border pt-3">
                    <p className="font-medium">{q}</p>
                    {narration && <p className="text-text-secondary">旁白：{narration}</p>}
                    {reply && <p className="my-2">{card.name}：{reply}</p>}
                    {debug && reply && (fromCard ? <small>开场身份设定</small> : <details><summary className="cursor-pointer text-sm text-text-secondary">GPT-6 Astra · 世界书匹配 {hits.length} 条</summary>
                    {hits.map(entry => <p key={entry.id}>{entry.content}</p>)}
                    <pre className="whitespace-pre-wrap break-words">{JSON.stringify(messages, null, 2)}</pre>
                    </details>)}
                </article>;
            })}
        </section>
        {error && <p role="alert">{error}</p>}
        <form className="flex shrink-0 gap-2 border-t border-glass-border p-4" onSubmit={e => {
            e.preventDefault();
            void send();
        }}>
            <input maxLength={1600} disabled={pending} className="min-w-0 flex-1 rounded border border-glass-border bg-surface p-2" aria-label="试玩提问" placeholder={place === "船上" ? "观察河面，或前往江宁城" : place === "江宁城" ? "查看码头" : "你亲自领教过雪痕客的剑法吗？"} value={question} onChange={e => setQuestion(e.target.value)} />
            <button type="submit" disabled={pending || !question.trim()} className="rounded border border-glass-border px-3 disabled:opacity-50">{pending ? "回复中…" : "发送"}</button>
        </form>
        </div>
    </main>;
}
