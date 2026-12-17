import { expect, it } from "vitest";
import { projectRoles } from "../app/tavern/projectRoles";

it("uses asset identity for homonyms and leaves visual notes out of dialogue", () => {
    const entry = {asset_type:"character" as const, source_scope:"project" as const, name:"小雨", variants:[], description:"红衣", asset_id:"one"};
    const roles = projectRoles("story",[entry,{...entry,asset_id:"two"}],[{id:"two",personality:"果断",voice_id:"second"}]);
    expect(roles[0].persona).toBe("");
    expect(roles[1]).toMatchObject({persona:"性格：果断",voiceId:"second"});
    expect(projectRoles("story",[entry,{...entry,source_scope:"series"}],[{id:"one",personality:"谨慎"}])[0].persona).toBe("");
});

it("extracts tagged character traits from a mixed workbench bio", () => {
    const asset = {asset_type:"character" as const,source_scope:"project" as const,asset_id:"one",name:"苏砚",variants:[]};
    const [role] = projectRoles("book",[asset],[{id:"one", description:"少年，身姿挺拔，素黑劲装；性格沉静寡言。说话方式：惜字如金。"}]);
    expect(role.persona).toBe("性格：沉静寡言\n说话风格：惜字如金");
});
