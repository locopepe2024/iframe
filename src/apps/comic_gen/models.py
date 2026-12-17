from typing import List, Optional, Dict, Any, Literal
from enum import Enum
import hashlib
import json
import os
import time
import uuid
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .asset_spatial import ShotSpatialConstraints

from ...utils.model_catalog import get_default_model_settings


_DEFAULT_MODEL_SETTINGS = get_default_model_settings()


DIRECTOR_EXECUTION_SUMMARY_ENV = "IFRAME_DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS"
DIRECTOR_EXECUTION_SUMMARY_DEFAULT_MAX_CHARS = 7000
DIRECTOR_EXECUTION_SUMMARY_MIN_CHARS = 1000
DIRECTOR_EXECUTION_SUMMARY_HARD_MAX_CHARS = 16000
# A refinement request still needs a small editable snapshot so manual changes
# in the visible draft are not lost. It must not resend an unbounded legacy
# profile, however; the model receives this snapshot and returns a delta.
DIRECTOR_REFINE_CONTEXT_MAX_CHARS = 16000
DIRECTOR_REFINE_PATCH_MAX_CHARS = 16000
DIRECTOR_CANON_STATE_MAX_ITEMS = 32
DIRECTOR_CANON_STATE_MAX_CHARS = 12000
DIRECTOR_CANON_EXECUTION_MAX_ITEMS = 16
DIRECTOR_CANON_EXECUTION_MAX_CHARS = 3600
DIRECTOR_STORY_MAP_EXECUTION_MAX_CHARS = 3600
DIRECTOR_STORY_MAP_EXECUTION_MAX_EVENTS = 48


def _coerce_director_execution_summary_limit(raw_value: Optional[str]) -> int:
    """Parse the configurable summary budget with safe process-level bounds."""
    try:
        value = int(raw_value or DIRECTOR_EXECUTION_SUMMARY_DEFAULT_MAX_CHARS)
    except (TypeError, ValueError):
        value = DIRECTOR_EXECUTION_SUMMARY_DEFAULT_MAX_CHARS
    return max(
        DIRECTOR_EXECUTION_SUMMARY_MIN_CHARS,
        min(value, DIRECTOR_EXECUTION_SUMMARY_HARD_MAX_CHARS),
    )


# Read once at process startup so one request cannot change another request's
# output contract. Set IFRAME_DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS in .env or
# the service environment when a larger/smaller bounded context is desired.
DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS = _coerce_director_execution_summary_limit(
    os.getenv(DIRECTOR_EXECUTION_SUMMARY_ENV)
)

class AspectRatio(str, Enum):
    SQUARE = "1:1"
    PORTRAIT = "9:16"
    LANDSCAPE = "16:9"
    CINEMA = "21:9"

class GenerationStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


# === Storyboard Schema v2: Enums ===

class ShotSizeEnum(str, Enum):
    EXTREME_CLOSE_UP = "大特写"
    CLOSE_UP = "特写"
    MEDIUM_CLOSE_UP = "近景"
    MEDIUM_SHOT = "中景"
    FULL_SHOT = "全景"
    LONG_SHOT = "远景"
    EXTREME_LONG_SHOT = "大远景"

class CameraAngleEnum(str, Enum):
    EYE_LEVEL = "平视"
    HIGH_ANGLE = "俯视"
    LOW_ANGLE = "仰视"
    BIRDS_EYE = "鸟瞰"
    WORMS_EYE = "蚁视"
    OVER_SHOULDER = "过肩"
    DUTCH_ANGLE = "荷兰角"
    POV = "主观视角"

class CameraMovementType(str, Enum):
    STATIC = "static"
    PUSH_IN = "push_in"
    PULL_OUT = "pull_out"
    PAN_LEFT = "pan_left"
    PAN_RIGHT = "pan_right"
    TILT_UP = "tilt_up"
    TILT_DOWN = "tilt_down"
    ORBIT = "orbit"
    FOLLOW = "follow"
    CRANE_UP = "crane_up"
    CRANE_DOWN = "crane_down"
    HANDHELD = "handheld"
    ZOOM_IN = "zoom_in"
    ZOOM_OUT = "zoom_out"

class CameraSpeed(str, Enum):
    SLOW = "slow"
    NORMAL = "normal"
    FAST = "fast"

# === Storyboard Schema v2: Compound structures ===

class CameraMovementData(BaseModel):
    primary: str = Field(..., description="主运镜类型")
    secondary: Optional[str] = Field(None, description="副运镜（最多一个）")
    speed: str = Field("normal", description="运镜速度: slow/normal/fast")
    description: Optional[str] = Field(None, description="自然语言运镜描述")

class StageSubject(BaseModel):
    ref: str = Field(..., description="角色/道具名称引用")
    zone: str = Field(..., description="屏幕区域: left/center/right")
    depth: str = Field(..., description="纵深: fore/mid/back")
    height: Optional[str] = Field(None, description="垂直: ground/low/surface/eye/high/overhead")
    facing: Optional[str] = Field(None, description="朝向: toward-camera/away/left/right")
    posture: Optional[str] = Field(None, description="体态: standing/sitting/lying/crouching/dynamic")

class Blocking(BaseModel):
    description: str = Field(..., description="自然语言站位描述")
    stage: Optional[List[StageSubject]] = Field(None, description="结构化站位数据")
    camera_relation: Optional[str] = Field(None, description="相机相对场景的空间关系")


StoryboardReferenceField = Literal["lighting", "space", "camera", "continuity_state"]


class StoryboardReferenceProjectionSnapshot(BaseModel):
    """Creator-confirmed, bounded structured context from an explicit reference.

    The image reference and this snapshot are deliberately separate.  The
    snapshot contains only the four reviewable visual categories and retains
    the source lineage needed to invalidate it when the source changes.
    """

    schema_version: Literal[1] = 1
    source_preset_id: Optional[str] = Field(None, max_length=120)
    source_frame_id: Optional[str] = Field(None, max_length=120)
    source_shot_id: Optional[str] = Field(None, max_length=120)
    source_scene_id: Optional[str] = Field(None, max_length=120)
    source_asset_id: Optional[str] = Field(None, max_length=120)
    source_variant_id: Optional[str] = Field(None, max_length=120)
    source_media_id: Optional[str] = Field(None, max_length=200)
    source_asset_revision: Optional[int] = Field(None, ge=1)
    source_scene_design_revision: Optional[int] = Field(None, ge=1)
    source_visual_version_known: bool = False
    source_projection_hash: Optional[str] = Field(None, max_length=128)
    source_plan_revision: Optional[int] = Field(None, ge=1)
    source_plan_hash: Optional[str] = Field(None, max_length=128)
    target_frame_id: str = Field(..., min_length=1, max_length=120)
    target_shot_id: Optional[str] = Field(None, max_length=120)
    target_scene_id: str = Field(..., min_length=1, max_length=120)
    target_plan_revision: Optional[int] = Field(None, ge=1)
    target_plan_hash: Optional[str] = Field(None, max_length=128)
    selected_fields: List[StoryboardReferenceField] = Field(default_factory=list)
    available_fields: List[StoryboardReferenceField] = Field(default_factory=list)
    scope: Literal["same_place_time", "same_time_world_light", "different_time", "unresolved"] = "unresolved"
    eligible_fields: List[StoryboardReferenceField] = Field(default_factory=list)
    suggested_fields: List[StoryboardReferenceField] = Field(default_factory=list)
    include_reference_image: bool = True
    visual_design: Dict[str, Any] = Field(default_factory=dict)
    revision: int = Field(1, ge=1)
    created_at: float = Field(default_factory=time.time)

class DialogueStructured(BaseModel):
    speaker: str = Field(..., description="说话人")
    line: str = Field(..., description="台词内容")
    emotion: Optional[str] = Field(None, description="情绪标签")
    delivery: Optional[str] = Field(None, description="演绎方式")

class AudioNote(BaseModel):
    sfx: Optional[str] = Field(None, description="音效描述")
    ambience: Optional[str] = Field(None, description="环境音描述")
    bgm_note: Optional[str] = Field(None, description="BGM 变化标注")

class LightingData(BaseModel):
    direction: Optional[str] = Field(None, description="光源方向")
    azimuth: Optional[float] = Field(None, description="方位角(度)")
    elevation: Optional[float] = Field(None, description="仰角(度)")
    quality: Optional[str] = Field(None, description="光质: soft/hard")
    color_temp: Optional[str] = Field(None, description="色温: warm/neutral/cool")
    description: Optional[str] = Field(None, description="自然语言光影描述")


class ProviderBackend(str, Enum):
    DASHSCOPE = "dashscope"
    VENDOR = "vendor"


class ProviderRoutingConfig(BaseModel):
    KLING_PROVIDER_MODE: ProviderBackend = Field(
        ProviderBackend.DASHSCOPE,
        description="Provider backend for kling-* models: dashscope or vendor",
    )
    VIDU_PROVIDER_MODE: ProviderBackend = Field(
        ProviderBackend.DASHSCOPE,
        description="Provider backend for vidu* models: dashscope or vendor",
    )
    PIXVERSE_PROVIDER_MODE: ProviderBackend = Field(
        ProviderBackend.DASHSCOPE,
        description="Provider backend for pixverse-* models: dashscope or vendor",
    )

class AssetImageReferenceIdentity(BaseModel):
    asset_type: Literal["character", "scene", "prop", "platform_reference", "media"]
    asset_id: str
    variant_id: str


class VideoReferenceIdentity(AssetImageReferenceIdentity):
    media_id: Optional[str] = None
    storage_key: Optional[str] = None


class AssetImageSubmissionSnapshot(BaseModel):
    """Immutable user-reviewed request captured before an image task is queued."""
    schema_version: Literal[1] = 1
    positive_prompt: str
    negative_prompt: str = ""
    selected_model_id: str
    resolution: Optional[Literal["1K", "2K"]] = None
    aspect_ratio: str
    generation_type: str
    batch_size: int = Field(1, ge=1)
    image_generation_mode: Literal["text", "reference"]
    edit_mode: Literal["freeform", "scene_lighting", "scene_camera"] = "freeform"
    reference_inputs: List[AssetImageReferenceIdentity] = Field(default_factory=list)
    scene_tool: Optional[Dict[str, Any]] = None
    visual_design: Optional[Dict[str, Any]] = Field(
        None,
        description="Structured scene visual design snapshot used for this asset variant",
    )
    design_revision_at_submission: Optional[int] = Field(None, ge=1)
    submitted_at: float = Field(default_factory=time.time)


class StoryboardVariantVisualSnapshot(BaseModel):
    """Structured visual state frozen with a generated storyboard image."""

    schema_version: Literal[1] = 1
    visual_design: Dict[str, Any] = Field(default_factory=dict)
    source_scene_id: Optional[str] = None
    scene_asset_revision: Optional[int] = Field(None, ge=1)
    scene_design_revision: Optional[int] = Field(None, ge=1)
    shot_visual_design_revision: Optional[int] = Field(None, ge=1)
    place_continuity_id: Optional[str] = None
    time_continuity_id: Optional[str] = None
    shooting_plan_revision: Optional[int] = Field(None, ge=1)
    shooting_plan_hash: Optional[str] = None
    captured_at: float = Field(default_factory=time.time)


class ImageVariant(BaseModel):
    model_config = ConfigDict(validate_assignment=True)
    id: str = Field(..., description="Unique identifier for the variant")
    display_name: Optional[str] = Field(None, max_length=120, description="User-reviewed semantic label for finding this variant")
    design_page_id: Optional[str] = Field(None, description="Character design page that produced this image; retained after closing the page")
    # ``url`` is retained as the API/browser projection for compatibility.
    # Durable asset identity is ``storage_key`` and must not be a signed URL.
    url: str = Field(..., description="Delivery URL projection (legacy field)")
    storage_key: Optional[str] = Field(
        None,
        description="Durable local output key or COS/OSS object key",
    )
    media_id: Optional[str] = Field(
        None,
        description="Owner-scoped immutable media identity for this material",
    )
    created_at: float = Field(default_factory=time.time, description="Timestamp of creation")
    prompt_used: Optional[str] = Field(None, description="Prompt used for this specific variant")
    submission_snapshot: Optional[AssetImageSubmissionSnapshot] = Field(
        None, description="Reviewed image request frozen at enqueue; absent for legacy or uploaded media"
    )
    storyboard_visual_snapshot: Optional[StoryboardVariantVisualSnapshot] = Field(
        None, description="Structured visual state frozen for a generated storyboard variant"
    )
    is_favorited: bool = Field(False, description="Whether this variant is favorited/pinned (won't be auto-deleted)")
    # NEW: 上传来源标记
    is_uploaded_source: bool = Field(False, description="Whether this is a user-uploaded source file")
    upload_type: Optional[str] = Field(None, description="Upload type if is_uploaded_source: full_body/head_shot/three_views/image")
    source_origin: Optional[str] = Field(None, description="Material origin: upload, workbench, or generation")
    source_generation_id: Optional[str] = Field(None, description="Workbench generation provenance")
    source_output_id: Optional[str] = Field(None, description="Workbench output provenance")
    reference_asset_type: Optional[Literal["character", "scene", "prop", "platform_reference", "media"]] = Field(
        None,
        description="Asset-library reference type used to generate this variant",
    )
    reference_asset_id: Optional[str] = Field(
        None,
        description="Asset-library reference asset ID used to generate this variant",
    )
    reference_variant_id: Optional[str] = Field(
        None,
        description="Asset-library reference variant ID used to generate this variant",
    )

    @model_validator(mode="after")
    def normalize_storage_key(self):
        # Existing records only have ``url``. Treat that value as the legacy
        # storage key until the next persistence write; new records get the
        # canonical field immediately. Runtime signing never mutates either
        # field on the model instance.
        if self.url and not self.storage_key:
            self.storage_key = self.url
        return self
    reference_inputs: List[Dict[str, Any]] = Field(
        default_factory=list,
        description="Ordered stable asset-library inputs used to generate this variant",
    )
    reference_view_role: Optional[str] = Field(
        None,
        description="Optional product view role such as front, right, three_quarter_right, or detail",
    )
    reference_distance: Optional[str] = Field(
        None,
        description="Optional framing distance: macro, close, medium, or full",
    )
    camera_yaw: Optional[float] = Field(None, description="Optional camera yaw in degrees")
    camera_pitch: Optional[float] = Field(None, description="Optional camera pitch in degrees")
    scene_tool: Optional[Dict[str, Any]] = Field(None, description="Validated scene image tool settings used for this candidate")
    scene_tool_source_variant_id: Optional[str] = Field(None, description="Source scene variant for a derived image candidate")
    lighting_analysis: Optional[Dict[str, Any]] = Field(None, description="Cached image-derived lighting parameters for this exact variant")


def image_variant_storage_key(variant: Optional[ImageVariant]) -> Optional[str]:
    """Return the durable material key, never a delivery URL projection."""
    if variant is None:
        return None
    return getattr(variant, "storage_key", None) or getattr(variant, "url", None)

# Maximum variants to keep per asset (excluding favorited ones)
MAX_VARIANTS_PER_ASSET = 10

class ImageAsset(BaseModel):
    selected_id: Optional[str] = Field(None, description="ID of the currently selected variant")
    variants: List[ImageVariant] = Field(default_factory=list, description="History of generated variants")

class VideoVariant(BaseModel):
    """A video variant for Motion Reference"""
    id: str = Field(..., description="Unique identifier for the video variant")
    url: str = Field(..., description="URL of the video")
    storage_key: Optional[str] = Field(None, description="Durable media storage key")
    media_id: Optional[str] = Field(None, description="Owner-scoped immutable media identity")
    created_at: float = Field(default_factory=time.time, description="Timestamp of creation")
    prompt_used: Optional[str] = Field(None, description="Prompt used for this video generation")
    audio_url: Optional[str] = Field(None, description="URL of the driving audio (for lip-sync)")
    source_image_id: Optional[str] = Field(None, description="ID of the static image used as source")
    is_favorited: bool = Field(False, description="Whether this variant is favorited")

class AssetUnit(BaseModel):
    """A unified asset container holding both static images and motion references"""
    # Static Image
    selected_image_id: Optional[str] = Field(None, description="ID of the currently selected image")
    image_variants: List[ImageVariant] = Field(default_factory=list, description="Pool of static image variants")
    
    # Motion Reference (Video)
    selected_video_id: Optional[str] = Field(None, description="ID of the currently selected motion ref")
    video_variants: List[VideoVariant] = Field(default_factory=list, description="Pool of motion reference variants")
    
    # Prompts
    image_prompt: Optional[str] = Field(None, description="Prompt used for image generation")
    video_prompt: Optional[str] = Field(None, description="Prompt used for motion ref generation")
    
    # Timestamps for consistency tracking
    image_updated_at: float = Field(default_factory=time.time, description="Timestamp of last image update")
    video_updated_at: float = Field(0.0, description="Timestamp of last motion ref update")


class AssetRevision(BaseModel):
    revision: int = Field(..., ge=1)
    content_hash: str
    snapshot: Dict[str, Any]
    confirmation_status: Literal["legacy_attached", "user_confirmed"] = "legacy_attached"
    created_at: float = Field(default_factory=time.time)


class AssetRevisionPin(BaseModel):
    asset_type: Literal["character", "scene", "prop"]
    asset_id: str
    source_scope: Literal["project", "series", "global"]
    source_container_id: Optional[str] = None
    revision: int = Field(..., ge=1)
    variant_id: Optional[str] = None
    media_id: Optional[str] = None
    storage_key: Optional[str] = None
    confirmation_status: Literal["legacy_attached", "user_confirmed"] = "legacy_attached"


class PoseReferenceSelection(BaseModel):
    """Durable pose evidence selected for one storyboard shot.

    This is intentionally provider-neutral. It identifies project-owned
    variants and a director snapshot without pretending either is ControlNet.
    """

    variant_ids: List[str] = Field(default_factory=list, description="Ordered pose/reference variant IDs")
    director_snapshot_media_id: Optional[str] = Field(None, description="Durable media ID for a director-desk snapshot")


class AssetLibraryReference(BaseModel):
    """Stable identity of one reusable image variant from the asset library.

    The browser submits only these IDs. The pipeline resolves the image
    material against the current owner's project/series/global asset pools at
    task execution time, so delivery URLs never become durable request state.
    """

    asset_type: Literal["character", "scene", "prop", "platform_reference", "media"]
    asset_id: str = Field(..., min_length=1)
    variant_id: str = Field(..., min_length=1)
    source_scope: Optional[Literal["shared", "project", "episode", "series", "private", "platform"]] = None
    source_container_id: Optional[str] = None
    revision: Optional[int] = Field(None, ge=1)
    application_mode: Optional[Literal[
        "reference_only", "parameters_only", "parameters_with_media", "parameters_with_video"
    ]] = None
    applied_fields: List[str] = Field(default_factory=list, max_length=16)


class CharacterDesignPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    name: str = Field(default="新设计", min_length=1, max_length=120)
    prompt: str = Field(default="", max_length=30000)
    negative_prompt: str = Field(default="", max_length=10000)
    mode: Literal["text", "reference"] = "text"
    references: List[AssetLibraryReference] = Field(default_factory=list)
    prompt_source: str = Field(default="", max_length=240)
    reference_prompts: Dict[str, str] = Field(default_factory=dict)
    selected_variant_id: Optional[str] = None


class SceneLightingInheritance(BaseModel):
    model_config = {"extra": "forbid"}
    reference: AssetLibraryReference
    label: str = Field(max_length=240)
    prompt: str = Field(min_length=1, max_length=5000)


class ScenePromptSource(BaseModel):
    """Editable prompt and explicit references, independent of the other source."""

    model_config = {"extra": "forbid"}
    prompt: str = Field(default="", max_length=30000, strict=True)
    mode: Literal["text", "reference"] = "text"
    references: List[AssetLibraryReference] = Field(default_factory=list)
    lighting_inheritance: Optional[SceneLightingInheritance] = None


class ScenePromptWorkspace(BaseModel):
    model_config = {"extra": "forbid"}
    active_source: Optional[Literal["design", "ai"]] = None
    settings_pending: bool = Field(default=False, strict=True)
    design: ScenePromptSource
    ai: ScenePromptSource


class AssetReferenceIndexEntry(BaseModel):
    """Normalized reusable asset entry projected for reference pickers."""

    asset_type: Literal["character", "scene", "prop"]
    asset_id: str
    name: str
    description: str = ""
    starred: bool = False
    source_scope: Literal["episode", "project", "series", "global"]
    source_container_id: Optional[str] = None
    source_name: Optional[str] = None
    selected_variant_id: Optional[str] = None
    cover_variant_id: Optional[str] = Field(
        None, description="Explicit Asset Library cover; independent from generation-container selection."
    )
    variants: List[ImageVariant] = Field(default_factory=list)


class AssetReferenceIndex(BaseModel):
    """Versioned effective asset view for one project."""

    schema_version: Literal[1] = 1
    project_id: str
    assets: List[AssetReferenceIndexEntry] = Field(default_factory=list)


class VideoTask(BaseModel):
    id: str
    project_id: str
    owner_user_id: Optional[str] = Field(None, description="Authenticated user owner")
    owner_profile_id: Optional[str] = Field(None, description="Authenticated profile owner")
    frame_id: Optional[str] = Field(None, description="ID of the storyboard frame this video belongs to")
    asset_id: Optional[str] = Field(None, description="ID of the asset this video belongs to")
    image_url: str
    last_frame_url: Optional[str] = Field(None, description="Stable delivery URL/key for the confirmed last frame in first_last_frame mode")
    last_frame_media_id: Optional[str] = Field(None, description="Stable media identity of the confirmed last frame")
    input_media_id: Optional[str] = Field(None, description="Stable media identity of the I2V input frame")
    prompt: str
    status: str = "pending"  # pending, processing, completed, failed
    error: Optional[str] = Field(None, description="Failure reason, if any (set by pipeline / cancel / orphan recovery)")
    warning: Optional[str] = Field(None, description="Non-blocking warning attached when the submitted shot differs from the optimized snapshot")
    video_url: Optional[str] = None
    video_media_id: Optional[str] = Field(None, description="Stable media identity of the generated video")
    duration: int = Field(5, description="Video duration in seconds (model-specific range)")
    seed: Optional[int] = Field(None, description="Random seed for reproducibility")
    resolution: str = Field("720p", description="Video resolution")
    generate_audio: bool = Field(False, description="Whether to generate audio")
    audio_url: Optional[str] = Field(None, description="URL of generated/uploaded audio")
    prompt_extend: bool = Field(True, description="Whether to use prompt extension")
    negative_prompt: Optional[str] = Field(None, description="Negative prompt")
    model: str = Field("wan2.7-i2v", description="Model used for generation")
    shot_type: str = Field("single", description="Shot type: 'single' or 'multi' (only for wan I2V models)")
    generation_mode: str = Field("i2v", description="Generation mode: 'i2v' (image-to-video) or 'r2v' (reference-to-video)")
    reference_video_urls: List[str] = Field(default_factory=list, description="Reference video URLs for R2V generation (max 3)")
    reference_media_ids: List[str] = Field(default_factory=list, description="Stable media identities consumed by this shot")
    reference_asset_inputs: List[VideoReferenceIdentity] = Field(
        default_factory=list, description="Ordered validated asset variants used as R2V image references"
    )
    consistency_manifest: Optional["StoryboardConsistencyManifest"] = Field(
        None,
        description="Immutable consistency snapshot consumed by this video task",
    )
    storyboard_reference_revision: Optional[int] = Field(None, description="Storyboard reference package revision consumed by this shot")
    # Kling params
    mode: Optional[str] = Field(None, description="Kling mode: std/pro")
    sound: Optional[str] = Field(None, description="Kling sound: on/off")
    cfg_scale: Optional[float] = Field(None, description="Kling cfg_scale: 0-1")
    # Vidu params
    vidu_audio: Optional[bool] = Field(None, description="Vidu audio output")
    movement_amplitude: Optional[str] = Field(None, description="Vidu movement amplitude: auto/small/medium/large")
    # HappyHorse params
    reference_image_urls: List[str] = Field(default_factory=list, description="Reference image URLs for HappyHorse R2V (max 9)")
    pose_reference_variant_ids: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Immutable semantic pose-reference selections used for this task",
    )
    director_snapshot_media_id: Optional[str] = Field(
        None,
        description="Durable director-desk snapshot media ID used for this task",
    )
    ratio: Optional[str] = Field(None, description="Aspect ratio for HappyHorse T2V/R2V: 16:9, 9:16, 1:1, 4:3, 3:4")
    audio_setting: Optional[str] = Field(None, description="Audio setting for HappyHorse V2V: auto/origin")
    # Watermark toggle — supported by wan/kling/vidu/pixverse/happyhorse video models.
    # None = use provider default (most providers leave it off); True/False = explicit user choice.
    watermark: Optional[bool] = Field(None, description="Whether to embed a provider watermark in the rendered clip")
    # Provider-side identifiers (Issue 17). Persisted from the model's API response
    # so the user can paste them into the provider's console (e.g. Bailian / 百炼)
    # to diagnose failures without re-running. Different providers use different
    # naming — the canonical fields here normalize to "task_id" + "request_id":
    #   - DashScope (wan / qwen / happyhorse): task_id (output.task_id) + request_id
    #   - Kling: task_id (kling/vendor mode) + request_id (header X-Kling-Request-Id)
    #   - Vidu: task_id only
    #   - PixVerse: task_id only
    # provider_name labels the platform so the UI can render "dashscope: 1ce3..."
    # rather than guessing from model_name.
    provider_name: Optional[str] = Field(None, description="Which provider handled this task (dashscope / kling / vidu / pixverse / etc.)")
    provider_api_version: Optional[str] = Field(None, description="Accepted H3 API version; absent on legacy V1 tasks")
    provider_task_id: Optional[str] = Field(None, description="Provider-side task ID; pasteable into the provider's console for diagnosis")
    provider_request_id: Optional[str] = Field(None, description="Provider-side request ID for support tickets (optional — not all providers return one)")
    # User annotations on this take (抽卡 review). Storyboard's candidates
    # panel lets the user star multiple takes as a shortlist and attach a
    # short free-text label (≤20 chars). 🎬 final-take selection happens
    # in Assembly stage, not here.
    is_starred: bool = Field(False, description="User-starred shortlist flag (multi-select per shot)")
    label: Optional[str] = Field(None, description="User-attached short free-text note (≤20 chars)")
    # Source tab in the Storyboard R2V workbench. Distinct from
    # generation_mode (which the backend dispatcher uses to pick the
    # provider); workbench_tab reflects the UI tab the user clicked
    # Generate from, so candidates can be grouped per tab on refresh.
    # Optional: pre-Phase-2-persistence tasks parse with None.
    workbench_tab: Optional[str] = Field(
        None,
        description="Storyboard R2V workbench tab the user generated from: 't2i_i2v' | 'direct_r2v'",
    )
    created_at: float = Field(default_factory=time.time)

class SourceRange(BaseModel):
    start: int = Field(..., ge=0)
    end: int = Field(..., ge=0)

    @model_validator(mode="after")
    def validate_order(self):
        if self.end < self.start:
            raise ValueError("source range end must be >= start")
        return self


class ArtifactLineage(BaseModel):
    """Revision references captured for one generation invocation.

    Frames applied from one reviewed storyboard batch share its invocation
    scope; this is not a per-shot prompt transcript.
    """

    status: Literal["pinned", "legacy_unpinned"] = "pinned"
    source_revision: Optional[int] = Field(None, ge=1)
    source_revision_id: Optional[str] = None
    director_profile_revision: Optional[int] = Field(None, ge=1)
    director_profile_hash: Optional[str] = None
    fact_ledger_revision: Optional[int] = Field(None, ge=1)
    fact_ledger_source_revision_id: Optional[str] = None
    fact_ledger_status: Literal["none", "current", "stale", "unavailable"] = "none"
    storyboard_mode: Optional[Literal["plan", "script"]] = None
    storyboard_asset_context_hash: Optional[str] = None
    shooting_plan_revision: Optional[int] = None
    shooting_plan_hash: Optional[str] = None
    creative_skill_run: List[Dict[str, str]] = Field(default_factory=list, max_length=12)
    fact_ids: List[str] = Field(default_factory=list, max_length=40)
    source_ranges: List[SourceRange] = Field(default_factory=list, max_length=40)


class CharacterAssetPackRevision(BaseModel):
    """One reviewed project character anchor; older revisions stay addressable."""

    revision: int = Field(..., ge=1)
    kind: Literal["front_full_body_anchor"] = "front_full_body_anchor"
    variant_id: str = Field(..., min_length=1)
    media_id: Optional[str] = None
    source_asset_revision: int = Field(..., ge=1)
    source_design_revision: int = Field(
        ..., ge=1,
        description="Confirmed visual-design revision reviewed when selecting this anchor; generation provenance remains on the image variant",
    )
    confirmed_at: float = Field(default_factory=time.time)


class CharacterAssetPack(BaseModel):
    """Project-owned, append-only anchor history for one visual character."""

    pack_id: str = Field(..., min_length=1)
    current_revision: int = Field(..., ge=1)
    revisions: List[CharacterAssetPackRevision] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_revision_chain(self):
        if [item.revision for item in self.revisions] != list(range(1, self.current_revision + 1)):
            raise ValueError("Character asset pack revisions must be consecutive")
        return self


class EpisodeCharacterUse(BaseModel):
    """One reviewed, immutable episode look with project-pack provenance."""

    use_id: str = Field(..., min_length=1, max_length=120)
    project_character_id: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1, max_length=120)
    condition: str = Field("", max_length=500)
    source_pack_id: str = Field(..., min_length=1)
    source_pack_revision: int = Field(..., ge=1)
    source_design_revision: int = Field(..., ge=1)
    source_anchor_variant_id: str = Field(..., min_length=1)
    source_anchor_media_id: Optional[str] = None
    selected_asset_id: str = Field(..., min_length=1)
    selected_asset_revision: int = Field(..., ge=1)
    selected_variant_id: str = Field(..., min_length=1)
    selected_media_id: Optional[str] = None
    selected_source_scope: Literal["project", "series", "episode"]
    selected_source_container_id: str = Field(..., min_length=1)
    status: Literal["confirmed"] = "confirmed"
    confirmed_at: float = Field(default_factory=time.time)


class ExtraRosterEntry(BaseModel):
    """Reusable series-level crowd performer or bounded performer template."""

    extra_id: str = Field(..., min_length=1, max_length=120)
    label: str = Field(..., min_length=1, max_length=160)
    kind: Literal["fixed_extra", "extra_template"] = "fixed_extra"
    height: Optional[str] = Field(None, max_length=120)
    body_build: Optional[str] = Field(None, max_length=240)
    wardrobe: Optional[str] = Field(None, max_length=500)
    palette: Optional[str] = Field(None, max_length=240)
    props: List[str] = Field(default_factory=list, max_length=20)
    role_tags: List[str] = Field(default_factory=list, max_length=12)
    reference_variant_id: Optional[str] = None
    reference_media_id: Optional[str] = None
    reference_variant_ids: List[str] = Field(default_factory=list, max_length=20)
    reference_media_ids: Dict[str, str] = Field(default_factory=dict, max_length=20)
    visual_asset_id: Optional[str] = Field(
        None,
        description="Optional series Character asset linked to a fixed extra's visual design",
    )


class ExtraShotInstance(BaseModel):
    """Shot-scoped placement of a reusable extra or anonymous crowd template."""

    extra_id: Optional[str] = Field(None, max_length=120)
    template_id: Optional[str] = Field(None, max_length=120)
    layer: Literal["near", "mid", "far"] = "mid"
    region: str = Field("", max_length=240)
    relative_scale: Optional[str] = Field(None, max_length=120)
    facing: Optional[str] = Field(None, max_length=120)
    motion: Optional[str] = Field(None, max_length=500)
    face_readable: bool = False
    text_readable: bool = False
    variant_ids: List[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def require_reference(self):
        if bool(self.extra_id) == bool(self.template_id):
            raise ValueError("Extra shot instance requires exactly one extra_id or template_id")
        if len(set(self.variant_ids)) != len(self.variant_ids):
            raise ValueError("Crowd instance variant_ids must be unique")
        if any(not isinstance(value, str) or not value.strip() for value in self.variant_ids):
            raise ValueError("Crowd instance variant_ids must be non-empty strings")
        return self


class Character(BaseModel):
    custom_design_pages: List[Dict[str, Any]] = Field(default_factory=list, description="Independent user-authored costume/action image pages")
    id: str = Field(..., description="Unique identifier for the character")
    asset_revision: int = Field(0, ge=0)
    asset_revisions: List[AssetRevision] = Field(default_factory=list)
    owner_user_id: Optional[str] = Field(None, description="Owner when stored in the personal asset library")
    owner_profile_id: Optional[str] = Field(None, description="Profile owner when stored in the personal asset library")
    name: str = Field(..., description="Name of the character")
    description: str = Field(..., description="Physical appearance and personality description")

    # R2V v2 Phase 4 — persona grouping. The character.id is the *visual
    # unit* (e.g. "young Zhang San" vs "adult Zhang San" are two ids).
    # persona is a free-text label grouping multiple visual variants of
    # the same "person". v1 schema only; v2 surfaces grouping in UI.
    persona: str = Field("", description="Persona group label (multiple visual variants of the same person share a persona)")

    # New Attributes
    age: Optional[str] = Field(None, description="Age of the character")
    gender: Optional[str] = Field(None, description="Gender of the character")
    clothing: Optional[str] = Field(None, description="Clothing description")
    visual_weight: int = Field(3, description="Visual importance weight (1-5)")

    # Digital avatar character board v1.  This is deliberately separate from
    # the free-text description and provider prompts: accepted identity/look
    # decisions must remain editable and traceable without leaking Director's
    # internal JSON into image generation.
    digital_avatar: Dict[str, Any] = Field(
        default_factory=dict,
        description="Structured digital-avatar identity, look variants, continuity locks and review state",
    )
    character_design: Dict[str, Any] = Field(
        default_factory=dict,
        description="Project character workbench visual design draft and confirmed revisions",
    )
    asset_pack: Optional[CharacterAssetPack] = Field(
        None, description="Reviewed project character anchor history; never inferred from a cover or selected image",
    )
    
    # === R2V v2 Phase 5: Unified reference sheet ===
    # Single master sheet (multi-view or single portrait both OK) replaces
    # the 3-AssetUnit split. Legacy `full_body / three_views / head_shot`
    # kept readable for backward compat but new code writes here.
    reference_sheet: Optional[AssetUnit] = Field(
        default_factory=AssetUnit,
        description="Single master reference sheet (R2V v2). Multi-view or single portrait both supported.",
    )
    cover_variant_id: Optional[str] = Field(
        None, description="Explicit Asset Library cover variant; independent from generation-container selection."
    )
    makeup_reference: Optional[AssetUnit] = Field(
        default_factory=AssetUnit,
        description="Virtual actor identity/makeup reference images",
    )
    pose_references: Optional[AssetUnit] = Field(
        default_factory=AssetUnit,
        description="Reusable pose and gesture reference images for this actor",
    )

    # === LEGACY (pre R2V v2): Asset Activation v2 — three separate units ===
    # Frontend now collapses to reference_sheet; legacy fields are read
    # with fallback during transition. Will be deprecated in a future release.
    full_body: Optional[AssetUnit] = Field(default_factory=AssetUnit, description="[LEGACY → reference_sheet] Full Body asset unit")
    three_views: Optional[AssetUnit] = Field(default_factory=AssetUnit, description="[LEGACY] Three Views asset unit")
    head_shot: Optional[AssetUnit] = Field(default_factory=AssetUnit, description="[LEGACY] Headshot/Avatar asset unit")
    
    # === LEGACY: Kept for backwards compatibility ===
    # Level 1: Full Body (Master)
    full_body_image_url: Optional[str] = Field(None, description="[LEGACY] URL of the full body master image")
    full_body_prompt: Optional[str] = Field(None, description="[LEGACY] Prompt used for full body generation")
    full_body_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="[LEGACY] Full body asset container")

    # Level 2: Three Views (Derived)
    three_view_image_url: Optional[str] = Field(None, description="[LEGACY] URL of the 3-view character sheet")
    three_view_prompt: Optional[str] = Field(None, description="[LEGACY] Prompt used for 3-view generation")
    three_view_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="[LEGACY] Three view asset container")

    # Level 2: Headshot (Derived)
    headshot_image_url: Optional[str] = Field(None, description="[LEGACY] URL of the headshot/avatar")
    headshot_prompt: Optional[str] = Field(None, description="[LEGACY] Prompt used for headshot generation")
    headshot_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="[LEGACY] Headshot asset container")

    # Video Assets (Legacy R2V - will be migrated to AssetUnit.video_variants)
    video_assets: List[VideoTask] = Field(default_factory=list, description="[LEGACY] Generated reference videos")
    video_prompt: Optional[str] = Field(None, description="[LEGACY] Prompt used for video generation")

    # Legacy fields (kept for compatibility, mapped to new fields)
    image_url: Optional[str] = Field(None, description="[LEGACY] mapped to three_view_image_url")
    avatar_url: Optional[str] = Field(None, description="[LEGACY] mapped to headshot_image_url")

    is_consistent: bool = Field(True, description="Whether derived assets match the full body master")
    
    # Timestamps for consistency tracking (Legacy - now in AssetUnit)
    full_body_updated_at: float = Field(default_factory=time.time, description="[LEGACY] Timestamp of last full body update")
    three_view_updated_at: float = Field(0.0, description="[LEGACY] Timestamp of last three view update")
    headshot_updated_at: float = Field(0.0, description="[LEGACY] Timestamp of last headshot update")

    base_character_id: Optional[str] = Field(None, description="ID of the base character if this is a variant")
    voice_id: Optional[str] = Field(None, description="ID of the voice model to use")
    voice_name: Optional[str] = Field(None, description="Human-readable name of the voice")
    voice_speed: float = Field(1.0, description="Default speech rate (0.5-2.0)")
    voice_pitch: float = Field(1.0, description="Default pitch rate (0.5-2.0)")
    voice_volume: int = Field(50, description="Default volume (0-100)")
    # PR-3g (r2v-workflow-v3) — Voice source tracking. 'system' = built-in
    # voice from TTS_VOICE_REGISTRY; 'clone' = user-uploaded reference
    # audio (PR-3h); 'design' = voice generated from text prompt (PR-3i).
    # Picker modal Tabs filter by this field (Q15.5 B).
    voice_origin: str = Field("system", description="Voice source: 'system' | 'clone' | 'design'")
    locked: bool = Field(False, description="Whether this asset is locked from regeneration")
    starred: bool = Field(False, description="User-starred flag for the asset library shortlist")
    status: GenerationStatus = GenerationStatus.PENDING
    generation_error: Optional[str] = Field(None, description="Recoverable image generation failure detail")
    director_review_required: bool = False
    director_profile_revision: Optional[int] = None
    director_profile_hash: Optional[str] = None
    generation_lineage: Optional[ArtifactLineage] = None

class Scene(BaseModel):
    id: str = Field(..., description="Unique identifier for the scene")
    asset_revision: int = Field(0, ge=0)
    asset_revisions: List[AssetRevision] = Field(default_factory=list)
    owner_user_id: Optional[str] = Field(None, description="Owner when stored in the personal asset library")
    owner_profile_id: Optional[str] = Field(None, description="Profile owner when stored in the personal asset library")
    name: str = Field(..., description="Name of the location/scene")
    description: str = Field(..., description="Visual description of the environment")
    asset_design: Dict[str, Any] = Field(
        default_factory=lambda: {"design_draft": {}, "design_revisions": []},
        description="Editable scene design draft and user-confirmed design revisions",
    )
    visual_weight: int = Field(3, description="Visual importance weight (1-5)")
    time_of_day: Optional[str] = Field(None, description="Time of day (e.g. Night, Day)")
    lighting_mood: Optional[str] = Field(None, description="Lighting atmosphere")
    image_url: Optional[str] = Field(None, description="URL of the generated scene reference image (Legacy)")
    image_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="Scene image asset container")
    cover_variant_id: Optional[str] = Field(
        None, description="Explicit Asset Library cover variant; independent from the selected image variant."
    )
    
    # Video Assets (New for R2V)
    video_assets: List[VideoTask] = Field(default_factory=list, description="Generated reference videos for this scene")
    video_prompt: Optional[str] = Field(None, description="Prompt used for video generation")
    
    locked: bool = Field(False, description="Whether this asset is locked from regeneration")
    starred: bool = Field(False, description="User-starred flag for the asset library shortlist")
    status: GenerationStatus = GenerationStatus.PENDING
    generation_error: Optional[str] = Field(None, description="Recoverable image generation failure detail")
    director_review_required: bool = False
    director_profile_revision: Optional[int] = None
    director_profile_hash: Optional[str] = None
    generation_lineage: Optional[ArtifactLineage] = None

class Prop(BaseModel):
    id: str = Field(..., description="Unique identifier for the prop")
    asset_revision: int = Field(0, ge=0)
    asset_revisions: List[AssetRevision] = Field(default_factory=list)
    owner_user_id: Optional[str] = Field(None, description="Owner when stored in the personal asset library")
    owner_profile_id: Optional[str] = Field(None, description="Profile owner when stored in the personal asset library")
    name: str = Field(..., description="Name of the object")
    description: str = Field(..., description="Visual description of the object")
    asset_design: Dict[str, Any] = Field(
        default_factory=lambda: {"design_draft": {}, "design_revisions": []},
        description="Editable prop design draft and user-confirmed design revisions",
    )
    video_url: Optional[str] = None
    audio_url: Optional[str] = None
    sfx_url: Optional[str] = None
    bgm_url: Optional[str] = None
    image_url: Optional[str] = Field(None, description="URL of the generated prop image (Legacy)")
    image_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="Prop image asset container")
    cover_variant_id: Optional[str] = Field(
        None, description="Explicit Asset Library cover variant; independent from the selected image variant."
    )
    
    # Video Assets (New for R2V)
    video_assets: List[VideoTask] = Field(default_factory=list, description="Generated reference videos for this prop")
    video_prompt: Optional[str] = Field(None, description="Prompt used for video generation")
    
    locked: bool = Field(False, description="Whether this asset is locked from regeneration")
    starred: bool = Field(False, description="User-starred flag for the asset library shortlist")
    status: GenerationStatus = GenerationStatus.PENDING
    generation_error: Optional[str] = Field(None, description="Recoverable image generation failure detail")
    director_review_required: bool = False
    director_profile_revision: Optional[int] = None
    director_profile_hash: Optional[str] = None
    generation_lineage: Optional[ArtifactLineage] = None

class StoryboardReference(BaseModel):
    """A shot-scoped visual reference prepared in Storyboard."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    kind: Literal["scene", "effect", "upload", "reference_video"] = "scene"
    url: str
    media_id: Optional[str] = Field(
        None,
        description="Owner-scoped immutable media identity; URL is only a delivery projection",
    )
    label: Optional[str] = None
    source_asset_id: Optional[str] = None
    source_variant_id: Optional[str] = None
    created_at: float = Field(default_factory=time.time)


class StoryboardReferencePackage(BaseModel):
    """Confirmed Storyboard inputs consumed by Shot Design."""
    revision: int = Field(1, ge=1)
    first_frame_url: Optional[str] = None
    first_frame_media_id: Optional[str] = None
    last_frame_url: Optional[str] = None
    last_frame_media_id: Optional[str] = None
    references: List[StoryboardReference] = Field(default_factory=list)
    asset_revision_pins: List[AssetRevisionPin] = Field(default_factory=list)
    confirmed: bool = False
    updated_at: float = Field(default_factory=time.time)


class ShotVisualPreset(BaseModel):
    """Reusable snapshot of one reviewed shot's structured visual settings."""
    id: str = Field(default_factory=lambda: f"visual_preset_{uuid.uuid4().hex[:10]}")
    name: str = Field(..., min_length=1, max_length=120)
    scene_id: str = Field(..., min_length=1)
    source_frame_id: Optional[str] = None
    source_asset_id: Optional[str] = None
    source_variant_id: Optional[str] = None
    source_media_id: Optional[str] = None
    source_asset_revision: Optional[int] = Field(None, ge=1)
    source_scope: Optional[Literal["project", "series", "global"]] = None
    source_scene_revision: Optional[int] = Field(None, ge=1)
    visual_design: Dict[str, Any] = Field(default_factory=dict)
    compiled_prompt: str = Field("", max_length=12000)
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


class ShotVisualDesignSnapshot(BaseModel):
    """Current frame-owned copy after a visual preset is applied."""
    visual_design: Dict[str, Any] = Field(default_factory=dict)
    compiled_prompt: str = Field("", max_length=12000)
    source_preset_id: Optional[str] = None
    source_asset_id: Optional[str] = None
    source_frame_id: Optional[str] = None
    source_variant_id: Optional[str] = None
    source_media_id: Optional[str] = None
    source_asset_revision: Optional[int] = Field(None, ge=1)
    source_scope: Optional[Literal["project", "series", "global"]] = None
    selected_fields: List[StoryboardReferenceField] = Field(default_factory=list)
    source_scene_revision: Optional[int] = Field(None, ge=1)
    apply_mode: Optional[Literal["parameters_only", "parameters_with_reference"]] = None
    revision: int = Field(1, ge=1)
    updated_at: float = Field(default_factory=time.time)


class StoryboardConsistencyManifest(BaseModel):
    """Single frame-owned consistency snapshot shared by all asset types."""

    schema_version: Literal[1] = 1
    revision: int = Field(1, ge=1)
    confirmed: bool = False
    scene_id: Optional[str] = None
    character_ids: List[str] = Field(default_factory=list)
    prop_ids: List[str] = Field(default_factory=list)
    asset_revision_pins: List[AssetRevisionPin] = Field(default_factory=list)
    asset_dimensions: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    crowd_instances: List[ExtraShotInstance] = Field(default_factory=list)
    crowd_roster_snapshot: List[ExtraRosterEntry] = Field(default_factory=list)
    reference_package_revision: Optional[int] = Field(None, ge=1)
    reference_visual_projection: Optional[StoryboardReferenceProjectionSnapshot] = None
    shot_visual_design: Optional[ShotVisualDesignSnapshot] = None
    structured_shot_fields: Dict[str, Any] = Field(default_factory=dict)
    prompt: Optional[str] = None
    prompt_hash: Optional[str] = None
    created_at: float = Field(default_factory=time.time)


class StoryboardFrame(BaseModel):
    id: str = Field(..., description="Unique identifier for the frame")
    owner_user_id: Optional[str] = Field(None, description="Authenticated user owner")
    owner_profile_id: Optional[str] = Field(None, description="Authenticated profile owner")
    director_review_required: bool = Field(False, description="Frame predates the confirmed director profile")
    director_profile_revision: Optional[int] = None
    director_profile_hash: Optional[str] = None
    generation_lineage: Optional[ArtifactLineage] = None
    scene_id: str = Field(..., description="Reference to the Scene ID")
    spatial_constraints: Optional[ShotSpatialConstraints] = None
    shot_id: Optional[str] = Field(None, description="Optional confirmed shooting-plan shot ID")
    director_shot_context: Optional[Dict[str, Any]] = Field(
        None,
        description="Server-projected read-only context from the confirmed shooting-plan shot",
    )
    reference_visual_projection: Optional[StoryboardReferenceProjectionSnapshot] = Field(
        None,
        description="Creator-confirmed bounded structured context from the selected reference",
    )
    character_ids: List[str] = Field(default_factory=list, description="List of Character IDs present in the frame")
    character_use_ids: Dict[str, str] = Field(
        default_factory=dict,
        description="Explicit project-character ID to confirmed episode use ID for this shot",
    )
    prop_ids: List[str] = Field(default_factory=list, description="List of Prop IDs present in the frame")
    crowd_instances: List[ExtraShotInstance] = Field(
        default_factory=list, description="Shot-scoped references to reusable extras or crowd templates"
    )
    
    # Legacy fields (kept for compatibility)
    action_description: str = Field("", description="What is happening in this frame (Legacy, use character_acting)")
    facial_expression: Optional[str] = Field(None, description="Specific facial expression")
    dialogue: Optional[str] = Field(None, description="Dialogue text content")
    speaker: Optional[str] = Field(None, description="Name of the speaker")
    
    # === NEW: Visual Atoms (Storyboard Dramatization v2) ===
    visual_atmosphere: Optional[str] = Field(None, description="Environment atmosphere: lighting, mood, volumetric effects")
    character_acting: Optional[str] = Field(None, description="Character performance: expression, body language, micro-details")
    key_action_physics: Optional[str] = Field(None, description="Key action with physics: deformation, texture, motion details")
    
    # === Camera Parameters ===
    shot_size: Optional[str] = Field(None, description="Shot size: 特写/近景/中景/全景/远景")
    camera_angle: str = Field("Medium Shot", description="Camera angle/shot type (Legacy)")
    camera_movement: Optional[str] = Field(None, description="Camera movement")
    composition: Optional[str] = Field(None, description="Visual composition guide")
    atmosphere: Optional[str] = Field(None, description="Mood of this specific shot (Legacy, use visual_atmosphere)")
    
    # Composition Data (JSON structure for canvas)
    composition_data: Optional[Dict[str, Any]] = Field(None, description="JSON data representing the canvas composition")
    reference_package: StoryboardReferencePackage = Field(
        default_factory=StoryboardReferencePackage,
        description="Confirmed shot-scoped Storyboard references consumed by Shot Design",
    )
    shot_visual_design: Optional[ShotVisualDesignSnapshot] = Field(
        None,
        description="Frame-owned structured visual design snapshot and preset provenance",
    )
    consistency_manifest: Optional[StoryboardConsistencyManifest] = Field(
        None,
        description="Canonical frame-owned structured consistency layer for assets and shot design",
    )

    # === Storyboard Schema v2: Rich frame fields ===
    duration: Optional[int] = Field(None, description="建议时长（秒）")
    shot_structure: Literal["auto", "single", "multi"] = Field(
        "auto", description="视频镜头结构：自动判断、单一连续镜头或同一任务内多镜头"
    )
    visual_description: Optional[str] = Field(None, description="画面描述：环境氛围 + 角色表演 + 物理动作的综合自然语言描述")
    dialogue_structured: Optional[DialogueStructured] = Field(None, description="结构化对白（speaker + line + emotion + delivery）")
    camera_movement_structured: Optional[CameraMovementData] = Field(None, description="结构化运镜（primary + secondary + speed + description）")
    blocking: Optional[Blocking] = Field(None, description="空间站位")
    audio_note: Optional[AudioNote] = Field(None, description="音效/环境音标注")
    lighting: Optional[LightingData] = Field(None, description="光影方向与质感")
    transition_hint: Optional[str] = Field(None, description="与下一帧的转场方式")
    assembled_prompt: Optional[str] = Field(None, description="由 visual_description + 结构化字段自动拼装的最终 prompt（只读）")
    rich_refinement_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied rich-frame field proposals with source snapshot"
    )
    micro_expression_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied shot-scoped micro-expression proposal"
    )
    camera_movement_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied model-independent camera movement proposal"
    )
    static_framing_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied model-independent static framing proposal"
    )
    shot_field_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied model-independent proposal for existing shot controls"
    )
    micro_expression_timing: List[Dict[str, Any]] = Field(
        default_factory=list, description="Creator-accepted performance timing by character"
    )
    move_ref: Optional[str] = Field(None, description="Confirmed character-performance move dictionary reference")
    move_variant: Optional[str] = Field(None, description="Current-shot variation of the referenced move")
    performance_moves: List[Dict[str, Any]] = Field(default_factory=list, description="Per-character confirmed performance move references")

    # === Prompts ===
    # Per-shot art-direction overrides.  Empty values inherit the project's
    # global style configuration; populated values replace the corresponding
    # global positive/negative prompt or add scene-specific lighting.
    style_prompt_override: Optional[str] = Field(
        None,
        description="本镜头风格覆盖；为空时继承项目全局正向风格提示词",
    )
    lighting_override: Optional[str] = Field(
        None,
        description="本镜头光线覆盖；为空时使用全局风格的场景自适应光线",
    )
    negative_prompt_override: Optional[str] = Field(
        None,
        description="本镜头负向约束覆盖；为空时继承项目全局负向提示词",
    )
    image_prompt: Optional[str] = Field(None, description="Optimized prompt for T2I/I2I (Legacy)")
    image_prompt_cn: Optional[str] = Field(None, description="Polished Chinese prompt for user confirmation")
    image_prompt_en: Optional[str] = Field(None, description="Polished English prompt for Wan model generation")
    image_polish_source: Optional[Dict[str, Any]] = Field(
        None, description="Confirmed scene/character design revisions captured before image prompt polish"
    )
    image_polish_candidate: Optional[Dict[str, Any]] = Field(
        None, description="Unapplied bilingual image prompt polish candidate and its source snapshot"
    )
    
    image_url: Optional[str] = Field(None, description="URL of the generated storyboard image (Legacy)")
    image_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="Storyboard image asset container")
    rendered_image_url: Optional[str] = Field(None, description="URL of the high-fidelity rendered image (Legacy)")
    rendered_image_asset: Optional[ImageAsset] = Field(default_factory=ImageAsset, description="Rendered image asset container")
    
    video_prompt: Optional[str] = Field(None, description="Optimized prompt for I2V")
    video_url: Optional[str] = Field(None, description="URL of the generated video clip")
    
    audio_url: Optional[str] = Field(None, description="URL of the generated dialogue audio")
    audio_error: Optional[str] = Field(None, description="Audio generation error message")
    sfx_url: Optional[str] = Field(None, description="URL of the generated sound effect")
    # PR-3j · Stale detection for dialogue audio. text_hash combines
    # dialogue text + voice_id + instructions; UI flags audio as STALE
    # when current state hashes differently than the snapshot.
    dialogue_text_hash: Optional[str] = Field(None, description="MD5 of (dialogue|voice_id|instructions) at audio generation time")
    dialogue_voice_id: Optional[str] = Field(None, description="Voice id used to generate the current audio")
    dialogue_instructions: Optional[str] = Field(None, description="Emotion/style instructions used for the current audio")
    
    dubbed_video_url: Optional[str] = Field(None, description="URL of the video with TTS audio dubbed over original track")
    dubbed_video_task_id: Optional[str] = Field(None, description="ID of the VideoTask that was dubbed (for UI display)")
    dub_offset_ms: int = Field(0, description="Audio offset in ms for dubbing (positive = audio starts later)")
    bg_audio_url: Optional[str] = Field(None, description="Cached background audio (Demucs no_vocals) path")
    bg_audio_source_video: Optional[str] = Field(None, description="Video URL that bg_audio_url was separated from (cache key)")
    preview_video_url: Optional[str] = Field(None, description="Current preview dubbed video (temporary, not committed)")

    selected_video_id: Optional[str] = Field(None, description="ID of the selected VideoTask for this frame")
    is_video_pinned: bool = Field(False, description="True when the user has manually pinned an active video take; auto_select_latest_video skips pinned frames so newly generated takes don't overwrite a hand-picked selection")
    locked: bool = Field(False, description="Whether this frame is locked from regeneration")
    status: GenerationStatus = GenerationStatus.PENDING
    updated_at: float = Field(default_factory=time.time, description="Timestamp of last update")

    # === Storyboard R2V Workbench Persistence ===
    # These fields back the per-shot workbench panel state so it
    # survives refreshes and cross-device opens. Previously this state
    # lived only in React component state and was lost on reload.
    # All Optional with sane defaults to keep older frame records
    # round-tripping unchanged.
    workbench_tab_mode: Optional[str] = Field(
        None,
        description="Last-active R2V workbench tab: 't2i_i2v' | 'direct_r2v'",
    )
    video_generation_mode: Optional[Literal["t2v", "i2v", "first_last_frame", "r2v"]] = None
    t2i_image_urls: List[str] = Field(
        default_factory=list,
        description=(
            "Ordered history of T2I first-frame URLs for this shot "
            "(bounded FIFO, max 10). Active one indexed by t2i_selected_index."
        ),
    )
    t2i_selected_index: int = Field(
        0,
        description="Index into t2i_image_urls; the active首帧 fed into I2V.",
    )
    last_frame_image_urls: List[str] = Field(default_factory=list)
    last_frame_selected_index: int = Field(0, ge=0)
    workbench_generate_count: int = Field(
        1,
        description="Last-chosen Generate ×N batch size for this shot (1-6).",
    )
    video_model: Optional[str] = Field(None, description="Per-shot video model override")
    workbench_generate_audio: Optional[bool] = Field(
        None,
        description="Per-shot generated-audio choice; None inherits the current project/UI default",
    )
    workbench_prompt_is_optimized: bool = False
    workbench_visual_source_hash: Optional[str] = Field(
        None, description="Visual and shot-field source hash when the full workbench prompt was accepted"
    )
    workbench_material_references: List[AssetLibraryReference] = Field(default_factory=list, max_length=10)
    workbench_reference_variant_ids: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Explicit per-shot image variant selections keyed by semantic asset ID",
    )
    workbench_pose_reference_variant_ids: Dict[str, List[str]] = Field(
        default_factory=dict,
        description="Ordered per-shot pose reference variant IDs keyed by semantic asset ID",
    )
    workbench_director_snapshot_media_id: Optional[str] = Field(
        None,
        description="Durable media ID for the shot's 3D director snapshot",
    )
    # Issue 16 — final take selection. Set in Assembly (per the chosen take
    # from this frame's video_tasks), read by Storyboard's ShotCard top
    # preview to display the canonical "this is the version that ships"
    # output. None = no explicit pick yet → ShotCard preview falls back to
    # latest starred / latest completed / first frame.
    final_take_id: Optional[str] = Field(
        None,
        description="Task ID of the chosen final take for this frame (singular). Set in Assembly stage; read by Storyboard.",
    )

class CustomVoice(BaseModel):
    """PR-3h/i — User-created custom voice (clone or design).

    Lives on Series.custom_voices[] (Q16.1 推荐: per-series 共享池).
    The picker modal's 我的复刻/我的设计 tabs read from this list.

    For clones: source_audio_url retains the original upload reference for
    later re-clone or audit; voice_prompt is None.
    For designs (PR-3i): voice_prompt retains the description for iteration;
    source_audio_url is None.
    """
    id: str = Field(..., description="voice_id returned by dashscope customization API")
    label: str = Field(..., description="User-given display name (e.g. '林墨真人声')")
    origin: str = Field(..., description="'clone' (PR-3h) | 'design' (PR-3i)")
    target_model: str = Field(
        "cosyvoice-v3.5-plus",
        description="Speech-synth model the voice was bound to at creation time. Required for /voice/preview model override because custom voice_id is NOT in static VOICES registry.",
    )
    family: str = Field("cosyvoice", description="'cosyvoice' | 'qwen3' — for picker UI filtering")
    created_at: float = Field(default_factory=time.time)
    source_audio_url: Optional[str] = Field(None, description="Clone only: original upload URL")
    voice_prompt: Optional[str] = Field(None, description="Design only: prompt used to generate (≤500 chars)")


class ModelSettings(BaseModel):
    """Model selection settings for different generation stages"""
    t2i_model: str = Field(_DEFAULT_MODEL_SETTINGS.t2i_model, description="Text-to-Image model for Assets")
    i2i_model: str = Field(_DEFAULT_MODEL_SETTINGS.i2i_model, description="Image-to-Image model for Storyboard")
    image_model: str = Field(_DEFAULT_MODEL_SETTINGS.image_model, description="Image generation model (T2I+I2I unified)")
    i2v_model: str = Field(_DEFAULT_MODEL_SETTINGS.i2v_model, description="Image-to-Video model for Motion")
    r2v_model: str = Field(
        _DEFAULT_MODEL_SETTINGS.r2v_model,
        description="Reference-to-Video default for the project. Used by Storyboard's R2V tab as the initial picker value; per-storyboard override still wins.",
    )
    character_aspect_ratio: str = Field("9:16", description="Aspect ratio for Characters (9:16, 16:9, 1:1)")
    scene_aspect_ratio: str = Field("16:9", description="Aspect ratio for Scenes (9:16, 16:9, 1:1)")
    prop_aspect_ratio: str = Field("1:1", description="Aspect ratio for Props (9:16, 16:9, 1:1)")
    storyboard_aspect_ratio: str = Field("16:9", description="Aspect ratio for Storyboard (9:16, 16:9, 1:1)")


DirectorEvidenceStatus = Literal["explicit", "interpretation", "uncertain", "conflicted"]


_DIRECTOR_EVIDENCE_STATUSES = {"explicit", "interpretation", "uncertain", "conflicted"}


def _normalize_director_evidence_status(value: Any) -> tuple[Any, str | None]:
    """Keep model results usable while retaining non-canonical labels.

    Evidence status is a display/classification vocabulary, not a semantic
    gate. A model may introduce a useful label such as ``summary_supported``
    or another non-empty status. Treat those labels as interpretation-layer
    output for the strict contract and preserve the original in
    ``evidence_status_raw``. Never upgrade an unknown label to ``explicit``.
    """
    if value in _DIRECTOR_EVIDENCE_STATUSES:
        return value, None
    if isinstance(value, str) and value.strip():
        return "interpretation", value.strip()
    return "interpretation", None


class _DirectorStoryMapModel(BaseModel):
    """Strict nested contract for the visual, versioned story map."""
    model_config = ConfigDict(extra="forbid")


class DirectorStoryPerson(_DirectorStoryMapModel):
    person_id: str = Field(..., min_length=1, max_length=120)
    display_name: str = Field(..., min_length=1, max_length=160)
    variant_character_ids: List[str] = Field(default_factory=list, max_length=40)


class DirectorStoryEvent(_DirectorStoryMapModel):
    event_id: str = Field(..., min_length=1, max_length=120)
    order: int = Field(0, ge=0)
    title: str = Field("", max_length=180)
    description: str = Field("", max_length=3000)
    character_ids: List[str] = Field(default_factory=list, max_length=20)
    character_refs: List[str] = Field(default_factory=list, max_length=40)
    unresolved_character_refs: List[str] = Field(default_factory=list, max_length=20)
    dramatic_function: str = Field("", max_length=1200)
    source_fact_ids: List[str] = Field(default_factory=list, max_length=20)
    evidence_status: DirectorEvidenceStatus = "interpretation"
    evidence_status_raw: Optional[str] = None

    @model_validator(mode="after")
    def validate_fact_status(self):
        if len(self.source_fact_ids) != len(set(self.source_fact_ids)):
            raise ValueError("story event source_fact_ids must be unique")
        if len(self.character_ids) != len(set(self.character_ids)):
            raise ValueError("story event character_ids must be unique")
        return self


class DirectorStoryPhase(_DirectorStoryMapModel):
    phase_id: str = Field(..., min_length=1, max_length=120)
    order: int = Field(..., ge=0)
    label: str = Field("", max_length=180)
    time_anchor: str = Field("", max_length=240)
    events: List[DirectorStoryEvent] = Field(default_factory=list, max_length=100)


class DirectorRelationshipState(_DirectorStoryMapModel):
    phase_id: str = Field(..., min_length=1, max_length=120)
    # The relationship state description is optional model prose.  A model
    # may return the phase and trigger evidence without a narrative label;
    # preserve that valid structural state for later Director editing instead
    # of rejecting the complete profile.
    state: str = Field("", max_length=1200)
    trigger_event_ids: List[str] = Field(default_factory=list, max_length=40)
    source_fact_ids: List[str] = Field(default_factory=list, max_length=20)
    evidence_status: DirectorEvidenceStatus = "interpretation"
    evidence_status_raw: Optional[str] = None

    @model_validator(mode="after")
    def validate_fact_status(self):
        if len(self.source_fact_ids) != len(set(self.source_fact_ids)):
            raise ValueError("relationship state source_fact_ids must be unique")
        if len(self.trigger_event_ids) != len(set(self.trigger_event_ids)):
            raise ValueError("relationship state trigger_event_ids must be unique")
        return self


class DirectorRelationshipArc(_DirectorStoryMapModel):
    relationship_id: str = Field(..., min_length=1, max_length=120)
    person_ids: List[str] = Field(default_factory=list, max_length=2)
    person_refs: List[str] = Field(default_factory=list, max_length=20)
    unresolved_person_refs: List[str] = Field(default_factory=list, max_length=20)
    label: str = Field("", max_length=180)
    legacy_summary: str = Field("", max_length=1200)
    evidence_status: DirectorEvidenceStatus = "interpretation"
    evidence_status_raw: Optional[str] = None
    states: List[DirectorRelationshipState] = Field(default_factory=list, max_length=100)

    @model_validator(mode="before")
    @classmethod
    def normalize_model_aliases(cls, value: Any) -> Any:
        """Accept the model's common ``arc_id`` alias at every schema entrypoint.

        Director results can be validated directly as a ``DirectorProfile``
        (for example after a refinement merge), so normalization only at the
        pipeline draft boundary is insufficient.  Keep the public schema
        canonical while translating this recoverable naming difference before
        Pydantic reports a missing ``relationship_id``.
        """
        if not isinstance(value, dict):
            return value
        normalized = dict(value)
        if normalized.get("relationship_id") and normalized.get("arc_id") and normalized["relationship_id"] != normalized["arc_id"]:
            raise ValueError("relationship_id and arc_id must match when both are provided")
        if not normalized.get("relationship_id") and normalized.get("arc_id"):
            normalized["relationship_id"] = normalized["arc_id"]
        normalized.pop("arc_id", None)
        return normalized

    @model_validator(mode="after")
    def validate_pair(self):
        if len(self.person_ids) == 2 and self.person_ids[0] == self.person_ids[1]:
            raise ValueError("relationship arc must connect two different people")
        return self


class DirectorStorylineMilestone(_DirectorStoryMapModel):
    event_id: str = Field(..., min_length=1, max_length=120)
    role: Literal["setup", "progress", "turn", "reveal", "payoff", "open", "close"] = "progress"
    note: str = Field("", max_length=500)


class DirectorStoryThread(_DirectorStoryMapModel):
    thread_id: str = Field(..., min_length=1, max_length=120)
    label: str = Field("", max_length=180)
    person_ids: List[str] = Field(default_factory=list, max_length=20)
    unresolved_person_refs: List[str] = Field(default_factory=list, max_length=20)
    milestones: List[DirectorStorylineMilestone] = Field(default_factory=list, max_length=100)
    evidence_status: DirectorEvidenceStatus = "interpretation"
    evidence_status_raw: Optional[str] = None


def _director_relationship_prose_arcs(value: Any) -> Any:
    """Preserve prose-only model arcs without inventing people or phase states."""
    if not isinstance(value, list):
        return value
    used = {identifier for item in value if isinstance(item, dict)
            for identifier in (item.get('relationship_id'), item.get('arc_id'))
            if isinstance(identifier, str)}
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            result.append(item)
            continue
        base = 'arc-prose-' + hashlib.sha256(item.encode('utf-8')).hexdigest()[:20]
        relationship_id = base
        suffix = 2
        while relationship_id in used:
            relationship_id = f'{base}-{suffix}'
            suffix += 1
        used.add(relationship_id)
        result.append({'relationship_id': relationship_id, 'legacy_summary': item,
                       'person_ids': [], 'person_refs': [], 'states': [],
                       'evidence_status': 'uncertain'})
    return result


class DirectorStoryMap(_DirectorStoryMapModel):
    schema_version: Literal[1] = 1
    source_revision: int = Field(..., ge=1)
    source_revision_id: str = Field(..., min_length=1, max_length=240)
    fact_ledger_revision: Optional[int] = Field(None, ge=1)
    people: List[DirectorStoryPerson] = Field(default_factory=list, max_length=100)
    phases: List[DirectorStoryPhase] = Field(default_factory=list, max_length=80)
    relationship_arcs: List[DirectorRelationshipArc] = Field(default_factory=list, max_length=200)
    story_threads: List[DirectorStoryThread] = Field(default_factory=list, max_length=100)

    @model_validator(mode='before')
    @classmethod
    def preserve_prose_relationship_arcs(cls, value: Any) -> Any:
        if not isinstance(value, dict) or 'relationship_arcs' not in value:
            return value
        return {**value, 'relationship_arcs': _director_relationship_prose_arcs(value['relationship_arcs'])}

    @model_validator(mode="after")
    def validate_references(self):
        people_by_id = {item.person_id: item for item in self.people}
        phase_ids = [item.phase_id for item in self.phases]
        event_ids = [event.event_id for phase in self.phases for event in phase.events]
        event_ids_by_phase = {
            phase.phase_id: {event.event_id for event in phase.events}
            for phase in self.phases
        }
        if len(people_by_id) != len(self.people):
            raise ValueError("story map person IDs must be unique")
        if len(phase_ids) != len(set(phase_ids)):
            raise ValueError("story map phase IDs must be unique")
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("story map event IDs must be unique")
        if len([item.order for item in self.phases]) != len(set(item.order for item in self.phases)):
            raise ValueError("story map phase order values must be unique")

        variant_ids = {
            character_id
            for person in self.people
            for character_id in person.variant_character_ids
        }
        for phase in self.phases:
            if len([event.order for event in phase.events]) != len(set(event.order for event in phase.events)):
                raise ValueError(f"event order values must be unique in phase {phase.phase_id}")
            # Unknown model supplied IDs are moved to unresolved_character_refs
            # at the pipeline binding boundary instead of rejecting the draft.

        relationship_ids = [arc.relationship_id for arc in self.relationship_arcs]
        if len(relationship_ids) != len(set(relationship_ids)):
            raise ValueError("story map relationship IDs must be unique")
        for arc in self.relationship_arcs:
            state_phases = [state.phase_id for state in arc.states]
            if len(state_phases) != len(set(state_phases)):
                raise ValueError(f"relationship {arc.relationship_id} has duplicate states for a phase")
            for state in arc.states:
                if state.phase_id not in phase_ids:
                    raise ValueError(f"relationship {arc.relationship_id} references an unknown phase")
                if not set(state.trigger_event_ids).issubset(event_ids_by_phase[state.phase_id]):
                    raise ValueError(
                        f"relationship {arc.relationship_id} references a trigger event outside its phase"
                    )

        thread_ids = [thread.thread_id for thread in self.story_threads]
        if len(thread_ids) != len(set(thread_ids)):
            raise ValueError("story map thread IDs must be unique")
        for thread in self.story_threads:
            if any(milestone.event_id not in event_ids for milestone in thread.milestones):
                raise ValueError(f"story thread {thread.thread_id} references an unknown event")

        fact_ids = [
            fact_id
            for phase in self.phases
            for event in phase.events
            for fact_id in event.source_fact_ids
        ] + [
            fact_id
            for arc in self.relationship_arcs
            for state in arc.states
            for fact_id in state.source_fact_ids
        ]
        if fact_ids and self.fact_ledger_revision is None:
            raise ValueError("story map fact references require a fact ledger revision")
        return self


class DirectorProfile(BaseModel):
    """Confirmed narrative direction carried into downstream generation."""
    creative_skill_run: List[Dict[str, str]] = Field(default_factory=list, max_length=12)
    setting: Dict[str, Any] = Field(default_factory=dict)
    timeline: List[Dict[str, Any]] = Field(default_factory=list)
    relationships: List[Dict[str, Any]] = Field(default_factory=list)
    key_events: List[Dict[str, Any]] = Field(default_factory=list)
    emotional_arc: str = ""
    pacing: str = ""
    visual_language: str = ""
    performance_direction: str = ""
    dialogue_direction: str = ""
    sound_direction: str = ""
    continuity_constraints: List[str] = Field(default_factory=list)
    prohibitions: List[str] = Field(default_factory=list)
    unresolved_questions: List[str] = Field(default_factory=list)
    sample_plan: List[Dict[str, Any]] = Field(default_factory=list)
    execution_summary: str = Field(
        "",
        max_length=DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS,
        description=(
            "Bounded, source-grounded direction for downstream storyboard and "
            "asset prompts. The full profile remains the audit/edit source."
        ),
    )
    scene_summaries: List[Dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Compact scene-local continuity memory. Each entry should identify "
            "a source scene marker and its local summary/state transition."
        ),
    )
    canon_state: Dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Source-linked, versioned story facts used to prevent cross-scene "
            "drift. This is an editable/auditable ledger, not a semantic proof."
        ),
    )
    story_map: Optional[DirectorStoryMap] = Field(
        None,
        description=(
            "Phase/event/relationship-state story structure for the visual Director editor. "
            "Legacy timeline and relationships remain readable but are not migrated into this field automatically."
        ),
    )
    revision: int = Field(1, ge=1)
    content_hash: str = ""
    confirmed_at: float = 0.0


class DirectorProfileRevision(BaseModel):
    """Immutable, user-reviewable snapshot of a confirmed Director profile.

    The active profile remains embedded in ``ArtDirection`` for backwards
    compatibility; this archive is the durable review surface for restoring or
    comparing decisions made during Director editing.
    """

    revision: int = Field(..., ge=1)
    content_hash: str = Field(..., min_length=1)
    profile: DirectorProfile
    confirmed_at: float = Field(..., ge=0)
    source: Literal["user_apply", "migration"] = "user_apply"


class _DirectorShootingPlanModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DirectorPlanDialogueLine(_DirectorShootingPlanModel):
    speaker: str = Field("", max_length=120)
    line: str = Field("", max_length=1200)


class DirectorPlanLighting(_DirectorShootingPlanModel):
    key_source: str = Field("", max_length=240)
    color_tone: str = Field("", max_length=160)
    contrast: str = Field("", max_length=240)
    practical_sources: List[str] = Field(default_factory=list, max_length=12)


class DirectorPlanLightingBaseline(_DirectorShootingPlanModel):
    place_continuity_id: str = Field(..., min_length=1, max_length=120)
    time_continuity_id: str = Field(..., min_length=1, max_length=120)
    story_time: str = Field("", max_length=160)
    daylight_phase: str = Field("", max_length=120)
    weather: str = Field("", max_length=160)
    shadow_direction: str = Field("", max_length=160)
    lighting: DirectorPlanLighting = Field(default_factory=DirectorPlanLighting)


class DirectorPlanCastBinding(_DirectorShootingPlanModel):
    person_id: str = Field(..., min_length=1, max_length=120)
    era_variant_id: Optional[str] = Field(None, max_length=120)
    scene_look_id: Optional[str] = Field(None, max_length=120)
    continuity_state: Dict[str, Any] = Field(default_factory=dict)
    binding_status: Literal["unresolved", "suggested", "selected", "confirmed"] = "unresolved"


class DirectorPlanSceneBinding(_DirectorShootingPlanModel):
    scene_asset_id: Optional[str] = Field(None, max_length=120)
    interior_exterior: Optional[Literal["interior", "exterior", "mixed"]] = None
    time_of_day: Optional[str] = Field(None, max_length=80)
    season: Optional[str] = Field(None, max_length=80)
    weather: Optional[str] = Field(None, max_length=160)
    binding_status: Literal["unresolved", "suggested", "selected", "confirmed"] = "unresolved"


class DirectorPlanPropBinding(_DirectorShootingPlanModel):
    prop_id: str = Field(..., min_length=1, max_length=120)
    state: str = Field("present", max_length=120)
    binding_status: Literal["unresolved", "suggested", "selected", "confirmed"] = "unresolved"


class DirectorInformationDesign(BaseModel):
    """Proposed disclosure arrangement; adopted only with its enclosing plan."""
    model_config = ConfigDict(extra="forbid")
    audience_question: str = Field("", max_length=600)
    audience_knows: str = Field("", max_length=600)
    character_knows: str = Field("", max_length=600)
    withhold: str = Field("", max_length=600)
    presentation: str = Field("", max_length=1000)
    source_event_ids: List[str] = Field(default_factory=list, max_length=20)
    reveal_event_ids: List[str] = Field(default_factory=list, max_length=20)
    payoff_event_ids: List[str] = Field(default_factory=list, max_length=20)
    evidence_status: Literal["source_linked", "needs_review"] = "needs_review"

    @model_validator(mode="after")
    def validate_source_link(self):
        if self.evidence_status == "source_linked" and not self.source_event_ids:
            raise ValueError("source_linked information design requires source_event_ids")
        return self


class DirectorPlanShot(_DirectorShootingPlanModel):
    information_design: Optional[DirectorInformationDesign] = None
    shot_id: str = Field(..., min_length=1, max_length=120)
    order: int = Field(..., ge=0)
    title: str = Field("", max_length=180)
    visual_intent: str = Field("", max_length=2400)
    director_effect: str = Field("", max_length=2400)
    performance_action: str = Field("", max_length=2400)
    action_physics: str = Field("", max_length=1800)
    shot_size: str = Field("", max_length=64)
    camera_angle: str = Field("", max_length=120)
    composition: str = Field("", max_length=1200)
    camera_movement: str = Field("", max_length=500)
    lighting: DirectorPlanLighting = Field(default_factory=DirectorPlanLighting)
    lighting_override_reason: str = Field("", max_length=500)
    lighting_override_selected: bool = False
    duration_seconds: Optional[int] = Field(None, ge=1, le=30)
    dialogue: List[DirectorPlanDialogueLine] = Field(default_factory=list, max_length=20)
    ambient_sound: str = Field("", max_length=1000)
    character_ids: List[str] = Field(default_factory=list, max_length=20)
    prop_ids: List[str] = Field(default_factory=list, max_length=20)
    cast_bindings: List[DirectorPlanCastBinding] = Field(default_factory=list, max_length=20)
    scene_binding: Optional[DirectorPlanSceneBinding] = None
    prop_bindings: List[DirectorPlanPropBinding] = Field(default_factory=list, max_length=20)
    crowd_instances: List[ExtraShotInstance] = Field(
        default_factory=list, max_length=40,
        description="Shot-scoped fixed extras or crowd templates; placement remains Storyboard-owned after handoff",
    )
    unresolved_entity_refs: List[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def validate_character_ids(self):
        if len(self.character_ids) != len(set(self.character_ids)):
            raise ValueError("shooting-plan shot character IDs must be unique")
        if len(self.prop_ids) != len(set(self.prop_ids)):
            raise ValueError("shooting-plan shot prop IDs must be unique")
        person_ids = [item.person_id for item in self.cast_bindings]
        prop_binding_ids = [item.prop_id for item in self.prop_bindings]
        if len(person_ids) != len(set(person_ids)):
            raise ValueError("shooting-plan cast binding person IDs must be unique")
        if len(prop_binding_ids) != len(set(prop_binding_ids)):
            raise ValueError("shooting-plan prop binding IDs must be unique")
        return self


class DirectorPlanBeat(_DirectorShootingPlanModel):
    beat_id: str = Field(..., min_length=1, max_length=120)
    order: int = Field(..., ge=0)
    title: str = Field("", max_length=180)
    dramatic_purpose: str = Field("", max_length=1200)
    emotional_change: str = Field("", max_length=1000)
    duration_seconds: Optional[int] = Field(None, ge=1, le=300)
    keep_with_next: bool = False
    source_chunk_refs: List[str] = Field(default_factory=list, max_length=160)
    story_event_ids: List[str] = Field(default_factory=list, max_length=40)
    shots: List[DirectorPlanShot] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_ids_and_orders(self):
        if len(self.story_event_ids) != len(set(self.story_event_ids)):
            raise ValueError("shooting-plan beat story event IDs must be unique")
        if len(self.source_chunk_refs) != len(set(self.source_chunk_refs)):
            raise ValueError("shooting-plan beat source chunk refs must be unique")
        shot_ids = [shot.shot_id for shot in self.shots]
        shot_orders = [shot.order for shot in self.shots]
        if len(shot_ids) != len(set(shot_ids)) or len(shot_orders) != len(set(shot_orders)):
            raise ValueError("shooting-plan shot IDs and order values must be unique within a beat")
        if shot_orders != list(range(len(self.shots))):
            raise ValueError("shooting-plan shots must use contiguous zero-based order values")
        return self


class DirectorPlanScene(_DirectorShootingPlanModel):
    scene_id: str = Field(..., min_length=1, max_length=120)
    scene_asset_id: Optional[str] = Field(None, max_length=120)
    order: int = Field(..., ge=0)
    scene_ref: str = Field("", max_length=240)
    heading: str = Field("", max_length=240)
    location: str = Field("", max_length=240)
    time_anchor: str = Field("", max_length=160)
    place_continuity_id: Optional[str] = Field(None, max_length=120)
    time_continuity_id: Optional[str] = Field(None, max_length=120)
    continues_previous_scene: bool = False
    continuity_in: str = Field("", max_length=1200)
    continuity_out: str = Field("", max_length=1200)
    duration_seconds: Optional[int] = Field(None, ge=1, le=1800)
    environment_atmosphere: str = Field("", max_length=1600)
    unresolved_questions: List[str] = Field(default_factory=list, max_length=20)
    source_chunk_refs: List[str] = Field(default_factory=list, max_length=160)
    prop_ids: List[str] = Field(default_factory=list, max_length=40)
    beats: List[DirectorPlanBeat] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def validate_ids_and_orders(self):
        if len(self.source_chunk_refs) != len(set(self.source_chunk_refs)):
            raise ValueError("shooting-plan scene source chunk refs must be unique")
        beat_ids = [beat.beat_id for beat in self.beats]
        beat_orders = [beat.order for beat in self.beats]
        if len(beat_ids) != len(set(beat_ids)) or len(beat_orders) != len(set(beat_orders)):
            raise ValueError("shooting-plan beat IDs and order values must be unique within a scene")
        if beat_orders != list(range(len(self.beats))):
            raise ValueError("shooting-plan beats must use contiguous zero-based order values")
        if len(self.prop_ids) != len(set(self.prop_ids)):
            raise ValueError("shooting-plan scene prop IDs must be unique")
        return self


class DirectorShootingPlan(_DirectorShootingPlanModel):
    creative_skill_run: List[Dict[str, str]] = Field(default_factory=list, max_length=12)
    schema_version: Literal[1] = 1
    source_revision: int = Field(..., ge=1)
    source_revision_id: str = Field("", max_length=240)
    director_profile_revision: int = Field(..., ge=1)
    director_profile_hash: str = Field(..., min_length=1, max_length=128)
    effective_style_hash: str = Field(..., min_length=1, max_length=128)
    scenes: List[DirectorPlanScene] = Field(default_factory=list, max_length=160)
    lighting_baselines: List[DirectorPlanLightingBaseline] = Field(default_factory=list, max_length=160)
    unresolved_questions: List[str] = Field(default_factory=list, max_length=80)
    generated_at: Optional[float] = Field(None, ge=0)

    @model_validator(mode="after")
    def validate_ids_and_orders(self):
        scene_ids = [scene.scene_id for scene in self.scenes]
        scene_orders = [scene.order for scene in self.scenes]
        beat_ids = [beat.beat_id for scene in self.scenes for beat in scene.beats]
        shot_ids = [shot.shot_id for scene in self.scenes for beat in scene.beats for shot in beat.shots]
        if len(scene_ids) != len(set(scene_ids)) or len(scene_orders) != len(set(scene_orders)):
            raise ValueError("shooting-plan scene IDs and order values must be unique")
        if scene_orders != list(range(len(self.scenes))):
            raise ValueError("shooting-plan scenes must use contiguous zero-based order values")
        if len(beat_ids) != len(set(beat_ids)):
            raise ValueError("shooting-plan beat IDs must be unique")
        if len(shot_ids) != len(set(shot_ids)):
            raise ValueError("shooting-plan shot IDs must be unique")
        baseline_keys = [(item.place_continuity_id, item.time_continuity_id)
                         for item in self.lighting_baselines]
        if len(baseline_keys) != len(set(baseline_keys)):
            raise ValueError("shooting-plan lighting baselines must have unique place/time pairs")
        return self


class DirectorPlanAssetIdentity(BaseModel):
    asset_type: Literal["character", "scene", "prop"]
    asset_id: str
    name: str
    description: str = ""


class DirectorShootingPlanRevision(BaseModel):
    revision: int = Field(..., ge=1)
    content_hash: str = Field(..., min_length=1)
    plan: DirectorShootingPlan
    asset_identities: List[DirectorPlanAssetIdentity] = Field(default_factory=list)
    user_title: str = Field("", max_length=160)
    summary: str = Field("", max_length=1000)
    confirmed_at: float = Field(..., ge=0)


class EpisodeVisualSceneContext(BaseModel):
    scene_id: str
    scene_asset_id: Optional[str] = None
    plan_scene_asset_id: Optional[str] = None
    scene_ref: str = ""
    source_chunk_refs: List[str] = Field(default_factory=list)
    location: str = ""
    time_anchor: str = ""
    continuity_in: str = ""
    continuity_out: str = ""
    place_continuity_id: Optional[str] = None
    time_continuity_id: Optional[str] = None
    interior_exterior: Optional[str] = None
    time_of_day: Optional[str] = None
    season: Optional[str] = None
    weather: Optional[str] = None
    atmosphere: str = ""
    prop_ids: List[str] = Field(default_factory=list)


class EpisodeVisualCharacterContext(BaseModel):
    person_id: str
    person_label: Optional[str] = None
    character_asset_ids: List[str] = Field(default_factory=list)
    era_variant_id: Optional[str] = None
    scene_look_id: Optional[str] = None
    continuity_state: Dict[str, Any] = Field(default_factory=dict)
    scene_ids: List[str] = Field(default_factory=list)
    shot_ids: List[str] = Field(default_factory=list)


class EpisodeVisualPropContext(BaseModel):
    prop_id: str
    plan_prop_id: Optional[str] = None
    state: str = "present"
    scene_ids: List[str] = Field(default_factory=list)
    shot_ids: List[str] = Field(default_factory=list)


class EpisodeVisualShotContext(BaseModel):
    information_design: Optional[DirectorInformationDesign] = None
    scene_id: str
    beat_id: str
    shot_id: str
    source_chunk_refs: List[str] = Field(default_factory=list)
    scene_asset_id: Optional[str] = None
    plan_scene_asset_id: Optional[str] = None
    character_ids: List[str] = Field(default_factory=list)
    person_ids: List[str] = Field(default_factory=list)
    prop_ids: List[str] = Field(default_factory=list)
    crowd_instances: List[ExtraShotInstance] = Field(default_factory=list)
    visual_intent: str = ""
    director_effect: str = ""
    performance_action: str = ""
    action_physics: str = ""
    shot_size: str = ""
    camera_angle: str = ""
    composition: str = ""
    camera_movement: str = ""
    duration_seconds: Optional[int] = None
    dialogue: List[Dict[str, str]] = Field(default_factory=list)
    ambient_sound: str = ""
    lighting: Dict[str, Any] = Field(default_factory=dict)
    place_continuity_id: Optional[str] = None
    time_continuity_id: Optional[str] = None
    lighting_override_reason: str = ""


class EpisodeVisualContext(BaseModel):
    """Bounded, server-projected visual handoff from a confirmed shooting plan."""
    schema_version: Literal[1] = 1
    source_revision: int
    source_revision_id: str = ""
    director_profile_revision: int
    shooting_plan_revision: int
    shooting_plan_hash: str
    context_status: Literal["complete", "partial"] = "complete"
    lighting_baselines: List[DirectorPlanLightingBaseline] = Field(default_factory=list)
    scenes: List[EpisodeVisualSceneContext] = Field(default_factory=list)
    characters: List[EpisodeVisualCharacterContext] = Field(default_factory=list)
    props: List[EpisodeVisualPropContext] = Field(default_factory=list)
    shots: List[EpisodeVisualShotContext] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)


class EpisodeAssetBinding(BaseModel):
    """Reviewable episode asset handoff; it never contains provider media URLs."""
    asset_type: Literal["character", "scene", "prop"]
    asset_id: str
    scene_ids: List[str] = Field(default_factory=list)
    shot_ids: List[str] = Field(default_factory=list)
    selected_variant_id: Optional[str] = None
    source_plan_revision: int
    source_plan_hash: str
    context_status: Literal["complete", "partial"] = "complete"
    status: Literal["suggested", "accepted", "stale"] = "suggested"


class ScriptSourceRevision(BaseModel):
    revision: int = Field(..., ge=1)
    content_hash: str = Field(..., min_length=1)
    source_revision_id: str = ""
    text: str
    created_at: float = Field(..., ge=0)

    @model_validator(mode="after")
    def set_stable_revision_id(self):
        if not self.source_revision_id:
            self.source_revision_id = f"source-r{self.revision}:{self.content_hash}"
        return self


class ScriptFactLedgerEntry(BaseModel):
    fact_id: str = Field(..., min_length=1, max_length=120)
    kind: str = Field(..., min_length=1, max_length=48)
    subject_ids: List[str] = Field(default_factory=list, max_length=12)
    phase: Optional[str] = Field(None, max_length=120)
    source_revision: int = Field(..., ge=1)
    source_revision_id: Optional[str] = Field(None, max_length=240)
    source_ranges: List[SourceRange] = Field(default_factory=list, max_length=12)
    value: Dict[str, Any] = Field(default_factory=dict)
    evidence_status: Literal["confirmed", "uncertain", "conflicted", "rejected"] = "uncertain"
    conflict_group_id: Optional[str] = Field(None, max_length=120)


class ScriptFactLedgerRevision(BaseModel):
    revision: int = Field(..., ge=1)
    source_revision: int = Field(..., ge=1)
    source_revision_id: Optional[str] = Field(None, max_length=240)
    facts: List[ScriptFactLedgerEntry] = Field(default_factory=list, max_length=500)
    confirmed_at: float = Field(..., ge=0)


class ScriptFactLedgerRevisionSummary(BaseModel):
    revision: int = Field(..., ge=1)
    source_revision: int = Field(..., ge=1)
    source_revision_id: Optional[str] = Field(None, max_length=240)
    fact_count: int = Field(..., ge=0)
    confirmed_at: float = Field(..., ge=0)


_DIRECTOR_TEXT_FIELDS = (
    "emotional_arc",
    "pacing",
    "visual_language",
    "performance_direction",
    "dialogue_direction",
    "sound_direction",
)
_DIRECTOR_OBJECT_LIST_FIELDS = (
    "timeline",
    "relationships",
    "key_events",
    "sample_plan",
)
_DIRECTOR_SCENE_SUMMARY_FIELDS = ("scene_summaries",)
_DIRECTOR_STRING_LIST_FIELDS = (
    "continuity_constraints",
    "prohibitions",
    "unresolved_questions",
)

_DIRECTOR_CANON_CATEGORIES = (
    "characters",
    "relationships",
    "world_rules",
    "timeline",
    "events",
    "open_threads",
    "conflicts",
    "uncertainties",
)
_DIRECTOR_CANON_STATUSES = {"active", "contradicted", "superseded", "uncertain"}
_DIRECTOR_CANON_ITEM_FIELDS = (
    "fact_id",
    "kind",
    "subject",
    "value",
    "source_refs",
    "source_revision",
    "status",
    "supersedes_fact_id",
)


def _director_value_as_text(value: Any) -> str:
    """Represent a JSON value as readable text without dropping structure."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        # Drafts normally come from JSON, but keep validation deterministic if
        # an in-process caller passes a non-JSON value.
        return str(value)


DIRECTOR_SCENE_SUMMARIES_MAX_ITEMS = 16
DIRECTOR_SCENE_SUMMARIES_MAX_CHARS = 6000
DIRECTOR_SCENE_REF_MAX_CHARS = 40
DIRECTOR_SCENE_SUMMARY_VALUE_MAX_CHARS = 64
DIRECTOR_SCENE_STATE_MAX_CHARS = 48


def _bounded_director_text(value: Any, limit: int) -> str:
    """Turn summary input into text with an explicit hard character bound."""
    text = _director_value_as_text(value).strip()
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _canon_state_serialized_length(state: Dict[str, Any]) -> int:
    return len(json.dumps(state, ensure_ascii=False, separators=(",", ":")))


def _canon_state_items(state: Dict[str, Any]):
    for category in _DIRECTOR_CANON_CATEGORIES:
        for index, item in enumerate(state.get(category, [])):
            yield category, index, item


def _canon_fact_id(category: str, item: Dict[str, Any]) -> str:
    """Provide a stable structural id when a model omits one.

    The id is derived only from the normalized fact payload. It is not a
    semantic identity claim; a changed value naturally receives a new id and
    can be linked to its predecessor with ``supersedes_fact_id``. The array
    position is intentionally excluded so reordering facts does not create a
    new identity on every refinement.
    """
    explicit = _bounded_director_text(item.get("fact_id"), 80)
    if explicit:
        return explicit
    seed = json.dumps(
        {
            "category": category,
            "kind": item.get("kind", ""),
            "subject": item.get("subject", ""),
            "value": item.get("value", ""),
            "source_refs": item.get("source_refs", []),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"{category}:{hashlib.sha256(seed.encode()).hexdigest()[:12]}"


def _normalize_director_canon_item(
    category: str, item: Any, index: int
) -> Dict[str, Any]:
    if not isinstance(item, dict):
        item = {"value": item}
    normalized: Dict[str, Any] = {}
    for field in ("kind", "subject", "value", "supersedes_fact_id"):
        if field in item and item[field] not in (None, "", [], {}):
            limit = {
                "kind": 48,
                "subject": 120,
                "value": 420,
                "supersedes_fact_id": 80,
            }[field]
            normalized[field] = _bounded_director_text(item[field], limit)

    refs = item.get("source_refs")
    if refs not in (None, "", [], {}):
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list):
            raise TypeError(f"canon_state.{category}.source_refs must be a list")
        normalized["source_refs"] = [
            _bounded_director_text(ref, 80)
            for ref in refs[:6]
            if _bounded_director_text(ref, 80)
        ]

    source_revision = item.get("source_revision")
    if source_revision not in (None, "", [], {}):
        try:
            source_revision = int(source_revision)
        except (TypeError, ValueError) as exc:
            raise TypeError(
                f"canon_state.{category}.source_revision must be an integer"
            ) from exc
        if source_revision > 0:
            normalized["source_revision"] = source_revision

    status = item.get("status")
    if status in _DIRECTOR_CANON_STATUSES:
        normalized["status"] = status

    normalized["fact_id"] = _canon_fact_id(category, {**item, **normalized})
    # Keep the identity first in serialized objects so compact projections are
    # still useful if a later budget pass truncates the tail of an item.
    return {
        "fact_id": normalized.pop("fact_id"),
        **normalized,
    }


def _fit_director_canon_state(
    state: Dict[str, Any],
    max_chars: int,
) -> Dict[str, Any]:
    """Bound canon state without silently changing fact meaning.

    Long values and source references are shortened first. If the envelope is
    still too large, the last normalized facts are removed; facts that remain
    keep their identity and explicit status. This is a transport projection,
    not a semantic merge.
    """
    if max_chars < 2:
        # An empty JSON object is the smallest valid object projection.
        return {}

    while _canon_state_serialized_length(state) > max_chars:
        candidates = [
            (len(item.get(field, "")), category, index, field, None)
            for category, index, item in _canon_state_items(state)
            for field in ("value", "subject", "kind", "supersedes_fact_id")
            if isinstance(item.get(field), str) and len(item[field]) > 24
        ]
        candidates.extend(
            (len(ref), category, index, "source_refs", ref_index)
            for category, index, item in _canon_state_items(state)
            for ref_index, ref in enumerate(item.get("source_refs", []))
            if isinstance(ref, str) and len(ref) > 24
        )
        if candidates:
            _, category, index, field, ref_index = max(candidates)
            item = state[category][index]
            excess = _canon_state_serialized_length(state) - max_chars
            if field == "source_refs":
                current = len(item[field][ref_index])
                target = max(1, current - max(1, excess))
                item[field][ref_index] = _bounded_director_text(
                    item[field][ref_index], target
                )
            else:
                current = len(item[field])
                target = max(1, current - max(1, excess))
                item[field] = _bounded_director_text(item[field], target)
            continue

        # At this point only fixed envelope overhead remains. Drop the newest
        # trailing fact; preserving a fact that cannot fit would violate the
        # transport contract. The semantic source remains in the editable
        # profile and can be regenerated into a later projection.
        for category in reversed(_DIRECTOR_CANON_CATEGORIES):
            items = state.get(category)
            if not items:
                continue
            items.pop()
            if not items:
                del state[category]
            break
        else:
            return {}
    return state


def normalize_director_canon_state(
    value: Any,
    *,
    max_items: int = DIRECTOR_CANON_STATE_MAX_ITEMS,
    max_chars: int = DIRECTOR_CANON_STATE_MAX_CHARS,
) -> Dict[str, Any]:
    """Normalize the source-linked canon ledger at the Director boundary.

    Only known categories and explicitly supported fields survive. The helper
    raises for malformed category/list shapes so API callers can return a
    validation error instead of silently inventing or flattening story facts.
    """
    if value in (None, "", [], {}):
        return {}
    if not isinstance(value, dict):
        raise TypeError("canon_state must be an object")

    raw_categories: Dict[str, List[Any]] = {}
    for category in _DIRECTOR_CANON_CATEGORIES:
        raw = value.get(category, [])
        if raw in (None, ""):
            raw = []
        if not isinstance(raw, list):
            raise TypeError(f"canon_state.{category} must be a list")
        raw_categories[category] = raw

    # Round-robin selection prevents one large category from starving all
    # other continuity dimensions before the character limit is reached.
    normalized: Dict[str, List[Dict[str, Any]]] = {
        category: [] for category in _DIRECTOR_CANON_CATEGORIES
    }
    for offset in range(max_items):
        added = False
        for category in _DIRECTOR_CANON_CATEGORIES:
            items = raw_categories[category]
            if offset >= len(items):
                continue
            normalized[category].append(
                _normalize_director_canon_item(category, items[offset], offset)
            )
            added = True
            if sum(len(items) for items in normalized.values()) >= max_items:
                break
        if not added or sum(len(items) for items in normalized.values()) >= max_items:
            break

    state = {category: items for category, items in normalized.items() if items}
    return _fit_director_canon_state(state, max_chars)


def merge_director_canon_state(base: Any, patch: Any) -> Dict[str, Any]:
    """Structurally merge explicit canon facts by ``fact_id``.

    A refinement may send only the category it changed. Existing categories
    therefore remain intact, while an item with the same stable id is replaced.
    New ids are appended; the server does not infer that an old fact is false.
    Callers can express that relationship with ``status`` and
    ``supersedes_fact_id``.
    """
    merged = normalize_director_canon_state(base or {})
    incoming = normalize_director_canon_state(patch or {})
    for category, items in incoming.items():
        existing = merged.setdefault(category, [])
        by_id = {item.get("fact_id"): index for index, item in enumerate(existing)}
        for item in items:
            fact_id = item.get("fact_id")
            if fact_id in by_id:
                existing[by_id[fact_id]] = item
            else:
                by_id[fact_id] = len(existing)
                existing.append(item)
    return _fit_director_canon_state(merged, DIRECTOR_CANON_STATE_MAX_CHARS)


def build_director_canon_state(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Return the compact canon projection for downstream consumers."""
    return normalize_director_canon_state(
        profile.get("canon_state", {}),
        max_items=DIRECTOR_CANON_EXECUTION_MAX_ITEMS,
        max_chars=DIRECTOR_CANON_EXECUTION_MAX_CHARS,
    )


def build_director_execution_summary(profile: Dict[str, Any]) -> str:
    """Return the bounded downstream projection for a Director profile.

    A model-produced ``execution_summary`` is preferred.  Older persisted
    profiles do not have that field, so the compatibility projection keeps the
    most useful constraints and direction fields under the same hard bound.
    This helper is deliberately deterministic; it is not presented as a
    semantic replacement for a model-generated summary.
    """
    existing = profile.get("execution_summary")
    current_edit_sections = (
        ("SETTING", profile.get("setting"), 300),
        ("TIMELINE", profile.get("timeline"), 400),
        ("GUARDRAILS", {
            field: profile.get(field)
            for field in _DIRECTOR_STRING_LIST_FIELDS
            if profile.get(field)
        }, 700),
    )
    current_edits = []
    for label, value, limit in current_edit_sections:
        if value not in (None, "", [], {}):
            current_edits.append(f"{label}: {_bounded_director_text(value, limit)}")
    if isinstance(existing, str) and existing.strip():
        if not current_edits:
            return _bounded_director_text(existing, DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS)
        existing = existing.split("\nCURRENT_DIRECTOR_EDITS:", 1)[0].rstrip()
        suffix = "\nCURRENT_DIRECTOR_EDITS: " + "\n".join(current_edits)
        available = max(256, DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS - len(suffix))
        return _bounded_director_text(existing, available) + suffix

    sections = (
        ("SETTING", profile.get("setting"), 300),
        ("TIMELINE", profile.get("timeline"), 400),
        ("RELATIONSHIPS", profile.get("relationships"), 400),
        ("KEY_EVENTS", profile.get("key_events"), 550),
        (
            "DIRECTION",
            {
                field: profile.get(field)
                for field in _DIRECTOR_TEXT_FIELDS
                if profile.get(field)
            },
            700,
        ),
        (
            "GUARDRAILS",
            {
                field: profile.get(field)
                for field in _DIRECTOR_STRING_LIST_FIELDS
                if profile.get(field)
            },
            700,
        ),
        ("SAMPLE_PLAN", profile.get("sample_plan"), 500),
    )
    rendered = []
    for label, value, limit in sections:
        if value in (None, "", [], {}):
            continue
        rendered.append(f"{label}: {_bounded_director_text(value, limit)}")
    return _bounded_director_text(
        "\n".join(rendered), DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS
    )


def build_episode_readable_summary(profile: "DirectorProfile | Dict[str, Any]") -> Optional[str]:
    """Project confirmed story events for readers without execution-only fields."""
    raw = profile.model_dump() if isinstance(profile, DirectorProfile) else profile
    events = []
    def event_order(item: Any) -> int:
        value = item.get("order", 0) if isinstance(item, dict) else 0
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0
    story_map = raw.get("story_map") or {}
    if isinstance(story_map, dict):
        for phase in sorted(story_map.get("phases") or [], key=event_order):
            for event in sorted(phase.get("events") or [], key=event_order):
                if isinstance(event, dict):
                    events.append(event.get("description") or event.get("title"))
    if not events:
        for item in sorted(raw.get("timeline") or [], key=event_order):
            if isinstance(item, dict):
                events.append(next((item[key] for key in ("event", "description", "change", "summary")
                                    if isinstance(item.get(key), str) and item[key].strip()), None))
    if not events:
        for item in raw.get("key_events") or []:
            if isinstance(item, dict):
                events.append(next((item[key] for key in ("event", "description", "summary", "function")
                                    if isinstance(item.get(key), str) and item[key].strip()), None))
    sentences = [value.strip().rstrip("。.!！") for value in events if isinstance(value, str) and value.strip()]
    if not sentences:
        return None
    setting = raw.get("setting") or {}
    setting = setting if isinstance(setting, dict) else {}
    time_place = [setting.get(key, "") for key in ("season_time", "primary_location")]
    context = "，".join(value.strip() for value in time_place if isinstance(value, str) and value.strip())
    return (f"{context}。" if context else "") + "。".join(sentences) + "。"


def _director_first_text(item: Dict[str, Any], keys: tuple[str, ...]) -> str:
    """Return the first non-empty scalar value from a scene-memory item."""
    for key in keys:
        value = item.get(key)
        if value not in (None, "", [], {}):
            return _director_value_as_text(value)
    return ""


def _director_scene_memory_entry(item: Any, index: int) -> Dict[str, str]:
    """Project one model/user scene-memory item to the execution contract.

    Scene memory is intentionally a projection rather than a second source of
    truth. Unknown keys stay in the editable full profile.
    """
    if not isinstance(item, dict):
        item = {"summary": _director_value_as_text(item)}

    scene_ref = _director_first_text(
        item, ("scene_ref", "scene", "scene_id", "marker", "phase", "id")
    ) or f"scene-{index + 1}"
    summary = _director_first_text(
        item,
        ("summary", "local_summary", "event", "action", "change", "function", "description"),
    )
    if not summary:
        # Keep a deterministic representation for legacy or unusual model
        # shapes instead of fabricating a semantic interpretation.
        summary = _director_value_as_text(item)

    entry: Dict[str, str] = {
        "scene_ref": _bounded_director_text(scene_ref, DIRECTOR_SCENE_REF_MAX_CHARS),
        "summary": _bounded_director_text(
            summary, DIRECTOR_SCENE_SUMMARY_VALUE_MAX_CHARS
        ),
    }
    state_in = _director_first_text(
        item, ("state_in", "entry_state", "continuity_in", "before")
    )
    state_out = _director_first_text(
        item, ("state_out", "exit_state", "continuity_out", "after")
    )
    if state_in:
        entry["state_in"] = _bounded_director_text(
            state_in, DIRECTOR_SCENE_STATE_MAX_CHARS
        )
    if state_out:
        entry["state_out"] = _bounded_director_text(
            state_out, DIRECTOR_SCENE_STATE_MAX_CHARS
        )
    for key, limit in (("location", 80), ("time_anchor", 80),
                       ("daylight_phase", 40), ("lighting_cues", 120)):
        value = _director_first_text(item, (key,))
        if value:
            entry[key] = _bounded_director_text(value, limit)
    return entry


def build_director_scene_summaries(profile: Dict[str, Any]) -> List[Dict[str, str]]:
    """Return bounded scene-local continuity memory for downstream prompts.

    New Director responses should provide ``scene_summaries`` directly. For
    legacy profiles, key events and timeline entries are projected into the
    same shape. If neither exists, a single ``__global__`` fallback is used so
    callers can distinguish missing scene-local evidence from an empty field.
    The fallback is deliberately not presented as scene-specific truth.
    """
    source = profile.get("scene_summaries")
    candidates: List[Any] = list(source) if isinstance(source, list) else []
    if not candidates:
        story_map = profile.get("story_map")
        if isinstance(story_map, dict):
            phases = story_map.get("phases") if isinstance(story_map.get("phases"), list) else []
            for phase in phases:
                if not isinstance(phase, dict):
                    continue
                phase_label = str(phase.get("label") or phase.get("phase_id") or "").strip()
                events = phase.get("events") if isinstance(phase.get("events"), list) else []
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    event_id = str(event.get("event_id") or "").strip()
                    description = str(event.get("description") or event.get("title") or "").strip()
                    if not event_id and not description:
                        continue
                    candidates.append({
                        "scene_ref": f"{phase_label} · {event_id}" if phase_label and event_id else phase_label or event_id,
                        "summary": description,
                        "state_in": "",
                        "state_out": "",
                    })
    if not candidates:
        for field in ("key_events", "timeline"):
            values = profile.get(field)
            if isinstance(values, list):
                candidates.extend(values)

    if not candidates:
        global_summary = build_director_execution_summary(profile)
        if global_summary:
            candidates = [{"scene_ref": "__global__", "summary": global_summary}]

    result: List[Dict[str, str]] = [
        _director_scene_memory_entry(item, index)
        for index, item in enumerate(candidates[:DIRECTOR_SCENE_SUMMARIES_MAX_ITEMS])
    ]

    # Keep all selected scene refs when possible. If verbose model text makes
    # the envelope exceed its budget, shrink state fields first, then local
    # summaries, and only then the ref. This avoids the more damaging behavior
    # of dropping every scene after the first overlong entry.
    def serialized_length() -> int:
        return len(json.dumps(result, ensure_ascii=False, separators=(",", ":")))

    minimum_lengths = {"state_in": 0, "state_out": 0, "summary": 16,
                       "location": 0, "time_anchor": 0, "daylight_phase": 0,
                       "lighting_cues": 0, "scene_ref": 8}
    # Preserve the transition fields when compressing: a short state bridge is
    # more useful for cross-scene continuity than a verbose local description.
    shrink_order = {"summary": 0, "state_in": 1, "state_out": 1,
                    "location": 2, "time_anchor": 2, "lighting_cues": 3,
                    "daylight_phase": 3, "scene_ref": 4}
    while serialized_length() > DIRECTOR_SCENE_SUMMARIES_MAX_CHARS:
        shrinkable = [
            (shrink_order[key], -len(entry[key]), index, key)
            for index, entry in enumerate(result)
            for key in ("state_in", "state_out", "summary", "location",
                        "time_anchor", "daylight_phase", "lighting_cues", "scene_ref")
            if key in entry and len(entry[key]) > minimum_lengths[key]
        ]
        if not shrinkable:
            # The minima above are deliberately small enough that this should
            # be unreachable, but preserve valid JSON if a future schema adds
            # unexpected fixed overhead.
            result = result[: max(1, len(result) - 1)]
            break
        _, _, index, key = min(shrinkable)
        entry = result[index]
        excess = serialized_length() - DIRECTOR_SCENE_SUMMARIES_MAX_CHARS
        current_length = len(entry[key])
        target_length = max(minimum_lengths[key], current_length - max(1, excess))
        if target_length <= 0:
            entry.pop(key, None)
        else:
            entry[key] = _bounded_director_text(entry[key], target_length)
    return result


def director_execution_payload(profile: "DirectorProfile | Dict[str, Any]") -> Dict[str, Any]:
    """Expose only the stable, bounded contract consumed downstream."""
    raw = profile.model_dump() if isinstance(profile, DirectorProfile) else dict(profile)
    payload = {
        "revision": raw.get("revision", 1),
        "content_hash": raw.get("content_hash", ""),
        "execution_summary": build_director_execution_summary(raw),
        "scene_summaries": build_director_scene_summaries(raw),
        "canon_state": build_director_canon_state(raw),
    }
    if "script_fact_ledger" in raw:
        payload["script_fact_ledger"] = raw["script_fact_ledger"]
    story_map = build_director_story_map_execution(raw.get("story_map"))
    if story_map:
        payload["story_map"] = story_map
    return payload


def build_director_story_map_execution(value: Any) -> Dict[str, Any]:
    """Build a bounded, source-aware story-map projection for downstream prompts."""
    if isinstance(value, DirectorStoryMap):
        raw = value.model_dump(mode="json")
    elif isinstance(value, dict):
        raw = value
    else:
        return {}

    phases = raw.get("phases") if isinstance(raw.get("phases"), list) else []
    people = raw.get("people") if isinstance(raw.get("people"), list) else []
    projected_people = [
        {
            "person_id": item.get("person_id", ""),
            "display_name": _bounded_director_text(item.get("display_name", ""), 100),
            "variant_character_ids": item.get("variant_character_ids", [])[:20],
        }
        for item in people[:100] if isinstance(item, dict)
    ]
    projected_phases: List[Dict[str, Any]] = []
    remaining_events = DIRECTOR_STORY_MAP_EXECUTION_MAX_EVENTS
    for phase in phases[:80]:
        if not isinstance(phase, dict):
            continue
        events = phase.get("events") if isinstance(phase.get("events"), list) else []
        projected_events = []
        for event in events[:remaining_events]:
            if not isinstance(event, dict):
                continue
            projected_events.append({
                "event_id": _bounded_director_text(event.get("event_id", ""), 120),
                "title": _bounded_director_text(event.get("title", ""), 100),
                "description": _bounded_director_text(event.get("description", ""), 360),
                "character_ids": event.get("character_ids", [])[:20],
            "character_refs": event.get("character_refs", [])[:40],
                "unresolved_character_refs": event.get("unresolved_character_refs", [])[:20],
                "dramatic_function": _bounded_director_text(event.get("dramatic_function", ""), 180),
                "source_fact_ids": event.get("source_fact_ids", [])[:20],
                "evidence_status": event.get("evidence_status", "interpretation"),
            })
        remaining_events -= len(projected_events)
        projected_phases.append({
            "phase_id": phase.get("phase_id", ""),
            "order": phase.get("order", 0),
            "label": _bounded_director_text(phase.get("label", ""), 100),
            "time_anchor": _bounded_director_text(phase.get("time_anchor", ""), 120),
            "events": projected_events,
        })
        if remaining_events <= 0:
            break

    projected_arcs = []
    arcs = raw.get("relationship_arcs") if isinstance(raw.get("relationship_arcs"), list) else []
    for arc in arcs[:60]:
        if not isinstance(arc, dict):
            continue
        states = arc.get("states") if isinstance(arc.get("states"), list) else []
        projected_arcs.append({
            "relationship_id": arc.get("relationship_id", ""),
            "person_ids": arc.get("person_ids", [])[:2],
            "person_refs": arc.get("person_refs", [])[:20],
            "unresolved_person_refs": arc.get("unresolved_person_refs", [])[:20],
            "label": _bounded_director_text(arc.get("label", ""), 100),
            "legacy_summary": _bounded_director_text(arc.get("legacy_summary", ""), 180),
            "states": [
                {
                    "phase_id": state.get("phase_id", ""),
                    "state": _bounded_director_text(state.get("state", ""), 240),
                    "trigger_event_ids": state.get("trigger_event_ids", [])[:20],
                    "source_fact_ids": state.get("source_fact_ids", [])[:20],
                    "evidence_status": state.get("evidence_status", "interpretation"),
                }
                for state in states[:40] if isinstance(state, dict)
            ],
        })

    projected_threads = []
    threads = raw.get("story_threads") if isinstance(raw.get("story_threads"), list) else []
    for thread in threads[:40]:
        if not isinstance(thread, dict):
            continue
        milestones = thread.get("milestones") if isinstance(thread.get("milestones"), list) else []
        projected_threads.append({
            "thread_id": thread.get("thread_id", ""),
            "label": _bounded_director_text(thread.get("label", ""), 100),
            "person_ids": thread.get("person_ids", [])[:20],
            "evidence_status": thread.get("evidence_status", "interpretation"),
            "milestones": [
                {"event_id": item.get("event_id", ""), "role": item.get("role", "progress")}
                for item in milestones[:80] if isinstance(item, dict)
            ],
        })

    result = {
        "schema_version": raw.get("schema_version", 1),
        "source_revision": raw.get("source_revision"),
        "source_revision_id": raw.get("source_revision_id"),
        "fact_ledger_revision": raw.get("fact_ledger_revision"),
        "people": projected_people,
        "phases": projected_phases,
        "relationship_arcs": projected_arcs,
        "story_threads": projected_threads,
    }
    while len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) > DIRECTOR_STORY_MAP_EXECUTION_MAX_CHARS:
        if projected_threads:
            projected_threads.pop()
        elif projected_arcs:
            projected_arcs.pop()
        elif any(item["events"] for item in projected_phases):
            next(item for item in reversed(projected_phases) if item["events"])["events"].pop()
        elif len(projected_phases) > 1:
            projected_phases.pop()
        elif projected_people:
            projected_people.pop()
        else:
            projected_phases = []
            break
    result["phases"] = projected_phases
    result["relationship_arcs"] = projected_arcs
    result["story_threads"] = projected_threads
    return result


def _normalize_director_object_list(value: Any, *, allow_single_object: bool = False) -> Any:
    """Keep object-list shape while preserving scalar model output as data."""
    if value is None:
        return []
    if allow_single_object and isinstance(value, dict):
        # A sample plan may arrive as one object with named sections. Keep the
        # whole plan, including its keys/order/nesting, as one array item. Do
        # not guess whether keys are item names or fields, or split its values.
        return [value]
    if not isinstance(value, list):
        return value
    normalized = []
    for item in value:
        if isinstance(item, dict):
            normalized.append(item)
        else:
            normalized.append({"value": _director_value_as_text(item)})
    return normalized


def _normalize_director_string_list(value: Any) -> Any:
    if value is None:
        return []
    if not isinstance(value, list):
        return value
    return [_director_value_as_text(item) for item in value]


def normalize_director_profile_draft(draft: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize an AI/user draft at the Director profile boundary.

    The model prompt asks for six natural-language fields, but some model
    responses express those fields as nested JSON objects or arrays.  Keeping
    their JSON representation in the string fields makes the draft valid for
    the existing schema without discarding details.  Incompatible top-level
    shapes are intentionally left untouched so the caller can return a useful
    validation error instead of silently accepting malformed input.
    """
    normalized = dict(draft)
    for field in _DIRECTOR_TEXT_FIELDS:
        if field in normalized:
            normalized[field] = _director_value_as_text(normalized[field])

    if "setting" in normalized and normalized["setting"] is None:
        normalized["setting"] = {}

    for field in _DIRECTOR_OBJECT_LIST_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_director_object_list(
                normalized[field], allow_single_object=field == "sample_plan"
            )

    for field in _DIRECTOR_SCENE_SUMMARY_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_director_object_list(normalized[field])

    for field in _DIRECTOR_STRING_LIST_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_director_string_list(normalized[field])

    if "canon_state" in normalized:
        normalized["canon_state"] = normalize_director_canon_state(
            normalized["canon_state"]
        )
    if "story_map" in normalized and normalized["story_map"] is not None:
        if not isinstance(normalized["story_map"], dict):
            raise TypeError("story_map must be an object")
        story_map = dict(normalized["story_map"])
        if story_map.get("source_revision_id") == "":
            story_map["source_revision_id"] = "__pending__"
        # Models sometimes attach classification metadata (for example
        # ``status`` or ``evidence_status`` on a story thread).  Those fields
        # are useful to the model but are outside the versioned UI contract;
        # project each nested item onto the canonical keys before Pydantic
        # validation instead of rejecting an otherwise usable analysis.
        people = story_map.get("people") if isinstance(story_map.get("people"), list) else []
        story_map["people"] = [
            {key: item[key] for key in ("person_id", "display_name", "variant_character_ids") if key in item}
            if isinstance(item, dict) else item
            for item in people
        ]
        phases = story_map.get("phases") if isinstance(story_map.get("phases"), list) else []
        normalized_phases = []
        for phase in phases:
            if not isinstance(phase, dict):
                normalized_phases.append(phase)
                continue
            phase_item = {key: phase[key] for key in ("phase_id", "order", "label", "time_anchor", "events") if key in phase}
            events = phase_item.get("events")
            if isinstance(events, list):
                projected_events = []
                for event in events:
                    if not isinstance(event, dict):
                        projected_events.append(event)
                        continue
                    item = {key: event[key] for key in ("event_id", "order", "title", "description", "character_ids", "character_refs", "unresolved_character_refs", "dramatic_function", "source_fact_ids", "evidence_status", "evidence_status_raw") if key in event}
                    if "evidence_status" in item:
                        status, raw_status = _normalize_director_evidence_status(item["evidence_status"])
                        item["evidence_status"] = status
                        if raw_status:
                            item["evidence_status_raw"] = raw_status
                    projected_events.append(item)
                phase_item["events"] = projected_events
            normalized_phases.append(phase_item)
        phases = normalized_phases
        story_map["phases"] = phases
        # Model variants commonly call a relationship arc's stable key
        # ``arc_id``.  The canonical contract uses ``relationship_id``;
        # normalize the alias at the profile boundary so a recoverable naming
        # difference does not reject the entire Director result.
        relationship_arcs = _director_relationship_prose_arcs(story_map.get("relationship_arcs"))
        if isinstance(relationship_arcs, list):
            normalized_arcs = []
            for arc in relationship_arcs:
                if not isinstance(arc, dict):
                    normalized_arcs.append(arc)
                    continue
                item = {key: arc[key] for key in ("relationship_id", "arc_id", "person_ids", "person_refs", "unresolved_person_refs", "label", "legacy_summary", "evidence_status", "evidence_status_raw", "states") if key in arc}
                if item.get("relationship_id") and item.get("arc_id") and item["relationship_id"] != item["arc_id"]:
                    raise ValueError("relationship_id and arc_id must match when both are provided")
                if not item.get("relationship_id") and item.get("arc_id"):
                    item["relationship_id"] = item["arc_id"]
                item.pop("arc_id", None)
                if "evidence_status" in item:
                    status, raw_status = _normalize_director_evidence_status(item["evidence_status"])
                    item["evidence_status"] = status
                    if raw_status:
                        item["evidence_status_raw"] = raw_status
                states = item.get("states")
                if isinstance(states, list):
                    projected_states = []
                    for state in states:
                        if not isinstance(state, dict):
                            projected_states.append(state)
                            continue
                        state_item = {key: state[key] for key in ("phase_id", "state", "trigger_event_ids", "source_fact_ids", "evidence_status", "evidence_status_raw") if key in state}
                        if "evidence_status" in state_item:
                            status, raw_status = _normalize_director_evidence_status(state_item["evidence_status"])
                            state_item["evidence_status"] = status
                            if raw_status:
                                state_item["evidence_status_raw"] = raw_status
                        projected_states.append(state_item)
                    merged_states = []
                    by_phase = {}
                    for state in projected_states:
                        if not isinstance(state, dict) or not state.get("phase_id"):
                            merged_states.append(state)
                            continue
                        previous = by_phase.get(state["phase_id"])
                        if previous is None:
                            by_phase[state["phase_id"]] = state
                            merged_states.append(state)
                            continue
                        if (previous.get("evidence_status", "interpretation") != state.get("evidence_status", "interpretation")
                                or previous.get("evidence_status_raw") != state.get("evidence_status_raw")):
                            merged_states.append(state)
                            continue
                        descriptions = [text for text in (previous.get("state"), state.get("state")) if text]
                        if len(descriptions) == 2 and descriptions[0] != descriptions[1]:
                            previous["state"] = " → ".join(descriptions)
                        elif descriptions:
                            previous["state"] = descriptions[0]
                        for key in ("trigger_event_ids", "source_fact_ids"):
                            previous[key] = list(dict.fromkeys((previous.get(key) or []) + (state.get(key) or [])))
                    item["states"] = merged_states
                normalized_arcs.append(item)
            story_map["relationship_arcs"] = normalized_arcs
        threads = story_map.get("story_threads") if isinstance(story_map.get("story_threads"), list) else []
        normalized_threads = []
        for thread in threads:
            if not isinstance(thread, dict):
                normalized_threads.append(thread)
                continue
            item = {key: thread[key] for key in ("thread_id", "label", "person_ids", "unresolved_person_refs", "milestones", "evidence_status", "evidence_status_raw") if key in thread}
            raw_status = thread.get("evidence_status", thread.get("status"))
            if "evidence_status" in thread or "status" in thread:
                status, original = _normalize_director_evidence_status(raw_status)
                item["evidence_status"] = status
                if original:
                    item["evidence_status_raw"] = original
            normalized_threads.append(item)
        story_map["story_threads"] = normalized_threads
        event_ids = [
            event.get("event_id")
            for phase in phases if isinstance(phase, dict)
            for event in (phase.get("events") if isinstance(phase.get("events"), list) else [])
            if isinstance(event, dict) and isinstance(event.get("event_id"), str) and event.get("event_id")
        ]
        if event_ids and not threads:
            people = story_map.get("people") if isinstance(story_map.get("people"), list) else []
            story_map["story_threads"] = [{
                "thread_id": "derived-main-thread",
                "label": "待整理主线",
                "person_ids": [item.get("person_id") for item in people if isinstance(item, dict) and item.get("person_id")],
                "milestones": [
                    {"event_id": event_id, "role": "setup" if index == 0 else "close" if index == len(event_ids) - 1 else "progress", "note": "由时间线自动整理，需导演审阅"}
                    for index, event_id in enumerate(event_ids)
                ],
            }]
        normalized["story_map"] = story_map

    if not normalized.get("scene_summaries"):
        derived_scenes = build_director_scene_summaries(normalized)
        if derived_scenes:
            normalized["scene_summaries"] = derived_scenes

    normalized["execution_summary"] = build_director_execution_summary(normalized)

    return normalized


_DIRECTOR_PROFILE_FIELDS = (
    "setting",
    "timeline",
    "relationships",
    "key_events",
    "emotional_arc",
    "pacing",
    "visual_language",
    "performance_direction",
    "dialogue_direction",
    "sound_direction",
    "continuity_constraints",
    "prohibitions",
    "unresolved_questions",
    "sample_plan",
    "execution_summary",
    "scene_summaries",
    "canon_state",
    "story_map",
)


def normalize_director_profile_patch(patch: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize a partial Director revision without filling omitted fields.

    Refinement responses are deltas.  In particular, do not call
    ``build_director_execution_summary`` when ``execution_summary`` is absent:
    doing so would turn an otherwise tiny patch into a synthesized copy of the
    whole profile and reintroduce the response avalanche this contract avoids.
    """
    if not isinstance(patch, dict):
        raise TypeError("Director refinement response must be a JSON object")

    normalized: Dict[str, Any] = {
        key: value for key, value in patch.items() if key in _DIRECTOR_PROFILE_FIELDS
    }
    for field in _DIRECTOR_TEXT_FIELDS:
        if field in normalized:
            normalized[field] = _director_value_as_text(normalized[field])

    if "setting" in normalized and normalized["setting"] is None:
        normalized["setting"] = {}
    for field in _DIRECTOR_OBJECT_LIST_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_director_object_list(
                normalized[field], allow_single_object=field == "sample_plan"
            )
    if "scene_summaries" in normalized:
        normalized["scene_summaries"] = _normalize_director_object_list(
            normalized["scene_summaries"]
        )
    for field in _DIRECTOR_STRING_LIST_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_director_string_list(normalized[field])
    if "canon_state" in normalized:
        normalized["canon_state"] = normalize_director_canon_state(
            normalized["canon_state"]
        )
    if "story_map" in normalized and normalized["story_map"] is not None:
        if not isinstance(normalized["story_map"], dict):
            raise TypeError("story_map must be an object")
    if "execution_summary" in normalized:
        normalized["execution_summary"] = _bounded_director_text(
            normalized["execution_summary"], DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS
        )
    return normalized


def merge_director_profile_patch(
    base: Dict[str, Any], patch: Dict[str, Any]
) -> Dict[str, Any]:
    """Apply a partial revision while dropping echoed unchanged fields.

    A model that ignores the delta instruction may still echo the full profile.
    Comparing fields before merging makes that failure mode idempotent: an
    unchanged 20 KB timeline is not treated as a new revision and cannot grow
    on every subsequent rethink. A genuinely changed patch is bounded so a
    malformed response fails before it can become the next draft.
    """
    normalized_patch = normalize_director_profile_patch(patch)
    changed: Dict[str, Any] = {}
    for key, value in normalized_patch.items():
        if key == "canon_state":
            merged_canon = merge_director_canon_state(base.get(key, {}), value)
            if merged_canon == normalize_director_canon_state(base.get(key, {})):
                continue
            changed[key] = merged_canon
            continue
        if key in base and base.get(key) == value:
            continue
        changed[key] = value
    if len(json.dumps(changed, ensure_ascii=False, separators=(",", ":"))) > DIRECTOR_REFINE_PATCH_MAX_CHARS:
        raise ValueError(
            f"Director refinement patch exceeds {DIRECTOR_REFINE_PATCH_MAX_CHARS} characters"
        )
    merged = dict(base)
    merged.update(changed)
    normalized = normalize_director_profile_draft(merged)
    if not ({"setting", "timeline", "continuity_constraints", "prohibitions", "unresolved_questions"} & set(changed)):
        normalized["execution_summary"] = base.get("execution_summary", normalized["execution_summary"])
    return normalized


def _compact_director_context_value(value: Any, limit: int) -> Any:
    """Keep a JSON-shaped, bounded view of one editable profile field."""
    if value in (None, "", [], {}):
        return value
    if isinstance(value, str):
        return _bounded_director_text(value, limit)
    if isinstance(value, dict):
        compact: Dict[str, Any] = {}
        for key, child in value.items():
            compact[str(key)] = _compact_director_context_value(child, max(32, limit // 3))
            if len(json.dumps(compact, ensure_ascii=False, separators=(",", ":"))) >= limit:
                break
        return compact
    if isinstance(value, list):
        compact_list: List[Any] = []
        for child in value:
            compact_list.append(_compact_director_context_value(child, max(48, limit // 3)))
            if len(json.dumps(compact_list, ensure_ascii=False, separators=(",", ":"))) >= limit:
                break
        return compact_list
    return _bounded_director_text(value, limit)


def build_director_refinement_context(
    profile: "DirectorProfile | Dict[str, Any]",
) -> Dict[str, Any]:
    """Build the bounded editable snapshot sent to a Director revision call.

    The full draft remains on the client/server for editing and audit.  The
    model sees the canonical execution layers plus short field snapshots, not
    arbitrary legacy text.  This is an input bound; the delta response bound
    is enforced separately by the refinement prompt and patch merge.
    """
    raw = profile.model_dump() if isinstance(profile, DirectorProfile) else dict(profile)
    scene_summaries = build_director_scene_summaries(raw)
    scene_serialized_length = len(
        json.dumps(scene_summaries, ensure_ascii=False, separators=(",", ":"))
    )
    canon_state = build_director_canon_state(raw)
    canon_serialized_length = len(
        json.dumps(canon_state, ensure_ascii=False, separators=(",", ":"))
    )
    story_map = build_director_story_map_execution(raw.get("story_map"))
    story_map_serialized_length = len(
        json.dumps(story_map, ensure_ascii=False, separators=(",", ":"))
    ) if story_map else 0
    summary_limit = max(
        512,
        min(
            DIRECTOR_EXECUTION_SUMMARY_MAX_CHARS,
            DIRECTOR_REFINE_CONTEXT_MAX_CHARS
            - scene_serialized_length
            - canon_serialized_length
            - story_map_serialized_length
            - 128,
        ),
    )
    context: Dict[str, Any] = {
        "execution_summary": _bounded_director_text(
            build_director_execution_summary(raw), summary_limit
        ),
        "scene_summaries": scene_summaries,
        "canon_state": canon_state,
    }
    if story_map:
        context["story_map"] = story_map
    field_limits = {
        "setting": 700,
        "timeline": 700,
        "relationships": 900,
        "key_events": 1000,
        "emotional_arc": 220,
        "pacing": 220,
        "visual_language": 260,
        "performance_direction": 220,
        "dialogue_direction": 220,
        "sound_direction": 220,
        "continuity_constraints": 600,
        "prohibitions": 600,
        "unresolved_questions": 600,
        "sample_plan": 900,
    }
    for field, limit in field_limits.items():
        if field in raw and raw[field] not in (None, "", [], {}):
            context[field] = _compact_director_context_value(raw[field], limit)

    # Keep the JSON envelope bounded even if a future field is added without a
    # per-field limit. Optional editable snapshots are removed first; the
    # execution summary and scene memory remain the canonical minimum context.
    optional_fields = [
        "sample_plan", "timeline", "relationships", "key_events", "setting",
        "continuity_constraints", "prohibitions", "unresolved_questions",
        "sound_direction", "dialogue_direction", "performance_direction",
        "visual_language", "pacing", "emotional_arc",
    ]
    while len(json.dumps(context, ensure_ascii=False, separators=(",", ":"))) > DIRECTOR_REFINE_CONTEXT_MAX_CHARS:
        removed = next((field for field in optional_fields if field in context), None)
        if removed is None:
            break
        context.pop(removed)
    return context


class ArtDirection(BaseModel):
    """Art Direction configuration for global visual style"""
    selected_style_id: str = Field(..., description="ID of the selected style")
    style_config: Dict[str, Any] = Field(..., description="Complete style configuration")
    custom_styles: List[Dict[str, Any]] = Field(default_factory=list, description="User-created custom styles")
    ai_recommendations: List[Dict[str, Any]] = Field(default_factory=list, description="AI recommended styles")
    director_profile: Optional[DirectorProfile] = Field(None, description="Confirmed narrative and directorial constraints")

class PromptConfig(BaseModel):
    """Custom system prompts for polish/refine stages. Empty string = use system default."""
    storyboard_polish: str = Field("", description="Custom system prompt for storyboard polish (Prompt C)")
    video_polish: str = Field("", description="Custom system prompt for video I2V polish (Prompt D)")
    r2v_polish: str = Field("", description="Custom system prompt for video R2V polish (Prompt E)")
    entity_extraction: str = Field("", description="Custom system prompt for novel→character/scene/prop extraction (Prompt A)")
    style_analysis: str = Field("", description="Custom system prompt for novel→visual style recommendations")
    storyboard_extraction: str = Field("", description="Custom system prompt for script→storyboard extraction (Prompt B)")
    # Polish 调用使用的 LLM 模型。空 = 用 LLMAdapter 默认（qwen3.6-plus）。
    # 显式覆盖时用于切到 vision-capable 或更便宜的模型（qwen3.6-flash、kimi-k2.6 等）。
    polish_model: str = Field("", description="Override LLM model id used for polish calls; empty = use system default")


# ---------------------------------------------------------------------------
# Assembly edit plan
# ---------------------------------------------------------------------------
# These models describe editorial intent and stable media identity.  They do
# not contain signed delivery URLs and they never submit a provider task by
# themselves.  The pipeline performs the owner/reference checks that require
# access to the persisted project and series stores.

ASSEMBLY_DEFAULT_TARGET_DURATION_MS = 60_000
ASSEMBLY_MAX_TARGET_DURATION_MS = 3_600_000


class AssemblyClip(BaseModel):
    """One bounded source range placed on a timeline lane."""

    id: str = Field(..., min_length=1, max_length=120)
    timeline_start_ms: int = Field(..., ge=0)
    timeline_end_ms: int = Field(..., gt=0)
    source_start_ms: int = Field(0, ge=0)
    source_end_ms: Optional[int] = Field(None, gt=0)

    # Stable project/episode/frame/task identities.  ``source_project_id`` is
    # the owning Script id; for a series plan this points at the episode
    # project.  The optional episode field is retained as an explicit marker
    # so a plan can preserve editorial context without relying on title text.
    source_project_id: Optional[str] = Field(None, min_length=1, max_length=120)
    source_episode_id: Optional[str] = Field(None, min_length=1, max_length=120)
    source_frame_id: Optional[str] = Field(None, min_length=1, max_length=120)
    source_task_id: Optional[str] = Field(None, min_length=1, max_length=120)
    source_media_id: Optional[str] = Field(None, min_length=1, max_length=120)
    source_refs: List[str] = Field(default_factory=list, max_length=12)

    label: Optional[str] = Field(None, max_length=200)
    enabled: bool = True
    gain: Optional[float] = Field(None, ge=0, le=2)
    text: Optional[str] = Field(None, max_length=2000)

    @model_validator(mode="after")
    def validate_ranges(self):
        if self.timeline_end_ms <= self.timeline_start_ms:
            raise ValueError("timeline_end_ms must be greater than timeline_start_ms")
        if self.source_end_ms is not None and self.source_end_ms <= self.source_start_ms:
            raise ValueError("source_end_ms must be greater than source_start_ms")
        return self


class AssemblyLane(BaseModel):
    """An ordered video/audio/editorial lane in an Assembly plan."""

    id: str = Field(..., min_length=1, max_length=120)
    kind: Literal["video", "dialogue", "bgm", "sfx", "subtitle", "markers"]
    muted: bool = False
    clips: List[AssemblyClip] = Field(default_factory=list, max_length=256)
    # Overlap is explicit for audio lanes.  Video overlap is never accepted;
    # markers are not rendered and are handled separately on the plan.
    allow_overlap: bool = False
    label: Optional[str] = Field(None, max_length=120)


class AssemblyMarker(BaseModel):
    """Non-rendering editorial evidence on the Assembly timeline."""

    id: str = Field(..., min_length=1, max_length=120)
    time_ms: int = Field(..., ge=0)
    label: str = Field(..., min_length=1, max_length=240)
    marker_type: Literal["episode", "memory", "story_node", "note"] = "note"
    source_refs: List[str] = Field(default_factory=list, max_length=12)
    source_episode_id: Optional[str] = Field(None, min_length=1, max_length=120)


class AssemblyEditPlan(BaseModel):
    """Versioned, owner-scoped swimlane plan for project or series Assembly."""

    id: str = Field(
        default_factory=lambda: f"assembly-{uuid.uuid4().hex}",
        min_length=1,
        max_length=120,
    )
    scope: Literal["project", "series"]
    burn_subtitle_lane_id: Optional[str] = Field(None, min_length=1, max_length=120)
    target_duration_ms: int = Field(
        ASSEMBLY_DEFAULT_TARGET_DURATION_MS,
        ge=1,
        le=ASSEMBLY_MAX_TARGET_DURATION_MS,
    )
    revision: int = Field(1, ge=1)
    # Provenance is intentionally descriptive; the persisted source of truth
    # remains Director/Content IR and their source_refs, not this free-form
    # dictionary.
    source_revision: Optional[int] = Field(None, ge=1)
    director_revision: Optional[int] = Field(None, ge=1)
    content_ir_revision: Optional[int] = Field(None, ge=1)
    provenance: Dict[str, Any] = Field(default_factory=dict)
    lanes: List[AssemblyLane] = Field(default_factory=list, max_length=8)
    markers: List[AssemblyMarker] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def validate_timeline(self):
        lane_ids = [lane.id for lane in self.lanes]
        if len(lane_ids) != len(set(lane_ids)):
            raise ValueError("assembly lane ids must be unique")

        clip_ids: set[str] = set()
        for lane in self.lanes:
            previous: List[AssemblyClip] = []
            for clip in lane.clips:
                if clip.id in clip_ids:
                    raise ValueError(f"assembly clip id must be unique: {clip.id}")
                clip_ids.add(clip.id)
                if clip.timeline_end_ms > self.target_duration_ms:
                    raise ValueError(
                        f"clip {clip.id} ends after target_duration_ms"
                    )
                if lane.kind == "subtitle":
                    if not clip.text or not clip.text.strip():
                        raise ValueError(f"subtitle clip {clip.id} requires text")
                    if any(ord(c) < 32 and c not in "\n\r\t" for c in clip.text):
                        raise ValueError("subtitle text contains control characters")
                if lane.kind == "video" and not clip.source_refs:
                    raise ValueError(
                        f"video clip {clip.id} requires source_refs"
                    )

                # Clips are interpreted as half-open [start, end) ranges.
                # Sorting is unnecessary for validation and would mutate the
                # user's editorial order, so compare against prior clips.
                overlapping = any(
                    clip.timeline_start_ms < other.timeline_end_ms
                    and other.timeline_start_ms < clip.timeline_end_ms
                    for other in previous
                )
                if overlapping and (lane.kind in ("video", "subtitle") or not lane.allow_overlap):
                    raise ValueError(
                        f"overlapping clips are not allowed in lane {lane.id}"
                    )
                previous.append(clip)

        if self.burn_subtitle_lane_id is not None:
            selected = next((lane for lane in self.lanes if lane.id == self.burn_subtitle_lane_id), None)
            if selected is None or selected.kind != "subtitle" or selected.muted:
                raise ValueError("burn_subtitle_lane_id requires an enabled subtitle lane")

        marker_ids = [marker.id for marker in self.markers]
        if len(marker_ids) != len(set(marker_ids)):
            raise ValueError("assembly marker ids must be unique")
        for marker in self.markers:
            if marker.time_ms > self.target_duration_ms:
                raise ValueError(
                    f"marker {marker.id} is after target_duration_ms"
                )
        return self

class EpisodeUnderstandingHandoff(BaseModel):
    """Reviewable episode-level narrative summary and cross-episode handoff.

    Chunk metadata remains an internal source/compute index. This object is
    the user-facing projection boundary and is populated only by a confirmed
    Episode Director understanding.
    """

    status: Literal["not_generated", "draft", "compatibility", "confirmed", "stale"] = "not_generated"
    episode_summary: Optional[str] = None
    incoming_handoff: Dict[str, Any] = Field(default_factory=dict)
    outgoing_handoff: Dict[str, Any] = Field(default_factory=dict)
    source_refs: List[str] = Field(default_factory=list)
    source_revision: Optional[int] = Field(None, ge=1)
    series_director_revision: Optional[int] = Field(None, ge=1)
    episode_director_revision: Optional[int] = Field(None, ge=1)
    generated_at: Optional[float] = None


class Script(BaseModel):
    id: str = Field(..., description="Unique identifier for the script project")
    owner_user_id: Optional[str] = Field(None, description="Authenticated UniArt user owner")
    owner_profile_id: Optional[str] = Field(None, description="Authenticated UniArt profile owner")
    title: str = Field(..., description="Title of the comic/video")
    original_text: str = Field(..., description="The original novel text")
    source_script_document_id: Optional[str] = Field(None, description="Independent authoring document copied when creating this project")
    source_revision: int = Field(1, ge=1)
    source_revisions: List[ScriptSourceRevision] = Field(default_factory=list)
    fact_ledger_revision: int = Field(0, ge=0)
    fact_ledger: List[ScriptFactLedgerEntry] = Field(default_factory=list)
    fact_ledger_revisions: List[ScriptFactLedgerRevision] = Field(default_factory=list)
    fact_ledger_draft_revision: int = Field(0, ge=0)
    fact_ledger_draft_source_revision: Optional[int] = Field(None, ge=1)
    fact_ledger_draft: List[ScriptFactLedgerEntry] = Field(default_factory=list)
    fact_ledger_draft_updated_at: Optional[float] = None
    
    characters: List[Character] = Field(default_factory=list)
    crowd_group_candidates: List[ExtraRosterEntry] = Field(
        default_factory=list,
        description="Script-extracted crowd/group candidates awaiting explicit roster adoption",
    )
    scenes: List[Scene] = Field(default_factory=list)
    props: List[Prop] = Field(default_factory=list)
    frames: List[StoryboardFrame] = Field(default_factory=list)
    shot_visual_presets: List[ShotVisualPreset] = Field(
        default_factory=list,
        description="Project-scoped reusable structured visual preset snapshots",
    )
    video_tasks: List[VideoTask] = Field(default_factory=list)
    
    # Global style settings (legacy, will be replaced by art_direction)
    style_preset: str = Field("realistic", description="Global style preset for all image generations")
    style_prompt: Optional[str] = Field(None, description="Custom style prompt to append to all generations")
    
    # Art Direction configuration (new approach)
    art_direction: Optional[ArtDirection] = Field(None, description="Global visual style configuration")
    director_profile_revisions: List[DirectorProfileRevision] = Field(
        default_factory=list,
        description="Append-only confirmed Director profile snapshots for review and restore.",
    )
    director_profile_draft: Optional[DirectorProfile] = None
    director_profile_draft_revision: int = Field(0, ge=0)
    director_profile_draft_source_revision: Optional[int] = Field(None, ge=1)
    director_profile_draft_updated_at: Optional[float] = None
    director_profile_draft_name: Optional[str] = Field(None, max_length=160)
    director_style_hash: Optional[str] = Field(None, description="Effective visual style when this episode Director version was confirmed")
    director_series_revision: Optional[int] = Field(None, description="Confirmed Series Director revision referenced by this episode version")
    episode_understanding: Optional[EpisodeUnderstandingHandoff] = Field(
        None,
        description="Confirmed episode summary and incoming/outgoing narrative handoff",
    )
    director_shooting_plan_revisions: List[DirectorShootingPlanRevision] = Field(default_factory=list)
    director_shooting_plan_draft: Optional[DirectorShootingPlan] = None
    director_shooting_plan_draft_revision: int = Field(0, ge=0)
    director_shooting_plan_draft_updated_at: Optional[float] = None
    episode_visual_context: Optional[EpisodeVisualContext] = Field(
        None, description="Server-projected context from the confirmed shooting plan"
    )
    episode_asset_bindings: List[EpisodeAssetBinding] = Field(
        default_factory=list, description="Reviewable scene/shot asset handoff bindings"
    )
    episode_person_asset_bindings: Dict[str, str] = Field(
        default_factory=dict, description="Explicit episode person-to-Character asset choices"
    )
    episode_character_uses: List[EpisodeCharacterUse] = Field(
        default_factory=list,
        description="Reviewed episode looks; project anchor media remains owned by its source asset",
    )
    episode_scene_asset_replacements: Dict[str, str] = Field(
        default_factory=dict, description="Confirmed-plan Scene asset ID to current episode-visible asset ID"
    )
    episode_plan_scene_asset_bindings: Dict[str, str] = Field(
        default_factory=dict, description="Explicit plan scene/shot requirement to episode-visible Scene asset ID"
    )
    episode_prop_asset_replacements: Dict[str, str] = Field(
        default_factory=dict, description="Confirmed-plan Prop asset ID to current episode-visible asset ID"
    )
    retired_plan_asset_ids: Dict[str, List[str]] = Field(
        default_factory=dict, description="Plan source IDs explicitly retired by asset deletion"
    )
    director_review_required: bool = Field(False, description="Existing assets or frames should be reviewed after director profile changes")
    
    # Model Settings for each generation stage
    model_settings: ModelSettings = Field(default_factory=ModelSettings, description="Model selection for T2I/I2I/I2V")

    # Custom prompt configuration for polish stages
    prompt_config: PromptConfig = Field(default_factory=PromptConfig, description="Custom system prompts for polish stages")

    # Workflow mode
    workflow_mode: str = Field("i2v_legacy", description="Workflow mode: 'r2v' (reference-to-video) or 'i2v_legacy' (first-frame I2V, default for old projects)")

    # PR-3e (r2v-workflow-v3) — Visual control preference. Determines the
    # default tabMode for newly added shots in the R2V workbench:
    #   'r2v' (default, 节奏优先) → new shots default to direct_r2v
    #   'i2v' (画面优先)         → new shots default to t2i_i2v (生首帧 → 生视频)
    # Per-shot tabMode still overridable. Series-level field; episodes
    # inherit from parent series.
    default_generation_mode: str = Field("r2v", description="Default per-shot generation_mode: 'r2v' (节奏优先) or 'i2v' (画面优先)")

    # Merged video URL
    merged_video_url: Optional[str] = Field(None, description="URL of the merged final video")

    # PR-3k · Assembly audio mix. bgm_url points at a preset library entry
    # (e.g. "presets/bgm/calm_warm.mp3") or a user-uploaded URL. mix_settings
    # holds per-track gain (0-100) used during ffmpeg mux in merge_videos.
    bgm_url: Optional[str] = Field(None, description="Background music URL for the merged video")
    mix_settings: Dict[str, int] = Field(
        default_factory=lambda: {"dialogue": 100, "bgm": 35, "sfx": 60},
        description="Per-track gain 0-100: dialogue / bgm / sfx",
    )

    # Optional v1 timeline.  None deliberately preserves the legacy frame-
    # order merge path for projects that have not opted into Assembly edits.
    assembly_plan: Optional[AssemblyEditPlan] = Field(
        None,
        description="Owner-scoped Assembly swimlane plan; None uses legacy merge",
    )

    # Series association
    series_id: Optional[str] = Field(None, description="ID of the parent Series, None for standalone projects")
    episode_number: Optional[int] = Field(None, description="Episode number within the Series")

    # R2V v2 Phase 3 — "Previously on..." panel cache.
    # Generated AI summary of the PREVIOUS episode's script (qwen3.6-plus),
    # invalidated when the previous episode's original_text changes
    # (revision-tracked). User opts in to AI generation; raw text snippet
    # is always available regardless of cache.
    last_episode_summary_cache: Optional[str] = Field(
        None,
        description="Cached AI summary of the previous episode's script.",
    )
    last_episode_summary_revision: Optional[str] = Field(
        None,
        description="Hash/marker of previous episode original_text when the cache was built.",
    )

    # R2V v2 P2-b — "Hook for next episode" prediction cache.
    # AI-generated based on THIS episode's ending; helps the author
    # think about what kicks off next episode while still composing.
    next_hook_cache: Optional[str] = Field(
        None,
        description="Cached AI prediction of next-episode opening hook.",
    )
    next_hook_revision: Optional[str] = Field(
        None,
        description="Hash/marker of THIS episode's original_text when the hook cache was built.",
    )

    # User-starred (featured shortlist) flag. Starred projects get the
    # amber-halation "featured" treatment in the gallery. Optional + default
    # False keeps existing projects and the create path unchanged.
    starred: bool = Field(False, description="User-starred flag for the project gallery featured shortlist")

    created_at: float
    updated_at: float


class Series(BaseModel):
    """A Series groups multiple Episodes with shared assets and configuration."""
    id: str = Field(..., description="Unique identifier for the series")
    owner_user_id: Optional[str] = Field(None, description="Authenticated UniArt user owner")
    owner_profile_id: Optional[str] = Field(None, description="Authenticated UniArt profile owner")
    source_script_document_id: Optional[str] = Field(
        None, description="Authoring root document that owns this production series"
    )
    title: str = Field(..., description="Title of the series")
    description: str = Field("", description="Series description/synopsis")
    # Whole-work submission material and Director understanding live at Series
    # scope; episode source revisions must contain screenplay scenes only.
    source_context: Dict[str, Any] = Field(default_factory=dict, description="Series-level submission and story context")
    director_profile_revisions: List[DirectorProfileRevision] = Field(default_factory=list)
    director_profile_draft: Optional[DirectorProfile] = None
    director_profile_draft_revision: int = Field(0, ge=0)
    director_profile_draft_name: Optional[str] = Field(None, max_length=160)
    director_style_hash: Optional[str] = Field(None, description="Series visual style when its Director version was confirmed")

    # Shared asset library
    characters: List[Character] = Field(default_factory=list, description="Shared character assets")
    scenes: List[Scene] = Field(default_factory=list, description="Shared scene assets")
    props: List[Prop] = Field(default_factory=list, description="Shared prop assets")
    extra_roster: List[ExtraRosterEntry] = Field(
        default_factory=list, description="Reusable fixed extras and crowd templates for this series"
    )

    # Unified visual style
    art_direction: Optional[ArtDirection] = Field(None, description="Series-level art direction")

    # Series-level prompt configuration
    prompt_config: PromptConfig = Field(default_factory=PromptConfig, description="Series-level custom prompts")

    # Model settings
    model_settings: ModelSettings = Field(default_factory=ModelSettings, description="Series-level model settings")

    # Workflow mode for all episodes in this series
    workflow_mode: str = Field("i2v_legacy", description="Workflow mode: 'r2v' or 'i2v_legacy'")

    # PR-3e (r2v-workflow-v3) — Visual control preference at series level.
    # Episodes inherit this when created; user can override per-shot via
    # the shot card tab toggle. See Project.default_generation_mode for
    # full semantics.
    default_generation_mode: str = Field("r2v", description="Default per-shot generation_mode for new episodes: 'r2v' (节奏优先) or 'i2v' (画面优先)")

    # PR-3h/i (r2v-workflow-v3) — Custom voice pool (clones + designs).
    # Per Q16.1: series-level scope. Any character in this series can pick
    # from this pool via VoicePickerModal's 我的复刻 / 我的设计 tabs.
    custom_voices: List["CustomVoice"] = Field(default_factory=list, description="User-created custom voices (clones + designs)")

    # R2V v2 Phase 6 — content source mode. Orthogonal to workflow_mode.
    # 'scripted'  = traditional flow (Script step parses entities first)
    # 'freeform'  = user creates shots/cast directly (no script parse step)
    content_mode: str = Field("scripted", description="Content mode: 'scripted' or 'freeform' — affects R2V step sequence")

    # Episode references
    episode_ids: List[str] = Field(default_factory=list, description="Ordered list of Episode/Script IDs")

    # Optional series-level timeline.  It may reference only episode projects
    # registered in this series; pipeline validation enforces that boundary.
    assembly_plan: Optional[AssemblyEditPlan] = Field(
        None,
        description="Series-level Assembly swimlane plan; None means no custom cut",
    )

    merged_video_url: Optional[str] = Field(
        None,
        description="Owner-scoped rendered artifact for the series Assembly plan",
    )

    created_at: float
    updated_at: float


class GlobalAssetLibrary(BaseModel):
    """Project-independent global asset pool (iFrame Core shared library).

    A single top-level curated container of reusable assets that any
    project may reference by id. It is the *lowest* layer in the
    resolver (Episode > Series > Global) — assets here never override a
    project's or series' own assets, they only add ids that aren't
    already present locally. Reuses the existing Character/Scene/Prop
    schema verbatim. Persisted to output/library_assets.json alongside
    projects.json / series.json."""

    characters: List[Character] = Field(default_factory=list, description="Shared global character assets")
    scenes: List[Scene] = Field(default_factory=list, description="Shared global scene assets")
    props: List[Prop] = Field(default_factory=list, description="Shared global prop assets")


# VideoTask is declared before the frame-owned manifest for legacy model
# ordering; resolve its forward reference after all models are defined.
VideoTask.model_rebuild()


class ScriptEpisodeOutline(BaseModel):
    number: int = Field(ge=1, le=200)
    title: str = Field(min_length=1, max_length=160)
    outline: str = Field(min_length=1, max_length=12000)
    opening_state: str = Field(default="", max_length=4000)
    ending_state: str = Field(default="", max_length=4000)
    characters: str = Field(default="", max_length=4000)
    source_excerpt: str = Field(default="", max_length=16000, description="本集原文素材，保留既有对白、情感节点、动作及信物")
    target_word_count: int = Field(default=2000, ge=100, le=20000)


class ScriptWritingPlanDraft(BaseModel):
    background: str = Field(default="", max_length=8000)
    style: str = Field(default="", max_length=4000)
    point_of_view: str = Field(default="", max_length=4000)
    characters: str = Field(default="", max_length=10000)
    constraints: str = Field(default="", max_length=8000)
    missing_information: List[str] = Field(default_factory=list, max_length=100)
    suggestions: List[str] = Field(default_factory=list, max_length=100)
    episodes: List[ScriptEpisodeOutline] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_episode_sequence(self):
        if [episode.number for episode in self.episodes] != list(range(1, len(self.episodes) + 1)):
            raise ValueError("分集必须从第 1 集起连续排列，不能重复或缺集")
        if any(not e.title.strip() or not e.outline.strip() for e in self.episodes):
            raise ValueError("每集必须填写标题与大纲")
        return self
