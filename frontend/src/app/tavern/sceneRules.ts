export type Intent = "对话" | "动作" | "观察";
export function classify(input: string, mode: Intent | "自动"): Intent {
    if (mode !== "自动") return mode;
    if (/[?？]|(?:吗|么)[。！!]*$/.test(input) || /^(?:我)?(?:想|打算|准备|希望)/.test(input)) return "对话";
    if (/^(?:我)?(?:查看|观察|看看|环顾|打量)/.test(input)) return "观察";
    if (/^(?:我)?(?:想|打算|要|已|已经)?(?:离开|登船|前往|来到|抵达|到达|去|追问|拔剑|把|结束本场|收剑)/.test(input)) return "动作";
    return "对话";
}

type Entry = {id: number; keys: string[]; content: string};
function grams(s: string) {
    return new Set(Array.from(s.slice(1), (_, i) => s.slice(i, i+2)));
}
export function similarity(a: string, b: string) {
    const nonAlphanumeric = new RegExp("[^\\p{L}\\p{N}]", "gu");
    const x = grams(a.replace(nonAlphanumeric, ""));
    const y = grams(b.replace(nonAlphanumeric, ""));
    let overlap = 0;
    x.forEach(gram => { if (y.has(gram)) overlap++; });
    return x.size && y.size ? overlap / Math.sqrt(x.size * y.size) : Number(a === b);
}
export function recall(entries: Entry[], question: string) {
    const query = question.replace(/江少侠/g, "江灼").replace(/青溪镇长街/g, "青溪镇");
    return entries.filter(e => e.keys.some(k => k && query.includes(k)) || similarity(query, e.content) >= 0.22);
}
export const destinations = {
    "船上": "船身轻晃，桨声从船尾传来。青溪镇长街在身后渐远，沿岸屋檐被水雾遮住。你可以扶住船舷观察河面，也可以等船驶到江宁城码头再下船。",
    "江宁城": "船头靠上江宁城码头，湿润的石阶上留着一串水印。卸货的脚步声从岸上传来，青溪镇的人声已经听不见了。你可以查看码头，或结束这段行程。",
};
