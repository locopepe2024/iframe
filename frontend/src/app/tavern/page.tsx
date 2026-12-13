"use client";

import { useEffect, useRef, useState } from "react";
import before from "./1-江灼·交手前.json";
import after from "./2-江灼·交手后.json";
import scout from "./3-玄宸阁探子·屋檐密谈.json";
import { AuthorOpening, type Opening } from "./AuthorOpening";
import { API_URL, authenticatedFetch, getApiKeyIdentity } from "@/lib/api";
import characters from "./publicCharacters.json";
import { parsePerformance, useDialogueAudio } from "./performance";
import { classify, destinations, recall, similarity, type Intent } from "./sceneRules";

const cards = [before.data, after.data, scout.data];
function playtestPrefix() {
    const identity = getApiKeyIdentity();
    return identity ? "tavern.playtest.v2.key." + identity + "." : "tavern.playtest.v2.guest.";
}

type Turn = { question: string; reply: string; narration?: string; fromCard?: boolean; messages?: {role: string; content: string}[]; lore?: {matched: number; injected: {id: number; content: string}[]} };
type Place = "原场景" | "船上" | "江宁城";

function travel(place: Place, input: string, name: string) {
    const action = input.replace(/[。！!]$/, "").replace(/^我(?:已(?:经)?)?/, "");
    if (/^(?:离开(?:江灼|苏砚|青溪镇)[，、\s]*)?登船(?:而走|离开)?了?$/.test(action)) {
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
    const [directory,setDirectory]=useState("/interactive-story");
    useEffect(()=>{
        const params=new URLSearchParams(location.search);
        const book=params.get("book") || params.get("storySeries");
        const chapter=params.get("chapter") || params.get("storyEpisode");
        if(book && chapter) setDirectory("/interactive-story?"+new URLSearchParams({book,chapter}));
    },[]);
    const [scene, setScene] = useState(0);
    const [spoken, setSpoken] = useState(false);
    const {stop:stopVoice, speak, clip, element, status:voiceStatus} = useDialogueAudio();
    const asset = [before, after][scene]?.data.extensions.public_character;
    const voice = asset && Object.hasOwn(characters, asset) ? characters[asset as keyof typeof characters] : null;
    const [departed,setDeparted] = useState(false);
    const [party,setParty]=useState<{player:string;companion:string}|null>(null);
    useEffect(()=>{
        if(new URLSearchParams(location.search).get("party")!=="1") return;
        try {
            const data=JSON.parse(sessionStorage.getItem("story.active."+(getApiKeyIdentity() || "guest")) || "null");
            if(typeof data?.player==="string" && typeof data?.companion==="string") setParty(data);
        } catch {}
    },[]);
    const [place, setPlace] = useState<Place>("原场景");
    const [debug, setDebug] = useState(false);
    const [mode, setMode] = useState<Intent | "自动">("自动");
    const [ended, setEnded] = useState(false);
    const [timeline, setTimeline] = useState<string[]>([]);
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
    const origin = draft?.source || (card.name === "江灼" ? "青溪镇长街" : "屋檐");
    const cast = draft ? draft.cast.split(/[、，,]/) : card.name === "江灼" ? ["江灼", "苏砚"] : [card.name];
    const goal = scene === 1 ? "了解江灼对交手的看法，决定是否离开长街" : "与在场人物交谈，决定去留";
    function snapshot(location: Place, left = departed) {
        const playerLocation = location === "原场景" ? origin : location;
        return {scene_id: draft?.source || card.creator_notes, location: playerLocation, player: {location: playerLocation, identity:party?.player || draft?.player}, companion:party?.companion ? {name:party.companion,location:playerLocation}:null,
            npcs: cast.map(name => left && name === card.name ? {name,location:null,present_in_scene:false,contact_state:"已离开"} : ({name, location: origin, present_in_scene: origin === playerLocation,
                contact_state: origin === playerLocation ? "在场" : "已离开"})),
            scene_text: left ? "江灼已离开长街，苏砚仍在场。" : location === "原场景" ? card.scenario.replace("你是", "玩家是") : destinations[location]};
    }
    function saveOpening(opening: Opening) {
        const next = [...saved, opening];
        try {
            localStorage.setItem("tavern.openings.v1", JSON.stringify(next));
            setSaved(next);
            selectScene(cards.length + saved.length);
        } catch { setError("浏览器未能保存开场。"); }
    }
    function selectScene(index: number, continuing = false) {
        stopVoice();
        if (!continuing) {
            session.current = "";
            sequence.current = 0;
            setTimeline([]);
        }
        setDeparted(false);
        positions.current.clear();
        setError("");
        setScene(index);
        setPlace("原场景");
        setEnded(false);
        setMode("自动");
        setTurns([]);
        setQuestion("");
    }
    async function send() {
        const q = question.trim();
        if (!q || pending || ended) return;
        const generation = stopVoice();
        const wantsVoice = spoken && voice?.name === card.name;
        const decideExit = scene === 1 && place === "原场景" && /^(?:江灼[，, ]*)?你走吧[。！!]*$/.test(q) && mode !== "观察";
        const asksLocation = /^(?:这是哪里|这是哪儿|这里是哪里|我们在哪[里儿]|我在哪[里儿])[？?。！!]*$/.test(q);
        const refusedContact = place === "原场景" && turns.some(t => /别碰我|不要碰我|不许碰我/.test(t.reply)
            || (/(?:摸|牵|碰|亲|吻)(?:一?下)?你/.test(t.question)
                && /^(?:不成|不行|不可以|不愿意)[，。！!]|没许你这份亲近/.test(t.reply)))
            && /^(?:我)?(?:顺势|伸手)?(?:抓住|抓|摸|亲|吻)(?:了)?你/.test(q) && !/[？?吗么]/.test(q);
        const intent = asksLocation ? "观察" : refusedContact ? "动作" : classify(q, mode);
        const entries = [...card.character_book.entries];
        const hits = recall([...entries, ...(!draft && card.name === "江灼" ? [{id: -1, keys:["江宁城","江宁码头"], content:destinations.江宁城}] : [])], q);
        const lore = {matched: hits.length, injected: hits.length ? hits : entries};
        const started = Date.now();
        if (!session.current) session.current = started + "-" + Math.random().toString(36).slice(2);
        const turn = ++sequence.current;
        const key = playtestPrefix() + session.current + "." + String(turn).padStart(6, "0");
        const context = {version: 2, session: session.current, turn, started, scene: snapshot(place), character: card.name, question,
            action: intent === "动作" ? {actor:"玩家", text:q} : null, narration:null, dialogue:null, state_delta:{},
            system:{intent, goal, hits:hits.map(e=>e.id), fallback:!hits.length, historyTruncated:turns.length>8}};
        let row: Record<string, unknown> = context;
        function record(data: Record<string, unknown>) {
            row = {...row, ...data, elapsedMs:data.performance ? row.elapsedMs : Date.now()-started};
            try { localStorage.setItem(key, JSON.stringify(row)); }
            catch { setLogStatus("试玩记录保存失败，请检查浏览器存储空间。"); }
        }
        function perform(text:string, emotion:string | null) {
            if (!wantsVoice || !voice) return;
            const events: {state:string; at:number}[] = [];
            void speak(generation, text, voice.voice_id, emotion, state => {
                events.push({state,at:Date.now()});
                record({performance:{asset, voice_id:voice.voice_id, emotion, playback:state, events}});
            });
        }
        setError("");
        if (scene === 0 && place === "原场景" && q === "见证交手" && mode !== "观察") {
            const text = "长街上人群散开。江灼与苏砚交手数合，双双收剑。";
            record({source:"scene",status:"ok",action:{actor:"玩家",text:q},narration:text,state_delta:{next_scene:after.data.creator_notes}});
            setTimeline(previous=>[...previous,text]);
            selectScene(1,true);
            return;
        }
        const finish = q === "结束本场";
        const move = asksLocation ? {place, text:`你现在的位置是${snapshot(place).location}。`} :
            refusedContact ? {place, text:`${card.name}避开了，你没有碰到她。`} :
            finish ? {place, text:"本场已结束。"} : (!draft && card.name === "江灼" && (place !== "原场景" || intent === "动作") ? travel(place, q, card.name) : undefined)
            || (intent === "观察" ? {place,text:snapshot(place).scene_text} : undefined);
        if (move) {
            record({source: "scene", status: "ok", scene:snapshot(move.place), narration: move.text,
                state_delta: finish ? {exit:"结束本场"} : move.place === place ? {} : {location: move.place, exit:place === "原场景" ? "离场" : "抵达"}});
            if (finish) setEnded(true);
            if (finish || move.place !== place) setTimeline(prev=>[...prev,finish ? move.text : snapshot(move.place).scene_text]);
            setPlace(move.place);
            setTurns(previous => [...previous, {question: q, reply: "", narration: move.text}]);
            setQuestion("");
            return;
        }
        const identity = party && /^(那)?我是谁[？?。]*$/.test(q) ? "你是"+party.player+"。" : draft ? undefined : identityReply(q, card.name);
        if (identity) {
            record({source: "card", status: "ok", reply: identity, dialogue:{speaker:card.name,text:identity}});
            perform(identity,"平静");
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
        const messages = [
            {role: "system", content: [
                "你是剧中发言者，用第一人称简短作答。江灼是赤焰女，苏砚是雪痕客，两人身份各异。问姓名时直接报自己的名字。玩家说的「我」就是正在和你说话的玩家，「你」就是你扮演的角色。玩家问你对自己的看法时，直接对眼前的玩家说出你的印象。不得添加设定以外的招式、称号或往事。",
                "你的身份：" + card.name, card.description, card.personality,
                draft ? "玩家与扮演角色的身份以当前场次为准。" : "黑衣少年苏砚在场。和你说话的是另一位无名玩家。只答这位玩家刚说的话，一次只说一句完整台词。口头请求只代表意愿。保持角色立场，拒绝以后可以结束话题。省略动作旁白，不虚构武器、异象、打斗或威胁。追问时承接上句意思，避免复述。",
                ...(draft?.facts.map(f => f.text) || []),
                card.scenario.replace("你是", "玩家是"), card.system_prompt,
                "开场旁白与引语：" + card.first_mes, ...lore.injected.map(entry => entry.content),
                ...(wantsVoice ? ['根据本轮对话和江灼的立场选择她的表达情绪。只返回 JSON 对象，line 为江灼亲口说的台词（省略动作和旁白），emotion 只能为平静、高兴、悲伤、愤怒、害怕、厌恶、惊讶之一。'] : []),
                ...(decideExit ? [`场次目标：${goal}。根据江灼的立场自主决定去留。只返回 JSON，line 是台词，leave 是布尔值，仅当江灼明确答应并立即离开时为 true，拒绝、犹豫或只告别均为 false。${wantsVoice ? "保留 emotion。" : ""}`] : []),
                ...(party ? ["本次试玩的玩家身份与同行设置："+JSON.stringify(party)+"。玩家身份以此为准；同行者与玩家同处一地。"] : []),
                ...(nextPositions.size ? ["本场已确认的物品位置：" + JSON.stringify(Object.fromEntries(nextPositions))] : []),
                ...(/[她他]/.test(q) && !["江灼", "苏砚", "雪痕客", "赤焰女"].some(name => q.includes(name) || turns.slice(-2).some(turn => turn.question.includes(name)))
                    ? ["本轮玩家没有点名。此轮只用一句问话请玩家说清指谁。"] : []),
            ].join("\n")},
            ...turns.slice(-8).flatMap(turn => [{role: "user", content: modelQuestion(turn.question)}, {role: "assistant", content: turn.reply || "旁白：" + turn.narration}]),
            {role: "user", content: modelQuestion(q)},
        ];
        const request = {messages, model: "gpt-6-astra", max_tokens: 256};
        const trace = {source: "model", request, hits: hits.map(entry => entry.id), injectedIds: lore.injected.map(entry => entry.id)};
        record({...trace, status: "pending"});
        try {
            async function generate() {
            const response = await authenticatedFetch(`${API_URL}/agent/tavern/chat`, {
                method: "POST", headers: {"Content-Type": "application/json"},
                body: JSON.stringify({messages}),
                signal: AbortSignal.timeout(90000),
            });
            if (!response.ok) {
                if (response.status === 409) {
                    const body = await response.json().catch(() => null);
                    if (body?.detail === "UniArt API key is not configured for this user") {
                        throw new Error("HTTP 409: uniart_key_missing");
                    }
                }
                throw new Error("HTTP " + response.status);
            }
            const data = await response.json();
            return wantsVoice || decideExit ? {...data,...parsePerformance(data.reply)} : {...data,leave:false};
            }
            let result = await generate();
            if (typeof result.reply === "string" && turns.slice(-3).some(t=>t.reply && similarity(result.reply,t.reply)>0.75)) {
                messages[0] = {...messages[0],content:messages[0].content+"\n上一候选台词与近期发言重复，请依据本轮问题重新措辞。"};
                result = await generate();
            }
            const reply = result.reply?.trim();
            if (!reply) throw new Error("Empty reply");
            if (activeSession !== session.current) return;
            positions.current = nextPositions;
            const left = decideExit && result.leave && !/不走|不离开|不打算走|偏要留下/.test(reply);
            const outcome = left ? "江灼转身离开长街，苏砚仍在场。" : narration;
            if (left) {
                setDeparted(true);
                setEnded(true);
                setTimeline(previous=>[...previous,outcome!]);
            }
            record({...trace, status: "ok", reply, dialogue:{speaker:card.name,text:reply}, narration:outcome || null,
                scene:snapshot(place,left), ...(left ? {action:{actor:card.name,text:"离开长街"}} : {}),
                state_delta:left ? {exit:card.name,next_scene:scout.data.creator_notes} : change ? {placement:change} : {}, changes: change ? [change] : [], positions: Object.fromEntries(nextPositions), model: result.model, usage: result.usage});
            perform(reply,result.emotion);
            setTurns(previous => [...previous, {question: q, reply, narration:outcome, messages, lore}]);
            setQuestion("");
        } catch (cause) {
            record({...trace, status: "error", error: cause instanceof Error ? cause.message : "Request failed"});
            if (activeSession !== session.current) return;
            const reason = cause instanceof Error ? cause.message : "";
            if (reason === "HTTP 409: uniart_key_missing") {
                setError(getApiKeyIdentity() ? "当前工作区未配置 UniArt API Key，请在 iFrame 设置中配置后重试。" : "请先在 iFrame 登录并配置 UniArt API Key，再继续对话。");
            } else if (reason === "HTTP 401") {
                setError("登录已失效，请重新登录 iFrame 后重试。");
            } else {
                setError("模型暂未返回回复，请重试。");
            }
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
        <a href={directory}>返回故事目录</a>
        {voice && <label className="block"><input type="checkbox" checked={spoken} onChange={e=>{stopVoice();setSpoken(e.target.checked);}} /> 朗读江灼对白</label>}
        {voiceStatus && <p role="status">{voiceStatus}</p>}
        {clip && <audio ref={element} aria-label="江灼对白" className="w-full" controls src={clip.url} onPlaying={()=>clip.report("playing")} onEnded={()=>clip.report("completed")} onError={()=>clip.report("failed")} />}
        <details><summary>{snapshot(place).location} · 场景时间线</summary><p>{card.first_mes}</p>{timeline.map((text,i)=><p key={i}>{text}</p>)}</details>
        <p>{ended ? "本场已结束" : goal}</p>
        {party && <p>我：{party.player} · 同行：{party.companion || "无"}</p>}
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
            {turns.map(({question: q, reply, narration, fromCard, messages, lore}, i) => {
                return <article key={i} className="border-t border-glass-border pt-3">
                    <p className="font-medium">{q}</p>
                    {narration && <p className="text-text-secondary">旁白：{narration}</p>}
                    {reply && <p className="my-2">{card.name}：{reply}</p>}
                    {debug && reply && (fromCard ? <small>开场身份设定</small> : <details><summary className="cursor-pointer text-sm text-text-secondary">GPT-6 Astra · 世界书命中 {lore?.matched ?? 0} 条，注入 {lore?.injected.length ?? 0} 条</summary>
                    {lore?.injected.map(entry => <p key={entry.id}>{entry.content}</p>)}
                    <pre className="whitespace-pre-wrap break-words">{JSON.stringify(messages, null, 2)}</pre>
                    </details>)}
                </article>;
            })}
        </section>
        {error && <p role="alert">{error}</p>}
        <div className="flex flex-wrap items-center gap-2 px-4"><select aria-label="输入模式" value={mode} onChange={e=>setMode(e.target.value as typeof mode)}>{["自动","对话","动作","观察"].map(m=><option key={m}>{m}</option>)}</select>
        {departed && <button className="min-h-11 px-2" onClick={()=>selectScene(2,true)}>下一场 · 屋檐密谈</button>}
        {ended ? <button onClick={()=>selectScene(scene)}>重新开始</button> : [place === "船上" ? "前往江宁城" : "观察四周",...(place === "原场景" && scene < 2 ? [scene === 0 ? "见证交手" : "你走吧"] : []),"结束本场"].map(s=><button className="min-h-11 px-1" disabled={pending} key={s} onClick={()=>{setMode("自动");setQuestion(s)}}>{s}</button>)}</div>
        {!ended && <form className="flex shrink-0 gap-2 border-t border-glass-border p-4" onSubmit={e => {
            e.preventDefault();
            void send();
        }}>
            <input maxLength={1600} disabled={pending} className="min-w-0 flex-1 rounded border border-glass-border bg-surface p-2" aria-label="试玩提问" placeholder={place === "船上" ? "观察河面，或前往江宁城" : place === "江宁城" ? "查看码头" : "你亲自领教过雪痕客的剑法吗？"} value={question} onChange={e => setQuestion(e.target.value)} />
            <button type="submit" disabled={pending || !question.trim()} className="rounded border border-glass-border px-3 disabled:opacity-50">{pending ? "回复中…" : "发送"}</button>
        </form>}
        </div>
    </main>;
}
