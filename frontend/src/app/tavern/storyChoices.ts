export function departureChoices(question: string, reply: string) {
    if (!/(去哪|去哪里|往哪|到哪|去何处|往何处)/.test(question)) return;
    if (!/(还没定|还没想好|还没决定|尚未决定|没想好|还没打算|没定好|还不确定)/.test(reply)) return;
    if (!/(离开|先走|先离|离了|先出去|先回去)/.test(reply)) return;
    if (/(别跟|不要跟|不必跟|不想同行|独自|一个人|告辞|再见)/.test(reply)) return;
    return ["要不要一起走一段？", "你想找个安静的地方吗？", "那就先在这里道别吧。"];
}

export function storyChoices(choices: unknown): string[] | undefined {
    if (!Array.isArray(choices) || choices.length < 2 || choices.length > 3) return;
    if (!choices.every(label => typeof label === "string" && label.trim() && label.length <= 32 && !/[\r\n]/.test(label))) return;
    const labels = choices.map(label => label.trim());
    if (new Set(labels).size !== labels.length || labels.some(label => ["结束本场", "见证交手"].includes(label))) return;
    return labels;
}
