import { dialogueChoices } from "../app/tavern/storyChoices";
import { expect, it } from "vitest";
import { parsePerformance } from "../app/tavern/performance";

it("keeps options out of spoken dialogue and preserves normal text", () => {
    expect(parsePerformance("去哪里？")).not.toHaveProperty("choices");
    const raw = JSON.stringify({line: "去哪里？", emotion: "平静", choices: [" 上船 ", "留在岸边"]});
    expect(parsePerformance("```json\n" + raw + "\n```")).toMatchObject({
        reply: "去哪里？", emotion: "平静", choices: ["上船", "留在岸边"],
    });
});

it("drops invalid choices without losing the dialogue", () => {
    for (const choices of [["走", " 走"], ["走", {}], ["走", "结束本场"], ["走"], ["走", "等".repeat(33)]]) {
        expect(parsePerformance(JSON.stringify({line: "走吧。", choices}))).toEqual({reply: "走吧。", leave: false, emotion: null});
    }
});

it("offers replies for the Jiang Zhuo exchange without carding casual dialogue or goodbyes", () => {
    const previous = "我与苏砚过了几招，都没尽全力。";
    expect(dialogueChoices("你说比我厉害的，指的是谁？", previous, "江灼")).toContain("苏砚");
    expect(dialogueChoices("我认他身手不差，可方才胜负未分，你凭什么断定他比我厉害？", previous, "江灼")).toHaveLength(3);
    expect(dialogueChoices("走便是，我也不留你。", previous, "江灼")).toBeUndefined();
    expect(dialogueChoices("我也没尽全力，怎么就成了他让着我？", previous, "江灼")).toBeUndefined();
});
