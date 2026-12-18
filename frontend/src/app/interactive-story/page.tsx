"use client";

import { useEffect, useState } from "react";
import { api, getApiKeyIdentity } from "@/lib/api";

type Episode = { id: string; title: string; number: number; revision: number };
type Work = { id: string; title: string; episodes: Episode[] };

const wulinScenes = [
    { title: "青溪镇酒馆 · 主题试玩", href: "/tavern" },
    { title: "江灼 · 交手前", href: "/tavern#before" },
    { title: "江灼 · 交手后", href: "/tavern#after" },
    { title: "玄宸阁探子 · 屋檐密谈", href: "/tavern#scout" },
];

export default function InteractiveStory() {
    const [works, setWorks] = useState<Work[]>([]);
    const [selected, setSelected] = useState("");
    const [status, setStatus] = useState("正在读取已发布故事…");
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        let active = true;
        const identity = getApiKeyIdentity();
        const book = new URLSearchParams(location.search).get("book") || "";
        setSelected(book === "wulin" && process.env.NEXT_PUBLIC_DISABLE_WULIN === "true" ? "" : book);
        setWorks([]);
        if (book === "wulin" && process.env.NEXT_PUBLIC_DISABLE_WULIN !== "true") {
            setStatus("");
            return;
        }
        setStatus("正在读取已发布故事…");
        const reload = () => { setAttempt(value => value + 1); };
        window.addEventListener("iframe:workspace-identity-changed", reload);
        api.getPlatformReferenceLibrary("", "worldbook").then(catalog => {
            if (!active || identity !== getApiKeyIdentity()) return;
            const groups = new Map<string, Work>();
            for (const item of catalog.resources) {
                if (item.kind !== "worldbook" || item.status !== "active" || typeof item.work_key !== "string" || typeof item.episode_key !== "string") continue;
                const work: Work = groups.get(item.work_key) ?? {
                    id: item.work_key, title: typeof item.work_title === "string" ? item.work_title : item.title, episodes: [],
                };
                const previous = work.episodes.find(episode => episode.id === item.episode_key);
                if (previous && previous.revision >= item.revision) continue;
                work.episodes = work.episodes.filter(episode => episode.id !== item.episode_key);
                work.episodes.push({id:item.episode_key, title:item.title, number:Number(item.episode_number) || 0, revision:item.revision});
                groups.set(work.id, work);
            }
            for (const work of Array.from(groups.values())) work.episodes.sort((left, right) => left.number - right.number || left.title.localeCompare(right.title));
            setWorks(Array.from(groups.values()));
            setStatus("");
        }).catch(() => { if (active) setStatus("故事目录读取失败，请重试。"); });
        return () => {
            active = false;
            window.removeEventListener("iframe:workspace-identity-changed", reload);
        };
    }, [attempt]);
    const current = works.find(work => work.id === selected);
    const tile = "rounded-lg border border-glass-border bg-surface p-4";
    return <main className="mx-auto max-w-5xl space-y-5 p-5 md:p-8">
        <nav className="flex gap-5"><a href="/">返回工作区</a><a href="/interactive-story">全部故事</a></nav>
        <h1 className="text-2xl font-semibold">{selected === "wulin" ? "武林传" : current?.title || "选择故事"}</h1>
        {status && <p role="status">{status}</p>}
        {status.includes("失败") && <button className="min-h-11" onClick={() => setAttempt(value => value + 1)}>重新加载</button>}
        {selected === "wulin" && <ol className="space-y-3">{wulinScenes.map(scene => <li key={scene.href}>
            <a className={`${tile} block hover:bg-hover-bg`} href={scene.href}>{scene.title}</a>
        </li>)}</ol>}
        {!status && selected && selected !== "wulin" && !current && <p>这部故事暂不可用。</p>}
        {!selected && <div className="grid gap-3 sm:grid-cols-2">{works.map(work => <a className={tile} key={work.id} href={"/interactive-story?book=" + encodeURIComponent(work.id)}>
            <h2 className="font-semibold">{work.title}</h2><p>已发布 {work.episodes.length} 集</p>
        </a>)}
            {process.env.NEXT_PUBLIC_DISABLE_WULIN !== "true" && <a className={tile} href="/interactive-story?book=wulin">
                <h2 className="font-semibold">武林传</h2><p>青溪镇酒馆 · 主题试玩</p>
            </a>}
        </div>}
        {current && <ol className="space-y-3">{current.episodes.map(episode => <li key={episode.id} className={tile}>
            <a className="float-right min-h-11 px-3" href={"/tavern?" + new URLSearchParams({book:current.id, published:episode.id})}>开始 / 继续</a>
            {episode.number > 0 && <span>第 {episode.number} 集 · </span>}{episode.title}
        </li>)}</ol>}
    </main>;
}
