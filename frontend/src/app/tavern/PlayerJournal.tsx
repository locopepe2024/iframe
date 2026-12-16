import { useState } from "react";
import { characterState } from "./relationship";
import { carryEncounters, npcStanding, type Encounter, type ScriptNpc } from "./scriptLibrary";

type Props = {
    name: string;
    scene?: {id?:string; scriptId?:string; player:string; source:string; npcs?:ScriptNpc[]};
    turns: Parameters<typeof carryEncounters>[3] & Parameters<typeof characterState>[0];
    encounters: Encounter[];
    branch: string;
};

export function PlayerJournal({name,scene,turns,encounters,branch}: Props) {
    const [selected,setSelected] = useState("");
    const roster = scene?.npcs?.filter(person => person.present) ?? [];
    const person = roster.find(item => item.id === selected);
    const lead = characterState(turns,name,!!scene);
    const standing = scene && person ? npcStanding({...scene,npcs:[person]},encounters,turns)[0] : undefined;
    const status = standing ?? lead;
    const history = scene && person ? carryEncounters(scene,scene,encounters,turns).filter(item => item.speakerId === person.id) : [];
    const memories = person ? history.map(item => ({title:item.openingId === scene?.id ? "本场" : "此前场景", question:item.question, answer:item.answer, reason:item.relationship?.reason}))
        : lead.memories.map(item => ({title:"关系事件",question:"",answer:item.reason,reason:""}));
    return <details open className="rounded-lg border border-glass-border px-3">
        <summary className="cursor-pointer py-3">个人游戏区</summary>
        <p className="pb-2 text-sm text-text-secondary">{branch ? `分支 ${branch}` : "主线"} · {turns.length} 回合</p>
        <div className="grid min-w-0 gap-3 pb-3 text-sm">
            {scene && <p className="break-words text-text-secondary">{scene.source} · 我的身份：{scene.player}</p>}
            <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-4">
                {[{id:"",name},...roster].map(item => {
                    const values = item.id && scene ? npcStanding({...scene,npcs:roster.filter(member => member.id === item.id)},encounters,turns)[0] : lead;
                    return <button type="button" key={item.id} aria-pressed={(person?.id ?? "") === item.id} onClick={() => setSelected(item.id)}
                        className="min-w-0 overflow-hidden rounded-xl border border-glass-border text-left hover:bg-surface aria-pressed:ring-2 aria-pressed:ring-current">
                        <span aria-hidden="true" className="flex h-28 items-center justify-center bg-surface text-4xl font-semibold md:h-40">{item.name.slice(0,1)}</span>
                        <span className="block truncate px-3 pt-3 font-semibold">{item.name}</span>
                        <span className="block px-3 pb-3 text-xs text-text-secondary">{item.id ? "在场人物" : "主角"} · 信任 {values.trust}</span>
                    </button>;
                })}
            </div>
            <h3 className="mt-3 text-base font-semibold">{person?.name ?? name} · 角色详情</h3>
            <dl className="grid grid-cols-3 gap-2">
                {Object.entries({信任:status.trust,好感:status.affection,戒备:status.guard}).map(([label,value]) => <div key={label} className="rounded bg-surface p-2 text-center"><dt>{label}</dt><dd className="text-lg tabular-nums">{value}</dd></div>)}
            </dl>
            {!person && <p>怒气 {lead.anger} · 开心 {lead.joy}</p>}
            {standing && <section><h3>待兑现的承诺</h3>{standing.promises.length ? <ul>{standing.promises.map(text => <li key={text} className="break-words">{text}</li>)}</ul> : <p className="text-text-secondary">暂无待兑现的承诺</p>}</section>}
            <section><h3>{person ? "共同经历" : "近期关系记忆"}</h3>
                <ol className="max-h-60 overflow-y-auto overscroll-contain">
                    {memories.slice().reverse().map((item,index) => <li key={index} className="break-words border-b border-glass-border py-2">
                        <small className="text-text-secondary">{item.title}</small>
                        {item.question && <p>我：{item.question}</p>}
                        <p>{person && `${person.name}：`}{item.answer}</p>
                        {item.reason && <p className="text-text-secondary">关系变化：{item.reason}</p>}
                    </li>)}
                </ol>
                {!memories.length && <p className="text-text-secondary">当前分支还没有相关记录。</p>}
            </section>
        </div>
    </details>;
}
