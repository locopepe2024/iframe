import { Check, ChevronRight, MessagesSquare } from "lucide-react";

type Props = {
    choices: string[];
    active: boolean;
    disabled: boolean;
    selected?: string;
    onChoose: (label: string) => void;
};

export function StoryChoiceCard({choices, active, disabled, selected, onChoose}: Props) {
    if (!active) return <details className="my-2 text-sm text-text-secondary">
        <summary className="min-h-[44px] cursor-pointer py-3">{selected ? <><Check className="mr-1 inline" size={16} aria-hidden /><span>已选：{selected}</span></> : "当时的选择"}</summary>
        {choices.filter(label => label !== selected).map(label => <p className="break-words py-1 pl-4" key={label}>{label}</p>)}
    </details>;
    return <section role="group" aria-label="剧情选择" className="my-3 max-w-md overflow-hidden rounded-lg border border-glass-border bg-surface">
        <h3 className="flex items-center gap-2 px-4 py-3 text-sm font-medium"><MessagesSquare size={16} aria-hidden />你怎么回应？</h3>
        {choices.map(label => <button type="button" key={label} disabled={disabled} onClick={() => onChoose(label)}
            className="flex min-h-[48px] w-full items-center justify-between gap-3 border-t border-glass-border px-4 py-3 text-left enabled:hover:bg-glass-border focus-visible:outline-offset-[-3px] disabled:opacity-50">
            <span className="min-w-0 break-words">{label}</span><ChevronRight className="shrink-0 text-text-secondary" size={16} aria-hidden />
        </button>)}
    </section>;
}
