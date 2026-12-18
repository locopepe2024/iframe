import { expect, it } from "vitest";
import { builtinVoiceId, dialogueLines, parsePerformance } from "../app/tavern/performance";

it('keeps narration and punctuation separate from the speaking character', () => {
    const raw = '<think>hidden</think>玩家情绪：高兴、情绪强度：强、表达意图：玩笑\n她指向照片。\n沈知晚：先看看倒影。注意：别碰钥匙。';
    const result = parsePerformance(raw, '沈知晚', []);
    expect(result.narration).toBe('她指向照片。');
    expect(result.speeches).toEqual([{speaker:'沈知晚', text:'先看看倒影。注意：别碰钥匙。'}]);
    expect(() => parsePerformance('沈知晚：先看看倒影。玩家：好。', '沈知晚', [])).toThrow();
    expect(() => parsePerformance('沈知晚：先看看倒影。陌生人：好。', '沈知晚', [])).toThrow();
    expect(() => parsePerformance('<think>未完成', '沈知晚', [])).toThrow();
});

it('recovers literal line breaks and trailing commas without rewriting quoted punctuation', () => {
    const raw = '{"speeches":[{"speaker":"沈知晚","text":"看这里,}\n再看照片。",},],}';
    expect(parsePerformance(raw, '沈知晚', []).speeches).toEqual([{speaker:'沈知晚', text:'看这里,}\n再看照片。'}]);
    expect(() => parsePerformance(raw.replace('沈知晚', '陌生人'), '沈知晚', [])).toThrow();
    expect(() => parsePerformance(raw.slice(0, raw.indexOf('再看')), '沈知晚', [])).toThrow();
    expect(() => parsePerformance('{"line":"没结束",,"emotion":"平静"}', '沈知晚', [])).toThrow();
});

it('only merges duplicate fields when values agree', () => {
    const raw = '{"line":"先看看倒影。","emotion":"高兴"}';
    expect(parsePerformance(raw + '{"emotion":"高兴"}').reply).toBe('先看看倒影。');
    expect(() => parsePerformance(raw + '{"emotion":"平静"}')).toThrow('Invalid dialogue');
});

it("uses only the same model and voice from the active catalog", () => {
    const binding = "uniart:model:voice";
    const other = [{id:"greena:model:other"}, {id:"greena:other:voice"}];
    expect(builtinVoiceId(binding, other)).toBeUndefined();
    expect(builtinVoiceId(binding, [...other, {id:"greena:model:voice"}])).toBe("greena:model:voice");
});

it("keeps the player's dinner choice out of spoken lines", () => {
    const choice = "就这一顿吗？那我要按你心意点最贵的那道菜。";
    for (const reply of [choice, JSON.stringify({line:`江灼：${choice}`, emotion:"高兴"}),
        JSON.stringify({speeches:[{speaker:"江灼", text:choice}]})]) {
        expect(() => parsePerformance(reply, "江灼", [], choice)).toThrow("Player choice echoed");
    }
    expect(parsePerformance('{"line":"那我可要挑馆子了。"}', "江灼", [], choice).reply).toBe("那我可要挑馆子了。");
});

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

it('separates mixed narration, attributed dialogue and choices before playback', () => {
    const roster = [{id:'lin',name:'林雁秋',aliases:"",persona:"",knowledge:"",present:true,voiceId:'lin-voice'}];
    const raw = '旁白：沈知晚笑了。 沈知晚：你可以让她开。 林雁秋：我来开车。 {"emotion":"smile","line":"由你决定。"} {"choices":["坐你的车。","我自己开。","先等等。"]}<channel|><|channel>thought 隐藏内容';
    const turn = parsePerformance(raw,'沈知晚',roster);
    expect(turn.narration).toBe('沈知晚笑了。');
    expect(turn.reply).toBe('沈知晚：你可以让她开。\n林雁秋：我来开车。');
    expect(turn.choices).toEqual(['坐你的车。','我自己开。','先等等。']);
    expect(dialogueLines('沈知晚','lead',roster,turn.reply,turn.speeches).map(line=>line.voiceId)).toEqual(['lead','lin-voice']);
    expect(()=>parsePerformance(raw,'沈知晚',[{...roster[0],present:false}])).toThrow('不在场');
});

it('rejects untrusted fragments without inventing a speaker', () => {
    for (const raw of ['<|channel>thought private', '旁白：下雨了。', '你好 {"choices":', '{"line":"你好<|channel>thought hidden"}', '旁白：下雨。 玩家：走吧。']) {
        expect(()=>parsePerformance(raw,'沈知晚',[])).toThrow();
    }
    expect(parsePerformance('{"line":"走吧。"}<channel|><|channel>thought hidden').reply).toBe('走吧。');
});
it('keeps complete dialogue when optional choices truncate, never an unfinished line', () => {
    const turn = parsePerformance('{"speeches":[{"speaker":"沈知晚","text":"先看看照片。"}],"choices":["问问她","去', '沈知晚');
    expect(turn.reply).toBe('沈知晚：先看看照片。');
    expect(turn.choices).toBeUndefined();
    expect(() => parsePerformance('{"line":"没有写完')).toThrow();
    expect(() => parsePerformance('{"line":"已完成","speeches":[{"speaker":"玩家"')).toThrow();
});

it('handles fenced structured replies after labelled narration', () => {
    const turn = parsePerformance('旁白：雨停了。\n```json\n{"line":"我们走吧。"}\n```', '沈知晚');
    expect(turn.reply).toBe('我们走吧。');
    expect(turn.narration).toBe('雨停了。');
});
it('keeps the lock question attributed to the player and separates narration from the NPC answer', () => {
    const choice = '我该现在就去试着寻找它对应的锁孔吗？';
    const npc = {id:'lin',name:'林雁秋',present:true,persona:'',aliases:'',knowledge:''};
    const raw = JSON.stringify({speeches:[{speaker:'旁白',text:'她指向照片。'},{speaker:'林雁秋',text:'先看看倒影。'}]});
    const turn = parsePerformance(raw,'沈知晚',[npc],choice);
    expect(turn.narration).toBe('她指向照片。');
    expect(turn.reply).toBe('林雁秋：先看看倒影。');
    expect(turn.speeches?.[0].speakerId).toBe('lin');
    expect(()=>parsePerformance(raw,'沈知晚',[{...npc,present:false}],choice)).toThrow();
    expect(()=>parsePerformance(raw.replace('先看看倒影。',choice),'沈知晚',[npc],choice)).toThrow();
    expect(parsePerformance('旁白：她指向照片。林雁秋：先看看倒影。','沈知晚',[npc],choice).reply).toBe(turn.reply);
    expect(parsePerformance('林雁秋：先看看倒影。\n```json\n{"choices":["问她。","看照片。"]}\n```','沈知晚',[npc],choice).reply).toBe(turn.reply);
});
