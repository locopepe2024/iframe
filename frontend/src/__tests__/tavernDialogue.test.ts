import { expect, it } from "vitest";
import { dialogueLines, parsePerformance } from "../app/tavern/performance";

it("keeps alternating speakers in order without borrowing another character's voice", () => {
    const npc = {id:"lin", name:"林雁秋", aliases:"", present:true, voiceId:"lin-voice", persona:"", knowledge:"", goal:"", location:"门口"};
    const speeches = [{speaker:"沈知晚",text:"照片。"},{speaker:"林雁秋",text:"是我拍的。"},{speaker:"沈知晚",text:"看倒影。"}];
    const turn = parsePerformance(JSON.stringify({speeches}), "沈知晚", [npc]);
    const lines = dialogueLines("沈知晚", "shen", [npc], turn.reply, turn.speeches);
    expect(lines.map(line => line.voiceId)).toEqual(["shen","lin-voice","shen"]);
    expect(lines.map(line => line.text)).toEqual(speeches.map(line => line.text));
    const solo = turn.speeches?.slice(1,2);
    expect(dialogueLines("沈知晚", undefined, [npc], "", solo)).toEqual([lines[1]]);
    expect(dialogueLines("沈知晚", "shen", [{...npc,present:false}], "", solo)).toEqual([]);
    expect(dialogueLines("沈知晚", "shen", [{...npc,id:"other"}], "", solo)).toEqual([]);
});
