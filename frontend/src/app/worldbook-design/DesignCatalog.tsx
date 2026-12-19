"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { BookOpen, MapPin } from "lucide-react";

type Series = {id:string; title:string};
type Episode = {id:string; title:string; episode_number?:number; characters?:{name:string}[]; props?:{name:string}[]; scenes?:{id:string;name:string;description?:string}[]};

export function DesignCatalog() {
    const [series,setSeries] = useState<Series[]>([]);
    const [selected,setSelected] = useState("");
    const [chapter,setChapter] = useState("");
    const [menu,setMenu] = useState(false);
    function route(book="",ep="") {
        const params=new URLSearchParams();
        if(book) params.set("book",book);
        if(ep) params.set("chapter",ep);
        const base = "/worldbook-design";
        return base+(params.size?"?"+params:"");
    }
    useEffect(()=>{
        const params=new URLSearchParams(location.search);
        const requested = params.get("book") || "";
        setSelected(requested === "wulin" ? "" : requested);
        setChapter(params.get("chapter") || "");
    },[]);
    const [episodes,setEpisodes] = useState<Episode[]>([]);
    const [status,setStatus] = useState("读取系列中…");
    const tile = "rounded-lg border border-glass-border bg-surface p-4 text-left aria-pressed:border-primary focus-visible:outline-primary";
    useEffect(() => {
        let active = true;
        Promise.allSettled([api.listSeries(), api.getProjects()]).then(([seriesResult, projectsResult]) => {
            const collections: Series[] = seriesResult.status === "fulfilled" ? seriesResult.value : [];
            const standalone = projectsResult.status === "fulfilled" ? projectsResult.value.filter((item: Episode & {series_id?:string; seriesId?:string}) => !item.series_id && !item.seriesId).map((item:Episode) => ({id:"project:"+item.id,title:item.title})) : [];
            const items = [...collections, ...standalone];
            if (!active) return;
            setSeries(items);
            setStatus(seriesResult.status === "rejected" || projectsResult.status === "rejected" ? "部分作品未能加载，请刷新重试。" : items.length ? "" : "当前工作区没有作品。");
        }).catch(() => {if (active) setStatus("无法读取系列，请从已登录的工作区进入。");});
        return () => {active=false;};
    }, []);
    useEffect(() => {
        if (!selected) return;
        let active=true;
        setStatus("读取集列表中…");
        (selected.startsWith("project:") ? api.getProject(selected.slice(8)).then(project => project.series_id ? [] : [project]) : api.getSeriesEpisodes(selected)).then((items:Episode[]) => {
            if (!active) return;
            setEpisodes(items);
            setStatus(items.length ? "" : "这个系列尚未添加集。");
        }).catch(() => {if(active) setStatus("集列表读取失败。");});
        return () => {active=false;};
    }, [selected]);
    const episode=episodes.find(ep=>ep.id===chapter);
    const book=series.find(b=>b.id===selected);
    return <main className="flex h-[100dvh] flex-col overflow-hidden md:flex-row">
        <button className="border-b p-3 text-left md:hidden" aria-expanded={menu} onClick={()=>setMenu(!menu)}>故事目录</button>
        <aside className={(menu?"block ":"hidden ")+"max-h-[45dvh] overflow-auto border-r border-glass-border bg-surface p-4 md:block md:max-h-full md:w-60 md:shrink-0"}>
            <a href="/">返回 Garage</a><nav className="mt-6 grid gap-3" aria-label="故事目录"><a href={route()}>全部故事</a>
            {series.map(b=><div key={b.id}><a href={route(b.id)}>{b.title}</a>{b.id===selected&&episodes.map(ep=><a key={ep.id} className="block py-1 pl-4 text-sm" href={route(b.id,ep.id)}>{ep.title}</a>)}</div>)}</nav>
        </aside>
        <div className="min-w-0 flex-1 space-y-5 overflow-y-auto p-5 md:p-8">
        <nav aria-label="当前位置"><a href={route()}>互动故事</a>{book && <> / <a href={route(book.id)}>{book.title}</a></>}{episode && " / "+episode.title}</nav>
        <h1 className="text-2xl font-semibold">{episode?.title || book?.title || "我的故事"}</h1>
        {!selected && <div className="grid gap-3 sm:grid-cols-2">{series.map(s=><a key={s.id} className={tile} href={route(s.id)}><BookOpen size={20}/>{s.title}</a>)}</div>}
        {status && <p role="status">{status}</p>}
        {selected && !chapter && <div className="grid gap-3 sm:grid-cols-2">{episodes.map(ep=><a className={tile} key={ep.id} href={route(selected,ep.id)}>{ep.episode_number ? "第 "+ep.episode_number+" 集 · " : ""}{ep.title}</a>)}</div>}
        {episode && <section className={tile}>
            <h2 className="font-semibold">{book?.title} · 世界书</h2>
            <p>人物：{episode.characters?.map(person=>person.name).join("、") || "暂无角色"}</p>
            <p>场景：{episode.scenes?.map(scene=>scene.name).join("、") || "暂无场景"}</p>
            <p>道具：{episode.props?.map(prop=>prop.name).join("、") || "暂无道具"}</p>
        </section>}
        {episode && <div className="grid gap-3 sm:grid-cols-2">{episode.scenes?.map(s=><a key={s.id} className={tile} href={"/tavern?"+new URLSearchParams({storySeries:selected,storyEpisode:chapter,storyScene:s.id})}><MapPin size={18}/>{s.name}</a>)}<a className={tile} href={"/tavern?"+new URLSearchParams({storySeries:selected,storyEpisode:chapter})}>从本集原文创建开场</a></div>}
</div></main>;
}
