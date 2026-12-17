import { expect, it } from "vitest";
import { npcStanding, carryEncounters, recalledEncounters, sceneNpc, scriptLibrary } from "../app/tavern/scriptLibrary";

it("shares the latest identity without inheriting scene knowledge or changing previous scenes", () => {
    const original = {id:"person", name:"林青", aliases:"掌柜", persona:"谨慎", present:false, knowledge:"见过少女", location:"粮铺", goal:"寻人"};
    const scenes = [{scriptId:"book",npcs:[original]}, {scriptId:"book",npcs:[{...original,persona:"直率"}]},
        {scriptId:"other",npcs:[{...original,persona:"沉默"}]}];
    const library = scriptLibrary(scenes,"book");
    expect(library).toHaveLength(1);
    expect(sceneNpc(library[0])).toEqual({...original,persona:"直率",location:"",goal:"",knowledge:"",present:true});
    expect(original.persona).toBe("谨慎");
    expect(scriptLibrary(scenes,"other")[0].persona).toBe("沉默");
    expect(scriptLibrary(scenes,"")).toEqual([]);
});

it("carries only the participant's actual answers within one player and script", () => {
    const npc = sceneNpc({id:"a", name:"阿青",aliases:"掌柜",persona:""});
    const scene = {scriptId:"book",id:"shop",player:"旅客",npcs:[npc]};
    const next = {...scene,id:"dock"};
    const turns = [{question:"去哪里？",speeches:[{speakerId:"a",text:"茶摊。"},{speakerId:"b",text:"无关。"}]}];
    const memory = carryEncounters(scene,next,[],turns);
    expect(recalledEncounters(next,memory)).toEqual([{scriptId:"book",openingId:"shop",speakerId:"a",question:"去哪里？",answer:"茶摊。"}]);
    expect(recalledEncounters({...next,npcs:[{...npc,present:false}]},memory)).toEqual([]);
    expect(carryEncounters(scene,{...next,player:"游客"},memory,turns)).toEqual([]);
    expect(carryEncounters(scene,{...next,scriptId:"other"},memory,turns)).toEqual([]);
});

it("keeps trust and promises local to one player's participating NPC across scenes", () => {
    const owner = sceneNpc({id:"a",name:"林青",aliases:"掌柜",persona:""});
    const scene = {id:"shop",scriptId:"one",player:"旅客",npcs:[owner,{...owner,id:"b",name:"小二"}]};
    const dock = {...scene,id:"dock"};
    const speech = {speakerId:"a",text:"我记下了。",relationship:{kind:"test" as const,reason:"承认试探"},promise:{action:"open" as const,text:"讲故事"}};
    const past = carryEncounters(scene,dock,[],[{question:"刚才是试探，我答应讲故事",speeches:[speech,speech]}]);
    const first = npcStanding(dock,past,[]);
    const second = npcStanding(dock,[],[]);
    expect(first[0].trust).toBeLessThan(second[0].trust);
    expect(first[0].promises).toEqual(["讲故事"]);
    expect(first[1]).toEqual(second[1]);
    expect(second[0].promises).toEqual([]);
    expect(npcStanding(dock,past,[{question:"故事讲完了",speeches:[{speakerId:"a",text:"谢谢",promise:{action:"done",text:"讲故事"}}]}])[0].promises).toEqual([]);
});
