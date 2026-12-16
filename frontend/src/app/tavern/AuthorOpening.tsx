"use client";

import { useEffect, useState } from "react";
import { scriptLibrary, sceneNpc, type ScriptNpc } from "./scriptLibrary";
import { api } from "@/lib/api";

export const sample = "暮色四合，晚风萧瑟，青溪镇长街之上，双剑对峙的锋芒渐渐收敛。苏砚手腕轻转，长剑收势，侧身后撤，稳稳落地，周身气息归于平静，无半分波澜。江灼剑锋微顿，寒芒敛去，持剑而立，明艳的眉眼间依旧带着几分桀骜与不服。\n方才一番交手，二人皆未尽全力，却已然摸清彼此底蕴。江灼收剑入鞘，嗤笑一声，语气带着几分嘲弄：“原来雪痕客也只会被动防守，不敢主动出手？是武功不济，还是心有怯懦？这般畏手畏脚，也配称江湖侠客？”\n苏砚神色淡然，无半分恼怒，淡淡回道：“出手分对错，争锋论正邪。你我无冤无仇，何须拼个你死我活？江湖纷争本就不休，何苦徒增杀戮。”\n这番温润沉稳的言语，落在性情炽烈的江灼耳中，只觉虚伪迂腐。她半生混迹江湖，见惯了人心险恶、伪善假面，深知江湖从不是非黑即白，所谓正邪道义，大多是强者用来束缚弱者的借口。她冷笑应声：“满口仁义道德，最是虚伪。江湖之人，要么杀人，要么被杀，你这般优柔寡断，活不过三载。”\n二人理念相悖，言语交锋，互不认同，却偏偏对彼此的武功心生认可。一番争执过后，谁也不肯退让，却也不愿再无端缠斗。江灼转身便走，红衣猎猎，带着一身孤傲决绝，踏步离开。苏砚静静伫立原地，看着她远去的背影，眸光微动，心中暗自感慨，世人误传，果然害人不浅。";
export type { ScriptNpc } from "./scriptLibrary";
export function npcNames(npc: Pick<ScriptNpc, "name" | "aliases">) {
    return [npc.name, ...npc.aliases.split(/[、，,]/)].map(value => value.trim()).filter(Boolean);
}
export type Opening = {
    id?: string; scriptId?: string; scriptName?: string; npcs?: ScriptNpc[];
    source: string; excerpt: string; name: string; player: string; cast: string;
    greeting: string; facts: { quote: string; text: string }[];
};

export function AuthorOpening({ onSave, current, openings }: { openings: Opening[]; current?: Opening; onSave: (draft: Opening) => void }) {
    const [projectId, setProjectId] = useState("");
    const [assets, setAssets] = useState<{id:string; name:string}[]>([]);
    const [assetStatus, setAssetStatus] = useState("");
    const [seriesId, setSeriesId] = useState("");
    const [selected, setSelected] = useState("");
    const [scriptName, setScriptName] = useState("");
    const scriptId = seriesId || selected;
    const scripts = new Map(openings.flatMap(item => item.scriptId && item.scriptName ? [[item.scriptId,item.scriptName] as const] : []));
    const library = scriptLibrary(openings, scriptId);
    const [source, setSource] = useState("武林传·苍桐 60集完整版 · 第2集长街收剑");
    const [excerpt, setExcerpt] = useState(sample);
    const [name, setName] = useState("江灼");
    const [draft, setDraft] = useState<Opening | null>(null);
    const [importStatus, setImportStatus] = useState("");
    const [expanded, setExpanded] = useState(false);
    useEffect(() => {
        const params = new URLSearchParams(location.search);
        setProjectId(params.get("projectId") || params.get("project") || "");
        const series = params.get("storySeries"), episode = params.get("storyEpisode");
        if (!series || !episode) return;
        setSeriesId("series:" + series);
        setScriptName("剧集 " + series);
        let active = true;
        setExpanded(true); setSource(""); setExcerpt(""); setName("");
        setImportStatus("读取本集原文中…");
        api.getSeriesEpisodes(series).then(items => {
            if (!active) return;
            const ep = items.find((item:{id:string}) => item.id === episode);
            const sceneId=params.get("storyScene");
            const scene=ep?.scenes?.find((s:{id:string})=>s.id===sceneId);
            const text=sceneId ? scene?.description : ep?.originalText;
            setSource([ep?.title,scene?.name].filter(Boolean).join(" · "));
            setExcerpt(text || "");
            setImportStatus(text ? "" : "未取得场次原文，可手动填写。");
        }).catch(() => {if(active) setImportStatus("读取本集失败，可返回互动故事重试。");});
        return () => {active=false;};
    }, []);
    const field = "block w-full border border-glass-border rounded bg-surface p-2";
    const roster = draft?.npcs ?? [];
    const names = [name.trim(), ...roster.flatMap(npcNames)];
    const unused = library.filter(person => !roster.some(item => item.id === person.id));
    const invalid = roster.some(person => !person.name.trim() || unused.some(other => npcNames(other).some(alias => npcNames(person).includes(alias)))) || new Set(names).size !== names.length;
    function updateNpc(id: string, changes: Partial<ScriptNpc>) {
        if (draft) setDraft({...draft, npcs: roster.map(person => person.id === id ? {...person,...changes} : person)});
    }
    function newNpc(label: string): ScriptNpc {
        return {id:crypto.randomUUID(), name:label, aliases:"", persona:"", knowledge:"", present:true};
    }
    function generate() {
        const paragraphs = excerpt.trim().split(/\n+/).map(s => s.trim()).filter(Boolean);
        const labels = paragraphs.map(line => line.match(/^([^\s：:，。！？]{1,12})[：:]/)?.[1]);
        const npcs = Array.from(new Set(labels)).filter((label): label is string => !!label && ![name.trim(),"旁白","玩家"].includes(label)).map(label => {
            const known = library.find(person => npcNames(person).includes(label));
            return known ? sceneNpc(known) : newNpc(label);
        });
        const speech = paragraphs.find(line => line.includes(name.trim()) && line.includes("：“"));
        setDraft({ source: source.trim(), excerpt, name: name.trim(), cast: name.trim(), npcs, player: excerpt === sample ? "街边见证人" : "访客",
            greeting: speech?.match(/：“([^”]+)”/)?.[1] || "",
            facts: paragraphs.map(quote => ({quote, text: quote})) });
    }
    return <details open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)} className="rounded-lg border border-glass-border px-3"><summary className="cursor-pointer py-3">剧本 NPC 人物库</summary>
        <p className="text-sm text-text-secondary">选择剧本查看人物，或从剧本生成试玩。生成草稿后可添加 NPC。</p>
        {importStatus && <p role="status">{importStatus}</p>}
        <div className="grid gap-3 py-3">
        {!seriesId && <label>剧本人物库<select className={field} value={selected} onChange={event => {
            setSelected(event.target.value); setScriptName(scripts.get(event.target.value) ?? ""); setDraft(null);
        }}><option value="">新建剧本</option>{Array.from(scripts, ([id,title]) => <option key={id} value={id}>{title}</option>)}</select></label>}
        <label>剧本名称<input className={field} value={scriptName} placeholder="默认使用场次标题" disabled={!!selected || scripts.has(seriesId)} onChange={event => setScriptName(event.target.value)} /></label>
        {library.length > 0 ? <ul className="space-y-2">{library.map(person => <li className="break-words rounded bg-surface p-2" key={person.id}>
            <strong>{person.name}</strong>{person.aliases && <span> · {person.aliases}</span>}<p className="text-sm">{person.persona}</p>
        </li>)}</ul> : <p className="text-sm text-text-secondary">当前剧本暂无已保存的 NPC。</p>}
        {current && (!seriesId || current.scriptId === seriesId) && <button type="button" onClick={() => {
            setSelected(current.scriptId ?? ""); setScriptName(current.scriptName ?? current.source);
            setSource(current.source); setExcerpt(current.excerpt); setName(current.name);
            setDraft({...current, npcs:current.npcs ?? current.cast.split(/[、，,]/).map(value => value.trim()).filter(value => value && value !== current.name).map(newNpc)});
        }}>载入当前开场并另存新版</button>}
        <label>剧本版本与场次<input className={field} value={source} onChange={e => {setSource(e.target.value); setDraft(null);}} /></label>
        <label>场次原文<textarea className={field} rows={5} maxLength={12000} value={excerpt} onChange={e => {setExcerpt(e.target.value); setDraft(null);}} /></label>
        <label>AI 扮演的角色<input className={field} value={name} onChange={e => {setName(e.target.value); setDraft(null);}} /></label>
        <button disabled={!source.trim() || !name.trim() || !excerpt.includes(name.trim())} onClick={generate}>生成草稿</button>
        {draft && <>
            <fieldset className="grid gap-3">
                <legend>本场 NPC</legend>
                <label>项目 ID<input className={field} value={projectId} onChange={event => {setProjectId(event.target.value); setAssets([]); setAssetStatus("");}} disabled={assetStatus === "读取中…"} /></label>
                <button type="button" className="min-h-11" disabled={!projectId.trim() || assetStatus === "读取中…"} onClick={async () => {
                    setAssetStatus("读取中…");
                    setAssets([]);
                    try {
                        const index = await api.getAssetReferenceIndex(projectId.trim());
                        const entries = index.assets.filter(item => item.asset_type === "character" && item.name?.trim()).map(item => ({
                            id:JSON.stringify([projectId.trim(),item.source_scope,item.asset_id]), name:item.name!.trim(),
                        }));
                        setAssets(entries);
                        setAssetStatus(entries.length ? "选择角色后可编辑本场设定。" : "项目暂无角色。");
                    } catch { setAssetStatus("读取失败，请核对项目 ID 后重试。"); }
                }}>读取项目角色</button>
                {assetStatus && <p role="status">{assetStatus}</p>}
                {assets.filter(asset => asset.name !== draft.name && !roster.some(item => item.id === asset.id) && !library.some(item => item.id === asset.id)).map(asset =>
                    <button type="button" key={asset.id} className="min-h-11" onClick={() => setDraft({...draft,npcs:[...roster,{...newNpc(asset.name),id:asset.id}]})}>引用项目角色 {asset.name}</button>)}
                <p className="text-sm text-text-secondary">姓名、别称和性格供本剧本后续场景复用。保存后，已开始的场景保留原设定。</p>
                {library.filter(person => person.name !== draft.name && !roster.some(item => item.id === person.id)).map(person =>
                    <button type="button" className="min-h-11" key={person.id} onClick={() => setDraft({...draft,npcs:[...roster,sceneNpc(person)]})}>引用 {person.name}</button>)}
                {roster.map((person,index) => <fieldset key={person.id} className="grid gap-2 rounded border border-glass-border p-3">
                    <legend>NPC {index+1}</legend>
                    <label>姓名<input className={field} maxLength={24} value={person.name} onChange={event => updateNpc(person.id,{name:event.target.value})} /></label>
                    <label>别称（用顿号分隔）<input className={field} maxLength={80} value={person.aliases} onChange={event => updateNpc(person.id,{aliases:event.target.value})} /></label>
                    <label>性格与说话方式<textarea className={field} maxLength={300} value={person.persona} onChange={event => updateNpc(person.id,{persona:event.target.value})} /></label>
                    <label>本场位置<input className={field} maxLength={60} value={person.location ?? ""} onChange={event => updateNpc(person.id,{location:event.target.value})} /></label>
                    <label>本场目标<textarea className={field} maxLength={240} value={person.goal ?? ""} onChange={event => updateNpc(person.id,{goal:event.target.value})} /></label>
                    <label>此人知道的事<textarea className={field} maxLength={500} value={person.knowledge} onChange={event => updateNpc(person.id,{knowledge:event.target.value})} /></label>
                    <label><input type="checkbox" checked={person.present} onChange={event => updateNpc(person.id,{present:event.target.checked})} /> 本场在场</label>
                    <button type="button" className="min-h-11" onClick={() => setDraft({...draft,npcs:roster.filter(item => item.id !== person.id)})}>移除 NPC {index+1}</button>
                </fieldset>)}
                <button type="button" className="min-h-11" onClick={() => setDraft({...draft,npcs:[...roster,newNpc("")]})}>添加 NPC</button>
                {invalid && <p role="alert">请填写姓名，姓名和别称不能重复或与主角重名。已有角色请从人物库引用。</p>}
            </fieldset>
            {([["player","我的身份"],["greeting","开场对白"]] as const).map(([key,label]) => <label key={key}>{label}<textarea className={field} value={draft[key]} onChange={e => setDraft({...draft,[key]:e.target.value})} /></label>)}
            {draft.facts.map((fact,i) => <div key={i}><blockquote>{fact.quote}</blockquote><label>角色可知事实 {i+1}<textarea className={field} value={fact.text} onChange={e => setDraft({...draft,facts:draft.facts.map((f,j)=>j===i?{...f,text:e.target.value}:f)})}/></label><button onClick={() => setDraft({...draft,facts:draft.facts.filter((_,j)=>j!==i)})}>移除此条</button></div>)}
            <button disabled={!draft.greeting.trim() || !draft.player.trim() || invalid} onClick={()=>onSave({...draft,scriptId:scriptId || crypto.randomUUID(),scriptName:scripts.get(scriptId) || scriptName.trim() || draft.source,id:crypto.randomUUID(),cast:[draft.name,...roster.filter(person => person.present).map(person => person.name.trim())].join("、"),facts:draft.facts.filter(f=>f.text.trim())})}>保存并试玩</button>
        </>}
        </div></details>;
}
