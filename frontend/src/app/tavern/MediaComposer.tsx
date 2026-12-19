import { normalizeDuration, normalizeParams } from "@/components/modules/playground/playgroundModels";
import { useEffect, useRef, useState } from "react";
import { Film, ImagePlus, Save, X } from "lucide-react";
import { api, playgroundApi, type PlaygroundGenerationResponse, type UniArtCatalogModelResponse } from "@/lib/api";
import { getAssetUrl } from "@/lib/utils";
import ReferenceMaterialBrowser from "@/components/shared/ReferenceMaterialBrowser";

import { matchReferences, validateReferences, workspaceConstraints, type TavernReference as Reference, type VisualSelection } from "./workspaceReferences";
type Generation = PlaygroundGenerationResponse;
export function referenceKind(path: string) {
    const clean = path.split(/[?#]/)[0];
    if (/\.(mp4|webm|mov|m4v|mkv|avi)$/i.test(clean)) return "video";
    if (/\.(mp3|wav|m4a|aac|flac|ogg)$/i.test(clean)) return "audio";
    return "image";
}

export function mediaMode(video: boolean, count: number) {
    if (video) return count > 1 ? "r2v" : count ? "i2v" : "t2v";
    return count ? "i2i" : "t2i";
}

export function MediaComposer({prompt, video, initial, onResult, dialog, selection}: {
    selection?: VisualSelection;
    prompt: string; video: boolean; initial?: Reference; onResult: (generation: Generation) => void;
    dialog: {current: HTMLDialogElement | null};
}) {
    const [refs, setRefs] = useState<Reference[]>(initial ? [initial] : []);
    const [project, setProject] = useState("");
    const [projects, setProjects] = useState<{id: string; title: string}[]>([]);
    const [picking, setPicking] = useState(false);
    const [models, setModels] = useState<UniArtCatalogModelResponse[]>([]);
    const [defaults, setDefaults] = useState<Record<string, unknown>>({});
    const [matching, setMatching] = useState(false);
    const [workspace, setWorkspace] = useState<Parameters<typeof workspaceConstraints>[0]>({});
    const [unresolved, setUnresolved] = useState<string[]>([]);
    const [warning, setWarning] = useState("");
    const [selected, setSelected] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    const [review, setReview] = useState("");
    const lock = useRef(false);
    const [preferredMode, setPreferredMode] = useState<ReturnType<typeof mediaMode> | "auto">("auto");
    const mixed = refs.some(item => referenceKind(item.path) !== "image");
    const automatic = video && mixed ? "r2v" : mediaMode(video, refs.length);
    const mode = preferredMode === "auto" ? automatic : preferredMode;
    const modeNames = {t2i:"文生图", i2i:"参考生图", t2v:"文生视频", i2v:"首帧视频", r2v:"全能参考"};
    const textOnly = mode === "t2i" || mode === "t2v";
    const activeRefs = textOnly ? [] : refs;
    const mediaError = !textOnly && mixed && mode !== "r2v" ? "视频和音频素材仅支持全能参考。"
        : mode === "r2v" && refs.length && refs.every(item => referenceKind(item.path) === "audio") ? "请同时选择图片或视频。"
        : !textOnly && !refs.length ? "请选择参考图片。"
        : mode === "i2v" && refs.length !== 1 ? "首帧视频只接受一张图片，请移除多余图片或选择全能参考。" : "";
    const counts = {image:0, video:0, audio:0};
    for (const item of activeRefs) counts[referenceKind(item.path)]++;
    const eligible = models.filter(item => {
        const limits = item.inputs as Record<string, {min?:number; max?:number}> | undefined;
        if (!item.capabilities.includes(mode)) return false;
        if (textOnly) return true;
        const supports = (count: number, limit?: {min?:number; max?:number}) =>
            count >= (limit?.min ?? 0) && (limit?.max == null || count <= limit.max);
        return supports(counts.image, limits?.reference_images)
            && (!counts.video || !!limits?.reference_videos) && supports(counts.video, limits?.reference_videos)
            && (!counts.audio || !!(limits?.reference_audios ?? limits?.reference_audio))
            && supports(counts.audio, limits?.reference_audios ?? limits?.reference_audio);
    });
    const preferred = defaults[`${mode}_model`] ?? (video ? defaults.i2v_model : defaults.t2i_model ?? defaults.image_model);
    const model = eligible.find(item => item.id === selected) ?? eligible.find(item => item.id === preferred) ?? eligible[0];
    const [choices, setChoices] = useState<Record<string, Record<string, string>>>({});
    const [direction, setDirection] = useState<Record<string, string>>({});
    const scope = JSON.stringify([mode, model?.id]);
    const selectedValues = choices[scope] || {};
    const parameters: Record<string, string | number> = {};
    const fields: {key: string; label: string; values: string[]}[] = [];
    function addField(key: string, label: string, spec?: {options?: unknown; default?: unknown}) {
        const values = Array.isArray(spec?.options) ? spec.options.filter(value => typeof value === "string" && value.trim()) : [];
        const fallback = typeof spec?.default === "string" ? spec.default.trim() : "";
        if (!values.length && fallback) values.push(fallback);
        if (!values.length) return;
        const current = selectedValues[key];
        parameters[key] = values.includes(current) ? current : values.includes(fallback) ? fallback : values[0];
        fields.push({key, label, values});
    }
    const specs = normalizeParams(model?.params);
    if (video) addField("resolution", "分辨率", specs?.resolution);
    else {
        addField("size", "分辨率", specs?.size ?? specs?.resolution);
        addField("quality", "画质", specs?.quality);
    }
    const ratios = specs?.ratiosByResolution?.[String(parameters.resolution ?? parameters.size)];
    addField("aspect_ratio", "画幅", ratios?.length ? {...specs?.ratio, options: ratios} : specs?.ratio);
    const duration = normalizeDuration(model?.duration);
    if (video && duration) {
        const values = duration.type === "fixed" ? [duration.value]
            : duration.type === "buttons" ? duration.options
            : duration.step > 0 && duration.max >= duration.min && (duration.max - duration.min) / duration.step < 1000
                ? Array.from({length: Math.floor((duration.max - duration.min) / duration.step) + 1}, (_, index) => duration.min + index * duration.step)
                : [];
        const seconds = values.map(Number).filter(value => Number.isFinite(value) && value > 0);
        addField("duration", "时长（秒）", {options:seconds.map(String), default:String(duration.type === "fixed" ? duration.value : duration.default ?? "")});
        if (parameters.duration) parameters.duration = Number(parameters.duration);
    }
    const incomplete = video && (!parameters.resolution || !parameters.duration);
    const framing = [
        ["镜头", "远景", "全景", "中景", "近景", "特写"],
        ["机位", "平视", "俯拍", "仰拍", "过肩", "主观视角"],
        ...(video ? [["运镜", "固定机位", "缓慢推进", "拉远", "横移", "跟拍"]] : []),
    ];
    const instructions = framing.map(([label]) => direction[label] && label + "：" + direction[label]).filter(Boolean).join("，");
    const constraints = workspaceConstraints(workspace, activeRefs);
    const bindings = activeRefs.map((_, index) => "ref" + (index + 1));
    const referencePrompt = bindings.map((name, index) => "@" + name + " " + activeRefs[index].label).join("，");
    const request = {
        mode, model_id: model?.id, prompt: [prompt.trim(), instructions, constraints.positive, referencePrompt].filter(Boolean).join("\n"), batch_size: 1,
        ...(constraints.negative ? {negative_prompt: constraints.negative} : {}),
        input_media: activeRefs.map(item => item.path), media_names: Object.fromEntries(activeRefs.map((item, index) => [item.path, bindings[index]])),
        parameters,
    };
    const fingerprint = JSON.stringify(request);
    useEffect(() => setReview(""), [fingerprint]);
    useEffect(() => {
        let active = true;
        api.getProjects().then(items => { if (active) setProjects(items); }).catch(() => { if (active) setError("项目读取失败，仍可使用资产库。"); });
        Promise.all([playgroundApi.getUniArtModels(), api.getUserConfig()]).then(([result, config]) => {
            if (!active) return;
            const settings = config.preferences?.model_settings;
            if (settings && typeof settings === "object") setDefaults(settings as Record<string, unknown>);
            setModels(result.models);
        }).catch(() => { if (active) setError("无法读取工作台模型，请检查配置。"); });
        return () => { active = false; };
    }, []);
    const selectionKey = JSON.stringify(selection);
    useEffect(() => {
        setWarning("");
        setMatching(false);
        setWorkspace({});
        setUnresolved([]);
        if (!project) return;
        let active = true;
        setMatching(true);
        Promise.all([api.getAssetReferenceIndex(project), api.getProject(project)]).then(async ([index, source]) => {
            if (!active) return;
            setWorkspace(source);
            if (!selectionKey || initial) return;
            const {matches, unresolved} = matchReferences(index.assets, JSON.parse(selectionKey));
            if (!active) return;
            const resolved = await Promise.all(matches.map(async ({reference, label}) => {
                const item = await api.resolveReferenceMaterial(reference, project, label);
                return {path:item.path, label, reference, auto:true};
            }));
            if (active) {
                setRefs(resolved);
                setUnresolved(unresolved);
            }
        }).catch(() => { if (active) setWarning("项目引用读取失败，请重新选择项目。"); })
            .finally(() => { if (active) setMatching(false); });
        return () => { active = false; };
    }, [project, selectionKey, initial?.path]);
    function closePicker() {
        setPicking(false);
        if (dialog.current && !dialog.current.open) dialog.current.showModal();
    }
    async function submit() {
        if (!model || !!mediaError || incomplete || !request.prompt || lock.current) return;
        if (review !== fingerprint) { setReview(fingerprint); return; }
        lock.current = true;
        setBusy(true);
        setError("");
        try {
            await validateReferences(project, activeRefs);
            if (project && activeRefs.length) {
                const fresh = await api.getProject(project);
                if (JSON.stringify(workspaceConstraints(fresh, activeRefs)) !== JSON.stringify(constraints)) {
                    setWorkspace(fresh);
                    throw new Error("Constraints changed");
                }
            }
        } catch {
            setReview(""); setBusy(false); lock.current = false;
            setError("工作区素材已变更或不可用，请重新选择参考。");
            return;
        }
        try {
            const result = await playgroundApi.generate({...request, source: 'tavern'});
            onResult(result);
            dialog.current?.close();
        } catch (failure) {
            const status = (failure as {response?: {status?: number}})?.response?.status;
            const uncertain = !status || status >= 500;
            setError(uncertain ? "暂时无法确认是否提交成功，请勿重复生成。" : "提交失败，请核对模型与参考素材。");
            if (uncertain) { setBusy(false); return; }
        } finally {
            setReview("");
        }
        lock.current = false;
        setBusy(false);
    }
    return <fieldset disabled={busy || matching} className="min-w-0 space-y-2">
        <select aria-label="素材来源" value={project} className="min-h-11 w-full rounded border border-glass-border bg-surface px-2" onChange={event => {
            setProject(event.target.value);
            setRefs(initial ? [initial] : []);
            setReview("");
        }}>
            <option value="">不限定项目</option>
            {projects.map(item => <option key={item.id} value={item.id}>{item.title || item.id}</option>)}
        </select>
        {matching && <p role="status">正在匹配工作区素材…</p>}
        {!textOnly && warning && <p role="alert">{warning}</p>}
        {!textOnly && unresolved.length > 0 && <div role="alert">同名或未选版本：{unresolved.join("、")}
            <button type="button" className="min-h-11 underline" onClick={() => setUnresolved([])}>跳过未确认项</button>
        </div>}
        <div className="flex flex-wrap items-center gap-2">
            {refs.map(item => <button key={item.path} type="button" className="relative size-16" title={"移除参考：" + item.label} onClick={() => setRefs(refs.filter(entry => entry.path !== item.path))}>
                {referenceKind(item.path) === "image" ? <img className="size-full rounded object-cover" src={getAssetUrl(item.path)} alt={item.label} />
                    : <span className="block truncate text-xs">{referenceKind(item.path) === "video" ? "视频" : "音频"}<br />{item.label}</span>}
                <X size={18} className="absolute right-0 top-0 bg-black/70 text-white" />
            </button>)}
            <button type="button" aria-haspopup="dialog" aria-expanded={picking} className="inline-flex min-h-11 items-center gap-2 rounded-md border px-3" onClick={() => {dialog.current?.close(); setPicking(true);}}><ImagePlus size={16} />资产库</button>
        </div>
        {picking && <ReferenceMaterialBrowser open projectId={project || undefined} accept={video && (preferredMode === "auto" || mode === "r2v") ? "all" : "image"} onClose={closePicker} onSelect={(item, candidate) => {
            if (/\.(txt|md|csv|json|srt|vtt)(?:[?#]|$)/i.test(item.path) || /\.(txt|md|csv|json|srt|vtt)$/i.test(item.label)) {
                setError("请选择图片、视频或音频素材。");
                return;
            }
            const reference = item.reference || candidate.reference;
            if (reference) setUnresolved(names => names.filter(name => candidate.label.split(" · ")[0] !== name));
            setRefs(previous => previous.some(entry => entry.path === item.path) ? previous : [...previous, {path:item.path, label:item.label, reference}]);
        }} />}
        <select aria-label="生成模式" className="min-h-11 w-full rounded border border-glass-border bg-surface px-2" value={preferredMode} onChange={event => setPreferredMode(event.target.value as typeof preferredMode)}>
            <option value="auto">自动 · {modeNames[automatic]}</option>
            {Object.entries(modeNames).filter(([key]) => key.endsWith(video ? "2v" : "2i") && models.some(item => item.capabilities.some(capability => capability === key))).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
        {textOnly && refs.length > 0 && <p role="status">本次仅使用文字，已选图片不提交。</p>}
        {mediaError && <p role="alert">{mediaError}</p>}
        <select className="min-h-11 w-full rounded border border-glass-border bg-surface px-2" aria-label="生成模型" value={model?.id || ""} onChange={event => setSelected(event.target.value)}>
            {!model && <option value="">暂无匹配模型</option>}
            {eligible.map(item => <option key={item.id} value={item.id}>{item.display_name}</option>)}
        </select>
        {!mediaError && activeRefs.length > 0 && !model && <p role="alert">没有支持当前素材类型或数量的模型，请调整素材。</p>}
        {refs.map(item => <p key={item.path} className="break-words text-xs text-text-secondary">{item.auto ? "工作区已选 · " : ""}{item.label}</p>)}
        {error && <p role="alert">{error}</p>}
        {constraints.positive && <p className="whitespace-pre-wrap break-words">保留 · {constraints.positive}</p>}
        {constraints.negative && <p className="whitespace-pre-wrap break-words">排除 · {constraints.negative}</p>}
        {model && <div className="grid grid-cols-2 gap-2">
            {fields.map(({key, label, values}) => <label key={key} className="min-w-0 text-xs">{label}
                <select className="mt-1 min-h-11 w-full rounded border border-glass-border bg-surface px-2" value={parameters[key]} disabled={values.length === 1} onChange={event => {
                    const value = event.target.value;
                    setChoices(previous => ({...previous, [scope]: {...previous[scope], [key]: value}}));
                }}>{values.map(value => <option key={value}>{value}</option>)}</select>
            </label>)}
            {framing.map(([label, ...values]) => <label key={label} className="min-w-0 text-xs">{label}
                <select className="mt-1 min-h-11 w-full rounded border border-glass-border bg-surface px-2" value={direction[label] || ""} onChange={event => setDirection({...direction, [label]:event.target.value})}>
                    <option value="">自动</option>
                    {values.map(value => <option key={value}>{value}</option>)}
                </select>
            </label>)}
        </div>}
        {model && incomplete && <p role="alert">当前模型缺少{!parameters.resolution ? "分辨率" : "时长"}选项，请更换模型。</p>}
        {review === fingerprint && model && <div className="space-y-1 break-words">
            <p>{[modeNames[mode], model.display_name, ...fields.map(({key, label}) => label + "：" + parameters[key]), counts.image + " 张图、" + counts.video + " 段视频、" + counts.audio + " 段音频", "费用按实际用量结算"].join(" · ")}</p>
            <p className="whitespace-pre-wrap">{request.prompt}</p>
        </div>}
        <button type="button" className="min-h-11 w-full rounded border border-glass-border disabled:opacity-50" disabled={!model || !!mediaError || incomplete || !request.prompt || lock.current || (!textOnly && (!!warning || !!unresolved.length))} onClick={submit}>
            {busy ? "正在提交…" : review === fingerprint ? (video ? "确认生成视频" : "确认生成图片") : "预览生成参数"}
        </button>
    </fieldset>;
}

export function MediaResult({id, onVideo}: {id: string; onVideo: (path: string) => void}) {
    const [result, setResult] = useState<Generation>();
    const [error, setError] = useState("");
    const [retry, setRetry] = useState(0);
    const [saving, setSaving] = useState(false);
    const [saved, setSaved] = useState(false);
    useEffect(() => {
        let active = true;
        let timer: ReturnType<typeof setTimeout>;
        async function poll() {
            try {
                const current = await playgroundApi.getGenerationStatus(id);
                if (!active) return;
                setResult(current);
                if (!current.outputs?.length && !["failed", "cancelled", "completed", "succeeded"].includes(current.status)) timer = setTimeout(poll, 3000);
            } catch { if (active) setError("查询失败"); }
        }
        void poll();
        return () => { active = false; clearTimeout(timer); };
    }, [id, retry]);
    const output = result?.outputs?.[0];
    if (!output) return error ? <button type="button" className="min-h-11" onClick={() => {setError(""); setRetry(retry + 1);}}>重新查询生成结果</button> : <p role="status">{result?.error || (result && ["failed", "cancelled", "completed", "succeeded"].includes(result.status) ? "未取得生成结果" : "生成中…")}</p>;
    const url = getAssetUrl(output.media_path);
    const video = output.media_type.startsWith("video") || result?.mode.endsWith("2v");
    return <div className="my-2 max-w-md">
        {video ? <video className="w-full rounded" controls playsInline src={url} /> : <a href={url} target="_blank" rel="noreferrer"><img className="max-h-80 rounded object-contain" src={url} alt="本轮生成图片" /></a>}
        <div className="flex flex-wrap gap-3 text-sm">
            {!video && <button type="button" className="inline-flex min-h-11 items-center gap-1" onClick={() => onVideo(output.media_path)}><Film size={16} />生成视频</button>}
            <button type="button" className="inline-flex min-h-11 items-center gap-1" disabled={saving || saved || output.saved_to_library} onClick={async () => {
                if (!window.confirm("将这份生成结果新增到资产库？")) return;
                setSaving(true); setError("");
                try { await playgroundApi.saveToLibrary(id, output.id); setSaved(true); }
                catch { setError("保存失败，请核对资产库。"); }
                finally { setSaving(false); }
            }}><Save size={16} />{saved || output.saved_to_library ? "已保存" : saving ? "保存中…" : "保存为资产"}</button>
        </div>
        {error && <p role="alert">{error}</p>}
    </div>;
}
