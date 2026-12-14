import { expect, it } from "vitest";
import { departureChoices } from "../app/tavern/storyChoices";
import { parsePerformance } from "../app/tavern/performance";

it("keeps unrelated questions, known destinations and refusals free of departure suggestions", () => {
    expect(departureChoices("你们交手了？", "我还没定，先离开这条街。")).toBeUndefined();
    expect(departureChoices("一会你去哪？", "先离开这条街，去码头。")).toBeUndefined();
    expect(departureChoices("一会你去哪？", "还没定，我想一个人先走。")).toBeUndefined();
});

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
