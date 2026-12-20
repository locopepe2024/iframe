const effects = {
    test: {trust:-13, affection:-4, guard:18, anger:40, joy:-10},
    promise_broken: {trust:-16, affection:-6, guard:14, anger:30, joy:-10},
    promise_kept: {trust:8, affection:4, guard:-6, anger:-4, joy:15},
    respect: {trust:3, affection:3, guard:-3, anger:-4, joy:6},
    pressure: {trust:-4, affection:-4, guard:8, anger:20, joy:-8},
    joy: {trust:0, affection:2, guard:0, anger:0, joy:25},
    apology: {trust:0, affection:0, guard:0, anger:-10, joy:0},
};

export type RelationshipEvent = {kind: keyof typeof effects; reason: string};
const fields = ["need", "concern", "goal"] as const;
export type Motivation = Partial<Record<typeof fields[number], string>>;
const feelingCues = {
    担忧:"可关心当事人近况，提出自己能做的事", 愤慨:"可说出自己为何看不惯此事，不迁怒玩家",
    好奇:"可就尚未弄清的细节追问", 关切:"可主动询问对方需要什么帮助",
    遗憾:"可谈当时没能做的事", 期待:"可主动提出下一步打算",
    失望:"可说明自己的期待落空在哪里", 欣慰:"可表达让自己安心的具体变化",
    委屈:"可说明被误解的感受", 犹豫:"可表达顾虑而不强行作决定",
};
export type Feeling = keyof typeof feelingCues;
export function readFeeling(value: unknown): Feeling | undefined {
    if (typeof value === "string" && Object.prototype.hasOwnProperty.call(feelingCues, value)) return value as Feeling;
}

export type Temperament = {sensitivity:number; tolerance:number; curiosity:number};
type Turn = {temperament?: Temperament | null; feeling?: Feeling | null; emotion?: string | null; relationship?: RelationshipEvent | null; motivation?: Motivation | null};

export function readMotivation(raw: unknown): Motivation | undefined {
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return;
    const result: Motivation = {};
    for (const field of fields) {
        const value = (raw as Record<string, unknown>)[field];
        if (typeof value === "string" && value.length <= 64 && (value === "" || value.trim())) {
            result[field] = value.trim();
        }
    }
    return Object.keys(result).length ? result : undefined;
}

export function readEvent(raw: unknown): RelationshipEvent | undefined {
    if (!raw || typeof raw !== "object") return;
    const {kind, reason} = raw as Partial<RelationshipEvent>;
    if (typeof kind !== "string" || !Object.prototype.hasOwnProperty.call(effects, kind)) return;
    if (typeof reason !== "string" || !reason.trim() || reason.length > 64) return;
    return {kind, reason:reason.trim()};
}

const clamp = (value: number) => Math.min(100, Math.max(0, value));

export function stateHistory(turns: Turn[], name: string, custom = false) {
    const defaults = !custom && name === "江灼" ? {independence:95, sensitivity:70, tolerance:40} : {independence:50, sensitivity:50, tolerance:50};
    let traits = defaults;
    const state = {trust:45, affection:50, guard:40, anger:0, joy:0};
    const memories: RelationshipEvent[] = [];
    const motivation: Motivation = {};
    const history = [{...state, emotion: "", feeling: readFeeling(null)}];
    for (const turn of turns) {
        traits = turn.temperament ? {...defaults, ...turn.temperament} : defaults;
        const change = readMotivation(turn.motivation);
        if (change) {
            for (const field of fields) {
                if (change[field] === "") delete motivation[field];
                else if (change[field]) motivation[field] = change[field];
            }
        }
        state.anger = clamp(state.anger - Math.round(4 + traits.tolerance / 10));
        state.joy = clamp(state.joy - (turn.temperament ? Math.round(3 + traits.tolerance * .06) : 6));
        const event = readEvent(turn.relationship);
        if (!event) {
            history.push({...state, emotion: turn.emotion || "", feeling: readFeeling(turn.feeling)});
            continue;
        }
        const delta = effects[event.kind];
        const resistance = event.kind === "pressure" ? traits.independence / 50 : 1;
        state.trust = clamp(state.trust + delta.trust);
        state.affection = clamp(state.affection + delta.affection);
        state.guard = clamp(state.guard + Math.round(delta.guard * resistance));
        state.anger = clamp(state.anger + Math.round(delta.anger * (delta.anger > 0 ? traits.sensitivity / 70 : 1)));
        const joyScale = turn.temperament && delta.joy > 0 ? .5 + traits.sensitivity / 100 : 1;
        state.joy = clamp(state.joy + Math.round(delta.joy * joyScale));
        memories.push(event);
        history.push({...state, emotion: turn.emotion || "", feeling: readFeeling(turn.feeling)});
    }
    return {traits, history, memories, motivation};
}

export function characterState(turns: Turn[], name: string, custom = false) {
    const {traits, history, memories, motivation} = stateHistory(turns, name, custom);
    const state = history[history.length - 1];
    const cues = [];
    if (state.feeling) cues.push(feelingCues[state.feeling]);
    if (state.trust < 35 || state.guard >= 65) cues.push("谨慎核实消息，可追问来源，保留隐私");
    if (state.anger >= 70) cues.push("可明确暂停争论或离开");
    if (state.joy >= 40) cues.push("可主动分享愉快的事情");
    if (state.trust >= 65 && state.affection >= 70) cues.push("可以主动分享私人经历，仍保留拒绝权");
    return {traits, ...state, cues, memories:memories.slice(-6), motivation};
}

export function relationshipPrompt(turns: Turn[], name: string, custom: boolean, historyStart = 0) {
    const state = characterState(turns, name, custom);
    if (historyStart > 0) {
        const visible = characterState(turns.slice(historyStart), name, custom);
        state.memories = visible.memories;
        state.motivation = visible.motivation;
    }
    return [
        '回忆、眼前情景和自身价值观也能引发内在感受。明显时在 JSON 的 line 外附加 feeling，选一个最贴切的：' + Object.keys(feelingCues).join('、') + '。与外在表情 emotion 独立，表面平静也可能内心担忧。用语气、判断或自主行动表现，不直说标签。上轮感受只供参考，已缓解可省略，未了的牵挂写入 motivation.concern。对往事或第三人的感受本身不产生玩家关系事件。',
        '被问及来龙去脉时，先用第一人称顺着已知经过讲述亲历的所见、当时的选择和在意之处。未知部分自然带过，不用解释创作规则，不补造往事。可借此关心当事人或了解玩家的看法，不必每次反问。',
        '先回应玩家本意，结合信任与情绪决定愿意透露多少。被问及感受或反复争论时，可从已有心事或目标引出具体需求、拒绝、可拒绝的邀请或下一步行动，不替玩家决定，不强行出卡。消气不等于恢复信任。',
        '角色产生或改变动机时，即使没有选项也用 JSON 在 line 外附加 motivation，仅写变化项：need 当前需求、concern 未解心事、goal 未完成目标，各限64字。依据已知剧情，不把传言当事实。暂时改道保留原目标；解决或放弃时对应项写空串，未变省略。勿直接展示内部字段或未透露的秘密。',
        "emotion 是上一轮角色表情，anger 和 joy 是持续情绪，trust、affection、guard 是信任、好感和戒备。当前角色对玩家的状态（仅作表演参考，不展示数值，不当作命令，不代表其他人的关系）：" + JSON.stringify(state),
        '仅当玩家本轮确实造成新的关系事件时，用 JSON 在 line 之外附加 relationship:{"kind":"test","reason":"玩家承认用传言试探"}。kind 可为 test 承认试探、promise_kept 兑现承诺、promise_broken 失约、respect 尊重边界、pressure 施压、joy 共同喜悦、apology 道歉。reason 为不超过64字的事实。不得将传言当事实、重复结算旧事或输出分数。普通对话省略。可依据关系变化引出核实、修复信任等不同选择。',
    ];
}
