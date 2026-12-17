"use client";

import { useEffect, useState } from "react";
import { api, authenticatedFetch, API_URL, getApiKeyIdentity } from "@/lib/api";

type Episode = { id: string; title: string; number: number; revision: number };
type Work = { id: string; title: string; episodes: Episode[] };

export default function InteractiveStory() {
    const [game, setGame] = useState<{episode:string; title:string; version:string; player:string; name:string; greeting:string; turns:{question:string; reply:string}[]}|null>(null);
    const [question, setQuestion] = useState("");
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState("");
    async function play(episode:string, message?:string) {
        if (busy) return;
        const owner = getApiKeyIdentity();
        setBusy(true);
        setError("");
        try {
            const endpoint = message ? "chat/published" : `saves/${encodeURIComponent(episode)}/open`;
            const response = await authenticatedFetch(`${API_URL}/agent/tavern/${endpoint}`, {
                method:"POST", headers:{"Content-Type":"application/json"},
                body: message ? JSON.stringify({episode,version:game?.version,question:message}) : undefined,
            });
            if (!response.ok) throw new Error();
            const state = await response.json();
            if (owner !== getApiKeyIdentity()) return;
            setGame({...state,episode});
            setQuestion("");
        } catch { setError("无法确认进度，请重新读取存档。"); }
        finally { setBusy(false); }
    }
    const [works, setWorks] = useState<Work[]>([]);
    const [selected, setSelected] = useState("");
    const [status, setStatus] = useState("正在读取已发布故事…");
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        let active = true;
        const identity = getApiKeyIdentity();
        setSelected(new URLSearchParams(location.search).get("book") || "");
        setWorks([]);
        setStatus("正在读取已发布故事…");
        const reload = () => { setGame(null); setQuestion(""); setAttempt(value => value + 1); };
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
            setStatus(groups.size ? "" : "暂无已发布故事。");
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
        <h1 className="text-2xl font-semibold">{current?.title || "互动故事"}</h1>
        {status && <p role="status">{status}</p>}
        {status.includes("失败") && <button className="min-h-11" onClick={() => setAttempt(value => value + 1)}>重新加载</button>}
        {!status && selected && !current && <p>这部故事暂不可用。</p>}
        {!selected && <div className="grid gap-3 sm:grid-cols-2">{works.map(work => <a className={tile} key={work.id} href={"/interactive-story?book=" + encodeURIComponent(work.id)}>
            <h2 className="font-semibold">{work.title}</h2><p>已发布 {work.episodes.length} 集</p>
        </a>)}</div>}
        {error && <p role="alert">{error}</p>}
        {game && <section className="space-y-4">
            <h2>{game.title} · 你的身份：{game.player}</h2>
            <p>{game.name}：{game.greeting}</p>
            {game.turns.map((turn,index) => <div key={index} className={tile}><p>我：{turn.question}</p><p>{game.name}：{turn.reply}</p></div>)}
            <form onSubmit={event => {event.preventDefault(); if (question.trim()) void play(game.episode,question.trim());}}>
                <input aria-label="对话" className="w-full rounded border p-3 bg-transparent" disabled={busy} maxLength={1600} value={question} onChange={event => setQuestion(event.target.value)} />
                <button className="min-h-11 px-4" disabled={busy || !question.trim()}>发送</button>
                <button type="button" disabled={busy} onClick={() => play(game.episode)}>重新读取存档</button>
            </form>
        </section>}
        {current && !game && <ol className="space-y-3">{current.episodes.map(episode => <li key={episode.id} className={tile}>
            <button className="float-right min-h-11 px-3" disabled={busy} onClick={() => play(episode.id)}>开始 / 继续</button>
            {episode.number > 0 && <span>第 {episode.number} 集 · </span>}{episode.title} <small>第 {episode.revision} 版</small>
        </li>)}</ol>}
    </main>;
}
