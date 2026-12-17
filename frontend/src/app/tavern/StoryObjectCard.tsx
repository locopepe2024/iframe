import { ChevronDown, Image as PhotoIcon, Mail, MessageSquare } from "lucide-react";

const formats = {
    letter: {label: "信件", Icon: Mail},
    photo: {label: "照片线索", Icon: PhotoIcon},
    message: {label: "手机消息", Icon: MessageSquare},
};

export type StoryObject = {kind: keyof typeof formats; title: string; body: string};

export function readStoryObject(value: unknown): StoryObject | undefined {
    if (!value || typeof value !== "object") return;
    const {kind, title, body} = value as Partial<StoryObject>;
    if (kind !== "letter" && kind !== "photo" && kind !== "message") return;
    if (typeof title !== "string" || !title.trim() || title.length > 32) return;
    if (typeof body !== "string" || !body.trim() || body.length > 96) return;
    return {kind, title: title.trim(), body: body.trim()};
}

export function StoryObjectCard({item}: {item?: StoryObject | null}) {
    const object = readStoryObject(item);
    if (!object) return null;
    const {Icon, label} = formats[object.kind];
    return <details className="group my-2 max-w-md rounded-lg border border-glass-border bg-surface">
        <summary className="flex min-h-[44px] cursor-pointer list-none items-center gap-2 px-3 py-2 [&::-webkit-details-marker]:hidden">
            <Icon size={18} className="shrink-0" aria-hidden />
            <span className="shrink-0 text-sm text-text-secondary">{label}</span>
            <span className="min-w-0 flex-1 break-all font-medium">{object.title}</span>
            <ChevronDown size={16} className="shrink-0 group-open:rotate-180" aria-hidden />
        </summary>
        <p className="whitespace-pre-wrap break-words border-t border-glass-border p-3 leading-relaxed">{object.body}</p>
    </details>;
}
