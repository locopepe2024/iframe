import { Angry, ChevronDown, Drama, Eye, Flame, Frown, Handshake, Heart, HeartPulse, Laugh, Meh, Shield, Smile, Zap } from "lucide-react";
import type { stateHistory } from "./relationship";

type Snapshot = ReturnType<typeof stateHistory>["history"][number];
const expressions = {
    平静: Meh, 高兴: Laugh, 悲伤: Frown, 愤怒: Angry, 害怕: Eye, 厌恶: Drama, 惊讶: Zap,
};
const stats = [
    {key:"trust", label:"信任", Icon:Handshake},
    {key:"affection", label:"好感", Icon:Heart},
    {key:"guard", label:"戒备", Icon:Shield},
    {key:"anger", label:"怒气", Icon:Flame},
    {key:"joy", label:"开心", Icon:Smile},
] as const;

export function TurnMood({before, after}: {before: Snapshot; after: Snapshot}) {
    const mood = after.emotion || (after.anger > after.joy && after.anger >= 15 ? "愤怒" : after.joy >= 15 ? "高兴" : "");
    const Face = expressions[mood as keyof typeof expressions] ?? Meh;
    const changes = stats.slice(0, 3).filter(({key}) => before[key] !== after[key]);
    if (!mood && !after.feeling && !changes.length && before.anger === after.anger && before.joy === after.joy) return null;
    return <details className="group mb-1 max-w-md text-sm">
        <summary className="flex min-h-[44px] cursor-pointer list-none flex-wrap items-center gap-x-3 gap-y-1 py-1 text-text-secondary [&::-webkit-details-marker]:hidden">
            {(mood || !after.feeling) && <span className="inline-flex items-center gap-1 font-medium"><Face size={17} aria-hidden />{mood || "情绪变化"}</span>}
            {after.feeling && <span className="inline-flex items-center gap-1 whitespace-nowrap" title="内在感受">
                <HeartPulse size={16} aria-hidden />内心{after.feeling}
            </span>}
            {changes.map(({key, label, Icon}) => {
                const delta = after[key] - before[key];
                const favorable = key === "guard" ? delta < 0 : delta > 0;
                return <span key={key} className="inline-flex items-center gap-1 whitespace-nowrap tabular-nums" title={label + "：" + before[key] + " → " + after[key]}>
                    <Icon size={15} className={favorable ? "text-emerald-500" : "text-amber-500"} aria-hidden />
                    {label} {delta > 0 ? "+" : "−"}{Math.abs(delta)}
                </span>;
            })}
            <ChevronDown size={14} aria-hidden className="group-open:rotate-180" />
        </summary>
        <dl className="grid gap-2 border-l border-glass-border py-2 pl-3 text-text-secondary">
            {stats.map(({key,label,Icon}) => <div key={key} className="flex items-center gap-3">
                <dt className="flex items-center gap-1"><Icon size={14} aria-hidden />{label}</dt>
                <dd className="flex flex-1 items-center gap-2 tabular-nums">
                    <span className="h-1 flex-1 overflow-hidden rounded-full bg-glass-border" aria-hidden><span className="block h-full bg-current" style={{width:after[key]+"%"}} /></span>
                    {before[key] !== after[key] ? before[key] + " → " : ""}{after[key]}
                </dd>
            </div>)}
        </dl>
    </details>;
}
