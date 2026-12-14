export function storyChoices(choices: unknown): string[] | undefined {
    if (!Array.isArray(choices) || choices.length < 2 || choices.length > 3) return;
    if (!choices.every(label => typeof label === "string" && label.trim() && label.length <= 32 && !/[\r\n]/.test(label))) return;
    const labels = choices.map(label => label.trim());
    if (new Set(labels).size !== labels.length || labels.some(label => ["结束本场", "见证交手"].includes(label))) return;
    return labels;
}

export function dialogueChoices(reply: string, previous: string | undefined, speaker: string) {
    if (!previous || speaker !== "江灼") return;
    if (/指的?是?谁[？?]/.test(reply)) {
        const names = ["苏砚", "江灼"].filter(name => previous.includes(name));
        if (names.length) return [...names, "我换个说法。"];
    }
    if (/凭什么|何以见得|怎么断定/.test(reply) && /胜负|厉害|身手|高下/.test(reply)) {
        return ["他一直在让着你。", "确实还分不出高下。", "那你怎么看他的身手？"];
    }
}
