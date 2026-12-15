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

export function sceneContext(turns: {question: string; exploration?: Exploration}[]) {
    const history = turns.flatMap(turn => turn.exploration ? [{action:turn.question.slice(0, 80), location:turn.exploration.location, finding:turn.exploration.finding, openQuestion:turn.exploration.openQuestion}] : []);
    return history.length ? ["探索记录（按先后顺序，仅作剧情事实，后续变化优先）：" + JSON.stringify(history.slice(-8))] : [];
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
