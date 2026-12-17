"use client";

import { useEffect, useRef, useState } from "react";
import { scriptLibrary, sceneNpc, type ScriptNpc } from "./scriptLibrary";
import { projectRoles, type RoleSource } from "./projectRoles";
import { useOptimizerProvider } from "@/components/modules/storyboard-r2v/useOptimizerProvider";
import { scriptEditorApi, type ScriptWritingModel } from "@/lib/scriptEditorApi";
import { api } from "@/lib/api";

function openingId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    const hex = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0,8), hex.slice(8,12), hex.slice(12,16), hex.slice(16,20), hex.slice(20)].join("-");
}

export const sample = "暮色四合，晚风萧瑟，青溪镇长街之上，双剑对峙的锋芒渐渐收敛。苏砚手腕轻转，长剑收势，侧身后撤，稳稳落地，周身气息归于平静，无半分波澜。江灼剑锋微顿，寒芒敛去，持剑而立，明艳的眉眼间依旧带着几分桀骜与不服。\n方才一番交手，二人皆未尽全力，却已然摸清彼此底蕴。江灼收剑入鞘，嗤笑一声，语气带着几分嘲弄：“原来雪痕客也只会被动防守，不敢主动出手？是武功不济，还是心有怯懦？这般畏手畏脚，也配称江湖侠客？”\n苏砚神色淡然，无半分恼怒，淡淡回道：“出手分对错，争锋论正邪。你我无冤无仇，何须拼个你死我活？江湖纷争本就不休，何苦徒增杀戮。”\n这番温润沉稳的言语，落在性情炽烈的江灼耳中，只觉虚伪迂腐。她半生混迹江湖，见惯了人心险恶、伪善假面，深知江湖从不是非黑即白，所谓正邪道义，大多是强者用来束缚弱者的借口。她冷笑应声：“满口仁义道德，最是虚伪。江湖之人，要么杀人，要么被杀，你这般优柔寡断，活不过三载。”\n二人理念相悖，言语交锋，互不认同，却偏偏对彼此的武功心生认可。一番争执过后，谁也不肯退让，却也不愿再无端缠斗。江灼转身便走，红衣猎猎，带着一身孤傲决绝，踏步离开。苏砚静静伫立原地，看着她远去的背影，眸光微动，心中暗自感慨，世人误传，果然害人不浅。";
export type { ScriptNpc } from "./scriptLibrary";
export function npcNames(npc: Pick<ScriptNpc, "name" | "aliases">) {
    return [npc.name, ...npc.aliases.split(/[、，,]/)].map(value => value.trim()).filter(Boolean);
}
export type Opening = {
    episodeId?: string; sceneId?: string;
    leadPersona?: string; leadVoice?: string; leadAsset?: string; id?: string; scriptId?: string; scriptName?: string; npcs?: ScriptNpc[];
    source: string; excerpt: string; name: string; player: string; cast: string;
    greeting: string; facts: { quote: string; text: string; public?: boolean }[];
};

function displayName(item: {name?:string; title?:string}) {
    return item.name || item.title || "";
}
function episodeProject(item: object) {
    const episode = item as {project_id?:string; projectId?:string};
    return episode.project_id || episode.projectId || "";
}
function visibleTitle(title: string) {
    return /^剧集 [a-f0-9-]{36}$/i.test(title) ? "当前剧本" : title;
}

export function AuthorOpening({ onSave, current, openings }: { openings: Opening[]; current?: Opening; onSave: (draft: Opening) => void }) {
    const [leadAsset,setLeadAsset] = useState("");
    const [manual,setManual] = useState(false);
    const [projects,setProjects] = useState<{id:string; name:string}[]>([]);
    const [projectId, setProjectId] = useState("");
    const [projectAssets, setAssets] = useState<RoleSource[]>([]);
    const [assetStatus, setAssetStatus] = useState("");
    const [seriesId, setSeriesId] = useState("");
    const [selected, setSelected] = useState("");
    const [scriptName, setScriptName] = useState("");
    const scriptId = seriesId || selected;
    const scripts = new Map(openings.flatMap(item => item.scriptId && item.scriptName ? [[item.scriptId,item.scriptName] as const] : []));

    const [source, setSource] = useState("武林传·苍桐 60集完整版 · 第2集长街收剑");
    const [excerpt, setExcerpt] = useState(sample);
    const [name, setName] = useState("江灼");
    const [draft, setDraft] = useState<Opening | null>(null);
    const [castNames,setCastNames] = useState<string[]>([]);
    const [busy,setBusy] = useState(false);
    const [generateModel,setGenerateModel] = useState("");
    const knownNames = new Set(castNames);
    const speakers = Array.from(new Set(excerpt.split(/\n/).flatMap(line => {
        const label = line.trim().match(/^([一-龥A-Za-z·]{1,12})(?:[（(][^）)]*[）)])?[:：]\s*\S/)?.[1];
        if (!label || /旁白|玩家|镜头|分镜|描述|场景|场次|画面|动作|音效|字幕|对白|台词|人物|角色|环境|时间|地点|道具|提示词|运镜|景别|背景|灯光|构图|转场|特写|内景|外景/.test(label)) return [];
        return knownNames.has(label) || /^[一-龥]{2,4}$/.test(label) || /^[A-Za-z]{2,12}$/.test(label) ? [label] : [];
    })));
    const available = new Set([...castNames.filter(label => excerpt.includes(label)),...speakers]);
    const assets = projectAssets.filter(person => !seriesId || available.has(person.name));
    const library = scriptLibrary(openings,scriptId).filter(person => !seriesId || available.has(person.name));
    const [importStatus, setImportStatus] = useState("");
    const [expanded, setExpanded] = useState(true);
    useEffect(() => {
        const params = new URLSearchParams(location.search);
        setProjectId(params.get("projectId") || params.get("project") || "");
        const series = params.get("storySeries"), episode = params.get("storyEpisode");
        if (!series || !episode) return;
        let active = true;
        const standalone = series === "project:" + episode;
        setProjectId("");
        setSeriesId(standalone ? series : "series:" + series);
        setScriptName("");
        if (!standalone) api.listSeries().then(items => {
            if (!active) return;
            const match = items.find((item:{id:string}) => item.id === series);
            if (match) setScriptName(displayName(match));
        }).catch(() => {});
        setExpanded(true); setSource(""); setExcerpt(""); setName("");
        setImportStatus("读取本集原文中…");
        (standalone ? api.getProject(episode).then(project => project.series_id ? [] : [project]) : api.getSeriesEpisodes(series)).then(items => {
            if (!active) return;
            const ep = items.find((item:{id:string}) => item.id === episode);
            if (!ep) { setImportStatus("当前作品没有这一集，请返回故事目录重新选择。"); return; }
            if (standalone) setScriptName(displayName(ep));
            setProjectId(episodeProject(ep) || ep.id);
            const sceneId=params.get("storyScene");
            const scene=ep?.scenes?.find((s:{id:string})=>s.id===sceneId);
            const original = ep.originalText || ep.original_text || "";
            const text = (sceneId ? scene?.description || "" : original).slice(0,12000);
            const characters = (ep.characters || []).map((person:{name:string}) => person.name?.trim()).filter(Boolean);
            setCastNames(characters);
            const first = ep.characters?.find((person:{name:string}) => person.name && text.includes(person.name));
            const speaker = text.match(/^(?!旁白[：:]|玩家[：:])([^\s：:，。！？]{1,12})[：:]/m)?.[1];
            setName(first?.name || "");
            setSource([ep?.title,scene?.name].filter(Boolean).join(" · "));
            setExcerpt(text || "");
            setImportStatus(text ? "" : "未取得场次原文，可手动填写。");
        }).catch(() => {if(active) setImportStatus("读取本集失败，可返回互动故事重试。");});
        return () => {active=false;};
    }, []);
    useEffect(() => {
        if (!expanded) return;
        let active = true;
        api.getProjects?.().then((result:unknown) => {
            if (!active) return;
            const items = Array.isArray(result) ? result : (result as {projects?:unknown[]})?.projects;
            if (!Array.isArray(items)) return;
            const options = items.flatMap(item => {
                const id = item.id || item.project_id;
                const label = displayName(item);
                return id && label ? [{id,name:label}] : [];
            });
            setProjects(options);
            if (!new URLSearchParams(location.search).has("storyEpisode") && options.length === 1) setProjectId(previous => previous || options[0].id);
        }).catch(() => {});
        return () => {active = false;};
    },[expanded]);
    useEffect(() => {
        if (!expanded || !projectId) return;
        let active = true;
        setAssetStatus("正在读取角色…");
        Promise.all([api.getAssetReferenceIndex(projectId),api.getProject(projectId).catch(() => null)]).then(([index,project]) => {
            if (!active) return;
            const entries = projectRoles(projectId,index.assets,Array.isArray(project?.characters) ? project.characters : []);
            setAssets(entries);
            setAssetStatus(entries.length ? "" : "这个项目还没有角色，可以手动添加。");
        }).catch(() => { if (active) setAssetStatus("暂时无法读取角色，可换个项目或手动填写。"); });
        return () => {active = false;};
    },[projectId,expanded]);
    useEffect(() => {
        if (!seriesId || manual) return;
        if (!available.has(name)) {
            setName(Array.from(available)[0] || "");
            setLeadAsset("");
        }
    },[seriesId,manual,excerpt,castNames,name]);
    const field = "block w-full border border-glass-border rounded bg-surface p-2";
    const roster = draft?.npcs ?? [];
    const names = [name.trim(), ...roster.flatMap(npcNames)];
    const unused = library.filter(person => !roster.some(item => item.id === person.id));
    const invalid = roster.some(person => !person.name.trim() || unused.some(other => npcNames(other).some(alias => npcNames(person).includes(alias)))) || new Set(names).size !== names.length;
    function updateNpc(id: string, changes: Partial<ScriptNpc>) {
        if (draft) setDraft({...draft, npcs: roster.map(person => person.id === id ? {...person,...changes} : person)});
    }
    function newNpc(label: string): ScriptNpc {
        return {id:openingId(), name:label, aliases:"", persona:"", knowledge:"", present:true};
    }
    const greetingField = useRef<HTMLTextAreaElement>(null);
    const [generationError, setGenerationError] = useState("");
    async function rewriteOpening(provider: string) {
        const models: Record<string, ScriptWritingModel | undefined> = {llm:"llm-nf-all",deepseek:"deepseek-v4.1-flash"};
        if (!projectId || (provider !== "local_llm" && !models[provider])) throw new Error("请选择项目和可用模型");
        const resource = {project_id: projectId};
        const role = assets.find(person => person.name === name.trim());
        let job = await scriptEditorApi.startScriptRewrite({
            ...resource, title:source.trim().slice(0,160), model:models[provider],
            selected_text:excerpt, before_text:"", after_text:"",
            instruction:`${"以原文和用户已确认决定为依据，先识别事件、出场人物、剧情时段及每个物理地点候选，再为资产和导演阶段提供可审阅的事实与未决关系。叙事场次与物理地点分开：同一地点可以跨场重现，两个同名地点不能仅凭名称合并。"}\n将本场改写成互动故事的第一句对白。只输出${name.trim()}说的话，150字以内，保留原作语气与本场已知事实，不代替玩家回答。不要输出姓名前缀、分镜、旁白或说明。人物资料：${role?.persona || "以场次原文为准"}`,
        });
        const deadline = Date.now() + 120000;
        while (job.status === "queued" || job.status === "running") {
            if (Date.now() >= deadline) throw new Error("任务仍在处理");
            await new Promise(resolve => setTimeout(resolve,1200));
            job = await scriptEditorApi.getScriptWritingJob(job.id,resource);
        }
        if (job.status !== "completed" || !job.result?.draft?.trim()) throw new Error("未取得改写结果");
        return job.result.draft.trim();
    }
    async function generateDraft(provider?: string) {
        if (busy) return;
        setGenerationError("");
        setBusy(true);
        try {
            const greeting = provider ? await rewriteOpening(provider) : undefined;
            generate(greeting);
            setGenerateModel(provider || "");
            requestAnimationFrame(() => greetingField.current?.focus());
        } catch {
            setGenerationError("生成失败，原文与已有草稿已保留。请检查文字模型设置后重试。");
        } finally {
            setBusy(false);
        }
    }
    function generate(generated?:string) {
        const paragraphs = excerpt.trim().split(/\n+/).map(s => s.trim()).filter(Boolean);
        const labels = seriesId ? speakers : paragraphs.map(line => line.match(/^([^\s：:，。！？]{1,12})[：:]/)?.[1]);
        const npcs = Array.from(new Set(labels)).filter((label): label is string => !!label && ![name.trim(),"旁白","玩家"].includes(label)).map(label => {
            const known = library.find(person => npcNames(person).includes(label));
            const matches = assets.filter(asset => asset.name === label);
            if (known) return sceneNpc(known);
            return matches.length === 1 ? {...newNpc(label),id:matches[0].id,persona:matches[0].persona} : newNpc(label);
        });
        const speech = paragraphs.find(line => line.includes(name.trim()) && line.includes("：“"));
        const binding = leadAsset || assets.find(asset => asset.name === name.trim())?.id;
        const savedLead = leadAsset && current?.leadAsset === leadAsset ? current : undefined;
        const lead = assets.find(asset => asset.id === binding) ?? (savedLead && {
            persona: savedLead.leadPersona, voiceId: savedLead.leadVoice,
        });
        setDraft({ leadPersona:lead?.persona,leadVoice:lead?.voiceId,leadAsset:binding,episodeId:new URLSearchParams(location.search).get("storyEpisode") || undefined,sceneId:new URLSearchParams(location.search).get("storyScene") || undefined, source: source.trim(), excerpt, name: name.trim(), cast: name.trim(), npcs, player: excerpt === sample ? "街边见证人" : "访客",
            greeting: generated || speech?.match(/：“([^”]+)”/)?.[1] || paragraphs.find(line => line.startsWith(name.trim()+"：") || line.startsWith(name.trim()+":"))?.slice(name.trim().length+1).trim() || paragraphs.find(line=>line.includes(name.trim()))?.slice(0,240) || "",
            facts: paragraphs.map(quote => ({quote, text: quote})) });
    }
    return <details open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)} className="rounded-lg border border-glass-border px-3"><summary className="cursor-pointer py-3">开场与人物设置</summary><fieldset disabled={busy} className="min-w-0">
        <p className="text-sm text-text-secondary">选择你要扮演的身份和主要对话对象。其他在场人物也能独立回应。</p>
        {importStatus && <p role="status">{importStatus}</p>}
        <div className="grid gap-3 py-3">
        {!seriesId && <label>剧本人物库<select className={field} value={selected} onChange={event => {
            setSelected(event.target.value); setScriptName(scripts.get(event.target.value) ?? ""); setDraft(null);
        }}><option value="">新建剧本</option>{Array.from(scripts, ([id,title]) => <option key={id} value={id}>{visibleTitle(title)}</option>)}</select></label>}
        <label>剧本名称<input className={field} value={visibleTitle(scriptName)} placeholder="默认使用场次标题" disabled={!!selected} onChange={event => setScriptName(event.target.value)} /></label>
        {library.length > 0 ? <ul className="space-y-2">{library.map(person => <li className="break-words rounded bg-surface p-2" key={person.id}>
            <strong>{person.name}</strong>{person.aliases && <span> · {person.aliases}</span>}<p className="text-sm">{person.persona}</p>
        </li>)}</ul> : <p className="text-sm text-text-secondary">当前剧本暂无已保存的 NPC。</p>}
        {current && (!seriesId || current.scriptId === seriesId) && <button type="button" onClick={() => {
            setManual(false); setSelected(current.scriptId ?? ""); setScriptName(current.scriptName ?? current.source);
            setSource(current.source); setExcerpt(current.excerpt); setName(current.name); setLeadAsset(current.leadAsset ?? "");
            if (current.leadAsset) {
                try {
                    const binding = JSON.parse(current.leadAsset);
                    if (Array.isArray(binding) && typeof binding[0] === "string" && binding[0] !== projectId) {
                        setAssets([]);
                        setProjectId(binding[0]);
                    }
                } catch {
                    setAssetStatus("沿用开场保存的人物资料。");
                }
            }
            setDraft({...current, npcs:current.npcs ?? current.cast.split(/[、，,]/).map(value => value.trim()).filter(value => value && value !== current.name).map(newNpc)});
        }}>载入当前开场并另存新版</button>}
        <label>剧本版本与场次<input className={field} value={source} onChange={e => {setSource(e.target.value); setDraft(null);}} /></label>
        <label>场次原文<textarea className={field} rows={5} maxLength={12000} value={excerpt} onChange={e => {setExcerpt(e.target.value); setDraft(null);}} /></label>
        <label>角色来源<select className={field} value={projectId} disabled={!!seriesId} onChange={event => {
            setProjectId(event.target.value); setAssets([]); setAssetStatus(""); setLeadAsset(""); setDraft(null); setName(""); setManual(false);
        }}>
            <option value="">剧本人物库</option>
            {projectId && !projects.some(project => project.id === projectId) && <option value={projectId}>当前项目</option>}
            {projects.map(project => <option key={project.id} value={project.id}>{project.name}</option>)}
        </select></label>
        {assetStatus && <p role="status">{assetStatus}</p>}
        <label>主要对话对象<select className={field} value={manual ? "manual" : leadAsset || assets.find(asset => asset.name === name)?.id || name} onChange={event => {
            const value = event.target.value;
            const asset = assets.find(item => item.id === value);
            setManual(value === "manual"); setLeadAsset(asset?.id ?? ""); setName(asset?.name ?? (value === "manual" ? "" : value)); setDraft(null);
        }}>
            <option value="">选择与你对话的人物</option>
            {assets.map((asset,index) => <option key={asset.id} value={asset.id}>{asset.name}{assets.filter(item => item.name === asset.name).length > 1 ? ` · 角色 ${index+1}` : ""}</option>)}
            {Array.from(seriesId ? available : new Set([...library.map(person => person.name),...speakers,name])).filter(label => label && !assets.some(asset => asset.name === label)).map(label => <option key={label} value={label}>{label} · 剧本文字</option>)}
            {leadAsset && !assets.some(item => item.id === leadAsset) && <option value={leadAsset}>{name} · 已绑定</option>}
            {(!seriesId || !available.size) && <option value="manual">手动添加人物…</option>}
        </select></label>
        {leadAsset && <p className="whitespace-pre-line text-sm text-text-secondary">{assets.find(asset => asset.id === leadAsset)?.persona || draft?.leadPersona || "项目未提供可用的人格资料，将依据本场剧本对话。"}</p>}
        {manual && <label>人物姓名<input className={field} value={name} onChange={event => {setName(event.target.value); setDraft(null);}} /></label>}
        {name && !excerpt.includes(name.trim()) && <p role="status">请在场次原文中加入这位人物。</p>}
        {!source.trim() ? <p role="status">请填写剧本版本与场次。</p> : !excerpt.trim() ? <p role="status">本集暂无原文，请粘贴包含人物的场次原文。</p> : !name.trim() ? <p role="status">请选择主要对话对象，或手动添加原文中的人物。</p> : null}
        {seriesId ? <DraftModels busy={busy} disabled={!projectId || !source.trim() || !name.trim() || !excerpt.includes(name.trim())} generate={generateDraft}/> : <button type="button" disabled={!source.trim() || !name.trim() || !excerpt.includes(name.trim())} onClick={() => generateDraft()}>生成草稿</button>}
        {generationError && <p role="alert">{generationError}</p>}
        {draft && <>
            <p role="status">{generateModel ? "文字模型已生成草稿" : "已根据原文生成草稿"}，请核对开场白和在场人物，再保存并试玩。</p>
            <label>开场对白<textarea ref={greetingField} className={field} value={draft.greeting} onChange={event => setDraft({...draft,greeting:event.target.value})} /></label>
            <label>我扮演谁<input className={field} value={draft.player} onChange={event => setDraft({...draft,player:event.target.value})} /></label>
            <fieldset className="grid gap-3">
                <legend>其他在场人物</legend>
                {assets.filter(asset => asset.name !== draft.name && !roster.some(item => item.id === asset.id) && !library.some(item => item.id === asset.id)).map(asset =>
                    <button type="button" key={asset.id} className="min-h-11" onClick={() => setDraft({...draft,npcs:[...roster,{...newNpc(asset.name),id:asset.id,persona:asset.persona}]})}>引用项目角色 {asset.name}</button>)}
                <p className="text-sm text-text-secondary">姓名、别称和性格供本剧本后续场景复用。保存后，已开始的场景保留原设定。</p>
                {library.filter(person => person.name !== draft.name && !roster.some(item => item.id === person.id)).map(person =>
                    <button type="button" className="min-h-11" key={person.id} onClick={() => setDraft({...draft,npcs:[...roster,sceneNpc(person)]})}>引用 {person.name}</button>)}
                {roster.map((person,index) => <fieldset key={person.id} className="grid gap-2 rounded border border-glass-border p-3">
                    <legend>NPC {index+1}</legend>
                    <label>姓名<input className={field} maxLength={24} value={person.name} onChange={event => updateNpc(person.id,{name:event.target.value})} /></label>
                    <label>别称（用顿号分隔）<input className={field} maxLength={80} value={person.aliases} onChange={event => updateNpc(person.id,{aliases:event.target.value})} /></label>
                    <label>性格与说话方式<textarea className={field} maxLength={1000} value={person.persona} onChange={event => updateNpc(person.id,{persona:event.target.value})} /></label>
                    <label>本场位置<input className={field} maxLength={60} value={person.location ?? ""} onChange={event => updateNpc(person.id,{location:event.target.value})} /></label>
                    <label>本场目标<textarea className={field} maxLength={240} value={person.goal ?? ""} onChange={event => updateNpc(person.id,{goal:event.target.value})} /></label>
                    <label>此人知道的事<textarea className={field} maxLength={500} value={person.knowledge} onChange={event => updateNpc(person.id,{knowledge:event.target.value})} /></label>
                    <label><input type="checkbox" checked={person.present} onChange={event => updateNpc(person.id,{present:event.target.checked})} /> 本场在场</label>
                    <button type="button" className="min-h-11" onClick={() => setDraft({...draft,npcs:roster.filter(item => item.id !== person.id)})}>移除 NPC {index+1}</button>
                </fieldset>)}
                <button type="button" className="min-h-11" onClick={() => setDraft({...draft,npcs:[...roster,newNpc("")]})}>添加 NPC</button>
                {invalid && <p role="alert">请填写姓名，姓名和别称不能重复或与主角重名。已有角色请从人物库引用。</p>}
            </fieldset>
            {draft.npcs?.map((npc,index) => npc.present && npc.goal?.trim() ? <label key={npc.id} className="flex min-h-11 items-center gap-2">
                <input type="checkbox" checked={npc.publicGoal === true} onChange={event => {
                    const publicGoal = event.target.checked;
                    setDraft({...draft, npcs:draft.npcs?.map((entry,position) => position === index ? {...entry, publicGoal} : entry)});
                }}/>向玩家公开{npc.name}的行动目标：{npc.goal}
            </label> : null)}
            {draft.facts.map((fact,i) => <div key={i}><blockquote>{fact.quote}</blockquote>
                <label className="flex min-h-11 items-center gap-2">
                    <input type="checkbox" checked={fact.public === true} onChange={event => {
                        const visible = event.target.checked;
                        setDraft({...draft, facts:draft.facts.map((entry,index) => index === i ? {...entry, public:visible} : entry)});
                    }}/>向玩家公开事实 {i+1} 的编辑内容（不附带原文）
                </label><label>角色可知事实 {i+1}<textarea className={field} value={fact.text} onChange={e => setDraft({...draft,facts:draft.facts.map((f,j)=>j===i?{...f,text:e.target.value}:f)})}/></label><button onClick={() => setDraft({...draft,facts:draft.facts.filter((_,j)=>j!==i)})}>移除此条</button></div>)}
            <button type="button" disabled={!draft.greeting.trim() || !draft.player.trim() || invalid} onClick={()=>onSave({...draft,scriptId:scriptId || openingId(),scriptName:scripts.get(scriptId) || scriptName.trim() || draft.source,id:openingId(),cast:[draft.name,...roster.filter(person => person.present).map(person => person.name.trim())].join("、"),facts:draft.facts.filter(f=>f.text.trim())})}>保存并试玩</button>
        </>}
        </div></fieldset></details>;
}

function DraftModels({busy,disabled,generate}:{busy:boolean;disabled:boolean;generate:(provider?:string)=>void}) {
    const {provider,setProvider,ready,selectorProps} = useOptimizerProvider();
    const options = selectorProps.options.filter(option => ["local_llm","llm","deepseek"].includes(option.id));
    const selected = options.find(option => option.id === provider) ?? options[0];
    return <div className="grid gap-2" aria-busy={busy}>
        <label>分镜文字模型<select className="block w-full rounded border border-glass-border bg-surface p-2" value={selected?.id || ""} disabled={!ready} onChange={event => {
            const option = options.find(item => item.id === event.target.value);
            if (option) setProvider(option.id);
        }}>{options.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}</select></label>
        {selectorProps.error && <button type="button" onClick={selectorProps.onRetry}>模型加载失败，点击重试</button>}
        <button type="button" className="min-h-11 rounded-lg bg-primary px-4 disabled:opacity-50" disabled={disabled || !ready || !selected || busy} onClick={() => generate(selected.id)}>{busy ? "正在生成草稿…" : "生成草稿"}</button>
        <button type="button" disabled={disabled || busy} onClick={() => generate()}>仅提取原文</button>
    </div>;
}
