"use client";
import { useEffect, useState } from "react";
import { api, getApiKeyIdentity } from "@/lib/api";
import { BookOpen, MapPin, UserRound, Users } from "lucide-react";

type Series = {id:string; title:string};
type Episode = {id:string; title:string; episode_number?:number; originalText?:string};

export default function InteractiveStory() {
    const [series,setSeries] = useState<Series[]>([]);
    const [selected,setSelected] = useState("");
    const [episodes,setEpisodes] = useState<Episode[]>([]);
    const [status,setStatus] = useState("读取系列中…");
    const [opening,setOpening] = useState("after");
    const [player,setPlayer] = useState("街边见证人");
    const [companion,setCompanion] = useState("");
    const tile = "rounded-lg border border-glass-border bg-surface p-4 text-left aria-pressed:border-primary focus-visible:outline-primary";
    const scenes = [["before","长街初遇"],["after","长街收剑"],["scout","屋檐密谈"]];
    useEffect(()=>{
        try {
            const data=JSON.parse(localStorage.getItem("story.party."+ (getApiKeyIdentity() || "guest")) || "null");
            if(typeof data?.player==="string") setPlayer(data.player);
            if(typeof data?.companion==="string") setCompanion(data.companion);
        } catch {}
    },[]);
    function play(){
        const party={player:player.trim(),companion:companion.trim()};
        try {
            localStorage.setItem("story.party."+ (getApiKeyIdentity() || "guest"),JSON.stringify(party));
            sessionStorage.setItem("story.active."+ (getApiKeyIdentity() || "guest"),JSON.stringify(party));
        } catch {setStatus("无法保存本次角色设置。");return;}
        window.location.assign("/tavern?party=1#"+opening);
    }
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
        <h2>我的故事</h2><div className="grid gap-3 sm:grid-cols-2">{series.map(s=><button key={s.id} className={tile} aria-pressed={s.id===selected} onClick={()=>{if(selected!==s.id){setEpisodes([]);setSelected(s.id);}}}><BookOpen size={20}/>{s.title}</button>)}</div>
        {status && <p role="status">{status}</p>}
        {episodes.map(ep=><article className="flex flex-wrap items-center justify-between gap-2 border-t py-3" key={ep.id}>
            <span>第 {ep.episode_number || "?"} 集 · {ep.title}</span>
            <a href={"/tavern?"+new URLSearchParams({storySeries:selected,storyEpisode:ep.id}).toString()}>从本集创建开场</a>
        </article>)}
        <h2 className="text-xl">武林传 · 青溪镇酒馆</h2>
        <div className="grid gap-3 sm:grid-cols-3">{scenes.map(([id,title])=><button key={id} className={tile} aria-pressed={opening===id} onClick={()=>setOpening(id)}><MapPin size={18}/>{title}</button>)}</div>
        <div className="grid gap-3 sm:grid-cols-2">
        <label className={tile}><UserRound size={20}/>我的角色<input className="mt-2 w-full bg-transparent" maxLength={40} value={player} onChange={e=>setPlayer(e.target.value)}/></label>
        <label className={tile}><Users size={20}/>虚拟伴侣<input className="mt-2 w-full bg-transparent" maxLength={40} placeholder="独自进入，或填写同行者姓名" value={companion} onChange={e=>setCompanion(e.target.value)}/></label>
        </div>
        <p>我：{player} · 同行：{companion.trim() || "无"} · 在场：{opening==="scout"?"玄宸阁探子":"江灼、苏砚"}</p>
        <button className="rounded-lg bg-primary px-4 py-2" disabled={!player.trim()} onClick={play}>开始试玩</button>
    </main>;
}
