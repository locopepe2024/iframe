import { expect, it, vi } from "vitest";
import { api, type AssetReferenceIndexEntry } from "@/lib/api";
import { matchReferences, validateReferences, workspaceConstraints } from "../app/tavern/workspaceReferences";

vi.mock("@/lib/api", () => ({api:{getAssetReferenceIndex:vi.fn()}}));

const hero: AssetReferenceIndexEntry = {asset_type:"character",asset_id:"hero",name:"江灼",source_scope:"project",selected_variant_id:"red",variants:[{id:"red",url:"/red"},{id:"blue",url:"/blue"}]};
const scene = {...hero,asset_type:"scene" as const,asset_id:"shop",name:"粮铺"};
const prop = {...hero,asset_type:"prop" as const,asset_id:"counter",name:"算盘"};
const choice = {cast:["江灼"],location:"青溪镇·粮铺",narration:"放下算盘"};

it("uses selected workspace variants and never picks between namesakes", () => {
    const result = matchReferences([hero,scene,prop,{...hero,asset_id:"other"}],choice);
    expect(result.unresolved).toEqual(["江灼"]);
    expect(result.matches.map(item => item.reference.asset_id)).toEqual(["shop","counter"]);
    expect(matchReferences([hero],{...choice,cast:[]}).matches).toEqual([]);
});

it("rejects a changed default but respects explicit versions", async () => {
    const [match] = matchReferences([hero],choice).matches;
    const latest = {assets:[{...hero,selected_variant_id:"blue"}]};
    vi.mocked(api.getAssetReferenceIndex).mockResolvedValue(latest as Awaited<ReturnType<typeof api.getAssetReferenceIndex>>);
    await expect(validateReferences("town",[{...match,path:"/red",auto:true}])).rejects.toThrow();
    await expect(validateReferences("town",[{...match,path:"/red"}])).resolves.toBeUndefined();
});

it("limits positive and negative constraints to the referenced assets", () => {
    const refs = matchReferences([hero,scene,prop],choice).matches.map(item => ({...item,path:item.label}));
    const workspace = {
        characters:[{id:"hero",name:"江灼",character_design:{design_revisions:[
            {design:{constraints:{must_keep:["旧造型"]}}},
            {design:{constraints:{must_keep:["红衣"],negative_prompt:["蓝衣"]}}},
        ]}}],
        scenes:[{id:"shop",name:"粮铺",asset_design:{design_draft:{visual_constraints:{key_light_direction:"left"}}}}],
        props:[{id:"counter",name:"算盘",asset_design:{design_draft:{dimensions:{length_cm:30}}}}],
    };
    const rules = workspaceConstraints(workspace,refs);
    expect(rules.positive).toMatch(/红衣[\s\S]*left[\s\S]*30 cm/);
    expect(rules.negative).toContain("蓝衣");
    expect(rules.positive).not.toContain("旧造型");
    expect(workspaceConstraints(workspace,refs.slice(1)).negative).toBe("");
});
