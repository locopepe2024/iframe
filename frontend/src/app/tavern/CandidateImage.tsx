import { useRef, useState } from "react";
import { ImagePlus, ScanEye } from "lucide-react";
import { api } from "@/lib/api";
import { getAssetUrl } from "@/lib/utils";

type Option = {id: string; label: string};
type Review = {
    prompt: string; negative_prompt?: string; model: string; aspect_ratio: string;
    reference_asset_labels: string[]; context_token: string; character_ids: string[];
};

function options(items: unknown): Option[] {
    if (!Array.isArray(items)) return [];
    return items.flatMap((item, index) => typeof item?.id === "string" ? [{
        id: item.id, label: String(item.title || item.name || item.description || item.visual_description || "镜头 " + (index + 1)).slice(0, 70),
    }] : []);
}

export function CandidateImage({prompt, cast, onResult}: {prompt: string; cast: string[]; onResult: (url: string) => void}) {
    const [projects, setProjects] = useState<Option[]>();
    const [frames, setFrames] = useState<Option[]>([]);
    const [project, setProject] = useState("");
    const [frame, setFrame] = useState("");
    const [review, setReview] = useState<Review>();
    const [message, setMessage] = useState("");
    const [busy, setBusy] = useState(false);
    const [image, setImage] = useState("");
    const [unknown, setUnknown] = useState(false);
    const lock = useRef(false);
    async function request(action: () => Promise<void>, generating = false) {
        if (lock.current) return;
        lock.current = true;
        setBusy(true);
        setMessage(generating ? "正在生成候选图…" : "正在读取…");
        try {
            await action();
            setMessage("");
        } catch (error) {
            const status = (error as {response?: {status?: number}})?.response?.status;
            if (generating) setReview(undefined);
            if (generating && (!status || status >= 500)) {
                setUnknown(true);
                setMessage("生成结果未确认，请先核对任务记录，避免重复扣费。");
            } else setMessage(status === 409 ? "镜头或配置已变化，请核对后重新预览。" : "请求失败，请检查项目权限及模型配置。");
        } finally {
            lock.current = false;
            setBusy(false);
        }
    }
    async function preview() {
        const result = await api.previewFrameCandidate(project, frame, prompt);
        if (!result?.context_token || !result.prompt || !result.model || !result.aspect_ratio || !Array.isArray(result.character_ids) || !Array.isArray(result.reference_asset_labels)) throw new Error("Invalid preview");
        setReview(result);
    }
    async function generate(snapshot: Review) {
        const result = await api.renderFrameCandidate(project, frame, snapshot.prompt, snapshot.negative_prompt || "", snapshot.context_token);
        if (!result?.image_url) throw new Error("Missing image");
        const url = getAssetUrl(result.image_url);
        if (!url) throw new Error("Invalid image");
        setImage(url);
        onResult(url);
        setReview(undefined);
    }
    const labels = review?.reference_asset_labels || [];
    const missing = labels.some(label => !label.endsWith("（已选参考图）")) || cast.some(person => !labels.slice(0, cast.length).includes(person + "（已选参考图）")) || (review?.character_ids?.length ?? 0) !== cast.length;
    const control = "min-h-11 w-full min-w-0 rounded border border-glass-border bg-surface px-2";
    return <fieldset disabled={busy || unknown} className="min-w-0 space-y-2">
        {!projects ? <button type="button" className="inline-flex min-h-11 items-center gap-2" onClick={() => void request(async () => {
            const result = await api.getProjects();
            setProjects(options(result));
        })}><ImagePlus size={17} aria-hidden />选用项目分镜参考</button> : <>
            <select className={control} aria-label="参考项目" value={project} onChange={event => {
                const id = event.target.value;
                setProject(id); setFrame(""); setFrames([]); setReview(undefined); setImage(""); setMessage("");
                if (id) void request(async () => setFrames(options((await api.getProject(id)).frames)));
            }}><option value="">{projects.length ? "选择项目" : "暂无可用项目"}</option>{projects.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}</select>
            {project && <select className={control} aria-label="参考分镜" value={frame} onChange={event => {setFrame(event.target.value); setReview(undefined); setImage(""); setMessage("");}}>
                <option value="">{frames.length ? "选择参考分镜" : "暂无可用分镜"}</option>{frames.map((item,index) => <option key={item.id} value={item.id}>{index + 1} · {item.label}</option>)}
            </select>}
            {frame && !review && !image && <button type="button" className="inline-flex min-h-11 items-center gap-2" onClick={() => void request(preview)}><ScanEye size={17} aria-hidden />预览生成参数</button>}
            {review && <div className="space-y-2 break-words">
                <p>{review.model} · {review.aspect_ratio} · 1 张</p>
                <p>{labels.join("、") || "无绑定参考"}</p>
                <p className="whitespace-pre-wrap">{review.prompt}</p>
                {review.negative_prompt && <p>反向提示：{review.negative_prompt}</p>}
                {missing || !labels.length ? <p role="alert">参考图缺失或出镜角色不匹配，请更换分镜。</p> : <>
                    <p>费用暂无法预估，确认后按模型实际用量计费。</p>
                    <button type="button" className={control} onClick={() => void request(() => generate(review), true)}><ImagePlus className="mr-2 inline" size={16} aria-hidden />确认生成 1 张候选图</button>
                </>}
            </div>}
        </>}
        {message && <p role="status">{message}</p>}
        {image && <a href={image} target="_blank" rel="noreferrer" className="block"><img src={image} className="w-full rounded object-contain" alt="酒馆候选图" /></a>}
    </fieldset>;
}
