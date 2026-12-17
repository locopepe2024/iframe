"use client";
/**
 * CastWorkbenchModal — generate / iterate / pick the reference image for a
 * single Cast entity (character | scene | prop).
 *
 * Design intent (per design grill 2026-05-26):
 *   · One prompt — the legacy headshot/full_body/three_view triplet is fused
 *     into a single 'character reference sheet' composition for characters.
 *     Scenes and props each have their own template too.
 *   · Prompt template is pre-filled (entity name + entity description +
 *     composition guidance) but fully editable.
 *   · Generated variants land in a side gallery; clicking one selects it
 *     as the entity's reference image (calls selectAssetVariant). Multiple
 *     re-rolls accumulate so the user can compare.
 *   · Per-project toast surfaces success/error across the long round-trip
 *     (asset generation can take 20-60s).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { motion, AnimatePresence } from "framer-motion";
import { X, Sparkles, Loader2, Check, RefreshCw, Wand2, Star, Upload, Trash2, Library } from "lucide-react";
import { useTranslations } from "next-intl";
import { agentRequest, api, type AssetImageReviewProjection, type AssetImageReviewRequest, type AssetLibraryReference, type AssetReferenceIndexEntry } from "@/lib/api";
import { useProjectStore, IMAGE_MODELS } from "@/store/projectStore";
import {
    createSingleFlightTaskStatusPoller,
    mergeAssetTaskResult,
    normalizeTaskFailureDetail,
} from "@/lib/assetTaskPolling";
import { resolveAssetGenerationModel } from "@/lib/modelCatalog";
import { toast } from "@/store/toastStore";
import { getAssetUrl } from "@/lib/utils";
import { AssetIndexPreview } from "@/components/shared/AssetIndexPreview";
import { searchStructuredAssets, type AssetSearchScope, type AssetSearchType } from "@/lib/structuredAssetSearch";
import { searchReferenceCandidates, selectedReferenceCandidates } from "@/lib/referenceCandidateSearch";
import AssetImageSubmissionReview from "@/components/shared/AssetImageSubmissionReview";
import PreviewImage from "@/components/shared/preview/PreviewImage";
import GroupedModelGrid from "@/components/common/GroupedModelGrid";
import ReferencePromptEditor, {
    type ReferenceCandidate,
    type ReferenceSuggestion,
} from "@/components/modules/playground/ReferencePromptEditor";
import { getAssetPlanEntries } from "@/lib/episodeAssetPlan";
import type { EpisodeVisualContext } from "@/lib/directorShootingPlan";
import VideoPolishReview, { type VideoPolishMessages } from "../storyboard-r2v/VideoPolishReview";

export type CastKind = "character" | "scene" | "prop";

// Module-level poll registry — survives modal close/reopen.
export const activePolls = new Map<string, ReturnType<typeof setInterval>>();
const pendingSelections = new Map<string, string>();
const selectionVersions = new Map<string, number>();

function selectionKey(projectId: string, kind: CastKind, entityId: string) {
    return `${projectId}:${kind}:${entityId}`;
}

function withSelectedVariant(project: any, kind: CastKind, entityId: string, variantId: string): any {
    const field = kind === "character" ? "characters" : kind === "scene" ? "scenes" : "props";
    return {
        ...project,
        [field]: (project[field] || []).map((asset: any) => {
            if (asset.id !== entityId) return asset;
            const sheetVariant = kind === "character"
                ? asset.reference_sheet?.image_variants?.find((item: any) => item.id === variantId)
                : null;
            if (sheetVariant) return {
                ...asset,
                reference_sheet: { ...asset.reference_sheet, selected_image_id: variantId },
                image_url: sheetVariant.url,
            };
            const unit = kind === "character" ? asset.full_body_asset : asset.image_asset;
            const variant = unit?.variants?.find((item: any) => item.id === variantId);
            if (!variant) return asset;
            if (kind === "character") return {
                ...asset,
                full_body_asset: { ...unit, selected_id: variantId },
                full_body_image_url: variant.url,
                image_url: variant.url,
            };
            return { ...asset, image_asset: { ...unit, selected_id: variantId }, image_url: variant.url };
        }),
    };
}

export function startAssetPoll(
    entityId: string,
    taskId: string,
    projectId: string,
    kind: CastKind,
    generationType: string,
    t: ReturnType<typeof useTranslations<"castWorkbench">>,
    getStore: () => {
        updateProject: (id: string, data: any) => void;
        removeGeneratingTask: (assetId: string, generationType: string) => void;
        getProject: (id: string) => any;
    },
    progressToastId?: string,
) {
    if (activePolls.has(entityId)) return;
    let interval: ReturnType<typeof setInterval>;
    const pollOnce = createSingleFlightTaskStatusPoller(
        () => api.getTaskStatus(taskId),
        (status) => status?.status === "completed" || status?.status === "failed",
        (status) => {
            const key = selectionKey(projectId, kind, entityId);
            const selectionVersionBeforeRead = selectionVersions.get(key) || 0;
            if (status?.status === "completed") {
                clearInterval(interval);
                activePolls.delete(entityId);
                if (progressToastId) toast.dismiss(progressToastId);
                const { updateProject, removeGeneratingTask, getProject } = getStore();
                const current = getProject(projectId);
                const currentEntity = current?.id === projectId
                    ? (kind === "character" ? current.characters : kind === "scene" ? current.scenes : current.props)?.find((item: any) => item.id === entityId)
                    : null;
                const pending = pendingSelections.get(key);
                const selected = pending || (selectionVersionBeforeRead !== (selectionVersions.get(key) || 0)
                    ? readSelectedId(currentEntity, kind)
                    : null);
                const statusAssetId = status.asset_id || status.asset?.id;
                const statusTypeMatches = kind === "character"
                    ? ["character", "full_body", "head_shot"].includes(status.asset_type || "")
                    : status.asset_type === kind;
                const patch = statusAssetId === entityId && statusTypeMatches
                    ? mergeAssetTaskResult(current, status)
                    : null;
                let merged = patch && current ? { ...current, ...patch } : null;
                if (merged && selected) merged = withSelectedVariant(merged, kind, entityId, selected);
                if (merged && patch) {
                    const field = kind === "character" ? "characters" : kind === "scene" ? "scenes" : "props";
                    updateProject(projectId, { [field]: merged[field] });
                } else {
                    console.error("Completed asset task did not include its target asset snapshot", taskId);
                }
                removeGeneratingTask(entityId, generationType);
                const entityPool = (kind === "character" ? merged?.characters : kind === "scene" ? merged?.scenes : merged?.props) || [];
                const updatedEntity = entityPool.find((e: any) => e.id === entityId);
                const count = updatedEntity ? readVariants(updatedEntity, kind).length : 0;
                if (updatedEntity) {
                    toast.success(t("toastVariantDone"), { body: t("toastVariantDoneBody", { count }) });
                } else {
                    toast.success(t("toastGenDone", { kind: t(`kind.${kind}`) }));
                }
            } else if (status?.status === "failed") {
                clearInterval(interval);
                activePolls.delete(entityId);
                if (progressToastId) toast.dismiss(progressToastId);
                const { removeGeneratingTask } = getStore();
                removeGeneratingTask(entityId, generationType);
                toast.error(t("toastGenErr"), {
                    body: normalizeTaskFailureDetail(status?.error) || t("toastGenErrUnknown"),
                });
            }
        },
    );
    interval = setInterval(() => {
        void pollOnce().catch((err) => {
            clearInterval(interval);
            activePolls.delete(entityId);
            if (progressToastId) toast.dismiss(progressToastId);
            const { removeGeneratingTask } = getStore();
            removeGeneratingTask(entityId, generationType);
            toast.error(t("toastPollErr"), { body: t("toastPollErrBody") });
        });
    }, 2500);
    activePolls.set(entityId, interval);
}

interface CastWorkbenchModalProps {
    isOpen: boolean;
    kind: CastKind | null;
    entityId: string | null;
    onClose: () => void;
}

interface ImageVariant {
    id: string;
    url: string;
    is_favorited?: boolean;
    reference_view_role?: string;
    reference_distance?: string;
}

type ReferenceLibraryAsset = AssetReferenceIndexEntry;

type CharacterTemplate = "simple" | "detailed" | "face_focus" | "design_sheet";

const CHARACTER_TEMPLATES: Record<CharacterTemplate, {
    labelKey: string;
    descKey: string;
    composition: string;
    negativeAppend: string;
    comingSoon?: boolean;
    exampleImage?: string;
}> = {
    simple: {
        labelKey: "tplSimpleLabel",
        descKey: "tplSimpleDesc",
        composition: "构图：单张统一的角色参考图，无边框或分隔框，浅灰色中性背景。左半部分为头部近景肖像（肩部以上，正面朝向，面部细节清晰）；右半部分为三个等大的全身站立姿势，依次展示正面、侧面和背面，从头到脚完整可见，姿势放松自然。所有视图使用统一的柔和摄影棚光线，避免硬阴影，光照均匀。",
        negativeAppend: "text, labels, watermark, UI overlay, panel borders, frames, multiple separate images",
        exampleImage: "/assets/templates/simple-triview.png",
    },
    detailed: {
        labelKey: "tplDetailedLabel",
        descKey: "tplDetailedDesc",
        composition: "构图：单张统一的详细角色参考图，无边框或分隔框，浅灰色中性背景。左侧为三个并排的全身站立视图，依次展示正面、侧面和背面，从头到脚完整可见，姿势放松自然；右上为头部近景肖像（肩部以上，面部细节清晰）；右下为三个较小的头部角度特写，展示正面、四分之三侧面和侧面。所有视图使用统一的柔和摄影棚光线，避免硬阴影，整体光照均匀。",
        negativeAppend: "text, labels, watermark, UI overlay, panel borders, frames, multiple separate images",
        exampleImage: "/assets/templates/detailed-reference.png",
    },
    face_focus: {
        labelKey: "tplFaceFocusLabel",
        descKey: "tplFaceFocusDesc",
        composition: "构图：专业人脸设计参考板，单张统一画面，干净浅灰色中性背景。上排展示正面、左前45度、右前45度和侧面头部肖像；下排展示自然、微笑、严肃、惊讶四种表情特写，并加入眼睛、眉形、鼻型、嘴唇和发际线的清晰细节。保持同一角色的脸型、五官比例、肤色、发型和年龄一致，柔和均匀摄影棚光线，避免硬阴影和文字标注。",
        negativeAppend: "text, labels, watermark, UI overlay, panel borders, frames, multiple separate images, inconsistent face, different person, deformed eyes, asymmetrical features",
        exampleImage: "/assets/templates/detailed-reference.png",
    },
    design_sheet: {
        labelKey: "tplDesignSheetLabel",
        descKey: "tplDesignSheetDesc",
        composition: "构图：专业角色设定图，单张统一画面，深蓝黑色赛博朋克主题背景，带有低调的霓虹电路纹理。画面分为带细边框的标注区域：左上为大幅角色肖像（半身、四分之三角度、情绪化轮廓光）；中间为正面、侧面和背面三个全身站立视图；右上为四个表情特写；左下为眼部、颈部纹身、服装材质和装备等细节特写；右下为包含姓名、年龄、特征和能力的角色信息区。电影感光线，高细节，概念设计质量。",
        negativeAppend: "watermark, UI overlay, signature, low quality, distorted anatomy, multiple separate images",
        comingSoon: true,
        exampleImage: "/assets/templates/design-sheet.png",
    },
};

function buildTemplate(kind: CastKind, entity: any, template?: CharacterTemplate): string {
    const name = entity?.name || "";
    const desc = entity?.description || "";
    const charDesc = `${name}${desc ? "，" + desc : ""}`;

    if (kind === "character") {
        const tpl = CHARACTER_TEMPLATES[template || "simple"];
        return `${charDesc}\n\n${tpl.composition}`;
    }
    if (kind === "scene") {
        return `${name}${desc ? "：" + desc : ""}\n\n场景参考图：按上述描述呈现场所、空间层次与画面主体；构图、人物分布和光影由本次提示词及所选参考图确定。`;
    }
    return `${name}${desc ? "：" + desc : ""}\n\n构图：中性灰背景下的产品摄影风格，单张统一画面，无边框或分隔框。主体以轻微侧角居中展示，并辅以材质和纹理的细节特写。使用干净均匀的摄影棚光线，在主体下方保留轻微自然阴影。`;
}

function getTemplateNegative(kind: CastKind, template?: CharacterTemplate): string {
    if (kind === "character") {
        const tpl = CHARACTER_TEMPLATES[template || "simple"];
        return tpl.negativeAppend;
    }
    return "text, labels, watermark, UI overlay, panel borders, frames";
}

/** Variants live in different slots depending on kind + legacy schema:
 *  · character → reference_sheet.image_variants (new) or full_body_asset.variants (legacy)
 *  · scene → image_asset.variants
 *  · prop → image_asset.variants
 *  Returns a normalized [{id, url, is_favorited?}] list. */
function readVariants(entity: any, kind: CastKind): ImageVariant[] {
    if (!entity) return [];
    if (kind === "character") {
        const sheet = entity?.reference_sheet?.image_variants ?? [];
        if (sheet.length > 0) {
            return sheet.map((v: any) => ({ id: v.id, url: v.url, is_favorited: v.is_favorited, reference_view_role: v.reference_view_role, reference_distance: v.reference_distance }));
        }
        const legacy = entity?.full_body_asset?.variants ?? [];
        return legacy.map((v: any) => ({ id: v.id, url: v.url, is_favorited: v.is_favorited, reference_view_role: v.reference_view_role, reference_distance: v.reference_distance }));
    }
    const arr = entity?.image_asset?.variants ?? [];
    return arr.map((v: any) => ({ id: v.id, url: v.url, is_favorited: v.is_favorited, reference_view_role: v.reference_view_role, reference_distance: v.reference_distance }));
}

/**
 * The Cast gallery intentionally prefers the canonical character sheet, but
 * an asset-library picker must expose every reusable character image variant.
 * Older records may only have a full-body, three-view, or headshot container.
 */
function readLibraryVariants(entity: any, kind: CastKind): ImageVariant[] {
    if (!entity) return [];
    if (kind !== "character") return readVariants(entity, kind);

    const containers = [
        entity?.reference_sheet?.image_variants,
        entity?.full_body_asset?.variants,
        entity?.three_view_asset?.variants,
        entity?.headshot_asset?.variants,
    ];
    const seen = new Set<string>();
    return containers.flatMap((items: any[] | undefined) => (items || []).flatMap((v: any) => {
        if (!v?.id || seen.has(v.id)) return [];
        seen.add(v.id);
        return [{
            id: v.id,
            url: v.url,
            is_favorited: v.is_favorited,
            reference_view_role: v.reference_view_role,
            reference_distance: v.reference_distance,
        }];
    }));
}

function readSelectedId(entity: any, kind: CastKind): string | null {
    if (!entity) return null;
    if (kind === "character") {
        return entity?.reference_sheet?.selected_image_id
            ?? entity?.full_body_asset?.selected_id
            ?? null;
    }
    return entity?.image_asset?.selected_id ?? null;
}

export default function CastWorkbenchModal({ isOpen, kind, entityId, onClose }: CastWorkbenchModalProps) {
    const t = useTranslations("castWorkbench");
    const currentProject = useProjectStore((state) => state.currentProject);
    const allProjects = useProjectStore((state) => state.projects);
    const updateProject = useProjectStore((state) => state.updateProject);
    const generatingTasks = useProjectStore((state) => state.generatingTasks);
    const addGeneratingTask = useProjectStore((state) => state.addGeneratingTask);
    const removeGeneratingTask = useProjectStore((state) => state.removeGeneratingTask);

    // Look up the live entity from the store so it stays in sync after
    // generation calls patch the project.
    const entity = useMemo(() => {
        if (!entityId || !kind || !currentProject) return null;
        const pool: any[] = kind === "character"
            ? currentProject.characters || []
            : kind === "scene"
                ? currentProject.scenes || []
                : currentProject.props || [];
        return pool.find((e: any) => e.id === entityId) ?? null;
    }, [currentProject, entityId, kind]);

    const [deletedVariantIds, setDeletedVariantIds] = useState<string[]>([]);
    const deletedVariantIdsRef = useRef(new Set<string>());
    const variants = useMemo(() => readVariants(entity, kind ?? "character").filter((variant) => !deletedVariantIds.includes(variant.id)), [entity, kind, deletedVariantIds]);
    const selectedId = useMemo(() => {
        const selected = readSelectedId(entity, kind ?? "character");
        return deletedVariantIds.includes(selected || "") ? variants.at(-1)?.id ?? null : selected;
    }, [entity, kind, deletedVariantIds, variants]);

    const uploadInput = useRef<HTMLInputElement>(null);
    const [uploading, setUploading] = useState(false);
    const [prompt, setPrompt] = useState("");
    const [sceneNegativePrompt, setSceneNegativePrompt] = useState(getTemplateNegative("scene"));
    const [assetDesignNotes, setAssetDesignNotes] = useState("");
    const [assetDesignRequirements, setAssetDesignRequirements] = useState("");
    const [assetDesignUnresolved, setAssetDesignUnresolved] = useState<string[]>([]);
    const [sceneAssetExtraction, setSceneAssetExtraction] = useState<{
        asset_baseline: Record<string, string | string[]>;
        shot_only_content: string[];
    } | null>(null);
    const [assetDesigning, setAssetDesigning] = useState(false);
    const [assetDesignReview, setAssetDesignReview] = useState<{
        source: string; request: Record<string, unknown>; messages: VideoPolishMessages;
        reviewToken: string; formatNote: string;
    } | null>(null);
    const [assetDesignSaving, setAssetDesignSaving] = useState(false);
    const [episodeVisualContext, setEpisodeVisualContext] = useState<EpisodeVisualContext | null>(null);
    const [batchSize, setBatchSize] = useState(1);
    const [aspectRatioOverride, setAspectRatioOverride] = useState<string | null>(null);
    const [modelOverride, setModelOverride] = useState<string | null>(null);
    const [imageGenerationMode, setImageGenerationMode] = useState<"text" | "reference">("text");
    const [galleryFilter, setGalleryFilter] = useState<"all" | "favorited">("all");
    const [deletingVariantId, setDeletingVariantId] = useState<string | null>(null);
    // A selected/uploaded image is only an available candidate. It becomes a
    // provider input after the user inserts its explicit @ token below.
    const [availableReferences, setAvailableReferences] = useState<AssetLibraryReference[]>([]);
    const [promptReferences, setPromptReferences] = useState<AssetLibraryReference[]>([]);
    const [mention, setMention] = useState<ReferenceSuggestion | null>(null);
    const [libraryPickerOpen, setLibraryPickerOpen] = useState(false);
    const [libraryQuery, setLibraryQuery] = useState("");
    const [libraryType, setLibraryType] = useState<AssetSearchType>("all");
    const [libraryScope, setLibraryScope] = useState<AssetSearchScope>("all");
    const [referenceLibraryAssets, setReferenceLibraryAssets] = useState<ReferenceLibraryAsset[]>([]);
    const [referenceRefresh, setReferenceRefresh] = useState(0);
    const generating = generatingTasks.some((t) => t.assetId === entityId);
    const [submitting, setSubmitting] = useState(false);
    const [pendingImageReview, setPendingImageReview] = useState<AssetImageReviewRequest | null>(null);
    const submissionInFlight = useRef(false);
    const generationBusy = generating || submitting;
    const planEntries = useMemo(() => kind === "scene" && entityId
        ? getAssetPlanEntries(episodeVisualContext, "scene", entityId)
        : [], [kind, entityId, episodeVisualContext]);

    useEffect(() => {
        if (!isOpen || kind !== "scene" || !currentProject?.id) {
            setEpisodeVisualContext(null);
            return;
        }
        let active = true;
        setEpisodeVisualContext(null);
        void api.getEpisodeVisualContext(currentProject.id)
            .then((result) => { if (active) setEpisodeVisualContext(result.context); })
            .catch(() => { if (active) setEpisodeVisualContext(null); });
        return () => { active = false; };
    }, [isOpen, kind, currentProject?.id]);
    // Resolve the selected model against the current live catalog before both
    // rendering and submitting. A project can retain a SKU that was removed
    // upstream (for example `gpt-image-2.5-flare`); using that raw value here
    // would bypass the refreshed selector and submit the retired SKU anyway.
    const requestedModelId = modelOverride || currentProject?.model_settings?.t2i_model;
    const selectedModelId = resolveAssetGenerationModel(requestedModelId);
    const isGptImage2 = selectedModelId === "gpt-image-2" || selectedModelId === "uniart/gpt-image-2";
    const [selectedTemplate, setSelectedTemplate] = useState<CharacterTemplate>("simple");
    const [pendingTemplate, setPendingTemplate] = useState<CharacterTemplate | null>(null);
    const [promptDirty, setPromptDirty] = useState(false);
    const lastSeededEntityId = useRef<string | null>(null);
    const selectionQueue = useRef<Promise<void>>(Promise.resolve());
    const overlayMouseDown = useRef(false);

    useEffect(() => {
        deletedVariantIdsRef.current.clear();
        setDeletedVariantIds([]);
        setAvailableReferences([]);
        setPromptReferences([]);
        setPendingImageReview(null);
        setMention(null);
        setLibraryPickerOpen(false);
        setAssetDesignNotes("");
        setAssetDesignRequirements("");
        setAssetDesignUnresolved([]);
        setSceneAssetExtraction(null);
        setSceneNegativePrompt(getTemplateNegative("scene"));
    }, [entityId, kind]);

    useEffect(() => {
        if (!isOpen || !currentProject) {
            setReferenceLibraryAssets([]);
            return;
        }
        let active = true;
        void api.getAssetReferenceIndex(currentProject.id)
            .then((index) => {
                if (active) setReferenceLibraryAssets(index.assets.flatMap((asset) => {
                    const variants = asset.variants.filter((variant) => !deletedVariantIdsRef.current.has(variant.id));
                    return variants.length ? [{ ...asset, variants }] : [];
                }));
            })
            .catch(() => {
                if (active) setReferenceLibraryAssets([]);
            });
        return () => { active = false; };
    }, [isOpen, currentProject?.id, currentProject?.characters, currentProject?.scenes, currentProject?.props, referenceRefresh]);

    const visibleReferenceLibraryAssets = useMemo(() => referenceLibraryAssets.flatMap((asset) => {
        const variants = asset.variants.filter((variant) => !deletedVariantIds.includes(variant.id));
        return variants.length ? [{ ...asset, variants }] : [];
    }), [referenceLibraryAssets, deletedVariantIds]);
    const searchedReferenceLibraryAssets = useMemo(() => searchStructuredAssets(
        visibleReferenceLibraryAssets,
        { query: libraryQuery, type: libraryType, scope: libraryScope },
    ), [visibleReferenceLibraryAssets, libraryQuery, libraryType, libraryScope]);

    const visibleAvailableReferences = useMemo(() => availableReferences.flatMap((reference) => {
        const asset = visibleReferenceLibraryAssets.find((item) =>
            item.asset_type === reference.asset_type && item.asset_id === reference.asset_id,
        );
        const variant = asset?.variants.find((item) => item.id === reference.variant_id);
        return asset && variant ? [{ reference, asset, variant }] : [];
    }), [availableReferences, visibleReferenceLibraryAssets]);

    const activePromptReferences = useMemo(() => promptReferences.filter((reference) =>
        visibleAvailableReferences.some(({ reference: candidate }) => candidate.asset_type === reference.asset_type
            && candidate.asset_id === reference.asset_id
            && candidate.variant_id === reference.variant_id),
    ), [visibleAvailableReferences, promptReferences]);

    const referenceCandidates = useMemo<ReferenceCandidate[]>(() => {
        const labels = new Set<string>();
        return visibleReferenceLibraryAssets.flatMap((asset) => asset.variants.flatMap((variant, index) => {
            const reference: AssetLibraryReference = { asset_type: asset.asset_type, asset_id: asset.asset_id, variant_id: variant.id };
            const alreadyAvailable = availableReferences.some((item) => item.asset_type === reference.asset_type && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id);
            if (!alreadyAvailable && availableReferences.length >= 9) return [];
            const variantLabel = variant.display_name || variant.reference_view_role || variant.reference_distance || `未命名素材 ${index + 1}`;
            const baseLabel = asset.variants.length > 1 ? `${asset.name} · ${variantLabel}` : asset.name;
            let label = baseLabel;
            let suffix = 2;
            while (labels.has(label)) label = `${baseLabel} ${suffix++}`;
            labels.add(label);
            return [{
                label,
                previewRef: { source_scope: asset.source_scope, source_container_id: asset.source_container_id,
                    asset_type: asset.asset_type, asset_id: asset.asset_id, variant_id: variant.id },
                sourceLabel: asset.source_scope,
                variantLabel,
                description: asset.description,
                reference,
            }];
        }));
    }, [visibleReferenceLibraryAssets, availableReferences]);

    const selectedCandidates = useMemo(() => selectedReferenceCandidates(referenceCandidates, availableReferences), [referenceCandidates, availableReferences]);
    const matchingReferenceCandidates = useMemo(() => searchReferenceCandidates(selectedCandidates, mention?.query ?? ""), [mention, selectedCandidates]);

    // Reset prompt to template ONLY when the entity changes (not on every
    // open) so the user's in-flight edits aren't clobbered if they happen
    // to flip the modal closed and back. Clearing happens via the reset
    // button or kind/entity switch.
    useEffect(() => {
        if (!isOpen || !entity || !kind) return;
        if (lastSeededEntityId.current !== entity.id) {
            setPrompt(buildTemplate(kind, entity, selectedTemplate));
            const saved = entity.asset_design?.design_draft || entity.asset_design || {};
            setAssetDesignNotes(typeof saved.visual_notes === "string" ? saved.visual_notes : "");
            setAssetDesignRequirements(typeof saved.user_requirements === "string" ? saved.user_requirements : "");
            setAssetDesignUnresolved(Array.isArray(saved.unresolved) ? saved.unresolved : []);
            setSceneAssetExtraction(kind === "scene" && saved.asset_baseline
                ? { asset_baseline: saved.asset_baseline, shot_only_content: saved.shot_only_content || [] }
                : null);
            setPromptDirty(false);
            lastSeededEntityId.current = entity.id;
        }
    }, [isOpen, entity, kind, selectedTemplate]);

    useEffect(() => {
        setAvailableReferences([]);
        setPromptReferences([]);
        setMention(null);
        setLibraryPickerOpen(false);
    }, [currentProject?.id, entity?.id, kind]);

    const assetDesignRequest = {
        model: selectedModelId,
        project_id: currentProject?.id || "",
        asset_id: entity?.id || "",
        asset_type: kind,
        asset_name: entity?.name || "",
        description: entity?.description || entity?.name || "",
        current_draft: assetDesignNotes,
        user_requirements: assetDesignRequirements,
        confirmed_design: entity?.asset_design?.design_revisions?.at(-1)?.design?.visual_notes || "",
    };
    const assetDesignSource = JSON.stringify(assetDesignRequest);
    const assetDesignSourceRef = useRef(assetDesignSource);
    assetDesignSourceRef.current = assetDesignSource;
    useEffect(() => { setAssetDesignReview(null); }, [assetDesignSource]);

    if (!isOpen || !kind || !entity || !currentProject) return null;

    const ms = currentProject.model_settings;
    const defaultAspectRatio = kind === "character"
        ? (ms?.character_aspect_ratio || "9:16")
        : kind === "scene"
            ? (ms?.scene_aspect_ratio || "16:9")
            : (ms?.prop_aspect_ratio || "1:1");
    const effectiveAspectRatio = aspectRatioOverride || defaultAspectRatio;

    const handleResetTemplate = () => {
        setPrompt(buildTemplate(kind, entity, selectedTemplate));
        setPromptDirty(false);
        setPromptReferences([]);
        setMention(null);
    };

    const handleGenerateAssetDesign = async () => {
        if (kind === "character" || !selectedModelId || assetDesigning) return;
        setAssetDesigning(true);
        setAssetDesignReview(null);
        try {
            const source = assetDesignSource;
            const preview = await agentRequest<{ messages: VideoPolishMessages; review_token: string; format_note: string }>(
                "/asset-design/draft/preview", "POST", assetDesignRequest);
            if (assetDesignSourceRef.current === source) setAssetDesignReview({
                source, request: assetDesignRequest, messages: preview.messages,
                reviewToken: preview.review_token, formatNote: preview.format_note,
            });
        } catch (error: any) {
            toast.error("设计草稿预览失败", { body: String(error?.message || "请重试") });
        } finally {
            setAssetDesigning(false);
        }
    };

    const confirmAssetDesign = async () => {
        const review = assetDesignReview;
        if (!review) return;
        if (review.source !== assetDesignSourceRef.current) {
            setAssetDesignReview(null);
            toast.error("资产输入已变化，请重新预览");
            return;
        }
        setAssetDesigning(true);
        try {
            const result = await agentRequest<{ visual_notes: string; unresolved?: string[]; uncertainties?: string[];
                asset_baseline?: Record<string, string | string[]>; shot_only_content?: string[] }>("/asset-design/draft", "POST", {
                ...review.request, reviewed_messages: review.messages, review_token: review.reviewToken,
            });
            setAssetDesignReview(null);
            if (review.source !== assetDesignSourceRef.current) return;
            const notes = String(result?.visual_notes || "").trim();
            if (!notes) throw new Error("设计模型未返回视觉方案");
            setAssetDesignNotes(notes);
            setAssetDesignUnresolved(Array.isArray(result?.uncertainties) ? result.uncertainties
                : Array.isArray(result?.unresolved) ? result.unresolved : []);
            setSceneAssetExtraction(kind === "scene" && result.asset_baseline
                ? { asset_baseline: result.asset_baseline, shot_only_content: result.shot_only_content || [] }
                : null);
            setPrompt(`${entity.name}：${notes}\n\n${kind === "scene"
                ? "场景参考图：根据已确认的空间设定及本次画面要求安排构图、人物和光影。"
                : "构图：产品摄影式单体展示，突出轮廓、材质、比例和关键结构。"}`);
            setPromptDirty(true);
        } catch (error: any) {
            toast.error("设计草稿生成失败", { body: String(error?.message || "请重试") });
        } finally {
            setAssetDesigning(false);
        }
    };

    const handleSaveAssetDesign = async (confirmed: boolean) => {
        if (kind === "character" || !assetDesignNotes.trim() || assetDesignSaving) return;
        setAssetDesignSaving(true);
        try {
            const updated = await api.updateAssetAttributes(currentProject.id, entity.id, kind, {
                asset_design: {
                    visual_notes: assetDesignNotes.trim(),
                    ...(kind === "scene" && sceneAssetExtraction ? sceneAssetExtraction : {}),
                    user_requirements: assetDesignRequirements.trim(),
                    unresolved: confirmed ? [] : assetDesignUnresolved,
                    confirmed,
                },
            });
            updateProject(currentProject.id, updated);
            setAssetDesignUnresolved(confirmed ? [] : assetDesignUnresolved);
            toast.success(confirmed ? "设计已确认" : "设计草稿已保存");
        } catch (error: any) {
            toast.error("保存设计失败", { body: String(error?.message || "请重试") });
        } finally {
            setAssetDesignSaving(false);
        }
    };

    const addAvailableReference = (asset: ReferenceLibraryAsset, variant: ImageVariant) => {
        const reference: AssetLibraryReference = {
            asset_type: asset.asset_type,
            asset_id: asset.asset_id,
            variant_id: variant.id,
        };
        setAvailableReferences((current) => {
            const exists = current.some((item) => item.asset_type === reference.asset_type
                && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id);
            if (exists || current.length >= 9) return current;
            return [...current, reference];
        });
    };

    const toggleAvailableReference = (asset: ReferenceLibraryAsset, variant: ImageVariant) => {
        const reference: AssetLibraryReference = {
            asset_type: asset.asset_type,
            asset_id: asset.asset_id,
            variant_id: variant.id,
        };
        setAvailableReferences((current) => {
            const exists = current.some((item) => item.asset_type === reference.asset_type
                && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id);
            if (exists) return current.filter((item) => !(item.asset_type === reference.asset_type
                && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id));
            if (current.length >= 9) return current;
            return [...current, reference];
        });
    };

    const retainUploadedVariantInIndex = (asset: ReferenceLibraryAsset, variant: ImageVariant) => {
        setReferenceLibraryAssets((current) => {
            const keyMatches = (item: ReferenceLibraryAsset) => item.asset_type === asset.asset_type
                && item.asset_id === asset.asset_id;
            const existing = current.find(keyMatches);
            if (!existing) return [...current, { ...asset, variants: [variant] }];
            if (existing.variants.some((item) => item.id === variant.id)) return current;
            return current.map((item) => keyMatches(item)
                ? { ...item, selected_variant_id: variant.id, variants: [...item.variants, variant] }
                : item);
        });
    };

    const removeAvailableReference = (reference: AssetLibraryReference) => {
        setAvailableReferences((current) => current.filter((item) => !(item.asset_type === reference.asset_type
            && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id)));
        setPromptReferences((current) => current.filter((item) => !(item.asset_type === reference.asset_type
            && item.asset_id === reference.asset_id && item.variant_id === reference.variant_id)));
    };

    const handleTemplateSwitch = (tpl: CharacterTemplate) => {
        if (tpl === selectedTemplate) return;
        // design_sheet (comingSoon) is gated on gpt-image-2 — the button
        // unlocks when isGptImage2, so allow the switch too.
        if (CHARACTER_TEMPLATES[tpl].comingSoon && !isGptImage2) return;
        if (promptDirty) {
            setPendingTemplate(tpl);
        } else {
            setSelectedTemplate(tpl);
            setPrompt(buildTemplate(kind, entity, tpl));
            setPromptDirty(false);
            setPromptReferences([]);
            setMention(null);
        }
    };

    const confirmTemplateSwitch = () => {
        if (!pendingTemplate) return;
        setSelectedTemplate(pendingTemplate);
        setPrompt(buildTemplate(kind, entity, pendingTemplate));
        setPromptDirty(false);
        setPromptReferences([]);
        setMention(null);
        setPendingTemplate(null);
    };

    const cancelTemplateSwitch = () => {
        setPendingTemplate(null);
    };

    const handleGenerate = async (approved?: { request: AssetImageReviewRequest; review: AssetImageReviewProjection }) => {
        if (submissionInFlight.current) return;
        if (!prompt.trim()) {
            toast.warning(t("toastPromptEmpty"), {
                projectId: currentProject.id,
                projectTitle: currentProject.title,
            });
            return;
        }
        if (!approved) {
            if (imageGenerationMode === "reference" && activePromptReferences.length === 0) {
                toast.warning(t("referenceModeRequiresImage"));
                return;
            }
            if (imageGenerationMode === "text" && activePromptReferences.length > 0) {
                toast.warning(t("referenceModeSelectExplicitly"));
                return;
            }
            setPendingImageReview({
                asset_id: entity.id,
                asset_type: kind,
                generation_type: kind === "character" ? "reference_sheet" : "all",
                prompt: prompt.trim(),
                negative_prompt: kind === "scene" ? sceneNegativePrompt : getTemplateNegative(kind, selectedTemplate),
                batch_size: Math.max(1, Math.min(4, batchSize)),
                model_name: selectedModelId,
                aspect_ratio: aspectRatioOverride || undefined,
                references: imageGenerationMode === "reference" ? activePromptReferences : [],
                image_generation_mode: imageGenerationMode,
                apply_style: false,
                preserve_prompt: true,
            });
            return;
        }
        const frozen = approved.request;
        submissionInFlight.current = true;
        setSubmitting(true);
        try {
        if (frozen.image_generation_mode === "reference" && !(frozen.references?.length)) {
            toast.warning(t("referenceModeRequiresImage"), {
                projectId: currentProject.id,
                projectTitle: currentProject.title,
            });
            return;
        }
        if (frozen.image_generation_mode === "text" && frozen.references?.length) {
            toast.warning(t("referenceModeSelectExplicitly"), {
                projectId: currentProject.id,
                projectTitle: currentProject.title,
            });
            return;
        }
        // Refresh project + validate the entity still exists backend-side
        // before submitting. The store can hold a stale character that was
        // deleted server-side, which makes generateAsset 404 with
        // "Character {id} not found". Syncing here both prevents the 404
        // and self-heals the store so the stale card disappears.
        try {
            const fresh = await api.getProject(currentProject.id);
            const pool = kind === "character" ? fresh.characters : kind === "scene" ? fresh.scenes : fresh.props;
            if (!Array.isArray(pool) || !pool.some((e: any) => e.id === entity.id)) {
                toast.error(t("toastEntityGone"), {
                    projectId: currentProject.id,
                    projectTitle: currentProject.title,
                });
                updateProject(currentProject.id, fresh);
                onClose();
                return;
            }
            const freshIndex = (frozen.references?.length || 0) > 0
                ? await api.getAssetReferenceIndex(currentProject.id)
                : null;
            const staleReference = (frozen.references || []).find((reference) => {
                const indexedAsset = freshIndex?.assets.find((item) => item.asset_type === reference.asset_type
                    && item.asset_id === reference.asset_id);
                return !indexedAsset?.variants.some((variant) => variant.id === reference.variant_id);
            });
            if (staleReference) {
                removeAvailableReference(staleReference);
                toast.warning(t("toastReferenceStale"), {
                    projectId: currentProject.id,
                    projectTitle: currentProject.title,
                });
                updateProject(currentProject.id, fresh);
                return;
            }
            updateProject(currentProject.id, fresh);
        } catch {
            // A reference request must never fall through to submission when
            // the fresh index could not be checked. The backend remains the
            // final authority, but avoid sending a known potentially stale ID.
            if ((frozen.references?.length || 0) > 0) {
                toast.error(t("toastReferenceCheckFailed"), {
                    projectId: currentProject.id,
                    projectTitle: currentProject.title,
                });
                return;
            }
        }
        const effectiveBatchSize = frozen.batch_size;
        addGeneratingTask(entity.id, kind === "character" ? "reference_sheet" : "all", effectiveBatchSize);

        const progressId = toast.progress(t("toastGenStart", { kind: t(`kind.${kind}`) }), {
            projectId: currentProject.id,
            projectTitle: currentProject.title,
            body: t("toastGenStartBody"),
        });

        try {
            const resp = await api.generateAsset(
                currentProject.id,
                entity.id,
                kind,
                currentProject.style_preset || "realistic",
                "",
                frozen.generation_type,
                frozen.prompt,
                false,
                frozen.negative_prompt,
                effectiveBatchSize,
                frozen.model_name,
                frozen.aspect_ratio,
                undefined,
                frozen.references || [],
                frozen.image_generation_mode,
                true,
                approved.review.resolution ? approved.review : approved.review.fingerprint,
            );

            const taskId = (resp as any)?._task_id;
            if (taskId) {
                const capturedEntityId = entity.id;
                const capturedKind = kind;
                const capturedProjectId = currentProject.id;
                startAssetPoll(capturedEntityId, taskId, capturedProjectId, capturedKind, kind === "character" ? "reference_sheet" : "all", t, () => ({
                    updateProject: useProjectStore.getState().updateProject,
                    removeGeneratingTask: useProjectStore.getState().removeGeneratingTask,
                    getProject: (projectId) => {
                        const state = useProjectStore.getState();
                        return state.projects.find((project) => project.id === projectId)
                            || (state.currentProject?.id === projectId ? state.currentProject : undefined);
                    },
                }), progressId);
            } else if (resp) {
                toast.dismiss(progressId);
                updateProject(currentProject.id, resp);
                removeGeneratingTask(entity.id, kind === "character" ? "reference_sheet" : "all");
                toast.success(t("toastGenDone", { kind: t(`kind.${kind}`) }));
            }
        } catch (err: any) {
            toast.dismiss(progressId);
            removeGeneratingTask(entity.id, kind === "character" ? "reference_sheet" : "all");
            const detail = err?.response?.data?.detail || err?.message || t("toastGenErrUnknown");
            toast.error(t("toastGenErr"), { body: normalizeTaskFailureDetail(detail) || t("toastGenErrUnknown") });
        }
        } finally {
            submissionInFlight.current = false;
            setSubmitting(false);
        }
    };

    const handleUpload = async (file?: File) => {
        if (!file || uploading) return;
        setUploading(true);
        try {
            const updated = await api.uploadAsset(currentProject.id, kind, entity.id, file,
                kind === "character" ? "reference_sheet" : "image");
            updateProject(currentProject.id, updated);
            const updatedPool = kind === "character"
                ? updated.characters
                : kind === "scene"
                    ? updated.scenes
                    : updated.props;
            const updatedEntity = updatedPool?.find((item: any) => item.id === entity.id);
            const uploadedVariantId = readSelectedId(updatedEntity, kind);
            const uploadedVariant = readLibraryVariants(updatedEntity, kind).find((item) => item.id === uploadedVariantId);
            if (uploadedVariant) {
                const indexedAsset: ReferenceLibraryAsset = {
                    asset_type: kind,
                    asset_id: entity.id,
                    name: entity.name,
                    source_scope: "episode",
                    source_container_id: currentProject.id,
                    selected_variant_id: uploadedVariant.id,
                    variants: [uploadedVariant],
                };
                retainUploadedVariantInIndex(indexedAsset, uploadedVariant);
                addAvailableReference(
                    indexedAsset,
                    uploadedVariant,
                );
            }
            setLibraryPickerOpen(false);
            setGalleryFilter("all");
            toast.success(t("uploadSuccess"));
        } catch (err: any) {
            toast.error(t("uploadFailed"), { body: String(err?.message || t("toastGenErrUnknown")) });
        } finally {
            setUploading(false);
        }
    };

    const handleChooseLibraryVariant = (asset: ReferenceLibraryAsset, variant: ImageVariant) => {
        toggleAvailableReference(asset, variant);
    };

    const handleSelectVariant = (variantId: string) => {
        const projectId = currentProject.id;
        const assetId = entity.id;
        const key = selectionKey(projectId, kind, assetId);
        const version = (selectionVersions.get(key) || 0) + 1;
        selectionVersions.set(key, version);
        pendingSelections.set(key, variantId);
        const previousId = readSelectedId(entity, kind);
        updateProject(projectId, withSelectedVariant(currentProject, kind, assetId, variantId));

        // Serialize writes so a slow earlier selection cannot persist after a newer click.
        selectionQueue.current = selectionQueue.current.then(async () => {
            try {
                const updated = await api.selectAssetVariant(
                    projectId, assetId, kind, variantId,
                    kind === "character" && entity.reference_sheet?.image_variants?.some((v: ImageVariant) => v.id === variantId) ? "reference_sheet" : undefined,
                );
                if (selectionVersions.get(key) !== version) return;
                updateProject(projectId, updated);
                const updatedPool = kind === "character" ? updated.characters : kind === "scene" ? updated.scenes : updated.props;
                const updatedEntity = updatedPool?.find((item: any) => item.id === assetId) || entity;
                const selectedVariant = readLibraryVariants(updatedEntity, kind).find((variant) => variant.id === variantId);
                if (selectedVariant) {
                    const indexedAsset: ReferenceLibraryAsset = {
                        asset_type: kind,
                        asset_id: assetId,
                        name: entity.name,
                        source_scope: "episode",
                        source_container_id: projectId,
                        selected_variant_id: selectedVariant.id,
                        variants: [selectedVariant],
                    };
                    retainUploadedVariantInIndex(indexedAsset, selectedVariant);
                    addAvailableReference(indexedAsset, selectedVariant);
                }
                toast.success(t("toastSelected"), {
                    projectId,
                    projectTitle: currentProject.title,
                    autoCloseMs: 3000,
                });
            } catch (err: any) {
                if (selectionVersions.get(key) !== version) return;
                const latest = useProjectStore.getState().currentProject;
                if (latest?.id === projectId && previousId) {
                    updateProject(projectId, withSelectedVariant(latest, kind, assetId, previousId));
                }
                const detail = err?.response?.data?.detail || err?.message || "select failed";
                toast.error(t("toastSelectErr"), {
                    projectId,
                    projectTitle: currentProject.title,
                    body: String(detail),
                });
            } finally {
                if (selectionVersions.get(key) === version) pendingSelections.delete(key);
            }
        });
    };

    const handleToggleFavorite = async (variantId: string, currentFav: boolean) => {
        try {
            const updated = await api.favoriteAssetVariant(
                currentProject.id,
                entity.id,
                kind,
                variantId,
                !currentFav,
            );
            updateProject(currentProject.id, updated);
        } catch { /* silent — non-critical */ }
    };

    const handleDeleteVariant = async (variantId: string) => {
        if (deletingVariantId || !window.confirm(t("confirmDeleteVariant"))) return;
        setDeletingVariantId(variantId);
        deletedVariantIdsRef.current.add(variantId);
        setDeletedVariantIds((current) => [...current, variantId]);
        try {
            await selectionQueue.current;
            const updated = await api.deleteAssetVariant(currentProject.id, entity.id, kind, variantId);
            updateProject(currentProject.id, updated);
            setAvailableReferences((current) => current.filter((item) => !(
                item.asset_type === kind && item.asset_id === entity.id && item.variant_id === variantId
            )));
            setPromptReferences((current) => current.filter((item) => !(
                item.asset_type === kind && item.asset_id === entity.id && item.variant_id === variantId
            )));
            setReferenceLibraryAssets((current) => current.flatMap((asset) => {
                if (asset.asset_type !== kind || asset.asset_id !== entity.id) return [asset];
                const remaining = asset.variants.filter((variant) => variant.id !== variantId);
                return remaining.length > 0 ? [{ ...asset, variants: remaining }] : [];
            }));
            toast.success(t("toastDeleted"), {
                projectId: currentProject.id,
                projectTitle: currentProject.title,
            });
        } catch (err: any) {
            deletedVariantIdsRef.current.delete(variantId);
            setDeletedVariantIds((current) => current.filter((id) => id !== variantId));
            void api.getAssetReferenceIndex(currentProject.id).then((index) => {
                setReferenceLibraryAssets(index.assets.filter((asset) => asset.variants.length > 0));
            }).catch(() => {});
            const detail = err?.response?.data?.detail || err?.message || t("toastGenErrUnknown");
            toast.error(t("toastDeleteErr"), { body: String(detail) });
        } finally {
            setDeletingVariantId(null);
        }
    };

    const handleUpdateViewMetadata = async (
        variant: ImageVariant,
        patch: Partial<Pick<ImageVariant, "reference_view_role" | "reference_distance">>,
    ) => {
        try {
            const updated = await api.updateAssetVariantMetadata(
                currentProject.id,
                entity.id,
                kind,
                variant.id,
                patch.reference_view_role ?? variant.reference_view_role,
                patch.reference_distance ?? variant.reference_distance,
            );
            updateProject(currentProject.id, updated);
        } catch (err: any) {
            const detail = err?.response?.data?.detail || err?.message || t("toastGenErrUnknown");
            toast.error(t("toastMetadataErr"), { body: String(detail) });
        }
    };

    const filteredVariants = galleryFilter === "favorited"
        ? variants.filter(v => v.is_favorited)
        : variants;
    const compositionSummary = kind === "character"
        ? t(CHARACTER_TEMPLATES[selectedTemplate].descKey)
        : t(kind === "scene" ? "promptHintScene" : "promptHintProp");

    // Per-kind accent — Tailwind JIT can't resolve dynamic `bg-${name}-500/15`,
    // so we ship full class strings per kind keyed off a static record.
    const accentClasses = {
        character: {
            headerPill: "bg-purple-500/15 text-purple-300 border-purple-500/30",
            batchActive: "border-purple-400/60 bg-purple-500/15 text-purple-200",
            variantSelected: "border-purple-400 ring-2 ring-purple-500/40",
            selectBadge: "bg-purple-500",
        },
        scene: {
            headerPill: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
            batchActive: "border-emerald-400/60 bg-emerald-500/15 text-emerald-200",
            variantSelected: "border-emerald-400 ring-2 ring-emerald-500/40",
            selectBadge: "bg-emerald-500",
        },
        prop: {
            headerPill: "bg-amber-500/15 text-amber-300 border-amber-500/30",
            batchActive: "border-amber-400/60 bg-amber-500/15 text-amber-200",
            variantSelected: "border-amber-400 ring-2 ring-amber-500/40",
            selectBadge: "bg-amber-500",
        },
    } as const;
    const accent = accentClasses[kind];

    return createPortal((
        <>
        <AnimatePresence>
            <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                className="fixed inset-0 z-[100] bg-overlay backdrop-blur-sm grid place-items-center p-4"
                onMouseDown={(e) => { overlayMouseDown.current = e.target === e.currentTarget; }}
                onMouseUp={(e) => { if (overlayMouseDown.current && e.target === e.currentTarget) onClose(); overlayMouseDown.current = false; }}
            >
                <motion.div
                    initial={{ scale: 0.96, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    exit={{ scale: 0.96, opacity: 0 }}
                    transition={{ duration: 0.18 }}
                    className="w-[85vw] max-w-[96rem] h-[92vh] flex flex-col rounded-2xl border border-glass-border bg-elevated shadow-[0_24px_64px_-12px_rgba(0,0,0,0.7)] overflow-hidden"
                    onClick={(e) => e.stopPropagation()}
                >
                    {/* Header */}
                    <header className="flex items-center justify-between gap-3 px-5 py-3 border-b border-glass-border">
                        <div className="flex items-center gap-2 min-w-0">
                            <span className={`inline-flex h-7 w-7 items-center justify-center rounded-md border shrink-0 ${accent.headerPill}`}>
                                <Sparkles size={13} />
                            </span>
                            <div className="min-w-0">
                                <p className="font-mono text-[0.625rem] uppercase tracking-[0.16em] text-text-muted">
                                    {t(`kind.${kind}`)} · {variants.length} {t("variants")}
                                </p>
                                <h2 className="text-display font-medium text-foreground truncate">{entity.name}</h2>
                            </div>
                        </div>
                        <button onClick={onClose} aria-label={t("close")} className="p-1.5 rounded-lg hover:bg-hover-bg text-text-muted hover:text-foreground transition-colors">
                            <X size={15} />
                        </button>
                    </header>

                    {/* Body: context (left) + prompt editor (center) + variants gallery (right) */}
                    <div className="flex-1 grid grid-cols-1 md:grid-cols-[220px_minmax(0,1fr)_minmax(0,1.2fr)] divide-x divide-glass-border min-h-0">
                        {/* LEFT — entity context + style baseline + current reference */}
                        <div className="hidden md:flex flex-col gap-3 p-4 overflow-y-auto custom-scrollbar bg-surface/50">
                            {/* Entity metadata */}
                            <div>
                                <p className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted mb-1">
                                    {t(`kind.${kind}`)}
                                </p>
                                <p className="text-[0.875rem] font-medium text-foreground">{entity.name}</p>
                                {entity.description && (
                                    <p className="mt-1.5 text-[0.75rem] leading-relaxed text-text-secondary">
                                        {entity.description}
                                    </p>
                                )}
                            </div>

                            {/* Entity associations — which episodes */}
                            {(() => {
                                const seriesId = currentProject.series_id;
                                if (!seriesId) return null;
                                const siblingEpisodes = allProjects.filter((p: any) => p.series_id === seriesId);
                                const appearsIn = siblingEpisodes.filter((ep: any) => {
                                    const pool: any[] = kind === "character"
                                        ? ep.characters || []
                                        : kind === "scene" ? ep.scenes || [] : ep.props || [];
                                    return pool.some((e: any) => e.id === entity.id || e.name === entity.name);
                                });
                                if (appearsIn.length <= 1) return null;
                                return (
                                    <div className="pt-3 border-t border-glass-border">
                                        <p className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted mb-1.5">
                                            {t("appearsIn")} ({appearsIn.length})
                                        </p>
                                        <div className="flex flex-wrap gap-1">
                                            {appearsIn.slice(0, 6).map((ep: any) => (
                                                <span key={ep.id} className="px-1.5 py-0.5 rounded bg-elevated border border-glass-border text-[0.625rem] text-text-secondary truncate max-w-[110px]">
                                                    {ep.title}
                                                </span>
                                            ))}
                                        </div>
                                    </div>
                                );
                            })()}

                        </div>

                        {/* CENTER — template cards → prompt → tags → preview → generation config → CTA */}
                        <div className="flex flex-col p-5 overflow-y-auto custom-scrollbar">
                            {kind !== "character" && (
                                <section className="mb-4 rounded-lg border border-primary/25 bg-primary/5 p-3" aria-labelledby="asset-design-assist-title">
                                    <div className="flex items-center justify-between gap-2">
                                        <div>
                                            <h3 id="asset-design-assist-title" className="text-sm font-medium text-foreground">AI 设计辅助</h3>
                                            <p className="mt-0.5 text-[0.6875rem] text-text-muted">先描述你想强调的空间、材质或时代，再应用到图片 Prompt。</p>
                                        </div>
                                        <button type="button" onClick={() => void handleGenerateAssetDesign()} disabled={assetDesigning || generationBusy || !assetDesignRequirements.trim()} className="inline-flex min-h-8 items-center gap-1 rounded-md border border-primary/40 px-2.5 text-xs text-primary hover:bg-primary/10 disabled:opacity-40">
                                            {assetDesigning ? <Loader2 size={13} className="animate-spin" /> : <Wand2 size={13} />}
                                            {assetDesigning ? "设计中" : "生成设计草稿"}
                                        </button>
                                    </div>
                                    <textarea
                                        value={assetDesignRequirements}
                                        onChange={(event) => setAssetDesignRequirements(event.target.value)}
                                        disabled={generationBusy || assetDesigning}
                                        rows={2}
                                        placeholder={kind === "scene" ? "例如：宋代南北要道的粮铺门前，暮秋黄昏，青石板长街，空间开阔，主角区域留出动作空间" : "例如：宋代双手剑，长剑柄，旧钢材质，结构清楚，适合近景和远景识别"}
                                        className="mt-2 w-full resize-y rounded-md border border-glass-border bg-surface px-2.5 py-2 text-xs leading-5 text-foreground placeholder:text-text-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
                                        aria-label="设计要求"
                                    />
                                    {assetDesignReview && <div className="mt-2"><VideoPolishReview
                                        messages={assetDesignReview.messages} media={[]} formatNote={assetDesignReview.formatNote}
                                        isContextIr={false} isSubmitting={assetDesigning} userLabel="资产档案与设计要求"
                                        confirmLabel="确认输入并生成草稿"
                                        onChange={messages => setAssetDesignReview(current => current && ({ ...current, messages }))}
                                        onCancel={() => setAssetDesignReview(null)} onConfirm={() => void confirmAssetDesign()} /></div>}
                                    {assetDesignNotes && (
                                        <div className="mt-2 rounded-md border border-glass-border bg-surface/70 p-2.5">
                                            <label className="text-[0.625rem] uppercase tracking-[0.14em] text-text-muted">视觉设计草稿</label>
                                            <textarea value={assetDesignNotes} onChange={(event) => { setAssetDesignNotes(event.target.value); setSceneAssetExtraction(null); }} disabled={generationBusy} rows={4} className="mt-1 w-full resize-y bg-transparent text-xs leading-5 text-foreground focus-visible:outline-none" aria-label="视觉设计草稿" />
                                            {kind === "scene" && sceneAssetExtraction && sceneAssetExtraction.shot_only_content.length > 0 && <p className="mt-1 text-[0.6875rem] text-text-secondary">仅用于当前分镜：{sceneAssetExtraction.shot_only_content.join("；")}</p>}
                                            {assetDesignUnresolved.length > 0 && <p className="mt-1 text-[0.6875rem] text-amber-300">待核对：{assetDesignUnresolved.join("；")}</p>}
                                            <div className="mt-2 flex gap-2">
                                                <button type="button" onClick={() => void handleSaveAssetDesign(false)} disabled={assetDesignSaving || !assetDesignNotes.trim()} className="min-h-8 rounded-md border border-glass-border px-2.5 text-xs text-text-secondary hover:bg-hover-bg disabled:opacity-40">保存草稿</button>
                                                <button type="button" onClick={() => void handleSaveAssetDesign(true)} disabled={assetDesignSaving || !assetDesignNotes.trim()} className="min-h-8 rounded-md bg-primary/15 px-2.5 text-xs text-primary hover:bg-primary/25 disabled:opacity-40">确认设计</button>
                                            </div>
                                        </div>
                                    )}
                                </section>
                            )}
                            {/* Template selection cards — character only */}
                            {kind === "character" && (
                                <div className="mb-4">
                                    <p className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted mb-2.5">
                                        {t("templateSelectLabel")}
                                    </p>
                                    <div className="flex gap-3">
                                        {(Object.entries(CHARACTER_TEMPLATES) as [CharacterTemplate, typeof CHARACTER_TEMPLATES[CharacterTemplate]][]).map(([key, tpl]) => {
                                            const isActive = selectedTemplate === key;
                                            const isLocked = !!(tpl.comingSoon && !isGptImage2);
                                            return (
                                                <button
                                                    key={key}
                                                    onClick={() => !isLocked && handleTemplateSwitch(key)}
                                                    disabled={isLocked}
                                                    className={`relative flex flex-col rounded-lg border overflow-hidden transition-all flex-1 min-w-0 ${
                                                        isActive
                                                            ? "border-primary/60 ring-1 ring-primary/30 bg-primary/5"
                                                            : isLocked
                                                                ? "border-glass-border bg-black/20 opacity-50 cursor-not-allowed"
                                                                : "border-glass-border bg-black/20 hover:border-foreground/30 hover:bg-hover-bg"
                                                    }`}
                                                >
                                                    {/* Example thumbnail area — 4:3 ratio */}
                                                    <div className="aspect-[4/3] bg-black/30 flex items-center justify-center overflow-hidden">
                                                        {tpl.exampleImage ? (
                                                            <img src={tpl.exampleImage} alt="" className="w-full h-full object-cover" />
                                                        ) : (
                                                            <span className="text-[1.25rem] text-text-muted/40">
                                                                {isLocked ? "🔒" : "📐"}
                                                            </span>
                                                        )}
                                                    </div>
                                                    {/* Label + description */}
                                                    <div className="px-2.5 py-2">
                                                        <p className={`text-[0.6875rem] font-medium ${isActive ? "text-foreground" : "text-text-secondary"}`}>
                                                            {t(tpl.labelKey)}
                                                        </p>
                                                        <p className="text-[0.59375rem] text-text-muted mt-0.5 line-clamp-1">
                                                            {t(tpl.descKey)}
                                                        </p>
                                                    </div>
                                                    {/* Active indicator */}
                                                    {isActive && (
                                                        <span className="absolute top-1.5 right-1.5 w-4 h-4 rounded-full bg-primary grid place-items-center">
                                                            <Check size={9} className="text-foreground" strokeWidth={3} />
                                                        </span>
                                                    )}
                                                    {isLocked && (
                                                        <span className="absolute top-1.5 right-1.5 text-[0.5625rem] text-text-muted font-mono uppercase">{t("comingSoon")}</span>
                                                    )}
                                                </button>
                                            );
                                        })}
                                    </div>
                                    {/* Inline confirm when switching with dirty prompt */}
                                    {pendingTemplate && (
                                        <div className="mt-2 flex items-center gap-2 px-2 py-1.5 rounded-md bg-amber-500/10 border border-amber-500/20">
                                            <span className="text-[0.6875rem] text-amber-200/90">{t("tplSwitchConfirm")}</span>
                                            <button
                                                onClick={confirmTemplateSwitch}
                                                className="px-2 py-0.5 rounded text-[0.6875rem] font-medium bg-amber-500/20 text-amber-200 hover:bg-amber-500/30 transition-colors"
                                            >
                                                {t("tplSwitchYes")}
                                            </button>
                                            <button
                                                onClick={cancelTemplateSwitch}
                                                className="px-2 py-0.5 rounded text-[0.6875rem] text-text-muted hover:text-text-secondary transition-colors"
                                            >
                                                {t("tplSwitchNo")}
                                            </button>
                                        </div>
                                    )}
                                </div>
                            )}

                            <div className="mb-4">
                                <label className="block font-mono text-[0.625rem] uppercase tracking-[0.16em] text-text-muted mb-2">
                                    {t("imageGenerationMode")}
                                </label>
                                <div className="grid grid-cols-2 gap-1 rounded-md border border-glass-border bg-black/20 p-1" role="group" aria-label={t("imageGenerationMode")}>
                                    {(["text", "reference"] as const).map((mode) => (
                                        <button
                                            key={mode}
                                            type="button"
                                            aria-pressed={imageGenerationMode === mode}
                                            disabled={generationBusy}
                                            onClick={() => {
                                                setImageGenerationMode(mode);
                                            }}
                                            className={`min-h-9 rounded px-3 py-2 text-[0.75rem] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 ${
                                                imageGenerationMode === mode
                                                    ? "bg-primary/15 text-primary"
                                                    : "text-text-muted hover:bg-hover-bg hover:text-foreground"
                                            } disabled:opacity-40`}
                                        >
                                            {t(mode === "text" ? "textGenerationMode" : "referenceGenerationMode")}
                                        </button>
                                    ))}
                                </div>
                                <p className="mt-1.5 text-[0.6875rem] leading-relaxed text-text-muted">
                                    {t(imageGenerationMode === "text" ? "textGenerationModeHint" : "referenceGenerationModeHint")}
                                </p>
                            </div>

                            {/* Prompt editor — the only place where an available
                                reference becomes an explicit generation input. */}
                            {kind === "scene" && (
                                <div className="mb-3 space-y-2">
                                    <section className="rounded-md border border-glass-border bg-black/20 p-3" aria-label="场景画面描述">
                                        <p className="text-xs font-medium text-foreground">场景画面描述</p>
                                        <p className="mt-1 text-xs text-text-muted">拍摄计划中的剧情时段、环境和入场／后续画面。按当前要生成的画面逐项加入提示词。</p>
                                        {planEntries.length === 0 && <p className="mt-2 text-xs text-text-muted">暂无匹配的场景描述。</p>}
                                        {planEntries.map((entry) => (
                                            <div key={entry.key} className="mt-2 border-l-2 border-primary/40 pl-2 text-xs">
                                                <p className="font-medium text-foreground">{entry.sceneLabel}</p>
                                                {entry.visualDetails?.map((item) => (
                                                    <div key={item.label} className="mt-1 flex items-start justify-between gap-2">
                                                        <p className="whitespace-pre-wrap text-text-secondary"><span className="text-text-muted">{item.label}：</span>{item.text}</p>
                                                        <button type="button" disabled={generationBusy} onClick={() => setPrompt((current) => `${current.trim()}\n${item.text}`.trim())} className="shrink-0 text-primary hover:underline disabled:opacity-40">加入此项</button>
                                                    </div>
                                                ))}
                                            </div>
                                        ))}
                                    </section>
                                    <section className="rounded-md border border-glass-border bg-black/20 p-3" aria-label="连续性参考">
                                        <p className="text-xs font-medium text-foreground">连续性参考</p>
                                        <p className="mt-1 text-xs text-text-muted">以下光影和人物状态来自拍摄计划；若与后续确认的参考图冲突，以你最终选用的图片和提示词为准。</p>
                                        {planEntries.map((entry) => entry.continuityDetails?.length ? (
                                            <div key={entry.key} className="mt-2 border-l-2 border-primary/40 pl-2 text-xs">
                                                <p className="font-medium text-foreground">{entry.sceneLabel} · 拍摄计划基线</p>
                                                {entry.continuityDetails.map((item) => (
                                                    <div key={`${item.label}:${item.text}`} className="mt-1 flex items-start justify-between gap-2">
                                                        <p className="whitespace-pre-wrap text-text-secondary"><span className="text-text-muted">{item.label}：</span>{item.text}</p>
                                                        <button type="button" disabled={generationBusy} onClick={() => setPrompt((current) => `${current.trim()}\n${item.label}：${item.text}`.trim())} className="shrink-0 text-primary hover:underline disabled:opacity-40">加入此项</button>
                                                    </div>
                                                ))}
                                            </div>
                                        ) : null)}
                                        {planEntries.every((entry) => !entry.continuityDetails?.length) && <p className="mt-2 text-xs text-text-muted">拍摄计划暂无可投影的光影或人物连续性字段。</p>}
                                        {imageGenerationMode === "reference" && activePromptReferences.filter((reference) => reference.asset_type === "scene").map((reference) => {
                                            const asset = visibleReferenceLibraryAssets.find((item) => item.asset_type === reference.asset_type && item.asset_id === reference.asset_id);
                                            return <p key={`${reference.asset_id}:${reference.variant_id}`} className="mt-2 text-xs text-text-secondary">已选场景参考图：{asset?.name || reference.asset_id}</p>;
                                        })}
                                        {imageGenerationMode === "reference" && activePromptReferences.filter((reference) => reference.asset_type === "character").map((reference) => {
                                            const asset = visibleReferenceLibraryAssets.find((item) => item.asset_type === reference.asset_type && item.asset_id === reference.asset_id);
                                            return <p key={`${reference.asset_id}:${reference.variant_id}`} className="mt-1 text-xs text-text-secondary">已选人物参考图：{asset?.name || reference.asset_id}</p>;
                                        })}
                                    </section>
                                </div>
                            )}
                            <div className="flex items-center justify-between mb-2">
                                <label className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted">
                                    {t("promptLabel")}
                                </label>
                                <div className="flex items-center gap-2">
                                    <button
                                        type="button"
                                        onClick={() => { setReferenceRefresh((value) => value + 1); setLibraryPickerOpen(true); }}
                                        disabled={generationBusy || visibleReferenceLibraryAssets.length === 0}
                                        aria-expanded={libraryPickerOpen}
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[0.6875rem] text-primary hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 transition-colors disabled:opacity-30"
                                    >
                                        <Library size={11} />
                                        {t("addReferenceImages")}
                                    </button>
                                    <button
                                        onClick={handleResetTemplate}
                                        disabled={generationBusy}
                                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[0.6875rem] text-text-muted hover:text-foreground transition-colors disabled:opacity-30"
                                        title={t("resetTemplateHint")}
                                    >
                                        <RefreshCw size={11} />
                                        {t("resetTemplate")}
                                    </button>
                                </div>
                            </div>
                            {visibleAvailableReferences.length > 0 && (
                                <div className="mb-2 flex flex-wrap gap-1.5" aria-label={t("availableReferences")}>
                                    {visibleAvailableReferences.map(({ reference, asset, variant }) => (
                                        <span key={`${reference.asset_type}:${reference.asset_id}:${reference.variant_id}`} className="inline-flex items-center gap-1 rounded border border-glass-border bg-black/20 px-2 py-1 text-[0.6875rem] text-text-secondary">
                                            <Library size={11} />
                                            {asset.name}{asset.variants.length > 1 ? ` · ${variant.reference_view_role || variant.reference_distance || variant.id}` : ""}
                                            <button type="button" onClick={() => removeAvailableReference(reference)} aria-label={t("removeAvailableReference", { name: asset.name })} className="ml-0.5 rounded p-1 hover:bg-primary/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60">
                                                <X size={10} />
                                            </button>
                                        </span>
                                    ))}
                                </div>
                            )}
                            <div className="relative rounded-md border border-glass-border bg-black/30 px-3.5 py-2.5 focus-within:border-primary/40">
                                <ReferencePromptEditor
                                    value={prompt}
                                    candidates={selectedCandidates}
                                    onChange={(value) => {
                                        setPrompt(value);
                                        setPromptDirty(true);
                                    }}
                                    onReferencesChange={setPromptReferences}
                                    restoreSelectedReferences={promptReferences}
                                    onMentionChange={(next) => {
                                        if (next && !mention) setReferenceRefresh((value) => value + 1);
                                        setMention(next);
                                    }}
                                    allowImplicitMentions={false}
                                    pruneUnlistedReferences
                                    editable={!generationBusy}
                                    placeholder={t("promptLabel")}
                                />
                                {mention && (
                                    <div role="listbox" aria-label={t("referenceSuggestionLabel")} className="absolute bottom-full left-0 z-50 mb-2 max-h-64 w-[min(100%,28rem)] overflow-y-auto rounded-xl border border-glass-border bg-elevated p-2 shadow-2xl">
                                        <div className="px-2 pb-1.5 pt-1 font-mono text-[0.625rem] uppercase tracking-[0.12em] text-text-muted">
                                            {t("referenceSuggestionLabel")}
                                        </div>
                                        {matchingReferenceCandidates.length === 0 ? (
                                            <div className="px-2 py-2 text-xs text-text-muted">
                                                {selectedCandidates.length ? t("noMatchingReference") : t("noAvailableReferences")}
                                            </div>
                                        ) : matchingReferenceCandidates.map((candidate) => (
                                            <button
                                                key={`${candidate.reference?.asset_type}:${candidate.reference?.asset_id}:${candidate.reference?.variant_id}`}
                                                type="button"
                                                role="option"
                                                onMouseDown={(event) => event.preventDefault()}
                                                onClick={() => {
                                                    mention.choose(candidate);
                                                    setMention(null);
                                                }}
                                                className="flex min-h-11 w-full items-center gap-3 rounded-lg px-2 py-2 text-left transition-colors hover:bg-hover-bg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60"
                                            >
                                                <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-surface-inset">
                                                    {candidate.previewRef ? <AssetIndexPreview asset={candidate.previewRef} /> : <Library size={15} className="text-text-muted" />}
                                                </span>
                                                <span className="min-w-0 flex-1">
                                                    <span className="block truncate text-xs text-foreground">@{candidate.label}</span>
                                                    {candidate.sourceLabel && <span className="block truncate text-[0.625rem] text-text-muted">{candidate.sourceLabel}</span>}
                                                </span>
                                            </button>
                                        ))}
                                    </div>
                                )}
                            </div>

                            {kind === "scene" && (
                                <label className="mt-3 block text-xs text-text-secondary">
                                    排除词（单独提交给模型）
                                    <textarea value={sceneNegativePrompt} onChange={(event) => setSceneNegativePrompt(event.target.value)} disabled={generationBusy} rows={2} className="mt-1 w-full resize-y rounded-md border border-glass-border bg-black/20 px-3 py-2 text-xs text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:opacity-40" />
                                </label>
                            )}

                            {/* Quick tags — immediately below textarea */}
                            <div className="mt-2.5 flex flex-wrap gap-1.5">
                                {(kind === "character"
                                    ? [
                                        { key: "fullBody", value: "full body" },
                                        { key: "closeUp", value: "close-up" },
                                        { key: "threeView", value: "three-view" },
                                        { key: "dynamicPose", value: "dynamic pose" },
                                        { key: "softLighting", value: "soft lighting" },
                                        { key: "studioLighting", value: "studio lighting" },
                                        { key: "whiteBackground", value: "white background" },
                                        { key: "detailedFace", value: "detailed face" },
                                        { key: "faceDesign", value: "face design reference board" },
                                    ]
                                    : kind === "scene"
                                        ? [
                                            { key: "wideAngle", value: "wide angle" },
                                            { key: "establishingShot", value: "establishing shot" },
                                            { key: "goldenHour", value: "golden hour" },
                                            { key: "dramaticLighting", value: "dramatic lighting" },
                                            { key: "aerialView", value: "aerial view" },
                                            { key: "depthOfField", value: "depth of field" },
                                            { key: "atmospheric", value: "atmospheric" },
                                            { key: "cinematic", value: "cinematic" },
                                        ]
                                        : [
                                            { key: "productShot", value: "product shot" },
                                            { key: "whiteBackground", value: "white background" },
                                            { key: "multiAngle", value: "multi-angle" },
                                            { key: "studioLighting", value: "studio lighting" },
                                            { key: "macroDetail", value: "macro detail" },
                                            { key: "floating", value: "floating" },
                                            { key: "transparentBackground", value: "transparent background" },
                                            { key: "clean", value: "clean" },
                                        ]
                                ).map((tag) => (
                                    <button
                                        key={tag.key}
                                        onClick={() => setPrompt((p) => p.trimEnd() + (p.endsWith(",") || p.endsWith("，") || !p.trim() ? " " : ", ") + tag.value)}
                                        disabled={generationBusy}
                                        className="px-2.5 py-1 rounded border border-glass-border bg-glass text-[0.6875rem] text-text-muted hover:text-text-secondary hover:border-foreground/30 hover:bg-hover-bg transition-colors disabled:opacity-30"
                                    >
                                        + {t(`quickTags.${tag.key}`)}
                                    </button>
                                ))}
                            </div>

                            {/* Customer-facing summary: keep it short and readable. The full
                                provider prompt remains in the editable field above and the
                                style details are available only through the advanced disclosure. */}
                            <div
                                data-testid="cast-generation-summary"
                                className="mt-3 rounded-md border border-glass-border bg-black/20 px-3.5 py-2.5"
                            >
                                <p className="font-mono text-[0.625rem] uppercase tracking-[0.14em] text-text-muted">
                                    {t("customerSummaryTitle")}
                                </p>
                                <div className="mt-1.5 space-y-1 text-[0.75rem] leading-relaxed">
                                    <p>
                                        <span className="text-text-muted">{t("customerSummaryComposition")}：</span>
                                        <span className="text-text-secondary">{compositionSummary}</span>
                                    </p>
                                </div>
                            </div>

                            {/* Generation config — unified section */}
                            <div className="mt-5 pt-4 border-t border-glass-border space-y-4">
                                <p className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted">
                                    {t("generationConfig")}
                                </p>

                                {/* Batch — full row */}
                                <div>
                                    <label className="block font-mono text-[0.625rem] uppercase tracking-[0.16em] text-text-muted mb-2">
                                        {t("batchLabel")}
                                    </label>
                                    <div className="flex items-center gap-2">
                                        {[1, 2, 4].map((n) => (
                                            <button
                                                key={n}
                                                onClick={() => setBatchSize(n)}
                                                disabled={generationBusy}
                                                className={`px-3 py-1.5 rounded-md border font-mono text-[0.75rem] transition-colors ${
                                                    batchSize === n
                                                        ? accent.batchActive
                                                        : "border-glass-border bg-glass text-text-muted hover:border-foreground/30 hover:text-text-secondary"
                                                } disabled:opacity-40`}
                                            >
                                                ×{n}
                                            </button>
                                        ))}
                                    </div>
                                </div>

                                {/* Ratio — full row */}
                                <div>
                                    <label className="block font-mono text-[0.625rem] uppercase tracking-[0.16em] text-text-muted mb-2">
                                        {t("aspectRatioLabel")}
                                    </label>
                                    <div className="flex items-center gap-2 flex-wrap">
                                        {["9:16", "3:4", "1:1", "4:3", "16:9"].map((ratio) => (
                                            <button
                                                key={ratio}
                                                onClick={() => setAspectRatioOverride(ratio === defaultAspectRatio ? null : ratio)}
                                                disabled={generationBusy}
                                                className={`px-3 py-1.5 rounded-md border font-mono text-[0.75rem] transition-colors ${
                                                    effectiveAspectRatio === ratio
                                                        ? accent.batchActive
                                                        : "border-glass-border bg-glass text-text-muted hover:border-foreground/30 hover:text-text-secondary"
                                                } disabled:opacity-40`}
                                            >
                                                {ratio}
                                            </button>
                                        ))}
                                    </div>
                                </div>

                                {/* Model — full row, chip selected */}
                                <div>
                                    <label className="block font-mono text-[0.625rem] uppercase tracking-[0.16em] text-text-muted mb-2">
                                        {t("modelLabel")}
                                    </label>
                                    <GroupedModelGrid
                                        models={IMAGE_MODELS}
                                        selectedId={selectedModelId}
                                        onSelect={(id) => setModelOverride(id === selectedModelId ? null : id)}
                                    />
                                </div>
                            </div>

                            {/* Generate CTA */}
                            <button
                                onClick={() => void handleGenerate()}
                                disabled={generationBusy || !prompt.trim() || (imageGenerationMode === "reference" && activePromptReferences.length === 0)}
                                className="mt-5 self-center inline-flex items-center justify-center gap-2 px-6 py-2.5 rounded-md bg-primary text-white border border-[rgba(100,108,255,0.65)] shadow-[inset_0_1.5px_0_rgba(255,255,255,0.14)] hover:bg-primary-hover disabled:opacity-40 disabled:cursor-not-allowed transition-colors text-[0.875rem] font-semibold"
                            >
                                {generationBusy ? <Loader2 size={15} className="animate-spin" /> : <Wand2 size={15} />}
                                {generationBusy
                                    ? t("generating")
                                    : variants.length === 0
                                        ? t("generateFirst")
                                        : t("generateMore", { count: batchSize })}
                            </button>
                        </div>

                        {/* RIGHT — variants gallery */}
                        <div className="flex flex-col p-5 overflow-y-auto custom-scrollbar bg-surface">
                            <input ref={uploadInput} type="file" accept="image/png,image/jpeg,image/webp" className="hidden" aria-label={t("uploadReference")}
                                onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; void handleUpload(file); }} />
                            <div className="flex gap-2 mb-3">
                                <button type="button" disabled={uploading || generationBusy} onClick={() => uploadInput.current?.click()}
                                    className="glass-button flex-1 inline-flex items-center justify-center gap-2 px-3 py-2 disabled:opacity-50">
                                    {uploading ? <Loader2 size={16} className="animate-spin" /> : <Upload size={16} />}
                                    {t(uploading ? "uploading" : "uploadReference")}
                                </button>
                                <button
                                    type="button"
                                    disabled={generationBusy || visibleReferenceLibraryAssets.length === 0}
                                    onClick={() => { if (!libraryPickerOpen) setReferenceRefresh((value) => value + 1); setLibraryPickerOpen((open) => !open); }}
                                    aria-expanded={libraryPickerOpen}
                                    className={`glass-button inline-flex items-center justify-center gap-2 px-3 py-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/60 disabled:opacity-50 ${libraryPickerOpen ? "border-primary/60 text-primary" : ""}`}
                                >
                                    <Library size={16} />
                                    {t("addReferenceImages")}
                                </button>
                            </div>
                            {libraryPickerOpen && (
                                <div data-testid="cast-library-reference-picker" role="region" aria-label={t("referencePickerTitle")} className="mb-4 max-h-[38vh] overflow-y-auto rounded-lg border border-glass-border bg-surface-inset p-3 custom-scrollbar">
                                    <div className="mb-2 flex items-center justify-between gap-2">
                                        <div>
                                            <p className="text-[0.75rem] font-medium text-foreground">{t("referencePickerTitle")}</p>
                                            <p className="mt-0.5 text-[0.625rem] text-text-muted">{t("referencePickerHint")}</p>
                                        </div>
                                        <button type="button" onClick={() => setLibraryPickerOpen(false)} aria-label={t("closeLibraryReferencePicker")} className="p-1 text-text-muted hover:text-foreground">
                                            <X size={13} />
                                        </button>
                                    </div>
                                    <div className="mb-3 flex flex-wrap gap-1.5">
                                        <input aria-label="搜索参考图资产" value={libraryQuery} onChange={(event) => setLibraryQuery(event.target.value)}
                                            placeholder="搜索名称、描述或来源" className="min-w-36 flex-1 rounded border border-glass-border bg-input-bg px-2 py-1 text-xs text-foreground" />
                                        <select aria-label="筛选参考图类型" value={libraryType} onChange={(event) => setLibraryType(event.target.value as AssetSearchType)}
                                            className="rounded border border-glass-border bg-input-bg px-2 py-1 text-xs text-foreground">
                                            <option value="all">全部类型</option><option value="character">角色</option><option value="scene">场景</option><option value="prop">道具</option>
                                        </select>
                                        <select aria-label="筛选参考图作用域" value={libraryScope} onChange={(event) => setLibraryScope(event.target.value as AssetSearchScope)}
                                            className="rounded border border-glass-border bg-input-bg px-2 py-1 text-xs text-foreground">
                                            <option value="all">全部作用域</option><option value="episode">剧集</option><option value="series">系列</option><option value="project">项目</option><option value="global">共享</option>
                                        </select>
                                    </div>
                                    <div className="space-y-3">
                                        {searchedReferenceLibraryAssets.length === 0 && <p className="text-xs text-text-muted">没有匹配的参考图资产。</p>}
                                        {searchedReferenceLibraryAssets.map((asset) => (
                                            <div key={`${asset.asset_type}:${asset.asset_id}`}>
                                                <div className="mb-1 flex items-center gap-1.5">
                                                    <p className="text-[0.6875rem] font-medium text-text-secondary truncate">{asset.name}</p>
                                                    <span className="text-[0.5625rem] text-text-muted">· {t(`librarySource.${asset.source_scope}`)}</span>
                                                </div>
                                                <div className="grid grid-cols-3 gap-1.5">
                                                    {asset.variants.map((variant) => {
                                                        const active = visibleAvailableReferences.some(({ reference }) => reference.asset_type === asset.asset_type
                                                            && reference.asset_id === asset.asset_id
                                                            && reference.variant_id === variant.id);
                                                        return (
                                                            <button
                                                                type="button"
                                                                key={variant.id}
                                                                aria-label={t("addLibraryVariant", { name: asset.name })}
                                                                onClick={() => handleChooseLibraryVariant(asset, variant)}
                                                                className={`relative overflow-hidden rounded border text-left ${active ? "border-primary ring-1 ring-primary/60" : "border-glass-border hover:border-foreground/40"}`}
                                                            >
                                                                <span className="block h-20 w-full overflow-hidden bg-surface-inset">
                                                                    <AssetIndexPreview asset={{ source_scope: asset.source_scope,
                                                                        source_container_id: asset.source_container_id, asset_type: asset.asset_type,
                                                                        asset_id: asset.asset_id, variant_id: variant.id }} alt={`${asset.name} ${variant.id}`} />
                                                                </span>
                                                                {active && <span className="absolute right-1 top-1 grid h-5 w-5 place-items-center rounded-full bg-primary text-white"><Check size={11} /></span>}
                                                            </button>
                                                        );
                                                    })}
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                </div>
                            )}
                            {/* Gallery header with filter tabs */}
                            <div className="flex items-center justify-between mb-3">
                                <h3 className="font-mono text-[0.625rem] uppercase tracking-[0.18em] text-text-muted">
                                    {t("variantsTitle")}
                                    <span className="text-text-muted/60"> ({variants.length})</span>
                                </h3>
                                {variants.length > 0 && (
                                    <div className="flex items-center gap-1.5">
                                        <button
                                            onClick={() => setGalleryFilter("all")}
                                            className={`px-2.5 py-1 rounded text-[0.6875rem] transition-colors ${
                                                galleryFilter === "all"
                                                    ? "bg-elevated text-foreground"
                                                    : "text-text-muted hover:text-text-secondary"
                                            }`}
                                        >
                                            {t("filterAll")}
                                        </button>
                                        <button
                                            onClick={() => setGalleryFilter("favorited")}
                                            className={`px-2.5 py-1 rounded text-[0.6875rem] transition-colors inline-flex items-center gap-1 ${
                                                galleryFilter === "favorited"
                                                    ? "bg-amber-500/15 text-amber-300"
                                                    : "text-text-muted hover:text-text-secondary"
                                            }`}
                                        >
                                            <Star size={10} className={galleryFilter === "favorited" ? "fill-amber-300" : ""} />
                                            {t("filterFavorited")} ({variants.filter(v => v.is_favorited).length})
                                        </button>
                                    </div>
                                )}
                            </div>
                            {filteredVariants.length === 0 && variants.length === 0 ? (
                                <button type="button" disabled={uploading || generationBusy} onClick={() => uploadInput.current?.click()} className="flex-1 grid place-items-center text-center text-text-muted rounded-lg border border-dashed border-glass-border hover:bg-hover-bg focus-visible:ring-2 focus-visible:ring-primary disabled:cursor-not-allowed disabled:opacity-40">
                                    <div className="max-w-xs">
                                        <div className="mx-auto w-12 h-12 grid place-items-center rounded-full border border-glass-border bg-glass mb-3">
                                            <Sparkles size={18} />
                                        </div>
                                        <p className="text-[0.875rem] text-foreground">{t("emptyVariantsTitle")}</p>
                                        <p className="text-[0.75rem] text-text-secondary mt-1">{t("emptyVariantsBody")}</p>
                                    </div>
                                </button>
                            ) : filteredVariants.length === 0 ? (
                                <div className="flex-1 grid place-items-center text-center text-text-muted">
                                    <p className="text-[0.75rem]">{t("noFavoritedYet")}</p>
                                </div>
                            ) : (
                                <div className="columns-2 lg:columns-3 gap-3 space-y-3">
                                    {filteredVariants.map((v) => {
                                        const isSelected = v.id === selectedId;
                                        return (
                                            <div
                                                key={v.id}
                                                className={`relative rounded-lg overflow-hidden border-2 transition-all break-inside-avoid group ${
                                                    isSelected
                                                        ? accent.variantSelected
                                                        : "border-glass-border hover:border-foreground/30"
                                                }`}
                                            >
                                                <div className="cursor-pointer" onClick={() => !isSelected && handleSelectVariant(v.id)}>
                                                    <PreviewImage
                                                        src={getAssetUrl(v.url)}
                                                        alt={`${entity.name} ${v.id}`}
                                                        className="w-full h-auto max-h-[280px] object-contain"
                                                    />
                                                </div>
                                                {/* Favorite star */}
                                                <button
                                                    onClick={(e) => { e.stopPropagation(); handleToggleFavorite(v.id, !!v.is_favorited); }}
                                                    aria-label={v.is_favorited ? t("unfavoriteVariant") : t("favoriteVariant")}
                                                    className={`absolute top-1.5 left-1.5 p-1 rounded-full transition-all ${
                                                        v.is_favorited
                                                            ? "bg-amber-500/30 text-amber-300"
                                                            : "bg-black/40 text-text-secondary opacity-0 group-hover:opacity-100"
                                                    }`}
                                                >
                                                    <Star size={12} className={v.is_favorited ? "fill-amber-300" : ""} />
                                                </button>
                                                <button
                                                    type="button"
                                                    disabled={deletingVariantId !== null}
                                                    onClick={(e) => { e.stopPropagation(); void handleDeleteVariant(v.id); }}
                                                    aria-label={t("deleteVariant")}
                                                    title={t("deleteVariant")}
                                                    className="absolute bottom-[68px] right-1.5 z-10 grid h-9 w-9 place-items-center rounded-full bg-black/60 text-white/80 transition-colors hover:bg-red-500/80 hover:text-white disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-red-400"
                                                >
                                                    {deletingVariantId === v.id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                                                </button>
                                                {/* Selected badge */}
                                                {isSelected && (
                                                    <div className={`absolute top-1.5 right-1.5 inline-flex h-6 w-6 items-center justify-center rounded-full text-foreground shadow-md ${accent.selectBadge}`}>
                                                        <Check size={12} strokeWidth={2.6} />
                                                    </div>
                                                )}
                                                {/* Select hint on hover */}
                                                {!isSelected && (
                                                    <div
                                                        onClick={() => handleSelectVariant(v.id)}
                                                        className="absolute inset-x-0 bottom-[60px] bg-gradient-to-t from-black/60 to-transparent opacity-0 group-hover:opacity-100 transition-opacity cursor-pointer pt-6 pb-1.5"
                                                    >
                                                        <p className="w-full text-center text-[0.625rem] uppercase tracking-[0.16em] text-foreground font-mono">
                                                            {t("clickToSelect")}
                                                        </p>
                                                    </div>
                                                )}
                                                <div className="grid grid-cols-2 gap-1.5 border-t border-glass-border bg-surface-inset p-1.5" onClick={(event) => event.stopPropagation()}>
                                                    <select
                                                        aria-label={t("viewRoleFor", { name: entity.name })}
                                                        value={v.reference_view_role ?? ""}
                                                        onChange={(event) => void handleUpdateViewMetadata(v, { reference_view_role: event.target.value })}
                                                        className="min-w-0 rounded border border-glass-border bg-surface px-1.5 py-1 text-[0.6875rem] text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/55"
                                                    >
                                                        <option value="">{t("viewRole")}</option>
                                                        {(["front", "left", "right", "back", "three_quarter_left", "three_quarter_right", "top", "bottom", "detail"] as const).map((value) => (
                                                            <option key={value} value={value}>{t(`viewRoleOptions.${value}`)}</option>
                                                        ))}
                                                    </select>
                                                    <select
                                                        aria-label={t("viewDistanceFor", { name: entity.name })}
                                                        value={v.reference_distance ?? ""}
                                                        onChange={(event) => void handleUpdateViewMetadata(v, { reference_distance: event.target.value })}
                                                        className="min-w-0 rounded border border-glass-border bg-surface px-1.5 py-1 text-[0.6875rem] text-text-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/55"
                                                    >
                                                        <option value="">{t("viewDistance")}</option>
                                                        {(["full", "medium", "close", "macro"] as const).map((value) => (
                                                            <option key={value} value={value}>{t(`viewDistanceOptions.${value}`)}</option>
                                                        ))}
                                                    </select>
                                                </div>
                                            </div>
                                        );
                                    })}
                                </div>
                            )}
                            {/* Gallery bottom operations — always visible */}
                            {variants.length > 0 && (
                                <div className="mt-auto pt-4 border-t border-glass-border flex items-center gap-2 flex-wrap">
                                    <span className="text-[0.6875rem] text-text-muted mr-auto">
                                        {variants.filter(v => v.is_favorited).length > 0
                                            ? t("favoritedCount", { count: variants.filter(v => v.is_favorited).length })
                                            : t("favoritedHint")}
                                    </span>
                                </div>
                            )}
                        </div>
                    </div>

                    {/* Footer — status only, no action button (state auto-saves) */}
                    <footer className="flex items-center px-5 py-2.5 border-t border-glass-border">
                        <span className="font-mono text-[0.6875rem] uppercase tracking-[0.16em] text-text-muted">
                            {selectedId ? t("selectedFooter") : t("noneSelectedFooter")}
                        </span>
                    </footer>
                </motion.div>
            </motion.div>
        </AnimatePresence>
        {pendingImageReview && <AssetImageSubmissionReview
            projectId={currentProject.id}
            request={pendingImageReview}
            referenceIndex={visibleReferenceLibraryAssets}
            onBack={() => setPendingImageReview(null)}
            onConfirm={(review) => {
                const request = pendingImageReview;
                setPendingImageReview(null);
                void handleGenerate({ request, review });
            }}
        />}
        </>
    ), document.body);
}
