"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export const sample = "暮色四合，晚风萧瑟，青溪镇长街之上，双剑对峙的锋芒渐渐收敛。苏砚手腕轻转，长剑收势，侧身后撤，稳稳落地，周身气息归于平静，无半分波澜。江灼剑锋微顿，寒芒敛去，持剑而立，明艳的眉眼间依旧带着几分桀骜与不服。\n方才一番交手，二人皆未尽全力，却已然摸清彼此底蕴。江灼收剑入鞘，嗤笑一声，语气带着几分嘲弄：“原来雪痕客也只会被动防守，不敢主动出手？是武功不济，还是心有怯懦？这般畏手畏脚，也配称江湖侠客？”\n苏砚神色淡然，无半分恼怒，淡淡回道：“出手分对错，争锋论正邪。你我无冤无仇，何须拼个你死我活？江湖纷争本就不休，何苦徒增杀戮。”\n这番温润沉稳的言语，落在性情炽烈的江灼耳中，只觉虚伪迂腐。她半生混迹江湖，见惯了人心险恶、伪善假面，深知江湖从不是非黑即白，所谓正邪道义，大多是强者用来束缚弱者的借口。她冷笑应声：“满口仁义道德，最是虚伪。江湖之人，要么杀人，要么被杀，你这般优柔寡断，活不过三载。”\n二人理念相悖，言语交锋，互不认同，却偏偏对彼此的武功心生认可。一番争执过后，谁也不肯退让，却也不愿再无端缠斗。江灼转身便走，红衣猎猎，带着一身孤傲决绝，踏步离开。苏砚静静伫立原地，看着她远去的背影，眸光微动，心中暗自感慨，世人误传，果然害人不浅。";
export type Opening = {
    source: string; excerpt: string; name: string; player: string; cast: string;
    greeting: string; facts: { quote: string; text: string }[];
};

export function AuthorOpening({ onSave }: { onSave: (draft: Opening) => void }) {
    const [source, setSource] = useState("武林传·苍桐 60集完整版 · 第2集长街收剑");
    const [excerpt, setExcerpt] = useState(sample);
    const [name, setName] = useState("江灼");
    const [draft, setDraft] = useState<Opening | null>(null);
    const [importStatus, setImportStatus] = useState("");
    const [expanded, setExpanded] = useState(false);
    useEffect(() => {
        const params = new URLSearchParams(location.search);
        const series = params.get("storySeries"), episode = params.get("storyEpisode");
        if (!series || !episode) return;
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
    function generate() {
        const paragraphs = excerpt.trim().split(/\n+/).map(s => s.trim()).filter(Boolean);
        const cast = ["江灼", "苏砚", "玄宸阁探子", name.trim()].filter((n,i,a) => excerpt.includes(n) && a.indexOf(n) === i);
        const speech = paragraphs.find(line => line.includes(name.trim()) && line.includes("：“"));
        setDraft({ source: source.trim(), excerpt, name: name.trim(), cast: cast.join("、"), player: "街边见证人",
            greeting: speech?.match(/：“([^”]+)”/)?.[1] || "",
            facts: paragraphs.map(quote => ({quote, text: quote})) });
    }
    return <details open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)} className="border-y border-glass-border py-3"><summary>从剧本生成试玩</summary>
        {importStatus && <p role="status">{importStatus}</p>}
        <div className="grid gap-3 py-3">
        <label>剧本版本与场次<input className={field} value={source} onChange={e => {setSource(e.target.value); setDraft(null);}} /></label>
        <label>场次原文<textarea className={field} rows={5} maxLength={12000} value={excerpt} onChange={e => {setExcerpt(e.target.value); setDraft(null);}} /></label>
        <label>AI 扮演的角色<input className={field} value={name} onChange={e => {setName(e.target.value); setDraft(null);}} /></label>
        <button disabled={!source.trim() || !name.trim() || !excerpt.includes(name.trim())} onClick={generate}>生成草稿</button>
        {draft && <>
            {([["cast","在场人物"],["player","我的身份"],["greeting","开场对白"]] as const).map(([key,label]) => <label key={key}>{label}<textarea className={field} value={draft[key]} onChange={e => setDraft({...draft,[key]:e.target.value})} /></label>)}
            {draft.facts.map((fact,i) => <div key={i}><blockquote>{fact.quote}</blockquote><label>角色可知事实 {i+1}<textarea className={field} value={fact.text} onChange={e => setDraft({...draft,facts:draft.facts.map((f,j)=>j===i?{...f,text:e.target.value}:f)})}/></label><button onClick={() => setDraft({...draft,facts:draft.facts.filter((_,j)=>j!==i)})}>移除此条</button></div>)}
            <button disabled={!draft.greeting.trim() || !draft.player.trim() || !draft.cast.trim()} onClick={()=>onSave({...draft,facts:draft.facts.filter(f=>f.text.trim())})}>保存并试玩</button>
        </>}
        </div></details>;
}
