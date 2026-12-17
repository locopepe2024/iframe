"use client";

import { useState, useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { X, Star, Download, Sparkles, Loader2, Globe, History, RotateCcw, Check } from "lucide-react";
import type { Character, Scene, Prop, ImageAsset, ImageVariant } from "@/store/projectStore";
import { useProjectStore } from "@/store/projectStore";
import { characterImageAsset } from "@/lib/characterImage";
import { api, type AssetCoverSelectionResult, type AssetImageReviewProjection, type AssetImageReviewRequest, type AssetRevisionHistory } from "@/lib/api";
import { waitForAssetTask } from "@/lib/assetTaskPolling";
import { resolveAssetGenerationModel } from "@/lib/modelCatalog";
import { toast } from "@/store/toastStore";
import { coverGradient, GRAIN_URL } from "@/lib/atelierCover";
import { getAssetUrl } from "@/lib/utils";
import { resolveAssetVariantDelivery } from "@/lib/mediaDelivery";
import AssetNameEditor from "@/components/common/AssetNameEditor";
import { AssetIndexPreview } from "@/components/shared/AssetIndexPreview";
import AssetImageSubmissionReview from "@/components/shared/AssetImageSubmissionReview";

type AssetTab = "characters" | "scenes" | "props";

// 资产类型 → 后端单数 type（生成端点用）。
const SINGULAR_TYPE: Record<AssetTab, string> = {
  characters: "character",
  scenes: "scene",
  props: "prop",
};

// Number of variants requested per generation.
const VARIANT_BATCH = 3;

interface AssetInspectorProps {
  asset: Character | Scene | Prop;
  type: AssetTab;
  sourceName: string;
  /** 裸 series/project id（调生成/刷新 API 用）。 */
  sourceId: string;
  /** 资产归属：series/global 无生成端点 → 变体生成置灰。 */
  sourceKind: "series" | "project" | "global";
  starred: boolean;
  onClose: () => void;
  onToggleStar: () => void;
  onCoverUpdated?: (result: AssetCoverSelectionResult) => void;
  /** 提升到全局成功后回调（父层刷新库以显示新入池资产）。可选。 */
  onPromoted?: () => void;
  onRevisionUpdated?: () => void;
  onRename?: (name: string) => Promise<void>;
}

/** Character 走 characterImageAsset（reference_sheet→full_body，归一化成 ImageAsset 形状）；scene/prop 用 image_asset。 */
function primaryImageAsset(asset: Character | Scene | Prop, type: AssetTab): ImageAsset | undefined {
  if (type === "characters") return characterImageAsset(asset as Character);
  return (asset as Scene | Prop).image_asset;
}

function assetVariants(asset: Character | Scene | Prop, type: AssetTab): ImageVariant[] {
  if (type !== "characters") return (asset as Scene | Prop).image_asset?.variants ?? [];
  const character = asset as Character;
  const all = [
    character.reference_sheet?.image_variants,
    character.full_body_asset?.variants,
    character.three_view_asset?.variants,
    character.headshot_asset?.variants,
  ].flatMap((items) => items ?? []);
  return Array.from(new Map(all.map((variant) => [variant.id, variant])).values());
}

function fallbackUrl(asset: Character | Scene | Prop, type: AssetTab): string | undefined {
  if (type === "characters") {
    const c = asset as Character;
    return c.image_url || c.full_body_image_url;
  }
  return (asset as Scene | Prop).image_url;
}

const MIME_EXT: Record<string, string> = {
  "image/png": "png",
  "image/jpeg": "jpg",
  "image/webp": "webp",
  "image/gif": "gif",
  "image/avif": "avif",
  "image/svg+xml": "svg",
};

/** 下载文件名扩展名：优先取 URL 路径后缀（剥掉 query/签名），否则回退到 blob content-type，默认 png。 */
function downloadExt(url: string, contentType?: string): string {
  try {
    const path = new URL(url, window.location.origin).pathname;
    const m = path.match(/\.([a-z0-9]+)$/i);
    if (m) return m[1].toLowerCase();
  } catch {
    // URL 解析失败时退回 content-type / 默认
  }
  const fromType = contentType?.split(";")[0].trim().toLowerCase();
  if (fromType && MIME_EXT[fromType]) return MIME_EXT[fromType];
  return "png";
}

/**
 * 资产库右侧详情抽屉（Line B "Luminous Atelier"）。
 * 库专用，不复用共享 AssetCard。展示选中资产的 hero + 变体条 + 元数据 + prompt + 动作。
 * 元数据数据驱动（metaRows）：SEED/MODEL/SIZE 当前数据模型未存（变体仅
 * id/url/created_at/prompt_used），故读为 undefined → 不渲染；后端补字段后 UI 零改自动出现。
 * 动作区：「下载」实做；「生成更多变体」对 project 资产实做（series 置灰，无生成端点）。
 */
export default function AssetInspector({
  asset,
  type,
  sourceName,
  sourceId,
  sourceKind,
  starred,
  onClose,
  onToggleStar,
  onCoverUpdated,
  onPromoted,
  onRevisionUpdated,
  onRename,
}: AssetInspectorProps) {
  const t = useTranslations("library");
  const currentProject = useProjectStore((state) => state.currentProject);
  const TYPE_LABEL: Record<AssetTab, string> = {
    characters: t("characterLabel"),
    scenes: t("sceneLabel"),
    props: t("propLabel"),
  };
  // created_at 来自 time.time()（秒）；容错已是毫秒的情况。相对时间标签走 i18n。
  const timeAgo = (ts?: number): string => {
    if (!ts) return "—";
    const tsMs = ts > 1e12 ? ts : ts * 1000;
    const days = Math.floor((Date.now() - tsMs) / 86_400_000);
    if (days <= 0) return t("timeToday");
    if (days === 1) return t("timeYesterday");
    if (days < 30) return t("timeDaysAgo", { days });
    return t("timeMonthsAgo", { months: Math.floor(days / 30) });
  };
  const imageAsset = primaryImageAsset(asset, type);
  const baseVariants = assetVariants(asset, type);
  // 本地新生成的变体（来自「生成更多变体」）。父层 library 自己持有 `sources` 且只在整页
  // reload 时刷新，所以新变体在此并入以即时反馈；按 id 与 prop 集去重，父层后续 reload
  // （届时新变体会随 `baseVariants` 带回）也不会重复。
  const [extraVariants, setExtraVariants] = useState<ImageVariant[]>([]);
  const baseIds = new Set(baseVariants.map((v) => v.id));
  const variants = [...baseVariants, ...extraVariants.filter((v) => !baseIds.has(v.id))];
  const defaultId = (asset as { cover_variant_id?: string | null }).cover_variant_id
    ?? imageAsset?.selected_id
    ?? baseVariants[0]?.id
    ?? null;
  const [activeVariantId, setActiveVariantId] = useState<string | null>(defaultId);
  const [generating, setGenerating] = useState(false);
  const [promoting, setPromoting] = useState(false);
  const [settingCover, setSettingCover] = useState(false);
  const [revisionHistory, setRevisionHistory] = useState<AssetRevisionHistory | null>(null);
  const [checkedVariantIds, setCheckedVariantIds] = useState<string[]>([]);
  const [savingRevision, setSavingRevision] = useState(false);
  const [generationPrompt, setGenerationPrompt] = useState("");
  const [generationNegativePrompt, setGenerationNegativePrompt] = useState("");
  const [pendingImageReview, setPendingImageReview] = useState<AssetImageReviewRequest | null>(null);
  const [heroDelivery, setHeroDelivery] = useState<{ variantId: string; url: string }>();

  const variantIds = variants.map((item) => item.id).join("|");
  useEffect(() => {
    setCheckedVariantIds(variantIds ? variantIds.split("|") : []);
  }, [asset.id, variantIds]);

  useEffect(() => {
    setRevisionHistory(null);
    if (sourceKind !== "project") return;
    let cancelled = false;
    const projectId = sourceId.replace(/^project-/, "");
    void api.getAssetRevisions(projectId, SINGULAR_TYPE[type], asset.id)
      .then((history) => { if (!cancelled) setRevisionHistory(history); })
      .catch(() => { if (!cancelled) setRevisionHistory(null); });
    return () => { cancelled = true; };
  }, [asset.id, sourceId, sourceKind, type]);

  useEffect(() => {
    setGenerationPrompt(asset.description || "");
    setGenerationNegativePrompt("");
    setPendingImageReview(null);
  }, [asset.id]);

  // 切换选中资产时重置本地高亮的变体 + 丢弃上一个资产本地追加的变体。
  useEffect(() => {
    setActiveVariantId(defaultId);
    setExtraVariants([]);
  }, [asset.id, defaultId]);

  // 卸载/切换资产后避免异步轮询回写已失效的状态。
  const aliveRef = useRef(true);
  const currentAssetIdRef = useRef(asset.id);
  useEffect(() => {
    currentAssetIdRef.current = asset.id;
  }, [asset.id]);
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // a11y：抽屉打开时把焦点移入面板、Escape 关闭、关闭后还原焦点（非模态，不做 focus trap）。
  const asideRef = useRef<HTMLElement>(null);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });
  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    asideRef.current?.focus();
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCloseRef.current();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      previouslyFocused?.focus?.();
    };
  }, []);

  const activeVariant = variants.find((v) => v.id === activeVariantId) ?? variants[0];
  useEffect(() => {
    setHeroDelivery(undefined);
    if (!activeVariant?.id) return;
    let active = true;
    void resolveAssetVariantDelivery({
      scope: sourceKind, containerId: sourceKind === "global" ? "" : sourceId.replace(/^(project|series)-/, ""),
      assetType: SINGULAR_TYPE[type] as "character" | "scene" | "prop", assetId: asset.id, variantId: activeVariant.id,
    }).then(url => { if (active) setHeroDelivery({ variantId: activeVariant.id, url }); });
    return () => { active = false; };
  }, [sourceKind, sourceId, type, asset.id, activeVariant?.id]);
  const selectedCoverId = (asset as { cover_variant_id?: string | null }).cover_variant_id
    ?? imageAsset?.selected_id
    ?? baseVariants[0]?.id
    ?? null;
  const activeVariantIsCover = !!activeVariant && activeVariant.id === selectedCoverId;
  const heroUrl = activeVariant
    ? (heroDelivery?.variantId === activeVariant.id ? heroDelivery.url : undefined)
    : getAssetUrl(fallbackUrl(asset, type));
  const prompt = activeVariant?.prompt_used ?? "";

  // 元数据行（数据驱动）：先放现有四项，再在字段存在时追加 SEED/MODEL/SIZE。
  // 后端 TODO：当前 ImageVariant 仅 id/url/created_at/prompt_used，资产无 seed/model/size，
  // 故 assetMeta.* 读为 undefined → 不 push → 不渲染。后端补字段后此处零改自动出现。
  const assetMeta = asset as Partial<{ seed: number | string; model: string; size: string }>;
  const metaRows: { label: string; value: string }[] = [
    { label: t("metaType"), value: TYPE_LABEL[type] },
    { label: t("metaSource"), value: sourceName },
    { label: t("metaVariant"), value: `${variants.length}` },
    { label: t("metaCreated"), value: timeAgo(activeVariant?.created_at) },
  ];
  if (assetMeta.seed != null) metaRows.push({ label: "SEED", value: String(assetMeta.seed) });
  if (assetMeta.model) metaRows.push({ label: "MODEL", value: assetMeta.model });
  if (assetMeta.size) metaRows.push({ label: "SIZE", value: assetMeta.size });

  const handleDownload = async () => {
    if (!activeVariant && !heroUrl) return;
    const fileBase = asset.name || "asset";
    let currentUrl = heroUrl;
    try {
      currentUrl = activeVariant ? await resolveAssetVariantDelivery({
        scope: sourceKind, containerId: sourceKind === "global" ? "" : sourceId.replace(/^(project|series)-/, ""),
        assetType: SINGULAR_TYPE[type] as "character" | "scene" | "prop", assetId: asset.id, variantId: activeVariant.id,
      }) : heroUrl;
      if (!currentUrl) return;
      const res = await fetch(currentUrl);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      const ext = downloadExt(currentUrl, blob.type);
      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objectUrl;
      a.download = `${fileBase}.${ext}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objectUrl);
    } catch {
      // 跨域(CORS)/网络失败：download 属性对跨域 URL 无效，退回到新标签打开。
      if (currentUrl) window.open(currentUrl, "_blank", "noopener,noreferrer");
    }
  };

  const handleSetAsCover = async () => {
    if (sourceKind !== "project" || !activeVariant || activeVariantIsCover || settingCover || generating) return;
    setSettingCover(true);
    try {
      const projectId = sourceId.replace(/^project-/, "");
      const result = await api.setAssetCoverVariant(
        projectId,
        asset.id,
        SINGULAR_TYPE[type] as "character" | "scene" | "prop",
        activeVariant.id,
      );
      onCoverUpdated?.(result);
      toast.success(t("coverUpdated"));
    } catch (error) {
      toast.error(t("coverUpdateFailed"), {
        body: (error as any)?.response?.data?.detail || (error as Error)?.message,
      });
    } finally {
      setSettingCover(false);
    }
  };

  const refreshRevision = async (projectId: string) => {
    const [history, project] = await Promise.all([
      api.getAssetRevisions(projectId, SINGULAR_TYPE[type], asset.id),
      api.getProject(projectId),
    ]);
    setRevisionHistory(history);
    useProjectStore.getState().updateProject(projectId, project);
    onRevisionUpdated?.();
  };

  const handleConfirmRevision = async () => {
    if (!revisionHistory || savingRevision || sourceKind !== "project") return;
    const projectId = sourceId.replace(/^project-/, "");
    setSavingRevision(true);
    try {
      await api.confirmAssetRevision(
        projectId, SINGULAR_TYPE[type], asset.id, revisionHistory.current_revision,
        checkedVariantIds, activeVariantId && checkedVariantIds.includes(activeVariantId) ? activeVariantId : undefined,
      );
      await refreshRevision(projectId);
      toast.success(t("revisionConfirmed"));
    } catch (error) {
      toast.error(t("revisionFailed"), { body: (error as any)?.response?.data?.detail || (error as Error)?.message });
    } finally {
      setSavingRevision(false);
    }
  };

  const handleRestoreRevision = async (revision: number) => {
    if (!revisionHistory || savingRevision || sourceKind !== "project") return;
    if (!window.confirm(t("restoreRevisionConfirm", { revision }))) return;
    const projectId = sourceId.replace(/^project-/, "");
    setSavingRevision(true);
    try {
      await api.restoreAssetRevision(projectId, SINGULAR_TYPE[type], asset.id,
        revision, revisionHistory.current_revision);
      await refreshRevision(projectId);
      toast.success(t("revisionRestored"));
    } catch (error) {
      toast.error(t("revisionFailed"), { body: (error as any)?.response?.data?.detail || (error as Error)?.message });
    } finally {
      setSavingRevision(false);
    }
  };

  // 生成更多变体：仅 project 资产可用（series 无生成端点）。复用按项目 batch 生成管线，
  // 完成后优先使用任务返回的目标资产快照，并高亮最新一张。
  const handleGenerateVariants = async (approved?: { request: AssetImageReviewRequest; review: AssetImageReviewProjection }) => {
    if (sourceKind !== "project" || generating) return;
    if (!approved) {
      if (!generationPrompt.trim()) return;
      const projectId = sourceId.replace(/^project-/, "");
      setPendingImageReview({
        asset_id: asset.id,
        asset_type: SINGULAR_TYPE[type] as "character" | "scene" | "prop",
        generation_type: type === "characters" ? "reference_sheet" : "all",
        prompt: generationPrompt.trim(),
        negative_prompt: generationNegativePrompt,
        batch_size: VARIANT_BATCH,
        model_name: currentProject?.id === projectId && !currentProject.series_id
          ? resolveAssetGenerationModel(currentProject.model_settings?.t2i_model)
          : undefined,
        image_generation_mode: "text",
        apply_style: false,
        preserve_prompt: true,
      });
      return;
    }
    const frozen = approved.request;
    const assetId = asset.id;
    // 父层传入的是列表 key（`project-<id>`）；生成/刷新 API 需要裸 project id。
    const projectId = sourceId.replace(/^project-/, "");
    setGenerating(true);
    const tid = toast.progress(t("generatingVariants"), {
      body: t("generatingVariantsBody", { name: asset.name, count: VARIANT_BATCH }),
    });
    try {
      const resp = await api.generateAsset(
        projectId,
        assetId,
        SINGULAR_TYPE[type],
        "",
        "",
        frozen.generation_type,
        frozen.prompt,
        false,
        frozen.negative_prompt,
        frozen.batch_size,
        frozen.model_name,
        undefined,
        undefined,
        [],
        "text",
        true,
        approved.review.resolution ? approved.review : approved.review.fingerprint,
      );
      const taskId = (resp as { _task_id?: string } | undefined)?._task_id;
      let taskAsset: any;
      if (taskId) {
        const completedTask = await waitForAssetTask(
          () => api.getTaskStatus(taskId),
          () => aliveRef.current && currentAssetIdRef.current === assetId,
          t("genFailed"),
        );
        if (!completedTask) return; // 已卸载
        if (
          completedTask.asset_id === assetId
          && completedTask.asset_type === SINGULAR_TYPE[type]
          && completedTask.asset
        ) {
          taskAsset = completedTask.asset;
        }
      }
      if (!aliveRef.current || currentAssetIdRef.current !== assetId) return;
      let updated = taskAsset;
      if (!updated) {
        const proj = await api.getProject(projectId);
        const list: (Character | Scene | Prop)[] =
          (type === "characters" ? proj?.characters : type === "scenes" ? proj?.scenes : proj?.props) ?? [];
        updated = list.find((a) => a.id === assetId);
      }
      const freshVariants = (updated ? primaryImageAsset(updated, type)?.variants : undefined) ?? [];
      if (!aliveRef.current || currentAssetIdRef.current !== assetId) return;
      const added = freshVariants.filter((v) => !baseIds.has(v.id));
      setExtraVariants(freshVariants);
      if (added[0]) setActiveVariantId(added[0].id);
      toast.update(tid, {
        kind: "success",
        title: t("variantsGenerated"),
        body: added.length ? t("variantsAddedBody", { count: added.length }) : t("variantsRefreshed"),
        autoCloseMs: 5000,
      });
    } catch (e) {
      const msg = e instanceof Error ? e.message : t("genFailed");
      if (aliveRef.current) toast.update(tid, { kind: "error", title: t("variantsGenFailed"), body: msg, autoCloseMs: 0 });
    } finally {
      if (aliveRef.current) setGenerating(false);
    }
  };

  // 提升到全局：把 project/series 来源资产 deep-copy 进全局共享池（global 来源不显示该按钮）。
  // 成功后 toast 并回调父层刷新（新入池资产即出现在「全局 / 共享」分组）。
  const handlePromote = async () => {
    if (sourceKind === "global" || promoting) return;
    // 父层传入的是列表 key（`project-<id>` / `series-<id>`）；promote API 需要裸 id。
    const rawSourceId = sourceId.replace(/^(project|series)-/, "");
    setPromoting(true);
    try {
      await api.promoteAssetToLibrary(sourceKind, rawSourceId, SINGULAR_TYPE[type], asset.id);
      toast.success(t("promoteSuccess"), { body: t("promoteSuccessBody", { name: asset.name }) });
      onPromoted?.();
    } catch (e) {
      const msg = e instanceof Error ? e.message : t("promoteFailed");
      toast.error(t("promoteFailed"), { body: msg });
    } finally {
      setPromoting(false);
    }
  };

  return (
    <aside
      ref={asideRef}
      tabIndex={-1}
      className="fixed inset-0 z-50 w-full md:static md:inset-auto md:z-auto md:w-[340px] flex-shrink-0 h-full flex flex-col overflow-y-auto bg-surface border-l border-glass-border shadow-2xl atelier-reveal focus:outline-none"
      aria-label={t("inspectorAria")}
    >
      {/* Hero — 磨砂铺底 + object-contain：三视图/横竖混杂的资产完整展示不裁切（避免裁头）。 */}
      <div className="relative aspect-[3/4] bg-surface-inset overflow-hidden flex-shrink-0">
        {heroUrl ? (
          <>
            <img
              src={heroUrl}
              alt=""
              aria-hidden="true"
              className="absolute inset-0 w-full h-full object-cover blur-xl scale-110 opacity-40"
            />
            <img src={heroUrl} alt={asset.name} className="relative w-full h-full object-contain" />
          </>
        ) : (
          // 无图像：确定性渐变封面 + 颗粒，替代发灰占位图标。
          <>
            <div className="absolute inset-0" style={{ background: coverGradient(asset.id) }} aria-hidden="true" />
            <div
              className="absolute inset-0 mix-blend-overlay opacity-60"
              style={{ backgroundImage: GRAIN_URL }}
              aria-hidden="true"
            />
            <div className="relative w-full h-full grid place-items-center p-6 text-center">
              <span className="font-display atelier-display text-2xl font-semibold text-foreground tracking-tight">
                {asset.name}
              </span>
            </div>
          </>
        )}
        {/* amber halation overlay — only on starred (atelier signature; amber = starred). */}
        {starred && (
          <div
            className="pointer-events-none absolute inset-0 shadow-[inset_0_0_60px_-10px_var(--color-status-starred-bg)]"
            aria-hidden="true"
          />
        )}
        <button
          type="button"
          onClick={onToggleStar}
          aria-pressed={starred}
          aria-label={starred ? t("unstar") : t("star")}
          className={`absolute top-3 left-3 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full font-mono text-[0.625rem] font-bold uppercase tracking-[0.1em] backdrop-blur-md border transition-colors ${
            starred
              ? "text-status-starred-fg bg-status-starred-bg border-status-starred-border"
              : "text-text-secondary bg-black/40 border-transparent hover:text-foreground"
          }`}
        >
          <Star size={12} className={starred ? "fill-current" : ""} />
          {starred ? t("starred") : t("star")}
        </button>
        <button
          type="button"
          onClick={onClose}
          aria-label={t("closeInspector")}
          className="absolute top-3 right-3 w-8 h-8 rounded-full grid place-items-center bg-black/50 backdrop-blur-md text-foreground hover:bg-black/70 transition-colors"
        >
          <X size={15} />
        </button>
      </div>

      <div className="p-5 flex flex-col gap-5">
        <div>
          <AssetNameEditor key={asset.id} name={asset.name} onRename={onRename} className="font-display atelier-display text-xl font-semibold text-foreground" />
          <div className="font-mono text-[0.59375rem] text-text-muted tracking-[0.06em] uppercase mt-1.5">
            {TYPE_LABEL[type]} · {sourceName} · {t("variantCount", { count: variants.length })}
          </div>
        </div>

        {/* Variant strip */}
        {variants.length > 0 && (
          <div>
            <div className="font-mono text-[0.5625rem] font-semibold uppercase tracking-[0.16em] text-text-secondary mb-2.5">
              {t("variantsSection")}
            </div>
            <div className="grid grid-cols-4 gap-2">
              {variants.map((v) => {
                const on = v.id === activeVariant?.id;
                return (
                  <div key={v.id} className="relative aspect-square">
                    <button
                      type="button"
                      onClick={() => setActiveVariantId(v.id)}
                      aria-label={t("variantAlt")}
                      aria-current={on ? "true" : undefined}
                      className={`w-full h-full rounded-md overflow-hidden transition-transform hover:-translate-y-0.5 ${
                        on ? "ring-2 ring-primary" : "ring-1 ring-glass-border"
                      }`}
                    >
                      <AssetIndexPreview asset={{ source_scope: sourceKind, source_container_id: sourceKind === "global" ? "" : sourceId.replace(/^(project|series)-/, ""),
                        asset_type: SINGULAR_TYPE[type] as "character" | "scene" | "prop", asset_id: asset.id, variant_id: v.id }} alt={t("variantAlt")} />
                    </button>
                    {sourceKind === "project" && (
                      <label className="absolute bottom-1 right-1 grid place-items-center size-6 rounded bg-black/75 text-white cursor-pointer"
                        title={t("includeVariant")}>
                        <input type="checkbox" className="sr-only" checked={checkedVariantIds.includes(v.id)}
                          aria-label={t("includeVariant")}
                          onChange={(event) => setCheckedVariantIds((current) => event.target.checked
                            ? [...current, v.id] : current.filter((id) => id !== v.id))} />
                        {checkedVariantIds.includes(v.id) && <Check size={15} />}
                      </label>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {sourceKind === "project" && revisionHistory && (
          <section className="border-t border-glass-border pt-4">
            <div className="flex items-center justify-between text-xs text-text-secondary">
              <span>{t("assetRevision", { revision: revisionHistory.current_revision })}</span>
              <span>{revisionHistory.revisions.at(-1)?.confirmation_status === "user_confirmed"
                ? t("revisionConfirmedState") : t("revisionPendingState")}</span>
            </div>
            <button type="button" onClick={() => void handleConfirmRevision()} disabled={savingRevision}
              className="mt-3 w-full flex items-center justify-center gap-2 rounded-md bg-primary px-3 py-2 text-xs font-semibold text-on-accent disabled:opacity-50">
              {savingRevision ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
              {t("confirmAssetRevision")}
            </button>
            <details className="mt-3 text-xs text-text-secondary">
              <summary className="flex cursor-pointer items-center gap-2"><History size={14} />{t("revisionHistory")}</summary>
              <div className="mt-2 divide-y divide-glass-border">
                {[...revisionHistory.revisions].reverse().map((item) => (
                  <div key={item.revision} className="flex items-center justify-between py-2">
                    <span>{t("assetRevision", { revision: item.revision })} · {item.confirmation_status === "user_confirmed"
                      ? t("revisionConfirmedState") : t("revisionPendingState")}</span>
                    {item.revision !== revisionHistory.current_revision && (
                      <button type="button" onClick={() => void handleRestoreRevision(item.revision)}
                        disabled={savingRevision} title={t("restoreRevision")} aria-label={t("restoreRevision")}
                        className="rounded p-1 hover:bg-hover-bg disabled:opacity-50"><RotateCcw size={14} /></button>
                    )}
                  </div>
                ))}
              </div>
            </details>
          </section>
        )}

        {sourceKind === "project" && activeVariant && !activeVariantIsCover && (
          <button
            type="button"
            onClick={() => void handleSetAsCover()}
            disabled={settingCover || generating}
            className="w-full rounded-md border border-primary/40 px-3 py-2 text-xs font-medium text-primary hover:bg-primary/10 disabled:opacity-50"
          >
            {settingCover ? t("settingCover") : t("setAsCover")}
          </button>
        )}

        {/* Metadata */}
        <div>
          <div className="font-mono text-[0.5625rem] font-semibold uppercase tracking-[0.16em] text-text-secondary mb-2.5">
            {t("metadataSection")}
          </div>
          <div className="flex flex-col">
            {metaRows.map((row) => (
              <div
                key={row.label}
                className="flex justify-between items-center py-2 border-b border-glass-border last:border-b-0 text-[0.8125rem]"
              >
                <span className="font-mono text-[0.625rem] text-text-muted tracking-[0.04em]">{row.label}</span>
                <span className="text-foreground font-medium">{row.value}</span>
              </div>
            ))}
          </div>
        </div>

        {/* Prompt */}
        {prompt && (
          <div>
            <div className="font-mono text-[0.5625rem] font-semibold uppercase tracking-[0.16em] text-text-secondary mb-2.5">
              {t("promptSection")}
            </div>
            <div className="bg-surface-inset rounded-lg p-3.5 text-[0.8125rem] leading-relaxed text-text-secondary border-l-2 border-status-starred-border">
              {prompt}
            </div>
          </div>
        )}

        {/* Actions */}
        {/*
          生成更多变体：project 资产复用「按项目 batch 生成」管线，对当前 asset append 新变体
          （不替换），完成后并入本地展示并高亮最新一张；series 资产无生成端点（生成需在具体
          项目内进行），故置灰并提示在剧集内生成。「用于分镜」按钮已移除（占位、无落地路径）。
        */}
        <div className="flex flex-col gap-2">
          {sourceKind === "project" ? (
            <div className="space-y-2">
              <label htmlFor="library-generation-prompt" className="text-xs text-text-secondary">{t("reviewedImagePrompt")}</label>
              <textarea id="library-generation-prompt" value={generationPrompt}
                onChange={(event) => setGenerationPrompt(event.target.value)} rows={4}
                className="w-full rounded border border-glass-border bg-surface p-2 text-sm text-foreground" />
              <label htmlFor="library-generation-negative" className="text-xs text-text-secondary">{t("reviewedNegativePrompt")}</label>
              <textarea id="library-generation-negative" value={generationNegativePrompt}
                onChange={(event) => setGenerationNegativePrompt(event.target.value)} rows={2}
                className="w-full rounded border border-glass-border bg-surface p-2 text-sm text-foreground" />
            <button
              type="button"
              onClick={() => void handleGenerateVariants()}
              disabled={generating || !generationPrompt.trim()}
              className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-primary text-on-accent text-sm font-semibold hover:bg-primary-hover transition-colors disabled:opacity-60 disabled:cursor-not-allowed"
            >
              {generating ? <Loader2 size={15} className="animate-spin" /> : <Sparkles size={15} />}
              {generating ? t("generating") : t("generateMoreVariants")}
            </button>
            </div>
          ) : (
            <button
              type="button"
              disabled
              title={t("genInEpisodeTooltip")}
              className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-surface-inset border border-glass-border text-text-muted text-sm font-medium cursor-not-allowed disabled:opacity-60"
            >
              <Sparkles size={15} />
              {t("generateMoreVariants")}
              <span className="inline-flex items-center rounded-full px-1.5 py-0.5 font-mono text-[0.53125rem] font-semibold tracking-[0.06em] text-status-pending-fg bg-status-pending-bg border border-status-pending-border">
                {t("genInEpisodeBadge")}
              </span>
            </button>
          )}
          {/* 提升到全局：project/series 来源可用；global 来源隐藏（无需自我提升）。 */}
          {sourceKind !== "global" && (
            <button
              type="button"
              onClick={handlePromote}
              disabled={promoting}
              className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-surface-inset border border-glass-border text-foreground text-sm font-medium hover:bg-hover-bg transition-colors disabled:opacity-60 disabled:cursor-not-allowed"
            >
              {promoting ? <Loader2 size={15} className="animate-spin" /> : <Globe size={15} />}
              {promoting ? t("promoting") : t("promoteToGlobal")}
            </button>
          )}
          {/* 下载：v1 实做 */}
          <button
            type="button"
            onClick={handleDownload}
            disabled={!heroUrl}
            className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-surface-inset border border-glass-border text-foreground text-sm font-medium hover:bg-hover-bg transition-colors disabled:opacity-40"
          >
            <Download size={15} />
            {t("download")}
          </button>
        </div>
      </div>
      {pendingImageReview && <AssetImageSubmissionReview
        projectId={sourceId.replace(/^project-/, "")}
        request={pendingImageReview}
        onBack={() => setPendingImageReview(null)}
        onConfirm={(review) => {
          const request = pendingImageReview;
          setPendingImageReview(null);
          void handleGenerateVariants({ request, review });
        }}
      />}
    </aside>
  );
}
