export function storyChoices(choices: unknown): string[] | undefined {
    if (!Array.isArray(choices) || choices.length < 2 || choices.length > 3) return;
    if (!choices.every(label => typeof label === "string" && label.trim() && label.length <= 32 && !/[\r\n]/.test(label))) return;
    const labels = choices.map(label => label.trim());
    if (new Set(labels).size !== labels.length || labels.some(label => ["结束本场", "见证交手"].includes(label))) return;
    return labels;
}
