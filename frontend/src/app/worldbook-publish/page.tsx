"use client";

import { useEffect, useState } from "react";
import { usePublisherAccess } from "@/components/layout/WorldBookLinks";
import { API_URL, authenticatedFetch, getApiKeyIdentity } from "@/lib/api";
import type { Opening } from "../tavern/AuthorOpening";

export default function WorldBookPublish() {
    const access = usePublisherAccess();
    const [rows, setRows] = useState<Opening[]>([]);
    const [selected, setSelected] = useState<Record<string, string>>({});
    const [results, setResults] = useState<Record<string, string>>({});
    const [confirmed, setConfirmed] = useState(false);
    const [busy, setBusy] = useState(false);
    const [owner, setOwner] = useState("");
    const [status, setStatus] = useState("正在读取本机草稿…");
    useEffect(() => {
        if (access !== "allowed") return;
        const identity = getApiKeyIdentity();
        const controller = new AbortController();
        async function load() {
            const response = await authenticatedFetch(`${API_URL}/agent/tavern/player`, {cache:"no-store", signal:controller.signal});
            if (!response.ok) throw new Error();
            const { player } = await response.json();
            if (!identity || identity !== getApiKeyIdentity() || typeof player !== "string" || !player) throw new Error();
            const data = JSON.parse(localStorage.getItem(`tavern.openings.v3.${player}`) || "[]");
            const drafts = data.filter((item: Opening) => item?.id && item.episodeId && item.scriptId && typeof item.source === "string" && typeof item.greeting === "string");
            if (controller.signal.aborted) return;
            setRows(drafts);
            setOwner(identity);
            setStatus(drafts.length ? "每集选择一个已保存版本。标题会公开，开场正文仅在此预览。" : "本机暂无已保存的剧集开场，请先前往世界书设计。");
        }
        load().catch(() => { if (!controller.signal.aborted) setStatus("草稿读取失败，请刷新重试。"); });
        return () => controller.abort();
    }, [access]);
    async function submit() {
        if (!confirmed || busy || !owner || owner !== getApiKeyIdentity()) return;
        setBusy(true);
        try {
            for (const row of rows) {
                const { episodeId, id } = row;
                if (!episodeId || !id || selected[episodeId] !== id) continue;
                if (owner !== getApiKeyIdentity()) break;
                try {
                    const response = await authenticatedFetch(`${API_URL}/platform-reference-library/candidates`, {
                        method:"POST", headers:{"Content-Type":"application/json"},
                        body:JSON.stringify({kind:"worldbook", episode_id:episodeId, work_title:row.scriptName || row.source, title:row.source, rights_confirmed:true, snapshot:row}),
                    });
                    if (!response.ok) throw new Error();
                    const result = await response.json();
                    if (!["candidate", "review", "active"].includes(result.status)) throw new Error();
                    setResults(previous => ({...previous, [id]:`第 ${result.revision} 版 · ${result.status === "active" ? "已上架" : "待审核"}`}));
                    setSelected(previous => ({...previous, [episodeId]:""}));
                } catch {
                    setResults(previous => ({...previous, [id]:"未确认提交成功，请核对剧集、权限和网络后重试。"}));
                }
            }
        } finally {
            setConfirmed(false);
            setBusy(false);
        }
    }
    return <main className="mx-auto max-w-3xl space-y-5 p-6">
        <nav className="flex justify-between"><a href="/">返回工作区</a>{access === "allowed" && <a href="/worldbook-design">世界书设计</a>}</nav>
        <h1 className="text-2xl font-semibold">世界书发布</h1>
        <p role="status">{access === "allowed" ? status : access === "loading" ? "正在核对权限…" : access === "error" ? "权限读取失败，请刷新重试。" : "当前账户没有素材发布权限。"}</p>
        {access === "allowed" && rows.length > 0 && <fieldset disabled={busy} className="space-y-4">
        {rows.map(row => <section key={row.id} className="rounded-lg border border-glass-border p-4">
            <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={selected[row.episodeId!] === row.id} onChange={event => {
                setSelected({...selected, [row.episodeId!]:event.target.checked ? row.id! : ""});
                setConfirmed(false);
            }}/>选择版本 · {row.source}</label>
            <details>
            <summary className="cursor-pointer">公开作品名：{row.scriptName || row.source} · 公开剧集名：{row.source}</summary>
            <p className="mt-3 whitespace-pre-wrap">{row.name}：{row.greeting}</p>
            </details><p role="status">{results[row.id!]}</p>
        </section>)}
        <label className="flex min-h-11 items-center gap-2"><input type="checkbox" checked={confirmed} onChange={event => setConfirmed(event.target.checked)}/>我确认有权发布所选内容</label>
        <button type="button" className="min-h-11 rounded-lg bg-primary px-4 disabled:opacity-50" disabled={!confirmed || !Object.values(selected).some(Boolean)} onClick={submit}>{busy ? "提交中…" : "提交素材审核"}</button>
        </fieldset>}
    </main>;
}
