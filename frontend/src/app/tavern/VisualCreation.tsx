import { MediaComposer } from "./MediaComposer";
import { useRef, useState, useImperativeHandle, type Ref } from "react";
import { Camera, Film, Pencil, Copy, Image as ImageIcon, Images, X } from "lucide-react";

type Source = { question: string; narration?: string; reply: string; emotion?: string; feeling?: string; exploration?: {location: string} };
const modes = ["场景图", "镜头图", "自由生图", "视频"] as const;
type Mode = typeof modes[number];
const icons = [ImageIcon, Camera, Pencil, Film];

export function visualSources(turns: Source[], name: string) {
    let location = "";
    return turns.flatMap((turn, index) => {
        if (turn.exploration?.location) location = turn.exploration.location;
        const expression = [turn.emotion, turn.feeling].filter(Boolean).join("、");
        return [
            {speaker: "玩家", text: turn.question, expression: ""},
            {speaker: "旁白", text: turn.narration || "", expression: ""},
            {speaker: name, text: turn.reply, expression},
        ].map((part, position) => ({...part, location, index, id: index + ":" + position})).filter(part => part.text.trim());
    });
}

type Part = ReturnType<typeof visualSources>[number];
export function visualDraft(mode: Mode, parts: Part[], cast: string[]) {
    const location = parts.find(part => part.location)?.location || "";
    const visible = cast.length ? "仅出镜：" + cast.join("、") : "无人空景";
    const heading = [location, visible, "保持场景布局、道具位置与光线连续"].filter(Boolean).join(" · ");
    const lines = parts.map(part => {
        if (part.speaker === "旁白") return "场面依据：" + part.text;
        if (!cast.includes(part.speaker)) return "画外音（不入画）：" + part.speaker + "：" + part.text;
        return [part.speaker, part.expression, "对白：" + part.text].filter(Boolean).join(" · ");
    });
    if (mode === "自由生图") return "";
    if (mode === "视频") return [heading, "保持人物与环境连续，按下列动作顺序表现，镜头平稳跟随", ...lines].join("\n");
    return [heading, mode === "场景图" ? "环境全景，提取空间、陈设与光线" : "单一瞬间，突出主体与动作，台词不入画", ...lines].join("\n");
}

export type VisualHandle = {video: (index: number, path: string) => void};
export function VisualCreation({turns, name, disabled, onResult, controls}: {turns: Source[]; name: string; disabled: boolean; controls: Ref<VisualHandle>; onResult: (index: number, id: string) => void}) {
    const [firstFrame, setFirstFrame] = useState("");
    useImperativeHandle(controls, () => ({video(index, path) {
        const sources = visualSources(turns, name);
        setParts(sources); setSnapshot(turns); setMode("视频"); setFirstFrame(path);
        setSelected(sources.filter(part => part.index === index && part.speaker !== "玩家").map(part => part.id));
        setCast([name]); dialog.current?.showModal();
    }}));
    const dialog = useRef<HTMLDialogElement>(null);
    const [mode, setMode] = useState<Mode>("镜头图");
    const [parts, setParts] = useState<Part[]>([]);
    const [snapshot, setSnapshot] = useState<Source[]>([]);
    const [selected, setSelected] = useState<string[]>([]);
    const [cast, setCast] = useState<string[]>([]);
    const [drafts, setDrafts] = useState<Record<string, string>>({});
    const [feedback, setFeedback] = useState("");
    const chosen = parts.filter(part => selected.includes(part.id));
    const multiple = new Set(chosen.map(part => part.location).filter(Boolean)).size > 1;
    const key = JSON.stringify([mode, chosen, cast, firstFrame]);
    const text = drafts[key] ?? visualDraft(mode, chosen, cast);
    const toggle = (values: string[], value: string) => values.includes(value) ? values.filter(item => item !== value) : [...values, value];
    function open() {
        const sources = visualSources(turns, name);
        if (turns !== snapshot) {
            setSnapshot(turns);
            setFirstFrame("");
            setParts(sources);
            setSelected(sources.filter(part => part.index === turns.length - 1 && part.speaker !== "玩家").map(part => part.id));
            setCast(mode === "场景图" ? [] : [name]);
        }
        setFeedback("");
        dialog.current?.showModal();
    }
    async function copy() {
        try {
            await navigator.clipboard.writeText(text);
            setFeedback("已复制");
        } catch {
            setFeedback("复制失败，请手动选择文本");
        }
    }
    return <>
        <button type="button" className="inline-flex min-h-11 items-center gap-1 disabled:opacity-40" disabled={disabled || !turns.length} title={turns.length ? "画面创作" : "等待首轮对话完成"} onClick={open}><Images size={17} aria-hidden />画面创作</button>
        <dialog ref={dialog} aria-label="画面创作" className="fixed inset-0 m-0 ml-auto mt-auto h-[92dvh] max-h-[100dvh] w-full max-w-full overflow-hidden rounded-t-lg bg-surface p-0 text-inherit shadow-xl backdrop:bg-black/45 sm:h-[100dvh] sm:max-w-lg sm:rounded-none">
            <div className="flex h-full flex-col text-sm" onChange={() => setFeedback("")}>
                <header className="flex items-center justify-between border-b border-glass-border px-4"><h2 className="font-semibold">画面创作</h2><button type="button" className="grid size-11 place-items-center" aria-label="收起画面创作" onClick={() => dialog.current?.close()}><X size={18} /></button></header>
                <div className="grid grid-cols-4 border-b border-glass-border">{modes.map((label,index) => {
                    const Icon = icons[index];
                    return <button key={label} type="button" className="flex min-h-11 items-center justify-center gap-1 text-xs border-b-2 border-transparent aria-pressed:border-current aria-pressed:font-semibold" aria-pressed={label === mode} onClick={() => {
                        if (mode === label) return;
                        setMode(label); setFirstFrame("");
                        setFeedback("");
                        if (label === "场景图") setCast([]);
                        else if (mode === "场景图") setCast([name]);
                    }}><Icon size={16} aria-hidden />{label}</button>;
                })}</div>
                <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-4">
                    <fieldset><legend className="font-medium">剧情素材 · 已选 {chosen.length}</legend>
                        <div className="mt-1 max-h-[28dvh] overflow-y-auto divide-y divide-glass-border" ref={node => {
                            if (node && node.dataset.count !== String(parts.length)) {
                                node.dataset.count = String(parts.length);
                                node.scrollTop = node.scrollHeight;
                            }
                        }}>{parts.map(part => <label key={part.id} className="flex min-h-11 cursor-pointer items-start gap-2 py-2">
                            <input type="checkbox" className="mt-1" checked={selected.includes(part.id)} onChange={() => setSelected(toggle(selected, part.id))} />
                            <span className="min-w-0 break-words"><span className="text-text-secondary">{part.speaker}：</span>{part.text}</span>
                        </label>)}</div>
                    </fieldset>
                    <fieldset className="flex flex-wrap gap-x-5"><legend className="font-medium">出镜角色</legend>{[name,"玩家"].map(person => <label key={person} className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={cast.includes(person)} onChange={() => setCast(toggle(cast, person))} />{person}</label>)}</fieldset>
                    {(!chosen.length && mode !== "自由生图") || multiple ? <p role="status">{multiple ? "选段包含多个地点，请分场创建" : "尚未选择剧情素材"}</p> : <label className="block font-medium">{mode}草稿 · 本地整理<textarea className="mt-2 block min-h-48 w-full rounded border border-glass-border bg-transparent p-3 text-base font-normal" value={text} onChange={event => setDrafts({...drafts, [key]:event.target.value})} /></label>}
                    {(chosen.length > 0 || mode === "自由生图") && !multiple && <MediaComposer key={JSON.stringify([mode, firstFrame, selected, cast])} selection={mode === "自由生图" ? undefined : {
                        cast, location: chosen.find(part => part.location)?.location || "",
                        narration: chosen.filter(part => part.speaker === "旁白").map(part => part.text).join("\n"),
                    }} prompt={text} video={mode === "视频"} dialog={dialog} initial={firstFrame ? {path:firstFrame, label:"首帧"} : undefined} onResult={generation => onResult(chosen.at(-1)?.index ?? snapshot.length - 1, generation.id)} />}
                </div>
                <footer className="flex items-center justify-end gap-3 border-t border-glass-border px-4 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))]">
                    <span role="status">{feedback}</span><button type="button" className="inline-flex min-h-11 items-center gap-2 disabled:opacity-40" disabled={!chosen.length || multiple || !text.trim()} onClick={copy}><Copy size={16} aria-hidden />复制草稿</button>
                </footer>
            </div>
        </dialog>
    </>;
}
