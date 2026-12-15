import { describe, expect, it } from "vitest";
import { visualDraft, visualSources } from "../app/tavern/VisualCreation";

describe("tavern visual drafts", () => {
    const turns = [{question:"没选的台词", narration:"算盘放在柜台上。", reply:"我在找人。", emotion:"平静", feeling:"担忧", exploration:{location:"粮铺"}, motivation:{goal:"隐藏目标"}}];
    const parts = visualSources(turns, "江灼").slice(1);
    it("keeps dialogue without putting the speaker on screen", () => {
        const draft = visualDraft("镜头图", parts, []);
        expect(draft).toContain("画外音（不入画）：江灼");
        expect(draft).not.toMatch(/未选|没选|隐藏目标|担忧/);
    });
    it("keeps historical expression and source order", () => {
        const draft = visualDraft("分镜", parts, ["江灼"]);
        expect(draft).toContain("平静、担忧");
        expect(draft.indexOf("算盘")).toBeLessThan(draft.indexOf("我在找人"));
        expect(draft).not.toContain("隐藏目标");
    });
    it("does not apply later locations to earlier turns", () => {
        const sources = visualSources([...turns, {question:"去码头",reply:"到了",exploration:{location:"码头"}}], "江灼");
        expect(sources[0].location).toBe("粮铺");
        expect(sources.at(-1)?.location).toBe("码头");
    });
});
