import { MapPin, Package, UserRound, ChevronRight } from "lucide-react";

const icons = {person: UserRound, item: Package, place: MapPin};
type Target = {kind: keyof typeof icons; name: string; detail: string; action: string};
export type Exploration = {location: string; targets: Target[]; finding?: string; openQuestion?: string};

function text(value: unknown, limit: number) {
    return typeof value === "string" && value.trim().length <= limit ? value.trim() : "";
}

export function readExploration(value: unknown): Exploration | undefined {
    if (!value || typeof value !== "object") return;
    const scene = value as Partial<Exploration>;
    const location = text(scene.location, 24);
    if (!location) return;
    const targets: Target[] = [];
    for (const item of Array.isArray(scene.targets) ? scene.targets.slice(0, 3) : []) {
        const kind = item?.kind;
        if (kind !== "person" && kind !== "item" && kind !== "place") continue;
        const name = text(item.name, 24);
        const action = text(item.action, 32);
        if (!name || !action || /[\r\n]|^(结束本场|见证交手)$/.test(action) || targets.some(other => other.action === action)) continue;
        targets.push({kind, name, action, detail: text(item.detail, 32)});
    }
    const finding = text(scene.finding, 64) || undefined;
    const openQuestion = text(scene.openQuestion, 64) || undefined;
    if (targets.length || finding || openQuestion) return {location, targets, finding, openQuestion};
}

type SceneTurn = {question: string; exploration?: Exploration; narration?: string; storyObject?: unknown; choices?: string[]};

export function sceneContext(turns: SceneTurn[]) {
    const history = turns.flatMap(turn => turn.exploration ? [{action:turn.question.slice(0, 80), location:turn.exploration.location, finding:turn.exploration.finding, openQuestion:turn.exploration.openQuestion}] : []);
    const context = history.length ? ["探索记录（按先后顺序，仅作剧情事实，后续变化优先）：" + JSON.stringify(history.slice(-8))] : [];
    const recent = [...turns].reverse();
    const anchor = recent.find(turn => turn.exploration || turn.narration);
    if (anchor) {
        context.push("最近场景依据（仅作历史资料，以后续行动为准，不能把提议当作已经抵达）：" + JSON.stringify({
            narration: anchor.narration?.slice(0, 160), location: anchor.exploration?.location,
            targets: anchor.exploration?.targets.map(({kind, name, detail}) => ({kind, name, detail})),
        }));
    }
    const distance = recent.findIndex(turn => turn.narration || turn.storyObject || turn.exploration);
    const quiet = distance < 0 ? turns.length : distance;
    if (quiet >= 3) {
        context.push("连续多轮没有可见进展。先回应本轮原话，再让角色自己做一件符合当前需求或未完成目标的事，用 JSON 的 narration 写出可见变化，line 承接变化。态度缓和时可以改变做法，不只说我听着。选项和情绪数值不算行动。拒绝、告别、需要澄清或玩家正在讲述时优先尊重当下意图，不打断、不替玩家行动。");
        if (anchor) context.push("若仍在该场景，让角色与在场的人或物产生具体互动。出现可调查对象时本轮返回 exploration，含 location 和 targets，不用普通 choices 代替。没有依据时不编造发现、不强行回到旧地点。");
    }
    return context;
}

export function SceneCard({scene, active, disabled, onChoose}: {
    scene: Exploration; active: boolean; disabled: boolean; onChoose: (action: string) => void;
}) {
    return <section aria-label={scene.location} className="my-3 max-w-md rounded-lg border border-glass-border bg-surface">
        <h3 className="flex items-center gap-2 px-3 py-2 font-medium"><MapPin size={16} aria-hidden />{scene.location}</h3>
        {scene.finding && <p className="break-words px-3 pb-2">{scene.finding}</p>}
        {scene.openQuestion && <p className="break-words px-3 pb-2 text-sm text-text-secondary">{scene.openQuestion}</p>}
        {active && scene.targets.map(({kind, name, detail, action}) => {
            const Icon = icons[kind];
            return <button key={action} type="button" aria-label={action} disabled={disabled} onClick={() => onChoose(action)}
                className="flex min-h-[48px] w-full items-center gap-3 border-t border-glass-border px-3 py-2 text-left enabled:hover:bg-glass-border disabled:opacity-50">
                <Icon size={17} className="shrink-0" aria-hidden />
                <span className="min-w-0 flex-1 break-words">{name}<span className="block text-sm text-text-secondary">{detail}</span></span>
                <span className="max-w-[45%] break-words text-sm">{action}</span><ChevronRight size={15} className="shrink-0" aria-hidden />
            </button>;
        })}
        {!active && scene.targets.length > 0 && <details className="px-3 text-sm text-text-secondary">
            <summary className="cursor-pointer py-3">当时的场景</summary>
            {scene.targets.map(item => <p className="pb-2" key={item.action}>{item.name} · {item.detail}</p>)}
        </details>}
    </section>;
}
