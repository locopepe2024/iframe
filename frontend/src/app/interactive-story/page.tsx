"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";

type Series = {id:string; title:string};
type Episode = {id:string; title:string; episode_number?:number; originalText?:string};

export default function InteractiveStory() {
    const [series,setSeries] = useState<Series[]>([]);
    const [selected,setSelected] = useState("");
    const [episodes,setEpisodes] = useState<Episode[]>([]);
    const [status,setStatus] = useState("读取系列中…");
    useEffect(() => {
        let active = true;
        api.listSeries().then((items:Series[]) => {
            if (!active) return;
            setSeries(items);
            setSelected(items[0]?.id || "");
            setStatus(items.length ? "" : "当前工作区没有系列。");
        }).catch(() => {if (active) setStatus("无法读取系列，请从已登录的工作区进入。");});
        return () => {active=false;};
    }, []);
    useEffect(() => {
        if (!selected) return;
        let active=true;
        setStatus("读取集列表中…");
        api.getSeriesEpisodes(selected).then((items:Episode[]) => {
            if (!active) return;
            setEpisodes(items);
            setStatus(items.length ? "" : "这个系列尚未添加集。");
        }).catch(() => {if(active) setStatus("集列表读取失败。");});
        return () => {active=false;};
    }, [selected]);
    return <main className="mx-auto h-[100dvh] max-w-3xl space-y-5 overflow-auto p-5">
        <a href="/">返回 Garage</a><h1 className="text-2xl font-semibold">互动故事</h1>
        <label className="flex items-center gap-3">系列<select className="min-w-0 rounded border bg-surface p-2" value={selected} onChange={e=>{setEpisodes([]);setSelected(e.target.value);}}>
            {series.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}
        </select></label>
        {status && <p role="status">{status}</p>}
        {episodes.map(ep=><article className="flex flex-wrap items-center justify-between gap-2 border-t py-3" key={ep.id}>
            <span>第 {ep.episode_number || "?"} 集 · {ep.title}</span>
            <a href={"/tavern?"+new URLSearchParams({storySeries:selected,storyEpisode:ep.id}).toString()}>从本集创建开场</a>
        </article>)}
        <a className="block" href="/tavern">试玩青溪镇酒馆</a>
    </main>;
}
