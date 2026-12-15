import { expect, it } from "vitest";
import { sceneContext } from "../app/tavern/SceneCard";
import { characterState, readEvent, relationshipPrompt } from "../app/tavern/relationship";

it("keeps the last narrated scene beyond eight turns even when choices were offered", () => {
    const questions = ["你觉得他来过么", "昨晚和你一起的那个人", "我刚才只是试探你", "那要怎么样你才能开心？", "那我现在想亲你", "那我们一会去哪", "去码头看看", "我就是想陪着你照顾你", "好吧，听你的"];
    const context = sceneContext([{question:"先看看粮铺", narration:"粮铺里有麻袋、账册和掌柜。"},
        ...questions.map(question => ({question, choices:question === "去码头看看" ? ["先问路", "再等等"] : undefined}))]);
    expect(context.join(" ")).toContain("麻袋、账册和掌柜");
    expect(context.join(" ")).toContain("连续多轮没有可见进展");
});

it("remembers targets without treating old actions as new commands", () => {
    const scene = {question:"查看", exploration:{location:"粮铺", targets:[{kind:"item" as const,name:"账册",detail:"折了一角",action:"翻看账册"}]}};
    const context = sceneContext([scene]).join(" ");
    expect(context).toContain("折了一角");
    expect(context).not.toContain("翻看账册");
    expect(sceneContext([scene, {question:"出门", narration:"到了河边。"}]).join(" ")).not.toContain("折了一角");
});

it("resets the reminder after actual exploration", () => {
    const quiet = Array(3).fill({question:"好"});
    expect(sceneContext([...quiet, {question:"查看", exploration:{location:"粮铺", finding:"柜台上有账册", targets:[]}}]).join(" ")).not.toContain("连续多轮没有可见进展");
});

it("preserves unfinished goals through a detour and clears only resolved concerns", () => {
    const initial = {need:"坦诚", concern:"是否真心", goal:"核对账目"};
    const first = parsePerformance(JSON.stringify({line:"你是在试探我？", motivation:initial}));
    const detour = parsePerformance('{"line":"去河边走走吧。","motivation":{"concern":"","need":"陪伴"}}');
    const turns = [first, detour, parsePerformance("好。"), {motivation:null}];
    expect(characterState(JSON.parse(JSON.stringify(turns)), "江灼").motivation).toEqual({need:"陪伴", goal:"核对账目"});
    expect(relationshipPrompt(turns, "江灼", false).join(" ")).toContain("核对账目");
    expect(characterState([first], "江灼").motivation).toEqual(initial);
    expect(characterState([...turns, {motivation:{goal:""}}], "江灼").motivation).toEqual({need:"陪伴"});
    expect(characterState([], "江灼").motivation).toEqual({});
});

it("ignores malformed motivation fields without clearing prior goals", () => {
    const result = parsePerformance(JSON.stringify({line:"好。", motivation:{goal:" ", need:42, concern:"长".repeat(65), trust:99}}));
    expect(result.reply).toBe("好。");
    expect(result.motivation).toBeUndefined();
});
import { parsePerformance } from "../app/tavern/performance";

it("replays a confession once, cooling anger without erasing trust or its cause", () => {
    const relationship = {kind:"test", reason:"玩家承认用传言试探", trust:99};
    const turn = parsePerformance(JSON.stringify({line:"你在试探我？", relationship}));
    const state = characterState([turn], "江灼");
    expect(state).toMatchObject({trust:32, guard:58, anger:40, affection:46});
    expect(state.cues).toHaveLength(1);
    expect(characterState(JSON.parse(JSON.stringify([turn])), "江灼")).toEqual(state);
    const later = characterState([turn, {}, {}, {}, {}, {}], "江灼");
    expect(later).toMatchObject({trust:32, anger:0, memories:[{kind:"test", reason:relationship.reason}]});
});

it("rejects unsupported changes and caps repeated events", () => {
    expect(readEvent({kind:"constructor", reason:"无效"})).toBeUndefined();
    expect(readEvent({kind:"joy", reason:" "})).toBeUndefined();
    const turns = Array(30).fill({relationship:{kind:"pressure", reason:"施压"}});
    expect(characterState(turns, "江灼")).toMatchObject({trust:0, guard:100, anger:100});
    expect(characterState([], "江灼", true).traits.independence).toBe(50);
    expect(characterState(Array(3).fill({relationship:{kind:"joy", reason:"庆祝"}}), "江灼").cues).toContain("可主动分享愉快的事情");
});

it("separates concern about a past encounter from the player's standing", () => {
    const turn = parsePerformance(JSON.stringify({line:"不知那姑娘如今怎么样了。", emotion:"平静", feeling:"担忧"}));
    const state = characterState([turn], "江灼");
    expect(state).toMatchObject({emotion:"平静", feeling:"担忧", trust:45, guard:40, affection:50, memories:[]});
    expect(relationshipPrompt([turn], "江灼", false).join(" ")).toContain("可关心当事人近况");
    expect(characterState([turn, {}], "江灼").feeling).toBeUndefined();
    expect(parsePerformance('{"line":"嗯。","feeling":"constructor"}').feeling).toBeUndefined();
});
