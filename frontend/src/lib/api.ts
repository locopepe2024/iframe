import axios from "axios";
export type OptimizerProvider = "local_llm" | "llm" | "minimax_context_ir" | "gpt" | "qwen" | "deepseek" | "glm";

import type { ImageEditMode } from "@/lib/imageEditing";
import { extractScriptPreview, refineScriptPreview } from "./scriptExtraction";
import {
    analyzeAndApplyStoryboard,
    analyzeStoryboardPreview,
    applyStoryboardDraft as applyStoryboardDraftRequest,
    refineStoryboardPreview,
    type StoryboardGenerationOptions,
    type StoryboardDraftFrame,
    type StoryboardAnalysisLineage,
} from "./storyboardAnalysis";
import { runImportPreview, type SeriesImportPreview } from "./seriesImportAnalysis";
import { analyzeSeriesDirectorProfile, confirmSeriesDirectorProfile, getSeriesDirectorProfile, saveSeriesDirectorDraft, saveSeriesSourceContext } from "./seriesDirectorProfile";
import {
    analyzeDirectorProfile,
    refineDirectorProfile,
    type DirectorProfileDraft,
    type DirectorProfileDraftState,
    type DirectorProfileJobStatusListener,
} from "./directorProfile";
import {
    confirmDirectorShootingPlan,
    generateDirectorShootingPlan,
    getDirectorShootingPlan,
    getEpisodeVisualContext,
    syncEpisodeAssetsFromShootingPlan,
    bindEpisodePersonAsset,
    bindEpisodePlanAsset,
    bindEpisodePlanScene,
    getStoryboardAssetContext,
    getDirectorShootingPlanRevision,
    listDirectorShootingPlanRevisions,
    restoreDirectorShootingPlanRevision,
    saveDirectorShootingPlanDraft,
    type DirectorShootingPlan,
    type DirectorShootingPlanJobListener,
} from "./directorShootingPlan";
import type {
    ScriptFactLedgerDraft,
    ScriptFactLedgerEntry,
    ScriptFactLedgerQueryResult,
    ScriptFactLedgerSnapshot,
} from "@/store/projectStore";
import { DEFAULT_I2V_MODEL_ID } from "@/lib/modelCatalog";

// Dynamic API URL detection (no port enumeration):
// 1. Explicit override: NEXT_PUBLIC_API_URL (any env / proxy setup).
// 2. Browser dev mode (`next dev`, NODE_ENV==='development'): use Next's
//    same-origin proxy so anonymous identity cookies persist across requests.
// 3. Production / packaged (Electron): frontend is served by the backend, so use
//    the same origin.
const BACKEND_PORT = process.env.NEXT_PUBLIC_BACKEND_PORT || "17177";

type BrowserApiLocation = Pick<Location, "protocol" | "hostname" | "port">;

export const resolveBrowserApiUrl = (
    location: BrowserApiLocation,
    environment: string | undefined,
    backendPort: string,
): string => {
    const { protocol, hostname, port } = location;

    // Tauri desktop: frontend served via tauri:// protocol, backend on localhost.
    if (protocol === 'tauri:' || protocol === 'https:' && hostname === 'tauri.localhost') {
        return `http://127.0.0.1:${backendPort}`;
    }

    if (environment === 'development') {
        return "/api-proxy";
    }

    return `${protocol}//${hostname}${port ? ':' + port : ''}`;
};

const getApiUrl = (): string => {
    // Explicit override always wins (strip any trailing slash).
    const override = process.env.NEXT_PUBLIC_API_URL;
    if (override && override.trim()) {
        return override.trim().replace(/\/+$/, "");
    }

    if (typeof window !== 'undefined') {
        return resolveBrowserApiUrl(window.location, process.env.NODE_ENV, BACKEND_PORT);
    }

    // SSR fallback
    return `http://localhost:${BACKEND_PORT}`;
};

export const API_URL = getApiUrl();

// Coalesce overlapping navigation reads; never retain completed responses.
const pendingSeriesReads = new Map<string, Promise<any>>();

const API_KEY_IDENTITY_KEY = "lumenx-api-key-identity";
const API_KEY_IDENTITY_HEADER = "X-iFrame-API-Key-Identity";

/**
 * The open-source iframe build uses a provider API-key fingerprint as the
 * workspace identity. Only the fingerprint is retained locally; the provider
 * key itself remains in the encrypted user-config store.
 */
export const getApiKeyIdentity = (): string | null => {
    if (typeof window === "undefined") return null;
    try {
        const existing = window.localStorage.getItem(API_KEY_IDENTITY_KEY);
        if (existing && /^[A-Za-z0-9_-]{1,128}$/.test(existing)) return existing;
    } catch {
        /* local storage unavailable */
    }
    return null;
};

export const setApiKeyIdentity = async (apiKey: string): Promise<string | null> => {
    if (typeof window === "undefined" || !apiKey.trim()) return null;
    const bytes = new TextEncoder().encode(apiKey.trim());
    let digest: ArrayBuffer;
    if (window.crypto?.subtle) {
        digest = await window.crypto.subtle.digest("SHA-256", bytes);
    } else {
        // Web Crypto is unavailable in some HTTP iframe contexts. Keep the
        // fallback local and deterministic; only the digest is persisted.
        const K = [
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b,
            0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
            0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7,
            0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
            0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152,
            0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
            0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
            0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
            0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819,
            0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
            0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
            0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
            0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
        ];
        const words = Array.from(bytes);
        const bitLength = words.length * 8;
        words.push(0x80);
        while (words.length % 64 !== 56) words.push(0);
        for (let i = 7; i >= 0; i--) words.push((bitLength / 2 ** (i * 8)) & 0xff);
        let H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
        const rotr = (x: number, n: number) => (x >>> n) | (x << (32 - n));
        for (let offset = 0; offset < words.length; offset += 64) {
            const w = new Array<number>(64).fill(0);
            for (let i = 0; i < 16; i++) w[i] = ((words[offset + i * 4] << 24) | (words[offset + i * 4 + 1] << 16) | (words[offset + i * 4 + 2] << 8) | words[offset + i * 4 + 3]) >>> 0;
            for (let i = 16; i < 64; i++) {
                const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
                const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
                w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
            }
            let [a, b, c, d, e, f, g, h] = H;
            for (let i = 0; i < 64; i++) {
                const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
                const ch = (e & f) ^ (~e & g);
                const t1 = (h + S1 + ch + K[i] + w[i]) >>> 0;
                const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
                const maj = (a & b) ^ (a & c) ^ (b & c);
                const t2 = (S0 + maj) >>> 0;
                [h, g, f, e, d, c, b, a] = [g, f, e, (d + t1) >>> 0, c, b, a, (t1 + t2) >>> 0];
            }
            H = H.map((value, i) => (value + [a, b, c, d, e, f, g, h][i]) >>> 0);
        }
        const output = new Uint8Array(32);
        H.forEach((value, i) => { output[i * 4] = value >>> 24; output[i * 4 + 1] = value >>> 16; output[i * 4 + 2] = value >>> 8; output[i * 4 + 3] = value; });
        digest = output.buffer;
    }
    const identity = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
    window.localStorage.setItem(API_KEY_IDENTITY_KEY, identity);
    window.dispatchEvent(new Event("iframe:workspace-identity-changed"));
    return identity;
};

/** Mint a short-lived API-key scoped token for HTTPS/MCP test access. */
export const createApiKeySessionToken = async (apiKey: string, ttlSeconds = 3600): Promise<{
    access_token: string;
    token_type: "Bearer";
    expires_at: number;
    owner_profile_id: string;
    auth_mode: "api_key_session";
}> => {
    const response = await fetch(`${API_URL}/auth/session-token`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: apiKey, ttl_seconds: ttlSeconds }),
    });
    if (!response.ok) {
        let detail = `Failed to create session token (HTTP ${response.status})`;
        try {
            const payload = await response.json() as { detail?: string };
            if (payload.detail) detail = payload.detail;
        } catch { /* keep status detail */ }
        throw new Error(detail);
    }
    return response.json();
};

axios.interceptors.request.use(async (config) => {
    const apiKeyIdentity = getApiKeyIdentity();
    if (apiKeyIdentity) {
        config.headers = config.headers ?? {};
        if (!config.headers[API_KEY_IDENTITY_HEADER]) {
            config.headers[API_KEY_IDENTITY_HEADER] = apiKeyIdentity;
        }
        // The open-source iframe workspace is API-key scoped. Do not let a
        // stale browser login Bearer override that owner on business calls.
        delete config.headers.Authorization;
    }
    return config;
});

export const authenticatedFetch = (
    input: RequestInfo | URL,
    init: RequestInit = {},
): Promise<Response> => {
    const headers = new Headers(init.headers);
    if (typeof window !== "undefined") {
        const apiKeyIdentity = getApiKeyIdentity();
        if (apiKeyIdentity) {
            headers.set(API_KEY_IDENTITY_HEADER, apiKeyIdentity);
            headers.delete("Authorization");
        } else {
            const token = window.localStorage.getItem("lumenx-access-token");
            if (token && !headers.has("Authorization")) {
                headers.set("Authorization", `Bearer ${token}`);
            }
        }
    }
    return fetch(input, { ...init, headers });
};

export type ProviderMode = "dashscope" | "vendor";

export interface AssetLibraryReference {
    asset_type: "character" | "scene" | "prop" | "platform_reference" | "media";
    asset_id: string;
    variant_id: string;
    source_scope?: "shared" | "project" | "episode" | "series" | "private" | "platform";
    source_container_id?: string;
    revision?: number;
    application_mode?: "reference_only" | "parameters_only" | "parameters_with_media" | "parameters_with_video";
    applied_fields?: string[];
}

export interface PlatformReferenceContext {
    platform_resource_id: string;
    revision: number;
    title: string;
    summary: string;
    tags: string[];
    category_path: string;
    semantics: Record<string, unknown>;
}

export interface ReferenceMaterial {
    context?: PlatformReferenceContext | null;
    reference: AssetLibraryReference;
    path: string;
    label: string;
    media_id?: string;
}

export interface AssetImageReviewRequest {
    asset_id: string;
    asset_type: "character" | "scene" | "prop";
    generation_type: string;
    prompt: string;
    negative_prompt: string;
    batch_size: number;
    model_name?: string;
    aspect_ratio?: string;
    resolution?: "1K" | "2K";
    reference?: AssetLibraryReference;
    references?: AssetLibraryReference[];
    image_generation_mode: "text" | "reference";
    apply_style: false;
    preserve_prompt: true;
    scene_tool?: import("@/components/modules/SceneImageTools").SceneToolParams;
    /** Shared editor vocabulary; omitted for legacy callers and inferred from scene_tool. */
    edit_mode?: ImageEditMode;
}

export type AssetReviewApproval = string | Pick<AssetImageReviewProjection, "fingerprint" | "aspect_ratio" | "resolution">;

export interface AssetImageReviewProjection {
    resolution?: "1K" | "2K" | null;
    positive_prompt: string;
    negative_prompt: string;
    selected_model_id: string;
    aspect_ratio: string;
    generation_type: string;
    image_generation_mode: "text" | "reference";
    batch_size: number;
    reference_inputs: AssetLibraryReference[];
    design_revision_at_submission: number | null;
    scene_tool?: import("@/components/modules/SceneImageTools").SceneToolParams | null;
    edit_mode?: ImageEditMode;
    fingerprint: string;
}

export interface AssetReferenceIndexVariant {
    submission_snapshot?: {
        positive_prompt: string;
        negative_prompt: string;
        visual_design?: Record<string, unknown> | null;
    } | null;
    id: string;
    display_name?: string | null;
    media_id?: string | null;
    url: string;
    created_at?: number;
    prompt_used?: string | null;
    is_favorited?: boolean;
    reference_view_role?: string;
    reference_distance?: string;
    scene_tool?: import("@/components/modules/SceneImageTools").SceneToolParams | null;
    scene_tool_source_variant_id?: string | null;
    lighting_analysis?: import("@/components/modules/SceneImageTools").SceneToolParams | null;
}

export interface SceneReferenceLighting {
    source: "structured" | "cached" | "analyzed" | "requires_analysis";
    params: import("@/components/modules/SceneImageTools").SceneToolParams | null;
    prompt: string | null;
}

export interface AssetReferenceIndexEntry {
    asset_type: "character" | "scene" | "prop";
    asset_id: string;
    name: string;
    description?: string;
    starred?: boolean;
    source_scope: "episode" | "project" | "series" | "global";
    source_container_id?: string | null;
    source_name?: string | null;
    selected_variant_id?: string | null;
    cover_variant_id?: string | null;
    variants: AssetReferenceIndexVariant[];
}

export interface AssetCoverSelectionResult {
    asset_type: "character" | "scene" | "prop";
    asset_id: string;
    cover_variant_id: string;
    variant: {
        id: string;
        url: string;
        created_at: number;
    };
}

export interface AssetRevisionRecord {
    revision: number;
    content_hash: string;
    confirmation_status: "legacy_attached" | "user_confirmed";
    created_at: number;
    snapshot: Record<string, unknown>;
}

export interface AssetRevisionHistory {
    asset_type: "character" | "scene" | "prop";
    asset_id: string;
    source: "script" | "series" | "global";
    current_revision: number;
    revisions: AssetRevisionRecord[];
}

export interface CharacterAssetPackView {
    character_id: string;
    source_scope: "project" | "series";
    source_container_id: string;
    asset_revision: number;
    pack: null | {
        pack_id: string;
        current_revision: number;
        revisions: Array<{
            revision: number;
            kind: "front_full_body_anchor";
            variant_id: string;
            media_id?: string | null;
            source_asset_revision: number;
            source_design_revision: number;
            confirmed_at: number;
        }>;
    };
}

export interface EpisodeCharacterUse {
    use_id: string;
    project_character_id: string;
    label: string;
    condition: string;
    source_pack_id: string;
    source_pack_revision: number;
    source_design_revision: number;
    source_anchor_variant_id: string;
    source_anchor_media_id?: string | null;
    selected_asset_id: string;
    selected_asset_revision: number;
    selected_variant_id: string;
    selected_media_id?: string | null;
    selected_source_scope: "project" | "series" | "episode";
    selected_source_container_id: string;
    status: "confirmed";
    confirmed_at: number;
}

export interface AssetReferenceIndex {
    schema_version: 1;
    project_id: string;
    assets: AssetReferenceIndexEntry[];
}

export interface PlatformReferenceResource {
    platform_resource_id: string;
    revision: number;
    kind: string;
    category_path?: string;
    dictionary?: { semantic_domain: "character.identity" | "character.look" | "character.performance" | "world.style"; entry_type: "term" | "pattern" | "case"; members?: { platform_resource_id: string; revision: number; role: string }[] };
    title: string;
    summary?: string;
    tags?: string[];
    payload?: {
        prompt_used?: string;
        structured_prompt?: { content?: string };
        media_file?: string | null;
        [key: string]: unknown;
    };
    status: "active" | "retired" | "candidate" | "review";
    provenance: {
        license: string;
        content_sha256: string;
        source?: string;
        source_url?: string;
        attribution?: string;
        notice_text?: string;
        rights_confirmed?: boolean;
    };
    [key: string]: unknown;
}

export interface PlatformReferenceFacets {
    categories: { id: string; label: string; count: number }[];
    tags: { id: string; label: string; count: number }[];
}

export interface PlatformReferenceCatalog {
    scope: "platform_shared";
    schema_version: number;
    catalog_revision: string;
    resources: PlatformReferenceResource[];
    total?: number;
    facets?: PlatformReferenceFacets;
}

export interface PlatformReferenceReviewer {
    authorized: boolean;
}

export interface WorkbenchTemplate {
    template_id: string;
    revision: number;
    kind: "image" | "video";
    station: "character" | "scene" | "prop" | "shot";
    title: string;
    focus: string;
    input_slots: Array<{ id: string; label: string; required: boolean }>;
    source: { repository: string; commit: string; path: string; license: string; content_sha256: string };
    media: [];
}

export interface WorkbenchTemplateCatalog {
    schema_version: 1;
    catalog_revision: string;
    templates: WorkbenchTemplate[];
}

/**
 * PR-3g #3 · TTS voice metadata returned by GET /voices.
 * Family-aware fields (family/dialect/lang_primary/supports_instruction)
 * power the Voice picker modal's tabbed UI (Q15.5 B):
 *   Tab 1 系统音色 → origin === "system"
 *   Tab 2 我的复刻 → origin === "clone"   (PR-3h)
 *   Tab 3 我的设计 → origin === "design"  (PR-3i)
 * Inside Tab 1, group by family (cosyvoice / qwen3) + dialect markers.
 */
export interface VoiceMeta {
    id: string;
    name: string;
    gender: "Male" | "Female" | "Neutral" | "Unknown";
    model: string;                                            // backend model id (cosyvoice-v3-flash / qwen3-tts-flash / ...)
    provider?: "uniart" | "greena";
    family: "cosyvoice" | "qwen3" | "minimax";
    supports_instruction: boolean;
    dialect?: string | null;                                  // 'shanghai' | 'beijing' | 'sichuan' | 'cantonese' | etc.
    lang_primary?: string | null;                             // 'es' | 'ru' | 'it' | 'ko' | 'ja' | 'de' | 'fr' for international
    origin: "system" | "clone" | "design";
}

/**
 * PR-3h · Custom voice entry from series.custom_voices[].
 * Returned by GET /series/{id}/custom_voices and POST /voice/clone (single).
 * Picker tabs 2/3 render these alongside the system catalog.
 */
export interface CustomVoice {
    id: string;                            // dashscope voice_id
    label: string;                         // user-given display name
    origin: "clone" | "design";
    target_model: string;                  // e.g. "cosyvoice-v3.5-plus"
    family: "cosyvoice" | "qwen3";
    created_at: number;
    source_audio_url?: string | null;      // clone-specific
    voice_prompt?: string | null;          // design-specific (PR-3i)
}

export interface EnvConfigPayload {
    DASHSCOPE_API_KEY?: string;
    OPENAI_API_KEY?: string;
    UNIART_API_KEY?: string;
    LLM_PROVIDER?: string;
    OPENAI_BASE_URL?: string;
    OPENAI_MODEL?: string;
    ALIBABA_CLOUD_ACCESS_KEY_ID?: string;
    ALIBABA_CLOUD_ACCESS_KEY_SECRET?: string;
    OSS_BUCKET_NAME?: string;
    OSS_ENDPOINT?: string;
    OSS_BASE_PATH?: string;
    OSS_ENABLE?: boolean;
    IFRAME_MEDIA_ROOT?: string;
    IFRAME_STORAGE_BACKEND?: 'local' | 'cos';
    PROVIDER_MEDIA_PUBLIC_BASE_URL?: string;
    PROVIDER_MEDIA_URL_TTL_SECONDS?: number | string;
    MANAGED_COS_CONFIGURED?: boolean;
    KLING_PROVIDER_MODE?: ProviderMode;
    VIDU_PROVIDER_MODE?: ProviderMode;
    PIXVERSE_PROVIDER_MODE?: ProviderMode;
    KLING_ACCESS_KEY?: string;
    KLING_SECRET_KEY?: string;
    VIDU_API_KEY?: string;
    endpoint_overrides?: Record<string, string>;
    // Secrets from GET are masked (bullets + last 4 chars). This map reports
    // which credential fields are actually configured on the backend.
    secrets_configured?: Record<string, boolean>;
    [key: string]: string | number | Record<string, string> | Record<string, boolean> | Record<string, unknown> | boolean | undefined;
}

export interface UserConfigPayload {
    catalog_name?: 'uniart' | 'greena';
    UNIART_API_KEY?: string;
    UNIART_BASE_URL?: string;
    preferences?: Record<string, unknown>;
    runtime_uniart_available?: boolean;
    secrets_configured?: Record<string, boolean>;
    secret_prefixes?: Record<string, string>;
}

// R2V v2 Phase 4 — Cross-episode reconcile types
export interface ReconcileSuggestion {
    local_id: string;
    local_name: string;
    suggested_series_id: string | null;
    suggested_series_name: string | null;
    confidence: number;
}

export interface BgmPreset {
    id: string;
    label: string;
    mood: string;
    url: string;
}

// Assembly v1 — stable, URL-free editorial plan.  The backend owns the
// reference/overlap checks; the client only edits bounded millisecond ranges.
export type AssemblyScope = "project" | "series";
export type AssemblyLaneKind = "video" | "dialogue" | "bgm" | "sfx" | "subtitle" | "markers";
export type AssemblyMarkerType = "episode" | "memory" | "story_node" | "note";

export interface AssemblyClip {
    id: string;
    timeline_start_ms: number;
    timeline_end_ms: number;
    source_start_ms?: number;
    source_end_ms?: number | null;
    source_project_id?: string | null;
    source_episode_id?: string | null;
    source_frame_id?: string | null;
    source_task_id?: string | null;
    source_media_id?: string | null;
    source_refs: string[];
    label?: string | null;
    enabled: boolean;
    gain?: number | null;
    text?: string | null;
}

export interface AssemblyLane {
    id: string;
    kind: AssemblyLaneKind;
    muted?: boolean;
    clips: AssemblyClip[];
    allow_overlap: boolean;
    label?: string | null;
}

export interface AssemblyMarker {
    id: string;
    time_ms: number;
    label: string;
    marker_type: AssemblyMarkerType;
    source_refs: string[];
    source_episode_id?: string | null;
}

export interface AssemblyEditPlan {
    burn_subtitle_lane_id?: string | null;
    id: string;
    scope: AssemblyScope;
    target_duration_ms: number;
    revision: number;
    source_revision?: number | null;
    director_revision?: number | null;
    content_ir_revision?: number | null;
    provenance: Record<string, unknown>;
    lanes: AssemblyLane[];
    markers: AssemblyMarker[];
}

export interface ReconcileAction {
    local_id: string;
    action: "merge_into_series" | "create_new_in_series" | "skip";
    target_series_id?: string;
}

export interface VideoTask {
    id: string;
    project_id: string;
    image_url: string;
    prompt: string;
    status: "pending" | "processing" | "completed" | "failed";
    video_url?: string;
    video_media_id?: string | null;
    duration: number;
    seed?: number;
    resolution: string;
    generate_audio: boolean;
    audio_url?: string;
    prompt_extend: boolean;
    negative_prompt?: string;
    created_at: number;
    model?: string;
    frame_id?: string;
    generation_mode?: string;
    reference_video_urls?: string[];
    reference_image_urls?: string[];
    ratio?: string;
    /** Failure reason set by pipeline / cancel / orphan recovery. */
    error?: string | null;
    /** Non-blocking warning produced when current shot fields differ from the optimized snapshot. */
    warning?: string | null;
    /** User-starred shortlist flag (multi-select per shot) — set via
     *  PATCH /annotate. Optional on the wire so older task records
     *  parse unchanged. */
    is_starred?: boolean;
    /** User-attached short free-text note (≤20 chars, server-truncated). */
    label?: string | null;
    /** Source tab in the Storyboard R2V workbench. Pre-Phase-2 records
     *  parse with null/undefined; CandidatesSection falls back to
     *  generation_mode to bucket them in that case. */
    workbench_tab?: "t2i_i2v" | "direct_r2v" | null;
    /** Provider-side identifiers (Issue 17). Used by TaskQueuePanel to let
     *  users copy IDs into the provider's console (Bailian / 百炼 etc.) for
     *  diagnosis. Different platforms use different naming — these are
     *  normalized canonical fields. provider_request_id may be absent for
     *  platforms that don't expose one (Vidu / PixVerse). */
    provider_name?: string | null;
    provider_task_id?: string | null;
    provider_request_id?: string | null;
}

// ─── Storyboard Schema v2 types ─────────────────────────────────────────────

export interface DialogueStructured {
    speaker: string;
    line: string;
    emotion?: string | null;
    delivery?: string | null;
}

export interface CameraMovementStructured {
    primary: string;
    secondary?: string | null;
    speed: string;
    description?: string | null;
}

export interface BlockingData {
    description?: string | null;
    stage?: Array<{
        ref: string;
        zone?: string | null;
        depth?: string | null;
        height?: string | null;
        facing?: string | null;
        posture?: string | null;
    }> | null;
    camera_relation?: string | null;
}

export interface AudioNoteData {
    sfx?: string | null;
    ambience?: string | null;
    bgm_note?: string | null;
}

export interface LightingData {
    direction?: string | null;
    quality?: string | null;
    color_temp?: string | null;
    description?: string | null;
}

export async function runStoryboardBatch(scriptId: string, operation: "initialize" | "refine_batch",
    onEvent: (event: RefineSSEEvent) => void) {
    const base = API_URL + "/projects/" + encodeURIComponent(scriptId) + "/storyboard/" + operation;
    const owner = getApiKeyIdentity();
    const key = JSON.stringify(["storyboard.batch", owner, base]);
    let jobId: string | null = null;
    try { jobId = sessionStorage.getItem(key); } catch {}
    if (!jobId) {
        const response = await authenticatedFetch(base + "?detached=true", { method: "POST" });
        if (!response.ok) throw new Error("Batch submission failed: " + response.status);
        const job = await response.json();
        if (typeof job.id !== "string" || !job.id) throw new Error("Missing batch ID");
        jobId = job.id as string;
        try { sessionStorage.setItem(key, jobId); } catch {}
    }
    const url = base + "/jobs/" + encodeURIComponent(jobId);
    const finish = () => {
        try { if (sessionStorage.getItem(key) === jobId) sessionStorage.removeItem(key); } catch {}
    };
    const checkOwner = () => {
        if (owner !== getApiKeyIdentity()) throw new Error("Workspace changed");
    };
    const terminal = operation === "initialize" ? "initialize_complete" : "batch_complete";
    let cursor = 0;
    for (let attempt = 0; ; attempt++) {
        checkOwner();
        if (attempt < 2) {
            const stream = await authenticatedFetch(url + "/events?since_sequence=" + cursor,
                { signal: AbortSignal.timeout(90000) }).catch(() => null);
            const reader = stream?.ok ? stream.body?.getReader() : null;
            if (reader) {
                const decoder = new TextDecoder();
                let buffer = "";
                try {
                    read: while (true) {
                        const chunk = await reader.read().catch(() => null);
                        if (!chunk || chunk.done) break;
                        buffer += decoder.decode(chunk.value, { stream: true });
                        const blocks = buffer.split(/\r?\n\r?\n/);
                        buffer = blocks.pop() || "";
                        for (const block of blocks) {
                            const kind = /^event: *([^\r\n]+)/m.exec(block)?.[1];
                            if (!kind) continue;
                            if (kind === terminal || kind === "job_error") break read;
                            const sequence = Number(/^id: *(\d+)/m.exec(block)?.[1]);
                            const data = /^data: *(.+)/m.exec(block)?.[1];
                            if (!data || !Number.isSafeInteger(sequence)) break read;
                            if (sequence <= cursor) continue;
                            checkOwner();
                            onEvent({ ...JSON.parse(data), type: kind });
                            cursor = sequence;
                        }
                    }
                } finally { await reader.cancel().catch(() => undefined); }
            }
        }
        checkOwner();
        const response = await authenticatedFetch(url, { cache: "no-store" });
        if (response.status === 404) finish();
        if (!response.ok) throw new Error("Batch status unavailable: " + response.status);
        const job = await response.json();
        checkOwner();
        if (job.status !== "running") {
            finish();
            if (job.status !== "completed" || !job.result) throw new Error(job.error || "Batch failed");
            onEvent({ ...job.result, type: terminal });
            return job.result as { success: number; failed: number };
        }
        await new Promise(resolve => setTimeout(resolve, attempt === 0 ? 500 : 5000));
    }
}

export interface RefineSSEEvent {
    type: "frame_refine_start" | "frame_refine_complete" | "frame_refine_error" | "batch_complete"
        | "frame_initialize_start" | "frame_initialize_complete" | "frame_initialize_error" | "initialize_complete";
    frame_id?: string;
    frame_index?: number;
    total?: number;
    success?: number;
    failed?: number;
    error?: string;
}

type PolishJob = {
    id: string;
    status: string;
    result?: { prompt_cn?: string; prompt_en?: string; detail?: Record<string, unknown> } | null;
    error?: string | null;
};

async function submitPolishJob(scriptId: string, mode: "video" | "r2v", payload: object) {
    const base = `${API_URL}/projects/${encodeURIComponent(scriptId)}/polish-jobs`;
    const started = await axios.post<PolishJob>(`${base}/${mode}`, payload, { timeout: 15_000 });
    const jobId = started.data.id;
    if (!jobId) throw new Error("Polish job did not return an ID");
    const deadline = Date.now() + 10 * 60_000;
    while (Date.now() < deadline) {
        const { data: job } = await axios.get<PolishJob>(`${base}/${encodeURIComponent(jobId)}`, { timeout: 15_000 });
        if (job.status === "completed") {
            if (job.result?.detail) throw { response: { data: { detail: job.result.detail } } };
            if (job.result?.prompt_cn && job.result?.prompt_en) return job.result;
            throw new Error("Polish job returned no bilingual result");
        }
        if (job.status === "failed" || job.status === "superseded") {
            throw { response: { data: { detail: {
                reason: "api_error",
                message_zh: job.error || "润色任务失败，请重试。",
                message_en: job.error || "Polish task failed. Please retry.",
            } } } };
        }
        await new Promise(resolve => setTimeout(resolve, 3000));
    }
    throw { response: { data: { detail: {
        reason: "api_error",
        message_zh: "润色处理时间过长，请稍后重试。",
        message_en: "Polish is taking too long. Please try again later.",
    } } } };
}

export const api = {
    getScriptDocumentProject: async (documentId: string): Promise<{ project_id: string | null; series_id: string | null }> => {
        const res = await axios.get(`${API_URL}/script-documents/${documentId}/production-project`);
        return res.data;
    },
    getScriptDocumentSeries: async (documentId: string): Promise<{ series_id: string | null }> => {
        const res = await axios.get(`${API_URL}/script-documents/${documentId}/production-series`);
        return res.data;
    },

    createProject: async (title: string, text: string, skipAnalysis: boolean = false, workflowMode: string = "r2v", seriesId?: string, sourceScriptDocumentId?: string) => {
        const res = await axios.post(`${API_URL}/projects`, { title, text, workflow_mode: workflowMode, series_id: seriesId, source_script_document_id: sourceScriptDocumentId }, {
            params: { skip_analysis: skipAnalysis }
        });
        return { ...res.data, originalText: res.data.original_text };
    },

    getProjects: async () => {
        const res = await axios.get(`${API_URL}/projects/`);
        return res.data.map((p: any) => ({ ...p, originalText: p.original_text }));
    },

    getProject: async (scriptId: string) => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}`);
        return { ...res.data, originalText: res.data.original_text };
    },
    getProjectAuthoringContext: async (scriptId: string) => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/authoring-context`, {
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    getAssetReferenceIndex: async (scriptId: string): Promise<AssetReferenceIndex> => {
        const res = await axios.get<AssetReferenceIndex>(`${API_URL}/projects/${scriptId}/asset-index`, {
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    getSceneReferenceLighting: async (scriptId: string, reference: AssetLibraryReference, analyze = false): Promise<SceneReferenceLighting> => {
        const res = await axios.post<SceneReferenceLighting>(`${API_URL}/projects/${scriptId}/scene-reference-lighting`, reference, {
            params: { analyze },
        });
        return res.data;
    },

    getProjectAssetReferenceIndex: async (scriptId: string): Promise<AssetReferenceIndex> => {
        const res = await axios.get<AssetReferenceIndex>(`${API_URL}/projects/${scriptId}/asset-index`, {
            params: { scope: "project" },
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    getAssetLibraryIndex: async (): Promise<AssetReferenceIndex> => {
        const res = await axios.get<AssetReferenceIndex>(`${API_URL}/asset-index`, {
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    resolveReferenceMaterial: async (reference: AssetLibraryReference, projectId?: string, label = ""): Promise<ReferenceMaterial> => {
        const res = await axios.post(`${API_URL}/reference-materials/resolve`, { reference, project_id: projectId, label }, { timeout: 60000 });
        return res.data;
    },

    getPlatformReferenceLibrary: async (query = "", kind?: string, category?: string, tag?: string, semanticDomain?: string, entryType?: string, page?: { limit: number; offset: number; visual_only?: boolean }): Promise<PlatformReferenceCatalog> => {
        const res = await axios.get<PlatformReferenceCatalog>(`${API_URL}/platform-reference-library`, {
            params: { query: query || undefined, kind: kind || undefined, category: category || undefined, tag: tag || undefined, semantic_domain: semanticDomain || undefined, entry_type: entryType || undefined, ...page },
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    getWorkbenchTemplates: async (station?: string, query = ""): Promise<WorkbenchTemplateCatalog> => {
        const res = await axios.get<WorkbenchTemplateCatalog>(`${API_URL}/workbench-templates`, {
            params: { station: station || undefined, query: query || undefined },
        });
        if (!Array.isArray(res.data?.templates)) {
            throw new Error("Workbench template catalog is unavailable");
        }
        return res.data;
    },

    getPlatformReferenceReviewer: async (): Promise<PlatformReferenceReviewer> => {
        const res = await axios.get<PlatformReferenceReviewer>(`${API_URL}/platform-reference-library/reviewer`, {
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    getPlatformPublisher: async (): Promise<{ profile_id: string; authorized: boolean }> => {
        const res = await axios.get(`${API_URL}/platform-reference-library/publisher`);
        return res.data;
    },

    getPlatformPublisherGrants: async (): Promise<{ profile_ids: string[] }> => {
        const res = await axios.get(`${API_URL}/platform-reference-library/publisher-grants`);
        return res.data;
    },

    setPlatformPublisherGrant: async (profileId: string, enabled: boolean): Promise<{ profile_ids: string[] }> => {
        const res = await axios.post(`${API_URL}/platform-reference-library/publisher-grants`, { profile_id: profileId, enabled });
        return res.data;
    },

    getPlatformReferenceCategories: async (): Promise<{ categories: { id: string; label: string }[]; suggested_tags: string[] }> => {
        const res = await axios.get(`${API_URL}/platform-reference-library/categories`);
        return res.data;
    },

    submitPlatformCandidate: async (request: {
        source_generation_id: string;
        source_output_id?: string;
        kind: "image" | "video" | "prompt_preset";
        category_path: string;
        dictionary_entry_type?: "term" | "pattern" | "case";
        dictionary_members?: { platform_resource_id: string; revision: number; role: string }[];
        tags: string[];
        title: string;
        description: string;
        rights_confirmed: boolean;
    }): Promise<PlatformReferenceResource> => {
        const res = await axios.post(`${API_URL}/platform-reference-library/candidates`, request);
        return res.data;
    },

    submitUploadedPlatformVisualCandidate: async (request: {
        source_image_url: string;
        category_path: "reference/pose" | "reference/costume" | "reference/character";
        title: string;
        description: string;
        tags: string[];
        rights_confirmed: boolean;
        rights_note: string;
        source_url: string;
    }): Promise<PlatformReferenceResource> => {
        const res = await axios.post<PlatformReferenceResource>(`${API_URL}/platform-reference-library/upload-candidates`, request);
        return res.data;
    },

    getPlatformReferenceReviewQueue: async (query = "", kind?: string): Promise<PlatformReferenceCatalog> => {
        const res = await axios.get<PlatformReferenceCatalog>(`${API_URL}/platform-reference-library/review-queue`, {
            params: { query: query || undefined, kind: kind || undefined },
            headers: { "Cache-Control": "no-cache" },
        });
        return res.data;
    },

    promotePlatformReferenceResource: async (
        resourceId: string,
        expectedHash?: string,
    ): Promise<PlatformReferenceResource> => {
        const res = await axios.post<PlatformReferenceResource>(
            `${API_URL}/platform-reference-library/${encodeURIComponent(resourceId)}/promote`,
            expectedHash ? { expected_hash: expectedHash } : {},
        );
        return res.data;
    },

    getAssemblyPlan: async (scope: AssemblyScope, resourceId: string): Promise<AssemblyEditPlan | null> => {
        const base = scope === "series" ? "series" : "projects";
        const res = await axios.get<AssemblyEditPlan | null>(`${API_URL}/${base}/${resourceId}/assembly-plan`);
        return res.data;
    },

    saveAssemblyPlan: async (
        scope: AssemblyScope,
        resourceId: string,
        plan: AssemblyEditPlan,
        expectedRevision?: number,
    ): Promise<AssemblyEditPlan> => {
        const base = scope === "series" ? "series" : "projects";
        const body = expectedRevision == null
            ? plan
            : { plan, expected_revision: expectedRevision };
        const res = await axios.put<AssemblyEditPlan>(`${API_URL}/${base}/${resourceId}/assembly-plan`, body);
        return res.data;
    },

    exportAssemblySubtitles: async (scope: AssemblyScope, id: string, laneId: string): Promise<Blob> => {
        const group = scope === "project" ? "projects" : "series";
        const result = await axios.get(`${API_URL}/${group}/${encodeURIComponent(id)}/assembly-plan/subtitles/${encodeURIComponent(laneId)}.srt`, { responseType: "blob" });
        return result.data;
    },

    renderAssemblyPlan: async (
        scope: AssemblyScope,
        resourceId: string,
    ): Promise<{ url: string }> => {
        const base = scope === "series" ? "series" : "projects";
        const res = await axios.post<{ url: string }>(
            `${API_URL}/${base}/${resourceId}/assembly-plan/render`,
        );
        return res.data;
    },

    deleteProject: async (scriptId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}`);
        return res.data;
    },

    /** Toggle the user-starred (featured) flag on a project. Returns the
     *  updated Script. No request body — the backend flips the current flag. */
    toggleProjectStarred: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/toggle_starred`);
        return res.data;
    },

    reparseProject: async (
        scriptId: string,
        text: string,
        draft?: { characters: any[]; crowd_groups?: any[]; scenes: any[]; props: any[] },
    ) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/reparse`, { text, ...(draft ? { draft } : {}) });
        return { ...res.data, originalText: res.data.original_text };
    },

    extractPreview: async (scriptId: string, text: string) => {
        return extractScriptPreview(API_URL, scriptId, text);
    },

    refineExtraction: async (
        scriptId: string,
        text: string,
        draft: { characters: any[]; crowd_groups?: any[]; scenes: any[]; props: any[] },
        instructions: string[],
    ) => refineScriptPreview(API_URL, scriptId, text, draft, instructions),

    /** Persist `original_text` without LLM reparse. Used for textarea
     *  blur-saves so navigation/reload doesn't drop in-progress drafts. */
    updateScriptText: async (scriptId: string, text: string) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/text`, { text });
        return { ...res.data, originalText: res.data.original_text };
    },

    syncDescriptions: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/sync_descriptions`);
        return res.data;
    },

    generateAssets: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/generate_assets`);
        return res.data;
    },

    createVideoTask: async (
        id: string,
        image_url: string,
        prompt: string,
        duration: number = 5,
        seed?: number,
        resolution: string = "720p",
        generateAudio: boolean = false,
        audioUrl?: string,
        promptExtend: boolean = true,
        negativePrompt?: string,
        batchSize: number = 1,
        model: string = DEFAULT_I2V_MODEL_ID,
        frameId?: string,
        shotType: string = "single",  // 'single' or 'multi' (only for wan2.6-i2v)
        generationMode: string = "i2v",  // 't2v' | 'i2v' | 'first_last_frame' | 'r2v'
        referenceVideoUrls: string[] = [],  // Reference videos for R2V (max 3)
        // Kling params
        mode?: string,
        sound?: boolean,
        cfgScale?: number,
        // Vidu params
        viduAudio?: boolean,
        movementAmplitude?: string,
        // HappyHorse params
        referenceImageUrls: string[] = [],  // Reference images for HappyHorse R2V (1-9)
        ratio?: string,  // Aspect ratio: 16:9, 9:16, 1:1, 4:3, 3:4
        // Storyboard R2V workbench tab the user clicked Generate from.
        // Distinct from generationMode (backend dispatcher); workbench_tab
        // lets the candidates panel group takes per UI tab on refresh.
        workbenchTab?: "t2i_i2v" | "direct_r2v",
        // Watermark toggle — supported across wan / kling / vidu / pixverse /
        // happyhorse video. undefined = leave to provider default (typically
        // off); explicit boolean is user's Advanced-section choice.
        watermark?: boolean,
        poseReferenceVariantIds?: Record<string, string[]>,
        directorSnapshotMediaId?: string,
        lastFrameUrl?: string,
        lastFrameMediaId?: string,
        visualSourceHash?: string,
        referenceAssetInputs?: Array<{ asset_type: "character" | "scene" | "prop"; asset_id: string; variant_id: string; media_id?: string | null }>,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${id}/video_tasks`, {
            image_url,
            prompt,
            duration,
            seed,
            resolution,
            generate_audio: generateAudio,
            audio_url: audioUrl,
            prompt_extend: promptExtend,
            negative_prompt: negativePrompt,
            batch_size: batchSize,
            model,
            frame_id: frameId,
            shot_type: shotType,
            generation_mode: generationMode,
            reference_video_urls: referenceVideoUrls,
            // Kling
            mode,
            sound: sound != null ? (sound ? "on" : "off") : undefined,
            cfg_scale: cfgScale,
            // Vidu
            vidu_audio: viduAudio,
            movement_amplitude: movementAmplitude,
            // HappyHorse
            reference_image_urls: referenceImageUrls,
            ratio,
            watermark,
            workbench_tab: workbenchTab,
            pose_reference_variant_ids: poseReferenceVariantIds,
            director_snapshot_media_id: directorSnapshotMediaId,
            last_frame_url: lastFrameUrl,
            last_frame_media_id: lastFrameMediaId,
            visual_source_hash: visualSourceHash,
            reference_asset_inputs: referenceAssetInputs,
        });
        return res.data;
    },

    /** Upload an external image as a T2I首帧 candidate for an I2V flow.
     *  Backend appends to the frame's t2i_image_urls history and auto-
     *  selects the new image (it becomes the active首帧, unlocking
     *  Step 2). Returns the updated frame.
     *
     *  Validation lives on the backend:
     *   - ≤ 8 MB (413 if exceeded)
     *   - jpg/jpeg/png/webp only (415 if not)
     *  The caller does cheap front-side checks first to avoid a
     *  round-trip on obvious rejects (file type / size from the File
     *  object) and surfaces backend errors verbatim otherwise. */
    uploadT2IFrame: async (scriptId: string, frameId: string, file: File, slot: "first" | "last" = "first") => {
        const formData = new FormData();
        formData.append("file", file);
        const res = await axios.post(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/upload_t2i?slot=${slot}`,
            formData,
            { headers: { "Content-Type": "multipart/form-data" } },
        );
        return res.data;
    },

    attachAssetFrame: async (scriptId: string, frameId: string, asset: AssetReferenceIndexEntry,
        variantId: string, slot: "first" | "last") => {
        const res = await axios.post(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/frames/${encodeURIComponent(frameId)}/attach_asset_frame`,
            {
                scope: asset.source_scope === "episode" ? "project" : asset.source_scope,
                container_id: asset.source_container_id || scriptId,
                asset_type: asset.asset_type,
                asset_id: asset.asset_id,
                variant_id: variantId,
                slot,
            },
        );
        return res.data;
    },

    /** Persist Storyboard R2V workbench state onto a frame.
     *  Used by StoryboardR2V to write tab/T2I history/active index/
     *  batch-count whenever the user changes them. Server clamps:
     *    t2i_image_urls ≤ 10 FIFO,
     *    t2i_selected_index ∈ [0, len-1],
     *    workbench_generate_count ∈ [1, 6].
     *  Unknown tab_mode returns 400. */
    updateFrameWorkbench: async (
        scriptId: string,
        frameId: string,
        patch: {
            workbench_tab_mode?: "t2i_i2v" | "direct_r2v";
            t2i_image_urls?: string[];
            t2i_selected_index?: number;
            last_frame_image_urls?: string[];
            last_frame_selected_index?: number;
            video_generation_mode?: "t2v" | "i2v" | "first_last_frame" | "r2v";
            workbench_generate_count?: number;
            video_model?: string;
            workbench_generate_audio?: boolean;
            workbench_prompt_is_optimized?: boolean;
            workbench_material_references?: AssetLibraryReference[];
            workbench_reference_variant_ids?: Record<string, string[]>;
            workbench_pose_reference_variant_ids?: Record<string, string[]>;
            workbench_director_snapshot_media_id?: string | null;
        },
    ) => {
        const res = await axios.patch(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/workbench`,
            patch,
        );
        return res.data;
    },

    getStoryboardContinuitySheet: async (scriptId: string) => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/storyboard/continuity-sheet`);
        return res.data as {
            rows: Array<{
                frame_id: string; shot_id: string | null; scene_id: string; scene_name: string | null;
                place_continuity_id: string | null; time_continuity_id: string | null;
                continuity_status: "confirmed" | "unresolved";
                scene_design_revision: number | null; plan_revision: number | null;
                style_hash: string; model: string;
                visual_source_hash: string;
                scene_baseline: Record<string, string | string[]>;
                asset_visual_context: string;
                asset_visual_issues: string[];
                fields: Record<string, { value: unknown; source_kind: string; source_id: string | null; source_revision: number | null; status: string }>;
                reference: { source_variant_id: string | null; source_design_revision: number | null; selected_fields: string[] } | null;
            }>;
            issues: Array<{ scope: string; field: string; frame_ids: string[]; values: Array<{ value: unknown; source_kind: string }>; status: string }>;
        };
    },

    listShotVisualPresets: async (scriptId: string, sceneId?: string) => {
        const res = await axios.get(
            `${API_URL}/projects/${scriptId}/shot-visual-presets`,
            { params: sceneId ? { scene_id: sceneId } : undefined },
        );
        return res.data;
    },

    previewShotVisualPreset: async (scriptId: string, frameId: string, presetId: string) => {
        const res = await axios.get(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/shot-visual-presets/${presetId}/projection`,
        );
        return res.data as {
            preset: { id: string; name: string; source_frame_id?: string | null; source_asset_id?: string | null; source_variant_id?: string | null };
            reference_image_available: boolean;
            source_label: string;
            projection: {
                scope: "same_place_time" | "same_time_world_light" | "different_time" | "unresolved";
                selected_fields: string[];
                source_visual_version_known: boolean;
                source_scene_design_revision?: number | null;
                available_fields: string[];
                eligible_fields: string[];
                suggested_fields: string[];
                visual_design: Record<string, Record<string, unknown>>;
            };
        };
    },

    saveShotVisualPreset: async (
        scriptId: string,
        frameId: string,
        payload: {
            name: string;
            visual_design?: Record<string, unknown>;
            compiled_prompt?: string;
            source_variant_id?: string | null;
            source_scene_revision?: number | null;
        },
    ) => {
        const res = await axios.post(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/shot-visual-presets`,
            payload,
        );
        return res.data;
    },

    applyShotVisualPreset: async (
        scriptId: string,
        frameId: string,
        presetId: string,
        applyMode: "parameters_only" | "parameters_with_reference" | "image_only" | "image_and_context" = "parameters_only",
        selectedFields: string[] = [],
    ) => {
        const res = await axios.post(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/shot-visual-presets/${presetId}/apply`,
            { apply_mode: applyMode, selected_fields: selectedFields },
        );
        return res.data;
    },


    uploadFile: async (file: File) => {
        const formData = new FormData();
        formData.append("file", file);
        const response = await authenticatedFetch(`${API_URL}/upload`, {
            method: "POST",
            body: formData,
        });
        if (!response.ok) throw new Error("Failed to upload file");
        return response.json();
    },

    /** Lightweight liveness probe + log path. Used by the Diagnose UI
     *  on stuck tasks. 5s timeout because it's only meant to confirm
     *  the backend is alive, not to wait through a slow request. */
    healthCheck: async (): Promise<{
        ok: boolean;
        time: number;
        log_file: string;
        log_dir: string;
        studio_projects: number;
    }> => {
        const res = await axios.get(`${API_URL}/health`, { timeout: 5000 });
        return res.data;
    },

    /** System dependency report (ffmpeg detection + version) used by
     *  Settings → About. ffmpeg -version can be slightly slow, so a
     *  more generous timeout than healthCheck. */
    checkSystem: async (): Promise<{
        system_info?: Record<string, unknown>;
        dependencies?: {
            ffmpeg?: { available: boolean; message: string; path: string | null };
        };
        status?: string;
    }> => {
        const res = await axios.get(`${API_URL}/system/check`, { timeout: 10000 });
        return res.data;
    },

    /** Return last N lines of the backend log + any ERROR-flavored
     *  lines, for the Diagnose UI on stuck tasks. Backend caps at
     *  1000 lines so a runaway client can't drag the server. */
    diagnoseLogTail: async (lines: number = 200): Promise<{
        path: string;
        total_lines?: number;
        returned_lines?: number;
        lines: string[];
        errors: string[];
        missing: boolean;
    }> => {
        const res = await axios.get(`${API_URL}/diagnose/log_tail`, {
            params: { lines },
            timeout: 8000,
        });
        return res.data;
    },

    /** Set the user's star + label annotations on a video task. Used
     *  by Storyboard's candidates panel (shortlist + free-text note).
     *  All payload fields optional; pass clear_label=true to remove
     *  the label explicitly (label=null on its own = "don't change"). */
    annotateVideoTask: async (
        scriptId: string,
        taskId: string,
        payload: { is_starred?: boolean; label?: string | null; clear_label?: boolean },
    ) => {
        const res = await axios.patch(
            `${API_URL}/projects/${scriptId}/video_tasks/${taskId}/annotate`,
            payload,
        );
        return res.data;
    },

    /** Mark a video task as failed-by-cancel. Provider-side render
     *  keeps going; this just unblocks the local UI. Already-completed
     *  tasks are a 404 no-op. */
    cancelVideoTask: async (scriptId: string, taskId: string) => {
        const res = await axios.post(
            `${API_URL}/projects/${scriptId}/video_tasks/${taskId}/cancel`,
        );
        return res.data;
    },

    /**
     * Upload an asset image as a new variant.
     * The uploaded image will be marked as the 'upload source' for reverse generation.
     */
    uploadAsset: async (
        scriptId: string,
        assetType: string,
        assetId: string,
        file: File,
        uploadType: string,
        description?: string
    ) => {
        const formData = new FormData();
        formData.append("file", file);

        const params = new URLSearchParams({
            upload_type: uploadType,
        });
        if (description) {
            params.append("description", description);
        }

        const response = await authenticatedFetch(
            `${API_URL}/projects/${scriptId}/assets/${assetType}/${assetId}/upload?${params.toString()}`,
            {
                method: "POST",
                body: formData,
            }
        );

        if (!response.ok) {
            const errorData = await response.json();
            throw new Error(errorData.detail || "Failed to upload asset");
        }

        return response.json();
    },

    assetVariantContentUrl: (scriptId: string, assetType: string, assetId: string, variantId: string) =>
        `${API_URL}/projects/${encodeURIComponent(scriptId)}/assets/${encodeURIComponent(assetType)}/${encodeURIComponent(assetId)}/variants/${encodeURIComponent(variantId)}/content`,

    previewAssetImageSubmission: async (scriptId: string, request: AssetImageReviewRequest): Promise<AssetImageReviewProjection> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/generate/preview`, request);
        return res.data;
    },
    previewSeriesAssetImageSubmission: async (seriesId: string, request: AssetImageReviewRequest): Promise<AssetImageReviewProjection> => {
        const res = await axios.post(`${API_URL}/series/${seriesId}/assets/generate/preview`, request);
        return res.data;
    },

    generateAsset: async (scriptId: string, assetId: string, assetType: string, stylePreset: string, stylePrompt?: string, generationType: string = "all", prompt: string = "", applyStyle: boolean = true, negativePrompt: string = "", batchSize: number = 1, modelName?: string, aspectRatio?: string, reference?: AssetLibraryReference, references?: AssetLibraryReference[], imageGenerationMode: "text" | "reference" = "text", preservePrompt: boolean = false, expectedReviewFingerprint?: AssetReviewApproval, sceneTool?: import("@/components/modules/SceneImageTools").SceneToolParams) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/generate`, {
            asset_id: assetId,
            asset_type: assetType,
            style_preset: stylePreset,
            style_prompt: stylePrompt,
            generation_type: generationType,
            prompt: prompt,
            apply_style: applyStyle,
            negative_prompt: negativePrompt,
            batch_size: batchSize,
            model_name: modelName,
            aspect_ratio: typeof expectedReviewFingerprint === "object" ? expectedReviewFingerprint.aspect_ratio : aspectRatio,
            resolution: typeof expectedReviewFingerprint === "object" ? expectedReviewFingerprint.resolution : undefined,
            ...(reference ? { reference } : {}),
            ...(references?.length ? { references } : {}),
            image_generation_mode: imageGenerationMode,
            ...(expectedReviewFingerprint ? { expected_review_fingerprint: typeof expectedReviewFingerprint === "string" ? expectedReviewFingerprint : expectedReviewFingerprint.fingerprint } : {}),
            preserve_prompt: preservePrompt,
            ...(sceneTool ? { scene_tool: sceneTool } : {}),
        });
        return res.data;
    },

    getTaskStatus: async (taskId: string) => {
        const res = await axios.get(`${API_URL}/tasks/${taskId}`);
        return res.data;
    },

    clearAssetGenerationState: async (scriptId: string, assetType: string, assetId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/${assetType}/${assetId}/generation/clear`);
        return res.data;
    },

    generateAssetVideo: async (scriptId: string, assetType: string, assetId: string, data: { prompt?: string, duration?: number, aspect_ratio?: string }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/${assetType}/${assetId}/generate_video`, data);
        return res.data;
    },

    /**
     * Generate Motion Reference video for an asset (Character Full Body/Headshot, Scene, or Prop).
     * This is part of Asset Activation v2.
     */
    generateMotionRef: async (
        scriptId: string,
        assetId: string,
        assetType: 'full_body' | 'head_shot' | 'scene' | 'prop',
        prompt?: string,
        audioUrl?: string,
        duration: number = 5,
        batchSize: number = 1
    ): Promise<any & { _task_id?: string }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/generate_motion_ref`, {
            asset_id: assetId,
            asset_type: assetType,
            prompt,
            audio_url: audioUrl,
            duration,
            batch_size: batchSize
        });
        return res.data;
    },

    deleteAssetVideo: async (scriptId: string, assetType: string, assetId: string, videoId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/assets/${assetType}/${assetId}/videos/${videoId}`);
        return res.data;
    },

    toggleAssetLock: async (scriptId: string, assetId: string, assetType: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/toggle_lock`, {
            asset_id: assetId,
            asset_type: assetType
        });
        return res.data;
    },

    toggleAssetStarred: async (scriptId: string, assetId: string, assetType: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/toggle_starred`, {
            asset_id: assetId,
            asset_type: assetType
        });
        return res.data;
    },

    toggleSeriesAssetStarred: async (seriesId: string, assetId: string, assetType: string) => {
        const res = await axios.post(`${API_URL}/series/${seriesId}/assets/toggle_starred`, {
            asset_id: assetId,
            asset_type: assetType
        });
        return res.data;
    },

    updateAssetImage: async (scriptId: string, assetId: string, assetType: string, imageUrl: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/update_image`, {
            asset_id: assetId,
            asset_type: assetType,
            image_url: imageUrl
        });
        return res.data;
    },

    setAssetCoverVariant: async (
        scriptId: string,
        assetId: string,
        assetType: "character" | "scene" | "prop",
        variantId: string,
    ): Promise<AssetCoverSelectionResult> => {
        const res = await axios.post<AssetCoverSelectionResult>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/assets/${encodeURIComponent(assetType)}/${encodeURIComponent(assetId)}/cover`,
            { variant_id: variantId },
            { timeout: 15_000 },
        );
        return res.data;
    },

    getAssetRevisions: async (scriptId: string, assetType: string, assetId: string): Promise<AssetRevisionHistory> => {
        const res = await axios.get<AssetRevisionHistory>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/assets/${encodeURIComponent(assetType)}/${encodeURIComponent(assetId)}/revisions`,
        );
        return res.data;
    },

    getCharacterAssetPack: async (scriptId: string, characterId: string): Promise<CharacterAssetPackView> => {
        const res = await axios.get<CharacterAssetPackView>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/characters/${encodeURIComponent(characterId)}/asset-pack`,
        );
        return res.data;
    },

    confirmCharacterAnchor: async (
        scriptId: string, characterId: string, variantId: string,
        expectedAssetRevision: number, expectedPackRevision: number,
    ): Promise<CharacterAssetPackView> => {
        const res = await axios.post<CharacterAssetPackView>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/characters/${encodeURIComponent(characterId)}/asset-pack/anchor`,
            { variant_id: variantId, expected_asset_revision: expectedAssetRevision,
                expected_pack_revision: expectedPackRevision, verified_front_full_body: true },
        );
        return res.data;
    },

    listEpisodeCharacterUses: async (scriptId: string): Promise<EpisodeCharacterUse[]> => {
        const res = await axios.get<{ uses: EpisodeCharacterUse[] }>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/character-uses`,
        );
        return res.data.uses;
    },

    confirmEpisodeCharacterUse: async (
        scriptId: string, projectCharacterId: string,
        input: { label: string; condition: string; selected_asset_id: string;
            selected_variant_id: string; expected_pack_revision: number; reviewed: true },
    ): Promise<EpisodeCharacterUse> => {
        const res = await axios.post<EpisodeCharacterUse>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/characters/${encodeURIComponent(projectCharacterId)}/episode-uses`,
            input,
        );
        return res.data;
    },

    selectFrameCharacterUse: async (
        scriptId: string, frameId: string, input: {
            project_character_id: string; use_id: string; expected_reference_revision: number;
        },
    ) => {
        const res = await axios.post(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/frames/${encodeURIComponent(frameId)}/character-use`,
            input,
        );
        return res.data;
    },

    confirmAssetRevision: async (
        scriptId: string, assetType: string, assetId: string,
        expectedRevision: number, activeVariantIds: string[], selectedVariantId?: string,
    ): Promise<{ revision: AssetRevisionRecord }> => {
        const res = await axios.post<{ revision: AssetRevisionRecord }>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/assets/${encodeURIComponent(assetType)}/${encodeURIComponent(assetId)}/revisions/confirm`,
            { expected_revision: expectedRevision, active_variant_ids: activeVariantIds,
                selected_variant_id: selectedVariantId },
        );
        return res.data;
    },

    restoreAssetRevision: async (
        scriptId: string, assetType: string, assetId: string,
        revision: number, expectedRevision: number,
    ): Promise<{ revision: AssetRevisionRecord }> => {
        const res = await axios.post<{ revision: AssetRevisionRecord }>(
            `${API_URL}/projects/${encodeURIComponent(scriptId)}/assets/${encodeURIComponent(assetType)}/${encodeURIComponent(assetId)}/revisions/${revision}/restore`,
            { expected_revision: expectedRevision },
        );
        return res.data;
    },

    selectAssetVariant: async (scriptId: string, assetId: string, assetType: string, variantId: string, generationType?: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/variant/select`, {
            asset_id: assetId,
            asset_type: assetType,
            variant_id: variantId,
            generation_type: generationType
        });
        return res.data;
    },

    deleteAssetVariant: async (scriptId: string, assetId: string, assetType: string, variantId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/variant/delete`, {
            asset_id: assetId,
            asset_type: assetType,
            variant_id: variantId
        });
        return res.data;
    },

    updateAssetVariantMetadata: async (
        scriptId: string,
        assetId: string,
        assetType: string,
        variantId: string,
        referenceViewRole?: string,
        referenceDistance?: string,
        displayName?: string,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/variant/metadata`, {
            asset_id: assetId,
            asset_type: assetType,
            variant_id: variantId,
            reference_view_role: referenceViewRole || null,
            reference_distance: referenceDistance || null,
            display_name: displayName,
        });
        return res.data;
    },

    favoriteAssetVariant: async (scriptId: string, assetId: string, assetType: string, variantId: string, isFavorited: boolean, generationType?: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/variant/favorite`, {
            asset_id: assetId,
            asset_type: assetType,
            variant_id: variantId,
            is_favorited: isFavorited,
            generation_type: generationType
        });
        return res.data;
    },

    updateModelSettings: async (
        scriptId: string,
        t2iModel?: string,
        i2iModel?: string,
        i2vModel?: string,
        characterAspectRatio?: string,
        sceneAspectRatio?: string,
        propAspectRatio?: string,
        storyboardAspectRatio?: string,
        imageModel?: string,
        r2vModel?: string,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/model_settings`, {
            t2i_model: t2iModel,
            i2i_model: i2iModel,
            i2v_model: i2vModel,
            r2v_model: r2vModel,
            image_model: imageModel,
            character_aspect_ratio: characterAspectRatio,
            scene_aspect_ratio: sceneAspectRatio,
            prop_aspect_ratio: propAspectRatio,
            storyboard_aspect_ratio: storyboardAspectRatio
        });
        return res.data;
    },

    getPromptConfig: async (scriptId: string) => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/prompt_config`);
        return res.data;
    },

    updatePromptConfig: async (scriptId: string, config: { storyboard_polish?: string; video_polish?: string; r2v_polish?: string; entity_extraction?: string; style_analysis?: string; storyboard_extraction?: string; polish_model?: string }) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/prompt_config`, config);
        return res.data;
    },

    /** Phase-2 默认 Prompt — built-in DEFAULT text for all six prompt keys
     *  (storyboard_polish / video_polish / r2v_polish / entity_extraction /
     *  style_analysis / storyboard_extraction). Settings pre-fills fields from
     *  this; on save it stores "" for any field still equal to its default
     *  (delta semantics → backend uses the built-in). */
    fetchPromptDefaults: async (): Promise<Record<string, string>> => {
        const res = await axios.get<Record<string, string>>(`${API_URL}/prompt_defaults`);
        return res.data;
    },

    selectVideo: async (scriptId: string, frameId: string, videoId: string) => {
        // Manual pick — sets frame.is_video_pinned=true so future
        // auto_select_latest_video calls (fired by R2V poll completion)
        // skip this frame.
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/select_video`, {
            video_id: videoId
        });
        return res.data;
    },

    autoSelectLatestVideo: async (scriptId: string, frameId: string) => {
        // Fire-and-forget on every R2V poll completion. Backend picks the
        // latest completed task for this frame and updates frame.video_url
        // unless the user has pinned a different take.
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/auto_select_latest_video`);
        return res.data;
    },

    unpinVideo: async (scriptId: string, frameId: string) => {
        // Clear the pin; selected_video_id and video_url stay put until
        // the next auto-select picks a newer completed task.
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/unpin_video`);
        return res.data;
    },

    mergeVideos: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/merge`);
        return res.data;
    },

    // Art Direction APIs
    analyzeScriptForStyles: async (scriptId: string, scriptText: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/art_direction/analyze`, {
            script_text: scriptText
        });
        return res.data;
    },

    saveArtDirection: async (scriptId: string, selectedStyleId: string, styleConfig: any, customStyles: any[] = [], aiRecommendations: any[] = []) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/art_direction/save`, {
            selected_style_id: selectedStyleId,
            style_config: styleConfig,
            custom_styles: customStyles,
            ai_recommendations: aiRecommendations
        });
        return res.data;
    },

    analyzeDirectorProfile: (scriptId: string, onStatus?: DirectorProfileJobStatusListener, skills: import("./directorSkills").CreativeSkillSelection[] = []) =>
        analyzeDirectorProfile(API_URL, scriptId, onStatus, skills),

    refineDirectorProfile: (
        scriptId: string,
        draft: DirectorProfileDraft,
        instructions: string[],
        onStatus?: DirectorProfileJobStatusListener,
    ) => refineDirectorProfile(API_URL, scriptId, draft, instructions, onStatus),

    getSeriesDirectorProfile: async (seriesId: string) => getSeriesDirectorProfile(API_URL, seriesId),
    analyzeSeriesDirectorProfile: (seriesId: string, onStatus?: DirectorProfileJobStatusListener, skills: import("./directorSkills").CreativeSkillSelection[] = []) => analyzeSeriesDirectorProfile(API_URL, seriesId, onStatus, skills),
    saveSeriesDirectorDraft: (seriesId: string, draft: Record<string, unknown>, draftName?: string) => saveSeriesDirectorDraft(API_URL, seriesId, draft, draftName),
    saveSeriesSourceContext: (seriesId: string, text: string) => saveSeriesSourceContext(API_URL, seriesId, text),
    confirmSeriesDirectorProfile: (seriesId: string) => confirmSeriesDirectorProfile(API_URL, seriesId),

    getDirectorProfileDraft: async (scriptId: string): Promise<DirectorProfileDraftState> => {
        const res = await axios.get<DirectorProfileDraftState>(`${API_URL}/projects/${scriptId}/director-profile/draft`);
        return res.data;
    },

    saveDirectorProfileDraft: async (
        scriptId: string,
        sourceRevision: number,
        expectedDraftRevision: number,
        draft: DirectorProfileDraft,
        draftName?: string,
    ): Promise<DirectorProfileDraftState> => {
        const res = await axios.put<DirectorProfileDraftState>(`${API_URL}/projects/${scriptId}/director-profile/draft`, {
            source_revision: sourceRevision,
            expected_draft_revision: expectedDraftRevision,
            draft,
            draft_name: draftName,
        });
        return res.data;
    },

    applyDirectorProfile: async (
        scriptId: string,
        draft: DirectorProfileDraft,
        expectedCurrentRevision?: number,
        expectedDraftRevision?: number,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/director-profile/apply`, {
            draft,
            expected_current_revision: expectedCurrentRevision,
            expected_draft_revision: expectedDraftRevision,
        });
        return res.data;
    },

    listDirectorProfileRevisions: async (scriptId: string) => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/director-profile/revisions`);
        return res.data;
    },

    generateDirectorShootingPlan: (scriptId: string, onStatus?: DirectorShootingPlanJobListener, skills: import("./directorSkills").CreativeSkillSelection[] = []) =>
        generateDirectorShootingPlan(API_URL, scriptId, onStatus, skills),

    getDirectorShootingPlan: (scriptId: string) =>
        getDirectorShootingPlan(API_URL, scriptId),

    getEpisodeVisualContext: (scriptId: string) =>
        getEpisodeVisualContext(API_URL, scriptId),

    syncEpisodeAssetsFromShootingPlan: (scriptId: string) =>
        syncEpisodeAssetsFromShootingPlan(API_URL, scriptId),

    bindEpisodePersonAsset: (scriptId: string, personId: string, assetId: string | null, expectedPlanRevision: number) =>
        bindEpisodePersonAsset(API_URL, scriptId, personId, assetId, expectedPlanRevision),

    bindEpisodePlanAsset: (scriptId: string, assetType: "scene" | "prop", planAssetIds: string[],
        assetId: string, expectedPlanRevision: number) =>
        bindEpisodePlanAsset(API_URL, scriptId, assetType, planAssetIds, assetId, expectedPlanRevision),
    bindEpisodePlanScene: (scriptId: string, sceneId: string, shotId: string | null,
        assetId: string, expectedPlanRevision: number) =>
        bindEpisodePlanScene(API_URL, scriptId, sceneId, shotId, assetId, expectedPlanRevision),

    getStoryboardAssetContext: (scriptId: string, frameId: string) =>
        getStoryboardAssetContext(API_URL, scriptId, frameId),

    saveDirectorShootingPlanDraft: (
        scriptId: string,
        sourceRevision: number,
        expectedDraftRevision: number,
        plan: DirectorShootingPlan,
        allowStaleLineage?: boolean,
    ) => saveDirectorShootingPlanDraft(API_URL, scriptId, sourceRevision, expectedDraftRevision, plan, "", "", allowStaleLineage),

    confirmDirectorShootingPlan: (
        scriptId: string,
        expectedCurrentRevision: number,
        expectedDraftRevision: number,
        plan: DirectorShootingPlan,
        userTitle?: string,
        summary?: string,
        allowStaleLineage?: boolean,
    ) => confirmDirectorShootingPlan(
        API_URL, scriptId, expectedCurrentRevision, expectedDraftRevision, plan, userTitle, summary, allowStaleLineage,
    ),

    listDirectorShootingPlanRevisions: (scriptId: string) =>
        listDirectorShootingPlanRevisions(API_URL, scriptId),

    getDirectorShootingPlanRevision: (scriptId: string, revision: number) =>
        getDirectorShootingPlanRevision(API_URL, scriptId, revision),

    restoreDirectorShootingPlanRevision: (
        scriptId: string,
        revision: number,
        expectedDraftRevision: number,
    ) => restoreDirectorShootingPlanRevision(API_URL, scriptId, revision, expectedDraftRevision),

    getScriptFactLedgerDraft: async (scriptId: string): Promise<ScriptFactLedgerDraft> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/fact-ledger/draft`);
        return res.data;
    },

    saveScriptFactLedgerDraft: async (
        scriptId: string,
        sourceRevision: number,
        expectedDraftRevision: number,
        facts: ScriptFactLedgerEntry[],
    ) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/fact-ledger/draft`, {
            source_revision: sourceRevision,
            expected_draft_revision: expectedDraftRevision,
            facts,
        });
        return res.data;
    },

    confirmScriptFactLedger: async (
        scriptId: string,
        expectedRevision: number,
        expectedDraftRevision: number,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/fact-ledger/confirm`, {
            expected_revision: expectedRevision,
            expected_draft_revision: expectedDraftRevision,
        });
        return res.data;
    },

    listScriptFactLedgerRevisions: async (scriptId: string): Promise<ScriptFactLedgerSnapshot[]> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/fact-ledger/revisions`);
        return res.data;
    },

    getScriptFactLedger: async (
        scriptId: string,
        sourceRevision: number,
        ledgerRevision?: number,
        offset = 0,
        limit = 100,
    ): Promise<ScriptFactLedgerQueryResult> => {
        const res = await axios.get<ScriptFactLedgerQueryResult>(`${API_URL}/projects/${scriptId}/fact-ledger`, {
            params: {
                source_revision: sourceRevision,
                ledger_revision: ledgerRevision,
                offset,
                limit,
            },
        });
        return res.data;
    },

    getStylePresets: async () => {
        const res = await axios.get(`${API_URL}/art_direction/presets`);
        return res.data;
    },

    // NOTE: polishPrompt removed - use refineFramePrompt for storyboard prompts
    //
    // 后端契约（#117）：
    //   成功 → 200 + { prompt_cn, prompt_en }
    //   失败 → 502 + { detail: { reason, message_zh, message_en, prompt_cn?, prompt_en? } }
    //     reason ∈ is_configured_false | api_error | json_parse_error | missing_keys | model_contract_mismatch | model_echo
    //     model_echo 是 warning（带原文），其余是 hard error。
    //
    // prevCn（#119）：迭代时传入上一次 CN 实现双语锚点；首次留空。
    // Issue 13: image_urls + polish_model added.
    //   image_urls: I2V — pass active first frame URL (T2I selection or
    //     storyboard frame); R2V — pass reference image URLs. Empty/omit
    //     for T2I-only / no-frame shots ⇒ backend falls back to text-only.
    //   polishModel: explicit override; "" lets backend resolve from
    //     project/series PromptConfig.polish_model, then default.
    polishVideoPrompt: async (
        draftPrompt: string,
        feedback: string = "",
        scriptId: string = "",
        prevCn: string = "",
        imageUrls: string[] = [],
        polishModel: string = "",
        targetVideoModel: string = "",
        generateAudio?: boolean,
        targetDuration?: number,
        dialogue?: { speaker: string; line: string },
        optimizerProvider: OptimizerProvider = "local_llm",
        optimizationSkills: string[] = [],
        targetRatio: string = "16:9",
        frameId: string = "",
        shotOverrides?: { style: string; lighting: string },
        generationMode: "t2v" | "i2v" | "first_last_frame" | "r2v" = "i2v",
        review?: { messages: { system: string; user: string }; token: string },
    ) => {
        const payload = {
            draft_prompt: draftPrompt,
            feedback: feedback,
            script_id: scriptId,
            frame_id: frameId,
            shot_overrides: shotOverrides,
            prev_cn: prevCn,
            image_urls: imageUrls,
            polish_model: polishModel,
            target_video_model: targetVideoModel,
            generation_mode: generationMode,
            optimizer_provider: optimizerProvider,
            optimization_skills: optimizationSkills,
            target_ratio: targetRatio,
            generate_audio: generateAudio,
            target_duration: targetDuration,
            dialogue_speaker: dialogue?.speaker ?? "",
            dialogue_line: dialogue?.line ?? "",
            reviewed_messages: review?.messages,
            review_token: review?.token ?? "",
        };
        if (!review) {
            const res = await axios.post(`${API_URL}/video/polish_prompt/preview`, payload);
            return res.data;
        }
        if (!scriptId) {
            const res = await axios.post(`${API_URL}/video/polish_prompt`, payload);
            return res.data;
        }
        return submitPolishJob(scriptId, "video", payload);
    },
    polishR2VPrompt: async (
        draftPrompt: string,
        slots: { description: string; slot?: number; asset_id?: string; asset_type?: "character" | "scene" | "prop"; name?: string; variant_ids?: string[] }[],
        feedback: string = "",
        scriptId: string = "",
        prevCn: string = "",
        imageUrls: string[] = [],
        polishModel: string = "",
        targetVideoModel: string = "",
        generateAudio?: boolean,
        targetDuration?: number,
        dialogue?: { speaker: string; line: string },
        optimizerProvider: OptimizerProvider = "local_llm",
        optimizationSkills: string[] = [],
        targetRatio: string = "16:9",
        frameId: string = "",
        shotOverrides?: { style: string; lighting: string },
        review?: { messages: { system: string; user: string }; token: string },
        referenceLightingChoice?: "shot" | "reference",
        referenceVariantIds?: Record<string, string[]>,
    ) => {
        const payload = {
            draft_prompt: draftPrompt,
            slots: slots,
            feedback: feedback,
            script_id: scriptId,
            frame_id: frameId,
            shot_overrides: shotOverrides,
            prev_cn: prevCn,
            image_urls: imageUrls,
            reference_variant_ids: referenceVariantIds,
            reference_lighting_choice: referenceLightingChoice,
            polish_model: polishModel,
            target_video_model: targetVideoModel,
            optimizer_provider: optimizerProvider,
            optimization_skills: optimizationSkills,
            target_ratio: targetRatio,
            generate_audio: generateAudio,
            target_duration: targetDuration,
            dialogue_speaker: dialogue?.speaker ?? "",
            dialogue_line: dialogue?.line ?? "",
            reviewed_messages: review?.messages,
            review_token: review?.token ?? "",
        };
        if (!review) {
            const res = await axios.post(`${API_URL}/video/polish_r2v_prompt/preview`, payload);
            return res.data;
        }
        if (!scriptId) {
            const res = await axios.post(`${API_URL}/video/polish_r2v_prompt`, payload);
            return res.data;
        }
        return submitPolishJob(scriptId, "r2v", payload);
    },
    updateAssetDescription: async (scriptId: string, assetId: string, assetType: string, description: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/update_description`, {
            asset_id: assetId,
            asset_type: assetType,
            description: description
        });
        return res.data;
    },

    updateAssetAttributes: async (scriptId: string, assetId: string, assetType: string, attributes: any) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/update_attributes`, {
            asset_id: assetId,
            asset_type: assetType,
            attributes: attributes
        });
        return res.data;
    },

    saveSceneDesign: async (scriptId: string, assetId: string, design: unknown): Promise<{
        project_id: string; asset_id: string; asset_revision: number; source: "episode" | "series" | "global";
        asset_design: Record<string, unknown>;
    }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/update_attributes`, {
            asset_id: assetId, asset_type: "scene",
            attributes: { asset_design: design }, response_mode: "scene_design",
        });
        return res.data;
    },

    saveCharacterDesign: async (scriptId: string, assetId: string, design: unknown): Promise<{
        project_id: string; asset_id: string; asset_revision: number; character_design: Record<string, unknown>;
    }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/assets/update_attributes`, {
            asset_id: assetId, asset_type: "character",
            attributes: { character_design: design }, response_mode: "design",
        });
        return res.data;
    },

    updateSeriesAssetAttributes: async (seriesId: string, assetId: string, assetType: string, attributes: Record<string, unknown>) => {
        const res = await axios.post(`${API_URL}/series/${seriesId}/assets/update_attributes`, {
            asset_id: assetId,
            asset_type: assetType,
            attributes,
        });
        return res.data;
    },

    toggleFrameLock: async (scriptId: string, frameId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/toggle_lock`, {
            frame_id: frameId
        });
        return res.data;
    },

    updateFrame: async (scriptId: string, frameId: string, data: {
        spatial_constraints?: import('./assetSpatialConstraints').ShotSpatialConstraints;
        image_prompt?: string;
        action_description?: string;
        workbench_prompt_is_optimized?: boolean;
        dialogue?: string;
        camera_angle?: string;
        scene_id?: string;
        character_ids?: string[];
        crowd_instances?: import("@/store/projectStore").ExtraShotInstance[];
        duration?: number;
        shot_size?: string;
        camera_movement_description?: string;
        transition_hint?: string;
        style_prompt_override?: string;
        lighting_override?: string;
        negative_prompt_override?: string;
        move_ref?: string;
        move_variant?: string;
        performance_moves?: Array<{ character_id: string; move_ref: string; move_variant?: string | null }>;
        reference_package?: {
            revision?: number;
            first_frame_url?: string | null;
            first_frame_media_id?: string | null;
            last_frame_url?: string | null;
            last_frame_media_id?: string | null;
            references?: Array<{
                id?: string;
                kind: "scene" | "effect" | "upload" | "reference_video";
                url: string;
                media_id?: string | null;
                label?: string | null;
                source_asset_id?: string | null;
                source_variant_id?: string | null;
            }>;
            confirmed?: boolean;
        };
    }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/update`, {
            frame_id: frameId,
            ...data
        });
        return res.data;
    },

    updateProjectStyle: async (scriptId: string, stylePreset: string, stylePrompt?: string) => {
        const res = await axios.patch(`${API_URL}/projects/${scriptId}/style`, {
            style_preset: stylePreset,
            style_prompt: stylePrompt
        });
        return res.data;
    },

    renderFrame: async (
        scriptId: string,
        frameId: string,
        compositionData: any,
        prompt: string,
        batchSize: number = 1,
        negativePrompt?: string,
        promptIsComplete: boolean = false,
        contextToken?: string,
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/render`, {
            frame_id: frameId,
            composition_data: compositionData,
            prompt: prompt,
            negative_prompt: negativePrompt,
            batch_size: batchSize,
            prompt_is_complete: promptIsComplete,
            context_token: contextToken,
        });
        return res.data;
    },

    renderFrameCandidate: async (
        scriptId: string, frameId: string, prompt: string, negativePrompt: string | undefined, contextToken: string,
    ): Promise<{ image_url: string }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/render-candidate`, {
            frame_id: frameId,
            prompt,
            negative_prompt: negativePrompt,
            context_token: contextToken,
        });
        return res.data;
    },

    previewFrameCandidate: async (
        scriptId: string, frameId: string, prompt: string, negativePrompt?: string, slot: "first" | "last" = "first",
    ): Promise<{ prompt: string; negative_prompt: string; model: string; aspect_ratio: string; size: string; character_ids: string[]; scene_id: string | null; reference_asset_labels: string[]; source_label?: string | null; polish_review?: string | null; context_token: string }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/render-candidate-preview`, {
            frame_id: frameId, prompt, negative_prompt: negativePrompt, slot,
        });
        return res.data;
    },

    previewFrameRender: async (scriptId: string, frameId: string, prompt: string): Promise<{ prompt: string; contextToken: string; sourceLabel?: string; omittedPlanLighting?: string; polishReview?: string }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/render-preview`, {
            frame_id: frameId,
            prompt,
        });
        return { prompt: res.data.prompt, contextToken: res.data.context_token,
            sourceLabel: res.data.source_label || undefined,
            omittedPlanLighting: res.data.omitted_plan_lighting || undefined,
            polishReview: res.data.polish_review || undefined };
    },

    submitFrameRender: async (
        scriptId: string, frameId: string, compositionData: any,
        prompt: string, batchSize: number, negativePrompt: string | undefined,
        requestId: string, promptIsComplete: boolean = false, contextToken?: string,
    ): Promise<{ job_id: string; status: string; error?: string }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/render-jobs`, {
            frame_id: frameId,
            composition_data: compositionData,
            prompt,
            negative_prompt: negativePrompt,
            batch_size: batchSize,
            request_id: requestId,
            prompt_is_complete: promptIsComplete,
            context_token: contextToken,
        }, { timeout: 15000 });
        return res.data;
    },

    getFrameRenderJob: async (scriptId: string, jobId: string): Promise<{ status: string; error?: string }> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/storyboard/render-jobs/${jobId}`, { timeout: 15000 });
        return res.data;
    },

    // === STORYBOARD DRAMATIZATION v2 ===

    /**
     * Analyzes script text and generates storyboard frames using AI.
     * Replaces existing frames with newly generated ones.
     */
    analyzeToStoryboard: async (scriptId: string, text: string) => {
        return analyzeAndApplyStoryboard(API_URL, scriptId, text);
    },

    analyzeStoryboardPreview: async (scriptId: string, text: string,
                                     onProgress?: (completed: number, total: number) => void,
                                     options?: StoryboardGenerationOptions) =>
        analyzeStoryboardPreview(API_URL, scriptId, text, onProgress, options),

    refineStoryboardPreview: async (
        scriptId: string,
        text: string,
        draft: StoryboardDraftFrame[],
        instructions: string[],
        lineage: StoryboardAnalysisLineage,
    ) => refineStoryboardPreview(API_URL, scriptId, text, draft, instructions, lineage),

    applyStoryboardDraft: async (
        scriptId: string,
        text: string,
        draft: StoryboardDraftFrame[],
        lineage: StoryboardAnalysisLineage,
    ) => {
        return applyStoryboardDraftRequest(API_URL, scriptId, text, draft, lineage);
    },

    /**
     * Refines a raw prompt into bilingual (CN/EN) prompts using AI.
     * Returns an unapplied candidate; use applyFrameImagePolish after review.
     */
    previewFramePolish: async (scriptId: string, frameId: string, rawPrompt: string, assets: any[] = [], feedback: string = "") => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/refine-preview`, {
            frame_id: frameId, raw_prompt: rawPrompt, assets, feedback,
        });
        return res.data as { message: string; context_token: string };
    },
    refineFramePrompt: async (scriptId: string, frameId: string, rawPrompt: string, assets: any[] = [], feedback: string = "", reviewedMessage: string, contextToken: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/storyboard/refine_prompt`, {
            frame_id: frameId,
            raw_prompt: rawPrompt,
            assets: assets,
            feedback: feedback,
            reviewed_message: reviewedMessage,
            context_token: contextToken,
        });
        return res.data;
    },

    applyFrameImagePolish: async (scriptId: string, frameId: string, candidateId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/image-polish/apply`, {
            candidate_id: candidateId,
        });
        return res.data;
    },

    discardFrameImagePolish: async (scriptId: string, frameId: string, candidateId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/image-polish/discard`, {
            candidate_id: candidateId,
        });
        return res.data;
    },

    generateStoryboard: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/generate_storyboard`);
        return res.data;
    },

    getVoices: async (): Promise<VoiceMeta[]> => {
        const response = await authenticatedFetch(`${API_URL}/voices`);
        if (!response.ok) {
            const error = await response.json().catch(() => null);
            throw new Error(typeof error?.detail === "string" ? error.detail : `音色加载失败（HTTP ${response.status}）`);
        }
        return response.json();
    },

    /**
     * PR-3g #3 · Voice picker modal inline ▶ preview.
     * Backend caches by md5(voice_id|text|speed|pitch|volume|instructions);
     * first call generates, subsequent calls return cached URL instantly.
     * Returns relative URL under /files (e.g. "cache/voice_preview/abc.mp3").
     */
    previewVoice: async (params: {
        voice_id: string;
        text: string;
        speed?: number;
        pitch?: number;
        volume?: number;
        instructions?: string;
    }): Promise<{ url: string; cached: boolean }> => {
        const response = await authenticatedFetch(`${API_URL}/voice/preview`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                voice_id: params.voice_id,
                text: params.text,
                speed: params.speed ?? 1.0,
                pitch: params.pitch ?? 1.0,
                volume: params.volume ?? 50,
                instructions: params.instructions ?? null,
            }),
        });
        if (!response.ok) {
            const detail = await response.text();
            throw new Error(`Voice preview failed: ${response.status} ${detail}`);
        }
        return response.json();
    },

    /**
     * PR-3h · Clone a voice from a reference audio URL.
     * Frontend flow:
     *   1. Upload audio file via /upload → receive URL
     *   2. Call cloneVoice({series_id, audio_url, label}) → CustomVoice
     *   3. Picker modal 我的复刻 tab refreshes via listCustomVoices()
     * Audio requirements: ≤10MB, MP3/WAV/M4A, ≥16kHz, 10-20s recommended.
     */
    cloneVoice: async (params: {
        series_id: string;
        audio_url: string;
        label: string;
        target_model?: string;
    }): Promise<CustomVoice> => {
        const response = await authenticatedFetch(`${API_URL}/voice/clone`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                series_id: params.series_id,
                audio_url: params.audio_url,
                label: params.label,
                target_model: params.target_model ?? "cosyvoice-v3.5-plus",
            }),
        });
        if (!response.ok) {
            const detail = await response.text();
            throw new Error(`Voice clone failed: ${response.status} ${detail}`);
        }
        return response.json();
    },

    /** PR-3h · List custom voices (clones + designs) on a series. */
    listCustomVoices: async (seriesId: string): Promise<CustomVoice[]> => {
        const response = await authenticatedFetch(`${API_URL}/series/${seriesId}/custom_voices`);
        if (!response.ok) throw new Error("Failed to list custom voices");
        return response.json();
    },

    /** PR-3h · Remove a custom voice. Does NOT delete on dashscope side. */
    deleteCustomVoice: async (seriesId: string, voiceId: string): Promise<{ removed: boolean }> => {
        const response = await authenticatedFetch(`${API_URL}/series/${seriesId}/custom_voices/${voiceId}`, {
            method: "DELETE",
        });
        if (!response.ok) throw new Error("Failed to delete custom voice");
        return response.json();
    },

    /**
     * PR-3i · Voice design — mint a new voice from a text prompt + return preview.
     * Iterative: re-call with tweaked voice_prompt; only persist via designVoiceAccept.
     */
    designVoicePreview: async (params: {
        voice_prompt: string;
        preview_text?: string;
        target_model?: string;
    }): Promise<{ voice_id: string; preview_url: string; target_model: string }> => {
        const response = await authenticatedFetch(`${API_URL}/voice/design/preview`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                voice_prompt: params.voice_prompt,
                preview_text: params.preview_text ?? "你好，这是一段音色测试。请仔细听一听是否符合预期。",
                target_model: params.target_model ?? "cosyvoice-v3.5-plus",
            }),
        });
        if (!response.ok) {
            const detail = await response.text();
            throw new Error(`Voice design preview failed: ${response.status} ${detail}`);
        }
        return response.json();
    },

    /** PR-3i · Commit a previewed design voice to series.custom_voices[]. */
    designVoiceAccept: async (params: {
        series_id: string;
        voice_id: string;
        voice_prompt: string;
        label: string;
        target_model?: string;
    }): Promise<CustomVoice> => {
        const response = await authenticatedFetch(`${API_URL}/voice/design/accept`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                series_id: params.series_id,
                voice_id: params.voice_id,
                voice_prompt: params.voice_prompt,
                label: params.label,
                target_model: params.target_model ?? "cosyvoice-v3.5-plus",
            }),
        });
        if (!response.ok) {
            const detail = await response.text();
            throw new Error(`Voice design accept failed: ${response.status} ${detail}`);
        }
        return response.json();
    },

    /** PR-3i · LLM helper — translate character.description → CosyVoice voice_prompt. */
    translateVoicePrompt: async (description: string): Promise<{ voice_prompt: string }> => {
        const response = await authenticatedFetch(`${API_URL}/voice/design/translate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ description }),
        });
        if (!response.ok) {
            const detail = await response.text();
            throw new Error(`Voice prompt translate failed: ${response.status} ${detail}`);
        }
        return response.json();
    },

    bindVoice: async (scriptId: string, charId: string, voiceId: string, voiceName: string) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/characters/${charId}/voice`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ voice_id: voiceId, voice_name: voiceName }),
        });
        if (!response.ok) throw new Error("Failed to bind voice");
        return response.json();
    },

    generateAudio: async (scriptId: string) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/generate_audio`, {
            method: "POST",
        });
        if (!response.ok) throw new Error("Failed to generate audio");
        return response.json();
    },

    generateLineAudio: async (
        scriptId: string,
        frameId: string,
        speed: number,
        pitch: number,
        volume: number = 50,
        instructions?: string,
    ) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/frames/${frameId}/audio`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ speed, pitch, volume, instructions: instructions || null }),
        });
        if (!response.ok) throw new Error("Failed to generate line audio");
        return response.json();
    },

    /** PR-3j · Generate dialogue audio for every frame with dialogue.
     *  Skips frames whose snapshot hash still matches. */
    generateDialogueAudioBatch: async (scriptId: string): Promise<{ _batch_stats: { generated: number; skipped: number; failed: number; no_voice: number } }> => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/dialogue_audio/batch`, {
            method: "POST",
        });
        if (!response.ok) throw new Error("Failed to generate dialogue audio batch");
        return response.json();
    },

    previewDub: async (scriptId: string, frameId: string, videoTaskId: string, offsetMs: number = 0) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/dub/preview`, {
            video_task_id: videoTaskId,
            offset_ms: offsetMs,
        }, { timeout: 120000 });
        return res.data;
    },

    applyDub: async (scriptId: string, frameId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/dub/apply`);
        return res.data;
    },

    revertDub: async (scriptId: string, frameId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/frames/${frameId}/dub`);
        return res.data;
    },

    /** Schema v2 · Refine a single frame (Phase 2 rich fields). */
    refineSingleFrame: async (scriptId: string, frameId: string) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/frames/${frameId}/refine`, {
            method: "POST",
        });
        if (!response.ok) throw new Error("Failed to refine frame");
        return response.json();
    },

    initializeSingleFrame: async (scriptId: string, frameId: string) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/frames/${frameId}/initialize`, {
            method: "POST",
        });
        if (!response.ok) throw new Error(`Shot initialization failed (${response.status})`);
        return response.json();
    },

    applyRichRefinement: async (scriptId: string, frameId: string, candidateId: string, selectedFields: string[]) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/frames/${frameId}/rich-refinement/apply`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ candidate_id: candidateId, selected_fields: selectedFields }),
        });
        if (!response.ok) throw new Error(`Rich refinement apply failed (${response.status})`);
        return response.json();
    },

    discardRichRefinement: async (scriptId: string, frameId: string, candidateId: string) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/frames/${frameId}/rich-refinement/discard`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ candidate_id: candidateId }),
        });
        if (!response.ok) throw new Error(`Rich refinement discard failed (${response.status})`);
        return response.json();
    },

    previewMicroExpression: async (scriptId: string, frameId: string, emotionIntent: string, visibility: string) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/micro-expression/preview`, {
            frame_id: frameId, emotion_intent: emotionIntent, visibility,
        });
        return response.data as { messages: { system: string; user: string }; review_token: string; input: Record<string, unknown> };
    },

    generateMicroExpression: async (scriptId: string, frameId: string, emotionIntent: string, visibility: string,
                                    review: { messages: { system: string; user: string }; review_token: string }) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/micro-expression/generate`, {
            frame_id: frameId, emotion_intent: emotionIntent, visibility,
            reviewed_messages: review.messages, review_token: review.review_token,
        });
        return response.data as { id: string; items: Array<{ character_id: string; emotion_intent: string; timing: Array<{ phase: string; visible_change: string; relative_start: number; relative_end: number }>; uncertainties?: string[]; facial_channels?: Record<string, string> }> };
    },

    applyMicroExpression: async (scriptId: string, frameId: string, candidateId: string, characterIds: string[]) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/micro-expression/apply`, {
            candidate_id: candidateId, character_ids: characterIds,
        });
        return response.data;
    },

    previewCameraMovement: async (scriptId: string, frameId: string) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/camera-movement/preview`, { frame_id: frameId });
        return response.data as { messages: { system: string; user: string }; review_token: string };
    },

    generateCameraMovement: async (scriptId: string, frameId: string,
        review: { messages: { system: string; user: string }; review_token: string }) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/camera-movement/generate`, {
            frame_id: frameId, reviewed_messages: review.messages, review_token: review.review_token,
        });
        return response.data as {
            id: string;
            camera_movement_structured: { primary: string; secondary?: string | null; speed: string; description?: string | null };
            rationale: string; source_refs: string[]; uncertainties: string[];
        };
    },

    applyCameraMovement: async (scriptId: string, frameId: string, candidateId: string) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/camera-movement/apply`, { candidate_id: candidateId });
        return response.data;
    },

    previewShotFields: async (scriptId: string, frameId: string) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/shot-fields/preview`, { frame_id: frameId });
        return response.data as { messages: { system: string; user: string }; review_token: string; input: Record<string, unknown> };
    },

    generateShotFields: async (scriptId: string, frameId: string,
        review: { messages: { system: string; user: string }; review_token: string }) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/shot-fields/generate`, {
            frame_id: frameId, reviewed_messages: review.messages, review_token: review.review_token,
        });
        return response.data as { id: string; fields: Record<string, unknown>; rationale: Record<string, string>;
            source_refs: Record<string, string[]>; uncertainties: string[] };
    },

    applyShotFields: async (scriptId: string, frameId: string, candidateId: string, selectedFields: string[]) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/shot-fields/apply`, {
            candidate_id: candidateId, selected_fields: selectedFields,
        });
        return response.data;
    },

    previewStaticFraming: async (scriptId: string, frameId: string) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/static-framing/preview`, { frame_id: frameId });
        return response.data as { messages: { system: string; user: string }; review_token: string };
    },

    generateStaticFraming: async (scriptId: string, frameId: string,
        review: { messages: { system: string; user: string }; review_token: string }) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/static-framing/generate`, {
            frame_id: frameId, reviewed_messages: review.messages, review_token: review.review_token,
        });
        return response.data as {
            id: string; fields: Record<string, string>; current_fields: Record<string, string | null>;
            rationale: Record<string, string>; source_refs: Record<string, string[]>; uncertainties: string[];
        };
    },

    applyStaticFraming: async (scriptId: string, frameId: string, candidateId: string, selectedFields: string[]) => {
        const response = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/static-framing/apply`, {
            candidate_id: candidateId, selected_fields: selectedFields,
        });
        return response.data;
    },

    refineBatchFrames: async (scriptId: string, onEvent: (event: RefineSSEEvent) => void) => {
        await runStoryboardBatch(scriptId, "refine_batch", onEvent);
    },

    initializeBatchFrames: (scriptId: string, onEvent: (event: RefineSSEEvent) => void) =>
        runStoryboardBatch(scriptId, "initialize", onEvent),

    /** PR-3k · BGM preset catalog for Assembly Mix phase. */
    listBgmPresets: async (): Promise<BgmPreset[]> => {
        const response = await authenticatedFetch(`${API_URL}/bgm/presets`);
        if (!response.ok) throw new Error("Failed to list bgm presets");
        return response.json();
    },

    /** PR-3k · Update audio mix (BGM url + per-track volumes). */
    updateAudioMix: async (scriptId: string, payload: {
        bgm_url?: string | null;
        dialogue_volume?: number;
        bgm_volume?: number;
        sfx_volume?: number;
    }) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/audio_mix`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        if (!response.ok) throw new Error("Failed to update audio mix");
        return response.json();
    },

    updateVoiceParams: async (scriptId: string, charId: string, speed: number, pitch: number, volume: number) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/characters/${charId}/voice_params`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ speed, pitch, volume }),
        });
        if (!response.ok) throw new Error("Failed to update voice params");
        return response.json();
    },

    exportProject: async (scriptId: string, options: any) => {
        const response = await authenticatedFetch(`${API_URL}/projects/${scriptId}/export`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(options),
        });
        if (!response.ok) throw new Error("Failed to export project");
        return response.json();
    },

    generateVideo: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/generate_video`);
        return res.data;
    },

    getEnvConfig: async (): Promise<EnvConfigPayload> => {
        const res = await axios.get<EnvConfigPayload>(`${API_URL}/config/env`);
        return res.data;
    },

    getPolishOptimizers: async (): Promise<{
        catalog_name: string;
        default_provider: OptimizerProvider;
        providers: { id: OptimizerProvider; label: string }[];
    }> => (await axios.get(`${API_URL}/video/polish_prompt/optimizers`)).data,

    getUserConfig: async (): Promise<UserConfigPayload> => {
        const res = await axios.get<UserConfigPayload>(`${API_URL}/user/config`);
        return res.data;
    },

    saveUserConfig: async (config: UserConfigPayload) => {
        const res = await axios.put<UserConfigPayload>(`${API_URL}/user/config`, config);
        return res.data;
    },

    triggerMulerunLogin: async () => {
        const res = await axios.post(`${API_URL}/config/mulerun-login`);
        return res.data;
    },

    extractLastFrame: async (scriptId: string, frameId: string, videoTaskId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/${frameId}/extract_last_frame`, {
            video_task_id: videoTaskId,
        });
        return res.data;
    },

    uploadFrameImage: async (scriptId: string, frameId: string, file: File) => {
        const formData = new FormData();
        formData.append("file", file);
        const response = await authenticatedFetch(
            `${API_URL}/projects/${scriptId}/frames/${frameId}/upload_image`,
            { method: "POST", body: formData }
        );
        if (!response.ok) {
            const errorData = await response.json();
            throw new Error(errorData.detail || "Failed to upload frame image");
        }
        return response.json();
    },

    // ============================================
    // Series APIs
    // ============================================

    // Series CRUD
    createSeriesV2: async (
        title: string,
        opts: { description?: string; workflow_mode?: string; content_mode?: "scripted" | "freeform"; default_generation_mode?: "r2v" | "i2v" } = {},
    ) => {
        const response = await axios.post(`${API_URL}/series`, {
            title,
            description: opts.description ?? "",
            workflow_mode: opts.workflow_mode ?? "r2v",
            content_mode: opts.content_mode ?? "scripted",
            default_generation_mode: opts.default_generation_mode ?? "r2v",
        });
        return response.data;
    },

    createSeries: async (title: string, description?: string, workflowMode?: string) => {
        const response = await axios.post(`${API_URL}/series`, { title, description, workflow_mode: workflowMode || "r2v" });
        return response.data;
    },
    listSeries: async () => {
        const response = await axios.get(`${API_URL}/series`);
        return response.data;
    },
    /** Core 全局/共享资产池（跨系列/项目聚合）。后端：GET /library/assets → {characters, scenes, props}。 */
    listLibraryAssets: async () => {
        const res = await axios.get(`${API_URL}/library/assets`);
        return res.data;
    },
    importLibraryAssetToSeries: async (seriesId: string, assetType: "character" | "scene" | "prop", libraryAssetId: string) => {
        const res = await axios.post(`${API_URL}/series/${seriesId}/assets/import-from-library`, {
            asset_type: assetType, library_asset_id: libraryAssetId,
        });
        return res.data;
    },
    /** 新建一条全局/共享资产。后端：POST /library/assets。
     *  assetType 为单数（"character"|"scene"|"prop"）。data 可含 name/description/persona/image_url/voice_id。 */
    createLibraryAsset: async (
        assetType: string,
        data: { name: string; description?: string; persona?: string; image_url?: string; image_origin?: "upload" | "workbench"; source_generation_id?: string; source_output_id?: string; voice_id?: string; initial_variants?: Array<{ image_url: string; image_origin?: "upload" | "workbench"; upload_type?: string; reference_view_role?: string; reference_distance?: string }> },
    ) => {
        const res = await axios.post(`${API_URL}/library/assets`, { asset_type: assetType, ...data });
        return res.data;
    },
    /** 上传一张本地图片到全局资产库，返回可被前端加载的 image_url。
     *  后端契约：POST /library/assets/upload，multipart 字段名 "file" → { image_url }。
     *  调用方拿到 image_url 后传给 createLibraryAsset。 */
    uploadLibraryImage: async (file: File): Promise<{ image_url: string }> => {
        const formData = new FormData();
        formData.append("file", file);
        const res = await axios.post<{ image_url: string }>(`${API_URL}/library/assets/upload`, formData, {
            headers: { "Content-Type": "multipart/form-data" },
        });
        return res.data;
    },
    /** 补丁更新全局资产（仅发送的字段生效，PATCH 语义）。后端：PUT /library/assets/{type}/{id}。assetType 单数。 */
    updateLibraryAsset: async (
        assetType: string,
        assetId: string,
        patch: {
            name?: string;
            description?: string;
            persona?: string;
            image_url?: string;
            voice_id?: string;
            starred?: boolean;
            locked?: boolean;
            visual_weight?: number;
        },
    ) => {
        const res = await axios.put(`${API_URL}/library/assets/${assetType}/${assetId}`, patch);
        return res.data;
    },
    deleteLibraryAsset: async (assetType: string, assetId: string) => {
        const res = await axios.delete(`${API_URL}/library/assets/${assetType}/${assetId}`);
        return res.data;
    },
    /** 把项目/系列来源资产 deep-copy 提升进全局共享池。后端：POST /library/assets/promote。
     *  sourceKind: "project"|"series"；assetType 单数。 */
    promoteAssetToLibrary: async (
        sourceKind: "project" | "series",
        sourceId: string,
        assetType: string,
        assetId: string,
    ) => {
        const res = await axios.post(`${API_URL}/library/assets/promote`, {
            source_kind: sourceKind,
            source_id: sourceId,
            asset_type: assetType,
            asset_id: assetId,
        });
        return res.data;
    },
    getSeries: async (seriesId: string) => {
        const identity = getApiKeyIdentity() || (typeof window !== "undefined"
            ? window.localStorage.getItem("lumenx-access-token") || "browser" : "server");
        const key = JSON.stringify([identity, seriesId]);
        let pending = pendingSeriesReads.get(key);
        if (!pending) {
            pending = axios.get(`${API_URL}/series/${seriesId}`).then(response => response.data)
                .finally(() => { if (pendingSeriesReads.get(key) === pending) pendingSeriesReads.delete(key); });
            pendingSeriesReads.set(key, pending);
        }
        return pending;
    },
    updateSeries: async (
        seriesId: string,
        data: { title?: string; description?: string; art_direction?: any; extra_roster?: import("@/store/projectStore").ExtraRosterEntry[] },
    ) => {
        const response = await axios.put(`${API_URL}/series/${seriesId}`, data);
        return response.data;
    },
    createSeriesCharacter: async (seriesId: string, data: {
        name: string;
        description?: string;
        persona?: string;
    }) => {
        const response = await axios.post(`${API_URL}/series/${seriesId}/characters`, data);
        return response.data;
    },
    generateSeriesCharacter: async (seriesId: string, data: Record<string, unknown>) => {
        const response = await axios.post(`${API_URL}/series/${seriesId}/assets/generate`, data);
        return response.data;
    },
    generateExtraRosterProposals: async (seriesId: string, brief: string, count = 6) => {
        const response = await axios.post(API_URL + "/series/" + seriesId + "/extra-roster/proposals", { brief, count });
        return response.data as { proposals: import("@/store/projectStore").ExtraRosterEntry[] };
    },

    /** R2V v2 Phase 3 — fetch previous episode raw snippet + AI summary cache state.
     *  P2-a extended response with last_frames for Storyboard cross-step rail. */
    getPreviousEpisodeSummary: async (scriptId: string): Promise<{
        has_previous: boolean;
        previous_episode_id: string | null;
        previous_episode_title: string | null;
        raw_snippet: string;
        ai_summary: string | null;
        ai_summary_stale: boolean;
        last_frames?: Array<{
            id: string;
            action_description: string;
            thumbnail_url: string | null;
            video_url: string | null;
        }>;
    }> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/previous_episode`);
        return res.data;
    },

    /** On-demand generate AI summary of previous episode (user-triggered). */
    generatePreviousEpisodeSummary: async (scriptId: string): Promise<{
        ai_summary: string;
        ai_summary_stale: boolean;
        previous_episode_id: string;
        previous_episode_title: string;
    }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/previous_episode/summary`);
        return res.data;
    },

    /** R2V v2 Phase 4 — fetch reconcile suggestions for this episode's
     *  extracted entities vs the parent series's shared library. */
    getReconcileSuggestions: async (scriptId: string): Promise<{
        characters: ReconcileSuggestion[];
        crowd_groups: ReconcileSuggestion[];
        scenes: ReconcileSuggestion[];
        props: ReconcileSuggestion[];
    }> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/reconcile/suggestions`);
        return res.data;
    },

    /** Apply user-confirmed reconcile decisions. */
    applyReconcile: async (
        scriptId: string,
        decisions: {
            characters?: ReconcileAction[];
            crowd_groups?: ReconcileAction[];
            scenes?: ReconcileAction[];
            props?: ReconcileAction[];
        },
    ) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/reconcile/apply`, decisions);
        return res.data;
    },

    /** R2V v2 Phase 5 — series-scope quick-create CRUD for Cast modal. */
    createSeriesAsset: async (
        seriesId: string,
        kind: "characters" | "scenes" | "props",
        data: { name: string; description?: string; persona?: string; image_url?: string; voice_id?: string },
    ) => {
        const res = await axios.post(`${API_URL}/series/${seriesId}/${kind}`, data);
        return res.data;
    },

    /** R2V v2 Phase 2 — clear project-level art_direction (return to series inherit). */
    clearProjectArtDirection: async (scriptId: string) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/art_direction/clear`);
        return res.data;
    },

    /** R2V v2 P2-b — next-episode hook prediction state. */
    getNextEpisodeHook: async (scriptId: string): Promise<{
        has_text: boolean;
        hook: string | null;
        stale: boolean;
    }> => {
        const res = await axios.get(`${API_URL}/projects/${scriptId}/next_hook`);
        return res.data;
    },

    /** Generate hook prediction (user-triggered). */
    generateNextEpisodeHook: async (scriptId: string): Promise<{
        hook: string;
        stale: boolean;
    }> => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/next_hook`);
        return res.data;
    },

    /** Manually edit / clear hook cache. */
    updateNextEpisodeHook: async (scriptId: string, hook: string | null) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/next_hook`, { hook });
        return res.data;
    },

    /** R2V v2 P1-c — cross-episode character appearances (for @ helper). */
    getCharacterAppearances: async (seriesId: string, characterId: string): Promise<{
        character: { id: string; name: string; persona: string; description: string };
        appearances: Array<{ episode_id: string; episode_number: number | null; episode_title: string; frame_count: number }>;
        total_frames: number;
    }> => {
        const res = await axios.get(`${API_URL}/series/${seriesId}/characters/${characterId}/appearances`);
        return res.data;
    },

    /** R2V v2 P1-b — manually edit / clear last_episode_summary cache. */
    updateLastEpisodeSummary: async (scriptId: string, aiSummary: string | null) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/last_episode_summary`, {
            ai_summary: aiSummary,
        });
        return res.data;
    },
    deleteSeries: async (seriesId: string) => {
        const response = await axios.delete(`${API_URL}/series/${seriesId}`);
        return response.data;
    },

    // Series Episodes
    getSeriesEpisodes: async (seriesId: string) => {
        const response = await axios.get(`${API_URL}/series/${seriesId}/episodes`);
        return response.data.map((episode: any) => ({
            ...episode,
            originalText: episode.original_text,
        }));
    },
    addEpisodeToSeries: async (seriesId: string, scriptId: string, episodeNumber?: number) => {
        const response = await axios.post(`${API_URL}/series/${seriesId}/episodes`, { script_id: scriptId, episode_number: episodeNumber });
        return response.data;
    },
    removeEpisodeFromSeries: async (seriesId: string, scriptId: string) => {
        const response = await axios.delete(`${API_URL}/series/${seriesId}/episodes/${scriptId}`);
        return response.data;
    },

    // Series Assets
    getSeriesAssets: async (seriesId: string) => {
        const response = await axios.get(`${API_URL}/series/${seriesId}/assets`);
        return response.data;
    },
    deleteSeriesAsset: async (seriesId: string, assetType: "character" | "scene" | "prop", assetId: string, force = false) => {
        const response = await axios.delete(`${API_URL}/series/${seriesId}/assets/${assetType}/${assetId}`, { params: { force } });
        return response.data;
    },
    importSeriesAssets: async (seriesId: string, sourceSeriesId: string, assetIds: string[]) => {
        const response = await axios.post(`${API_URL}/series/${seriesId}/assets/import`, { source_series_id: sourceSeriesId, asset_ids: assetIds });
        return response.data;
    },

    // Series Prompt Config
    getSeriesPromptConfig: async (seriesId: string) => {
        const response = await axios.get(`${API_URL}/series/${seriesId}/prompt_config`);
        return response.data;
    },
    updateSeriesPromptConfig: async (seriesId: string, config: { storyboard_polish?: string; video_polish?: string; r2v_polish?: string; storyboard_extraction?: string }) => {
        const response = await axios.put(`${API_URL}/series/${seriesId}/prompt_config`, config);
        return response.data;
    },
    getSeriesModelSettings: async (seriesId: string) => {
        const response = await axios.get(`${API_URL}/series/${seriesId}/model_settings`);
        return response.data;
    },
    updateSeriesModelSettings: async (seriesId: string, settings: {
        t2i_model?: string;
        i2i_model?: string;
        image_model?: string;
        i2v_model?: string;
        character_aspect_ratio?: string;
        scene_aspect_ratio?: string;
        prop_aspect_ratio?: string;
        storyboard_aspect_ratio?: string;
    }) => {
        const response = await axios.put(`${API_URL}/series/${seriesId}/model_settings`, settings);
        return response.data;
    },

    // Helper: create a project and add it as an episode to a series
    createEpisodeForSeries: async (seriesId: string, title: string, episodeNumber: number, workflowMode: string = "r2v") => {
        const project = await api.createProject(title, "", true, workflowMode);
        await api.addEpisodeToSeries(seriesId, project.id, episodeNumber);
        const refreshed = await api.getProject(project.id);
        return refreshed;
    },

    // File Import
    importFilePreview: async (file: File, suggestedEpisodes: number = 3): Promise<SeriesImportPreview> => {
        return runImportPreview<SeriesImportPreview>(API_URL, file, suggestedEpisodes);
    },
    importFileConfirm: async (data: { title: string; description?: string; import_id?: string; text?: string; episodes: any[]; assignments?: import("./seriesImportAnalysis").SeriesImportPreview["assignments"]; source_script_document_id?: string }) => {
        const response = await axios.post(`${API_URL}/series/import/confirm`, data);
        return response.data;
    },
};

// ============================================
// CRUD APIs for Assets and Frames
// ============================================

export const crudApi = {
    // Character CRUD
    createCharacter: async (scriptId: string, data: {
        name: string;
        description?: string;
        age?: string;
        gender?: string;
        clothing?: string;
    }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/characters`, data);
        return res.data;
    },

    deleteCharacter: async (scriptId: string, characterId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/characters/${characterId}`);
        return res.data;
    },

    // Scene CRUD
    createScene: async (scriptId: string, data: {
        name: string;
        description?: string;
        time_of_day?: string;
        lighting_mood?: string;
    }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/scenes`, data);
        return res.data;
    },

    deleteScene: async (scriptId: string, sceneId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/scenes/${sceneId}`);
        return res.data;
    },

    // Prop CRUD
    createProp: async (scriptId: string, data: {
        name: string;
        description?: string;
    }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/props`, data);
        return res.data;
    },

    deleteProp: async (scriptId: string, propId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/props/${propId}`);
        return res.data;
    },

    // Frame CRUD
    createFrame: async (scriptId: string, data: {
        scene_id: string;
        action_description: string;
        character_ids?: string[];
        prop_ids?: string[];
        dialogue?: string;
        speaker?: string;
        camera_angle?: string;
        insert_at?: number;
    }) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames`, data);
        return res.data;
    },

    deleteFrame: async (scriptId: string, frameId: string) => {
        const res = await axios.delete(`${API_URL}/projects/${scriptId}/frames/${frameId}`);
        return res.data;
    },

    copyFrame: async (scriptId: string, frameId: string, insertAt?: number) => {
        const res = await axios.post(`${API_URL}/projects/${scriptId}/frames/copy`, {
            frame_id: frameId,
            insert_at: insertAt
        });
        return res.data;
    },

    reorderFrames: async (scriptId: string, frameIds: string[]) => {
        const res = await axios.put(`${API_URL}/projects/${scriptId}/frames/reorder`, {
            frame_ids: frameIds
        });
        return res.data;
    }
};

// ─── Playground API ─────────────────────────────────────────────────────────

export interface PlaygroundGenerateRequest {
  source?: 'workbench' | 'tavern';
  media_names?: Record<string, string>;
  mode: string;
  model_id: string;
  prompt: string;
  negative_prompt?: string;
  input_media?: string[];
  parameters?: Record<string, any>;
  batch_size?: number;
  session_id?: string;
  parent_generation_id?: string;
}

export interface PlaygroundDraftResponse {
  media_names?: Record<string, string>;
  mode: string;
  model_id: string;
  prompt: string;
  negative_prompt?: string;
  input_media: string[];
  parameters: Record<string, any>;
  batch_size: number;
  parent_generation_id?: string;
}

export interface PlaygroundSessionResponse {
  id: string;
  title: string;
  draft: PlaygroundDraftResponse;
  created_at: string;
  updated_at: string;
}

export interface PlaygroundGenerationResponse {
  media_names?: Record<string, string>;
  id: string;
  mode: string;
  model_id: string;
  prompt: string;
  negative_prompt?: string;
  input_media: string[];
  parameters: Record<string, any>;
  batch_size: number;
  outputs: Array<{
    id: string;
    media_path: string;
    media_type: string;
    thumbnail_path?: string;
    saved_to_library: boolean;
  }>;
  status: string;
  error?: string;
  created_at: string;
  session_id?: string;
  parent_generation_id?: string;
}

export interface PlaygroundTemplateResponse {
  id: string;
  name: string;
  category: string;
  prompt: string;
  negative_prompt?: string;
  default_mode?: string;
  default_model_id?: string;
  default_parameters: Record<string, any>;
  created_at: string;
  updated_at: string;
}

export interface UniArtCatalogModelResponse {
  id: string;
  api_model_id: string;
  display_name: string;
  description: string;
  family: string;
  provider: 'uniart' | 'greena' | 'nsfw';
  capabilities: string[];
  duration?: {
    type: 'slider' | 'buttons' | 'fixed';
    min?: number;
    max?: number;
    step?: number;
    default?: number;
    value?: number;
    options?: number[];
  } | null;
  params?: Record<string, unknown>;
  inputs?: Record<string, { max?: number }>;
}

export const playgroundApi = {
  getUniArtModels: () =>
    axios.get<{ provider: string; models: UniArtCatalogModelResponse[]; fetched_at: number }>(API_URL + "/config/models", { headers: { 'Cache-Control': 'no-cache' } }).then(r => r.data),

  generate: (data: PlaygroundGenerateRequest) =>
    axios.post<PlaygroundGenerationResponse>(API_URL + "/playground/generate", data).then(r => r.data),

  getHistory: (limit = 50, offset = 0, sessionId?: string) =>
    axios.get<PlaygroundGenerationResponse[]>(API_URL + "/playground/history", { params: { limit, offset, session_id: sessionId } }).then(r => r.data),

  getSessions: () =>
    axios.get<PlaygroundSessionResponse[]>(API_URL + "/playground/sessions").then(r => r.data),

  createSession: (title?: string) =>
    axios.post<PlaygroundSessionResponse>(API_URL + "/playground/sessions", title ? { title } : {}).then(r => r.data),

  deleteSession: (id: string) =>
    axios.delete(API_URL + "/playground/sessions/" + id).then(r => r.data),

  getSession: (id: string) =>
    axios.get<PlaygroundSessionResponse>(API_URL + "/playground/sessions/" + id).then(r => r.data),

  updateSession: (id: string, data: Partial<{ title: string; draft: PlaygroundDraftResponse }>) =>
    axios.patch<PlaygroundSessionResponse>(API_URL + "/playground/sessions/" + id, data).then(r => r.data),

  getGeneration: (id: string) =>
    axios.get<PlaygroundGenerationResponse>(API_URL + "/playground/history/" + id).then(r => r.data),

  getGenerationStatus: (id: string) =>
    axios.get<PlaygroundGenerationResponse>(API_URL + "/playground/history/" + id + "/status").then(r => r.data),

  deleteGeneration: (id: string) =>
    axios.delete(API_URL + "/playground/history/" + id).then(r => r.data),

  saveToLibrary: (generationId: string, outputId: string, category?: string) =>
    axios.post(API_URL + "/playground/history/" + generationId + "/outputs/" + outputId + "/save-to-library", { category: category || "general" }).then(r => r.data),

  getTemplates: () =>
    axios.get<PlaygroundTemplateResponse[]>(API_URL + "/playground/templates").then(r => r.data),

  createTemplate: (data: { name: string; category?: string; prompt: string; negative_prompt?: string; default_mode?: string; default_model_id?: string; default_parameters?: Record<string, any> }) =>
    axios.post<PlaygroundTemplateResponse>(API_URL + "/playground/templates", data).then(r => r.data),

  updateTemplate: (id: string, data: Partial<{ name: string; category: string; prompt: string; negative_prompt: string; default_mode: string; default_model_id: string; default_parameters: Record<string, any> }>) =>
    axios.put<PlaygroundTemplateResponse>(API_URL + "/playground/templates/" + id, data).then(r => r.data),

  deleteTemplate: (id: string) =>
    axios.delete(API_URL + "/playground/templates/" + id).then(r => r.data),

  // Upload media file for playground input (returns file path)
  uploadMedia: async (file: File) => {
    const formData = new FormData();
    formData.append("file", file);
    // Let the browser set the multipart boundary. Manually setting
    // Content-Type can omit the boundary and make FastAPI reject a batch
    // upload even when other files in the same batch succeed.
    const response = await authenticatedFetch(`${API_URL}/playground/upload`, {
      method: "POST",
      body: formData,
    });
    if (!response.ok) {
      let detail = "Failed to upload media";
      try {
        const payload = await response.json() as { detail?: string };
        if (payload.detail) detail = payload.detail;
      } catch {
        // Preserve the useful HTTP status when the proxy returns non-JSON.
        detail = `Failed to upload media (HTTP ${response.status})`;
      }
      throw new Error(detail);
    }
    return response.json() as Promise<{ media_id: string; path: string }>;
  },
};

export interface ChatSession { id: string; title: string; model: string; updated_at: number }
export interface KnowledgeCitation { unit_id: string; revision_id: string; source_id: string; collection_id: string; scope: string; kind: string; locator: string; title: string; source_uri: string; rights_status: string; has_media: boolean; excerpt: string; annotation: string }
export interface ChatMessage { id: string; role: 'user' | 'assistant'; content: string; asset_names?: string[]; input_media?: string[]; knowledge_citations?: KnowledgeCitation[]; research_run_id?: string; research_answer_id?: string; research_failure_stage?: string; created_at?: number; model?: string; pending?: boolean; delivery_error?: string }
export interface ResearchRun { id: string; status: 'discovering' | 'awaiting_selection' | 'capturing' | 'ready' | 'partial' | 'failed'; error_code?: string; candidates: { url: string; title: string; publisher: string; seen_at: string; published_at: string | null; access_status: string }[]; jobs: { id: string; source_url: string; state: string; error_code?: string }[] }
export interface ChatModel { id: string; api_model_id: string; display_name: string; agent_capability?: string }
export async function agentTranscribe(file: File): Promise<{ text: string; model: string }> {
  const form = new FormData();
  form.append('file', file);
  const response = await authenticatedFetch(`${API_URL}/agent/transcriptions`, { method: 'POST', body: form });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof payload.detail === 'string' ? payload.detail : '语音识别失败');
  return payload as { text: string; model: string };
}
export async function agentRequest<T>(path: string, method = 'GET', body?: unknown,
    options: Pick<RequestInit, 'signal' | 'cache'> = {}): Promise<T> {
  const response = await authenticatedFetch(`${API_URL}/agent${path}`, {
    ...options,
    method, headers: { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.headers.get('content-type')?.includes('application/json')) {
    const detail = response.status >= 500
      ? `Chat 连接中断（HTTP ${response.status}），服务可能正在重启或网关暂时不可用；请等待当前会话结束后重试`
      : `Chat 返回非预期响应（HTTP ${response.status}），请刷新后重试`;
    throw new Error(detail);
  }
  const data = await response.json();
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail
      : Array.isArray(data.detail) ? data.detail.map((item: { msg?: string }) => item.msg).filter(Boolean).join('；')
      : '';
    throw new Error(detail || `Chat 请求失败（HTTP ${response.status}）`);
  }
  return data as T;
}
export async function knowledgeRequest<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await authenticatedFetch(`${API_URL}/knowledge${path}`, {
    method, headers: { 'Content-Type': 'application/json' },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '知识库任务失败');
  return data as T;
}
