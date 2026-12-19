import { useState } from "react";
import type { Opening } from "./AuthorOpening";

export type StoryParty = { player: string };

export function PublishedIdentity({opening, owner, onStart}: {
    opening: Opening; owner: string; onStart: (party: StoryParty) => void;
}) {
    const key = JSON.stringify(["tavern.identity",owner,opening.id]);
    const original = {player:opening.player.trim()};
    const [party, setParty] = useState<StoryParty>(() => {
        try {
            const last = JSON.parse(localStorage.getItem(key) || "null");
            if (typeof last?.player === "string") return {player:last.player};
        } catch {}
        return original;
    });
    const player = party.player.trim();
    const roles = [opening.name, ...(opening.npcs || []).map(person => person.name)].map(name => name.trim());
    const conflict = roles.includes(player);
    const invalid = !player || conflict || (player.length > 40 && player !== original.player);
    return <main className="mx-auto max-w-lg space-y-5 p-5">
        <a href={"/interactive-story?book=" + encodeURIComponent(opening.scriptId || "")}>返回故事目录</a>
        <h1 className="text-2xl font-semibold">选择你的身份</h1>
        <p>{opening.source} · 对话角色：{opening.name}</p>
        <form className="space-y-4" onSubmit={event => {
            event.preventDefault();
            if (invalid) return;
            const selection = {player};
            try { localStorage.setItem(key, JSON.stringify(selection)); } catch {}
            onStart(selection);
        }}>
            <button type="button" className="min-h-11 underline" onClick={() => setParty(original)}>使用剧本身份：{original.player}</button>
            <label className="block">我的角色<input required className="mt-2 block min-h-11 w-full rounded-lg border bg-transparent px-3" maxLength={40} value={party.player} onChange={event => setParty({...party,player:event.target.value})}/></label>
            {conflict && <p role="alert">请选择与剧中角色不同的身份。</p>}
            <p>不同身份分开存档。换设备时填写相同身份即可继续。</p>
            <button type="submit" disabled={invalid} className="min-h-11 w-full rounded-lg bg-primary px-4 disabled:opacity-50">开始 / 继续</button>
        </form>
    </main>;
}
