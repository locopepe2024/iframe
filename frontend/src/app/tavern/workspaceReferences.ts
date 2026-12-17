import { normalizeCharacterConstraints } from "@/lib/characterStructuredDesign";
import { api, type AssetLibraryReference, type AssetReferenceIndexEntry } from "@/lib/api";

export type TavernReference = {
    path: string;
    label: string;
    reference?: AssetLibraryReference;
    auto?: boolean;
};

export type VisualSelection = { cast: string[]; location: string; narration: string };

export function matchReferences(assets: AssetReferenceIndexEntry[], selection: VisualSelection) {
    const matches: {reference: AssetLibraryReference; label: string}[] = [];
    const unresolved = new Set<string>();
    const location = selection.location.split(/[·/]/).at(-1)?.trim();
    for (const asset of assets) {
        const {asset_type, asset_id, name, variants, selected_variant_id} = asset;
        if (!name || (asset_type === "character" ? !selection.cast.includes(name)
            : asset_type === "scene" ? name !== selection.location && name !== location
            : !selection.narration.includes(name))) continue;
        const duplicate = assets.some(other => other !== asset && other.asset_type === asset_type &&
            (other.name === name || (asset_type === "scene" && [selection.location, location].includes(other.name))));
        const variant = variants?.find(item => item.id === selected_variant_id);
        if (duplicate || !variant) {
            unresolved.add(name);
            continue;
        }
        const reference: AssetLibraryReference = {asset_id, asset_type, variant_id: variant.id};
        if (asset.source_container_id) {
            reference.source_scope = asset.source_scope === "series" ? "series" : "project";
            reference.source_container_id = asset.source_container_id;
        }
        matches.push({reference, label: [name, variant.display_name].filter(Boolean).join(" · ")});
    }
    return {matches, unresolved: Array.from(unresolved)};
}

export async function validateReferences(project: string, refs: TavernReference[]) {
    const bound = refs.filter(item => item.reference && ["character", "scene", "prop"].includes(item.reference.asset_type));
    if (!bound.length) return;
    const index = project ? await api.getAssetReferenceIndex(project) : await api.getAssetLibraryIndex();
    for (const item of bound) {
        const ref = item.reference!;
        const assets = index.assets.filter(asset => asset.asset_id === ref.asset_id && asset.asset_type === ref.asset_type
            && (!ref.source_container_id || asset.source_container_id === ref.source_container_id));
        if (assets.length !== 1 || !assets[0].variants?.some(variant => variant.id === ref.variant_id)
            || (item.auto && assets[0].selected_variant_id !== ref.variant_id)) throw new Error("Reference changed");
    }
}


type Design = {
    constraints?: unknown;
    dimensions?: {length_cm?: number};
    spatial_constraints?: {dimensionsM?: number[]; gripLocalM?: number[]; buildings?: unknown[]};
    visual_constraints?: {key_light_direction?: string; forbidden_light_directions?: string[]};
};
type Asset = {
    id: string;
    name: string;
    character_design?: {design_revisions?: {design?: Design}[]};
    asset_design?: {design_draft?: Design};
};
type Workspace = {characters?: Asset[]; scenes?: Asset[]; props?: Asset[]};

export function workspaceConstraints(workspace: Workspace, refs: TavernReference[]) {
    const positive: string[] = [];
    const negative: string[] = [];
    for (const {reference} of refs) {
        if (!reference) continue;
        const {asset_type, asset_id} = reference;
        const assets = asset_type === "character" ? workspace.characters : asset_type === "scene" ? workspace.scenes : asset_type === "prop" ? workspace.props : undefined;
        const asset = assets?.find(item => item.id === asset_id);
        if (!asset) continue;
        const draft = asset_type === "character"
            ? asset.character_design?.design_revisions?.at(-1)?.design
            : asset.asset_design?.design_draft;
        const constraints = normalizeCharacterConstraints(draft?.constraints);
        const keep = [...constraints.must_keep];
        const avoid = [...constraints.negative_prompt];
        if (asset_type === "scene") {
            const light = draft?.visual_constraints;
            if (light?.key_light_direction && light.key_light_direction !== "unspecified") keep.push("主光方向：" + light.key_light_direction);
            if (light?.forbidden_light_directions?.length) avoid.push("光照方向：" + light.forbidden_light_directions.join("、"));
            if (draft?.spatial_constraints?.buildings?.length) keep.push("建筑布局：" + JSON.stringify(draft.spatial_constraints.buildings));
        }
        if (asset_type === "prop") {
            if (draft?.dimensions?.length_cm) keep.push("长度 " + draft.dimensions.length_cm + " cm");
            const spatial = draft?.spatial_constraints;
            if (spatial?.dimensionsM?.length) keep.push("尺寸（米）：" + spatial.dimensionsM.join(" × "));
            if (spatial?.gripLocalM?.length) keep.push("握持位置（米）：" + spatial.gripLocalM.join(", "));
        }
        if (keep.length) positive.push(asset.name + "：" + keep.join("；"));
        if (avoid.length) negative.push(asset.name + "：" + avoid.join("；"));
    }
    return {positive:positive.join("\n"), negative:negative.join("\n")};
}
