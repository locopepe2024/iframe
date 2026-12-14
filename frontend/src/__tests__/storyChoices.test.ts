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
