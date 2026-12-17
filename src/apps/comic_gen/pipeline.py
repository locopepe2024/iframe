from typing import Dict, Any, List, Optional, Tuple
from pydantic import ValidationError
from src.apps.director_skills import provenance as director_skill_provenance

import hashlib
import json
import os
import re
import shutil
import time
import uuid
import subprocess
import threading
import platform
import tempfile
import copy
from .character_constraints import CharacterConstraints
from urllib.parse import quote
from .scene_prompt_layers import ScenePromptLayers
from .models import (
    Script,
    GenerationStatus,
    VideoTask,
    Character,
    CharacterAssetPack,
    CharacterAssetPackRevision,
    EpisodeCharacterUse,
    ExtraRosterEntry,
    ExtraShotInstance,
    Scene,
    Prop,
    StoryboardFrame,
    StoryboardReference,
    ShotVisualPreset,
    ShotVisualDesignSnapshot,
    StoryboardConsistencyManifest,
    StoryboardReferenceProjectionSnapshot,
    DialogueStructured,
    LightingData,
    Series,
    PromptConfig,
    ModelSettings,
    ArtDirection,
    DirectorProfile,
    DirectorProfileRevision,
    EpisodeUnderstandingHandoff,
    DirectorShootingPlan,
    DirectorShootingPlanRevision,
    DirectorPlanLighting,
    DirectorPlanAssetIdentity,
    DirectorPlanSceneBinding,
    DirectorPlanCastBinding,
    DirectorPlanPropBinding,
    EpisodeVisualContext,
    EpisodeVisualSceneContext,
    EpisodeVisualCharacterContext,
    EpisodeVisualPropContext,
    EpisodeVisualShotContext,
    EpisodeAssetBinding,
    AssetRevisionPin,
    ArtifactLineage,
    SourceRange,
    ScriptSourceRevision,
    ScriptFactLedgerEntry,
    ScriptFactLedgerRevision,
    AssemblyEditPlan,
    director_execution_payload,
    build_episode_readable_summary,
    GlobalAssetLibrary,
    AssetLibraryReference,
    ScenePromptWorkspace,
    AssetImageSubmissionSnapshot,
    AssetImageReferenceIdentity,
    VideoReferenceIdentity,
    AssetReferenceIndex,
    AssetReferenceIndexEntry,
    image_variant_storage_key,
    merge_director_profile_patch,
    normalize_director_profile_draft,
)
from .asset_revisions import commit_asset_revision
from .llm import DirectorShootingChunkError, ScriptProcessor, numbered_episode_headings
from .import_attribution import analyze_attribution, episode_count_hint, materialize, needs_attribution
from .structured_evidence import source_version
from .assets import AssetGenerator
from .storyboard import StoryboardGenerator
from .prompt_assembly import append_projected_shot_context, append_storyboard_character_descriptions
from .visual_continuity import (
    build_reference_projection,
    reference_projection_prompt_clauses,
    select_projection_fields,
)
from .continuity_sheet import build_continuity_sheet
from .video import VideoGenerator
from .audio import AudioGenerator
from .export import ExportManager
from ...utils.managed_media_root import ManagedMediaRoot
from ...utils import get_logger
from ...utils.oss_utils import is_object_key
from ...utils.provider_registry import resolve_provider_backend
from ...utils.system_check import get_ffmpeg_path, get_ffprobe_path, get_ffmpeg_install_instructions
from ..studio_access import (
    StudioOwnerMixin,
    owned_by,
    reset_studio_uniart_config,
    runtime_uniart_for_owner,
    runtime_gateway_for_owner,
    runtime_nsfw_for_owner,
    set_studio_uniart_config,
    studio_owner_dir,
    studio_media_dir,
    resolve_studio_reference,
)
from ..media_registry import get_media, register_media

logger = get_logger(__name__)

# Visual style is downstream generation context. It is recorded on a plan so
# the generation context remains auditable, but it must not invalidate an
# already generated or confirmed shooting plan when the current style changes.
DIRECTOR_PLAN_STABLE_LINEAGE_KEYS = (
    "source_revision",
    "source_revision_id",
    "director_profile_revision",
    "director_profile_hash",
)

# --- Security helpers ---

# Allowed pattern for IDs used in file paths (UUID hex + hyphens)
_SAFE_ID_RE = re.compile(r'^[a-zA-Z0-9_\-]+$')
_DIRECTOR_PROFILE_UNSET = object()
_DIRECTOR_CONTEXT_UNSET = object()


def _validate_safe_id(value: str, label: str = "id") -> str:
    """Ensure a value is safe to embed in file paths / command args (UUID-like)."""
    if not value or not _SAFE_ID_RE.match(value):
        raise ValueError(f"Invalid {label}: contains unsafe characters")
    return value


def _director_profile_content(value: Any) -> Dict[str, Any]:
    """Return versioned Director content without server metadata.

    ``story_map`` was added after existing Director drafts had already been
    stored. Omit its empty default so legacy draft comparisons and content
    hashes keep their pre-story-map shape.
    """
    profile = value if isinstance(value, DirectorProfile) else DirectorProfile(**value)
    content = profile.model_dump(exclude={"revision", "content_hash", "confirmed_at"})
    if content.get("story_map") is None:
        content.pop("story_map", None)
    return content


def _director_style_hash(style: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        style, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()


def _atomic_json_write(path: str, payload: Any) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile('w', dir=directory, prefix='.assets-', delete=False) as f:
            temp_path = f.name
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


def _safe_resolve_path(base_dir: str, untrusted_rel: str) -> str:
    """Resolve *untrusted_rel* under *base_dir* and ensure the result stays inside it.

    Prevents path-traversal attacks (e.g. ``../../etc/passwd``).
    Returns the resolved absolute path; raises ValueError on escape attempts.
    """
    base = os.path.realpath(base_dir)
    resolved = os.path.realpath(os.path.join(base, untrusted_rel))
    if not resolved.startswith(base + os.sep):
        raise ValueError(f"Path escapes base directory: {untrusted_rel}")
    return resolved


class LibraryAssetInUseError(Exception):
    """Raised when a global library asset cannot be hard-deleted because it is
    still referenced by one or more storyboard frames (design Q2 reference
    integrity). Carries the referrers so the API can surface them (HTTP 409).

    ``references`` is a list of dicts, each:
        {"owner_kind": "project"|"series", "owner_id": str,
         "owner_title": Optional[str], "frame_id": str}
    """

    def __init__(self, asset_type: str, asset_id: str, references: List[Dict[str, Any]]):
        self.asset_type = asset_type
        self.asset_id = asset_id
        self.references = references
        super().__init__(
            f"Library {asset_type} {asset_id} is referenced by "
            f"{len(references)} storyboard frame(s); refusing to delete "
            f"(pass force=True to delete anyway)."
        )


class InvalidAssetReference(ValueError):
    """Raised when a requested asset-library reference cannot be resolved."""


class InvalidAssetName(ValueError):
    """Raised when an asset rename contains no valid display name."""


class AssetGenerationInProgress(ValueError):
    """Raised when an asset already has an active image-generation task."""


class AssetReviewChanged(ValueError):
    """Raised when the effective image request changed after human review."""


class AssemblyPlanValidationError(ValueError):
    """Raised when an Assembly plan crosses an owner/reference boundary."""


class AssemblyPlanConflictError(ValueError):
    """Raised when an Assembly plan update uses a stale revision."""

    def __init__(self, message: str, current_revision: Optional[int] = None):
        self.current_revision = current_revision
        super().__init__(message)


class StaleStoryboardDraftError(ValueError):
    """Raised when a reviewed storyboard draft no longer matches its input lineage."""


class ComicGenPipeline(StudioOwnerMixin):
    def __init__(self, config: Dict[str, Any] = None, *, output_root: str = "output"):
        self.config = config or {}
        self.output_root = os.fspath(output_root)
        self.script_processor = ScriptProcessor()
        self.asset_generator = AssetGenerator(self.config.get('assets'), output_root=self.output_root)
        self.storyboard_generator = StoryboardGenerator(self.config.get('storyboard'), output_root=self.output_root)
        self.video_generator = VideoGenerator(self.config.get('video'), output_root=self.output_root)
        self.audio_generator = AudioGenerator(self.config.get('audio'), output_root=self.output_root)
        self.export_manager = ExportManager(self.config.get('export'), output_root=self.output_root)
        
        self.data_file = os.path.join(self.output_root, "projects.json")
        self.series_data_file = os.path.join(self.output_root, "series.json")
        self.library_data_file = os.path.join(self.output_root, "library_assets.json")
        self._save_lock = threading.RLock()  # Reentrant lock to prevent concurrent file writes
        self._unloaded_scripts: Dict[str, Any] = {}
        self._project_load_error = False
        self.scripts: Dict[str, Script] = self._load_data()
        self.series_store: Dict[str, Series] = self._load_series_data()
        # Project-independent global asset library (lowest resolver layer).
        self.library_store: GlobalAssetLibrary = self._load_library_data()
        self._initialize_asset_revisions()
        self._migrate_legacy_studio_owners()
        self._repair_series_bindings()
        self._migrate_uploaded_asset_statuses()

        # Extraction preview cache: {project_id: (timestamp, Script)}
        self._extraction_cache: Dict[str, tuple] = {}

        # Task management for async asset generation
        # Format: { task_id: { status: str, progress: int, error: str, script_id: str, asset_id: str, created_at: float } }
        self.asset_generation_tasks: Dict[str, Dict[str, Any]] = {}
        self.video_generation_tasks: Dict[str, Dict[str, Any]] = {}
        # Temporary cache for file import previews
        # (import_id -> (owner_profile_id, text))
        self._import_cache: Dict[str, Tuple[str, str]] = {}
        # Cached model instances (lazily initialized)
        self._kling_model = None
        self._vidu_model = None
        self._mulerouter_video_model = None
        self._uniart_video_model = None

        # Pre-download Demucs model in background so first dub request is fast
        self._demucs_ready = threading.Event()
        self._demucs_error: Optional[str] = None
        threading.Thread(target=self._warmup_demucs_model, daemon=True).start()

        # Recover orphan async tasks. FastAPI BackgroundTasks live in
        # process memory — any restart between submit + execute leaves
        # them permanently `pending` (or `processing` if interrupted
        # mid-call) on disk. We mark such tasks `failed` with a clear
        # reason so the user sees a Retry affordance instead of an
        # eternal spinner. We do NOT auto-resume because re-running a
        # half-completed video task could double-charge providers.
        try:
            self._recover_orphan_tasks()
            self._recover_orphan_asset_states()
        except Exception as exc:  # pragma: no cover — defensive
            logger.warning("Orphan task recovery failed: %s", exc)

    def _owner_output_dir(self, resource: Any, category: str) -> str:
        owner_profile_id = getattr(resource, "owner_profile_id", None)
        if owner_profile_id:
            return studio_media_dir(owner_profile_id, category, output_root=self.output_root)
        return os.path.join(self.output_root, category)

    def _local_output_path(self, value: str) -> str:
        root = ManagedMediaRoot(self.output_root)
        if value.startswith(("output/", "outputs/")) or ".." in value.replace("\\", "/").split("/"):
            return str(root.resolve(value))
        try:
            return str(root.resolve(os.path.abspath(value)))
        except ValueError:
            return str(root.resolve(value))

    _ORPHAN_RECOVERY_REASON = (
        "Backend was restarted while this task was running. Click Retry to run it again."
    )

    def _recover_orphan_tasks(self) -> None:
        """Sweep persisted state for video tasks left in pending/processing.

        FastAPI's BackgroundTasks queue lives entirely in process memory:
        if uvicorn restarts (dev --reload, OOM, OS reboot, ctrl-C) every
        queued processor is gone but the task records on disk still say
        "pending" or "processing". The frontend then shows an eternal
        spinner and the user has no recovery path.

        Strategy: on boot, find every such record and stamp it `failed`
        with a clear, user-readable reason so the existing Retry button
        becomes usable. Auto-resume is intentionally NOT done — a
        half-run video generation may have already incurred provider
        cost and re-running could double-charge.

        Asset / motion-ref tasks live in transient in-process dicts
        (self.asset_generation_tasks etc.) and never persist, so they
        die naturally with the process and don't need recovery.
        """
        STUCK = ("pending", "processing")
        recovered = 0

        for script in self.scripts.values():
            tasks = getattr(script, "video_tasks", None) or []
            for task in tasks:
                if getattr(task, "status", None) in STUCK:
                    task.status = "failed"
                    if not getattr(task, "error", None):
                        try:
                            task.error = self._ORPHAN_RECOVERY_REASON
                        except Exception:
                            pass
                    recovered += 1

        if recovered > 0:
            try:
                self._save_data()
            except Exception:
                logger.warning("Orphan recovery: failed to persist sweep")
            logger.warning(
                "Orphan task recovery: marked %d stuck task(s) as failed.",
                recovered,
            )
        else:
            logger.debug("Orphan task recovery: no stuck tasks found.")

    def _recover_orphan_asset_states(self) -> None:
        """Convert persisted image assets left in processing after a restart.

        Image generation tasks currently live in memory, so a restart removes
        their task record while the target asset can remain persisted as
        ``processing``. Mark that state as recoverable failure instead of
        exposing an eternal spinner. Successful existing variants remain
        untouched and can be selected or used for an explicit retry.
        """
        recovered = 0
        resources = [
            (self.scripts.values(), "script"),
            (self.series_store.values(), "series"),
            (self.library_store, "global"),
        ]
        for containers, source in resources:
            owners = containers if source != "global" else [containers]
            for owner in owners:
                for asset_type in ("character", "scene", "prop"):
                    for asset in getattr(owner, f"{asset_type}s", []) or []:
                        if asset.status != GenerationStatus.PROCESSING:
                            continue
                        asset.status = GenerationStatus.FAILED
                        asset.generation_error = "Generation interrupted by backend restart. Retry or clear the status."
                        recovered += 1
            if source == "script" and recovered:
                self._save_data()
            elif source == "series" and recovered:
                self._save_series_data()
            elif source == "global" and recovered:
                self._save_library_data()
        if recovered:
            logger.warning("Orphan asset recovery: marked %d image asset(s) recoverable", recovered)

    def clear_asset_generation_state(self, script_id: str, asset_id: str, asset_type: str) -> Script:
        """Clear a failed/orphaned image generation marker without deleting assets."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            target, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target is None:
                raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")
            if target.status == GenerationStatus.PROCESSING:
                raise AssetGenerationInProgress("Asset generation is still processing")
            target.status = GenerationStatus.COMPLETED if self._asset_has_uploaded_image(target) else GenerationStatus.PENDING
            target.generation_error = None
            self._save_after_asset_mutation(source)
            return script

    _MAX_LABEL_LEN = 20

    def annotate_video_task(
        self,
        script_id: str,
        task_id: str,
        is_starred: Optional[bool] = None,
        label: Optional[str] = None,
        clear_label: bool = False,
    ) -> Optional["VideoTask"]:
        """Set the user's review annotations on a video task. Two fields,
        both optional so callers can update either independently:
          - is_starred: shortlist flag, multi-select per shot
          - label: short free-text note (≤20 chars). Pass clear_label=True
            to explicitly remove the label (None on its own means "don't
            change").
        Returns the updated VideoTask, or None if script/task not found
        (caller can decide whether that's a 404)."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return None
            tasks = getattr(script, "video_tasks", None) or []
            task = next((t for t in tasks if getattr(t, "id", None) == task_id), None)
            if not task:
                return None
            if is_starred is not None:
                task.is_starred = bool(is_starred)
            if clear_label:
                task.label = None
            elif label is not None:
                trimmed = label.strip()[: self._MAX_LABEL_LEN]
                task.label = trimmed or None
            try:
                self._save_data()
            except Exception:
                logger.warning("annotate_video_task: save failed")
            return task

    _T2I_HISTORY_LIMIT = 10
    _MAX_GENERATE_COUNT = 6
    _WORKBENCH_TAB_VALUES = ("t2i_i2v", "direct_r2v")

    def update_frame_workbench(
        self,
        script_id: str,
        frame_id: str,
        workbench_tab_mode: Optional[str] = None,
        t2i_image_urls: Optional[List[str]] = None,
        t2i_selected_index: Optional[int] = None,
        last_frame_image_urls: Optional[List[str]] = None,
        last_frame_selected_index: Optional[int] = None,
        video_generation_mode: Optional[str] = None,
        workbench_generate_count: Optional[int] = None,
        video_model: Optional[str] = None,
        workbench_generate_audio: Optional[bool] = None,
        workbench_prompt_is_optimized: Optional[bool] = None,
        workbench_material_references: Optional[List[AssetLibraryReference]] = None,
        workbench_reference_variant_ids: Optional[Dict[str, List[str]]] = None,
        workbench_pose_reference_variant_ids: Optional[Dict[str, List[str]]] = None,
        workbench_director_snapshot_media_id: Optional[str] = None,
    ) -> Optional["StoryboardFrame"]:
        """Persist Storyboard R2V workbench state onto a frame.

        Each field is optional; only the ones the caller passes get
        written. The four fields cover everything the per-shot panel
        carries that needs to survive refresh/cross-device:
          - workbench_tab_mode: 't2i_i2v' | 'direct_r2v'
          - t2i_image_urls: full ordered history (caller is the source
            of truth, server clamps to _T2I_HISTORY_LIMIT FIFO)
          - t2i_selected_index: active首帧 index, clamped to range
          - workbench_generate_count: per-shot batch size, clamped to
            [1, _MAX_GENERATE_COUNT]

        Returns the updated StoryboardFrame, or None if the
        script/frame can't be found (caller maps to 404).
        Unknown enum values for workbench_tab_mode are rejected with
        ValueError so a typo doesn't silently persist garbage."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return None
            frames = getattr(script, "frames", None) or []
            frame = next((f for f in frames if getattr(f, "id", None) == frame_id), None)
            if not frame:
                return None
            previous_material_references = frame.workbench_material_references
            if workbench_material_references is not None:
                if len(workbench_material_references) > 10:
                    raise ValueError("At most 10 supplemental reference images are allowed")
                for reference in workbench_material_references:
                    self._resolve_asset_library_reference(script, reference)
                frame.workbench_material_references = workbench_material_references
            if workbench_tab_mode is not None:
                if workbench_tab_mode not in self._WORKBENCH_TAB_VALUES:
                    raise ValueError(
                        f"workbench_tab_mode must be one of {self._WORKBENCH_TAB_VALUES}, "
                        f"got {workbench_tab_mode!r}",
                    )
                frame.workbench_tab_mode = workbench_tab_mode
            if t2i_image_urls is not None:
                # Filter empties + cap FIFO so the client can't grow the
                # list unbounded by repeated calls. The client also caps
                # at the same limit, but defense in depth.
                cleaned = [u for u in t2i_image_urls if isinstance(u, str) and u.strip()]
                if len(cleaned) > self._T2I_HISTORY_LIMIT:
                    cleaned = cleaned[-self._T2I_HISTORY_LIMIT:]
                frame.t2i_image_urls = cleaned
            if t2i_selected_index is not None:
                # Clamp against the resulting URL list, not whatever was
                # there before — t2i_image_urls may have been written
                # this same call.
                urls = frame.t2i_image_urls or []
                if not urls:
                    frame.t2i_selected_index = 0
                else:
                    frame.t2i_selected_index = max(0, min(int(t2i_selected_index), len(urls) - 1))
            if last_frame_image_urls is not None:
                cleaned_last = [u for u in last_frame_image_urls if isinstance(u, str) and u.strip()]
                frame.last_frame_image_urls = cleaned_last[-self._T2I_HISTORY_LIMIT:]
            if last_frame_selected_index is not None:
                urls = frame.last_frame_image_urls or []
                frame.last_frame_selected_index = max(0, min(int(last_frame_selected_index), len(urls) - 1)) if urls else 0
            if video_generation_mode is not None:
                if video_generation_mode not in ("t2v", "i2v", "first_last_frame", "r2v"):
                    raise ValueError("invalid video_generation_mode")
                frame.video_generation_mode = video_generation_mode
            if workbench_generate_count is not None:
                frame.workbench_generate_count = max(
                    1, min(int(workbench_generate_count), self._MAX_GENERATE_COUNT)
                )
            if video_model is not None:
                frame.video_model = video_model.strip() or None
            if workbench_generate_audio is not None:
                frame.workbench_generate_audio = bool(workbench_generate_audio)
            if workbench_prompt_is_optimized is not None:
                frame.workbench_prompt_is_optimized = bool(workbench_prompt_is_optimized)
            if workbench_reference_variant_ids is not None:
                cleaned_selections: Dict[str, List[str]] = {}
                for asset_id, variant_ids in workbench_reference_variant_ids.items():
                    if not isinstance(asset_id, str) or not asset_id.strip() or not isinstance(variant_ids, list):
                        continue
                    unique_ids: List[str] = []
                    for variant_id in variant_ids:
                        if isinstance(variant_id, str) and variant_id.strip() and variant_id not in unique_ids:
                            unique_ids.append(variant_id)
                    if unique_ids:
                        cleaned_selections[asset_id] = unique_ids
                reviewed_uses = {item.use_id: item for item in script.episode_character_uses}
                for use_id in frame.character_use_ids.values():
                    use = reviewed_uses.get(use_id)
                    if (use and cleaned_selections.get(use.selected_asset_id)
                            != [use.selected_variant_id]):
                        raise ValueError("Change the confirmed episode look through the shot look selector")
                if frame.reference_package.confirmed and cleaned_selections != frame.workbench_reference_variant_ids:
                    pinned_ids = {pin.asset_id for pin in frame.reference_package.asset_revision_pins}
                    changed_ids = {asset_id for asset_id in
                                   set(cleaned_selections) | set(frame.workbench_reference_variant_ids)
                                   if cleaned_selections.get(asset_id) != frame.workbench_reference_variant_ids.get(asset_id)}
                    if changed_ids & pinned_ids:
                        frame.reference_package.confirmed = False
                        frame.reference_package.asset_revision_pins = []
                        frame.reference_package.revision += 1
                        frame.reference_package.updated_at = time.time()
                frame.workbench_reference_variant_ids = cleaned_selections
            if workbench_pose_reference_variant_ids is not None:
                cleaned_pose_selections: Dict[str, List[str]] = {}
                for asset_id, variant_ids in workbench_pose_reference_variant_ids.items():
                    if not isinstance(asset_id, str) or not asset_id.strip() or not isinstance(variant_ids, list):
                        continue
                    unique_ids: List[str] = []
                    for variant_id in variant_ids:
                        if isinstance(variant_id, str) and variant_id.strip() and variant_id not in unique_ids:
                            unique_ids.append(variant_id)
                    if unique_ids:
                        cleaned_pose_selections[asset_id] = unique_ids
                frame.workbench_pose_reference_variant_ids = cleaned_pose_selections
            if workbench_director_snapshot_media_id is not None:
                frame.workbench_director_snapshot_media_id = (
                    workbench_director_snapshot_media_id.strip() or None
                )
            frame.updated_at = time.time()
            try:
                self._save_data()
            except Exception:
                logger.warning("update_frame_workbench: save failed")
                if workbench_material_references is not None:
                    frame.workbench_material_references = previous_material_references
                    raise
            return frame

    def list_shot_visual_presets(self, script_id: str, scene_id: Optional[str] = None) -> List[ShotVisualPreset]:
        script = self.scripts.get(script_id)
        if not script:
            return []
        presets = list(getattr(script, "shot_visual_presets", []) or [])
        resolved = self.resolve_project_assets(script)
        scenes = [scene for scene in resolved["scenes"] if not scene_id or scene.id == scene_id]
        for scene in scenes:
            image_asset = getattr(scene, "image_asset", None)
            for variant_index, variant in enumerate((getattr(image_asset, "variants", None) or []), start=1):
                snapshot = variant.submission_snapshot
                derived_id = f"asset_variant_visual_{scene.id}_{variant.id}"
                if any(item.id == derived_id for item in presets):
                    continue
                _, source = self._find_asset_with_source(script, scene.id, "scene")
                presets.append(ShotVisualPreset(
                    id=derived_id,
                    name=f"{scene.name} · {variant.display_name or f'变体 {variant_index}'}",
                    scene_id=scene.id,
                    source_asset_id=scene.id,
                    source_variant_id=variant.id,
                    source_media_id=variant.media_id,
                    source_asset_revision=getattr(scene, "asset_revision", None) or None,
                    source_scope={"script": "project", "series": "series", "global": "global"}.get(source),
                    source_scene_revision=snapshot.design_revision_at_submission if snapshot else None,
                    visual_design=copy.deepcopy(snapshot.visual_design or {}) if snapshot else {},
                    # The complete source prompt may contain subjects, actions,
                    # and dialogue. Reference projection reads only structured
                    # design fields from the selected source variant.
                    compiled_prompt="",
                ))
        if scene_id:
            presets = [preset for preset in presets if preset.scene_id == scene_id]
        # Existing user-saved presets can predate bounded projection. Do not
        # send their complete prompt to the reference picker.
        return [item.model_copy(update={"compiled_prompt": ""}) for item in presets]

    def _visual_reference_context_for_scene_asset(self, script: Script, scene_asset: Any) -> Dict[str, Any]:
        """Resolve continuity IDs only when the selected scene asset maps to
        one confirmed place/time identity in this episode's visual context."""
        context = script.episode_visual_context
        location = getattr(scene_asset, "name", "")
        if not context:
            return {"scene": {"location": location}}
        matches = [item for item in context.scenes if scene_asset.id in {
            item.scene_asset_id, item.plan_scene_asset_id,
        }]
        pairs = {
            (item.place_continuity_id, item.time_continuity_id)
            for item in matches
            if item.place_continuity_id and item.time_continuity_id
        }
        scene_context: Dict[str, Any] = {"location": location}
        result: Dict[str, Any] = {"scene": scene_context}
        if len(pairs) != 1:
            return result
        place_id, time_id = next(iter(pairs))
        matching = next((item for item in matches
                         if (item.place_continuity_id, item.time_continuity_id) == (place_id, time_id)), None)
        if not matching:
            return result
        scene_context.update({
            "scene_id": matching.scene_id,
            "location": matching.location or location,
            "time_anchor": matching.time_anchor,
            "place_continuity_id": place_id,
            "time_continuity_id": time_id,
            "time_of_day": matching.time_of_day,
            "season": matching.season,
            "weather": matching.weather,
        })
        result.update({
            "shooting_plan_revision": context.shooting_plan_revision,
            "shooting_plan_hash": context.shooting_plan_hash,
        })
        baseline = next((item for item in context.lighting_baselines
                         if item.place_continuity_id == place_id and item.time_continuity_id == time_id), None)
        if baseline:
            result["lighting_baseline"] = baseline.model_dump(exclude_none=True)
        return result

    def _visual_reference_source(
        self, script: Script, preset: ShotVisualPreset,
    ) -> Tuple[Optional[StoryboardFrame], Any, Any, Any, Dict[str, Any]]:
        source_frame = next((item for item in script.frames if item.id == preset.source_frame_id), None)
        source_asset = None
        source_variant = None
        source_scene = None
        source_context: Dict[str, Any] = {}
        if preset.source_asset_id:
            source_asset, _ = self._find_asset_with_source(script, preset.source_asset_id, "scene")
            if source_asset is not None:
                source_scene = source_asset
                source_variant = next((item for item in (source_asset.image_asset.variants or [])
                                       if item.id == preset.source_variant_id), None)
                source_context = self._visual_reference_context_for_scene_asset(script, source_asset)
        elif source_frame is not None:
            source_scene = self._storyboard_scene_asset(script, source_frame)
            source_asset = source_scene
            asset = source_frame.rendered_image_asset or source_frame.image_asset
            source_variant = next((item for item in (asset.variants or [])
                                   if item.id == preset.source_variant_id), None)
            source_context = {}
        return source_frame, source_asset, source_variant, source_scene, source_context

    def _visual_reference_projection_candidate(
        self, script: Script, frame: StoryboardFrame, preset_id: str,
    ) -> Tuple[ShotVisualPreset, StoryboardReferenceProjectionSnapshot, Any, Any, Any, Optional[str]]:
        preset = next((item for item in self.list_shot_visual_presets(script.id)
                       if item.id == preset_id), None)
        if preset is None:
            raise ValueError("visual preset not found")
        source_frame, source_asset, source_variant, source_scene, source_context = self._visual_reference_source(script, preset)
        if preset.source_variant_id and source_variant is None:
            raise ValueError("visual preset reference variant is unavailable")
        target_scene = self._storyboard_scene_asset(script, frame)
        assets = self.resolve_project_assets(script)
        target_refs: set[str] = set()
        for asset_type, ids in (("character", frame.character_ids), ("prop", frame.prop_ids)):
            for asset_id in ids:
                target_refs.add(asset_id)
                asset = next((item for item in assets.get(f"{asset_type}s", []) if item.id == asset_id), None)
                if asset is not None and getattr(asset, "name", None):
                    target_refs.add(asset.name)
        snapshot = build_reference_projection(
            frame,
            source_frame=source_frame,
            source_asset=source_asset,
            source_variant=source_variant,
            source_scene=source_scene,
            target_scene=target_scene,
            source_context=source_context or None,
            source_asset_id=preset.source_asset_id,
            source_variant_id=preset.source_variant_id,
            source_media_id=getattr(source_variant, "media_id", None),
            source_asset_revision=getattr(source_asset, "asset_revision", None),
            target_entity_refs=target_refs,
        ).model_copy(update={"source_preset_id": preset.id})
        source_projection_hash = self._reference_projection_hash(snapshot)
        snapshot = snapshot.model_copy(update={"source_projection_hash": source_projection_hash})
        _, source_scope = self._find_asset_with_source(script, source_asset.id, "scene") if source_asset and source_asset.id else (None, None)
        scope = {"script": "project", "series": "series", "global": "global"}.get(source_scope)
        return preset, snapshot, source_frame, source_asset, source_variant, scope

    @staticmethod
    def _reference_projection_hash(snapshot: StoryboardReferenceProjectionSnapshot) -> str:
        payload = {
            "source_frame_id": snapshot.source_frame_id,
            "source_shot_id": snapshot.source_shot_id,
            "source_scene_id": snapshot.source_scene_id,
            "source_asset_id": snapshot.source_asset_id,
            "source_variant_id": snapshot.source_variant_id,
            "source_media_id": snapshot.source_media_id,
            "source_scene_design_revision": snapshot.source_scene_design_revision,
            "source_plan_revision": snapshot.source_plan_revision,
            "source_plan_hash": snapshot.source_plan_hash,
            "scope": snapshot.scope,
            "eligible_fields": snapshot.eligible_fields,
            "visual_design": snapshot.visual_design,
        }
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def preview_shot_visual_preset(
        self, script_id: str, frame_id: str, preset_id: str,
    ) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        preset, snapshot, _source_frame, _source_asset, source_variant, _scope = self._visual_reference_projection_candidate(
            script, frame, preset_id,
        )
        source_url = image_variant_storage_key(source_variant) if source_variant else None
        return {
            "preset": {
                "id": preset.id,
                "name": preset.name,
                "source_frame_id": preset.source_frame_id,
                "source_asset_id": preset.source_asset_id,
                "source_variant_id": preset.source_variant_id,
            },
            "reference_image_available": bool(source_url),
            "source_label": preset.name,
            "projection": snapshot.model_dump(mode="json"),
        }

    def storyboard_continuity_sheet(self, script_id: str) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        series = self.series_store.get(script.series_id) if script.series_id else None
        model_name = series.model_settings.i2i_model if series else script.model_settings.i2i_model
        resolved = self.resolve_project_assets(script)
        sheet = build_continuity_sheet(script, resolved["scenes"], model_name=model_name)
        frames = {frame.id: frame for frame in script.frames}
        for row in sheet["rows"]:
            frame = frames[row["frame_id"]]
            dimensions: Dict[str, Dict[str, Any]] = {}
            row["asset_visual_context"], row["asset_visual_issues"] = self._shot_asset_visual_context(script, frame, resolved, dimensions)
            row["asset_dimensions"] = dimensions
            row["visual_source_hash"] = self._workbench_visual_source_hash(
                script, frame, row, resolved,
            )
        return sheet

    @staticmethod
    def _shot_character_use(script: Script, frame: StoryboardFrame, asset_id: str) -> Optional[Any]:
        return next((use for use in script.episode_character_uses
                     if frame.character_use_ids.get(use.project_character_id) == use.use_id
                     and asset_id in (use.project_character_id, use.selected_asset_id)), None)

    def _shot_asset_visual_context(self, script: Script, frame: StoryboardFrame,
                                   resolved: Dict[str, List[Any]],
                                   dimensions: Optional[Dict[str, Dict[str, Any]]] = None) -> Tuple[str, List[str]]:
        parts: List[str] = []
        issues: List[str] = []
        for asset_type, ids in (("character", frame.character_ids), ("prop", frame.prop_ids)):
            assets = {item.id: item for item in resolved.get(f"{asset_type}s", [])}
            for asset_id in ids:
                selected_use = self._shot_character_use(script, frame, asset_id) if asset_type == "character" else None
                effective_asset_id = selected_use.selected_asset_id if selected_use else asset_id
                asset = assets.get(effective_asset_id)
                if asset is None:
                    issues.append(f"{asset_type}:{effective_asset_id}:missing_asset")
                    continue
                variants = {item.id: item for item in self._asset_image_variants(asset, asset_type)}
                selected_ids = frame.workbench_reference_variant_ids.get(effective_asset_id, [])
                if selected_use:
                    selected_ids = [selected_use.selected_variant_id]
                if not selected_ids:
                    selected_id = self._selected_asset_variant_id(asset, asset_type)
                    selected_ids = [selected_id] if selected_id else []
                if any(variant_id not in variants for variant_id in selected_ids):
                    issues.append(f"{asset_type}:{effective_asset_id}:missing_variant")
                    continue
                record = asset.character_design if asset_type == "character" else asset.asset_design
                revisions = record.get("design_revisions") if isinstance(record, dict) else None
                revisions = revisions if isinstance(revisions, list) else []
                if not revisions:
                    continue
                revision_ids = {
                    getattr(getattr(variants[variant_id], "submission_snapshot", None),
                            "design_revision_at_submission", None)
                    for variant_id in selected_ids
                }
                revision_ids.discard(None)
                if len(revision_ids) > 1:
                    issues.append(f"{asset_type}:{effective_asset_id}:mixed_design_revisions")
                    continue
                revision_id = next(iter(revision_ids)) if revision_ids else revisions[-1].get("revision")
                selected_revision = next((item for item in revisions
                                          if isinstance(item, dict) and item.get("revision") == revision_id), None)
                if not selected_revision or not isinstance(selected_revision.get("design"), dict):
                    issues.append(f"{asset_type}:{effective_asset_id}:missing_design_revision")
                    continue
                design = selected_revision["design"]
                if asset_type == "character":
                    identity = design.get("identity") if isinstance(design.get("identity"), dict) else {}
                    features = identity.get("features") if isinstance(identity.get("features"), dict) else {}
                    height = features.get("height")
                    if isinstance(height, str) and height.strip():
                        if dimensions is not None:
                            dimensions[f"character:{effective_asset_id}"] = {
                                "height": height.strip(), "design_revision": revision_id,
                            }
                    descriptions = []
                    for key in ("identity", "look"):
                        section = design.get(key)
                        if not isinstance(section, dict):
                            continue
                        notes = section.get("visual_notes")
                        if not isinstance(notes, str) or not notes.strip():
                            features = section.get("features")
                            notes = "、".join(str(value).strip() for value in features.values()
                                             if isinstance(value, str) and value.strip()) if isinstance(features, dict) else ""
                        if notes:
                            descriptions.append(notes.strip()[:240])
                    description = "；".join(descriptions)
                    if isinstance(height, str) and height.strip() and height.strip() not in description:
                        description = "；".join(filter(None, [description, f"身高：{height.strip()}"]))
                else:
                    notes = design.get("visual_notes")
                    description = notes.strip()[:240] if isinstance(notes, str) else ""
                    measure = design.get("dimensions")
                    length = measure.get("length_cm") if isinstance(measure, dict) else None
                    if isinstance(length, (int, float)) and not isinstance(length, bool) and length > 0:
                        if dimensions is not None:
                            dimensions[f"prop:{effective_asset_id}"] = {
                                "length_cm": length, "design_revision": revision_id,
                            }
                        description = "；".join(filter(None, [description, f"全长：{length:g}厘米"]))
                if description:
                    label = "角色" if asset_type == "character" else "道具"
                    parts.append(f"{label}{asset.name}：{description}")
        if frame.crowd_instances:
            self._validate_crowd_instances(script, frame.crowd_instances)
            series = self.series_store[script.series_id]
            roster = {item.extra_id: item for item in series.extra_roster}
            for instance in frame.crowd_instances:
                entry = roster[instance.extra_id or instance.template_id]
                details = [entry.label, f"{instance.layer}层", instance.region]
                if entry.kind == "fixed_extra":
                    details.extend([entry.height, entry.body_build, entry.wardrobe])
                else:
                    details.extend([entry.body_build, entry.wardrobe, entry.palette])
                if instance.variant_ids:
                    details.append("变体：" + ",".join(instance.variant_ids))
                details.extend([instance.facing, instance.motion])
                parts.append("群演：" + "；".join(value for value in details if value))
        return "\n".join(parts), issues

    def _workbench_visual_source_hash(self, script: Script, frame: StoryboardFrame,
                                      row: Optional[Dict[str, Any]] = None,
                                      resolved: Optional[Dict[str, List[Any]]] = None) -> str:
        if row is None:
            row = next(item for item in self.storyboard_continuity_sheet(script.id)["rows"]
                       if item["frame_id"] == frame.id)
        resolved = resolved or self.resolve_project_assets(script)
        asset_sources = []
        for asset_type, ids in (
            ("scene", [frame.scene_id]), ("character", frame.character_ids), ("prop", frame.prop_ids),
        ):
            assets = {item.id: item for item in resolved.get(f"{asset_type}s", [])}
            for asset_id in ids:
                selected_use = self._shot_character_use(script, frame, asset_id) if asset_type == "character" else None
                effective_asset_id = selected_use.selected_asset_id if selected_use else asset_id
                asset = assets.get(effective_asset_id)
                if asset is None:
                    asset_sources.append([asset_type, effective_asset_id, "missing"])
                    continue
                record = asset.character_design if asset_type == "character" else asset.asset_design
                revisions = record.get("design_revisions") if isinstance(record, dict) else None
                latest = revisions[-1] if isinstance(revisions, list) and revisions else None
                variants = {item.id: item for item in self._asset_image_variants(asset, asset_type)}
                selected_ids = frame.workbench_reference_variant_ids.get(effective_asset_id)
                if selected_use:
                    selected_ids = [selected_use.selected_variant_id]
                if not selected_ids:
                    selected_id = self._selected_asset_variant_id(asset, asset_type)
                    selected_ids = [selected_id] if selected_id else []
                selected = [[variant_id, getattr(variants.get(variant_id), "media_id", None),
                             variant_id in variants] for variant_id in selected_ids]
                asset_sources.append([asset_type, effective_asset_id, latest, selected])
        reviewed_looks = [
            [use.project_character_id, use.selected_asset_id, use.selected_asset_revision,
             use.selected_variant_id, use.selected_media_id]
            for use in script.episode_character_uses
            if frame.character_use_ids.get(use.project_character_id) == use.use_id
        ]
        payload = {
            "fields": row["fields"], "scene_design_revision": row["scene_design_revision"],
            "scene_baseline": row.get("scene_baseline", {}),
            "style_hash": row["style_hash"], "reference": row["reference"],
            "asset_sources": asset_sources,
            "asset_visual_context": row.get("asset_visual_context", ""),
            "asset_dimensions": row.get("asset_dimensions", {}),
            "asset_visual_issues": row.get("asset_visual_issues", []),
            "selected_variants": frame.workbench_reference_variant_ids,
            "crowd_instances": [item.model_dump(mode="json") for item in frame.crowd_instances],
            "reviewed_looks": reviewed_looks,
            "camera_movement_structured": frame.camera_movement_structured.model_dump(mode="json")
            if hasattr(frame.camera_movement_structured, "model_dump") else frame.camera_movement_structured,
            "negative_prompt_override": frame.negative_prompt_override,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

    def save_shot_visual_preset(
        self,
        script_id: str,
        frame_id: str,
        name: str,
        visual_design: Optional[Dict[str, Any]] = None,
        compiled_prompt: str = "",
        source_variant_id: Optional[str] = None,
        source_scene_revision: Optional[int] = None,
    ) -> Optional[ShotVisualPreset]:
        """Save a reviewed shot design as a project-scoped immutable snapshot."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return None
            frame = next((item for item in (script.frames or []) if item.id == frame_id), None)
            if not frame:
                return None
            design = copy.deepcopy(visual_design)
            if design is None:
                current_design = frame.shot_visual_design
                if isinstance(current_design, dict):
                    design = copy.deepcopy(current_design.get("visual_design") or {})
                else:
                    design = copy.deepcopy(current_design.visual_design if current_design else {})
            if not isinstance(design, dict):
                raise ValueError("visual_design must be an object")
            if not str(name or "").strip():
                raise ValueError("visual preset name is required")
            preset = ShotVisualPreset(
                name=str(name).strip(),
                scene_id=frame.scene_id,
                source_frame_id=frame.id,
                source_variant_id=source_variant_id or (frame.shot_visual_design.get("source_variant_id") if isinstance(frame.shot_visual_design, dict) else (frame.shot_visual_design.source_variant_id if frame.shot_visual_design else None)),
                source_scene_revision=source_scene_revision or (frame.shot_visual_design.get("source_scene_revision") if isinstance(frame.shot_visual_design, dict) else (frame.shot_visual_design.source_scene_revision if frame.shot_visual_design else None)),
                visual_design=design,
                compiled_prompt=str(compiled_prompt or (frame.shot_visual_design.get("compiled_prompt") if isinstance(frame.shot_visual_design, dict) else (frame.shot_visual_design.compiled_prompt if frame.shot_visual_design else ""))),
            )
            existing_presets = list(getattr(script, "shot_visual_presets", []) or [])
            script.shot_visual_presets = [*existing_presets, preset]
            self._save_data()
            return preset

    def apply_shot_visual_preset(
        self,
        script_id: str,
        frame_id: str,
        preset_id: str,
        apply_mode: str = "parameters_only",
        selected_fields: Optional[List[str]] = None,
    ) -> Optional[StoryboardFrame]:
        """Apply an explicitly selected reference as an immutable snapshot.

        ``image_only`` and ``image_and_context`` are the new reviewable modes.
        The two ``parameters_*`` modes remain for old saved projects.
        """
        valid_modes = {
            "parameters_only", "parameters_with_reference", "image_only", "image_and_context",
        }
        if apply_mode not in valid_modes:
            raise ValueError("invalid visual preset apply_mode")
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return None
            frame = next((item for item in (script.frames or []) if item.id == frame_id), None)
            if not frame:
                return None
            preset, candidate, source_frame, source_asset, source_variant, source_scope = self._visual_reference_projection_candidate(
                script, frame, preset_id,
            )
            include_image = apply_mode in ("parameters_with_reference", "image_only", "image_and_context")
            include_context = apply_mode in ("parameters_only", "image_and_context") or (
                apply_mode == "parameters_with_reference" and selected_fields is not None
            )
            projection: Optional[StoryboardReferenceProjectionSnapshot] = None
            if include_context and selected_fields is not None:
                projection = select_projection_fields(candidate, selected_fields)
                projection = projection.model_copy(update={
                    "include_reference_image": include_image,
                })
            elif apply_mode == "image_only":
                projection = select_projection_fields(candidate, [])
            if include_image:
                if not source_variant:
                    raise ValueError("visual preset reference variant is unavailable")
                source_key = image_variant_storage_key(source_variant)
                frame.t2i_image_urls = [*([u for u in (frame.t2i_image_urls or []) if u != source_key]), source_key][-self._T2I_HISTORY_LIMIT:]
                frame.t2i_selected_index = len(frame.t2i_image_urls) - 1
                source_asset_id = preset.source_asset_id if preset.source_asset_id else None
                reference = StoryboardReference(
                    kind="scene" if source_asset_id else "upload",
                    url=source_key or source_variant.url,
                    media_id=source_variant.media_id,
                    label=preset.name,
                    source_asset_id=source_asset_id,
                    source_variant_id=source_variant.id,
                )
                previous_projection = frame.reference_visual_projection
                old_refs = [item for item in frame.reference_package.references
                            if not (
                                (item.source_asset_id == reference.source_asset_id
                                 and item.source_variant_id == reference.source_variant_id)
                                or (previous_projection and item.source_asset_id == previous_projection.source_asset_id
                                    and item.source_variant_id == previous_projection.source_variant_id)
                            )]
                frame.reference_package.references = [*old_refs, reference]
                frame.reference_package.confirmed = True
                frame.reference_package.revision += 1
                frame.reference_package.updated_at = time.time()
                # Pin only library assets. A frame-rendered variant has no
                # asset-library revision and remains identified by frame ID.
                if source_asset_id:
                    frame.reference_package.asset_revision_pins = self._pin_frame_assets(
                        script, frame, frame.reference_package,
                    )
            if projection is not None:
                frame.reference_visual_projection = projection
            # Keep the older snapshot surface readable for existing clients,
            # but it contains only the selected structured categories.
            visual_design = projection.visual_design if projection else (
                copy.deepcopy(preset.visual_design) if apply_mode in ("parameters_only", "parameters_with_reference") else {}
            )
            compiled_prompt = "\n".join(reference_projection_prompt_clauses(
                projection, frame, self._storyboard_scene_asset(script, frame),
            )) if projection else ""
            frame.shot_visual_design = ShotVisualDesignSnapshot(
                visual_design=copy.deepcopy(visual_design),
                compiled_prompt=compiled_prompt,
                source_preset_id=preset.id,
                source_asset_id=preset.source_asset_id if include_image else None,
                source_frame_id=preset.source_frame_id if include_image else None,
                source_variant_id=preset.source_variant_id if include_image else None,
                source_media_id=getattr(source_variant, "media_id", None) if include_image else None,
                source_asset_revision=getattr(source_asset, "asset_revision", None) or None if include_image else None,
                source_scope=source_scope if include_image else None,
                selected_fields=list(projection.selected_fields) if projection else [],
                source_scene_revision=preset.source_scene_revision,
                apply_mode=("parameters_with_reference" if include_image else "parameters_only"),
                revision=(frame.shot_visual_design.revision + 1) if frame.shot_visual_design else 1,
            )
            frame.updated_at = time.time()
            self._save_data()
            return frame

    def upload_t2i_frame(
        self,
        script_id: str,
        frame_id: str,
        file_path: str,
    ) -> Optional["StoryboardFrame"]:
        """Append an uploaded image to a frame's T2I history and auto-select it.

        Mirrors `update_frame_workbench`'s clamping rules (≤ _T2I_HISTORY_LIMIT
        FIFO; t2i_selected_index → index of the newly appended URL). Caller is
        expected to have already saved the file under output/uploads/ and pass
        the relative URL path the frontend can resolve via /files.

        Returns the updated frame, or None if script/frame can't be found.
        """
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return None
            frames = getattr(script, "frames", None) or []
            frame = next((f for f in frames if getattr(f, "id", None) == frame_id), None)
            if not frame:
                return None
            current = list(getattr(frame, "t2i_image_urls", None) or [])
            current.append(file_path)
            # Same FIFO cap as update_frame_workbench so uploads can't grow
            # the history unbounded either.
            if len(current) > self._T2I_HISTORY_LIMIT:
                current = current[-self._T2I_HISTORY_LIMIT:]
            frame.t2i_image_urls = current
            # Newly uploaded image becomes the active首帧 — Issue 10 design
            # requires the upload immediately unlocks Step 2.
            frame.t2i_selected_index = len(current) - 1
            frame.updated_at = time.time()
            try:
                self._save_data()
            except Exception:
                logger.warning("upload_t2i_frame: save failed")
            return frame

    def mark_video_task_failed(
        self, script_id: str, task_id: str, error_message: str
    ) -> bool:
        """Belt-and-suspenders setter used by BG-task wrappers when an
        exception escapes the pipeline's own try/except. Writes
        status='failed' + error so the UI never sees an eternal
        spinner. Also used by the cancel endpoint. Returns True when a
        task was found and marked."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                return False
            tasks = getattr(script, "video_tasks", None) or []
            task = next((t for t in tasks if getattr(t, "id", None) == task_id), None)
            if not task:
                return False
            if getattr(task, "status", None) == "completed":
                # Already successfully completed — don't downgrade on a
                # spurious wrapper exception or a late cancel.
                return False
            task.status = "failed"
            try:
                if not getattr(task, "error", None):
                    task.error = error_message
            except Exception:
                pass
            try:
                self._save_data()
            except Exception:
                logger.warning("mark_video_task_failed: save failed")
            return True

    def _resolve_video_backend(self, model_name: str) -> str:
        if (model_name or "").startswith("uniart/"):
            return "uniart"
        if (model_name or "").startswith(("nsfw/", "greena/")):
            raise ValueError("Unsupported model in the selected adapter")
        try:
            return resolve_provider_backend(model_name)
        except (KeyError, ValueError):
            logger.debug(
                "Provider backend not registered for video model %s, defaulting to dashscope.",
                model_name,
            )
            return "dashscope"
        except Exception as e:
            logger.warning(
                "Unexpected error resolving provider backend for video model %s: %s. "
                "Falling back to dashscope.",
                model_name,
                e,
            )
            return "dashscope"

    # ... (existing methods)

    def export_project(self, script_id: str, options: Dict[str, Any]) -> str:
        """Step 7: Export project to final video."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        export_url = self.export_manager.render_project(script, options)
        return export_url

    def _load_data(self) -> Dict[str, Script]:
        self._unloaded_scripts = {}
        self._project_load_error = False
        if not os.path.exists(self.data_file):
            return {}
        try:
            with open(self.data_file, 'r') as f:
                data = json.load(f)
        except Exception as e:
            logger.error(f"Failed to load data: {e}")
            self._project_load_error = True
            return {}
        scripts = {}
        for script_id, payload in data.items():
            try:
                scripts[script_id] = Script(**payload)
            except Exception:
                logger.exception("Failed to load project %s", script_id)
                self._unloaded_scripts[script_id] = payload
        return scripts

    def _initialize_asset_revisions(self) -> None:
        for owner in (*self.scripts.values(), *self.series_store.values(), self.library_store):
            for asset in owner.characters + owner.scenes + owner.props:
                if not asset.asset_revisions:
                    commit_asset_revision(asset)

    def _save_data(self):
        """Save data with thread lock to prevent concurrent write issues."""
        with self._save_lock:
            temp_path = None
            try:
                if getattr(self, "_project_load_error", False):
                    raise RuntimeError("Project store failed to load; refusing to overwrite it")
                for script in self.scripts.values():
                    for asset in script.characters + script.scenes + script.props:
                        commit_asset_revision(asset)
                os.makedirs(os.path.dirname(self.data_file), exist_ok=True)
                payload = {**getattr(self, "_unloaded_scripts", {}),
                           **{k: v.dict() for k, v in self.scripts.items()}}
                with tempfile.NamedTemporaryFile('w', dir=os.path.dirname(self.data_file),
                                                 prefix='.projects-', delete=False) as f:
                    temp_path = f.name
                    json.dump(payload, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp_path, self.data_file)
            except Exception as e:
                logger.error(f"Failed to save data: {e}")
                raise
            finally:
                if temp_path and os.path.exists(temp_path):
                    os.unlink(temp_path)

    def _repair_series_bindings(self):
        """Repair episodes listed in series.episode_ids that have series_id=None."""
        repaired = False
        for series_id, series in self.series_store.items():
            for ep_id in series.episode_ids:
                script = self.scripts.get(ep_id)
                same_owner = (
                    script
                    and script.owner_profile_id
                    and script.owner_profile_id == series.owner_profile_id
                )
                if same_owner and not script.series_id:
                    script.series_id = series_id
                    if not script.episode_number:
                        script.episode_number = series.episode_ids.index(ep_id) + 1
                    repaired = True
                    logger.info(f"Repaired series binding: episode {ep_id} → series {series_id}")
        if repaired:
            self._save_data()

    @staticmethod
    def _asset_has_uploaded_image(asset: Any) -> bool:
        """Return whether an asset already has a usable uploaded image.

        The canonical character reference lives in ``reference_sheet`` while
        older records may still use one of the legacy image containers.  The
        helper intentionally checks the explicit upload provenance flag so a
        partially generated asset is not mistaken for a completed upload.
        """
        if asset is None:
            return False
        containers = (
            [
                getattr(asset, "reference_sheet", None),
                getattr(asset, "full_body_asset", None),
                getattr(asset, "three_view_asset", None),
                getattr(asset, "headshot_asset", None),
            ]
            if hasattr(asset, "reference_sheet")
            else [getattr(asset, "image_asset", None)]
        )
        for container in containers:
            if container is None:
                continue
            variants = getattr(container, "image_variants", None)
            if variants is None:
                variants = getattr(container, "variants", None)
            if any(
                getattr(variant, "is_uploaded_source", False)
                and bool(getattr(variant, "url", None))
                for variant in (variants or [])
            ):
                return True
        return False

    def _migrate_uploaded_asset_statuses(self) -> None:
        """Mark upload-only assets ready when older records still say pending.

        Uploads predating the status fix already contain a selected reference
        image but remain ``pending`` because no generation task ran.  Repair
        only that safe, explicit state at startup; failed/processing
        generations remain untouched.
        """
        def repair_assets(resources: Any) -> bool:
            changed = False
            containers = resources.values() if isinstance(resources, dict) else [resources]
            for resource in containers:
                for collection_name in ("characters", "scenes", "props"):
                    for asset in getattr(resource, collection_name, []) or []:
                        status = getattr(asset, "status", None)
                        if status in (GenerationStatus.PENDING, GenerationStatus.PENDING.value) and self._asset_has_uploaded_image(asset):
                            asset.status = GenerationStatus.COMPLETED
                            changed = True
            return changed

        if repair_assets(self.scripts):
            self._save_data()
        if repair_assets(self.series_store):
            self._save_series_data()
        if repair_assets(self.library_store):
            self._save_library_data()

    @staticmethod
    def _initial_model_settings(owner_user_id: Optional[str], owner_profile_id: Optional[str]) -> ModelSettings:
        """New containers inherit their owner's catalog, not another gateway's defaults."""
        settings = ModelSettings()
        if not owner_user_id or not owner_profile_id:
            return settings
        from ..identity import UserContext
        from ..user_config import get_user_config_store
        from ...utils.provider_catalog import fetch_selected_catalog, gateway_adapter
        identity = UserContext(owner_user_id, owner_profile_id, owner_user_id, "")
        store = get_user_config_store()
        if gateway_adapter(store.get_public(identity)) is None:
            return settings
        models = fetch_selected_catalog(store.get_runtime_uniart(identity))
        for field, capability in (("t2i_model", "t2i"), ("i2i_model", "i2i"), ("image_model", "t2i"),
                                  ("i2v_model", "i2v"), ("r2v_model", "r2v")):
            choices = [model["id"] for model in models if capability in model.get("capabilities", [])]
            if not choices:
                raise ValueError(f"Selected adapter catalog has no {capability} model")
            setattr(settings, field, choices[0])
        return settings

    def create_project(
        self,
        title: str,
        text: str,
        skip_analysis: bool = False,
        workflow_mode: str = "i2v_legacy",
        series_id: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        owner_profile_id: Optional[str] = None,
        source_script_document_id: Optional[str] = None,
    ) -> Script:
        """Step 1: Parse novel and create project.

        When `series_id` is provided the new project is bound as the next
        episode of that existing series (episode_number = current max
        episode number in the series + 1) via the same
        `add_episode_to_series` mechanism used elsewhere. When `series_id`
        is None the behavior is the original standalone-project path,
        bit-for-bit unchanged.
        """
        if series_id and not self.get_series(series_id, owner_profile_id):
            raise ValueError("Series not found")

        initial_settings = (self.get_series(series_id, owner_profile_id).model_settings.model_copy(deep=True)
                            if series_id else self._initial_model_settings(owner_user_id, owner_profile_id))
        if skip_analysis:
            script = self.script_processor.create_draft_script(title, text)
        else:
            script = self.script_processor.parse_novel(title, text)

        script.model_settings = initial_settings
        script.workflow_mode = workflow_mode
        script.owner_user_id = owner_user_id
        script.owner_profile_id = owner_profile_id
        script.source_script_document_id = source_script_document_id
        self._record_source_text(script, script.original_text)
        self.stamp_owned_children(script)
        self.scripts[script.id] = script
        self._save_data()

        # Optional series binding (T9). Reuses add_episode_to_series so the
        # episode_ids / series_id / episode_number wiring matches every
        # other "attach episode to series" path. add_episode_to_series
        # mutates the in-memory script in place (same object reference) and
        # persists both projects.json and series.json.
        if series_id:
            existing = self.get_series_episodes(series_id)
            max_ep = max([ep.episode_number for ep in existing if ep.episode_number] or [0])
            self.add_episode_to_series(
                series_id,
                script.id,
                episode_number=max_ep + 1,
                owner_profile_id=owner_profile_id,
            )
        return script
    
    def extract_preview(self, script_id: str, text: str) -> Script:
        """Run entity extraction without saving. Cache result for subsequent apply."""
        existing_script = self.scripts.get(script_id)
        if not existing_script:
            raise ValueError("Script not found")
        custom_extraction = getattr(getattr(existing_script, "prompt_config", None), "entity_extraction", "")
        new_script = self.script_processor.parse_novel(existing_script.title, text, custom_extraction)
        self._extraction_cache[script_id] = (time.time(), new_script)
        return new_script

    @staticmethod
    def _record_source_text(script: Script, text: str) -> bool:
        """Archive the current source before changing the compatibility read model."""
        text = text or ""
        if not script.source_revisions:
            script.source_revisions.append(ScriptSourceRevision(
                revision=script.source_revision,
                content_hash=source_version(script.original_text),
                text=script.original_text,
                created_at=script.created_at,
            ))
        latest = script.source_revisions[-1]
        if latest.revision != script.source_revision or latest.text != script.original_text:
            raise ValueError("Script source revision does not match current text")
        if text == script.original_text:
            return False
        script.source_revision += 1
        script.original_text = text
        script.source_revisions.append(ScriptSourceRevision(
            revision=script.source_revision,
            content_hash=source_version(text),
            text=text,
            created_at=time.time(),
        ))
        script.director_review_required = True
        if script.episode_understanding:
            script.episode_understanding.status = "stale"
            script.episode_understanding.incoming_handoff = {}
            script.episode_understanding.outgoing_handoff = {}
            script.episode_understanding.source_refs = []
        return True

    def update_script_text(self, script_id: str, text: str) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            if self._record_source_text(script, text):
                script.updated_at = time.time()
            self._save_data()
            return script

    def reparse_project(self, script_id: str, text: str,
                        draft: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> Script:
        """Re-parse the text for an existing project, replacing all entities."""
        existing_script = self.scripts.get(script_id)
        if not existing_script:
            raise ValueError("Script not found")

        # Applying an explicit draft must persist exactly what the user reviewed,
        # even when the short-lived preview cache has expired.
        cached = self._extraction_cache.pop(script_id, None)
        if draft is not None:
            normalized = {key: list(draft.get(key, [])) for key in ("characters", "crowd_groups", "scenes", "props")}
            new_script = self.script_processor._create_script_from_data(
                existing_script.title, text, normalized
            )
        elif cached and (time.time() - cached[0]) < 300 and cached[1].original_text == text:
            new_script = cached[1]
        else:
            custom_extraction = getattr(getattr(existing_script, "prompt_config", None), "entity_extraction", "")
            new_script = self.script_processor.parse_novel(existing_script.title, text, custom_extraction)
        
        # Preserve the original script ID and timestamps
        new_script.id = existing_script.id
        new_script.created_at = existing_script.created_at
        new_script.updated_at = time.time()

        # Extraction creates a new Script, but ownership belongs to the
        # existing project, never to the parser or its cached result.
        new_script.owner_user_id = existing_script.owner_user_id
        new_script.owner_profile_id = existing_script.owner_profile_id
        self.stamp_owned_children(new_script)

        self._record_source_text(existing_script, text)
        new_script.original_text = existing_script.original_text
        new_script.source_revision = existing_script.source_revision
        new_script.source_revisions = [item.model_copy(deep=True) for item in existing_script.source_revisions]
        new_script.fact_ledger_revision = existing_script.fact_ledger_revision
        new_script.fact_ledger = [item.model_copy(deep=True) for item in existing_script.fact_ledger]
        new_script.fact_ledger_revisions = [
            item.model_copy(deep=True) for item in existing_script.fact_ledger_revisions
        ]
        new_script.fact_ledger_draft_revision = existing_script.fact_ledger_draft_revision
        new_script.fact_ledger_draft_source_revision = existing_script.fact_ledger_draft_source_revision
        new_script.fact_ledger_draft = [item.model_copy(deep=True) for item in existing_script.fact_ledger_draft]
        new_script.fact_ledger_draft_updated_at = existing_script.fact_ledger_draft_updated_at
        new_script.director_profile_revisions = [
            item.model_copy(deep=True) for item in existing_script.director_profile_revisions
        ]
        new_script.director_profile_draft = (
            existing_script.director_profile_draft.model_copy(deep=True)
            if existing_script.director_profile_draft else None
        )
        new_script.director_profile_draft_revision = existing_script.director_profile_draft_revision
        new_script.director_profile_draft_source_revision = existing_script.director_profile_draft_source_revision
        new_script.director_profile_draft_updated_at = existing_script.director_profile_draft_updated_at
        new_script.director_style_hash = existing_script.director_style_hash
        new_script.director_series_revision = existing_script.director_series_revision
        new_script.director_shooting_plan_revisions = [
            item.model_copy(deep=True) for item in existing_script.director_shooting_plan_revisions
        ]
        new_script.director_shooting_plan_draft = (
            existing_script.director_shooting_plan_draft.model_copy(deep=True)
            if existing_script.director_shooting_plan_draft else None
        )
        new_script.director_shooting_plan_draft_revision = existing_script.director_shooting_plan_draft_revision
        new_script.director_shooting_plan_draft_updated_at = existing_script.director_shooting_plan_draft_updated_at
        new_script.director_review_required = existing_script.director_review_required
        
        # Preserve project-level settings
        new_script.art_direction = existing_script.art_direction
        new_script.model_settings = existing_script.model_settings
        new_script.style_preset = existing_script.style_preset
        new_script.style_prompt = existing_script.style_prompt
        new_script.merged_video_url = existing_script.merged_video_url
        new_script.workflow_mode = existing_script.workflow_mode
        # Preserve series binding — the freshly parsed Script defaults
        # series_id/episode_number to None, which would orphan an episode
        # mid-reparse and break the Reconcile suggestions endpoint
        # (it returns [] for any project without a series_id). Same for
        # prompt_config, default_generation_mode, bgm_url, mix_settings —
        # all project-level fields unrelated to entity extraction.
        # custom_voices lives on Series, NOT Script — do not touch it here.
        new_script.series_id = existing_script.series_id
        new_script.episode_number = existing_script.episode_number
        new_script.prompt_config = existing_script.prompt_config
        new_script.default_generation_mode = existing_script.default_generation_mode
        new_script.bgm_url = existing_script.bgm_url
        new_script.mix_settings = existing_script.mix_settings
        
        # Replace the script in memory
        self.scripts[script_id] = new_script
        self._save_data()
        return new_script


    def generate_assets(self, script_id: str) -> Script:
        """Step 2: Generate character and scene assets (Batch)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        series = self.get_series(script.series_id) if script.series_id else None
        model_name = series.model_settings.t2i_model if series else script.model_settings.t2i_model
            
        logger.info(f"Generating assets for script {script.id}")
        
        # Sort characters: Base characters first (those without base_character_id)
        sorted_chars = sorted(script.characters, key=lambda c: 0 if not c.base_character_id else 1)

        for char in sorted_chars:
            self.generate_asset(script_id, char.id, "character", model_name=model_name)
            
        for scene in script.scenes:
            self.generate_asset(script_id, scene.id, "scene", model_name=model_name)
            
        for prop in script.props:
            self.generate_asset(script_id, prop.id, "prop", model_name=model_name)
            
        self._save_data()
        return script

    def _asset_generation_model(self, script: Script, requested_model: Optional[str]) -> str:
        if script.series_id:
            series = self.series_store.get(script.series_id)
            if not series:
                raise ValueError("Series not found")
            return series.model_settings.t2i_model
        return requested_model or script.model_settings.t2i_model

    @staticmethod
    def _validate_character_design_pages(attributes: Dict[str, Any], asset_type: str) -> Dict[str, Any]:
        if "custom_design_pages" not in attributes:
            return attributes
        from .models import CharacterDesignPage
        pages = attributes["custom_design_pages"]
        if asset_type != "character" or not isinstance(pages, list) or len(pages) > 50:
            raise ValueError("Character design pages must be a list of at most 50 pages")
        normalized = [CharacterDesignPage.model_validate(page).model_dump() for page in pages]
        if len({page["id"] for page in normalized}) != len(normalized):
            raise ValueError("Character design page IDs must be unique")
        return {**attributes, "custom_design_pages": normalized}

    @staticmethod
    def _validate_character_design_page(asset: Any, asset_type: str, generation_type: str) -> None:
        if generation_type.startswith("design:"):
            page_id = generation_type.removeprefix("design:")
            if asset_type != "character" or not any(page["id"] == page_id for page in asset.custom_design_pages):
                raise ValueError("Character design page is closed or unavailable")

    @staticmethod
    def _confirmed_asset_design_revision(asset: Any, asset_type: str) -> Optional[int]:
        record = (asset.character_design if asset_type == "character" else asset.asset_design) or {}
        revisions = record.get("design_revisions") or []
        if not revisions:
            return None
        revision = revisions[-1].get("revision")
        return revision if isinstance(revision, int) and revision >= 1 else None

    @staticmethod
    def _stamp_submission_on_new_variants(
        asset: Any, asset_type: str, before_ids: set[str], snapshot: Optional[Dict[str, Any]],
    ) -> None:
        if not snapshot:
            return
        frozen = AssetImageSubmissionSnapshot.model_validate(snapshot)
        for variant in ComicGenPipeline._asset_image_variants(asset, asset_type):
            if variant.id not in before_ids:
                variant.submission_snapshot = frozen.model_copy(deep=True)

    @classmethod
    def _asset_submission_snapshot(
        cls, asset: Any, asset_type: str, *, prompt: str, negative_prompt: str,
        model_id: str, aspect_ratio: str, generation_type: str,
        image_generation_mode: str, batch_size: int = 1,
        reference: Any = None, references: Any = None, scene_tool: Any = None,
        edit_mode: str = "freeform",
    ) -> Dict[str, Any]:
        identities = ([reference] if reference else []) + list(references or [])
        asset_design = getattr(asset, "asset_design", None) if asset_type == "scene" else None
        visual_design = copy.deepcopy(asset_design.get("design_draft")) if isinstance(asset_design, dict) else None
        return AssetImageSubmissionSnapshot(
            positive_prompt=prompt,
            negative_prompt=negative_prompt or "",
            selected_model_id=model_id,
            aspect_ratio=aspect_ratio,
            generation_type=generation_type,
            batch_size=batch_size,
            image_generation_mode=image_generation_mode,
            edit_mode=edit_mode,
            reference_inputs=[AssetImageReferenceIdentity.model_validate(item) for item in identities],
            scene_tool=scene_tool,
            visual_design=visual_design,
            design_revision_at_submission=cls._confirmed_asset_design_revision(asset, asset_type),
        ).model_dump()

    @staticmethod
    def _asset_review_fingerprint(
        snapshot: Dict[str, Any], *, scope_id: str, asset_id: str,
        asset_type: str, is_series: bool,
    ) -> str:
        reviewed = {
            "scope": "series" if is_series else "project",
            "scope_id": scope_id,
            "asset_id": asset_id,
            "asset_type": asset_type,
            "submission": {key: value for key, value in snapshot.items() if key != "submitted_at"},
        }
        encoded = json.dumps(reviewed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _reference_semantic_prompt(self, owner, prompt: str, references) -> str:
        from ..reference_materials import append_reference_context, reference_context
        return append_reference_context(prompt, [reference_context(item, owner.owner_profile_id, output_root=self.output_root)
                                                 for item in references])

    def preview_asset_image_submission(
        self, scope_id: str, asset_id: str, asset_type: str, *,
        prompt: str, negative_prompt: str = "", model_name: Optional[str] = None,
        aspect_ratio: Optional[str] = None, generation_type: str = "all", resolution: Optional[str] = None,
        image_generation_mode: str = "text", batch_size: int = 1,
        reference: Any = None, references: Any = None, is_series: bool = False,
        scene_tool: Any = None, edit_mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Read-only projection of the exact reviewed request; never invokes a model."""
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset_type: {asset_type}")
        owner = self.get_series(scope_id) if is_series else self.scripts.get(scope_id)
        if owner is None:
            raise ValueError("Series not found" if is_series else "Script not found")
        if is_series:
            _series, asset = self._find_series_asset(scope_id, asset_id, asset_type)
        else:
            asset, _source = self._find_asset_with_source(owner, asset_id, asset_type)
            if asset is None:
                raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")
        self._validate_character_design_page(asset, asset_type, generation_type)
        normalized_reference = None
        if reference is not None:
            _url, normalized_reference = self._resolve_asset_library_reference(owner, reference)
        normalized_references = self._normalize_asset_references(references or [])
        normalized_scene_tool = None
        if scene_tool is not None:
            from .scene_image_tools import parse_scene_tool, scene_tool_prompt
            parsed = parse_scene_tool(scene_tool)
            if (is_series or asset_type != "scene" or image_generation_mode != "reference"
                    or reference is not None or batch_size != 1 or not normalized_references
                    or len(normalized_references) > 2
                    or normalized_references[0]["asset_type"] != "scene"
                    or normalized_references[0]["asset_id"] != asset_id
                    or (parsed.kind == "camera" and len(normalized_references) != 1)):
                raise InvalidAssetReference("scene tool requires its source scene variant first and at most one lighting reference")
            if prompt != scene_tool_prompt(parsed, len(normalized_references) == 2):
                raise InvalidAssetReference("scene tool prompt must match the reviewed compiled prompt")
            normalized_scene_tool = parsed.model_dump(exclude_none=True)
            expected_mode = "scene_lighting" if parsed.kind == "lighting" else "scene_camera"
            edit_mode = edit_mode or expected_mode
            if edit_mode != expected_mode:
                raise InvalidAssetReference("edit_mode must match scene_tool.kind")
        elif edit_mode not in (None, "freeform"):
            raise InvalidAssetReference("structured edit_mode requires scene_tool")
        edit_mode = edit_mode or "freeform"
        self._validate_asset_generation_mode(
            image_generation_mode, bool(normalized_reference or normalized_references),
        )
        for item in normalized_references:
            self._resolve_asset_library_reference(owner, item)
        requested_model = model_name or owner.model_settings.t2i_model
        effective_t2i = requested_model if is_series else self._asset_generation_model(owner, model_name)
        reference_limit = self._asset_reference_limit(effective_t2i)
        reference_count = len(normalized_references) + int(bool(normalized_reference))
        if reference_limit is not None and reference_count > reference_limit:
            raise InvalidAssetReference(f"model '{effective_t2i}' supports at most {reference_limit} referenced images")
        effective_model = (
            (owner.model_settings.i2i_model if is_series or not owner.series_id
             else self.series_store[owner.series_id].model_settings.i2i_model)
            if asset_type == "character" and generation_type in ("three_view", "headshot")
            else effective_t2i
        )
        effective_aspect = (
            getattr(owner.model_settings, f"{asset_type}_aspect_ratio")
            if is_series else aspect_ratio or getattr(owner.model_settings, f"{asset_type}_aspect_ratio")
        )
        from .assets import ASPECT_RATIO_TO_SIZE
        seedream = not is_series and effective_model == "nsfw/seedream_5.0Pro_nsfw"
        if resolution and (not seedream or resolution not in ("1K", "2K")):
            raise ValueError("Unsupported image resolution for this model")
        if seedream and effective_aspect not in ASPECT_RATIO_TO_SIZE:
            raise ValueError("Unsupported image aspect ratio")
        snapshot = self._asset_submission_snapshot(
            asset, asset_type, prompt=(prompt if generation_type.startswith("design:") else self._reference_semantic_prompt(owner, prompt, ([normalized_reference] if normalized_reference else []) + normalized_references)), negative_prompt=negative_prompt,
            model_id=effective_model, aspect_ratio=effective_aspect,
            generation_type=generation_type, image_generation_mode=image_generation_mode,
            batch_size=batch_size, reference=normalized_reference, references=normalized_references,
            scene_tool=normalized_scene_tool,
            edit_mode=edit_mode,
        )
        if seedream:
            snapshot["resolution"] = resolution or "1K"
        return {**{key: value for key, value in snapshot.items() if key != "submitted_at"},
                "fingerprint": self._asset_review_fingerprint(
                    snapshot, scope_id=scope_id, asset_id=asset_id,
                    asset_type=asset_type, is_series=is_series,
                )}

    def generate_asset(self, script_id: str, asset_id: str, asset_type: str, style_preset: str = None, reference_image_url: str = None, style_prompt: str = None, generation_type: str = "all", prompt: str = None, apply_style: bool = True, negative_prompt: str = None, batch_size: int = 1, model_name: str = None, aspect_ratio: str = None, use_reference_image: bool = True, reference: Any = None, references: Any = None, image_generation_mode: str = "text", _generation_task_id: Optional[str] = None, preserve_prompt: bool = False, scene_tool: Any = None, resolution: Optional[str] = None) -> Script:
        """Step 2: Generate a specific asset (character/scene/prop).
        If style_preset is None, uses the project's global style."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        parsed_scene_tool = None
        normalized_tool_references = []
        if scene_tool is not None:
            from .scene_image_tools import parse_scene_tool, scene_tool_prompt
            parsed_scene_tool = parse_scene_tool(scene_tool)
            normalized_tool_references = self._normalize_asset_references(references or [])
            if (asset_type != "scene" or image_generation_mode != "reference" or reference is not None or reference_image_url or
                    batch_size != 1 or not normalized_tool_references or len(normalized_tool_references) > 2 or
                    normalized_tool_references[0]["asset_type"] != "scene" or normalized_tool_references[0]["asset_id"] != asset_id or
                    (parsed_scene_tool.kind == "camera" and len(normalized_tool_references) != 1)):
                raise InvalidAssetReference("scene tool requires its source scene variant first and at most one lighting reference")
            compiled_prompt = scene_tool_prompt(parsed_scene_tool, len(normalized_tool_references) == 2)
            if prompt != compiled_prompt:
                raise InvalidAssetReference("scene tool prompt must match the reviewed compiled prompt")
            apply_style = False
        if references and (reference is not None or reference_image_url):
            raise InvalidAssetReference("multiple structured references cannot be combined with a singular legacy reference")
        self._validate_asset_generation_mode(
            image_generation_mode,
            bool(reference is not None or reference_image_url or references),
        )

        reference_provenance = None
        if reference is not None:
            # Structured identity always wins over the legacy URL. Resolve it
            # again during execution so a queued task cannot use a deleted or
            # cross-owner variant.
            reference_image_url, reference_provenance = self._resolve_asset_generation_reference(
                script,
                reference,
            )
            use_reference_image = True

        resolved_references = []
        reference_provenance_list = []
        if references:
            normalized_references = self._normalize_asset_references(references)
            for structured_reference in normalized_references:
                resolved, provenance = self._resolve_asset_generation_reference(script, structured_reference)
                resolved_references.append(resolved)
                reference_provenance_list.append(provenance)
        
        semantic_references = ([reference_provenance] if reference_provenance else []) + reference_provenance_list
        if prompt and not generation_type.startswith("design:"):
            prompt = self._reference_semantic_prompt(script, prompt, semantic_references)

        # Get effective model names from project settings if not overridden
        t2i_model = self._asset_generation_model(script, model_name)
        series = self.series_store.get(script.series_id) if script.series_id else None
        i2i_model = series.model_settings.i2i_model if series else script.model_settings.i2i_model
        
        # Get effective size based on asset type (aspect_ratio param overrides model_settings)
        from .assets import ASPECT_RATIO_TO_SIZE
        if aspect_ratio:
            effective_aspect = aspect_ratio
        elif asset_type == "character":
            effective_aspect = script.model_settings.character_aspect_ratio
        elif asset_type == "scene":
            effective_aspect = script.model_settings.scene_aspect_ratio
        elif asset_type == "prop":
            effective_aspect = script.model_settings.prop_aspect_ratio
        else:
            effective_aspect = "9:16"

        if asset_type == "character":
            default_size = "576*1024"
        elif asset_type == "scene":
            default_size = "1024*576"
        else:
            default_size = "1024*1024"

        effective_size = ASPECT_RATIO_TO_SIZE.get(effective_aspect, default_size)
        if resolution == "2K":
            effective_size = "*".join(str(int(side) * 2) for side in effective_size.split("*"))
        
        # Asset workbench prompts own composition and subject identity. Global
        # scene style and Director context are retained in lineage below, but
        # cannot be appended to an isolated character/prop/scene image.
        effective_positive_prompt = ""
        effective_negative_prompt = negative_prompt or ""
        director_profile = None
        director_execution = None

        director_profile = self.effective_director_profile(script)
        director_execution = self.director_execution_context(
            script,
            subject_ids=[asset_id],
            director_profile=director_profile,
        )
        episode_context_prompt = self._episode_asset_context_prompt(script, asset_type, asset_id)
        if asset_type == "scene" and not preserve_prompt and script.episode_visual_context and episode_context_prompt:
            # A scene asset may inherit its confirmed episode location/time
            # when it belongs to exactly one plan scene. Shared assets stay
            # generic so one episode cannot overwrite another scene's look.
            effective_positive_prompt = episode_context_prompt
        if not prompt:
            # Keep the generator's default subject prompt when no authored prompt was supplied.
            effective_positive_prompt = self._reference_semantic_prompt(script, effective_positive_prompt, semantic_references)
        generation_lineage = self.generation_lineage(
            script, director_profile, director_execution,
        )
        
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset_type: {asset_type}")
        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")

        with self._save_lock:
            target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target_asset is None:
                raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")
            if target_asset.status == GenerationStatus.PROCESSING:
                owned_task = self.asset_generation_tasks.get(_generation_task_id or "")
                if not owned_task or owned_task.get("asset_id") != asset_id or owned_task.get("script_id") != script_id:
                    raise AssetGenerationInProgress("Asset generation is already processing")
            target_asset.status = GenerationStatus.PROCESSING
            target_asset.generation_error = None
            before_variant_ids = {v.id for v in self._asset_image_variants(target_asset, asset_type)}
            if not target_asset.owner_user_id:
                target_asset.owner_user_id = script.owner_user_id
            if not target_asset.owner_profile_id:
                target_asset.owner_profile_id = script.owner_profile_id
            self._save_after_asset_mutation(source)
        
        try:
            # Generate with Art Direction style injected
            if asset_type == "character":
                # Pass generation_type and specific prompt if available
                # If prompt is provided (from Workbench), use it directly. 
                # Otherwise, asset_generator will construct it using effective_positive_prompt.
                # Note: If prompt is provided, we might still want to append style if it's not included?
                # For now, let's assume the Workbench passes the FULL prompt or we pass style separately.
                # The asset_generator.generate_character expects 'prompt' as the specific prompt.
                # If 'prompt' is None, it constructs one.
                # We should pass effective_positive_prompt as 'positive_prompt' (style suffix) to be appended if needed.
                self.asset_generator.generate_character(
                    target_asset, 
                    generation_type=generation_type, 
                    prompt=prompt, 
                    reference_image_url=reference_image_url,
                    use_reference_image=use_reference_image,
                    positive_prompt=effective_positive_prompt, # Used as style suffix if prompt is auto-generated
                    negative_prompt=effective_negative_prompt,
                    batch_size=batch_size,
                    model_name=t2i_model,
                    i2i_model_name=i2i_model,
                    size=effective_size,
                    reference_provenance=reference_provenance,
                    reference_image_urls=resolved_references,
                    reference_provenance_list=reference_provenance_list,
                    image_generation_mode=image_generation_mode,
                    preserve_prompt=preserve_prompt,
                )
            elif asset_type == "scene":
                self.asset_generator.generate_scene(
                    target_asset,
                    effective_positive_prompt,
                    effective_negative_prompt,
                    batch_size=batch_size,
                    model_name=t2i_model,
                    size=effective_size,
                    prompt=prompt,
                    reference_image_url=reference_image_url,
                    reference_provenance=reference_provenance,
                    reference_image_urls=resolved_references,
                    reference_provenance_list=reference_provenance_list,
                    image_generation_mode=image_generation_mode,
                    preserve_prompt=preserve_prompt,
                    scene_tool=parsed_scene_tool.model_dump() if parsed_scene_tool else None,
                    scene_tool_source_variant_id=normalized_tool_references[0]["variant_id"] if parsed_scene_tool else None,
                )
            elif asset_type == "prop":
                self.asset_generator.generate_prop(
                    target_asset,
                    effective_positive_prompt,
                    effective_negative_prompt,
                    batch_size=batch_size,
                    model_name=t2i_model,
                    size=effective_size,
                    prompt=prompt,
                    reference_image_url=reference_image_url,
                    reference_provenance=reference_provenance,
                    reference_image_urls=resolved_references,
                    reference_provenance_list=reference_provenance_list,
                    image_generation_mode=image_generation_mode,
                    preserve_prompt=preserve_prompt,
                )
                
            target_asset.status = GenerationStatus.COMPLETED
            target_asset.generation_error = None
            target_asset.generation_lineage = generation_lineage.model_copy(deep=True)
            target_asset.director_profile_revision = generation_lineage.director_profile_revision
            target_asset.director_profile_hash = generation_lineage.director_profile_hash
            target_asset.director_review_required = False
        except Exception as e:
            target_asset.status = GenerationStatus.FAILED
            target_asset.generation_error = str(e)
            raise e
        finally:
            queued_task = getattr(self, "asset_generation_tasks", {}).get(_generation_task_id or "")
            self._stamp_submission_on_new_variants(
                target_asset, asset_type, before_variant_ids,
                queued_task.get("submission_snapshot") if queued_task else None,
            )
            self._register_asset_media(
                target_asset,
                getattr(target_asset, "owner_profile_id", None) or script.owner_profile_id,
            )
            self._save_after_asset_mutation(source)

        return script

    def create_asset_generation_task(self, script_id: str, asset_id: str, asset_type: str,
                                      style_preset: str = None, reference_image_url: str = None,
                                      style_prompt: str = None, generation_type: str = "all",
                                      prompt: str = None, apply_style: bool = True,
                                      negative_prompt: str = None, batch_size: int = 1,
                                      model_name: str = None, aspect_ratio: str = None,
                                      reference: Any = None, references: Any = None,
                                      image_generation_mode: str = "text", preserve_prompt: bool = False,
                                       expected_review_fingerprint: Optional[str] = None,
                                      scene_tool: Any = None, edit_mode: Optional[str] = None,
                                      resolution: Optional[str] = None) -> Tuple[Script, str]:
        """Creates an async asset generation task and returns (script, task_id) immediately."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset_type: {asset_type}")
        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")
        self._validate_character_design_page(target_asset, asset_type, generation_type)
        normalized_scene_tool = None
        normalized_tool_references = []
        if scene_tool is not None:
            from .scene_image_tools import parse_scene_tool, scene_tool_prompt
            parsed_scene_tool = parse_scene_tool(scene_tool)
            normalized_scene_tool = parsed_scene_tool.model_dump()
            normalized_tool_references = self._normalize_asset_references(references or [])
            if (asset_type != "scene" or image_generation_mode != "reference" or reference is not None or reference_image_url or
                    batch_size != 1 or not normalized_tool_references or len(normalized_tool_references) > 2 or
                    normalized_tool_references[0]["asset_type"] != "scene" or normalized_tool_references[0]["asset_id"] != asset_id or
                    (parsed_scene_tool.kind == "camera" and len(normalized_tool_references) != 1)):
                raise InvalidAssetReference("scene tool requires its source scene variant first and at most one lighting reference")
            compiled_prompt = scene_tool_prompt(parsed_scene_tool, len(normalized_tool_references) == 2)
            if prompt != compiled_prompt:
                raise InvalidAssetReference("scene tool prompt must match the reviewed compiled prompt")
            apply_style = False
            expected_mode = "scene_lighting" if parsed_scene_tool.kind == "lighting" else "scene_camera"
            edit_mode = edit_mode or expected_mode
            if edit_mode != expected_mode:
                raise InvalidAssetReference("edit_mode must match scene_tool.kind")
        elif edit_mode not in (None, "freeform"):
            raise InvalidAssetReference("structured edit_mode requires scene_tool")
        edit_mode = edit_mode or "freeform"

        if references and (reference is not None or reference_image_url):
            raise InvalidAssetReference("multiple structured references cannot be combined with a singular legacy reference")
        self._validate_asset_generation_mode(
            image_generation_mode,
            bool(reference is not None or reference_image_url or references),
        )

        normalized_reference = None
        if reference is not None:
            # Validate both identity and media before creating the task. The
            # same IDs are resolved again when the background task executes.
            _resolved_reference, normalized_reference = self._resolve_asset_library_reference(
                script,
                reference,
            )
            # A structured library reference is the durable source of truth.
            # Do not retain a browser/provider URL alongside it in the async
            # snapshot; this also guarantees the structured reference wins if
            # an older client sends both fields.
            reference_image_url = None

        normalized_references = self._normalize_asset_references(references or [])
        effective_reference_model = self._asset_generation_model(script, model_name)
        reference_limit = self._asset_reference_limit(effective_reference_model)
        reference_count = len(normalized_references) + int(bool(normalized_reference or reference_image_url))
        if reference_limit is not None and reference_count > reference_limit:
            raise InvalidAssetReference(
                f"model '{effective_reference_model}' supports at most {reference_limit} referenced images"
            )
        # Resolve now to reject stale, deleted, or cross-owner inputs before a
        # paid asynchronous task can be persisted. Execution resolves again.
        for structured_reference in normalized_references:
            self._resolve_asset_library_reference(script, structured_reference)

        task_id = str(uuid.uuid4())
        with self._save_lock:
            target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target_asset is None:
                raise ValueError(f"{asset_type.capitalize()} {asset_id} not found")
            if target_asset.status == GenerationStatus.PROCESSING:
                raise AssetGenerationInProgress("Asset generation is already processing")

            submission_snapshot = None
            if preserve_prompt and prompt:
                review = self.preview_asset_image_submission(
                    script_id, asset_id, asset_type, prompt=prompt,
                    negative_prompt=negative_prompt or "", model_name=model_name,
                    aspect_ratio=aspect_ratio, generation_type=generation_type, resolution=resolution,
                    image_generation_mode=image_generation_mode, batch_size=batch_size,
                    reference=normalized_reference, references=normalized_references,
                    scene_tool=normalized_scene_tool,
                    edit_mode=edit_mode,
                )
                if expected_review_fingerprint and review["fingerprint"] != expected_review_fingerprint:
                    raise AssetReviewChanged("Asset image review changed; open the submission review again")
                submission_snapshot = AssetImageSubmissionSnapshot(
                    **{key: value for key, value in review.items() if key != "fingerprint"}
                ).model_dump()

            target_asset.status = GenerationStatus.PROCESSING
            target_asset.generation_error = None
            self.asset_generation_tasks[task_id] = {
                "status": "pending",  # pending -> processing -> completed/failed
                "progress": 0,
                "error": None,
                "script_id": script_id,
                "asset_id": asset_id,
                "asset_type": asset_type,
                "created_at": time.time(),
                "owner_user_id": script.owner_user_id,
                "owner_profile_id": script.owner_profile_id,
                "submission_snapshot": submission_snapshot,
                "params": {
                    "style_preset": style_preset,
                    "reference_image_url": reference_image_url,
                    "reference": normalized_reference,
                    "references": normalized_references,
                    "image_generation_mode": image_generation_mode,
                    "preserve_prompt": preserve_prompt,
                    "scene_tool": normalized_scene_tool,
                    "style_prompt": style_prompt,
                    "generation_type": generation_type,
                    "prompt": prompt,
                    "apply_style": apply_style,
                    "negative_prompt": negative_prompt,
                    "batch_size": batch_size,
                    "model_name": effective_reference_model,
                    "aspect_ratio": submission_snapshot["aspect_ratio"] if submission_snapshot else aspect_ratio,
                    "resolution": resolution,
                    "use_reference_image": bool(reference_image_url),
                }
            }
            self._save_after_asset_mutation(source)
        return script, task_id

    def process_asset_generation_task(self, task_id: str):
        """Processes an asset generation task in the background."""
        with self._save_lock:
            task = self.asset_generation_tasks.get(task_id)
            if not task:
                logger.error(f"Task {task_id} not found")
                return
            if task.get("status") != "pending":
                logger.warning("Ignoring duplicate or terminal asset task execution: %s", task_id)
                return
            task["status"] = "processing"

        provider_token = None
        try:
            owner_user_id = task.get("owner_user_id")
            owner_profile_id = task.get("owner_profile_id")
            if owner_user_id and owner_profile_id:
                provider_token = set_studio_uniart_config(
                    runtime_uniart_for_owner(owner_user_id, owner_profile_id)
                )
            params = task["params"]
            if task.get("is_series"):
                # Series asset generation — operate on series_store
                self._process_series_asset_task(task, params)
            else:
                # Project asset generation — existing logic
                self.generate_asset(
                    task["script_id"],
                    task["asset_id"],
                    task["asset_type"],
                    params["style_preset"],
                    params["reference_image_url"],
                    params["style_prompt"],
                    params["generation_type"],
                    params["prompt"],
                    params["apply_style"],
                    params["negative_prompt"],
                    params["batch_size"],
                    params["model_name"],
                    params.get("aspect_ratio"),
                    params.get("use_reference_image", False),
                    params.get("reference"),
                    params.get("references"),
                    params.get("image_generation_mode", "text"),
                    _generation_task_id=task_id, resolution=params.get("resolution"),
                    preserve_prompt=params.get("preserve_prompt", False),
                    scene_tool=params.get("scene_tool"),
                )
            task["result_asset"], task["asset_source"] = self._asset_generation_result(task)
            task["status"] = "completed"
            task["progress"] = 100
            logger.info(f"Task {task_id} completed successfully")
        except Exception as e:
            task["status"] = "failed"
            task["error"] = str(e)
            with self._save_lock:
                try:
                    if task.get("is_series"):
                        owner = self.series_store.get(task.get("script_id"))
                        source = "series"
                    else:
                        owner = self.scripts.get(task.get("script_id"))
                        source = "script"
                    if owner:
                        asset_type = task.get("asset_type")
                        if task.get("is_series"):
                            pool = getattr(owner, f"{asset_type}s", []) if asset_type in ("character", "scene", "prop") else []
                            asset = next((item for item in pool if item.id == task.get("asset_id")), None)
                        else:
                            asset, source = self._find_asset_with_source(
                                owner, task.get("asset_id"), asset_type,
                            )
                        if asset and task.get("is_series"):
                            self._stamp_submission_on_new_variants(
                                asset, asset_type,
                                set(task.get("existing_variant_ids") or []),
                                task.get("submission_snapshot"),
                            )
                            self._save_after_asset_mutation(source)
                        if asset and asset.status == GenerationStatus.PROCESSING:
                            asset.status = GenerationStatus.FAILED
                            asset.generation_error = str(e)
                            self._save_after_asset_mutation(source)
                except Exception:
                    logger.exception("Could not persist failed asset state for task %s", task_id)
            logger.error(f"Task {task_id} failed: {e}")
        finally:
            if provider_token is not None:
                reset_studio_uniart_config(provider_token)

    def _asset_generation_result(self, task: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Snapshot only the generated asset for incremental task polling."""
        asset_id = task.get("asset_id")
        asset_type = task.get("asset_type")
        if not asset_id or asset_type not in ("character", "scene", "prop"):
            return None, None

        if task.get("is_series"):
            series = self.series_store.get(task.get("script_id"))
            if not series:
                return None, None
            pool = getattr(series, f"{asset_type}s", [])
            asset = next((item for item in pool if item.id == asset_id), None)
            source = "series"
        else:
            script = self.scripts.get(task.get("script_id"))
            if not script:
                return None, None
            asset, source = self._find_asset_with_source(script, asset_id, asset_type)

        if asset is None:
            return None, None
        payload = asset.model_dump() if hasattr(asset, "model_dump") else asset.dict()
        public_source = {"script": "episode", "series": "series", "global": "global"}.get(source, source)
        payload["source"] = public_source
        return payload, public_source

    def _process_series_asset_task(self, task: Dict, params: Dict):
        """Process a Series asset generation task."""
        series_id = task["script_id"]  # stored as script_id for compatibility
        series = self.get_series(series_id)
        if not series:
            raise ValueError("Series not found")

        asset_id = task["asset_id"]
        asset_type = task["asset_type"]
        positive_prompt = params.get("effective_positive_prompt", "")
        negative_prompt = params.get("effective_negative_prompt", "")
        t2i_model = params.get("t2i_model", "wan2.6-t2i")
        effective_size = params.get("effective_size", "576*1024")
        batch_size = params.get("batch_size", 1)
        generation_type = params.get("generation_type", "all")
        prompt = params.get("prompt")
        reference_image_url = params.get("reference_image_url")
        image_generation_mode = params.get("image_generation_mode", "text")
        reference_provenance = None
        if params.get("reference") is not None:
            reference_image_url, reference_provenance = self._resolve_asset_generation_reference(
                series,
                params["reference"],
            )
        resolved_references = []
        reference_provenance_list = []
        if params.get("references"):
            normalized_references = self._normalize_asset_references(params["references"])
            for structured_reference in normalized_references:
                resolved, provenance = self._resolve_asset_generation_reference(series, structured_reference)
                resolved_references.append(resolved)
                reference_provenance_list.append(provenance)

        semantic_references = ([reference_provenance] if reference_provenance else []) + reference_provenance_list
        if prompt:
            if not generation_type.startswith("design:"):
                prompt = self._reference_semantic_prompt(series, prompt, semantic_references)
        else:
            positive_prompt = self._reference_semantic_prompt(series, positive_prompt or "", semantic_references)

        if asset_type == "character":
            target = next((c for c in series.characters if c.id == asset_id), None)
            if not target:
                raise ValueError(f"Character {asset_id} not found in series")
            before_variant_ids = {v.id for v in self._asset_image_variants(target, asset_type)}
            self.asset_generator.generate_character(
                target, generation_type=generation_type, prompt=prompt or "",
                positive_prompt=positive_prompt, negative_prompt=negative_prompt,
                batch_size=batch_size, model_name=t2i_model,
                i2i_model_name=series.model_settings.i2i_model, size=effective_size,
                reference_image_url=reference_image_url,
                use_reference_image=bool(reference_image_url),
                reference_provenance=reference_provenance,
                reference_image_urls=resolved_references,
                reference_provenance_list=reference_provenance_list,
                image_generation_mode=image_generation_mode,
                preserve_prompt=params.get("preserve_prompt", False),
            )
        elif asset_type == "scene":
            target = next((s for s in series.scenes if s.id == asset_id), None)
            if not target:
                raise ValueError(f"Scene {asset_id} not found in series")
            before_variant_ids = {v.id for v in self._asset_image_variants(target, asset_type)}
            self.asset_generator.generate_scene(
                target, positive_prompt=positive_prompt, negative_prompt=negative_prompt,
                batch_size=batch_size, model_name=t2i_model, size=effective_size,
                prompt=prompt,
                reference_image_url=reference_image_url,
                reference_provenance=reference_provenance,
                reference_image_urls=resolved_references,
                reference_provenance_list=reference_provenance_list,
                image_generation_mode=image_generation_mode,
                preserve_prompt=params.get("preserve_prompt", False),
            )
        elif asset_type == "prop":
            target = next((p for p in series.props if p.id == asset_id), None)
            if not target:
                raise ValueError(f"Prop {asset_id} not found in series")
            before_variant_ids = {v.id for v in self._asset_image_variants(target, asset_type)}
            self.asset_generator.generate_prop(
                target, positive_prompt=positive_prompt, negative_prompt=negative_prompt,
                batch_size=batch_size, model_name=t2i_model, size=effective_size,
                prompt=prompt,
                reference_image_url=reference_image_url,
                reference_provenance=reference_provenance,
                reference_image_urls=resolved_references,
                reference_provenance_list=reference_provenance_list,
                image_generation_mode=image_generation_mode,
                preserve_prompt=params.get("preserve_prompt", False),
            )
        else:
            raise ValueError(f"Unknown asset type: {asset_type}")

        self._stamp_submission_on_new_variants(
            target, asset_type, before_variant_ids, task.get("submission_snapshot"),
        )

        self._save_series_data()

    def get_asset_generation_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Returns the status of an asset generation task."""
        # Check image tasks first
        task = self.asset_generation_tasks.get(task_id)
        if not task:
            # Then check video tasks
            task = self.video_generation_tasks.get(task_id)
            
        if not task:
            return None

        requested_owner = self._requested_owner_profile_id()
        if requested_owner and task.get("owner_profile_id") != requested_owner:
            return None

        result = {
            "task_id": task_id,
            "status": task["status"],
            "progress": task.get("progress", 0),
            "error": task.get("error"),
            "asset_id": task.get("asset_id"),
            "asset_type": task.get("result_asset_type", task.get("asset_type")),
            "script_id": task.get("script_id"),
            "created_at": task.get("created_at")
        }
        if task.get("status") == "completed" and task.get("result_asset"):
            result["asset"] = task["result_asset"]
            result["asset_source"] = task.get("asset_source")
        return result

    def get_video_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        """Return a persisted storyboard video task for the active owner."""
        requested_owner = self._requested_owner_profile_id()
        if not requested_owner:
            return None
        for script in self.scripts.values():
            if not owned_by(script, requested_owner):
                continue
            task = next((item for item in script.video_tasks if item.id == task_id), None)
            if not task:
                continue
            return {
                "task_id": task.id,
                "status": task.status,
                "error": task.error,
                "video_url": task.video_url,
                "result_url": task.video_url,
                "script_id": script.id,
                "frame_id": task.frame_id,
            }
        return None

    def create_motion_ref_task(self, script_id: str, asset_id: str, asset_type: str, 
                                prompt: Optional[str] = None, audio_url: Optional[str] = None, 
                                duration: int = 5, batch_size: int = 1) -> Tuple[Script, str]:
        """Creates an async motion reference generation task."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        task_id = str(uuid.uuid4())
        self.video_generation_tasks[task_id] = {
            "status": "pending",
            "progress": 0,
            "error": None,
            "script_id": script_id,
            "asset_id": asset_id,
            "asset_type": asset_type,
            "created_at": time.time(),
            "owner_user_id": script.owner_user_id,
            "owner_profile_id": script.owner_profile_id,
            "params": {
                "prompt": prompt,
                "audio_url": audio_url,
                "duration": duration,
                "batch_size": batch_size
            }
        }
        
        self._save_data()
        return script, task_id

    def process_motion_ref_task(self, script_id: str, task_id: str):
        """Processes a video generation task in the background."""
        task = self.video_generation_tasks.get(task_id)
        if not task:
            logger.error(f"Video task {task_id} not found")
            return
            
        task["status"] = "processing"
        
        try:
            params = task["params"]
            # Call the synchronous generate_motion_ref method
            self.generate_motion_ref(
                script_id=script_id,
                asset_id=task["asset_id"],
                asset_type=task["asset_type"],
                prompt=params["prompt"],
                audio_url=params["audio_url"],
                duration=params["duration"],
                batch_size=params["batch_size"]
            )
            result_asset_type = "character" if task["asset_type"] in ("full_body", "head_shot") else task["asset_type"]
            result_task = {**task, "asset_type": result_asset_type}
            task["result_asset"], task["asset_source"] = self._asset_generation_result(result_task)
            task["result_asset_type"] = result_asset_type
            task["status"] = "completed"
            task["progress"] = 100
            logger.info(f"Video task {task_id} completed successfully")
        except Exception as e:
            task["status"] = "failed"
            task["error"] = str(e)
            logger.error(f"Video task {task_id} failed: {e}")

    def sync_descriptions_from_script_entities(self, script_id: str) -> Script:
        """
        Syncs entity descriptions from ScriptProcessor parsed entities.
        This clears saved prompts so the UI will regenerate them from the current description.
        
        Note: This only updates prompts, not generated images/videos.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        # Clear saved prompts for all characters so UI will regenerate from description
        for character in script.characters:
            character.full_body_prompt = None
            character.three_view_prompt = None
            character.headshot_prompt = None
            character.video_prompt = None
        
        # Scenes and props might also have prompts to clear (if applicable)
        for scene in script.scenes:
            if hasattr(scene, 'prompt'):
                scene.prompt = None
        
        for prop in script.props:
            if hasattr(prop, 'prompt'):
                prop.prompt = None
        
        self._save_data()
        logger.info(f"Descriptions synced for script {script_id}: cleared prompts for {len(script.characters)} characters, {len(script.scenes)} scenes, {len(script.props)} props")
        return script

    def add_character(self, script_id: str, name: str, description: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        new_char = Character(
            id=f"char_{uuid.uuid4().hex[:8]}",
            name=name,
            description=description
        )
        script.characters.append(new_char)
        self._save_data()
        return script

    def delete_character(self, script_id: str, char_id: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        if any(item.selected_asset_id == char_id or item.project_character_id == char_id
               for item in script.episode_character_uses):
            raise ValueError("Cannot delete a character used by a confirmed episode look")
        
        self.retire_episode_plan_asset(script, "character", char_id)
        script.characters = [c for c in script.characters if c.id != char_id]
        self._save_data()
        return script

    def add_scene(self, script_id: str, name: str, description: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        new_scene = Scene(
            id=f"scene_{uuid.uuid4().hex[:8]}",
            name=name,
            description=description
        )
        script.scenes.append(new_scene)
        self._save_data()
        return script

    def delete_scene(self, script_id: str, scene_id: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        self.retire_episode_plan_asset(script, "scene", scene_id)
        script.scenes = [s for s in script.scenes if s.id != scene_id]
        self._save_data()
        return script
    
    def _find_asset_with_source(
        self, script: "Script", asset_id: str, asset_type: str
    ) -> Tuple[Optional[object], Optional[str]]:
        """Locate an asset by (id, type) in either the episode's local
        list OR the parent series' shared pool. Returns
        (asset, source) where source ∈ {"script", "series", "global"} so the
        caller can mutate the right object and save the right side.

        Episode-local always wins (the user explicitly forked this
        asset to override the series version). Falls back to series
        only when the id isn't local. Returns (None, None) when the
        asset doesn't exist in either container — caller should 404.
        """
        if asset_type == "character":
            ep_list = script.characters
        elif asset_type == "scene":
            ep_list = script.scenes
        elif asset_type == "prop":
            ep_list = script.props
        else:
            return None, None
        local = next((a for a in ep_list if a.id == asset_id), None)
        if local is not None:
            return local, "script"
        # Fall back to series shared pool if this episode belongs to
        # a series.
        if script.series_id:
            series = self.get_series(script.series_id, script.owner_profile_id)
            if series:
                if asset_type == "character":
                    sh_list = series.characters
                elif asset_type == "scene":
                    sh_list = series.scenes
                else:  # prop
                    sh_list = series.props
                shared = next((a for a in sh_list if a.id == asset_id), None)
                if shared is not None:
                    return shared, "series"
            # Series miss → fall through to the global library below.
        # Fall back to the project-independent global asset library
        # (lowest layer). Empty by default, so this is a no-op until
        # the global pool is populated.
        gl_list = self._library_list_for_type(asset_type, script.owner_profile_id)
        glob = next((a for a in gl_list if a.id == asset_id), None)
        if glob is not None:
            return glob, "global"
        return None, None

    def _save_after_asset_mutation(self, source: str) -> None:
        """Persist after mutating an asset; pick the right save path
        based on which container the asset lives in (episode vs series
        vs global library)."""
        if source == "series":
            self._save_series_data()
        elif source == "global":
            self._save_library_data()
        else:
            self._save_data()

    @staticmethod
    def _normalize_asset_reference(reference: Any) -> Optional[Dict[str, Any]]:
        """Normalize the public reference contract before resolving it.

        This deliberately keeps only the three stable identifiers. Provider
        URLs are never copied into an async task snapshot or provenance field.
        """
        if reference is None:
            return None
        if isinstance(reference, AssetLibraryReference):
            raw = reference.model_dump()
        elif isinstance(reference, dict):
            raw = reference
        else:
            raise InvalidAssetReference("reference must be an asset-library reference object")

        asset_type = raw.get("asset_type")
        asset_id = raw.get("asset_id")
        variant_id = raw.get("variant_id")
        if asset_type not in ("character", "scene", "prop", "platform_reference", "media"):
            raise InvalidAssetReference("reference.asset_type is invalid")
        if not isinstance(asset_id, str) or not asset_id.strip():
            raise InvalidAssetReference("reference.asset_id is required")
        if not isinstance(variant_id, str) or not variant_id.strip():
            raise InvalidAssetReference("reference.variant_id is required")
        stable: Dict[str, Any] = {
            "asset_type": asset_type,
            "asset_id": asset_id.strip(),
            "variant_id": variant_id.strip(),
        }
        # Optional provenance/application metadata is durable intent, not a
        # provider URL. Preserve it when supplied so previews and snapshots can
        # explain how a selected asset was applied; legacy callers retain the
        # original three-key shape.
        source_container_id = raw.get("source_container_id")
        if source_container_id is not None:
            if not isinstance(source_container_id, str) or not source_container_id.strip():
                raise InvalidAssetReference("reference.source_container_id is invalid")
            stable["source_container_id"] = source_container_id.strip()
        source_scope = raw.get("source_scope")
        if source_scope not in (None, "shared", "project", "episode", "series", "private", "platform"):
            raise InvalidAssetReference("reference.source_scope is invalid")
        revision = raw.get("revision")
        if revision is not None and (isinstance(revision, bool) or not isinstance(revision, int) or revision < 1):
            raise InvalidAssetReference("reference.revision is invalid")
        application_mode = raw.get("application_mode")
        if application_mode not in (None, "reference_only", "parameters_only", "parameters_with_media", "parameters_with_video"):
            raise InvalidAssetReference("reference.application_mode is invalid")
        applied_fields = raw.get("applied_fields")
        if applied_fields is not None:
            if not isinstance(applied_fields, list) or len(applied_fields) > 16 or any(not isinstance(item, str) or not item.strip() for item in applied_fields):
                raise InvalidAssetReference("reference.applied_fields is invalid")
        for key in ("source_scope", "revision", "application_mode", "applied_fields"):
            if key in raw and raw[key] not in (None, "", []):
                stable[key] = raw[key]
        return stable

    @classmethod
    def _normalize_asset_references(cls, references: Any) -> List[Dict[str, Any]]:
        if references is None:
            return []
        if not isinstance(references, (list, tuple)):
            raise InvalidAssetReference("references must be a list")
        normalized = []
        identities = set()
        for reference in references:
            if isinstance(reference, AssetLibraryReference):
                raw = reference.model_dump()
            elif isinstance(reference, dict):
                raw = reference
            else:
                raise InvalidAssetReference("each reference must be an asset-library reference object")
            stable = cls._normalize_asset_reference(raw)
            identity = (stable["asset_type"], stable["asset_id"], stable["variant_id"])
            if identity in identities:
                raise InvalidAssetReference("duplicate asset reference")
            identities.add(identity)
            normalized.append(stable)
        return normalized

    @staticmethod
    def _validate_asset_generation_mode(image_generation_mode: str, has_references: bool) -> None:
        if image_generation_mode not in ("text", "reference"):
            raise InvalidAssetReference("image_generation_mode must be 'text' or 'reference'")
        if image_generation_mode == "text" and has_references:
            raise InvalidAssetReference("text mode cannot include reference images")
        if image_generation_mode == "reference" and not has_references:
            raise InvalidAssetReference("reference mode requires at least one reference image")

    @staticmethod
    def _asset_reference_limit(model_name: Optional[str]) -> Optional[int]:
        return AssetGenerator.reference_image_limit(model_name or "")

    @staticmethod
    def _asset_image_variants(asset: Any, asset_type: str) -> List[Any]:
        """Return every image variant owned by an asset.

        The character schema has a canonical ``reference_sheet`` plus legacy
        containers. Scenes and props use ``image_asset``. Keeping the legacy
        containers in the resolver allows older library records to remain
        selectable while the UI prefers the canonical sheet when present.
        """
        if asset_type == "character":
            containers = [
                getattr(asset, "reference_sheet", None),
                getattr(asset, "full_body_asset", None),
                getattr(asset, "three_view_asset", None),
                getattr(asset, "headshot_asset", None),
            ]
        else:
            containers = [getattr(asset, "image_asset", None)]

        variants: List[Any] = []
        seen_ids = set()
        for container in containers:
            if container is None:
                continue
            candidates = getattr(container, "image_variants", None)
            if candidates is None:
                candidates = getattr(container, "variants", None)
            for variant in candidates or []:
                variant_id = getattr(variant, "id", None)
                if variant_id and variant_id not in seen_ids:
                    seen_ids.add(variant_id)
                    variants.append(variant)
        return variants

    @staticmethod
    def _selected_asset_variant_id(asset: Any, asset_type: str) -> Optional[str]:
        if asset_type == "character":
            cover_id = ComicGenPipeline._explicit_asset_cover_variant_id(asset, asset_type)
            if cover_id:
                return cover_id
            selected = getattr(getattr(asset, "reference_sheet", None), "selected_image_id", None)
            if selected:
                return selected
            for name in ("full_body_asset", "three_view_asset", "headshot_asset"):
                selected = getattr(getattr(asset, name, None), "selected_id", None)
                if selected:
                    return selected
            return None
        return getattr(getattr(asset, "image_asset", None), "selected_id", None)

    @staticmethod
    def _explicit_asset_cover_variant_id(asset: Any, asset_type: str) -> Optional[str]:
        cover_id = getattr(asset, "cover_variant_id", None)
        if cover_id and any(
            getattr(variant, "id", None) == cover_id
            for variant in ComicGenPipeline._asset_image_variants(asset, asset_type)
        ):
            return cover_id
        return None

    def _register_asset_variant_media(self, variants: List[Any], owner_profile_id: Optional[str]) -> List[Any]:
        """Backfill owner media identities while projecting the asset index."""
        if not owner_profile_id:
            return variants
        for variant in variants:
            if getattr(variant, "media_id", None):
                continue
            storage_key = image_variant_storage_key(variant)
            if not storage_key or storage_key.startswith(("http://", "https://")):
                continue
            variant.media_id = register_media(
                owner_profile_id,
                storage_key,
                kind="asset_variant",
                display_name=f"asset-variant-{getattr(variant, 'id', 'unknown')}",
                metadata={"variant_id": getattr(variant, "id", "")},
                output_root=self.output_root,
            )
        return variants

    def _register_asset_media(self, asset: Any, owner_profile_id: Optional[str]) -> None:
        """Register durable image and video materials at asset write time."""
        if not asset or not owner_profile_id:
            return
        containers = (
            "reference_sheet", "full_body", "head_shot", "three_views",
            "image_asset", "full_body_asset", "headshot_asset", "three_view_asset",
        )
        image_variants: List[Any] = []
        video_variants: List[Any] = []
        for name in containers:
            container = getattr(asset, name, None)
            if not container:
                continue
            image_variants.extend(getattr(container, "image_variants", None) or [])
            image_variants.extend(getattr(container, "variants", None) or [])
            video_variants.extend(getattr(container, "video_variants", None) or [])
        video_variants.extend(getattr(asset, "video_assets", None) or [])
        self._register_asset_variant_media(image_variants, owner_profile_id)
        for variant in video_variants:
            if getattr(variant, "media_id", None):
                continue
            storage_key = (
                getattr(variant, "storage_key", None)
                or getattr(variant, "video_url", None)
                or getattr(variant, "url", None)
            )
            if not storage_key or storage_key.startswith(("http://", "https://")):
                continue
            variant.media_id = register_media(
                owner_profile_id,
                storage_key,
                kind="asset_video_variant",
                display_name=f"asset-video-{getattr(variant, 'id', 'unknown')}",
                metadata={"variant_id": getattr(variant, "id", "")},
                output_root=self.output_root,
            )

    def _register_storyboard_frame_media(self, frame: StoryboardFrame, owner_profile_id: Optional[str]) -> None:
        """Attach owner-scoped media IDs to generated/uploaded storyboard variants."""
        if not owner_profile_id:
            return
        image_asset = getattr(frame, "rendered_image_asset", None)
        variants = getattr(image_asset, "variants", []) if image_asset else []
        self._register_asset_variant_media(variants, owner_profile_id)

    def migrate_legacy_storyboard_media(self, script: Script) -> None:
        """Move legacy shared-path frame images behind the owner's media route."""
        if not script.owner_profile_id:
            return
        changed = False
        with self._save_lock:
            owner_dir = self._owner_output_dir(script, "storyboard")
            for frame in script.frames:
                image_asset = frame.rendered_image_asset
                if not image_asset:
                    continue
                frame_changed = False
                for variant in image_asset.variants:
                    old_key = image_variant_storage_key(variant)
                    # Older last-frame extracts stored the OSS projection as
                    # storage_key even though the owner-local file was retained.
                    if (variant.prompt_used == "Extracted last frame from video"
                            and old_key and not old_key.startswith("users/")):
                        filename = os.path.basename(old_key)
                        if filename.startswith(f"frame_{frame.id}_lastframe_") and filename.endswith(".jpg"):
                            destination = os.path.join(owner_dir, filename)
                            if os.path.isfile(destination):
                                new_key = os.path.relpath(destination, self.output_root)
                                variant.url = new_key
                                variant.storage_key = new_key
                                variant.media_id = None
                                frame.t2i_image_urls = [
                                    new_key if value == old_key else value
                                    for value in frame.t2i_image_urls
                                ]
                                if image_asset.selected_id == variant.id:
                                    frame.image_url = new_key
                                    frame.rendered_image_url = new_key
                                changed = True
                                frame_changed = True
                                continue
                    if not old_key or not old_key.startswith("storyboard/"):
                        continue
                    try:
                        source = self._local_output_path(old_key)
                    except ValueError:
                        continue
                    legacy_root = os.path.realpath(os.path.join(self.output_root, "storyboard"))
                    if (not source.startswith(legacy_root + os.sep)
                            or not os.path.basename(source).startswith(f"{frame.id}_")
                            or not os.path.isfile(source)):
                        continue
                    destination = os.path.join(owner_dir, os.path.basename(source))
                    os.makedirs(owner_dir, exist_ok=True)
                    if not os.path.exists(destination):
                        shutil.copy2(source, destination)
                    new_key = os.path.relpath(destination, self.output_root)
                    variant.url = new_key
                    variant.storage_key = new_key
                    variant.media_id = None
                    if image_asset.selected_id == variant.id:
                        frame.image_url = new_key
                        frame.rendered_image_url = new_key
                    changed = True
                    frame_changed = True
                if frame_changed:
                    self._register_storyboard_frame_media(frame, script.owner_profile_id)
            if changed:
                self._save_data()

    def get_asset_reference_index(self, script_id: str, scope: str = "available") -> AssetReferenceIndex:
        """Project membership or the broader owner-authorized candidate pool."""
        if scope not in ("available", "project"):
            raise ValueError("Invalid asset index scope")
        script = self.get_script(script_id)
        if not script:
            raise ValueError("Project not found")

        series = (
            self.get_series(script.series_id, script.owner_profile_id)
            if script.series_id
            else None
        )
        entries: List[AssetReferenceIndexEntry] = []

        def append_scope(
            asset_type: str,
            assets: List[Any],
            source_scope: str,
            source_container_id: Optional[str],
            source_name: Optional[str],
            seen: set,
        ) -> None:
            for asset in assets:
                if asset.id in seen:
                    continue
                seen.add(asset.id)
                variants = self._register_asset_variant_media(
                    self._asset_image_variants(asset, asset_type), script.owner_profile_id,
                )
                entries.append(AssetReferenceIndexEntry(
                    asset_type=asset_type,
                    asset_id=asset.id,
                    name=asset.name,
                    description=getattr(asset, "description", "") or "",
                    starred=bool(getattr(asset, "starred", False)),
                    source_scope=source_scope,
                    source_container_id=source_container_id,
                    source_name=source_name,
                    selected_variant_id=self._selected_asset_variant_id(asset, asset_type),
                    cover_variant_id=self._explicit_asset_cover_variant_id(asset, asset_type),
                    variants=variants,
                ))

        for asset_type, attr in (
            ("character", "characters"),
            ("scene", "scenes"),
            ("prop", "props"),
        ):
            seen: set = set()
            append_scope(asset_type, getattr(script, attr), "episode", script.id, script.title, seen)
            if series:
                append_scope(asset_type, getattr(series, attr), "series", series.id, series.title, seen)
            if scope == "available":
                append_scope(
                    asset_type,
                    self._library_list_for_type(asset_type, script.owner_profile_id),
                    "global",
                    None,
                    None,
                    seen,
                )

        return AssetReferenceIndex(project_id=script.id, assets=entries)

    def scene_reference_lighting(self, script_id: str, reference: Any, *, analyze: bool = False) -> Dict[str, Any]:
        """Read or explicitly analyze lighting for one owner-visible image version."""
        from .scene_image_tools import SceneLightingParams, scene_generation_lighting_prompt
        from .llm import _strip_markdown_json
        from ...utils.provider_media import resolve_vision_image_input

        script = self.get_script(script_id)
        if script is None:
            raise ValueError("Project not found")
        image, identity = self._resolve_asset_library_reference(script, reference)
        asset, source = self._find_asset_with_source(script, identity["asset_id"], identity["asset_type"])
        variant = next(item for item in self._asset_image_variants(asset, identity["asset_type"])
                       if item.id == identity["variant_id"])
        tool = variant.scene_tool if isinstance(variant.scene_tool, dict) else None
        if tool and tool.get("kind") == "lighting":
            params = SceneLightingParams.model_validate(tool)
            return {"source": "structured", "params": params.model_dump(exclude_none=True),
                    "prompt": scene_generation_lighting_prompt(params)}
        if variant.lighting_analysis:
            params = SceneLightingParams.model_validate(variant.lighting_analysis)
            return {"source": "cached", "params": params.model_dump(exclude_none=True),
                    "prompt": scene_generation_lighting_prompt(params)}
        snapshot = variant.submission_snapshot
        design = snapshot.visual_design if snapshot and isinstance(snapshot.visual_design, dict) else {}
        lighting = design.get("prompt_layers", {}).get("lighting", {}) if isinstance(design.get("prompt_layers"), dict) else {}
        notes = [design.get("ambient_lighting"), design.get("local_lighting", {}).get("effect")
                 if isinstance(design.get("local_lighting"), dict) else None]
        notes += [f"{key}: {value}" for key, value in lighting.items() if isinstance(value, str) and value.strip()]
        direction = design.get("visual_constraints", {})
        if isinstance(direction, dict) and direction.get("key_light_direction") not in (None, "", "unspecified"):
            notes.append(f"主光方向: {direction['key_light_direction']}")
        notes = [str(note).strip() for note in notes if isinstance(note, str) and note.strip()]
        if notes:
            params = SceneLightingParams(kind="lighting", extra="；".join(notes)[:2000])
            return {"source": "structured", "params": params.model_dump(exclude_none=True),
                    "prompt": "\n".join(notes) + "\n保留参考图的色温、明暗分布和阴影方向；新场景的空间结构由本次设计决定。"}
        if not analyze:
            return {"source": "requires_analysis", "params": None, "prompt": None}
        try:
            resolved = resolve_vision_image_input(image, output_root=self.output_root)
        except ValueError as exc:
            raise ValueError("参考图片无法用于光影解析") from exc
        vision_model = os.getenv("SCENE_LIGHTING_VISION_MODEL") or (
            "gpt-4o" if self.script_processor.llm.provider == "openai" else "qwen-vl-plus"
        )
        raw = self.script_processor.llm.chat(
            messages=[
                {"role": "system", "content": "你是摄影灯光分析师。只分析图片可见的光影，不推测不可见灯具。返回 JSON 对象，字段为 brightness(0-100整数), color(#RRGGBB), light_side(left/top/right/front/bottom/back), rim_light(布尔), extra(200字内的色温、阴影、反差和氛围描述)。不得描述场景物体。"},
                {"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": resolved}},
                    {"type": "text", "text": "提取这张图片的可见光影参数。只返回 JSON。"},
                ]},
            ], model=vision_model, response_format={"type": "json_object"},
        )
        try:
            parsed = json.loads(_strip_markdown_json(raw))
            required = {"brightness", "color", "light_side", "rim_light", "extra"}
            if not isinstance(parsed, dict) or not required.issubset(parsed) or not str(parsed["extra"]).strip():
                raise ValueError("missing lighting observations")
            params = SceneLightingParams.model_validate({"kind": "lighting", **parsed})
        except (ValueError, TypeError) as exc:
            raise ValueError("光影解析结果无效，请重试") from exc
        variant.lighting_analysis = params.model_dump(exclude_none=True)
        self._save_after_asset_mutation(source)
        return {"source": "analyzed", "params": variant.lighting_analysis,
                "prompt": scene_generation_lighting_prompt(params)}

    def get_asset_library_reference_index(self, owner_profile_id: Optional[str] = None) -> AssetReferenceIndex:
        """Return the normalized cross-container asset view for the library."""
        entries: List[AssetReferenceIndexEntry] = []

        def append_container(container: Any, scope: str, container_id: Optional[str], name: Optional[str]) -> None:
            for asset_type, attr in (("character", "characters"), ("scene", "scenes"), ("prop", "props")):
                for asset in getattr(container, attr, []) or []:
                    variants = self._register_asset_variant_media(
                        self._asset_image_variants(asset, asset_type), owner_profile_id,
                    )
                    entries.append(AssetReferenceIndexEntry(
                        asset_type=asset_type,
                        asset_id=asset.id,
                        name=asset.name,
                        description=getattr(asset, "description", "") or "",
                        starred=bool(getattr(asset, "starred", False)),
                        source_scope=scope,
                        source_container_id=container_id,
                        source_name=name,
                        selected_variant_id=self._selected_asset_variant_id(asset, asset_type),
                        cover_variant_id=self._explicit_asset_cover_variant_id(asset, asset_type),
                        variants=variants,
                    ))

        for series in self.list_series(owner_profile_id):
            append_container(series, "series", series.id, series.title)
        for script in self.list_scripts(owner_profile_id):
            if not script.series_id:
                append_container(script, "project", script.id, script.title)
        global_pool = GlobalAssetLibrary(
            characters=self._library_list_for_type("character", owner_profile_id),
            scenes=self._library_list_for_type("scene", owner_profile_id),
            props=self._library_list_for_type("prop", owner_profile_id),
        )
        append_container(global_pool, "global", None, None)
        return AssetReferenceIndex(project_id="library", assets=entries)

    def _resolve_stored_reference_value(self, value: str, owner_profile_id: Optional[str]) -> str:
        """Resolve a persisted variant URL/path for a provider adapter.

        HTTP URLs and OSS object keys are already provider-compatible. Local
        material is accepted only from the managed ``output`` tree and must
        exist at execution time; this prevents a stale or traversal path from
        reaching an image provider.
        """
        if value.startswith(("https://", "http://")) or is_object_key(value):
            return value

        # A signed Studio URL can be stored by an older client. Resolve it
        # through the owner boundary before turning it back into a local path.
        if value.startswith("/studio/media/") or value.startswith("studio/media/"):
            if not owner_profile_id:
                raise InvalidAssetReference("reference media requires an authenticated owner")
            try:
                stored = resolve_studio_reference(
                    value if value.startswith("/") else f"/{value}",
                    owner_profile_id,
                    output_root=self.output_root,
                )
                return self._local_output_path(stored)
            except Exception as exc:
                raise InvalidAssetReference("reference variant media is invalid or expired") from exc

        try:
            candidate = self._local_output_path(value)
        except ValueError as exc:
            raise InvalidAssetReference("reference variant media is missing") from exc
        if not os.path.isfile(candidate):
            raise InvalidAssetReference("reference variant media is missing")
        return candidate

    def _resolve_asset_generation_reference(
        self, container: Any, reference: Any,
    ) -> Tuple[str, Dict[str, str]]:
        """Keep stable provenance while preparing platform bytes for delivery.

        Catalog images are shared. Provider signing requires owner-local media,
        so materialize the validated revision only when a task executes.
        """
        source, normalized = self._resolve_asset_library_reference(container, reference)
        if normalized["asset_type"] != "platform_reference":
            return source, normalized
        from ..reference_materials import materialize_image, reference_context

        owner = container.owner_profile_id
        context = reference_context(normalized, owner, output_root=self.output_root)
        material = materialize_image(owner, source, label=context["title"] if context else "",
                                     output_root=self.output_root, context=context)
        return self._local_output_path(material["storage_key"]), normalized

    def _resolve_asset_library_reference(
        self,
        container: Any,
        reference: Any,
    ) -> Tuple[str, Dict[str, str]]:
        """Resolve a reference against a project or series visible to its owner."""
        normalized = self._normalize_asset_reference(reference)
        if normalized is None:
            raise InvalidAssetReference("reference is required")

        asset_type = normalized["asset_type"]
        asset_id = normalized["asset_id"]
        if asset_type == "media":
            if normalized["variant_id"] != asset_id or normalized.get("source_scope") not in (None, "private"):
                raise InvalidAssetReference("uploaded image identity is invalid")
            from ..reference_materials import resolve_owned_image
            try:
                media = resolve_owned_image(container.owner_profile_id, asset_id, output_root=self.output_root)
            except (ValueError, OSError) as exc:
                raise InvalidAssetReference("uploaded reference image is unavailable") from exc
            return media, normalized
        if asset_type == "platform_reference":
            if normalized.get("source_scope") not in (None, "platform"):
                raise InvalidAssetReference("platform reference scope is invalid")
            try:
                revision = int(normalized["variant_id"])
                if str(revision) != normalized["variant_id"] or normalized.get("revision", revision) != revision:
                    raise ValueError("revision mismatch")
                from ..platform_reference_catalog import resolve_active_visual_reference
                media = resolve_active_visual_reference(asset_id, revision)
            except (ValueError, OSError) as exc:
                raise InvalidAssetReference("platform reference is unavailable or its revision changed") from exc
            return str(media), normalized
        if normalized.get("source_container_id"):
            owner = container.owner_profile_id
            scope = normalized.get("source_scope")
            source_id = normalized["source_container_id"]
            source = (self.get_series(source_id, owner) if scope == "series"
                      else self.get_script(source_id, owner) if scope in ("project", "episode") else None)
            if source is None:
                raise InvalidAssetReference("reference source is not visible to this owner")
            container = source
        if isinstance(container, Script):
            asset, _source = self._find_asset_with_source(container, asset_id, asset_type)
        elif isinstance(container, Series):
            if asset_type == "character":
                own_list = container.characters
            elif asset_type == "scene":
                own_list = container.scenes
            else:
                own_list = container.props
            asset = next((item for item in own_list if item.id == asset_id), None)
            if asset is None:
                asset = next(
                    (
                        item
                        for item in self._library_list_for_type(asset_type, container.owner_profile_id)
                        if item.id == asset_id
                    ),
                    None,
                )
        else:
            raise InvalidAssetReference("reference target container is invalid")

        if asset is None:
            raise InvalidAssetReference("reference asset is not visible to this owner")

        variant = next(
            (
                item
                for item in self._asset_image_variants(asset, asset_type)
                if getattr(item, "id", None) == normalized["variant_id"]
            ),
            None,
        )
        if variant is None:
            raise InvalidAssetReference(
                "reference variant does not belong to the asset "
                f"(asset_type={asset_type}, asset_id={asset_id}, "
                f"variant_id={normalized['variant_id']})"
            )
        value = image_variant_storage_key(variant)
        if not isinstance(value, str) or not value.strip():
            raise InvalidAssetReference("reference variant has no image material")
        resolved = self._resolve_stored_reference_value(
            value.strip(),
            getattr(container, "owner_profile_id", None),
        )
        return resolved, normalized

    def toggle_asset_lock(self, script_id: str, asset_id: str, asset_type: str) -> Script:
        """Toggle the locked status of an asset. Works on both
        episode-local and series-shared assets (A2 decision: default
        write to series, since locking a shared character should
        affect all episodes that use it)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")

        # Toggle the locked status
        target_asset.locked = not target_asset.locked
        self._save_after_asset_mutation(source)
        return script

    def toggle_asset_starred(self, script_id: str, asset_id: str, asset_type: str) -> Script:
        """Toggle the starred (asset-library shortlist) status of an asset.
        Mirrors toggle_asset_lock — works on both episode-local and
        series-shared assets via _find_asset_with_source."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")

        target_asset.starred = not target_asset.starred
        self._save_after_asset_mutation(source)
        return script

    def toggle_project_starred(self, script_id: str) -> Script:
        """Toggle the user-starred (featured shortlist) flag on a project.
        Starred projects get the amber-halation 'featured' treatment in the
        gallery. Mirrors toggle_asset_starred but at the Script level. The
        read-modify-write is wrapped in _save_lock so the toggle is atomic."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            script.starred = not script.starred
            self._save_data()
            return script

    def toggle_frame_lock(self, script_id: str, frame_id: str) -> Script:
        """Toggle the locked status of a frame."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        target_frame = next((f for f in script.frames if f.id == frame_id), None)
        if not target_frame:
            raise ValueError(f"Frame {frame_id} not found")
            
        # Toggle the locked status
        target_frame.locked = not target_frame.locked
        self._save_data()
        return script

    def update_asset_image(self, script_id: str, asset_id: str, asset_type: str, image_url: str) -> Script:
        """Updates the image URL of an asset manually. Per A2 decision,
        series-shared assets are updated in place (shared semantics);
        episode-local assets are updated locally."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")

        target_asset.image_url = image_url
        # For characters, also update avatar if it's not set or if we want to sync them
        # For now, let's assume the uploaded image is the main reference.
        # If it's a character, we might want to set avatar_url to the same image for simplicity
        if asset_type == "character":
            target_asset.avatar_url = image_url

        self._save_after_asset_mutation(source)
        return script

    def update_asset_description(self, script_id: str, asset_id: str, asset_type: str, description: str) -> Script:
        """Updates the description of an asset."""
        return self.update_asset_attributes(script_id, asset_id, asset_type, {"description": description})

    def update_asset_attributes(self, script_id: str, asset_id: str, asset_type: str, attributes: Dict[str, Any]) -> Script:
        """Updates arbitrary attributes of an asset. Routes the write
        to either the episode-local or the parent series' shared copy
        depending on which container owns the asset (A2 decision)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        if asset_type == "character" and (
            "asset_pack" in attributes or
            (getattr(target_asset, "asset_pack", None) and set(attributes) & {
                "reference_sheet", "full_body_asset", "asset_revision", "asset_revisions",
            })
        ):
            raise ValueError("Confirmed character asset pack can only change through reviewed anchor operations")

        attributes = self._validate_character_design_pages(attributes, asset_type)
        if "name" in attributes:
            attributes = {**attributes, "name": self._validated_asset_name(attributes["name"])}

        if "character_design" in attributes:
            if asset_type != "character":
                raise ValueError("Character design can only be saved for a character")
            design = attributes["character_design"]
            if not isinstance(design, dict):
                raise ValueError("Character design must be an object")
            if "active_design_source" in design and design["active_design_source"] not in ("panel", "ai"):
                raise ValueError("Character active design source is invalid")
            # Validate before mutating either draft or confirmed revisions.
            if "constraints" in design:
                design = {**design, "constraints": CharacterConstraints.model_validate(design["constraints"]).model_dump()}
            configs = design.get("dictionary_configurations", [])
            if not isinstance(configs, list) or len(configs) > 50 or any(not isinstance(item, dict) for item in configs):
                raise ValueError("Character dictionary configuration is invalid")
            if len(json.dumps(configs, ensure_ascii=False)) > 60000:
                raise ValueError("Character dictionary configuration is too large")
            if not isinstance(design.get("supplemental_prompt", ""), str) or len(design.get("supplemental_prompt", "")) > 8000:
                raise ValueError("Character design supplemental prompt is invalid")
            if "spatial_constraints" in design:
                from .asset_spatial import CharacterSpatialConstraints
                design = {**design, "spatial_constraints": CharacterSpatialConstraints.model_validate(design["spatial_constraints"]).model_dump(exclude_unset=True)}
            if design.get("schema_version") not in (None, "iframe.character-fields.v1"):
                raise ValueError("Character design schema version is invalid")
            identity = design.get("identity", {})
            look = design.get("look", {})
            if not isinstance(identity, dict) or not isinstance(look, dict):
                raise ValueError("Character design identity and look must be objects")
            for section, allowed in ((identity, {"gender", "age", "face", "face_shape", "forehead", "cheekbones", "jaw", "chin", "eyebrows", "eyes", "eye_detail", "nose", "lips", "makeup", "hair", "skin", "skin_tone", "skin_texture", "height", "build", "recognition_marks"}),
                                     (look, {"clothing", "palette", "footwear", "jewelry", "decoration", "condition", "garment_condition", "jewelry_condition", "accessories", "weapon"})):
                if section.get("editor_mode") not in (None, "notes", "fields"):
                    raise ValueError("Character design editor mode is invalid")
                features = section.get("features", {})
                if not isinstance(features, dict) or set(features) - allowed or any(
                    not isinstance(value, str) or len(value) > 500 for value in features.values()
                ):
                    raise ValueError("Character design features are invalid")
            section_fields = {
                "identity": {"gender", "age", "face", "face_shape", "forehead", "cheekbones", "jaw", "chin", "eyebrows", "eyes", "eye_detail", "nose", "lips", "makeup", "hair", "skin", "skin_tone", "skin_texture", "height", "build", "recognition_marks"},
                "look": {"clothing", "palette", "footwear", "jewelry", "decoration", "condition", "garment_condition", "jewelry_condition", "accessories", "weapon"},
            }
            valid_basis = {"script_fact", "user_specified", "confirmed_design", "verified_reference", "creative_choice"}

            def validate_design_snapshot(snapshot_key: str, *, is_result: bool) -> None:
                if snapshot_key not in design:
                    return
                snapshot = design.get(snapshot_key)
                allowed_snapshot_keys = {"schema_version", "prompt", "identity", "look"}
                if is_result:
                    allowed_snapshot_keys |= {"source", "skill_revision"}
                else:
                    allowed_snapshot_keys |= {
                        "supplemental_prompt", "dictionary_configurations", "constraints", "route",
                        "age_stage", "style_notes", "preset_selections",
                    }
                if not isinstance(snapshot, dict) or set(snapshot) - allowed_snapshot_keys:
                    raise ValueError(f"Character {snapshot_key} is invalid")
                expected_snapshot_version = "iframe.character-design-result.v1" if is_result else "iframe.character-design-input.v1"
                if snapshot.get("schema_version") != expected_snapshot_version:
                    raise ValueError(f"Character {snapshot_key} schema version is invalid")
                prompt = snapshot.get("prompt")
                max_prompt_length = 20000 if is_result else 8000
                if not isinstance(prompt, str) or len(prompt) > max_prompt_length:
                    raise ValueError(f"Character {snapshot_key} prompt is invalid")
                if is_result:
                    if snapshot.get("source") not in {"panel", "ai", "user-edited", "legacy"}:
                        raise ValueError("Character design result source is invalid")
                    skill_revision = snapshot.get("skill_revision")
                    if skill_revision is not None and (not isinstance(skill_revision, str) or len(skill_revision) > 200):
                        raise ValueError("Character design result skill revision is invalid")
                else:
                    supplemental = snapshot.get("supplemental_prompt", "")
                    if not isinstance(supplemental, str) or len(supplemental) > 8000:
                        raise ValueError("Character design input supplemental prompt is invalid")
                    input_configs = snapshot.get("dictionary_configurations", [])
                    if not isinstance(input_configs, list) or len(input_configs) > 50 or any(not isinstance(item, dict) for item in input_configs):
                        raise ValueError("Character design input dictionary configuration is invalid")
                    if len(json.dumps(input_configs, ensure_ascii=False)) > 60000:
                        raise ValueError("Character design input dictionary configuration is too large")
                    if "constraints" in snapshot:
                        snapshot["constraints"] = CharacterConstraints.model_validate(snapshot["constraints"]).model_dump()
                    for field in ("route", "age_stage", "style_notes"):
                        value = snapshot.get(field)
                        if value is not None and (not isinstance(value, str) or len(value) > 1000):
                            raise ValueError(f"Character design input {field} is invalid")
                    preset_selections = snapshot.get("preset_selections", [])
                    if not isinstance(preset_selections, list) or len(preset_selections) > 100 or any(not isinstance(item, dict) for item in preset_selections):
                        raise ValueError("Character design input preset selections are invalid")
                for section_name in ("identity", "look"):
                    section = snapshot.get(section_name)
                    if not isinstance(section, dict) or set(section) - {"visual_notes", "features", "editor_mode", "basis"}:
                        raise ValueError(f"Character {snapshot_key} {section_name} is invalid")
                    notes = section.get("visual_notes")
                    if notes is not None and (not isinstance(notes, str) or len(notes) > 8000):
                        raise ValueError(f"Character {snapshot_key} {section_name} notes are invalid")
                    if section.get("editor_mode") not in (None, "notes", "fields"):
                        raise ValueError(f"Character {snapshot_key} {section_name} editor mode is invalid")
                    features = section.get("features", {})
                    if not isinstance(features, dict) or set(features) - section_fields[section_name] or any(
                        not isinstance(value, str) or len(value) > 500 for value in features.values()
                    ):
                        raise ValueError(f"Character {snapshot_key} {section_name} features are invalid")
                    basis = section.get("basis", [])
                    if not isinstance(basis, list) or len(basis) > 10 or any(item not in valid_basis for item in basis):
                        raise ValueError(f"Character {snapshot_key} {section_name} basis is invalid")

            validate_design_snapshot("design_input", is_result=False)
            validate_design_snapshot("design_result", is_result=True)
            if len(json.dumps({key: design[key] for key in ("design_input", "design_result") if key in design}, ensure_ascii=False)) > 120000:
                raise ValueError("Character design input and result snapshots are too large")
            notes = identity.get("visual_notes")
            visible_notes = isinstance(notes, str) and bool(notes.strip())
            visible_features = any(value.strip() for value in identity.get("features", {}).values())
            visible_identity = visible_notes if identity.get("editor_mode") == "notes" else visible_features or visible_notes
            if design.get("confirmed") and not visible_identity:
                raise ValueError("Confirm a concrete visual design before saving a revision")
            character_design = dict(target_asset.character_design or {})
            character_design["design_draft"] = design
            if design.get("confirmed"):
                revisions = list(character_design.get("design_revisions") or [])
                confirmed = {key: value for key, value in design.items() if key != "confirmed"}
                revisions.append({"revision": len(revisions) + 1, "design": confirmed})
                character_design["design_revisions"] = revisions
            target_asset.character_design = character_design
            attributes = {key: value for key, value in attributes.items() if key != "character_design"}

        if "asset_design" in attributes:
            if asset_type not in ("scene", "prop"):
                raise ValueError("Asset design can only be saved for a scene or prop")
            design = attributes["asset_design"]
            if not isinstance(design, dict):
                raise ValueError("Asset design must be an object")
            scene_fields = {"style", "ambient_lighting", "local_lighting", "reference_viewpoint", "reference_framing", "visual_constraints", "prompt_workspace", "prompt_layers", "asset_baseline", "shot_only_content", "crowd_design", "spatial_constraints"} if asset_type == "scene" else {"dimensions", "spatial_constraints"}
            if set(design) - {"visual_notes", "user_requirements", "unresolved", "confirmed"} - scene_fields:
                raise ValueError("Asset design contains unknown fields")
            notes = design.get("visual_notes")
            if not isinstance(notes, str) or not notes.strip():
                raise ValueError("Asset design requires a concrete visual design")
            if not isinstance(design.get("user_requirements", ""), str):
                raise ValueError("Asset design user requirements must be text")
            if "spatial_constraints" in design:
                from .asset_spatial import SceneSpatialConstraints, PropSpatialConstraints
                schema = SceneSpatialConstraints if asset_type == "scene" else PropSpatialConstraints
                design = {**design, "spatial_constraints": schema.model_validate(design["spatial_constraints"]).model_dump(exclude_unset=True)}
            unresolved = design.get("unresolved", [])
            if not isinstance(unresolved, list) or any(not isinstance(item, str) for item in unresolved):
                raise ValueError("Asset design unresolved items must be text")
            if asset_type == "scene":
                baseline = design.get("asset_baseline", {})
                if baseline:
                    if not isinstance(baseline, dict):
                        raise ValueError("Scene asset baseline must be an object")
                    required = {"scene_identity", "location_type", "fixed_geometry", "fixed_landmarks",
                                "materials", "environment", "time_baseline", "lighting_baseline",
                                "composition_tendency", "reusable_constraints", "basis"}
                    if set(baseline) - required or not required.issubset(baseline):
                        raise ValueError("Scene asset baseline fields are incomplete")
                    for key in ("scene_identity", "location_type", "time_baseline", "lighting_baseline", "composition_tendency"):
                        if not isinstance(baseline[key], str):
                            raise ValueError("Scene asset baseline text fields must be text")
                    for key in ("fixed_geometry", "fixed_landmarks", "materials", "environment", "reusable_constraints", "basis"):
                        if not isinstance(baseline[key], list) or any(not isinstance(item, str) for item in baseline[key]):
                            raise ValueError("Scene asset baseline list fields must contain text")
                shot_only = design.get("shot_only_content", [])
                if not isinstance(shot_only, list) or any(not isinstance(item, str) for item in shot_only):
                    raise ValueError("Scene shot-only content must be text")
            if not isinstance(design.get("confirmed", False), bool):
                raise ValueError("Asset design confirmation must be boolean")
            if asset_type == "prop" and "dimensions" in design:
                measure = design["dimensions"]
                if not isinstance(measure, dict) or set(measure) - {"length_cm"}:
                    raise ValueError("Prop dimensions must contain only length_cm")
                length = measure.get("length_cm")
                if length is not None and (isinstance(length, bool) or not isinstance(length, (int, float)) or not 0 < length <= 10000):
                    raise ValueError("Prop length_cm must be a positive bounded number")
            if asset_type == "scene" and "crowd_design" in design:
                crowd = design["crowd_design"]
                if not isinstance(crowd, dict) or set(crowd) - {"near", "mid", "far"}:
                    raise ValueError("Scene crowd_design must contain near, mid, and far layers")
                for layer_name in ("near", "mid", "far"):
                    layer = crowd.get(layer_name, {})
                    if not isinstance(layer, dict) or set(layer) - {"identity_policy", "density", "subjects", "text_elements", "motion"}:
                        raise ValueError(f"Scene crowd_design {layer_name} is invalid")
                    policy = layer.get("identity_policy", "unidentified")
                    if policy not in {"asset_required", "template_allowed", "unidentified"}:
                        raise ValueError(f"Scene crowd_design {layer_name} identity_policy is invalid")
                    for key in ("density", "motion"):
                        if not isinstance(layer.get(key, ""), str) or len(layer.get(key, "")) > 500:
                            raise ValueError(f"Scene crowd_design {layer_name} {key} must be bounded text")
                    for key in ("subjects", "text_elements"):
                        values = layer.get(key, [])
                        if not isinstance(values, list) or len(values) > 50 or any(not isinstance(item, str) or len(item) > 300 for item in values):
                            raise ValueError(f"Scene crowd_design {layer_name} {key} is invalid")
            if "prompt_workspace" in design:
                # Validate before mutating the asset. This is editor state, never
                # an implicit replacement for the reviewed generation prompt.
                workspace = ScenePromptWorkspace.model_validate(design["prompt_workspace"])
                if design.get("confirmed") and workspace.active_source is not None:
                    if not getattr(workspace, workspace.active_source).prompt.strip():
                        raise ValueError("Selected scene design source must contain a prompt")
                design = {**design, "prompt_workspace": workspace.model_dump(exclude_unset=True)}
            if "prompt_layers" in design:
                layers = ScenePromptLayers.model_validate(design["prompt_layers"])
                design = {**design, "prompt_layers": layers.model_dump(exclude_unset=True)}
                constraints = design.get("visual_constraints") or {}
                if not isinstance(constraints, dict):
                    raise ValueError("Asset design visual_constraints must be an object")
                if (layers.lighting.direction.strip() or layers.lighting.angles is not None) and constraints.get("key_light_direction", "unspecified") != "unspecified":
                    raise ValueError("Select one scene light direction source")
                forbidden = constraints.get("forbidden_light_directions", [])
                if layers.lighting.angles is not None:
                    a, e = layers.lighting.angles.azimuth, layers.lighting.angles.elevation
                    direction = "top" if e >= 60 else "bottom" if e <= -60 else "front" if abs(a) <= 22.5 else "back" if abs(a) >= 157.5 else "side"
                else:
                    direction = {"正面来光": "front", "背面来光": "back", "左侧来光": "side", "右侧来光": "side", "顶部来光": "top", "底部来光": "bottom"}.get(layers.lighting.direction)
                if isinstance(forbidden, list) and direction and direction in forbidden:
                    raise ValueError("Scene light direction conflicts with a forbidden direction")
            for field in scene_fields - {"local_lighting", "visual_constraints", "prompt_workspace", "prompt_layers", "asset_baseline", "shot_only_content", "crowd_design", "dimensions", "spatial_constraints"}:
                value = design.get(field, "")
                if not isinstance(value, str) or len(value) > 2000:
                    raise ValueError(f"Asset design {field} must be bounded text")
            if "local_lighting" in scene_fields:
                local = design.get("local_lighting", {})
                if not isinstance(local, dict) or set(local) - {"target", "effect"}:
                    raise ValueError("Asset design local_lighting must contain target and effect")
                if any(not isinstance(local.get(key, ""), str) or len(local.get(key, "")) > 1000 for key in ("target", "effect")):
                    raise ValueError("Asset design local_lighting must be bounded text")
                if local.get("effect", "").strip() and not local.get("target", "").strip():
                    raise ValueError("Asset design local lighting needs a target")
            if "visual_constraints" in design:
                constraints = design.get("visual_constraints")
                if not isinstance(constraints, dict) or set(constraints) - {
                    "key_light_direction", "forbidden_light_directions", "visible_face_limit", "secondary_people_view",
                }:
                    raise ValueError("Asset design visual_constraints contains unknown fields")
                direction = constraints.get("key_light_direction", "unspecified")
                allowed_directions = {"front", "back", "side", "top", "bottom", "mixed", "unspecified"}
                if not isinstance(direction, str) or direction not in allowed_directions:
                    raise ValueError("Asset design key_light_direction is invalid")
                forbidden = constraints.get("forbidden_light_directions", [])
                if not isinstance(forbidden, list) or any(not isinstance(item, str) or item not in allowed_directions - {"unspecified"} for item in forbidden):
                    raise ValueError("Asset design forbidden_light_directions is invalid")
                face_limit = constraints.get("visible_face_limit")
                if face_limit is not None and (isinstance(face_limit, bool) or not isinstance(face_limit, int) or not 0 <= face_limit <= 50):
                    raise ValueError("Asset design visible_face_limit is invalid")
                people_view = constraints.get("secondary_people_view", "")
                if not isinstance(people_view, str) or len(people_view) > 300:
                    raise ValueError("Asset design secondary_people_view must be bounded text")
            record = dict(target_asset.asset_design or {})
            record["design_draft"] = design
            revisions = list(record.get("design_revisions") or [])
            if design.get("confirmed"):
                confirmed_design = {key: value for key, value in design.items() if key not in {"confirmed", "prompt_workspace"}}
                prompt_workspace = design.get("prompt_workspace", {})
                active_source = prompt_workspace.get("active_source")
                if active_source:
                    confirmed_design["visual_notes"] = prompt_workspace[active_source]["prompt"].strip()
                revisions.append({
                    "revision": len(revisions) + 1,
                    "design": confirmed_design,
                })
            record["design_revisions"] = revisions
            target_asset.asset_design = record
            attributes = {key: value for key, value in attributes.items() if key != "asset_design"}

        # Update attributes
        for key, value in attributes.items():
            if hasattr(target_asset, key):
                setattr(target_asset, key, value)
            else:
                logger.warning(f"Attribute {key} not found in {asset_type} model")

        self._save_after_asset_mutation(source)
        return script

    def add_uploaded_asset_variant(
        self, 
        script_id: str, 
        asset_type: str, 
        asset_id: str, 
        upload_type: str, 
        image_url: str, 
        description: Optional[str] = None
    ) -> Script:
        """
        Adds an uploaded image as a new variant to an asset.
        The uploaded image is marked with is_uploaded_source=True.
        
        Args:
            script_id: The project ID
            asset_type: "character", "scene", or "prop"
            asset_id: The asset ID
            upload_type: "full_body", "head_shot", "three_views", or "image"
            image_url: URL of the uploaded image (OSS Object Key)
            description: Optional modified description for reverse generation
        """
        from .models import ImageVariant, AssetUnit
        
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)

        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        
        # Create new variant with upload source flag
        new_variant = ImageVariant(
            id=str(uuid.uuid4()),
            url=image_url,
            prompt_used=description or target_asset.description,
            is_uploaded_source=True,
            upload_type=upload_type,
            source_origin="upload",
        )
        
        # Update description if provided
        if description:
            target_asset.description = description
        
        # Add variant to the appropriate asset unit
        if asset_type == "character":
            # Map upload_type to the correct asset unit
            if upload_type == "reference_sheet":
                target_unit = target_asset.reference_sheet
            elif upload_type == "full_body":
                target_unit = target_asset.full_body
            elif upload_type == "head_shot":
                target_unit = target_asset.head_shot
            elif upload_type == "three_views":
                target_unit = target_asset.three_views
            else:
                raise ValueError(f"Invalid upload_type for character: {upload_type}")
            
            # Ensure AssetUnit exists
            if target_unit is None:
                target_unit = AssetUnit()
                if upload_type == "reference_sheet":
                    target_asset.reference_sheet = target_unit
                elif upload_type == "full_body":
                    target_asset.full_body = target_unit
                elif upload_type == "head_shot":
                    target_asset.head_shot = target_unit
                elif upload_type == "three_views":
                    target_asset.three_views = target_unit
            
            # Add variant and select it
            target_unit.image_variants.append(new_variant)
            target_unit.selected_image_id = new_variant.id
            target_unit.image_updated_at = time.time()
            if upload_type == "reference_sheet":
                target_asset.image_url = image_url
            
            # === ALSO UPDATE LEGACY FIELDS for frontend compatibility ===
            # Create variant for legacy ImageAsset structure
            legacy_variant = ImageVariant(
                id=new_variant.id,
                url=image_url,
                prompt_used=description or target_asset.description,
                is_uploaded_source=True,
                upload_type=upload_type,
                source_origin="upload",
            )
            
            if upload_type == "full_body":
                # Ensure full_body_asset exists
                if target_asset.full_body_asset is None:
                    from .models import ImageAsset
                    target_asset.full_body_asset = ImageAsset()
                target_asset.full_body_asset.variants.append(legacy_variant)
                target_asset.full_body_asset.selected_id = new_variant.id
                target_asset.full_body_image_url = image_url
            elif upload_type == "head_shot":
                # Ensure headshot_asset exists
                if target_asset.headshot_asset is None:
                    from .models import ImageAsset
                    target_asset.headshot_asset = ImageAsset()
                target_asset.headshot_asset.variants.append(legacy_variant)
                target_asset.headshot_asset.selected_id = new_variant.id
                target_asset.headshot_image_url = image_url
            elif upload_type == "three_views":
                # Ensure three_view_asset exists
                if target_asset.three_view_asset is None:
                    from .models import ImageAsset
                    target_asset.three_view_asset = ImageAsset()
                target_asset.three_view_asset.variants.append(legacy_variant)
                target_asset.three_view_asset.selected_id = new_variant.id
                target_asset.three_view_image_url = image_url
            
            logger.info(f"Added uploaded variant {new_variant.id} to character {asset_id} {upload_type}")
            
        elif asset_type in ["scene", "prop"]:
            from .models import ImageAsset
            if target_asset.image_asset is None:
                target_asset.image_asset = ImageAsset()
            target_asset.image_asset.variants.append(new_variant)
            target_asset.image_asset.selected_id = new_variant.id

            # Also update legacy image_url field
            target_asset.image_url = image_url
            
            logger.info(f"Added uploaded variant {new_variant.id} to {asset_type} {asset_id}")

        # An uploaded, selected reference is already a usable asset.  Keep the
        # generation status in sync with the canonical image container so
        # callers do not require a redundant AI generation before treating the
        # upload as ready.  This applies equally to project, series, and global
        # assets because `_find_asset_with_source` has already resolved the
        # owning container above.
        target_asset.status = GenerationStatus.COMPLETED
        self._register_asset_media(target_asset, script.owner_profile_id)
        
        self._save_after_asset_mutation(source)
        return script

    def update_project_style(self, script_id: str, style_preset: str, style_prompt: Optional[str] = None) -> Script:
        """Updates the global style settings for a project."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        script.style_preset = style_preset
        script.style_prompt = style_prompt
        script.updated_at = time.time()
        self._save_data()
        return script
    
    def save_art_direction(self, script_id: str, selected_style_id: str, style_config: Dict[str, Any], custom_styles: List[Dict[str, Any]] = None, ai_recommendations: List[Dict[str, Any]] = None) -> Script:
        """Saves the Art Direction configuration."""
        from .models import ArtDirection
        
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        local_director_profile = script.art_direction.director_profile if script.art_direction else None
        # Create Art Direction object
        art_direction = ArtDirection(
            selected_style_id=selected_style_id,
            style_config=style_config,
            custom_styles=custom_styles or [],
            ai_recommendations=ai_recommendations or [],
            director_profile=local_director_profile,
        )
        
        script.art_direction = art_direction
        script.updated_at = time.time()
        self._save_data()
        return script

    def effective_art_direction(self, script: Script) -> Optional[ArtDirection]:
        local = script.art_direction
        if isinstance(local, dict):
            local = ArtDirection(**local)
        series = self.series_store.get(script.series_id) if script.series_id else None
        inherited = series.art_direction if series else None
        if isinstance(inherited, dict):
            inherited = ArtDirection(**inherited)
        if not local:
            return inherited
        if local.style_config or not inherited or not inherited.style_config:
            return local
        # A local Director profile is not a visual style override. Resolve
        # the current series style at use time while keeping the local profile.
        return local.model_copy(update={
            "selected_style_id": inherited.selected_style_id,
            "style_config": inherited.style_config,
        })

    def effective_director_profile(self, script: Script) -> Optional[DirectorProfile]:
        """Resolve episode profile first, then adopted Series profile.

        The returned Series profile is a read-only global handoff here; an
        Episode Director draft may still add local events and continuity.
        """
        art_direction = self.effective_art_direction(script)
        if art_direction and art_direction.director_profile:
            return art_direction.director_profile
        if script.series_id:
            return self.effective_series_director_profile(script.series_id)
        return None

    def effective_series_director_profile(self, series_id: str) -> Optional[DirectorProfile]:
        series = self.series_store.get(series_id)
        if not series:
            return None
        if series.director_profile_revisions:
            return series.director_profile_revisions[-1].profile
        return series.art_direction.director_profile if series.art_direction else None

    def series_director_analysis_context(self, series_id: str):
        series = self.series_store.get(series_id)
        if not series:
            raise ValueError("Series not found")
        episodes = self.get_series_episodes(series_id)
        context = series.source_context.get("preamble", "") if series.source_context else ""
        source = "\n\n".join(
            part for part in [context, *[episode.original_text for episode in episodes]] if part
        )
        # Series assets are reusable visual references, not evidence that a
        # character, place or prop occurs in the submitted story.
        entities = {kind: [] for kind in ("characters", "scenes", "props")}
        for episode in episodes:
            source_entities = self.director_source_assets(episode)
            for kind in ("characters", "scenes", "props"):
                known = {item["id"] for item in entities[kind]}
                for item in source_entities[kind]:
                    if item.id in known:
                        continue
                    fields = ("id", "name", "description", "persona", "base_character_id") if kind == "characters" else ("id", "name", "description")
                    entities[kind].append({field: getattr(item, field, None) for field in fields})
                    known.add(item.id)
        entities["scope"] = "series"
        style = series.art_direction.style_config if series.art_direction else {}
        return series, episodes, source, entities, style

    def preview_series_director_profile(self, series_id: str, *, skill_snapshot=None, stage_cache=None, save_step=None) -> Dict[str, Any]:
        series, episodes, source, entities, style = self.series_director_analysis_context(series_id)
        if skill_snapshot:
            entities["selected_creative_methods"] = skill_snapshot
        try:
            if stage_cache is not None:
                from .director_profile_stages import analyze_in_stages
                def validate_stage(draft):
                    normalized = normalize_director_profile_draft(draft)
                    if isinstance(normalized.get("story_map"), dict):
                        # Series has no Episode ledger. Bind a transient global
                        # source identity for structural validation, then omit
                        # the map from the final Series handoff as before.
                        normalized["story_map"].update(
                            source_revision=1, source_revision_id="series-source:" + hashlib.sha256(source.encode()).hexdigest(),
                            people=self._director_story_people(entities["characters"]))
                    validated = DirectorProfile(**normalized)
                    if validated.story_map is not None:
                        normalized["story_map"] = validated.story_map.model_dump()
                    return normalized
                analyzed = analyze_in_stages(
                    self.script_processor, source, entities, style, cached=stage_cache,
                    save_step=save_step, validate_profile=validate_stage)
            else:
                analyzed = self.script_processor.analyze_director_profile_with_audit(
                    source, entities, style, "auto")
        except Exception as exc:
            audit = getattr(exc, "director_audit", None)
            if not isinstance(audit, dict):
                audit = getattr(self.script_processor, "_last_director_source_audit", {})
            raw = (audit["raw_response"] if isinstance(audit, dict) and "raw_response" in audit
                   else getattr(self.script_processor, "_last_director_raw_response", ""))
            if isinstance(audit, dict):
                audit = dict(audit)
                if raw:
                    audit["raw_response"] = raw
                audit["normalization_status"] = "needs_review"
                audit["admission_status"] = "blocked"
                try:
                    setattr(exc, "director_audit", audit)
                except Exception:
                    pass
            raise
        normalized = normalize_director_profile_draft(analyzed["profile"])
        # A Series profile is global context, not an Episode source ledger.
        normalized["creative_skill_run"] = director_skill_provenance(skill_snapshot or [])
        normalized["story_map"] = None
        normalized["source_revision"] = None
        normalized["source_revision_id"] = ""
        return {
            "profile": normalized,
            "source_audit": analyzed.get("source_audit", {}),
            "scope": "series",
            "episode_count": len(episodes),
        }

    def save_series_director_profile_draft(self, series_id: str, draft: Dict[str, Any], draft_name: Optional[str] = None) -> Series:
        series = self.series_store.get(series_id)
        if not series:
            raise ValueError("Series not found")
        normalized = normalize_director_profile_draft(draft)
        normalized["story_map"] = None
        series.director_profile_draft = DirectorProfile(**normalized)
        series.director_profile_draft_revision += 1
        series.director_profile_draft_name = draft_name or series.director_profile_draft_name
        series.updated_at = time.time()
        self._save_series_data_unlocked()
        return series

    def save_series_source_context(self, series_id: str, text: str) -> Series:
        """Persist user supplied whole-work material separately from Director JSON."""
        series = self.series_store.get(series_id)
        if not series:
            raise ValueError("Series not found")
        value = (text or "").strip()
        series.source_context = ({
            "schema_version": 1,
            "kind": "series_submission_context",
            "preamble": value,
            "text": value,
            "body_char_count": 0,
        } if value else {})
        series.updated_at = time.time()
        self._save_series_data_unlocked()
        return series

    def confirm_series_director_profile(self, series_id: str) -> Series:
        series = self.series_store.get(series_id)
        if not series or not series.director_profile_draft:
            raise ValueError("Series Director draft not found")
        draft = series.director_profile_draft
        content_hash = hashlib.sha256(json.dumps(
            _director_profile_content(draft), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        revision = (series.director_profile_revisions[-1].revision + 1) if series.director_profile_revisions else 1
        confirmed = draft.model_copy(update={"revision": revision, "content_hash": content_hash, "confirmed_at": time.time()})
        series.director_profile_revisions.append(DirectorProfileRevision(
            revision=revision, content_hash=content_hash, profile=confirmed,
            confirmed_at=confirmed.confirmed_at,
        ))
        series.director_profile_draft = confirmed.model_copy(deep=True)
        series.director_style_hash = _director_style_hash(
            series.art_direction.style_config if series.art_direction else {}
        )
        if series.art_direction:
            series.art_direction.director_profile = confirmed
        else:
            series.art_direction = ArtDirection(selected_style_id="series-director", style_config={}, director_profile=confirmed)
        series.updated_at = time.time()
        self._save_series_data_unlocked()
        return series

    def storyboard_visual_style(self, script: Script) -> Dict[str, Any]:
        """Return the stable project-level style contract used across storyboard frames."""
        art_direction = self.effective_art_direction(script)
        if art_direction:
            return {
                "selected_style_id": art_direction.selected_style_id,
                "style_config": art_direction.style_config,
            }
        return {
            "style_preset": script.style_preset,
            "style_prompt": script.style_prompt,
        }

    @staticmethod
    def _confirmed_scene_design(scene: Optional[Scene]) -> tuple[Optional[int], Dict[str, Any]]:
        if scene is None or not isinstance(scene.asset_design, dict):
            return None, {}
        revisions = scene.asset_design.get("design_revisions") or []
        if not isinstance(revisions, list) or not revisions:
            return None, {}
        latest = revisions[-1]
        if not isinstance(latest, dict) or not isinstance(latest.get("design"), dict):
            return None, {}
        return latest.get("revision"), latest["design"]

    @staticmethod
    def _scene_design_has_light(design: Dict[str, Any]) -> bool:
        constraints = design.get("visual_constraints")
        return bool(str(design.get("ambient_lighting") or "").strip()) or (
            isinstance(constraints, dict) and constraints.get("key_light_direction") not in (None, "unspecified")
        )

    def _storyboard_scene_asset(self, script: Script, frame: StoryboardFrame) -> Optional[Scene]:
        scene = next((item for item in getattr(script, "scenes", []) if item.id == frame.scene_id), None)
        if scene is not None:
            return scene
        try:
            resolved = self.resolve_project_assets(script)
            return next((item for item in resolved["scenes"] if item.id == frame.scene_id), None)
        except (AttributeError, KeyError, TypeError):
            return None

    def storyboard_frame_prompt_projection(self, script: Script, frame: StoryboardFrame) -> str:
        """Build the current frame's bounded visual prompt projection.

        This is deliberately per-frame: only the episode/project style baseline
        is shared. Shot-specific lighting, action, camera and continuity data
        come from this frame and are never copied from an adjacent shot.
        """
        style = self.storyboard_visual_style(script)
        style_config = style.get("style_config") if isinstance(style, dict) else None
        style_text = ""
        if isinstance(style_config, dict):
            style_text = str(
                style_config.get("positive_prompt")
                or style_config.get("style_prompt")
                or ""
            ).strip()
        if not style_text:
            style_text = str(style.get("style_prompt") or style.get("style_preset") or "").strip()
        scene = self._storyboard_scene_asset(script, frame)
        scene_revision, scene_design = self._confirmed_scene_design(scene)
        if isinstance(scene_design.get("style"), str) and scene_design["style"].strip():
            style_text = scene_design["style"].strip()
        if frame.style_prompt_override and frame.style_prompt_override.strip():
            style_text = frame.style_prompt_override.strip()

        scene_design_parts: List[str] = []
        if scene_design:
            baseline = scene_design.get("asset_baseline")
            if isinstance(baseline, dict) and baseline.get("scene_identity"):
                scene_design_parts.append("场景资产基线：" + str(baseline["scene_identity"]).strip())
                for key, label in (("location_type", "地点类型"), ("fixed_geometry", "固定结构"),
                                   ("fixed_landmarks", "固定地标"), ("materials", "材质"),
                                   ("environment", "环境"), ("time_baseline", "默认时间"),
                                   ("lighting_baseline", "世界光影"),
                                   ("composition_tendency", "构图倾向"),
                                   ("reusable_constraints", "复用约束")):
                    value = baseline.get(key)
                    if isinstance(value, list):
                        value = "、".join(str(item).strip() for item in value if str(item).strip())
                    if isinstance(value, str) and value.strip():
                        scene_design_parts.append(f"{label}：{value.strip()}")
            else:
                notes = str(scene_design.get("visual_notes") or "").strip()
                if notes and (scene is None or notes not in scene.description):
                    scene_design_parts.append("空间与内容：" + notes)
            for key, label in (
                ("ambient_lighting", "环境光"),
                ("reference_viewpoint", "基础视角"),
                ("reference_framing", "占位与深度"),
            ):
                value = scene_design.get(key)
                if isinstance(value, str) and value.strip():
                    scene_design_parts.append(f"{label}：{value.strip()}")
            constraints = scene_design.get("visual_constraints")
            if isinstance(constraints, dict):
                light_names = {"front": "正面光", "back": "背面光", "side": "侧面光",
                               "top": "顶部光", "bottom": "底部光", "mixed": "混合光"}
                direction = constraints.get("key_light_direction")
                if direction in light_names:
                    scene_design_parts.append("主光方向：" + light_names[direction])
                forbidden = constraints.get("forbidden_light_directions")
                if isinstance(forbidden, list):
                    names = [light_names[item] for item in forbidden if item in light_names]
                    if names:
                        scene_design_parts.append("禁止光线方向：" + "、".join(names))

        lighting_parts: List[str] = []
        if frame.lighting:
            lighting_parts.extend(
                str(value).strip()
                for value in (
                    frame.lighting.direction,
                    frame.lighting.quality,
                    frame.lighting.color_temp,
                    frame.lighting.description,
                )
                if value and str(value).strip()
            )
        if frame.lighting_override and frame.lighting_override.strip():
            lighting_parts.append(frame.lighting_override.strip())

        parts = [
            str(frame.visual_description or frame.action_description or "").strip(),
            (f"Location: {scene.name}" if isinstance(scene_design.get("asset_baseline"), dict)
             and scene_design["asset_baseline"].get("scene_identity") else
             f"Location: {scene.name}. {scene.description}") if scene else "",
            "场景视觉基线：" + "；".join(scene_design_parts)
            if scene_design_parts and scene_revision is not None else "",
            f"Visual style: {style_text}" if style_text else "",
            f"Lighting: {'; '.join(lighting_parts)}" if lighting_parts else "",
            f"Shot size: {frame.shot_size}" if frame.shot_size else "",
            f"Camera angle: {frame.camera_angle}" if frame.camera_angle else "",
            f"Composition: {frame.composition}" if frame.composition else "",
        ]
        return "\n".join(item for item in parts if item)

    def storyboard_render_prompt_projection(self, script: Script, frame: StoryboardFrame, prompt: str) -> str:
        """Compose a draft render prompt with only this frame's constraints."""
        self._validate_reference_visual_projection(script, frame)
        context = frame.director_shot_context
        if frame.composition and isinstance(context, dict):
            context = {**context}
            if isinstance(context.get("shot"), dict):
                context["shot"] = {key: value for key, value in context["shot"].items() if key != "composition"}
        _, scene_design = self._confirmed_scene_design(self._storyboard_scene_asset(script, frame))
        if self._scene_design_has_light(scene_design) and isinstance(context, dict):
            # A confirmed scene baseline supersedes older plan lighting. The
            # frame's explicit lighting fields are projected separately below.
            context = {**context}
            if isinstance(context.get("shot"), dict):
                context["shot"] = {key: value for key, value in context["shot"].items() if key != "lighting"}
            else:
                context.pop("lighting", None)
        prompt = self._reference_semantic_prompt(script, prompt, frame.workbench_material_references)
        projected_context = append_projected_shot_context(prompt.strip(), context)
        frame_projection = self.storyboard_frame_prompt_projection(script, frame)
        asset_visual_context, _ = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        reference_clauses = reference_projection_prompt_clauses(
            frame.reference_visual_projection,
            frame,
            self._storyboard_scene_asset(script, frame),
        )
        return "\n\n".join(filter(None, [
            projected_context,
            "CURRENT SHOT VISUAL CONSTRAINTS:\n" + frame_projection if frame_projection else "",
            "已确认资产外观：\n" + asset_visual_context if asset_visual_context else "",
            "EXPLICIT REFERENCE VISUAL CONTEXT:\n" + "\n".join(reference_clauses) if reference_clauses else "",
        ]))

    def director_prompt_context(
        self,
        script: Script,
        subject_ids: Optional[List[str]] = None,
        *,
        director_profile: Any = _DIRECTOR_PROFILE_UNSET,
        execution_context: Any = _DIRECTOR_CONTEXT_UNSET,
    ) -> str:
        profile = (
            self.effective_director_profile(script)
            if director_profile is _DIRECTOR_PROFILE_UNSET
            else director_profile
        )
        if execution_context is _DIRECTOR_CONTEXT_UNSET:
            execution_context = self.director_execution_context(script, subject_ids=subject_ids)
        if not profile and not execution_context:
            return ""
        payload = execution_context or {}
        return (
            f"Director profile revision: {profile.revision if profile else 'none'}. Treat confirmed "
            "director decisions as execution context. Script fact ledger entries carry explicit "
            "evidence_status; uncertain or conflicted entries must not be treated as established facts. "
            "Ranges use zero-based Unicode code points and [start, end). "
            + json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )

    def generation_lineage(
        self,
        script: Script,
        director_profile: Optional[DirectorProfile] = None,
        execution_context: Optional[Dict[str, Any]] = None,
        source_range: Optional[Tuple[int, int]] = None,
        *,
        pinned: bool = True,
    ) -> ArtifactLineage:
        """Capture only revision references that were available to this generation call."""
        if not pinned:
            return ArtifactLineage(status="legacy_unpinned")

        source_revision_id = self.source_revision_id(script, script.source_revision)
        ledger = (execution_context or {}).get("script_fact_ledger") or {}
        ledger_status = ledger.get("status", "none")
        fact_ids: List[str] = []
        source_ranges: List[SourceRange] = []
        if source_range:
            source_ranges.append(SourceRange(start=source_range[0], end=source_range[1]))
        if ledger_status == "current":
            for fact in ledger.get("facts", []):
                if fact.get("fact_id"):
                    fact_ids.append(fact["fact_id"])
                for span in fact.get("source_ranges", []):
                    source_ranges.append(SourceRange(**span))

        unique_ranges = {
            (span.start, span.end): span for span in source_ranges
        }
        return ArtifactLineage(
            status="pinned",
            source_revision=script.source_revision,
            source_revision_id=source_revision_id,
            director_profile_revision=(director_profile.revision if director_profile else None),
            director_profile_hash=(director_profile.content_hash if director_profile else None),
            fact_ledger_revision=ledger.get("ledger_revision"),
            fact_ledger_source_revision_id=ledger.get("source_revision_id"),
            fact_ledger_status=ledger_status,
            fact_ids=list(dict.fromkeys(fact_ids))[:40],
            source_ranges=list(unique_ranges.values())[:40],
        )

    def storyboard_analysis_lineage(self, script_id: str, text: str) -> ArtifactLineage:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        source_range = self._source_range_for_text(script, text)
        profile = self.effective_director_profile(script)
        execution_context = self.director_execution_context(
            script, source_range=source_range, director_profile=profile,
        )
        return self.generation_lineage(
            script, profile, execution_context, source_range,
        )

    def storyboard_workflow_lineage(self, script_id, text, mode="auto", skill_snapshot=None):
        lineage = self.storyboard_analysis_lineage(script_id, text)
        script = self.scripts[script_id]
        resolved = ("plan" if script.director_shooting_plan_revisions else "script") if mode == "auto" else mode
        if resolved not in ("plan", "script"):
            raise ValueError("Unknown storyboard mode")
        if resolved == "plan" and skill_snapshot:
            raise ValueError("按导演计划生成不重新执行创作 Skills")
        lineage.storyboard_mode = resolved
        if resolved == "script":
            assets = self.resolve_project_assets(script)
            context = self._storyboard_asset_library_context(assets)
            lineage.storyboard_asset_context_hash = hashlib.sha256(json.dumps(
                context, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode()).hexdigest()
        if resolved == "plan" and script.director_shooting_plan_revisions:
            context = self.project_episode_visual_context(script_id)
            lineage.shooting_plan_revision = context.shooting_plan_revision
            lineage.shooting_plan_hash = context.shooting_plan_hash
        if resolved == "plan":
            if not lineage.shooting_plan_revision:
                raise ValueError("请先确认导演拍摄计划")
            if text.strip() != script.original_text.strip():
                raise ValueError("按导演计划生成目前需使用完整本集剧本")
        lineage.creative_skill_run = director_skill_provenance(skill_snapshot or [])
        return lineage

    def validate_storyboard_coverage(self, script_id, frames, lineage):
        if lineage and lineage.storyboard_mode == "plan":
            from .storyboard_workflow import validate_plan_coverage
            context = self.project_episode_visual_context(script_id).model_dump()
            validate_plan_coverage(context["shots"], frames)

    def validate_storyboard_lineage(
        self,
        script_id: str,
        text: str,
        lineage: ArtifactLineage,
    ) -> None:
        """Reject applying a pinned draft after any pinned upstream revision changes."""
        if lineage.status != "pinned":
            return
        current = self.storyboard_analysis_lineage(script_id, text)
        pinned_fields = (
            "source_revision", "source_revision_id", "director_profile_revision",
            "director_profile_hash", "fact_ledger_revision",
            "fact_ledger_source_revision_id", "fact_ledger_status",
        )
        changed = [
            field for field in pinned_fields
            if getattr(lineage, field) != getattr(current, field)
        ]
        if lineage.storyboard_mode:
            try:
                workflow = self.storyboard_workflow_lineage(script_id, text, lineage.storyboard_mode)
            except ValueError as exc:
                raise StaleStoryboardDraftError(str(exc)) from exc
            changed.extend(field for field in (
                "shooting_plan_revision", "shooting_plan_hash", "storyboard_asset_context_hash",
            )
                           if getattr(lineage, field) != getattr(workflow, field))
        if changed:
            raise StaleStoryboardDraftError(
                "Storyboard draft lineage is stale; upstream revisions changed: "
                + ", ".join(changed)
            )

    def director_execution_context(
        self,
        script: Script,
        source_range: Optional[Tuple[int, int]] = None,
        subject_ids: Optional[List[str]] = None,
        director_profile: Any = _DIRECTOR_PROFILE_UNSET,
    ) -> Optional[Dict[str, Any]]:
        """Return bounded, version-pinned Director and approved fact context."""
        profile = (
            self.effective_director_profile(script)
            if director_profile is _DIRECTOR_PROFILE_UNSET
            else director_profile
        )
        ledger_context = self._fact_ledger_execution_context(
            script,
            source_range=source_range,
            subject_ids=subject_ids,
        )
        if not profile and ledger_context is None:
            return None
        payload = director_execution_payload(profile) if profile else {}
        if ledger_context is not None:
            payload["script_fact_ledger"] = ledger_context
        return payload

    @staticmethod
    def _fact_ledger_execution_context(
        script: Script,
        source_range: Optional[Tuple[int, int]] = None,
        subject_ids: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Build a bounded projection of the approved ledger for one stage call."""
        if not script.fact_ledger_revision:
            return None
        current = script.fact_ledger_revisions[-1] if script.fact_ledger_revisions else None
        if current is None or current.revision != script.fact_ledger_revision:
            return {
                "status": "unavailable",
                "ledger_revision": script.fact_ledger_revision or None,
                "reason": "ledger_snapshot_missing",
                "facts": [],
            }
        if current.source_revision != script.source_revision:
            return {
                "status": "stale",
                "ledger_revision": current.revision,
                "source_revision": current.source_revision,
                "source_revision_id": current.source_revision_id,
                "current_source_revision": script.source_revision,
                "facts": [],
            }
        wanted = set(subject_ids or [])
        facts = []
        truncated = False
        for fact in current.facts:
            if fact.evidence_status == "rejected":
                continue
            if wanted and fact.subject_ids and not wanted.intersection(fact.subject_ids):
                continue
            if source_range and fact.source_ranges:
                start, end = source_range
                if not any(span.start < end and start < span.end for span in fact.source_ranges):
                    continue
            projected = fact.model_dump()
            candidate = facts + [projected]
            if len(candidate) > 40 or len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) > 7200:
                truncated = True
                break
            facts.append(projected)
        return {
            "status": "current",
            "ledger_revision": current.revision,
            "source_revision": current.source_revision,
            "source_revision_id": current.source_revision_id,
            "facts": facts,
            "truncated": truncated,
        }

    @staticmethod
    def _source_range_for_text(script: Script, text: str) -> Optional[Tuple[int, int]]:
        if not text:
            return None
        first = script.original_text.find(text)
        if first < 0 or script.original_text.find(text, first + 1) >= 0:
            return None
        return first, first + len(text)

    def director_analysis_context(self, script_id: str) -> Tuple[Script, Dict[str, Any], Dict[str, Any]]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        # Director interpretation is grounded in this episode's extracted
        # entities. The storyboard asset resolver also includes the entire
        # shared library, which is only a pool of visual references.
        source_entities = self.director_source_assets(script)
        entities = {
            "characters": [{
                "id": item.id, "name": item.name, "description": item.description,
                "persona": item.persona, "base_character_id": item.base_character_id,
                "person_id": item.base_character_id or item.id,
            } for item in source_entities["characters"]],
            "scenes": [{"id": item.id, "name": item.name, "description": item.description} for item in source_entities["scenes"]],
            "props": [{"id": item.id, "name": item.name, "description": item.description} for item in source_entities["props"]],
        }
        if script.series_id:
            series = self.series_store.get(script.series_id)
            if series:
                # Series context is a read-only handoff. It is kept separate
                # from episode entities so the model cannot mistake global
                # characters/events for events already occurring in this episode.
                entities = dict(entities)
                entities["series_context"] = series.source_context
                series_profile = self.effective_series_director_profile(series.id)
                if series_profile:
                    entities["series_director_understanding"] = series_profile.model_dump()
        art_direction = self.effective_art_direction(script)
        style = art_direction.style_config if art_direction else {}
        return script, entities, style

    @staticmethod
    def director_source_assets(script: Script) -> Dict[str, List]:
        """Only entities extracted into this script can bind Director facts."""
        return {"characters": script.characters, "scenes": script.scenes, "props": script.props}

    def preview_director_profile(self, script_id: str, *, skill_snapshot=None) -> Dict[str, Any]:
        analyzed = self.preview_director_profile_with_audit(script_id, skill_snapshot=skill_snapshot)
        self._last_director_analysis_audit = analyzed.get("source_audit", {})
        return analyzed["profile"]

    def preview_director_profile_with_audit(self, script_id: str, source_mode: str = "auto", *, skill_snapshot=None, stage_cache=None, save_step=None) -> Dict[str, Any]:
        script, entities, style = self.director_analysis_context(script_id)
        if skill_snapshot:
            entities["selected_creative_methods"] = skill_snapshot
        source_audit = {}
        analyzer = getattr(self.script_processor, "analyze_director_profile_with_audit", None)
        try:
            if stage_cache is not None:
                from .director_profile_stages import analyze_in_stages
                def validate_stage(draft):
                    normalized = normalize_director_profile_draft(draft)
                    self._bind_director_story_map(script, entities, normalized)
                    validated = DirectorProfile(**normalized)
                    self._validate_director_story_map(script, normalized.get("story_map"))
                    if validated.story_map is not None:
                        normalized["story_map"] = validated.story_map.model_dump()
                    return normalized
                analyzed = analyze_in_stages(
                    self.script_processor, script.original_text, entities, style, source_mode=source_mode,
                    cached=stage_cache, save_step=save_step, validate_profile=validate_stage)
                draft, source_audit = analyzed["profile"], analyzed["source_audit"]
            elif callable(analyzer):
                analyzed = analyzer(script.original_text, entities, style, source_mode)
                if isinstance(analyzed, dict) and isinstance(analyzed.get("profile"), dict):
                    draft = analyzed["profile"]
                    source_audit = analyzed.get("source_audit", {})
                else:
                    # Test doubles and older processors may expose a dynamic
                    # attribute here; only the explicit envelope is the new
                    # contract. Fall back to the stable legacy method.
                    draft = self.script_processor.analyze_director_profile(
                        script.original_text, entities, style
                    )
                    source_audit = getattr(self.script_processor, "_last_director_source_audit", {})
            else:
                draft = self.script_processor.analyze_director_profile(script.original_text, entities, style)
                source_audit = getattr(self.script_processor, "_last_director_source_audit", {})
            normalized = normalize_director_profile_draft(draft)
            normalized["creative_skill_run"] = director_skill_provenance(skill_snapshot or [])
            self._bind_director_story_map(script, entities, normalized)
            validated = DirectorProfile(**normalized)
            self._validate_director_story_map(script, normalized.get("story_map"))
            if validated.story_map is not None:
                normalized["story_map"] = validated.story_map.model_dump()
            if isinstance(source_audit, dict):
                source_audit["normalization_status"] = "normalized"
                source_audit["admission_status"] = "confirmable"
            self._last_director_analysis_audit = source_audit
            return {"profile": normalized, "source_audit": source_audit}
        except Exception as exc:
            request_audit = getattr(exc, "director_audit", None)
            if isinstance(request_audit, dict):
                source_audit = request_audit
            elif not source_audit:
                source_audit = getattr(self.script_processor, "_last_director_source_audit", {})
            raw = (source_audit["raw_response"] if isinstance(source_audit, dict) and "raw_response" in source_audit
                   else getattr(self.script_processor, "_last_director_raw_response", ""))
            if isinstance(source_audit, dict):
                source_audit = dict(source_audit)
                if raw:
                    source_audit["raw_response"] = raw
                source_audit["normalization_status"] = "needs_review"
                source_audit["admission_status"] = "blocked"
            if isinstance(exc, ValidationError):
                labels = {"missing": "缺少必填字段", "list_type": "应为数组", "model_type": "应为对象",
                          "dict_type": "应为对象", "string_type": "应为文本"}
                fields = [".".join(map(str, item["loc"])) + "：" + labels.get(item["type"], "字段格式或引用无效")
                          for item in exc.errors(include_input=False, include_url=False)]
                # Keep model prose out of public errors while retaining the
                # original response in the owner-scoped audit for diagnosis.
                error = ValueError("导演返回结构不完整：" + "；".join(fields[:6]))
                error.director_audit = source_audit
                raise error from None
            try:
                setattr(exc, "director_audit", source_audit)
            except Exception:
                pass
            raise

    def refine_director_profile(self, script_id: str, draft: Dict[str, Any],
                                instructions: List[str]) -> Dict[str, Any]:
        script, entities, style = self.director_analysis_context(script_id)
        normalized_draft = normalize_director_profile_draft(draft)
        self._bind_director_story_map(script, entities, normalized_draft)
        DirectorProfile(**normalized_draft)
        self._validate_director_story_map(script, normalized_draft.get("story_map"))
        revised_patch = self.script_processor.refine_director_profile(
            script.original_text, entities, style, normalized_draft, instructions
        )
        normalized_result = merge_director_profile_patch(normalized_draft, revised_patch)
        self._bind_director_story_map(script, entities, normalized_result)
        validated = DirectorProfile(**normalized_result)
        self._validate_director_story_map(script, normalized_result.get("story_map"))
        if validated.story_map is not None:
            normalized_result["story_map"] = validated.story_map.model_dump()
        return normalized_result

    @staticmethod
    def _director_entity_field(item: Any, field: str, default: Any = None) -> Any:
        return item.get(field, default) if isinstance(item, dict) else getattr(item, field, default)

    @staticmethod
    def _director_story_people(characters: List[Any]) -> List[Dict[str, Any]]:
        """Group visual character variants under their stable base character ID."""
        field = ComicGenPipeline._director_entity_field
        by_id = {str(field(item, "id", "")): item for item in characters if field(item, "id")}
        grouped: Dict[str, Dict[str, Any]] = {}
        for character in characters:
            character_id = str(field(character, "id", "") or "")
            if not character_id:
                continue
            person_id = str(field(character, "base_character_id") or character_id)
            base = by_id.get(person_id, character)
            display_name = (
                field(base, "persona", "")
                or field(base, "name", "")
                or field(character, "persona", "")
                or field(character, "name", "")
                or person_id
            )
            entry = grouped.setdefault(person_id, {
                "person_id": person_id,
                "display_name": str(display_name),
                "variant_character_ids": [],
            })
            if character_id not in entry["variant_character_ids"]:
                entry["variant_character_ids"].append(character_id)
        return sorted(grouped.values(), key=lambda item: item["display_name"])

    def _bind_director_story_map(
        self,
        script: Script,
        entities: Dict[str, Any],
        profile: Dict[str, Any],
    ) -> None:
        """Bind a current story map to server-owned source and character IDs."""
        story_map = profile.get("story_map")
        if story_map is None:
            return
        if story_map is None:
            return
        if not isinstance(story_map, dict):
            raise ValueError("story_map must be an object")
        story_map = dict(story_map)
        source_revision = story_map.get("source_revision")
        if source_revision is not None and source_revision != script.source_revision:
            raise ValueError("Story map source revision changed; refresh it before saving")
        source_revision_id = self.source_revision_id(script, script.source_revision)
        supplied_source_id = story_map.get("source_revision_id")
        if supplied_source_id and supplied_source_id != "__pending__" and supplied_source_id != source_revision_id:
            raise ValueError("Story map source revision identity does not match the current script")
        story_map["schema_version"] = 1
        story_map["source_revision"] = script.source_revision
        story_map["source_revision_id"] = source_revision_id
        story_map.setdefault("fact_ledger_revision", None)
        story_map["people"] = self._director_story_people(entities.get("characters", []))
        known_character_ids = {
            character_id
            for person in story_map["people"]
            for character_id in person.get("variant_character_ids", [])
        }
        character_lookup: Dict[str, List[str]] = {}
        for character in entities.get("characters", []):
            character_id = str(self._director_entity_field(character, "id", "") or "")
            labels = [character_id, self._director_entity_field(character, "name", ""), self._director_entity_field(character, "persona", "")]
            for label in labels:
                key = str(label or "").strip().casefold()
                if key:
                    character_lookup.setdefault(key, []).append(character_id)
        for phase in story_map.get("phases", []):
            if not isinstance(phase, dict):
                continue
            for event in phase.get("events", []):
                if not isinstance(event, dict):
                    continue
                raw_ids = event.get("character_ids", [])
                if not isinstance(raw_ids, list):
                    raw_ids = []
                raw_refs = event.get("character_refs", [])
                if not isinstance(raw_refs, list):
                    raw_refs = []
                resolved_refs = []
                unresolved_refs = []
                for ref in raw_refs:
                    matches = character_lookup.get(str(ref or "").strip().casefold(), [])
                    if len(matches) == 1:
                        resolved_refs.append(matches[0])
                    else:
                        unresolved_refs.append(str(ref))
                valid_ids = [item for item in raw_ids if item in known_character_ids] + resolved_refs
                unknown_ids = [item for item in raw_ids if item not in known_character_ids] + unresolved_refs
                existing_unknown = event.get("unresolved_character_refs", [])
                if not isinstance(existing_unknown, list):
                    existing_unknown = []
                event["character_ids"] = list(dict.fromkeys(valid_ids))
                event["unresolved_character_refs"] = list(dict.fromkeys(existing_unknown + unknown_ids))[:20]
        known_person_ids = {person.get("person_id") for person in story_map["people"]}
        person_lookup: Dict[str, List[str]] = {}
        for person in story_map["people"]:
            for label in (person.get("person_id"), person.get("display_name")):
                key = str(label or "").strip().casefold()
                if key:
                    person_lookup.setdefault(key, []).append(person.get("person_id"))
        for arc in story_map.get("relationship_arcs", []):
            if not isinstance(arc, dict):
                continue
            raw_ids = arc.get("person_ids", [])
            if not isinstance(raw_ids, list):
                raw_ids = []
            raw_refs = arc.get("person_refs", [])
            if not isinstance(raw_refs, list):
                raw_refs = []
            resolved_refs = []
            unresolved_refs = []
            for ref in raw_refs:
                matches = person_lookup.get(str(ref or "").strip().casefold(), [])
                if len(matches) == 1:
                    resolved_refs.append(matches[0])
                else:
                    unresolved_refs.append(str(ref))
            candidate_ids = list(dict.fromkeys([item for item in raw_ids if item in known_person_ids] + resolved_refs))
            arc["person_ids"] = candidate_ids[:2]
            overflow_ids = candidate_ids[2:]
            unknown_ids = [item for item in raw_ids if item not in known_person_ids] + unresolved_refs + overflow_ids
            existing_unknown = arc.get("unresolved_person_refs", [])
            if not isinstance(existing_unknown, list):
                existing_unknown = []
            arc["unresolved_person_refs"] = list(dict.fromkeys(existing_unknown + unknown_ids))[:20]
            # Relationship arcs require a pair for the strict model. An
            # unresolved or one-sided model arc is retained as a review item,
            # but is omitted from the canonical arc list until the user binds
            # the missing person.
        for thread in story_map.get("story_threads", []):
            if not isinstance(thread, dict):
                continue
            raw_ids = thread.get("person_ids", [])
            if not isinstance(raw_ids, list):
                raw_ids = []
            thread["person_ids"] = list(dict.fromkeys(item for item in raw_ids if item in known_person_ids))
            unknown_ids = [item for item in raw_ids if item not in known_person_ids]
            existing_unknown = thread.get("unresolved_person_refs", [])
            if not isinstance(existing_unknown, list):
                existing_unknown = []
            thread["unresolved_person_refs"] = list(dict.fromkeys(existing_unknown + unknown_ids))[:20]
        profile["story_map"] = story_map

    def _effective_shooting_story_map(self, script: Script, profile: DirectorProfile) -> Optional[Dict[str, Any]]:
        """Return the explicit map, or a transient legacy projection for planning.

        Legacy Director profiles remain hash-compatible and are not rewritten.
        The projection is only used to make a plan; the user can later edit and
        save the explicit map as part of the Director revision.
        """
        if profile.story_map is not None:
            return profile.story_map.model_dump()
        raw = profile.model_dump(exclude={"story_map"})
        projected = self._legacy_story_map_for_planning(raw)
        if projected is None:
            return None
        self._bind_director_story_map(script, self.director_source_assets(script), projected)
        return projected

    @staticmethod
    def _legacy_story_map_for_planning(profile: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        timeline = profile.get("timeline") if isinstance(profile.get("timeline"), list) else []
        events = profile.get("key_events") if isinstance(profile.get("key_events"), list) else []
        if not timeline and not events:
            return None
        phases = []
        for index, item in enumerate(timeline or [{}]):
            label = item if isinstance(item, str) else str(item.get("phase") or item.get("title") or item.get("name") or f"阶段 {index + 1}")
            phases.append({"phase_id": f"legacy-phase-{index + 1}", "order": index, "label": label, "time_anchor": "", "events": []})
        for index, item in enumerate(events):
            phase = phases[min(index, len(phases) - 1)]
            description = item if isinstance(item, str) else str(item.get("description") or item.get("event") or item.get("scene") or f"事件 {index + 1}")
            phase["events"].append({"event_id": f"legacy-event-{index + 1}", "order": len(phase["events"]), "title": description[:80], "description": description, "character_ids": [], "dramatic_function": "", "source_fact_ids": [], "evidence_status": "interpretation"})
        if not any(phase["events"] for phase in phases):
            phases[0]["events"].append({"event_id": "legacy-event-1", "order": 0, "title": phases[0]["label"], "description": phases[0]["label"], "character_ids": [], "dramatic_function": "", "source_fact_ids": [], "evidence_status": "interpretation"})
        return {"schema_version": 1, "source_revision": None, "source_revision_id": "", "fact_ledger_revision": None, "people": [], "phases": phases, "relationship_arcs": [], "story_threads": []}

    def _validate_director_story_map(self, script: Script, value: Any) -> None:
        if value is None:
            return
        story_map = value.model_dump() if hasattr(value, "model_dump") else value
        if not isinstance(story_map, dict):
            raise ValueError("story_map must be an object")
        source_revision = story_map.get("source_revision")
        if source_revision != script.source_revision:
            raise ValueError("Story map source revision changed; regenerate or refresh the Director interpretation")
        expected_source_id = self.source_revision_id(script, script.source_revision)
        if story_map.get("source_revision_id") != expected_source_id:
            raise ValueError("Story map source revision identity does not match the current script")

        resolved = self.director_source_assets(script)
        available_characters = resolved.get("characters", [])
        valid_people = {
            item["person_id"]: set(item["variant_character_ids"])
            for item in self._director_story_people(available_characters)
        }
        people = story_map.get("people", [])
        for person in people:
            person_id = person.get("person_id")
            if person_id not in valid_people:
                raise ValueError(f"Story map references unknown person {person_id}")
            if not set(person.get("variant_character_ids", [])).issubset(valid_people[person_id]):
                raise ValueError(f"Story map person {person_id} references an unknown character variant")

        referenced_fact_ids = set()
        for phase in story_map.get("phases", []):
            for event in phase.get("events", []):
                referenced_fact_ids.update(event.get("source_fact_ids", []))
        for arc in story_map.get("relationship_arcs", []):
            for state in arc.get("states", []):
                referenced_fact_ids.update(state.get("source_fact_ids", []))
        if not referenced_fact_ids:
            return

        ledger_revision = story_map.get("fact_ledger_revision")
        snapshot = next((
            item for item in script.fact_ledger_revisions
            if item.revision == ledger_revision
        ), None)
        if snapshot is None or snapshot.source_revision != script.source_revision:
            raise ValueError("Story map fact citations must reference a confirmed ledger for the current script revision")
        facts_by_id = {fact.fact_id: fact for fact in snapshot.facts}
        missing = referenced_fact_ids - set(facts_by_id)
        if missing:
            raise ValueError("Story map references facts absent from its pinned ledger: " + ", ".join(sorted(missing)))
        rejected = [
            fact_id for fact_id in referenced_fact_ids
            if facts_by_id[fact_id].evidence_status == "rejected"
        ]
        if rejected:
            raise ValueError("Story map cannot cite rejected facts: " + ", ".join(sorted(rejected)))

        explicit_fact_ids = {
            fact_id
            for phase in story_map.get("phases", [])
            for event in phase.get("events", [])
            if event.get("evidence_status") == "explicit"
            for fact_id in event.get("source_fact_ids", [])
        } | {
            fact_id
            for arc in story_map.get("relationship_arcs", [])
            for state in arc.get("states", [])
            if state.get("evidence_status") == "explicit"
            for fact_id in state.get("source_fact_ids", [])
        }
        unconfirmed = [
            fact_id for fact_id in explicit_fact_ids
            if facts_by_id[fact_id].evidence_status != "confirmed"
        ]
        if unconfirmed:
            raise ValueError("Explicit story-map claims must cite confirmed facts: " + ", ".join(sorted(unconfirmed)))

    @staticmethod
    def _validate_director_story_map_for_confirmation(value: Any) -> None:
        """Allow incomplete maps to be saved as drafts, but not confirmed."""
        if value is None:
            return
        story_map = value.model_dump() if hasattr(value, "model_dump") else value
        phases = story_map.get("phases", [])
        if not phases:
            raise ValueError("Add at least one story phase before confirming the story map")
        events = [event for phase in phases for event in phase.get("events", [])]
        if not events:
            raise ValueError("Add at least one story event before confirming the story map")
        for phase in phases:
            if not str(phase.get("label", "")).strip():
                raise ValueError("Name every story phase before confirming the story map")
            for event in phase.get("events", []):
                if not str(event.get("description", "")).strip():
                    raise ValueError("Describe every story event before confirming the story map")
                if event.get("evidence_status") == "explicit" and not event.get("source_fact_ids"):
                    raise ValueError(
                        f"故事事件 {event.get('event_id', '')} 标为“已证实”但未关联已确认的事实账本条目；"
                        "请关联事实，或将证据状态改为“导演解读”后再确认。"
                    )
        for arc in story_map.get("relationship_arcs", []):
            for state in arc.get("states", []):
                if state.get("evidence_status") == "explicit" and not state.get("source_fact_ids"):
                    raise ValueError(
                        f"人物关系 {arc.get('relationship_id', '')} / 阶段 {state.get('phase_id', '')} "
                        "标为“已证实”但未关联已确认的事实账本条目；请关联事实，或将证据状态改为“导演解读”后再确认。"
                    )
        for thread in story_map.get("story_threads", []):
            if not str(thread.get("label", "")).strip():
                raise ValueError("Name every story thread before confirming the story map")

    @staticmethod
    def _shooting_plan_content(plan: Any) -> Dict[str, Any]:
        if plan is None:
            return {}
        return plan.model_dump(exclude={"generated_at"}) if hasattr(plan, "model_dump") else {
            key: value for key, value in plan.items() if key != "generated_at"
        }

    def _shooting_plan_asset_identities(self, script: Script, plan: DirectorShootingPlan) -> List[DirectorPlanAssetIdentity]:
        referenced = {"character": set(), "scene": set(), "prop": set()}
        for scene in plan.scenes:
            if scene.scene_asset_id:
                referenced["scene"].add(scene.scene_asset_id)
            referenced["prop"].update(scene.prop_ids)
            for beat in scene.beats:
                for shot in beat.shots:
                    referenced["character"].update(shot.character_ids)
                    referenced["prop"].update(shot.prop_ids)
                    referenced["prop"].update(item.prop_id for item in shot.prop_bindings)
                    if shot.scene_binding and shot.scene_binding.scene_asset_id:
                        referenced["scene"].add(shot.scene_binding.scene_asset_id)
                    referenced["character"].update(item.person_id for item in shot.cast_bindings)
                    referenced["character"].update(item.era_variant_id for item in shot.cast_bindings if item.era_variant_id)
        resolved = self.resolve_episode_assets(script)
        return [DirectorPlanAssetIdentity(
            asset_type=asset_type, asset_id=asset.id,
            name=asset.name, description=asset.description,
        ) for asset_type, collection in (("character", "characters"), ("scene", "scenes"), ("prop", "props"))
            for asset in resolved[collection] if asset.id in referenced[asset_type]]

    @staticmethod
    def retire_episode_plan_asset(script: Script, asset_type: str, asset_id: str) -> None:
        retired = script.retired_plan_asset_ids.setdefault(asset_type, [])
        source_ids = [asset_id]
        if asset_type == "character":
            source_ids.extend(person_id for person_id, current_id in script.episode_person_asset_bindings.items()
                              if current_id == asset_id)
            script.episode_person_asset_bindings = {
                person_id: current_id for person_id, current_id in script.episode_person_asset_bindings.items()
                if current_id != asset_id
            }
        elif asset_type in ("scene", "prop"):
            replacements = (script.episode_scene_asset_replacements if asset_type == "scene"
                            else script.episode_prop_asset_replacements)
            source_ids.extend(source_id for source_id, current_id in replacements.items() if current_id == asset_id)
            if replacements.get(asset_id) and replacements[asset_id] != asset_id:
                source_ids.remove(asset_id)
            for source_id in source_ids:
                replacements.pop(source_id, None)
            if asset_type == "scene":
                script.episode_plan_scene_asset_bindings = {
                    key: value for key, value in script.episode_plan_scene_asset_bindings.items()
                    if value != asset_id
                }
        for source_id in source_ids:
            if source_id not in retired:
                retired.append(source_id)

    def director_shooting_plan_lineage(self, script_id: str) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        profile = self.effective_director_profile(script)
        if profile is None:
            raise ValueError("Confirm a Director interpretation before generating a shooting plan")
        story_map = self._effective_shooting_story_map(script, profile)
        if story_map is None:
            raise ValueError("Adopt a Director interpretation with at least one timeline or event before generating a shooting plan")
        style = self.storyboard_visual_style(script)
        style_hash = hashlib.sha256(json.dumps(
            style, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        return {
            "source_revision": script.source_revision,
            "source_revision_id": self.source_revision_id(script, script.source_revision),
            "director_profile_revision": profile.revision,
            "director_profile_hash": profile.content_hash,
            "effective_style_hash": style_hash,
        }

    def _validate_director_shooting_plan(self, script: Script, value: Any) -> DirectorShootingPlan:
        plan = value if isinstance(value, DirectorShootingPlan) else DirectorShootingPlan(**value)
        profile = self.effective_director_profile(script)
        if profile is None:
            raise ValueError("A confirmed Director interpretation is required for the shooting plan")
        expected = self.director_shooting_plan_lineage(script.id)
        for key in DIRECTOR_PLAN_STABLE_LINEAGE_KEYS:
            current_value = expected[key]
            if getattr(plan, key) != current_value:
                raise ValueError(f"Shooting plan lineage is stale: {key} changed")
        story_map = self._effective_shooting_story_map(script, profile)
        assert story_map is not None
        valid_event_ids = {
            event.get("event_id") for phase in story_map.get("phases", []) for event in phase.get("events", [])
        }
        requested_event_ids = {
            event_id for scene in plan.scenes for beat in scene.beats for event_id in beat.story_event_ids
        }
        for scene in plan.scenes:
            for beat in scene.beats:
                for shot in beat.shots:
                    if shot.information_design:
                        design = shot.information_design
                        requested_event_ids.update(design.source_event_ids + design.reveal_event_ids + design.payoff_event_ids)
        missing_events = requested_event_ids - valid_event_ids
        if missing_events:
            raise ValueError("Shooting plan references unknown Director story events: " + ", ".join(sorted(missing_events)))

        available_entities = self.resolve_episode_assets(script)
        available_characters = {character.id for character in available_entities["characters"]}
        available_props = {prop.id for prop in available_entities["props"]}
        requested_characters = {
            character_id
            for scene in plan.scenes
            for beat in scene.beats
            for shot in beat.shots
            for character_id in shot.character_ids
        }
        requested_props = {
            prop_id
            for scene in plan.scenes
            for prop_id in scene.prop_ids
        } | {
            prop_id
            for scene in plan.scenes
            for beat in scene.beats
            for shot in beat.shots
            for prop_id in shot.prop_ids
        }
        unresolved_characters = sorted(requested_characters - available_characters)
        unresolved_props = sorted(requested_props - available_props)
        if unresolved_characters or unresolved_props:
            logger.warning(
                "Shooting plan contains unbound entity references: characters=%s props=%s",
                unresolved_characters,
                unresolved_props,
            )
        if any(shot.crowd_instances for scene in plan.scenes for beat in scene.beats for shot in beat.shots):
            series = self.series_store.get(script.series_id) if script.series_id else None
            roster = {item.extra_id: item for item in (series.extra_roster if series else [])}
            for scene in plan.scenes:
                for beat in scene.beats:
                    for shot in beat.shots:
                        for crowd in shot.crowd_instances:
                            key = crowd.extra_id or crowd.template_id
                            entry = roster.get(key)
                            expected = "fixed_extra" if crowd.extra_id else "extra_template"
                            if entry is None:
                                raise ValueError(f"Shooting plan references missing crowd asset: {key}")
                            if entry.kind != expected:
                                raise ValueError(f"Shooting plan crowd kind does not match: {key}")
        from .llm import split_director_source
        allowed_source_refs = {
            item["source_ref"] for item in split_director_source(
                script.original_text, direct_max_chars=4500, target_chars=4000, max_chars=4500,
            )
        }
        requested_source_refs = {
            source_ref for scene in plan.scenes for source_ref in scene.source_chunk_refs
        }
        unknown_source_refs = requested_source_refs - allowed_source_refs
        if unknown_source_refs:
            raise ValueError("Shooting plan references unknown script source chunks: " + ", ".join(sorted(unknown_source_refs)))
        return plan

    def _validate_director_shooting_plan_structure(self, script: Script, value: Any) -> DirectorShootingPlan:
        """Validate a user accepted stale snapshot without rewriting its lineage.

        A stale plan is a user decision, not a server error. Keep structural
        validation and the immutable plan snapshot, while allowing references to
        the older Director interpretation/source revision to remain auditable.
        """
        plan = value if isinstance(value, DirectorShootingPlan) else DirectorShootingPlan(**value)
        if self.effective_director_profile(script) is None:
            raise ValueError("A confirmed Director interpretation is required for the shooting plan")
        return plan

    def preview_director_shooting_plan(
        self,
        script_id: str,
        *,
        load_batches=None,
        save_batch=None,
        expected_lineage: Optional[Dict[str, Any]] = None,
        model: Optional[str] = None,
        skill_snapshot=None,
    ) -> DirectorShootingPlan:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        lineage = self.director_shooting_plan_lineage(script_id)
        if expected_lineage and expected_lineage != lineage:
            raise ValueError("Shooting plan inputs changed before generation started")
        profile = self.effective_director_profile(script)
        assert profile is not None
        story_map = self._effective_shooting_story_map(script, profile)
        assert story_map is not None
        resolved = self.resolve_project_assets(script)
        available_character_ids = {item.id for item in resolved["characters"]}
        available_scene_ids = {item.id for item in resolved["scenes"]}
        available_prop_ids = {item.id for item in resolved["props"]}
        unbound_entity_refs: set[str] = set()
        entities = {
            "characters": [{
                "id": item.id,
                "name": item.name,
                "persona": item.persona,
                "base_character_id": item.base_character_id,
                "description": item.description,
            } for item in resolved["characters"]],
            "scenes": [{"id": item.id, "name": item.name, "description": item.description} for item in resolved["scenes"]],
            "props": [{"id": item.id, "name": item.name, "description": item.description} for item in resolved["props"]],
        }
        from .llm import split_director_source
        chunks = split_director_source(
            script.original_text, direct_max_chars=4500, target_chars=4000, max_chars=4500,
        )
        cached = load_batches() if load_batches else {}
        scenes: List[Dict[str, Any]] = []
        unresolved_questions: List[str] = []
        from .shooting_plan_stages import shooting_event_reference_error
        for index, chunk in enumerate(chunks):
            if self.director_shooting_plan_lineage(script_id) != lineage:
                raise ValueError("Shooting plan inputs changed during generation")
            prior = cached.get(index)
            cached_payload = prior.get("frames") if isinstance(prior, dict) else None
            if isinstance(cached_payload, dict) and isinstance(cached_payload.get("result"), dict):
                cached_result = cached_payload["result"]
            elif isinstance(prior, dict) and isinstance(prior.get("result"), dict):
                # Accept the early in-process cache shape while no durable rows
                # from this implementation have shipped.
                cached_result = prior["result"]
            else:
                cached_result = None
            if cached_result is not None and (
                    ScriptProcessor._validate_director_shooting_chunk(cached_result)
                    or shooting_event_reference_error(cached_result, director_execution_payload(profile))):
                # Re-enter its durable checkpoint so only invalid beat details
                # are regenerated; a cached envelope is not proof of admission.
                cached_result = None
            if prior and prior.get("source_ref") == chunk["source_ref"] and cached_result is not None:
                chunk_result = cached_result
            else:
                previous_scene = None
                if scenes:
                    last = scenes[-1]
                    recent_character_ids = []
                    recent_prop_ids = []
                    for prior_beat in last.get("beats", [])[-2:]:
                        for prior_shot in prior_beat.get("shots", [])[-4:]:
                            for value in prior_shot.get("character_ids", []):
                                if value not in recent_character_ids:
                                    recent_character_ids.append(value)
                            for value in prior_shot.get("prop_ids", []):
                                if value not in recent_prop_ids:
                                    recent_prop_ids.append(value)
                    previous_scene = {
                        "scene_ref": last["scene_ref"],
                        "heading": last["heading"],
                        "location": last["location"],
                        "time_anchor": last["time_anchor"],
                        "place_continuity_id": last.get("place_continuity_id") or "",
                        "time_continuity_id": last.get("time_continuity_id") or "",
                        "environment_atmosphere": last["environment_atmosphere"],
                        "last_beat": last["beats"][-1]["title"] if last["beats"] else "",
                        # Explicit handoff state keeps the next chunk grounded
                        # without resending the entire accumulated plan. This
                        # is continuity memory, not a new screenplay fact.
                        "continuity_out": last.get("continuity_out", ""),
                        "recent_character_ids": recent_character_ids[:40],
                        "recent_prop_ids": recent_prop_ids[:40],
                        "unresolved_questions": last.get("unresolved_questions", [])[:20],
                    }
                if skill_snapshot:
                    entities["selected_creative_methods"] = skill_snapshot
                checkpoint = cached_payload.get('checkpoint') if isinstance(cached_payload, dict) else None

                def save_checkpoint(value):
                    nonlocal checkpoint
                    if self.director_shooting_plan_lineage(script_id) != lineage:
                        raise ValueError('Shooting plan inputs changed during generation')
                    checkpoint = value
                    return not save_batch or save_batch(index, chunk['source_ref'], {'checkpoint': value})

                try:
                    chunk_result = self.script_processor.plan_director_shooting_chunk(
                        chunk["text"],
                        entities,
                        director_execution_payload(profile),
                        self.storyboard_visual_style(script),
                        previous_scene,
                        source_ref=chunk["source_ref"],
                        **({"model": model} if model else {}),
                        checkpoint=checkpoint,
                        save_checkpoint=save_checkpoint,
                    )
                except DirectorShootingChunkError as exc:
                    stage = getattr(exc, 'shooting_plan_failure', {})
                    location = f"，场景 {stage['scene']} 节拍 {stage['beat']}" if stage.get('scene') else ''
                    error = DirectorShootingChunkError(
                        exc.category, f"第 {index + 1}/{len(chunks)} 段{location}：{exc.public_reason}"
                    )
                    if hasattr(exc, 'shooting_contract_diagnostic'):
                        error.shooting_contract_diagnostic = exc.shooting_contract_diagnostic
                    error.shooting_plan_failure = {**getattr(exc, 'shooting_plan_failure', {}),
                                                   'chunk': index + 1, 'chunks': len(chunks)}
                    raise error from exc
                except Exception as exc:
                    exc.shooting_plan_failure = {**getattr(exc, 'shooting_plan_failure', {}),
                                                 'chunk': index + 1, 'chunks': len(chunks)}
                    raise
                chunk_error = ScriptProcessor._validate_director_shooting_chunk(chunk_result)
                if chunk_error:
                    error = DirectorShootingChunkError(
                        'aggregate_contract',
                        f"第 {index + 1}/{len(chunks)} 段汇总未通过校验：{chunk_error}"
                    )
                    error.shooting_plan_failure = {'stage': 'finalize', 'chunk': index + 1, 'chunks': len(chunks)}
                    raise error
                batch_result = {'result': chunk_result}
                if checkpoint:
                    batch_result['checkpoint'] = checkpoint
                if save_batch and not save_batch(index, chunk["source_ref"], batch_result):
                    raise RuntimeError("拍摄计划任务已过期，请重试。")
            if ScriptProcessor._validate_director_shooting_chunk(chunk_result):
                raise RuntimeError(f"拍摄计划缓存段 {index + 1}/{len(chunks)} 已不符合当前镜头契约，请重新生成。")

            chunk_questions = chunk_result.get("unresolved_questions", [])
            if isinstance(chunk_questions, list):
                unresolved_questions.extend(str(item)[:500] for item in chunk_questions if str(item).strip())
            raw_scenes = chunk_result.get("scenes", [])
            if not raw_scenes:
                raise RuntimeError(f"拍摄计划分析第 {index + 1}/{len(chunks)} 段没有返回场景。")
            for scene_index, raw_scene in enumerate(raw_scenes):
                if not isinstance(raw_scene, dict):
                    raise RuntimeError("拍摄计划场景必须是对象。")
                continuation = raw_scene.get("continues_previous_scene") is True and scene_index == 0 and bool(scenes)
                if continuation:
                    target = scenes[-1]
                    target["source_chunk_refs"].append(chunk["source_ref"])
                    target["source_chunk_refs"] = list(dict.fromkeys(target["source_chunk_refs"]))
                    if not target["heading"]:
                        target["heading"] = str(raw_scene.get("heading", ""))[:240]
                    if not target["location"]:
                        target["location"] = str(raw_scene.get("location", ""))[:240]
                    if not target["time_anchor"]:
                        target["time_anchor"] = str(raw_scene.get("time_anchor", ""))[:160]
                    for continuity_key in ("place_continuity_id", "time_continuity_id"):
                        incoming_id = str(raw_scene.get(continuity_key) or "").strip()[:120]
                        if incoming_id and target.get(continuity_key) and incoming_id != target[continuity_key]:
                            unresolved_questions.append(
                                f"连续场景 {target['scene_id']} 的 {continuity_key} 在片段间不一致，请复核")
                        elif incoming_id and not target.get(continuity_key):
                            target[continuity_key] = incoming_id
                    if not target["environment_atmosphere"]:
                        target["environment_atmosphere"] = str(raw_scene.get("environment_atmosphere", ""))[:1600]
                    if not target["continuity_in"]:
                        target["continuity_in"] = str(raw_scene.get("continuity_in", ""))[:1200]
                    if raw_scene.get("continuity_out"):
                        target["continuity_out"] = str(raw_scene.get("continuity_out", ""))[:1200]
                    if target["duration_seconds"] is None and isinstance(raw_scene.get("duration_seconds"), int):
                        target["duration_seconds"] = raw_scene["duration_seconds"]
                    beat_offset = len(target["beats"])
                else:
                    target = {
                        "scene_id": f"plan-scene-{uuid.uuid4().hex}",
                        "order": len(scenes),
                        "scene_ref": str(raw_scene.get("scene_ref", ""))[:240],
                        "heading": str(raw_scene.get("heading", ""))[:240],
                        "location": str(raw_scene.get("location", ""))[:240],
                        "time_anchor": str(raw_scene.get("time_anchor", ""))[:160],
                        "place_continuity_id": str(raw_scene.get("place_continuity_id") or "").strip()[:120] or None,
                        "time_continuity_id": str(raw_scene.get("time_continuity_id") or "").strip()[:120] or None,
                        "environment_atmosphere": str(raw_scene.get("environment_atmosphere", ""))[:1600],
                        "continues_previous_scene": continuation,
                        "continuity_in": str(raw_scene.get("continuity_in", ""))[:1200],
                        "continuity_out": str(raw_scene.get("continuity_out", ""))[:1200],
                        "duration_seconds": raw_scene.get("duration_seconds") if isinstance(raw_scene.get("duration_seconds"), int) else None,
                        "unresolved_questions": [],
                        "source_chunk_refs": [chunk["source_ref"]],
                        "prop_ids": [],
                        "beats": [],
                    }
                    scenes.append(target)
                    beat_offset = 0
                questions = raw_scene.get("unresolved_questions", [])
                if isinstance(questions, list):
                    target["unresolved_questions"].extend(str(item)[:500] for item in questions[:20] if str(item).strip())
                scene_prop_ids = raw_scene.get("prop_ids", [])
                if isinstance(scene_prop_ids, list):
                    valid_scene_props = [item for item in scene_prop_ids if item in available_prop_ids]
                    unbound_entity_refs.update(str(item) for item in scene_prop_ids if item not in available_prop_ids)
                    target["prop_ids"] = list(dict.fromkeys(target["prop_ids"] + valid_scene_props))
                raw_beats = raw_scene.get("beats", [])
                if not isinstance(raw_beats, list):
                    raise RuntimeError("拍摄计划的 beats 必须是数组。")
                for beat_index, raw_beat in enumerate(raw_beats):
                    if not isinstance(raw_beat, dict):
                        raise RuntimeError("拍摄计划 beat 必须是对象。")
                    raw_shots = raw_beat.get("shots", [])
                    if not isinstance(raw_shots, list):
                        raise RuntimeError("拍摄计划的 shots 必须是数组。")
                    beat = {
                        "beat_id": f"plan-beat-{uuid.uuid4().hex}",
                        "order": beat_offset + beat_index,
                        "title": str(raw_beat.get("title", ""))[:180],
                        "dramatic_purpose": str(raw_beat.get("dramatic_purpose", ""))[:1200],
                        "emotional_change": str(raw_beat.get("emotional_change", ""))[:1000],
                        "duration_seconds": raw_beat.get("duration_seconds") if isinstance(raw_beat.get("duration_seconds"), int) else None,
                        "keep_with_next": raw_beat.get("keep_with_next") is True,
                        "source_chunk_refs": [chunk["source_ref"]],
                        "story_event_ids": raw_beat.get("story_event_ids", []),
                        "shots": [],
                    }
                    for shot_index, raw_shot in enumerate(raw_shots):
                        if not isinstance(raw_shot, dict):
                            raise RuntimeError("拍摄计划 shot 必须是对象。")
                        dialogue = raw_shot.get("dialogue", [])
                        if not isinstance(dialogue, list):
                            raise RuntimeError("shot dialogue 必须是数组。")
                        raw_character_ids = raw_shot.get("character_ids", [])
                        raw_prop_ids = raw_shot.get("prop_ids", [])
                        raw_cast_bindings = raw_shot.get("cast_bindings", [])
                        cast_bindings = []
                        if isinstance(raw_cast_bindings, list):
                            for binding in raw_cast_bindings[:20]:
                                if not isinstance(binding, dict) or not str(binding.get("person_id", "")).strip():
                                    continue
                                cast_bindings.append({
                                    "person_id": str(binding["person_id"])[:120],
                                    "era_variant_id": str(binding["era_variant_id"])[:120] if binding.get("era_variant_id") else None,
                                    "scene_look_id": str(binding["scene_look_id"])[:120] if binding.get("scene_look_id") else None,
                                    "continuity_state": binding.get("continuity_state") if isinstance(binding.get("continuity_state"), dict) else {},
                                    "binding_status": binding.get("binding_status") if binding.get("binding_status") in {"unresolved", "suggested", "selected", "confirmed"} else "suggested",
                                })
                        raw_scene_binding = raw_shot.get("scene_binding")
                        scene_binding = None
                        if isinstance(raw_scene_binding, dict):
                            scene_binding = {
                                "scene_asset_id": str(raw_scene_binding["scene_asset_id"])[:120] if raw_scene_binding.get("scene_asset_id") else None,
                                "interior_exterior": raw_scene_binding.get("interior_exterior") if raw_scene_binding.get("interior_exterior") in {"interior", "exterior", "mixed"} else None,
                                "time_of_day": str(raw_scene_binding["time_of_day"])[:80] if raw_scene_binding.get("time_of_day") else None,
                                "season": str(raw_scene_binding["season"])[:80] if raw_scene_binding.get("season") else None,
                                "weather": str(raw_scene_binding["weather"])[:160] if raw_scene_binding.get("weather") else None,
                                "binding_status": raw_scene_binding.get("binding_status") if raw_scene_binding.get("binding_status") in {"unresolved", "suggested", "selected", "confirmed"} else "suggested",
                            }
                        raw_prop_bindings = raw_shot.get("prop_bindings", [])
                        prop_bindings = []
                        if isinstance(raw_prop_bindings, list):
                            for binding in raw_prop_bindings[:20]:
                                if not isinstance(binding, dict) or not str(binding.get("prop_id", "")).strip():
                                    continue
                                prop_bindings.append({
                                    "prop_id": str(binding["prop_id"])[:120],
                                    "state": str(binding.get("state", "present"))[:120],
                                    "binding_status": binding.get("binding_status") if binding.get("binding_status") in {"unresolved", "suggested", "selected", "confirmed"} else "suggested",
                                })
                        character_ids = [item for item in raw_character_ids if item in available_character_ids] if isinstance(raw_character_ids, list) else []
                        prop_ids = [item for item in raw_prop_ids if item in available_prop_ids] if isinstance(raw_prop_ids, list) else []
                        unresolved_entity_refs = []
                        if isinstance(raw_character_ids, list):
                            unresolved_entity_refs.extend(f"character:{item}" for item in raw_character_ids if item not in available_character_ids)
                        if isinstance(raw_prop_ids, list):
                            unresolved_entity_refs.extend(f"prop:{item}" for item in raw_prop_ids if item not in available_prop_ids)
                        unbound_entity_refs.update(unresolved_entity_refs)
                        beat["shots"].append({
                            "shot_id": f"plan-shot-{uuid.uuid4().hex}",
                            "order": shot_index,
                            "title": str(raw_shot.get("title", ""))[:180],
                            "visual_intent": str(raw_shot.get("visual_intent", ""))[:2400],
                            "director_effect": str(raw_shot.get("director_effect", ""))[:2400],
                            "information_design": raw_shot.get("information_design"),
                            "performance_action": str(raw_shot.get("performance_action", ""))[:2400],
                            "action_physics": str(raw_shot.get("action_physics", ""))[:1800],
                            "shot_size": str(raw_shot.get("shot_size", ""))[:64],
                            "camera_angle": str(raw_shot.get("camera_angle", ""))[:120],
                            "composition": str(raw_shot.get("composition", ""))[:1200],
                            "camera_movement": str(raw_shot.get("camera_movement", ""))[:500],
                            "lighting": raw_shot.get("lighting", {}),
                            # A model suggestion is not a user decision. An
                            # independent-lighting reason becomes effective
                            # only after the editor explicitly enters it.
                            "lighting_override_reason": "",
                            "lighting_override_selected": False,
                            "duration_seconds": raw_shot.get("duration_seconds"),
                            "dialogue": dialogue,
                            "ambient_sound": str(raw_shot.get("ambient_sound", ""))[:1000],
                            "character_ids": character_ids,
                            "prop_ids": prop_ids,
                            "cast_bindings": cast_bindings,
                            "scene_binding": scene_binding,
                            "prop_bindings": prop_bindings,
                            "unresolved_entity_refs": unresolved_entity_refs,
                        })
                    target["beats"].append(beat)
        if not scenes:
            raise RuntimeError("Director shooting-plan analysis returned no scenes")
        if unbound_entity_refs:
            unresolved_questions.append("模型返回了未登记实体引用，已忽略：" + ", ".join(sorted(unbound_entity_refs)[:20]))
        lighting_baselines = []
        seen_pairs = set()
        for scene in scenes:
            pair = (scene.get("place_continuity_id"), scene.get("time_continuity_id"))
            if not all(pair) or pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            first_shot = next((shot for beat in scene["beats"] for shot in beat["shots"]), None)
            scene_binding = (first_shot.get("scene_binding") or {}) if first_shot else {}
            first_lighting = (first_shot.get("lighting") or {}) if first_shot else {}
            lighting_baselines.append({
                "place_continuity_id": pair[0], "time_continuity_id": pair[1],
                "story_time": scene["time_anchor"],
                "daylight_phase": scene_binding.get("time_of_day") or "",
                "weather": scene_binding.get("weather") or "",
                "shadow_direction": "",
                "lighting": first_lighting,
            })
        # A shared place/time pair has one approved baseline. The model often
        # restates the same light in different prose; those restatements are
        # inherited, not independent shot lighting. Keep only explicit changes.
        for scene in scenes:
            pair = (scene.get("place_continuity_id"), scene.get("time_continuity_id"))
            if not all(pair) or pair not in seen_pairs:
                continue
            for beat in scene["beats"]:
                for shot in beat["shots"]:
                    if not shot["lighting_override_selected"] or not shot["lighting_override_reason"].strip():
                        shot["lighting"] = {}
        try:
            plan = DirectorShootingPlan(
                **lineage,
                creative_skill_run=director_skill_provenance(skill_snapshot or []),
                scenes=scenes,
                lighting_baselines=lighting_baselines,
                unresolved_questions=list(dict.fromkeys(unresolved_questions))[:80],
                generated_at=time.time(),
            )
            return self.normalize_director_shooting_plan_lighting(
                self._validate_director_shooting_plan(script, plan)
            )
        except Exception as exc:
            exc.shooting_plan_failure = {'stage': 'finalize'}
            raise

    @staticmethod
    def normalize_director_shooting_plan_lighting(value: Any) -> DirectorShootingPlan:
        """Project unreasoned shots onto their reviewed place/time baseline.

        Older AI-generated drafts may store an orphan continuity ID or a
        different natural-language paraphrase on each shot. A single ID cannot
        identify a reviewed place/time pair. Within a reviewed pair, only an
        explicit user selection and reason make shot lighting independent.
        """
        plan = value if isinstance(value, DirectorShootingPlan) else DirectorShootingPlan(**value)
        normalized = plan.model_copy(deep=True)
        baselines = {
            (item.place_continuity_id, item.time_continuity_id): item
            for item in normalized.lighting_baselines
        }
        for scene in normalized.scenes:
            if bool(scene.place_continuity_id) != bool(scene.time_continuity_id):
                orphan = scene.place_continuity_id or scene.time_continuity_id
                question = f"场景 {scene.scene_ref or scene.scene_id} 的单侧连续性关联 {orphan} 已取消，待核验地点与时段关系。"
                if question not in scene.unresolved_questions and len(scene.unresolved_questions) < 20:
                    scene.unresolved_questions.append(question)
                scene.place_continuity_id = None
                scene.time_continuity_id = None
            pair = (scene.place_continuity_id, scene.time_continuity_id)
            has_baseline = all(pair) and pair in baselines
            for beat in scene.beats:
                for shot in beat.shots:
                    if not shot.lighting_override_selected or not shot.lighting_override_reason.strip():
                        shot.lighting_override_selected = False
                        shot.lighting_override_reason = ""
                        if has_baseline:
                            shot.lighting = DirectorPlanLighting()
        return normalized

    @staticmethod
    def _validate_director_shooting_plan_for_confirmation(value: DirectorShootingPlan) -> None:
        # A confirmed plan records the user's decision to proceed. Missing creative
        # details remain editable in the shot and storyboard stages.
        if not value.scenes:
            raise ValueError("Add at least one scene before confirming the shooting plan")
        baselines = {(item.place_continuity_id, item.time_continuity_id): item
                     for item in value.lighting_baselines}
        for scene in value.scenes:
            place_id = scene.place_continuity_id
            time_id = scene.time_continuity_id
            if bool(place_id) != bool(time_id):
                raise ValueError(f"Scene {scene.scene_id} needs both place and time continuity IDs")
            if not place_id:
                continue
            baseline = baselines.get((place_id, time_id))
            if baseline is None:
                raise ValueError(f"Scene {scene.scene_id} has no reviewed place/time lighting baseline")
            if not baseline.lighting.key_source.strip() or not baseline.lighting.color_tone.strip():
                raise ValueError(f"Scene {scene.scene_id} lighting baseline needs key source and color tone")

    def save_director_shooting_plan_draft(
        self,
        script_id: str,
        expected_source_revision: int,
        expected_draft_revision: int,
        plan: Any,
        *,
        allow_stale_lineage: bool = False,
    ) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            if expected_source_revision != script.source_revision and not allow_stale_lineage:
                raise ValueError("Script source revision changed; reload the shooting plan")
            if expected_draft_revision != script.director_shooting_plan_draft_revision:
                raise ValueError("Shooting-plan draft revision changed; reload before saving")
            validated = self._validate_director_shooting_plan_structure(script, plan) if allow_stale_lineage else self._validate_director_shooting_plan(script, plan)
            validated = self.normalize_director_shooting_plan_lighting(validated)
            script.director_shooting_plan_draft = validated.model_copy(deep=True)
            script.director_shooting_plan_draft_revision += 1
            script.director_shooting_plan_draft_updated_at = time.time()
            script.updated_at = script.director_shooting_plan_draft_updated_at
            self._save_data()
            return script

    def apply_director_shooting_plan(
        self,
        script_id: str,
        plan: Any,
        expected_current_revision: int,
        expected_draft_revision: int,
        *,
        user_title: str = "",
        summary: str = "",
        allow_stale_lineage: bool = False,
    ) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            current_revision = script.director_shooting_plan_revisions[-1].revision if script.director_shooting_plan_revisions else 0
            if expected_current_revision != current_revision:
                raise ValueError("Confirmed shooting-plan revision changed; reload before confirming")
            if expected_draft_revision != script.director_shooting_plan_draft_revision:
                raise ValueError("Shooting-plan draft revision changed; save or reload before confirming")
            if not script.director_shooting_plan_draft:
                raise ValueError("Save the shooting-plan draft before confirming")
            validated = self._validate_director_shooting_plan_structure(script, plan) if allow_stale_lineage else self._validate_director_shooting_plan(script, plan)
            validated = self.normalize_director_shooting_plan_lighting(validated)
            self._validate_director_shooting_plan_for_confirmation(validated)
            normalized_draft = self.normalize_director_shooting_plan_lighting(script.director_shooting_plan_draft)
            if self._shooting_plan_content(normalized_draft) != self._shooting_plan_content(validated):
                raise ValueError("Shooting plan has unsaved edits; save it before confirming")
            content = self._shooting_plan_content(validated)
            content_hash = hashlib.sha256(json.dumps(
                content, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
            if script.director_shooting_plan_revisions and script.director_shooting_plan_revisions[-1].content_hash == content_hash:
                return script
            revision = current_revision + 1
            confirmed = DirectorShootingPlanRevision(
                revision=revision,
                content_hash=content_hash,
                plan=validated.model_copy(deep=True),
                asset_identities=self._shooting_plan_asset_identities(script, validated),
                user_title=user_title.strip()[:160],
                summary=summary.strip()[:1000],
                confirmed_at=time.time(),
            )
            script.director_shooting_plan_revisions.append(confirmed)
            script.director_shooting_plan_draft = validated.model_copy(deep=True)
            script.director_shooting_plan_draft_updated_at = confirmed.confirmed_at
            script.updated_at = confirmed.confirmed_at
            self._save_data()
            return script

    def restore_director_shooting_plan_revision(
        self,
        script_id: str,
        revision: int,
        expected_draft_revision: int,
    ) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            if expected_draft_revision != script.director_shooting_plan_draft_revision:
                raise ValueError("Shooting-plan draft revision changed; reload before restoring")
            snapshot = next(
                (item for item in script.director_shooting_plan_revisions if item.revision == revision),
                None,
            )
            if snapshot is None:
                raise ValueError("Shooting-plan revision not found")
            restored = self.normalize_director_shooting_plan_lighting(
                self._validate_director_shooting_plan_structure(script, snapshot.plan.model_copy(deep=True))
            )
            script.director_shooting_plan_draft = restored.model_copy(deep=True)
            script.director_shooting_plan_draft_revision += 1
            script.director_shooting_plan_draft_updated_at = time.time()
            script.updated_at = script.director_shooting_plan_draft_updated_at
            self._save_data()
            return script

    def project_episode_visual_context(self, script_id: str) -> EpisodeVisualContext:
        """Project the confirmed shooting plan into bounded asset-facing context."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        if not script.director_shooting_plan_revisions:
            raise ValueError("Confirm the shooting plan before syncing episode assets")
        revision = script.director_shooting_plan_revisions[-1]
        plan = revision.plan
        self._validate_director_shooting_plan_for_confirmation(plan)
        baselines = {(item.place_continuity_id, item.time_continuity_id): item
                     for item in plan.lighting_baselines}
        resolved_assets = self.resolve_project_assets(script)
        series = self.series_store.get(script.series_id) if script.series_id else None
        crowd_roster = {item.extra_id: item for item in (series.extra_roster if series else [])}
        def current_asset_id(asset_type: str, plan_asset_id: Optional[str]) -> Optional[str]:
            if not plan_asset_id:
                return None
            replacements = (script.episode_scene_asset_replacements if asset_type == "scene"
                            else script.episode_prop_asset_replacements)
            return replacements.get(plan_asset_id, plan_asset_id)
        character_ids_by_person: Dict[str, List[str]] = {}
        for character in resolved_assets["characters"]:
            character_ids_by_person.setdefault(character.base_character_id or character.id, []).append(character.id)
            character_ids_by_person.setdefault(character.id, [character.id])
        profile = self.effective_director_profile(script)
        person_labels: Dict[str, str] = {}
        for archived in script.director_profile_revisions:
            if archived.profile.story_map:
                person_labels.update({item.person_id: item.display_name
                                      for item in archived.profile.story_map.people})
        if profile and profile.story_map:
            person_labels.update({item.person_id: item.display_name
                                  for item in profile.story_map.people})
        if profile and profile.story_map:
            for person in profile.story_map.people:
                ids = [item for item in person.variant_character_ids
                       if any(character.id == item for character in resolved_assets["characters"])]
                if ids:
                    character_ids_by_person[person.person_id] = ids
        def matching_character_assets(person_id: str, era_variant_id: Optional[str] = None) -> List[str]:
            candidates = character_ids_by_person.get(person_id, [])
            # era_variant_id also carries semantic era labels in older plans.
            # Only treat it as an asset selection when it resolves to a
            # character asset belonging to this person.
            if era_variant_id in candidates:
                return [era_variant_id]
            explicit_id = script.episode_person_asset_bindings.get(person_id)
            if explicit_id:
                return [explicit_id] if any(item.id == explicit_id for item in resolved_assets["characters"]) else []
            return candidates if len(candidates) == 1 else []
        scenes: List[EpisodeVisualSceneContext] = []
        characters: Dict[tuple, EpisodeVisualCharacterContext] = {}
        props: Dict[tuple, EpisodeVisualPropContext] = {}
        shots: List[EpisodeVisualShotContext] = []
        for scene in plan.scenes:
            scene_requirement_asset = script.episode_plan_scene_asset_bindings.get(f"scene:{scene.scene_id}")
            scene_bindings = [
                shot.scene_binding for beat in scene.beats for shot in beat.shots
                if shot.scene_binding is not None
            ]
            binding = scene_bindings[0] if scene_bindings else None
            if isinstance(binding, dict):
                binding = DirectorPlanSceneBinding.model_validate(binding)
            scenes.append(EpisodeVisualSceneContext(
                scene_id=scene.scene_id,
                scene_asset_id=(current_asset_id("scene", scene.scene_asset_id)
                                if scene.scene_asset_id else scene_requirement_asset),
                plan_scene_asset_id=scene.scene_asset_id,
                scene_ref=scene.scene_ref,
                source_chunk_refs=scene.source_chunk_refs,
                location=scene.location,
                time_anchor=scene.time_anchor,
                continuity_in=scene.continuity_in,
                continuity_out=scene.continuity_out,
                place_continuity_id=scene.place_continuity_id,
                time_continuity_id=scene.time_continuity_id,
                interior_exterior=binding.interior_exterior if binding else None,
                time_of_day=binding.time_of_day if binding else None,
                season=binding.season if binding else None,
                weather=binding.weather if binding else None,
                atmosphere=scene.environment_atmosphere,
                prop_ids=[current_asset_id("prop", item) for item in scene.prop_ids],
            ))
            for beat in scene.beats:
                for shot in beat.shots:
                    baseline = baselines.get((scene.place_continuity_id, scene.time_continuity_id))
                    lighting = shot.lighting.model_dump()
                    if baseline:
                        inherited = baseline.lighting.model_dump()
                        inherited["shadow_direction"] = baseline.shadow_direction
                        for field, value in lighting.items():
                            if value and shot.lighting_override_selected and shot.lighting_override_reason.strip():
                                inherited[field] = value
                        lighting = inherited
                    override_reason = (
                        shot.lighting_override_reason
                        if shot.lighting_override_selected and shot.lighting_override_reason.strip()
                        else ""
                    )
                    cast_items = [DirectorPlanCastBinding.model_validate(item) if isinstance(item, dict) else item for item in shot.cast_bindings]
                    prop_items = [DirectorPlanPropBinding.model_validate(item) if isinstance(item, dict) else item for item in shot.prop_bindings]
                    known_people = {cast.person_id for cast in cast_items}
                    known_people.update(script.episode_person_asset_bindings)
                    cast_character_ids: Dict[str, List[str]] = {}
                    for cast in cast_items:
                        candidates = character_ids_by_person.get(cast.person_id, [])
                        selected_in_shot = list(dict.fromkeys(
                            item for item in shot.character_ids if item in candidates
                        ))
                        if cast.era_variant_id in candidates:
                            selected = [cast.era_variant_id]
                        elif len(selected_in_shot) == 1:
                            selected = selected_in_shot
                        elif selected_in_shot:
                            selected = []  # Ambiguous plan: do not mix looks.
                        else:
                            selected = matching_character_assets(cast.person_id, cast.era_variant_id)
                        cast_character_ids[cast.person_id] = selected
                    legacy_char_ids = [asset_id for item in shot.character_ids
                                       if not any(item == cast.person_id or item in character_ids_by_person.get(cast.person_id, [])
                                                  for cast in cast_items)
                                       for asset_id in (matching_character_assets(item)
                                                        if item in known_people else [item])]
                    shot_char_ids = list(dict.fromkeys(
                        legacy_char_ids + [asset_id for cast in cast_items
                                              for asset_id in cast_character_ids[cast.person_id]]))
                    shot_prop_ids = list(dict.fromkeys(
                        current_asset_id("prop", item) for item in
                        shot.prop_ids + [b.prop_id for b in prop_items]))
                    shot_scene_binding = shot.scene_binding
                    if isinstance(shot_scene_binding, dict):
                        shot_scene_binding = DirectorPlanSceneBinding.model_validate(shot_scene_binding)
                    crowd_instances = []
                    for crowd in shot.crowd_instances:
                        key = crowd.extra_id or crowd.template_id
                        entry = crowd_roster.get(key)
                        if entry is None:
                            raise ValueError(f"Shooting plan references missing crowd asset {key}")
                        expected = "fixed_extra" if crowd.extra_id else "extra_template"
                        if entry.kind != expected:
                            raise ValueError(f"Shooting plan crowd kind does not match {key}")
                        crowd_instances.append(crowd.model_copy(update={
                            "asset_revision": crowd.asset_revision or entry.asset_revision,
                        }, deep=True))
                    shots.append(EpisodeVisualShotContext(
                        scene_id=scene.scene_id, beat_id=beat.beat_id, shot_id=shot.shot_id,
                        source_chunk_refs=list(dict.fromkeys(
                            beat.source_chunk_refs or scene.source_chunk_refs
                        )),
                        scene_asset_id=(current_asset_id("scene", shot_scene_binding.scene_asset_id)
                            if shot_scene_binding and shot_scene_binding.scene_asset_id else
                            script.episode_plan_scene_asset_bindings.get(f"shot:{shot.shot_id}") or
                            (current_asset_id("scene", scene.scene_asset_id)
                             if scene.scene_asset_id else scene_requirement_asset)),
                        plan_scene_asset_id=(shot_scene_binding.scene_asset_id if shot_scene_binding
                            and shot_scene_binding.scene_asset_id else scene.scene_asset_id),
                        character_ids=shot_char_ids,
                        person_ids=list(dict.fromkeys(cast.person_id for cast in cast_items)),
                        prop_ids=shot_prop_ids,
                        crowd_instances=crowd_instances,
                        visual_intent=shot.visual_intent, director_effect=shot.director_effect,
                        information_design=shot.information_design,
                        performance_action=shot.performance_action, action_physics=shot.action_physics,
                        shot_size=shot.shot_size, camera_angle=shot.camera_angle,
                        composition=shot.composition, camera_movement=shot.camera_movement,
                        duration_seconds=shot.duration_seconds,
                        dialogue=[line.model_dump() for line in shot.dialogue],
                        ambient_sound=shot.ambient_sound,
                        lighting=lighting,
                        place_continuity_id=scene.place_continuity_id,
                        time_continuity_id=scene.time_continuity_id,
                        lighting_override_reason=override_reason,
                    ))
                    for cast in cast_items:
                        key = (cast.person_id, scene.scene_id, cast.era_variant_id, cast.scene_look_id,
                               json.dumps(cast.continuity_state, sort_keys=True, ensure_ascii=False))
                        item = characters.setdefault(key, EpisodeVisualCharacterContext(
                            person_id=cast.person_id,
                            person_label=person_labels.get(cast.person_id),
                            character_asset_ids=cast_character_ids[cast.person_id],
                            era_variant_id=cast.era_variant_id,
                            scene_look_id=cast.scene_look_id, continuity_state=cast.continuity_state,
                            scene_ids=[scene.scene_id],
                        ))
                        item.shot_ids = list(dict.fromkeys(item.shot_ids + [shot.shot_id]))
                    for person_id in shot.character_ids:
                        if any(person_id == cast.person_id or
                               person_id in character_ids_by_person.get(cast.person_id, [])
                               for cast in cast_items):
                            continue
                        item = characters.setdefault((person_id, scene.scene_id, None, None, ""),
                            EpisodeVisualCharacterContext(person_id=person_id,
                                person_label=person_labels.get(person_id),
                                character_asset_ids=matching_character_assets(person_id),
                                scene_ids=[scene.scene_id]))
                        item.shot_ids = list(dict.fromkeys(item.shot_ids + [shot.shot_id]))
                    for prop in prop_items:
                        item = props.setdefault((prop.prop_id, scene.scene_id, prop.state),
                            EpisodeVisualPropContext(prop_id=current_asset_id("prop", prop.prop_id),
                                plan_prop_id=prop.prop_id, state=prop.state, scene_ids=[scene.scene_id]))
                        item.shot_ids = list(dict.fromkeys(item.shot_ids + [shot.shot_id]))
                    for prop_id in shot.prop_ids:
                        if any(prop.prop_id == prop_id for prop in prop_items):
                            continue
                        item = props.setdefault((prop_id, scene.scene_id, "present"),
                            EpisodeVisualPropContext(prop_id=current_asset_id("prop", prop_id),
                                plan_prop_id=prop_id, scene_ids=[scene.scene_id]))
                        item.shot_ids = list(dict.fromkeys(item.shot_ids + [shot.shot_id]))
            for prop_id in scene.prop_ids:
                props.setdefault((prop_id, scene.scene_id, "present"),
                    EpisodeVisualPropContext(prop_id=current_asset_id("prop", prop_id),
                        plan_prop_id=prop_id, scene_ids=[scene.scene_id]))
        return EpisodeVisualContext(
            source_revision=plan.source_revision,
            source_revision_id=plan.source_revision_id,
            director_profile_revision=plan.director_profile_revision,
            shooting_plan_revision=revision.revision,
            shooting_plan_hash=revision.content_hash,
            context_status="complete" if not plan.unresolved_questions else "partial",
            lighting_baselines=[item.model_copy(deep=True) for item in plan.lighting_baselines],
            scenes=scenes, characters=list(characters.values()), props=list(props.values()), shots=shots,
        )

    def bind_episode_person_asset(self, script_id: str, person_id: str,
                                  asset_id: Optional[str], expected_plan_revision: int) -> Dict[str, Any]:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            revisions = script.director_shooting_plan_revisions
            if not revisions or revisions[-1].revision != expected_plan_revision:
                raise ValueError("Shooting plan revision changed; reload before binding")
            plan_people = {cast.person_id for scene in revisions[-1].plan.scenes
                           for beat in scene.beats for shot in beat.shots
                           for cast in shot.cast_bindings}
            plan_people.update(item for scene in revisions[-1].plan.scenes
                               for beat in scene.beats for shot in beat.shots
                               for item in shot.character_ids)
            if person_id not in plan_people:
                raise ValueError("Person is not in the confirmed shooting plan")
            if asset_id and asset_id not in {item.id for item in self.resolve_episode_assets(script)["characters"]}:
                raise ValueError("Character asset is not available in this episode")
            if asset_id:
                script.episode_person_asset_bindings[person_id] = asset_id
                script.retired_plan_asset_ids["character"] = [item for item in
                    script.retired_plan_asset_ids.get("character", []) if item != person_id]
            else:
                script.episode_person_asset_bindings.pop(person_id, None)
            return self.sync_episode_assets_from_shooting_plan(script_id)

    def bind_episode_plan_asset(self, script_id: str, asset_type: str, plan_asset_ids: List[str] | str,
                                asset_id: str, expected_plan_revision: int) -> Dict[str, Any]:
        if asset_type not in {"scene", "prop"}:
            raise ValueError("Invalid asset type")
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            revisions = script.director_shooting_plan_revisions
            if not revisions or revisions[-1].revision != expected_plan_revision:
                raise ValueError("Shooting plan revision changed; reload before binding")
            source_ids = set()
            for scene in revisions[-1].plan.scenes:
                if asset_type == "scene":
                    source_ids.add(scene.scene_asset_id)
                    source_ids.update(shot.scene_binding.scene_asset_id for beat in scene.beats
                                      for shot in beat.shots if shot.scene_binding)
                else:
                    source_ids.update(scene.prop_ids)
                    for beat in scene.beats:
                        for shot in beat.shots:
                            source_ids.update(shot.prop_ids)
                            source_ids.update(item.prop_id for item in shot.prop_bindings)
            requested_ids = [plan_asset_ids] if isinstance(plan_asset_ids, str) else list(dict.fromkeys(plan_asset_ids))
            if not requested_ids or any(not item or item not in source_ids for item in requested_ids):
                raise ValueError("Asset ID is not in the confirmed shooting plan")
            collection = "scenes" if asset_type == "scene" else "props"
            if asset_id not in {item.id for item in self.resolve_episode_assets(script)[collection]}:
                raise ValueError("Asset is not available in this episode")
            replacements = (script.episode_scene_asset_replacements if asset_type == "scene"
                            else script.episode_prop_asset_replacements)
            for plan_asset_id in requested_ids:
                replacements[plan_asset_id] = asset_id
            script.retired_plan_asset_ids[asset_type] = [item for item in
                script.retired_plan_asset_ids.get(asset_type, []) if item not in requested_ids]
            return self.sync_episode_assets_from_shooting_plan(script_id)

    def bind_episode_plan_scene(self, script_id: str, scene_id: str, shot_id: Optional[str],
                                asset_id: str, expected_plan_revision: int) -> Dict[str, Any]:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            revisions = script.director_shooting_plan_revisions
            if not revisions or revisions[-1].revision != expected_plan_revision:
                raise ValueError("Shooting-plan revision changed; reload before binding")
            scene = next((item for item in revisions[-1].plan.scenes if item.scene_id == scene_id), None)
            if scene is None or (shot_id and not any(
                shot.shot_id == shot_id for beat in scene.beats for shot in beat.shots
            )):
                raise ValueError("Scene or shot is not in the confirmed shooting plan")
            if scene.scene_asset_id or (shot_id and any(
                shot.shot_id == shot_id and shot.scene_binding and shot.scene_binding.scene_asset_id
                for beat in scene.beats for shot in beat.shots
            )):
                raise ValueError("Scene requirement already has a plan asset ID")
            if asset_id not in {item.id for item in self.resolve_episode_assets(script)["scenes"]}:
                raise ValueError("Scene asset is not available in this episode")
            script.episode_plan_scene_asset_bindings[
                f"shot:{shot_id}" if shot_id else f"scene:{scene_id}"
            ] = asset_id
            return self.sync_episode_assets_from_shooting_plan(script_id)

    def _import_confirmed_plan_library_references(self, script: Script, plan: DirectorShootingPlan) -> None:
        """Materialize exact, owned library references during an explicit plan sync.

        Keep IDs so confirmed plans, shot references and variant selections stay
        intact. Reading or rendering a shot never imports library candidates.
        """
        if not script.owner_profile_id or not getattr(self, "library_store", None):
            return
        referenced = {"character": set(script.episode_person_asset_bindings.values()),
                      "scene": set(script.episode_plan_scene_asset_bindings.values())
                               | set(script.episode_scene_asset_replacements.values()),
                      "prop": set(script.episode_prop_asset_replacements.values())}
        for scene in plan.scenes:
            referenced["scene"].add(scene.scene_asset_id)
            referenced["prop"].update(scene.prop_ids)
            for beat in scene.beats:
                for shot in beat.shots:
                    referenced["character"].update(shot.character_ids)
                    referenced["character"].update(cast.era_variant_id for cast in shot.cast_bindings)
                    referenced["prop"].update(shot.prop_ids)
                    referenced["prop"].update(binding.prop_id for binding in shot.prop_bindings)
                    if shot.scene_binding:
                        referenced["scene"].add(shot.scene_binding.scene_asset_id)
        resolved = self.resolve_project_assets(script)
        for asset_type, collection in (("character", "characters"), ("scene", "scenes"), ("prop", "props")):
            available = {asset.id for asset in resolved[collection]}
            retired = set(script.retired_plan_asset_ids.get(asset_type, []))
            for asset in self._library_list_for_type(asset_type, script.owner_profile_id):
                if asset.id in referenced[asset_type] and asset.id not in available | retired:
                    imported = asset.model_copy(deep=True)
                    imported.owner_user_id = script.owner_user_id
                    imported.owner_profile_id = script.owner_profile_id
                    getattr(script, collection).append(imported)

    def sync_episode_assets_from_shooting_plan(self, script_id: str) -> Dict[str, Any]:
        """Persist the context and return a non-destructive, reviewable diff."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            previous_context = script.episode_visual_context
            if not script.director_shooting_plan_revisions:
                raise ValueError("Confirm the shooting plan before syncing episode assets")
            plan = script.director_shooting_plan_revisions[-1].plan
            self._validate_director_shooting_plan_for_confirmation(plan)
            self._import_confirmed_plan_library_references(script, plan)
            scene_sources: set[str] = set()
            prop_sources: set[str] = set()
            for scene in plan.scenes:
                if scene.scene_asset_id:
                    scene_sources.add(scene.scene_asset_id)
                for prop_id in scene.prop_ids:
                    prop_sources.add(prop_id)
                for beat in scene.beats:
                    for shot in beat.shots:
                        if shot.scene_binding and shot.scene_binding.scene_asset_id:
                            scene_sources.add(shot.scene_binding.scene_asset_id)
                        for prop_id in shot.prop_ids:
                            prop_sources.add(prop_id)
                        for binding in shot.prop_bindings:
                            prop_sources.add(binding.prop_id)
            resolved = self.resolve_project_assets(script)
            valid_requirement_keys = {
                f"scene:{scene.scene_id}" for scene in plan.scenes if not scene.scene_asset_id
            } | {
                f"shot:{shot.shot_id}" for scene in plan.scenes if not scene.scene_asset_id
                for beat in scene.beats for shot in beat.shots
                if not (shot.scene_binding and shot.scene_binding.scene_asset_id)
            }
            available_scene_ids = {item.id for item in resolved["scenes"]}
            script.episode_plan_scene_asset_bindings = {
                key: asset_id for key, asset_id in script.episode_plan_scene_asset_bindings.items()
                if key in valid_requirement_keys and asset_id in available_scene_ids
            }
            for asset_type, sources, replacements, collection in (
                ("scene", scene_sources, script.episode_scene_asset_replacements, "scenes"),
                ("prop", prop_sources, script.episode_prop_asset_replacements, "props"),
            ):
                available_ids = {item.id for item in resolved[collection]}
                for source_id in sources:
                    if source_id in script.retired_plan_asset_ids.get(asset_type, []):
                        replacements.pop(source_id, None)
                        continue
                    if replacements.get(source_id) in available_ids:
                        continue
                    if source_id in available_ids:
                        replacements.pop(source_id, None)
                        continue
                    replacements.pop(source_id, None)
            context = self.project_episode_visual_context(script_id)
            unresolved_people = {item.person_id: item for item in context.characters
                                 if not item.character_asset_ids}
            if unresolved_people:
                resolved_characters = self.resolve_project_assets(script)["characters"]
                available_ids = {item.id for item in resolved_characters}
                profile = self.effective_director_profile(script)
                profile_people = {item.person_id: item for item in profile.story_map.people} \
                    if profile and profile.story_map else {}
                for person_id in unresolved_people:
                    if person_id in script.retired_plan_asset_ids.get("character", []):
                        continue
                    candidates = {item.id for item in resolved_characters
                                  if item.id == person_id or item.base_character_id == person_id}
                    profile_person = profile_people.get(person_id)
                    if profile_person:
                        candidates.update(set(profile_person.variant_character_ids) & available_ids)
                    if candidates:
                        if script.episode_person_asset_bindings.get(person_id) not in available_ids:
                            script.episode_person_asset_bindings.pop(person_id, None)
                        continue
                    script.episode_person_asset_bindings.pop(person_id, None)
                context = self.project_episode_visual_context(script_id)
            previous = {(b.asset_type, b.asset_id): b for b in script.episode_asset_bindings}
            desired: List[EpisodeAssetBinding] = []
            unbound_scenes = []
            scene_bindings: Dict[str, EpisodeAssetBinding] = {}
            def add_scene_binding(asset_id: str, scene_id: str,
                                  shot_id: Optional[str] = None) -> None:
                item = scene_bindings.get(asset_id)
                if item is None:
                    item = EpisodeAssetBinding(
                        asset_type="scene", asset_id=asset_id,
                        source_plan_revision=context.shooting_plan_revision,
                        source_plan_hash=context.shooting_plan_hash,
                        context_status=context.context_status,
                    )
                    scene_bindings[asset_id] = item
                    desired.append(item)
                if scene_id not in item.scene_ids:
                    item.scene_ids.append(scene_id)
                if shot_id and shot_id not in item.shot_ids:
                    item.shot_ids.append(shot_id)

            for scene in context.scenes:
                scene_shots = [shot for shot in context.shots if shot.scene_id == scene.scene_id]
                if scene.scene_asset_id:
                    add_scene_binding(scene.scene_asset_id, scene.scene_id)
                if not scene.scene_asset_id and not scene_shots:
                    unbound_scenes.append({"asset_type": "scene", "scene_id": scene.scene_id,
                                           "reason": "scene_asset_unbound"})
                for shot in scene_shots:
                    if shot.scene_asset_id:
                        add_scene_binding(shot.scene_asset_id, scene.scene_id, shot.shot_id)
                    else:
                        unbound_scenes.append({"asset_type": "scene", "scene_id": scene.scene_id,
                                               "shot_id": shot.shot_id, "reason": "scene_asset_unbound"})
            for asset_type, items, id_field in (("character", context.characters, "person_id"),
                                                ("prop", context.props, "prop_id")):
                grouped: Dict[str, EpisodeAssetBinding] = {}
                for entry in items:
                    asset_ids = entry.character_asset_ids if asset_type == "character" else [getattr(entry, id_field)]
                    for asset_id in asset_ids:
                        binding = grouped.setdefault(asset_id, EpisodeAssetBinding(
                            asset_type=asset_type, asset_id=asset_id,
                            source_plan_revision=context.shooting_plan_revision,
                            source_plan_hash=context.shooting_plan_hash, context_status=context.context_status))
                        binding.scene_ids = list(dict.fromkeys(binding.scene_ids + entry.scene_ids))
                        binding.shot_ids = list(dict.fromkeys(binding.shot_ids + entry.shot_ids))
                desired.extend(grouped.values())
            new_bindings, reusable, changed = [], [], []
            for item in desired:
                old = previous.get((item.asset_type, item.asset_id))
                if old is None:
                    new_bindings.append(item)
                elif (old.scene_ids == item.scene_ids and old.shot_ids == item.shot_ids
                      and previous_context is not None
                      and self._asset_context_signature(previous_context, old) == self._asset_context_signature(context, item)):
                    item.selected_variant_id = old.selected_variant_id
                    item.status = old.status
                    reusable.append(item)
                else:
                    item.selected_variant_id = old.selected_variant_id
                    item.status = "stale" if old.status == "accepted" else "suggested"
                    changed.append(item)
            desired_keys = {(b.asset_type, b.asset_id) for b in desired}
            stale = [b.model_copy(update={"status": "stale"}) for key, b in previous.items() if key not in desired_keys]
            resolved = self.resolve_project_assets(script)
            available = {
                "character": {item.id for item in resolved["characters"]},
                "scene": {item.id for item in resolved["scenes"]},
                "prop": {item.id for item in resolved["props"]},
            }
            unresolved = [item.model_dump() for item in desired if item.asset_id not in available[item.asset_type]]
            unresolved.extend(unbound_scenes)
            unresolved.extend({"asset_type": "character", "person_id": item.person_id,
                               "scene_ids": item.scene_ids, "reason": "era_variant_unresolved"}
                              for item in context.characters if not item.character_asset_ids)
            script.episode_visual_context = context
            script.episode_asset_bindings = desired + stale
            script.updated_at = time.time()
            self._save_data()
            return {"project_id": script.id, "context": context.model_dump(),
                    "bindings": [x.model_dump() for x in script.episode_asset_bindings],
                    "new_bindings": [x.model_dump() for x in new_bindings],
                    "reusable_bindings": [x.model_dump() for x in reusable],
                    "changed_bindings": [x.model_dump() for x in changed],
                    "stale_bindings": [x.model_dump() for x in stale],
                    "unresolved_bindings": unresolved}

    @staticmethod
    def _asset_context_signature(context: EpisodeVisualContext, binding: EpisodeAssetBinding) -> str:
        scene_ids = set(binding.scene_ids)
        shot_ids = set(binding.shot_ids)
        scenes = [item.model_dump(exclude={"scene_id"}) for item in context.scenes if item.scene_id in scene_ids]
        if binding.asset_type == "character":
            details = [item.model_dump(exclude={"scene_ids", "shot_ids"}) for item in context.characters
                       if binding.asset_id in item.character_asset_ids and scene_ids.intersection(item.scene_ids)]
        elif binding.asset_type == "prop":
            details = [item.model_dump(exclude={"scene_ids", "shot_ids"}) for item in context.props
                       if item.prop_id == binding.asset_id and scene_ids.intersection(item.scene_ids)]
        else:
            details = []
        shots = [item.model_dump(exclude={"beat_id", "shot_id"}) for item in context.shots
                 if item.shot_id in shot_ids]
        return json.dumps({"scenes": scenes, "details": details, "shots": shots},
                          sort_keys=True, ensure_ascii=False)

    def get_episode_visual_context(self, script_id: str) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        return {"context": script.episode_visual_context.model_dump() if script.episode_visual_context else None,
                "bindings": [b.model_dump() for b in script.episode_asset_bindings]}

    def resolve_storyboard_asset_selection(self, script_id: str, frame_id: str) -> Dict[str, Any]:
        """Resolve asset lineage for one storyboard frame without changing it."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        bindings = {(item.asset_type, item.asset_id): item for item in script.episode_asset_bindings
                    if item.status != "stale"}
        resolved = self.resolve_project_assets(script)
        by_type = {
            "character": {item.id: item for item in resolved["characters"]},
            "scene": {item.id: item for item in resolved["scenes"]},
            "prop": {item.id: item for item in resolved["props"]},
        }
        result = []
        ids = [("scene", frame.scene_id)] + [("character", item) for item in frame.character_ids] + [("prop", item) for item in frame.prop_ids]
        if frame.reference_package.confirmed:
            ids.extend((item.asset_type, item.asset_id)
                       for item in frame.reference_package.asset_revision_pins)
        ids = list(dict.fromkeys((asset_type, asset_id) for asset_type, asset_id in ids if asset_id))
        for asset_type, asset_id in ids:
            pinned = [item for item in frame.reference_package.asset_revision_pins
                      if item.asset_type == asset_type and item.asset_id == asset_id]
            if frame.reference_package.confirmed and pinned:
                result.extend({
                    "asset_type": asset_type, "asset_id": asset_id,
                    "revision": item.revision, "variant_id": item.variant_id,
                    "media_id": item.media_id, "storage_key": item.storage_key,
                    "source_scope": item.source_scope,
                    "source": "pinned_asset_revision",
                    "confirmation_status": item.confirmation_status,
                } for item in pinned)
                continue
            binding = bindings.get((asset_type, asset_id))
            asset = by_type[asset_type].get(asset_id)
            selected_use = next((use for use in script.episode_character_uses
                                 if asset_type == "character" and use.selected_asset_id == asset_id
                                 and frame.character_use_ids.get(use.project_character_id) == use.use_id), None)
            selected_for_shot = frame.workbench_reference_variant_ids.get(asset_id, [])
            if selected_use:
                variants = {item.id: item for item in self._asset_image_variants(asset, asset_type)} if asset else {}
                variant = variants.get(selected_use.selected_variant_id)
                result.append({
                    "asset_type": asset_type, "asset_id": asset_id,
                    "revision": selected_use.selected_asset_revision,
                    "variant_id": selected_use.selected_variant_id,
                    "media_id": selected_use.selected_media_id,
                    "storage_key": image_variant_storage_key(variant) if variant else None,
                    "source_scope": selected_use.selected_source_scope,
                    "source": "episode_character_use",
                    "use_id": selected_use.use_id,
                    "missing": variant is None or variant.media_id != selected_use.selected_media_id,
                })
            elif asset is not None and selected_for_shot:
                variants = {item.id: item for item in self._asset_image_variants(asset, asset_type)}
                result.extend({
                    "asset_type": asset_type, "asset_id": asset_id,
                    "variant_id": variant_id,
                    "media_id": variants[variant_id].media_id if variant_id in variants else None,
                    "storage_key": image_variant_storage_key(variants[variant_id]) if variant_id in variants else None,
                    "source": "shot_variant_selection", "missing": variant_id not in variants,
                } for variant_id in selected_for_shot)
            elif binding and binding.selected_variant_id:
                source = "episode_scene_variant" if asset_type == "scene" else "episode_variant"
                result.append({"asset_type": asset_type, "asset_id": asset_id, "variant_id": binding.selected_variant_id, "source": source})
            elif asset is not None:
                unit = getattr(asset, "reference_sheet", None) if asset_type == "character" else getattr(asset, "image_asset", None)
                selected = (self._selected_asset_variant_id(asset, asset_type) if asset_type == "character"
                            else getattr(unit, "selected_image_id", None) if unit else None)
                selected = selected or getattr(asset, "cover_variant_id", None)
                result.append({"asset_type": asset_type, "asset_id": asset_id, "variant_id": selected,
                               "source": "episode_look_baseline" if asset_type != "scene" else "episode_scene_baseline"})
            else:
                result.append({"asset_type": asset_type, "asset_id": asset_id, "variant_id": None, "source": "global_base", "missing": True})
        return {"frame_id": frame_id, "scene_id": frame.scene_id, "shot_id": frame.shot_id,
                "context_status": script.episode_visual_context.context_status if script.episode_visual_context else "missing",
                "assets": result}

    def _pin_frame_assets(self, script: Script, frame: StoryboardFrame,
                          package: Optional[Any] = None) -> List[AssetRevisionPin]:
        package = package or frame.reference_package
        pins: List[AssetRevisionPin] = []
        refs = [("scene", frame.scene_id)]
        refs.extend(("character", item) for item in frame.character_ids)
        refs.extend(("prop", item) for item in frame.prop_ids)
        refs.extend(("scene", item.source_asset_id) for item in package.references
                    if item.kind == "scene" and item.source_asset_id)
        for asset_type, asset_id in dict.fromkeys(refs):
            if not asset_id:
                continue
            asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if asset is None:
                raise ValueError(f"Cannot pin missing {asset_type} asset {asset_id}")
            revision = commit_asset_revision(asset)
            if source == "script":
                container_id = script.id
                scope = "project"
            elif source == "series":
                container_id = script.series_id
                scope = "series"
            else:
                container_id = script.owner_profile_id
                scope = "global"
            variants = {item.id: item for item in self._asset_image_variants(asset, asset_type)}
            selected_ids = frame.workbench_reference_variant_ids.get(asset_id, [])
            selected_use = next((use for use in script.episode_character_uses
                                 if asset_type == "character" and use.selected_asset_id == asset_id
                                 and frame.character_use_ids.get(use.project_character_id) == use.use_id), None)
            if selected_use:
                if selected_ids and selected_ids != [selected_use.selected_variant_id]:
                    raise ValueError("Shot references conflict with the confirmed episode look")
                selected_ids = [selected_use.selected_variant_id]
            package_refs = [item for item in package.references
                            if asset_type == "scene" and item.kind == "scene"
                            and item.source_asset_id == asset_id]
            if package_refs:
                selected_ids = []
                for ref in package_refs:
                    variant_id = ref.source_variant_id
                    if not variant_id:
                        matches = [item.id for item in variants.values()
                                   if (ref.media_id and item.media_id == ref.media_id)
                                   or ref.url in (item.url, image_variant_storage_key(item))]
                        if len(matches) != 1:
                            raise ValueError(f"Cannot resolve referenced variant on scene {asset_id}")
                        variant_id = matches[0]
                    if (ref.media_id and variant_id in variants
                            and variants[variant_id].media_id != ref.media_id):
                        raise ValueError(f"Referenced media does not match variant {variant_id}")
                    variant = variants.get(variant_id)
                    if (variant and not ref.media_id and ref.url not in
                            (variant.url, image_variant_storage_key(variant))):
                        raise ValueError(f"Referenced URL does not match variant {variant_id}")
                    selected_ids.append(variant_id)
                selected_ids = list(dict.fromkeys(selected_ids))
            if not selected_ids:
                binding = next((item for item in script.episode_asset_bindings
                                if item.asset_type == asset_type and item.asset_id == asset_id
                                and item.status == "accepted"), None)
                selected_id = (binding.selected_variant_id if binding and binding.selected_variant_id
                               else self._selected_asset_variant_id(asset, asset_type))
                selected_ids = [selected_id] if selected_id else []
            for variant_id in selected_ids or [None]:
                variant = variants.get(variant_id) if variant_id else None
                if variant_id and variant is None:
                    raise ValueError(f"Cannot pin missing variant {variant_id} on {asset_type} {asset_id}")
                if selected_use and variant and variant.media_id != selected_use.selected_media_id:
                    raise ValueError("Confirmed episode look media has changed")
                pins.append(AssetRevisionPin(
                    asset_type=asset_type, asset_id=asset_id,
                    source_scope=("project" if selected_use.selected_source_scope == "episode" else selected_use.selected_source_scope)
                    if selected_use else scope,
                    source_container_id=selected_use.selected_source_container_id if selected_use else container_id,
                    revision=selected_use.selected_asset_revision if selected_use else revision.revision,
                    variant_id=variant_id, media_id=variant.media_id if variant else None,
                    storage_key=image_variant_storage_key(variant),
                    confirmation_status="user_confirmed" if selected_use else revision.confirmation_status,
                ))
        return pins

    def _build_consistency_manifest(
        self, script: Script, frame: StoryboardFrame, *, prompt: Optional[str] = None,
    ) -> StoryboardConsistencyManifest:
        """Build the single structured consistency layer consumed by a shot."""
        self._validate_crowd_instances(script, frame.crowd_instances)
        series = self.series_store.get(script.series_id) if script.series_id else None
        roster = {item.extra_id: item for item in series.extra_roster} if series else {}
        selected_extras = [roster[item.extra_id or item.template_id].model_copy(deep=True)
                           for item in frame.crowd_instances]
        package = frame.reference_package
        pins = (
            [item.model_copy(deep=True) for item in package.asset_revision_pins]
            if package.confirmed and package.asset_revision_pins
            else self._pin_frame_assets(script, frame, package)
        )
        visual_projection = frame.reference_visual_projection.model_copy(deep=True) if frame.reference_visual_projection else None
        visual_design = frame.shot_visual_design
        if isinstance(visual_design, dict):
            visual_design = ShotVisualDesignSnapshot.model_validate(visual_design)
        elif visual_design:
            visual_design = visual_design.model_copy(deep=True)
        fields = {
            key: getattr(frame, key)
            for key in (
                "shot_size", "camera_angle", "camera_movement", "composition",
                "lighting", "blocking", "duration", "shot_structure",
                "style_prompt_override", "lighting_override", "negative_prompt_override",
            )
            if getattr(frame, key, None) is not None
        }
        asset_dimensions: Dict[str, Dict[str, Any]] = {}
        self._shot_asset_visual_context(
            script, frame, self.resolve_project_assets(script), asset_dimensions,
        )
        prompt_hash = hashlib.sha256(prompt.encode("utf-8")).hexdigest() if prompt else None
        previous = frame.consistency_manifest
        return StoryboardConsistencyManifest(
            revision=(previous.revision + 1) if previous else 1,
            confirmed=package.confirmed,
            scene_id=frame.scene_id,
            character_ids=list(frame.character_ids),
            prop_ids=list(frame.prop_ids),
            asset_revision_pins=pins,
            asset_dimensions=asset_dimensions,
            crowd_instances=[item.model_copy(deep=True) for item in frame.crowd_instances],
            crowd_roster_snapshot=selected_extras,
            reference_package_revision=package.revision,
            reference_visual_projection=visual_projection,
            shot_visual_design=visual_design,
            structured_shot_fields=fields,
            prompt=prompt,
            prompt_hash=prompt_hash,
        )

    def _validate_crowd_instances(self, script: Script, instances: List[Any]) -> None:
        series = self.series_store.get(script.series_id) if script.series_id else None
        roster = {item.extra_id: item for item in series.extra_roster} if series else {}
        for item in instances:
            entry = roster.get(item.extra_id or item.template_id)
            if entry is None:
                raise ValueError("Crowd instance references a missing series extra")
            expected = "fixed_extra" if item.extra_id else "extra_template"
            if entry.kind != expected:
                raise ValueError("Crowd instance reference kind does not match series extra")
            if item.face_readable and entry.kind != "fixed_extra":
                raise ValueError("Readable extra face requires a fixed extra asset")
            available = set(entry.reference_variant_ids)
            if entry.reference_variant_id:
                available.add(entry.reference_variant_id)
            if item.variant_ids and not available:
                raise ValueError("Crowd instance references variants but the extra has no saved variants")
            missing = [variant_id for variant_id in item.variant_ids if variant_id not in available]
            if missing:
                raise ValueError("Crowd instance references a missing extra variant")

    @staticmethod
    def _episode_asset_context_prompt(script: Script, asset_type: str, asset_id: str) -> str:
        context = script.episode_visual_context
        if not context:
            return ""
        if asset_type == "character":
            matches = [item.model_dump(exclude_none=True) for item in context.characters
                       if asset_id in item.character_asset_ids]
        elif asset_type == "prop":
            matches = [item.model_dump(exclude_none=True) for item in context.props if item.prop_id == asset_id]
        else:
            scene_ids = {item.scene_id for item in context.scenes if item.scene_asset_id == asset_id}
            scene_ids.update(item.scene_id for item in context.shots if item.scene_asset_id == asset_id)
            matches = [item.model_dump(exclude_none=True) for item in context.scenes
                       if item.scene_id in scene_ids]
        if not matches:
            return ""
        # A generic asset generation has no scene selection. Mixing distinct looks
        # or prop states would produce contradictory instructions.
        if len(matches) > 1:
            return ""
        item = matches[0]
        if asset_type == "scene":
            fields = (
                ("location", "地点"), ("time_anchor", "剧情时段"),
                ("interior_exterior", "内外景"), ("season", "季节"),
                ("time_of_day", "时段"), ("weather", "天气"),
                ("atmosphere", "环境氛围"), ("continuity_in", "入场状态"),
                ("continuity_out", "出场状态"),
            )
            clauses = [f"{label}：{item[key].strip()}" for key, label in fields
                       if isinstance(item.get(key), str) and item[key].strip()]
            if not clauses:
                return ""
            return "本集场景设计约束（只读投影）：" + "；".join(clauses)
        return "本集拍摄计划视觉约束（仅用于本集资产变体，不改变全局底座）：" + json.dumps(item, ensure_ascii=False, separators=(",", ":"))[:4000]

    @staticmethod
    def _episode_shot_context_prompt(script: Script, frame: StoryboardFrame) -> str:
        """Return the exact confirmed shooting-plan intent for rich-frame refinement."""
        from .shot_context_projection import PROVENANCE, project_shot_context

        if isinstance(frame.director_shot_context, dict):
            payload = project_shot_context(frame.director_shot_context, frame.shot_id, "frame_snapshot")
        else:
            context = script.episode_visual_context
            if not context or not frame.shot_id:
                return ""
            shot = next((item for item in context.shots if item.shot_id == frame.shot_id), None)
            if not shot:
                return ""
            scene = next((item for item in context.scenes if item.scene_id == shot.scene_id), None)
            raw = {
                "scene": scene.model_dump(exclude_none=True) if scene else {},
                "shot": shot.model_dump(exclude_none=True),
                **{key: getattr(context, key, None) for key in PROVENANCE},
            }
            place_id = shot.place_continuity_id or (scene.place_continuity_id if scene else None)
            time_id = shot.time_continuity_id or (scene.time_continuity_id if scene else None)
            baseline = next((item for item in context.lighting_baselines
                             if item.place_continuity_id == place_id
                             and item.time_continuity_id == time_id), None)
            if baseline:
                raw["lighting_baseline"] = baseline.model_dump(exclude_none=True)
            payload = project_shot_context(raw, frame.shot_id, "episode_visual_context")
        if not payload:
            return ""
        return (
            "本分镜已确认拍摄计划镜头上下文（只适用于当前 frame；不要与其他镜头混用）："
            + payload
        )

    def save_director_profile_draft(
        self,
        script_id: str,
        source_revision: int,
        expected_draft_revision: int,
        draft: Dict[str, Any],
        draft_name: Optional[str] = None,
    ) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            if source_revision != script.source_revision:
                raise ValueError("Source revision changed; reload the Director draft")
            if expected_draft_revision != script.director_profile_draft_revision:
                raise ValueError("Director draft revision changed; reload before saving")

            normalized = normalize_director_profile_draft(draft)
            self._bind_director_story_map(
                script,
                self.director_source_assets(script),
                normalized,
            )
            self._validate_director_story_map(script, normalized.get("story_map"))
            clean = _director_profile_content(normalized)
            script.director_profile_draft = DirectorProfile(**clean)
            script.director_profile_draft_revision += 1
            script.director_profile_draft_source_revision = source_revision
            script.director_profile_draft_updated_at = time.time()
            if draft_name is not None:
                script.director_profile_draft_name = draft_name.strip() or None
            script.updated_at = script.director_profile_draft_updated_at
            self._save_data()
            return script

    def apply_director_profile(
        self,
        script_id: str,
        draft: Dict[str, Any],
        expected_current_revision: Optional[int] = None,
        expected_draft_revision: Optional[int] = None,
    ) -> Script:
        with self._save_lock:
            return self._apply_director_profile_locked(
                script_id,
                draft,
                expected_current_revision,
                expected_draft_revision,
            )

    def _apply_director_profile_locked(
        self,
        script_id: str,
        draft: Dict[str, Any],
        expected_current_revision: Optional[int],
        expected_draft_revision: Optional[int],
    ) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        current = self.effective_director_profile(script)
        current_revision = current.revision if current else 0
        if expected_current_revision is not None and expected_current_revision != current_revision:
            raise ValueError("Director profile revision changed; reload before confirming")
        if expected_draft_revision is not None:
            if expected_draft_revision != script.director_profile_draft_revision:
                raise ValueError("Director draft revision changed; save or reload before confirming")
            if script.director_profile_draft_source_revision != script.source_revision:
                raise ValueError("Source revision changed; reload the Director draft before confirming")

        normalized = normalize_director_profile_draft(draft)
        self._bind_director_story_map(
            script,
            self.director_source_assets(script),
            normalized,
        )
        self._validate_director_story_map(script, normalized.get("story_map"))
        self._validate_director_story_map_for_confirmation(normalized.get("story_map"))
        clean = _director_profile_content(normalized)
        if expected_draft_revision is not None:
            saved_draft = script.director_profile_draft
            saved_content = None
            if saved_draft is not None:
                # Entity extraction may finish after the draft was saved.
                # Compare both drafts with the same current server-owned
                # bindings so refreshed references are not treated as edits.
                saved_normalized = _director_profile_content(saved_draft)
                self._bind_director_story_map(
                    script, self.director_source_assets(script), saved_normalized,
                )
                saved_content = _director_profile_content(saved_normalized)
            if saved_content != clean:
                raise ValueError("Director draft has unsaved edits; save it before confirming")
        changed = current is None or _director_profile_content(current) != clean
        if changed:
            # Scene summaries now carry the daylight and lighting evidence used
            # by plans, so a confirmed change must invalidate their lineage.
            hash_payload = {
                key: value for key, value in clean.items()
                if not (key == "canon_state" and value in (None, {}, []))
            }
            content_hash = hashlib.sha256(json.dumps(
                hash_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
        else:
            # Preserve existing hashes when a saved draft is confirmed again
            # without changing content, including profiles from the old scheme.
            content_hash = current.content_hash
        revision = (current.revision + 1) if current and changed else (1 if current is None else current.revision)
        confirmed = DirectorProfile(
            **clean, revision=revision, content_hash=content_hash, confirmed_at=time.time()
        )
        if not script.art_direction:
            script.art_direction = ArtDirection(selected_style_id="director-profile", style_config={})
        script.art_direction.director_profile = confirmed
        style_at_confirmation = self.effective_art_direction(script)
        script.director_style_hash = _director_style_hash(
            style_at_confirmation.style_config if style_at_confirmation else {}
        )
        series_profile = self.effective_series_director_profile(script.series_id) if script.series_id else None
        script.director_series_revision = (series_profile.revision if series_profile else 0) if script.series_id else None
        # The confirmed profile is the authoritative source for the bounded
        # episode summary. Cross-episode handoffs are populated only by an
        # analysis that emits them; do not infer them from free-text fields.
        readable_summary = build_episode_readable_summary(confirmed)
        existing_handoff = script.episode_understanding
        same_lineage = bool(
            existing_handoff
            and existing_handoff.status == "confirmed"
            and existing_handoff.source_revision == script.source_revision
            and existing_handoff.series_director_revision == (series_profile.revision if series_profile else None)
            and existing_handoff.episode_director_revision == confirmed.revision
            and existing_handoff.episode_summary == readable_summary
            and bool(existing_handoff.source_refs)
            and bool(existing_handoff.incoming_handoff or existing_handoff.outgoing_handoff)
        )
        script.episode_understanding = EpisodeUnderstandingHandoff(
            status="confirmed" if same_lineage else "compatibility",
            episode_summary=readable_summary,
            incoming_handoff=(existing_handoff.incoming_handoff if same_lineage else {}),
            outgoing_handoff=(existing_handoff.outgoing_handoff if same_lineage else {}),
            source_refs=(existing_handoff.source_refs if same_lineage else []),
            source_revision=script.source_revision,
            series_director_revision=(series_profile.revision if series_profile else None),
            episode_director_revision=confirmed.revision,
            generated_at=confirmed.confirmed_at,
        )
        if changed:
            # Keep the active profile as the compatibility read model, while
            # preserving each confirmed decision as an append-only snapshot.
            script.director_profile_revisions.append(
                DirectorProfileRevision(
                    revision=confirmed.revision,
                    content_hash=confirmed.content_hash,
                    profile=confirmed.model_copy(deep=True),
                    confirmed_at=confirmed.confirmed_at,
                )
            )
        if changed:
            script.director_review_required = True
            for item in [*script.characters, *script.scenes, *script.props, *script.frames]:
                item.director_review_required = True
        script.director_profile_draft = confirmed.model_copy(deep=True)
        script.director_profile_draft_source_revision = script.source_revision
        script.updated_at = time.time()
        self._save_data()
        return script

    def apply_fact_ledger(
        self,
        script_id: str,
        source_revision: int,
        expected_revision: int,
        facts: List[ScriptFactLedgerEntry],
    ) -> Script:
        with self._save_lock:
            return self._apply_fact_ledger_locked(
                script_id, source_revision, expected_revision, facts
            )

    def _apply_fact_ledger_locked(
        self,
        script_id: str,
        source_revision: int,
        expected_revision: int,
        facts: List[ScriptFactLedgerEntry],
    ) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        if source_revision != script.source_revision:
            raise ValueError("Script source revision changed")
        if expected_revision != script.fact_ledger_revision:
            raise ValueError("Fact ledger revision changed")
        ids = [fact.fact_id for fact in facts]
        if len(ids) != len(set(ids)):
            raise ValueError("Fact IDs must be unique")
        source_id = self.source_revision_id(script, source_revision)
        normalized_facts = []
        for fact in facts:
            if fact.source_revision != source_revision:
                raise ValueError(f"Fact {fact.fact_id} has a stale source revision")
            if fact.source_revision_id not in (None, source_id):
                raise ValueError(f"Fact {fact.fact_id} has a stale source revision id")
            if fact.evidence_status == "confirmed" and not fact.source_ranges:
                raise ValueError(f"Confirmed fact {fact.fact_id} requires a source range")
            for span in fact.source_ranges:
                if span.start == span.end or span.end > len(script.original_text):
                    raise ValueError(f"Fact {fact.fact_id} has an invalid source range")
            normalized_facts.append(fact.model_copy(update={"source_revision_id": source_id}))
        if script.fact_ledger_revision and normalized_facts == script.fact_ledger:
            return script
        revision = script.fact_ledger_revision + 1
        snapshot = ScriptFactLedgerRevision(
            revision=revision,
            source_revision=source_revision,
            source_revision_id=source_id,
            facts=[fact.model_copy(deep=True) for fact in normalized_facts],
            confirmed_at=time.time(),
        )
        script.fact_ledger_revision = revision
        script.fact_ledger = [fact.model_copy(deep=True) for fact in normalized_facts]
        script.fact_ledger_revisions.append(snapshot)
        script.director_review_required = True
        script.updated_at = time.time()
        self._save_data()
        return script

    @staticmethod
    def source_revision_id(script: Script, revision: int) -> str:
        source = next((item for item in script.source_revisions if item.revision == revision), None)
        if source:
            return source.source_revision_id
        if revision == script.source_revision:
            return ScriptSourceRevision(
                revision=revision,
                content_hash=source_version(script.original_text),
                text=script.original_text,
                created_at=script.created_at,
            ).source_revision_id
        raise ValueError("Script source revision not found")

    def save_fact_ledger_draft(
        self,
        script_id: str,
        source_revision: int,
        expected_draft_revision: int,
        facts: List[ScriptFactLedgerEntry],
    ) -> Script:
        with self._save_lock:
            return self._save_fact_ledger_draft_locked(
                script_id, source_revision, expected_draft_revision, facts
            )

    def _save_fact_ledger_draft_locked(
        self,
        script_id: str,
        source_revision: int,
        expected_draft_revision: int,
        facts: List[ScriptFactLedgerEntry],
    ) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        if source_revision != script.source_revision:
            raise ValueError("Script source revision changed")
        if expected_draft_revision != script.fact_ledger_draft_revision:
            raise ValueError("Fact ledger draft revision changed")
        ids = [fact.fact_id for fact in facts]
        if len(ids) != len(set(ids)):
            raise ValueError("Fact IDs must be unique")
        source_id = self.source_revision_id(script, source_revision)
        normalized_facts = []
        for fact in facts:
            if fact.source_revision != source_revision:
                raise ValueError(f"Fact {fact.fact_id} has a stale source revision")
            if fact.source_revision_id not in (None, source_id):
                raise ValueError(f"Fact {fact.fact_id} has a stale source revision id")
            if any(span.end > len(script.original_text) for span in fact.source_ranges):
                raise ValueError(f"Fact {fact.fact_id} has an invalid source range")
            normalized_facts.append(fact.model_copy(update={"source_revision_id": source_id}))
        script.fact_ledger_draft_revision += 1
        script.fact_ledger_draft_source_revision = source_revision
        script.fact_ledger_draft = [fact.model_copy(deep=True) for fact in normalized_facts]
        script.fact_ledger_draft_updated_at = time.time()
        script.updated_at = time.time()
        self._save_data()
        return script

    def confirm_fact_ledger(
        self,
        script_id: str,
        expected_revision: int,
        expected_draft_revision: int,
    ) -> Script:
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            if expected_draft_revision != script.fact_ledger_draft_revision:
                raise ValueError("Fact ledger draft revision changed")
            if script.fact_ledger_draft_source_revision != script.source_revision:
                raise ValueError("Script source revision changed; refresh the fact ledger draft")
            return self.apply_fact_ledger(
                script_id,
                script.fact_ledger_draft_source_revision,
                expected_revision,
                script.fact_ledger_draft,
            )

    # === STORYBOARD DRAMATIZATION v2 ===

    def storyboard_analysis_context(self, script_id: str, *, include_plan: bool = True) -> Tuple[Script, Dict[str, Any], str]:
        """Return the stable project context used by storyboard analysis jobs."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        resolved = self.resolve_project_assets(script)
        entities_json = {
            "characters": [{
                "id": c.id,
                "name": c.name,
                "description": c.description,
                "persona": c.persona,
                "base_character_id": c.base_character_id,
                "person_id": c.base_character_id or c.id,
            } for c in resolved["characters"]],
            "scenes": [{"id": s.id, "name": s.name, "description": s.description} for s in resolved["scenes"]],
            "props": [{"id": p.id, "name": p.name, "description": p.description} for p in resolved["props"]],
        }
        entities_json["asset_library_context"] = self._storyboard_asset_library_context(resolved)
        if include_plan and script.director_shooting_plan_revisions:
            episode_context = self.project_episode_visual_context(script_id)
            entities_json["episode_visual_context"] = episode_context.model_dump()
        elif include_plan and script.episode_visual_context:
            entities_json["episode_visual_context"] = script.episode_visual_context.model_dump()
        series = self.get_series(script.series_id) if getattr(script, "series_id", None) else None
        prompt = self.get_effective_prompt("storyboard_extraction", script, series)
        return script, entities_json, prompt

    @classmethod
    def _storyboard_asset_library_context(cls, resolved: Dict[str, List[Any]]) -> List[Dict[str, Any]]:
        """Read-only, bounded design summaries and active variant identities."""
        def short(value: Any, limit: int = 180) -> str:
            return value.strip()[:limit] if isinstance(value, str) else ""

        result: List[Dict[str, Any]] = []
        for asset_type, collection in (("character", "characters"), ("scene", "scenes"), ("prop", "props")):
            for asset in resolved[collection]:
                design_owner = asset.character_design if asset_type == "character" else asset.asset_design
                revisions = design_owner.get("design_revisions") if isinstance(design_owner, dict) else None
                latest = revisions[-1] if isinstance(revisions, list) and revisions else None
                design = latest.get("design") if isinstance(latest, dict) else None
                selected_id = cls._selected_asset_variant_id(asset, asset_type)
                variants = {item.id: item for item in cls._asset_image_variants(asset, asset_type)}
                selected = variants.get(selected_id) if selected_id else None
                if not isinstance(design, dict) and not selected_id:
                    continue
                item: Dict[str, Any] = {"asset_type": asset_type, "asset_id": asset.id}
                if isinstance(design, dict):
                    item["design_revision"] = latest.get("revision")
                    if asset_type == "scene":
                        baseline = design.get("asset_baseline")
                        if isinstance(baseline, dict):
                            compact = {}
                            for key in ("scene_identity", "fixed_geometry", "fixed_landmarks",
                                        "materials", "environment", "lighting_baseline"):
                                value = baseline.get(key)
                                if isinstance(value, list):
                                    values = [short(part) for part in value[:4] if short(part)]
                                    if values:
                                        compact[key] = values
                                elif short(value):
                                    compact[key] = short(value)
                            if compact:
                                item["visual_baseline"] = compact
                    elif asset_type == "character":
                        compact = {}
                        for section, keys in (
                            ("identity", ("face", "eyes", "hair", "skin", "build", "recognition_marks")),
                            ("look", ("clothing", "palette", "weapon", "accessories")),
                        ):
                            source = design.get(section)
                            if not isinstance(source, dict):
                                continue
                            features = source.get("features")
                            if isinstance(features, dict):
                                feature_values = {key: short(features.get(key)) for key in keys if short(features.get(key))}
                                if feature_values:
                                    compact[section] = feature_values
                            elif short(source.get("visual_notes"), 350):
                                compact[section] = {"visual_notes": short(source["visual_notes"], 350)}
                        if compact:
                            item["visual_baseline"] = compact
                    else:
                        notes = design.get("visual_notes")
                        if isinstance(notes, str) and notes.strip():
                            item["visual_baseline"] = {"visual_notes": short(notes, 450)}
                if selected_id:
                    item["selected_variant"] = ({"variant_id": selected_id, "media_id": selected.media_id}
                                                if selected else {"variant_id": selected_id, "status": "missing"})
                result.append(item)
        return result

    def preview_storyboard_analysis(self, script_id: str, text: str,
                                    load_batches=None, save_batch=None,
                                    expected_lineage: Optional[ArtifactLineage] = None,
                                    model: Optional[str] = None,
                                    skill_snapshot=None) -> List[Dict[str, Any]]:
        """Generate a storyboard draft without mutating persisted frames."""
        script, entities_json, prompt = self.storyboard_analysis_context(
            script_id, include_plan=not (expected_lineage and expected_lineage.storyboard_mode == "script"),
        )
        selected_model = model if model is not None else self.get_effective_storyboard_model(script)
        source_range = self._source_range_for_text(script, text)
        confirmed_director_profile = self.effective_director_profile(script)
        director_profile = self.director_execution_context(
            script,
            source_range=source_range,
            director_profile=confirmed_director_profile,
        )
        lineage = self.generation_lineage(
            script, confirmed_director_profile, director_profile, source_range,
        )
        if expected_lineage:
            self.validate_storyboard_lineage(script_id, text, expected_lineage)
            lineage = expected_lineage
        if skill_snapshot:
            entities_json["selected_creative_methods"] = skill_snapshot
        if lineage.storyboard_mode == "plan":
            from .storyboard_workflow import materialize_plan
            frames = materialize_plan(entities_json["episode_visual_context"], entities_json)
            self.validate_storyboard_lineage(script_id, text, lineage)
            return frames
        visual_style = self.storyboard_visual_style(script)
        if len(text) <= 1800 or load_batches is None or save_batch is None:
            if lineage.status == "pinned":
                self.validate_storyboard_lineage(script_id, text, lineage)
            frames = self.script_processor.analyze_to_storyboard(
                text, entities_json, custom_extraction_prompt=prompt,
                director_profile=director_profile, visual_style=visual_style,
                source_range=source_range,
                model=selected_model or None,
            )
        else:
            from .llm import split_director_source
            chunks = split_director_source(
                text, direct_max_chars=1800, target_chars=1600, max_chars=1800
            )
            matched_range = self._source_range_for_text(script, text)
            cached = load_batches()
            frames = []
            for index, chunk in enumerate(chunks):
                prior = cached.get(index)
                if prior and prior.get("source_ref") == chunk["source_ref"]:
                    batch_frames = prior["frames"]
                else:
                    if lineage.status == "pinned":
                        self.validate_storyboard_lineage(script_id, text, lineage)
                    chunk_source_range = (
                        (
                            matched_range[0] + chunk["char_start"],
                            matched_range[0] + chunk["char_end"],
                        )
                        if matched_range else None
                    )
                    batch_frames = self.script_processor.analyze_to_storyboard(
                        chunk["text"], entities_json,
                        custom_extraction_prompt=prompt,
                        director_profile=self.director_execution_context(
                            script,
                            source_range=chunk_source_range,
                            director_profile=confirmed_director_profile,
                        ),
                        visual_style=visual_style,
                        previous_frames=frames[-3:],
                        source_range=chunk_source_range,
                        model=selected_model or None,
                    )
                    if not batch_frames:
                        raise RuntimeError(f"分镜分析第 {index + 1}/{len(chunks)} 段没有返回镜头。")
                    batch_frames = [{**frame, "source_ref": chunk["source_ref"]} for frame in batch_frames]
                    if not save_batch(index, chunk["source_ref"], batch_frames):
                        raise RuntimeError("分镜分析任务已过期，请重试。")
                frames.extend(batch_frames)
        if not frames:
            raise RuntimeError("AI 分镜分析未返回任何帧数据，请重试。")
        if lineage.status == "pinned":
            self.validate_storyboard_lineage(script_id, text, lineage)
        return frames

    def refine_storyboard_analysis(self, script_id: str, text: str,
                                    draft: List[Dict[str, Any]],
                                    instructions: List[str],
                                    lineage: Optional[ArtifactLineage] = None,
                                    model: Optional[str] = None,
                                    skill_snapshot=None) -> List[Dict[str, Any]]:
        """Revise a storyboard draft without changing the project's frames."""
        script, entities_json, prompt = self.storyboard_analysis_context(
            script_id, include_plan=not (lineage and lineage.storyboard_mode == "script"),
        )
        selected_model = model if model is not None else self.get_effective_storyboard_model(script)
        if lineage and lineage.status == "pinned":
            self.validate_storyboard_lineage(script_id, text, lineage)
        if skill_snapshot is not None:
            entities_json["selected_creative_methods"] = skill_snapshot
        elif lineage and lineage.creative_skill_run:
            from src.apps.director_skills import freeze
            entities_json["selected_creative_methods"] = freeze("storyboard", [
                {"id": item["id"], "revision": item["revision"]} for item in lineage.creative_skill_run
            ])
        self.validate_storyboard_coverage(script_id, draft, lineage)
        if lineage and lineage.storyboard_mode == "plan":
            entities_json["storyboard_workflow_rules"] = ("\n当前为按导演计划修订：每个计划 shot_id 必须保留且顺序不变，禁止合并不同 shot_id。"
                       "可将一个镜头连续拆帧，每帧保留原 shot_id；同镜头拆帧时长之和必须等于计划时长。"
                       "对白仅分配到对应帧，不重复台词；保留计划人物、道具、光影与信息意图。")
        director_profile = self.director_execution_context(
            script,
            source_range=self._source_range_for_text(script, text),
            director_profile=self.effective_director_profile(script),
        )
        frames = self.script_processor.refine_storyboard_analysis(
            text, entities_json, draft, instructions, custom_extraction_prompt=prompt,
            director_profile=director_profile,
            visual_style=self.storyboard_visual_style(script),
            source_range=self._source_range_for_text(script, text),
            model=selected_model or None,
        )
        self.validate_storyboard_coverage(script_id, frames, lineage)
        if not frames:
            raise RuntimeError("AI 分镜修订未返回任何帧数据，请重试。")
        if lineage and lineage.status == "pinned":
            self.validate_storyboard_lineage(script_id, text, lineage)
        return frames

    def analyze_text_to_frames(self, script_id: str, text: str,
                               draft: Optional[List[Dict[str, Any]]] = None,
                               lineage: Optional[ArtifactLineage] = None) -> Script:
        """
        Analyzes script text and generates storyboard frames using LLM.
        Replaces existing frames with newly generated ones.
        """
        script, entities_json, storyboard_extraction_prompt = self.storyboard_analysis_context(
            script_id, include_plan=not (lineage and lineage.storyboard_mode == "script"),
        )
        logger.info(f"Analyzing text to frames for project {script_id}")

        # Resolve assets (merge Series + Episode if applicable)
        resolved = self.resolve_project_assets(script)
        all_characters = resolved["characters"]
        all_scenes = resolved["scenes"]
        all_props = resolved["props"]
        source_range = self._source_range_for_text(script, text)
        episode_context_payload = entities_json.get("episode_visual_context")
        episode_context_shots = (
            episode_context_payload.get("shots", [])
            if isinstance(episode_context_payload, dict)
            and isinstance(episode_context_payload.get("shots"), list)
            else []
        )
        episode_context_scenes = (
            episode_context_payload.get("scenes", [])
            if isinstance(episode_context_payload, dict)
            and isinstance(episode_context_payload.get("scenes"), list)
            else []
        )
        episode_context_baselines = (
            episode_context_payload.get("lighting_baselines", [])
            if isinstance(episode_context_payload, dict)
            and isinstance(episode_context_payload.get("lighting_baselines"), list)
            else []
        )

        def context_source_overlap(refs: Any) -> bool:
            if not source_range or not isinstance(refs, list):
                return False
            start, end = source_range
            for ref in refs:
                match = re.fullmatch(r"source:chars-(\d+)-(\d+)", str(ref))
                if match and int(match.group(1)) < end and start < int(match.group(2)):
                    return True
            return False

        has_context_source_maps = any(
            isinstance(item, dict) and item.get("source_chunk_refs")
            for item in episode_context_scenes
        )
        matched_context_scene_ids = {
            item.get("scene_id") for item in episode_context_scenes
            if isinstance(item, dict) and (
                context_source_overlap(item.get("source_chunk_refs"))
                or (not source_range and item.get("scene_ref") and str(item["scene_ref"]) in text)
            ) and item.get("scene_id")
        }
        if not matched_context_scene_ids and len(episode_context_scenes) == 1 and not has_context_source_maps:
            only_scene = episode_context_scenes[0]
            if isinstance(only_scene, dict) and only_scene.get("scene_id"):
                matched_context_scene_ids.add(only_scene["scene_id"])
        scoped_episode_context_shots = [
            item for item in episode_context_shots
            if isinstance(item, dict) and item.get("scene_id") in matched_context_scene_ids
        ]

        def context_shot_value(item: Any, key: str, default: Any = None) -> Any:
            return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)

        # An explicit reviewed draft is applied exactly as shown and never
        # triggers a second analysis call.
        confirmed_director_profile = self.effective_director_profile(script)
        director_profile = self.director_execution_context(
            script,
            source_range=source_range,
            director_profile=confirmed_director_profile,
        )
        generated_lineage = self.generation_lineage(
            script, confirmed_director_profile, director_profile, source_range,
            pinned=draft is None or (lineage is not None and lineage.status == "pinned"),
        )
        if draft is not None and lineage and lineage.status == "pinned":
            self.validate_storyboard_lineage(script_id, text, lineage)
            # Rebuild trusted provenance server-side; the browser only submits
            # revision preconditions and cannot invent fact IDs or source ranges.
            generated_lineage = self.storyboard_analysis_lineage(script_id, text)
            if lineage.storyboard_mode:
                generated_lineage = self.storyboard_workflow_lineage(script_id, text, lineage.storyboard_mode)
                from src.apps.director_skills import freeze
                snapshot = freeze("storyboard", [{"id": item["id"], "revision": item["revision"]}
                                                for item in lineage.creative_skill_run])
                generated_lineage.creative_skill_run = director_skill_provenance(snapshot)
        self.validate_storyboard_coverage(script_id, draft or [], lineage)
        raw_frames = draft if draft is not None else self.script_processor.analyze_to_storyboard(
            text, entities_json, custom_extraction_prompt=storyboard_extraction_prompt,
            director_profile=director_profile,
            visual_style=self.storyboard_visual_style(script),
            source_range=source_range,
            model=self.get_effective_storyboard_model(script) or None,
        )

        if not raw_frames:
            raise RuntimeError("AI 分镜分析未返回任何帧数据，请重试。")

        # Convert raw frame dicts to StoryboardFrame objects
        new_frames = []
        for idx, frame_data in enumerate(raw_frames):
            # Resolve scene ID by name
            scene_ref_name = frame_data.get("scene_ref_name", "")
            scene_id = None
            for scene in all_scenes:
                if scene.name == scene_ref_name or scene_ref_name in scene.name:
                    scene_id = scene.id
                    break
            if not scene_id and all_scenes:
                scene_id = all_scenes[0].id  # Fallback to first scene
            elif not scene_id:
                scene_id = str(uuid.uuid4())  # Generate a placeholder ID

            eligible_context_scenes = [
                item for item in episode_context_scenes
                if isinstance(item, dict) and item.get("scene_id") in matched_context_scene_ids
            ]
            normalized_scene_ref = str(scene_ref_name or "").strip().casefold()
            named_context_scenes = [
                item for item in eligible_context_scenes
                if normalized_scene_ref and any(
                    normalized_scene_ref in str(item.get(key) or "").strip().casefold()
                    or str(item.get(key) or "").strip().casefold() in normalized_scene_ref
                    for key in ("scene_ref", "location")
                    if str(item.get(key) or "").strip()
                )
            ]
            if named_context_scenes:
                frame_context_scenes = named_context_scenes
            else:
                asset_context_scenes = [
                    item for item in eligible_context_scenes
                    if item.get("scene_asset_id") == scene_id
                ]
                if asset_context_scenes:
                    frame_context_scenes = asset_context_scenes
                elif len(eligible_context_scenes) == 1:
                    frame_context_scenes = eligible_context_scenes
                else:
                    frame_context_scenes = []
            frame_context_scene_ids = {item.get("scene_id") for item in frame_context_scenes}
            frame_context_shots = [
                item for item in scoped_episode_context_shots
                if item.get("scene_id") in frame_context_scene_ids
            ]

            # Resolve character IDs by names (case-insensitive, bidirectional contains)
            char_ref_names = frame_data.get("character_ref_names", [])
            character_ids = []
            for char_name in char_ref_names:
                cn = char_name.strip().lower()
                # Prefer an exact temporal/identity variant match.  A base
                # name such as "周涵" is contained in "周涵（大学时期）";
                # checking contains in list order first would silently bind a
                # university shot to the base character's design.
                matched = next(
                    (char for char in all_characters if char.name.strip().lower() == cn),
                    None,
                )
                if not matched:
                    matched = next(
                        (
                            char
                            for char in all_characters
                            if cn in char.name.strip().lower()
                            or char.name.strip().lower() in cn
                        ),
                        None,
                    )
                if matched:
                    character_ids.append(matched.id)

            # Resolve prop IDs by names (case-insensitive, bidirectional contains)
            prop_ref_names = frame_data.get("prop_ref_names", [])
            prop_ids = []
            for prop_name in prop_ref_names:
                pn = prop_name.strip().lower()
                for prop in all_props:
                    pname = prop.name.strip().lower()
                    if pname == pn or pn in pname or pname in pn:
                        prop_ids.append(prop.id)
                        break

            shot_id = frame_data.get("shot_id")
            if lineage and lineage.storyboard_mode == "plan":
                frame_context_shots = episode_context_shots
            director_shot_context = None
            context_shot_ids = {
                context_shot_value(item, "shot_id") for item in frame_context_shots
            }
            if shot_id not in context_shot_ids:
                shot_id = None
            plan_shot = next((item for item in frame_context_shots
                              if context_shot_value(item, "shot_id") == shot_id), None) if shot_id else None
            if not shot_id and frame_context_shots:
                candidates = [item for item in frame_context_shots
                              if (context_shot_value(item, "scene_asset_id") is None
                                  or context_shot_value(item, "scene_asset_id") == scene_id)
                              and (not context_shot_value(item, "character_ids", [])
                                   or set(context_shot_value(item, "character_ids", [])) & set(character_ids))]
                # Do not guess between multiple plan shots. The model must
                # return shot_id when the scene contains more than one intent.
                shot_id = context_shot_value(candidates[0], "shot_id") if len(candidates) == 1 else None
                plan_shot = candidates[0] if len(candidates) == 1 else None
            if plan_shot:
                planned_character_ids = context_shot_value(plan_shot, "character_ids", [])
                planned_prop_ids = context_shot_value(plan_shot, "prop_ids", [])
                if planned_character_ids or (lineage and lineage.storyboard_mode == "plan"):
                    character_ids = planned_character_ids
                if planned_prop_ids or (lineage and lineage.storyboard_mode == "plan"):
                    prop_ids = planned_prop_ids
                plan_scene = next(
                    (item for item in episode_context_scenes
                     if isinstance(item, dict) and item.get("scene_id") == context_shot_value(plan_shot, "scene_id")),
                    None,
                )
                selected_scene_asset_id = (
                    context_shot_value(plan_shot, "scene_asset_id")
                    or (plan_scene.get("scene_asset_id") if plan_scene else None)
                )
                if selected_scene_asset_id and any(item.id == selected_scene_asset_id for item in all_scenes):
                    scene_id = selected_scene_asset_id
                scene_context_keys = (
                    "scene_ref", "location", "time_anchor", "continuity_in",
                    "continuity_out", "atmosphere", "place_continuity_id",
                    "time_continuity_id", "interior_exterior",
                )
                shot_context_keys = (
                    "shot_id", "visual_intent", "director_effect", "performance_action", "information_design",
                    "action_physics", "shot_size", "camera_angle", "composition",
                    "camera_movement", "duration_seconds", "dialogue", "ambient_sound", "lighting",
                )
                director_shot_context = {
                    "scene": {
                        key: plan_scene[key] for key in scene_context_keys
                        if plan_scene and plan_scene.get(key) not in (None, "", [])
                    },
                    "shot": {
                        key: context_shot_value(plan_shot, key)
                        for key in shot_context_keys
                        if context_shot_value(plan_shot, key) not in (None, "", [])
                    },
                }
                place_id = context_shot_value(plan_shot, "place_continuity_id") or (
                    plan_scene.get("place_continuity_id") if plan_scene else None
                )
                time_id = context_shot_value(plan_shot, "time_continuity_id") or (
                    plan_scene.get("time_continuity_id") if plan_scene else None
                )
                baseline = next((item for item in episode_context_baselines
                    if isinstance(item, dict) and item.get("place_continuity_id") == place_id
                    and item.get("time_continuity_id") == time_id), None) if place_id and time_id else None
                if baseline:
                    director_shot_context["lighting_baseline"] = baseline
                if isinstance(episode_context_payload, dict):
                    director_shot_context["shooting_plan_revision"] = episode_context_payload.get("shooting_plan_revision")
                    director_shot_context["shooting_plan_hash"] = episode_context_payload.get("shooting_plan_hash")

            split_plan_shot = bool(plan_shot and lineage and lineage.storyboard_mode == "plan"
                                   and sum(item.get("shot_id") == shot_id for item in raw_frames) > 1)
            planned_dialogue = context_shot_value(plan_shot, "dialogue", []) if plan_shot else []
            planned_dialogue_lines = [
                item for item in planned_dialogue
                if isinstance(item, dict) and item.get("speaker") and item.get("line")
            ] if isinstance(planned_dialogue, list) else []
            planned_lighting = context_shot_value(plan_shot, "lighting", {}) if plan_shot else {}
            frame_lighting = (
                LightingData(**frame_data["lighting"])
                if isinstance(frame_data.get("lighting"), dict) else None
            )
            if isinstance(planned_lighting, dict) and any(
                planned_lighting.get(key)
                for key in ("key_source", "color_tone", "contrast", "practical_sources")
            ):
                lighting_description = "；".join(
                    str(planned_lighting.get(key) or "").strip()
                    for key in ("key_source", "color_tone", "contrast")
                    if str(planned_lighting.get(key) or "").strip()
                )
                frame_lighting = LightingData(
                    direction=planned_lighting.get("key_source") or (frame_lighting.direction if frame_lighting else None),
                    quality=planned_lighting.get("contrast") or (frame_lighting.quality if frame_lighting else None),
                    color_temp=planned_lighting.get("color_tone") or (frame_lighting.color_temp if frame_lighting else None),
                    description=lighting_description or (frame_lighting.description if frame_lighting else None),
                )

            frame = StoryboardFrame(
                id=str(uuid.uuid4()),
                owner_user_id=script.owner_user_id,
                owner_profile_id=script.owner_profile_id,
                scene_id=scene_id,
                shot_id=shot_id,
                director_shot_context=director_shot_context,
                character_ids=character_ids,
                prop_ids=prop_ids,
                action_description=frame_data.get("action_summary", frame_data.get("action_description", "")),
                visual_atmosphere=frame_data.get("visual_atmosphere"),
                character_acting=frame_data.get("character_acting"),
                key_action_physics=frame_data.get("key_action_physics"),
                facial_expression=frame_data.get("facial_expression"),
                atmosphere=frame_data.get("atmosphere"),
                lighting=frame_lighting,
                composition=(context_shot_value(plan_shot, "composition") or frame_data.get("composition")) if plan_shot else frame_data.get("composition"),
                shot_size=(context_shot_value(plan_shot, "shot_size") or frame_data.get("shot_size")) if plan_shot else frame_data.get("shot_size"),
                camera_angle=(context_shot_value(plan_shot, "camera_angle") or frame_data.get("camera_angle", "平视")) if plan_shot else frame_data.get("camera_angle", "平视"),
                camera_movement=(context_shot_value(plan_shot, "camera_movement") or frame_data.get("camera_movement")) if plan_shot else frame_data.get("camera_movement"),
                dialogue=(planned_dialogue_lines[0]["line"] if len(planned_dialogue_lines) == 1 and not split_plan_shot else frame_data.get("dialogue")),
                speaker=(planned_dialogue_lines[0]["speaker"] if len(planned_dialogue_lines) == 1 and not split_plan_shot else frame_data.get("speaker")),
                dialogue_structured=(DialogueStructured(
                    speaker=str(planned_dialogue_lines[0]["speaker"]),
                    line=str(planned_dialogue_lines[0]["line"]),
                ) if len(planned_dialogue_lines) == 1 and not split_plan_shot else None),
                duration=(context_shot_value(plan_shot, "duration_seconds") or frame_data.get("duration")) if plan_shot and not split_plan_shot else frame_data.get("duration"),
                shot_structure=frame_data.get("shot_structure", "auto"),
                director_profile_revision=(
                    generated_lineage.director_profile_revision
                ),
                director_profile_hash=(
                    generated_lineage.director_profile_hash
                ),
                director_review_required=(generated_lineage.status != "pinned"),
                generation_lineage=generated_lineage.model_copy(deep=True),
                status=GenerationStatus.PENDING
            )
            new_frames.append(frame)

        if generated_lineage.status == "pinned":
            self.validate_storyboard_lineage(script_id, text, generated_lineage)
        
        # Replace existing frames with new ones
        script.frames = new_frames
        self.stamp_owned_children(script)
        script.updated_at = time.time()
        
        logger.info(f"Generated {len(new_frames)} frames from text analysis")
        self._save_data()
        return script

    _RICH_REFINEMENT_FIELDS = (
        "visual_description", "duration", "transition_hint", "blocking",
        "dialogue_structured", "audio_note", "lighting",
    )

    def _rich_refinement_source_hash(self, script: Script, frame: StoryboardFrame, *, initialization: bool = False) -> str:
        index = script.frames.index(frame)
        neighbors = [] if initialization else [script.frames[pos] for pos in (index - 1, index + 1) if 0 <= pos < len(script.frames)]
        assets = self.resolve_project_assets(script)
        characters = [item for item in assets["characters"] if not initialization or item.id in frame.character_ids]
        scenes = [item for item in assets["scenes"] if not initialization or item.id == frame.scene_id]
        payload = {
            "frame": frame.model_dump(exclude={"rich_refinement_candidate", "updated_at"}, mode="json"),
            "neighbors": [item.model_dump(exclude={"rich_refinement_candidate", "updated_at"}, mode="json") for item in neighbors],
            "characters": [item.model_dump(mode="json") for item in characters],
            "scenes": [item.model_dump(mode="json") for item in scenes],
            "style": self.storyboard_visual_style(script),
            "director": self._episode_shot_context_prompt(script, frame) if initialization else self.director_prompt_context(script),
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()

    def refine_frame(self, script_id: str, frame_id: str, *, initialization: bool = False) -> Optional[StoryboardFrame]:
        """Propose reviewable fields; initialization mode only fills missing values."""
        from .models import DialogueStructured, Blocking, AudioNote, LightingData, StageSubject

        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")

        source_hash = self._rich_refinement_source_hash(script, frame, initialization=initialization)
        initialization_fields = ("visual_description", "blocking")
        if initialization and all(getattr(frame, key) not in (None, "", [], {}) for key in initialization_fields):
            return frame
        frame_idx = script.frames.index(frame)
        resolved = self.resolve_project_assets(script)
        all_characters = resolved["characters"]
        all_scenes = resolved["scenes"]

        # Build coarse frame dict for LLM
        coarse = {
            "action_summary": frame.action_description,
            "visual_atmosphere": frame.visual_atmosphere,
            "character_acting": frame.character_acting,
            "key_action_physics": frame.key_action_physics,
            "lighting": frame.lighting.model_dump() if frame.lighting else None,
            "shot_size": frame.shot_size,
            "camera_angle": frame.camera_angle,
            "composition": frame.composition,
            "camera_movement": frame.camera_movement,
            "shot_id": frame.shot_id,
            "dialogue": frame.dialogue,
            "speaker": frame.speaker,
            "duration": frame.duration,
            "shot_structure": frame.shot_structure,
            "character_names": [c.name for c in all_characters if c.id in frame.character_ids],
            "scene_name": next((s.name for s in all_scenes if s.id == frame.scene_id), None),
        }

        # Character/scene assets
        char_assets = [
            {"name": c.name, "description": c.description, "clothing": c.clothing or ""}
            for c in all_characters if c.id in frame.character_ids
        ]
        scene_assets = [
            {"name": s.name, "description": s.description}
            for s in all_scenes if s.id == frame.scene_id
        ]

        # Adjacent frame context
        prev_ctx = None
        if not initialization and frame_idx > 0:
            pf = script.frames[frame_idx - 1]
            prev_scene = next((s.name for s in all_scenes if s.id == pf.scene_id), None)
            prev_characters = [c.name for c in all_characters if c.id in pf.character_ids]
            prev_ctx = (
                f"Scene: {prev_scene}. Characters: {', '.join(prev_characters)}. "
                f"Action: {pf.action_description}. Dialogue: {pf.dialogue or 'None'}. "
                f"Visual atmosphere: {pf.visual_atmosphere or 'unspecified'}. "
                f"Shot: {pf.shot_size}, {pf.camera_angle}."
            )
        next_ctx = None
        if not initialization and frame_idx < len(script.frames) - 1:
            nf = script.frames[frame_idx + 1]
            next_scene = next((s.name for s in all_scenes if s.id == nf.scene_id), None)
            next_characters = [c.name for c in all_characters if c.id in nf.character_ids]
            next_ctx = (
                f"Scene: {next_scene}. Characters: {', '.join(next_characters)}. "
                f"Action: {nf.action_description}. Dialogue: {nf.dialogue or 'None'}. "
                f"Visual atmosphere: {nf.visual_atmosphere or 'unspecified'}. "
                f"Shot: {nf.shot_size}, {nf.camera_angle}."
            )

        if self._rich_refinement_source_hash(script, frame, initialization=initialization) != source_hash:
            raise ValueError("Shot or context changed while preparing refinement; retry this frame")
        result = self.script_processor.refine_frame_to_rich(
            coarse, char_assets, scene_assets, prev_ctx, next_ctx,
            visual_style=self.storyboard_visual_style(script),
            director_context=(self._episode_shot_context_prompt(script, frame) if initialization else
                "\n".join(filter(None, [
                    self.director_prompt_context(script),
                    self._episode_shot_context_prompt(script, frame),
                ]))),
            initialization=initialization,
        )
        if initialization and not result:
            raise ValueError("Frame initialization returned no missing-field proposal")
        if not result:
            return frame

        if self._rich_refinement_source_hash(script, frame, initialization=initialization) != source_hash:
            raise ValueError("Shot or context changed while refining; retry this frame")
        proposed = frame.model_copy(deep=True)
        # Normalize the model response through the existing frame field types.
        if result.get("visual_description"):
            from .prompt_assembly import inject_reference_tags
            proposed.visual_description = inject_reference_tags(
                result["visual_description"], frame, all_characters, all_scenes
            )
        if result.get("duration"):
            proposed.duration = result["duration"]
        if result.get("transition_hint"):
            proposed.transition_hint = result["transition_hint"]

        # Blocking
        blk = result.get("blocking")
        if blk and isinstance(blk, dict) and blk.get("description"):
            stage_list = None
            if blk.get("stage") and isinstance(blk["stage"], list):
                stage_list = [
                    StageSubject(
                        ref=s.get("ref", ""),
                        zone=s.get("zone", "center"),
                        depth=s.get("depth", "mid"),
                        height=s.get("height"),
                        facing=s.get("facing"),
                        posture=s.get("posture"),
                    )
                    for s in blk["stage"] if isinstance(s, dict)
                ]
            proposed.blocking = Blocking(
                description=blk["description"],
                stage=stage_list,
                camera_relation=blk.get("camera_relation"),
            )

        # Dialogue structured
        ds = result.get("dialogue_structured")
        if ds and isinstance(ds, dict) and ds.get("line"):
            proposed.dialogue_structured = DialogueStructured(
                speaker=ds.get("speaker", frame.speaker or ""),
                line=ds["line"],
                emotion=ds.get("emotion"),
                delivery=ds.get("delivery"),
            )

        # Audio note
        an = result.get("audio_note")
        if an and isinstance(an, dict) and (an.get("sfx") or an.get("ambience")):
            proposed.audio_note = AudioNote(
                sfx=an.get("sfx"),
                ambience=an.get("ambience"),
                bgm_note=an.get("bgm_note"),
            )

        # Lighting
        lt = result.get("lighting")
        if lt and isinstance(lt, dict) and (lt.get("description") or lt.get("direction")):
            proposed.lighting = LightingData(
                direction=lt.get("direction"),
                quality=lt.get("quality"),
                color_temp=lt.get("color_temp"),
                description=lt.get("description"),
            )

        validated = StoryboardFrame.model_validate(proposed.model_dump(mode="json"))
        fields = {
            key: getattr(validated, key).model_dump(mode="json") if hasattr(getattr(validated, key), "model_dump") else getattr(validated, key)
            for key in self._RICH_REFINEMENT_FIELDS
            if getattr(validated, key) != getattr(frame, key)
            and (not initialization or key in initialization_fields and getattr(frame, key) in (None, "", [], {}))
        }
        if not fields:
            if initialization:
                raise ValueError("Frame initialization returned no valid missing-field proposal")
            frame.rich_refinement_candidate = None
            frame.updated_at = time.time()
            self._save_data()
            return frame
        rationales = result.get("rationale") if isinstance(result.get("rationale"), dict) else {}
        missing_rationales = [key for key in fields if not isinstance(rationales.get(key), str) or not rationales[key].strip()]
        if missing_rationales:
            raise ValueError(f"Frame refinement missing rationale for: {', '.join(missing_rationales)}")
        frame.rich_refinement_candidate = {
            "id": str(uuid.uuid4()), "source_hash": source_hash,
            "source": "初始化补全" if initialization else "AI 分镜细化",
            "mode": "initialization" if initialization else "legacy_refinement",
            "fields": fields,
            "current_fields": {
                key: getattr(frame, key).model_dump(mode="json") if hasattr(getattr(frame, key), "model_dump") else getattr(frame, key)
                for key in fields
            },
            "rationale": {key: rationales[key].strip()[:500] for key in fields},
        }
        frame.updated_at = time.time()

        self._save_data()
        return frame

    def apply_rich_refinement_candidate(self, script_id: str, frame_id: str,
                                        candidate_id: str, selected_fields: List[str]) -> Script:
        from .prompt_assembly import assemble_prompt, sync_dialogue_to_tts

        script = self.scripts.get(script_id)
        frame = next((item for item in script.frames if item.id == frame_id), None) if script else None
        if frame is None:
            raise ValueError("Frame not found")
        candidate = frame.rich_refinement_candidate or {}
        if not candidate_id or candidate.get("id") != candidate_id:
            raise ValueError("Rich-frame candidate is no longer current")
        if candidate.get("source_hash") != self._rich_refinement_source_hash(
            script, frame, initialization=candidate.get("mode") == "initialization",
        ):
            raise ValueError("Shot or context changed; refine this frame again")
        fields = candidate.get("fields") or {}
        if not selected_fields or len(set(selected_fields)) != len(selected_fields) or any(
            key not in fields or key not in self._RICH_REFINEMENT_FIELDS for key in selected_fields
        ):
            raise ValueError("Select valid rich-frame fields to apply")
        if frame.workbench_prompt_is_optimized and any(key != "duration" for key in selected_fields):
            raise ValueError("Full optimized prompt must be reviewed again before applying rich fields")
        proposed = StoryboardFrame.model_validate({**frame.model_dump(mode="json"), **{
            key: fields[key] for key in selected_fields
        }})
        for key in selected_fields:
            setattr(frame, key, getattr(proposed, key))
        if "dialogue_structured" in selected_fields:
            sync_dialogue_to_tts(frame)
        all_characters = self.resolve_project_assets(script)["characters"]
        frame.assembled_prompt = assemble_prompt(frame, all_characters)
        frame.rich_refinement_candidate = None
        frame.updated_at = time.time()
        self._save_data()
        return script

    def discard_rich_refinement_candidate(self, script_id: str, frame_id: str,
                                          candidate_id: str) -> Script:
        script = self.scripts.get(script_id)
        frame = next((item for item in script.frames if item.id == frame_id), None) if script else None
        if frame is None or not frame.rich_refinement_candidate or frame.rich_refinement_candidate.get("id") != candidate_id:
            raise ValueError("Rich-frame candidate is no longer current")
        frame.rich_refinement_candidate = None
        frame.updated_at = time.time()
        self._save_data()
        return script

    def upload_last_frame(self, script_id: str, frame_id: str, file_path: str) -> Optional["StoryboardFrame"]:
        with self._save_lock:
            script = self.scripts.get(script_id)
            frame = next((f for f in (script.frames if script else []) if f.id == frame_id), None)
            if not frame:
                return None
            urls = list(frame.last_frame_image_urls or []) + [file_path]
            frame.last_frame_image_urls = urls[-self._T2I_HISTORY_LIMIT:]
            frame.last_frame_selected_index = len(frame.last_frame_image_urls) - 1
            frame.updated_at = time.time()
            self._save_data()
            return frame

    def refine_batch_generator(self, script_id: str):
        """Phase 2: Generator that yields SSE events while refining all frames."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        total = len(script.frames)
        success = 0
        failed = 0

        for idx, frame in enumerate(script.frames):
            yield ("frame_refine_start", {
                "frame_id": frame.id,
                "frame_index": idx,
                "total": total,
                "label": frame.action_description[:40] if frame.action_description else f"Frame {idx+1}",
            })
            try:
                self.refine_frame(script_id, frame.id)
                success += 1
                yield ("frame_refine_complete", {
                    "frame_id": frame.id,
                    "frame_index": idx,
                    "total": total,
                })
            except Exception as exc:
                failed += 1
                logger.error(f"[refine_batch] frame={frame.id} error={exc}")
                yield ("frame_refine_error", {
                    "frame_id": frame.id,
                    "frame_index": idx,
                    # Don't leak exception details to the client (CodeQL
                    # py/stack-trace-exposure); full error is in the log above.
                    "error": f"分镜优化失败（{type(exc).__name__}），详情请查看服务端日志",
                })

        yield ("batch_complete", {"total": total, "success": success, "failed": failed})

    def initialize_batch_generator(self, script_id: str):
        """Initialize storyboard frames by proposing only missing fields."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        total = len(script.frames)
        success = 0
        failed = 0
        for idx, frame in enumerate(script.frames):
            yield ("frame_initialize_start", {
                "frame_id": frame.id, "frame_index": idx, "total": total,
                "label": frame.action_description[:40] if frame.action_description else f"Frame {idx + 1}",
            })
            try:
                self.refine_frame(script_id, frame.id, initialization=True)
                success += 1
                yield ("frame_initialize_complete", {"frame_id": frame.id, "frame_index": idx, "total": total})
            except Exception as exc:
                failed += 1
                logger.error("[initialize_batch] frame=%s error=%s", frame.id, exc)
                yield ("frame_initialize_error", {
                    "frame_id": frame.id, "frame_index": idx, "error": f"分镜初始化失败（{type(exc).__name__}）",
                })
        yield ("initialize_complete", {"total": total, "success": success, "failed": failed})

    def preview_frame_polish_input(self, script_id: str, frame_id: str, raw_prompt: str,
                                   assets: List[Dict[str, Any]], feedback: str = "") -> Dict[str, Any]:
        """Show the complete model message before the creator approves a polish call."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        series = self.series_store.get(script.series_id) if script.series_id else None
        custom_prompt = self.get_effective_prompt("storyboard_polish", script, series)
        from .llm import DEFAULT_STORYBOARD_POLISH_PROMPT, assemble_storyboard_polish_message
        if not custom_prompt or custom_prompt == DEFAULT_STORYBOARD_POLISH_PROMPT:
            custom_prompt = DEFAULT_STORYBOARD_POLISH_PROMPT
        director_context = self.director_prompt_context(script)
        if director_context:
            custom_prompt = "\n\n".join(filter(None, [
                custom_prompt, "CONFIRMED DIRECTOR PROFILE:\n" + director_context,
            ]))
        polish_source = self._storyboard_image_polish_source(script, frame)
        design_context = self._storyboard_image_polish_design_context(script, frame)
        if design_context:
            custom_prompt = "\n\n".join([custom_prompt,
                "CONFIRMED DESIGN BASELINE (integrate into the rewritten prompt; these are text constraints, not additional reference images):\n"
                + design_context])
        art_direction = self.effective_art_direction(script)
        style_config = (art_direction.style_config or {}) if art_direction else {}
        style = frame.style_prompt_override or style_config.get("positive_prompt", "")
        lighting = frame.lighting_override or ""
        if style or lighting:
            custom_prompt = "\n\n".join(filter(None, [
                custom_prompt, "VISUAL STYLE AND LIGHTING (integrate into the rewritten prompt):\n" + "\n".join(filter(None, [style, lighting])),
            ]))
        projected_draft = append_projected_shot_context(raw_prompt, frame.director_shot_context)
        message = assemble_storyboard_polish_message(projected_draft, assets, feedback, custom_prompt)
        token_payload = json.dumps([polish_source, frame.image_prompt, raw_prompt, assets, feedback, message], ensure_ascii=False, sort_keys=True)
        return {"message": message, "context_token": hashlib.sha256(token_payload.encode("utf-8")).hexdigest()}

    def refine_frame_prompt(self, script_id: str, frame_id: str, raw_prompt: str, assets: List[Dict[str, Any]],
                            feedback: str = "", *, reviewed_message: str, context_token: str) -> Dict[str, Any]:
        """Call the model only with the creator-reviewed message."""
        prepared = self.preview_frame_polish_input(script_id, frame_id, raw_prompt, assets, feedback)
        if context_token != prepared["context_token"] or not reviewed_message.strip():
            raise ValueError("Polish context changed or reviewed message is empty")
        script = self.scripts[script_id]
        frame = next(item for item in script.frames if item.id == frame_id)
        polish_source = self._storyboard_image_polish_source(script, frame)
        base_prompt_hash = hashlib.sha256((frame.image_prompt or "").encode("utf-8")).hexdigest()
        result = self.script_processor.polish_storyboard_prompt(
            raw_prompt, [], "", prepared_message=reviewed_message,
        )
        
        if not frame:
            raise ValueError("Frame not found")
        if not isinstance(result.get("prompt_en"), str) or not result["prompt_en"].strip():
            raise ValueError("Polish returned no image prompt")
        candidate_id = str(uuid.uuid4())
        frame.image_polish_candidate = {
            "id": candidate_id,
            "prompt_cn": result.get("prompt_cn") or "",
            "prompt_en": result["prompt_en"],
            "source": polish_source,
            "base_prompt_hash": base_prompt_hash,
        }
        frame.updated_at = time.time()
        self._save_data()
        
        return {
            "prompt_cn": result.get("prompt_cn"),
            "prompt_en": result.get("prompt_en"),
            "candidate_id": candidate_id,
            "frame_updated": False,
        }

    def apply_frame_image_polish_candidate(self, script_id: str, frame_id: str, candidate_id: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        candidate = frame.image_polish_candidate or {}
        if not candidate_id or candidate.get("id") != candidate_id:
            raise ValueError("Polish candidate is no longer current")
        source = candidate.get("source")
        if source != self._storyboard_image_polish_source(script, frame):
            raise ValueError("Shot or asset design changed; polish this frame again")
        if candidate.get("base_prompt_hash") != hashlib.sha256((frame.image_prompt or "").encode("utf-8")).hexdigest():
            raise ValueError("Frame prompt changed; polish this frame again")
        prompt_en = candidate["prompt_en"]
        frame.image_prompt_cn = candidate["prompt_cn"]
        frame.image_prompt_en = prompt_en
        frame.image_prompt = prompt_en
        frame.image_polish_source = {
            **source,
            "prompt_hash": hashlib.sha256(prompt_en.strip().encode("utf-8")).hexdigest(),
        }
        frame.image_polish_candidate = None
        frame.updated_at = time.time()
        self._save_data()
        return script

    def discard_frame_image_polish_candidate(self, script_id: str, frame_id: str, candidate_id: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        if not candidate_id or (frame.image_polish_candidate or {}).get("id") != candidate_id:
            raise ValueError("Polish candidate is no longer current")
        frame.image_polish_candidate = None
        frame.updated_at = time.time()
        self._save_data()
        return script

    def generate_storyboard(self, script_id: str) -> Script:
        """Step 3: Generate storyboard images (Initial/Batch)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        resolved = self.resolve_project_assets(script)
        # Seed each pending frame with its own structured visual projection.
        # StoryboardGenerator still appends the selected character/scene asset
        # descriptions; it must not invent a project-wide prompt shared by all
        # shots.
        for frame in script.frames:
            if frame.status != GenerationStatus.COMPLETED or not frame.image_url:
                if not (frame.image_prompt or "").strip():
                    frame.image_prompt = self.storyboard_frame_prompt_projection(script, frame)
        script = self.storyboard_generator.generate_storyboard(
            script,
            characters=resolved["characters"],
            scenes=resolved["scenes"],
            output_dir=self._owner_output_dir(script, "storyboard"),
        )
        for frame in script.frames:
            self._register_storyboard_frame_media(frame, script.owner_profile_id)
        self._save_data()
        return script

    def update_frame(self, script_id: str, frame_id: str, **kwargs) -> Script:
        """Update frame data (prompt, scene_id, character_ids, etc.)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")
        if kwargs.get("crowd_instances") is not None:
            kwargs["crowd_instances"] = [ExtraShotInstance.model_validate(item)
                                         for item in kwargs["crowd_instances"]]

        spatial = kwargs.get("spatial_constraints")
        if spatial is not None:
            from .asset_spatial import ShotSpatialConstraints
            spatial = ShotSpatialConstraints.model_validate(spatial)
            next_scene_id = kwargs.get("scene_id") or frame.scene_id
            if spatial.sceneId != next_scene_id:
                raise ValueError("Shot spatial scene must match the frame scene")
            scene_asset, _ = self._find_asset_with_source(script, spatial.sceneId, "scene")
            revisions = (scene_asset.asset_design or {}).get("design_revisions", []) if scene_asset else []
            scene_design = next((item.get("design", {}) for item in revisions
                                 if item.get("revision") == spatial.sceneRevision), None)
            scene_layout = scene_design.get("spatial_constraints") if isinstance(scene_design, dict) else None
            if not isinstance(scene_layout, dict) or scene_layout.get("layoutId") != spatial.layoutId:
                raise ValueError("Shot spatial scene must pin a confirmed scene layout revision")
            next_character_ids = kwargs.get("character_ids")
            if next_character_ids is None:
                next_character_ids = frame.character_ids
            if any(item.assetId not in next_character_ids for item in spatial.characters):
                raise ValueError("Shot spatial character is not selected in the frame")
            next_prop_ids = kwargs.get("prop_ids")
            if next_prop_ids is None:
                next_prop_ids = frame.prop_ids
            if any(item.assetId not in next_prop_ids for item in spatial.props):
                raise ValueError("Shot spatial prop is not selected in the frame")
            anchor_ids = {item["id"] for item in scene_layout.get("anchors", [])}
            if any(line.fromAnchorId not in anchor_ids or line.toAnchorId not in anchor_ids
                   for line in spatial.requiredSightlines):
                raise ValueError("Shot spatial sightline must reference scene layout anchors")

        asset_refs_changed = (
            (kwargs.get("scene_id") is not None and kwargs["scene_id"] != frame.scene_id)
            or (kwargs.get("character_ids") is not None
                and kwargs["character_ids"] != frame.character_ids)
            or (kwargs.get("prop_ids") is not None
                and kwargs["prop_ids"] != frame.prop_ids)
            or (kwargs.get("crowd_instances") is not None
                and kwargs["crowd_instances"] != frame.crowd_instances)
        )
        consistency_fields_changed = asset_refs_changed or any(
            key in kwargs for key in (
                "prop_ids", "action_description", "camera_angle", "camera_movement_description",
                "shot_size", "duration", "shot_structure", "lighting", "blocking",
                "style_prompt_override", "lighting_override", "negative_prompt_override",
                "reference_package", "workbench_reference_variant_ids",
            )
        )
        if kwargs.get("crowd_instances") is not None:
            self._validate_crowd_instances(script, kwargs["crowd_instances"])
        if frame.consistency_manifest and consistency_fields_changed:
            frame.consistency_manifest = None
        if spatial is not None:
            frame.spatial_constraints = spatial
        elif asset_refs_changed:
            frame.spatial_constraints = None
        
        from .shot_prompt_settings import sync_prompt_settings
        old_style, old_light = frame.style_prompt_override, frame.lighting_override
        next_style = kwargs.get("style_prompt_override") if kwargs.get("style_prompt_override") is not None else old_style
        next_light = kwargs.get("lighting_override") if kwargs.get("lighting_override") is not None else old_light
        context = frame.director_shot_context or {}
        shot_context = context.get("shot") if isinstance(context.get("shot"), dict) else {}
        plan_light = shot_context.get("lighting")
        inherited_light = "；".join(filter(None, [
            plan_light.get("key_source"), plan_light.get("color_tone"), plan_light.get("contrast"),
            *(plan_light.get("practical_sources") or []),
        ])) if isinstance(plan_light, dict) else str(plan_light or "")
        direction = self.effective_art_direction(script)
        inherited_style = direction.style_config.get("positive_prompt", "") if direction else script.style_prompt or ""

        def sync(text):
            return sync_prompt_settings(text, old_style or inherited_style, old_light or inherited_light,
                                        next_style or inherited_style, next_light or inherited_light)

        if frame.workbench_prompt_is_optimized and kwargs.get("action_description") is None:
            frame.action_description = sync(frame.action_description)
        if frame.image_prompt_en:
            previous_image = frame.image_prompt_en
            frame.image_prompt_en = sync(previous_image)
            if frame.image_polish_source and frame.image_prompt_en != previous_image:
                import hashlib
                frame.image_polish_source["prompt_hash"] = hashlib.sha256(
                    frame.image_prompt_en.strip().encode("utf-8")
                ).hexdigest()
            if frame.image_prompt == previous_image and kwargs.get("image_prompt") is None:
                frame.image_prompt = frame.image_prompt_en
        if frame.image_prompt_cn:
            frame.image_prompt_cn = sync(frame.image_prompt_cn)
        if kwargs.get("workbench_prompt_is_optimized") is not None:
            frame.workbench_prompt_is_optimized = kwargs["workbench_prompt_is_optimized"]

        # Update only provided fields
        if kwargs.get('image_prompt') is not None:
            frame.image_prompt = kwargs['image_prompt']
        if kwargs.get('action_description') is not None:
            frame.action_description = kwargs['action_description']
            if kwargs.get("workbench_prompt_is_optimized") is not None:
                # Explicit workbench text is the current editable body,
                # including ordinary drafts, rather than an older rich frame.
                frame.visual_description = frame.action_description
        if kwargs.get('dialogue') is not None:
            frame.dialogue = kwargs['dialogue']
        if kwargs.get('camera_angle') is not None:
            frame.camera_angle = kwargs['camera_angle']
        if kwargs.get('scene_id') is not None:
            frame.scene_id = kwargs['scene_id']
        if kwargs.get('character_ids') is not None:
            frame.character_ids = kwargs['character_ids']
            uses_by_id = {item.use_id: item for item in script.episode_character_uses}
            for project_character_id, use_id in list(frame.character_use_ids.items()):
                use = uses_by_id.get(use_id)
                if use is None or use.selected_asset_id not in frame.character_ids:
                    frame.character_use_ids.pop(project_character_id, None)
                    if use:
                        frame.workbench_reference_variant_ids.pop(use.selected_asset_id, None)
        if kwargs.get("crowd_instances") is not None:
            frame.crowd_instances = [item.model_copy(deep=True) for item in kwargs["crowd_instances"]]
        if kwargs.get('duration') is not None:
            frame.duration = kwargs['duration']
        if kwargs.get('shot_size') is not None:
            frame.shot_size = kwargs['shot_size']
        if kwargs.get('camera_movement_description') is not None:
            from .camera_movement_input import movement_from_editor
            frame.camera_movement_structured = movement_from_editor(kwargs['camera_movement_description'])
        if kwargs.get('transition_hint') is not None:
            frame.transition_hint = kwargs['transition_hint']
        if kwargs.get('style_prompt_override') is not None:
            frame.style_prompt_override = kwargs['style_prompt_override']
        if kwargs.get('lighting_override') is not None:
            frame.lighting_override = kwargs['lighting_override']
        if kwargs.get('negative_prompt_override') is not None:
            frame.negative_prompt_override = kwargs['negative_prompt_override']
        if kwargs.get('move_ref') is not None:
            frame.move_ref = kwargs['move_ref'].strip() or None
            if not frame.move_ref:
                frame.move_variant = None
        if kwargs.get('move_variant') is not None:
            frame.move_variant = kwargs['move_variant'].strip() or None
        if kwargs.get('performance_moves') is not None:
            frame.performance_moves = kwargs['performance_moves'] or []
        if kwargs.get('reference_package') is not None:
            package = kwargs['reference_package']
            if package.confirmed:
                package.asset_revision_pins = self._pin_frame_assets(script, frame, package)
            package.revision = max(frame.reference_package.revision + 1, package.revision)
            package.updated_at = time.time()
            frame.reference_package = package
        elif asset_refs_changed and frame.reference_package.confirmed:
            frame.reference_package.confirmed = False
            frame.reference_package.asset_revision_pins = []
            frame.reference_package.revision += 1
            frame.reference_package.updated_at = time.time()

        if frame.workbench_prompt_is_optimized and (kwargs.get("action_description") is not None
                                                  or kwargs.get("style_prompt_override") is not None
                                                  or kwargs.get("lighting_override") is not None):
            frame.workbench_visual_source_hash = self._workbench_visual_source_hash(script, frame)
        elif kwargs.get("workbench_prompt_is_optimized") is False:
            frame.workbench_visual_source_hash = None
        
        self._save_data()
        return script

    def add_frame(self, script_id: str, scene_id: str = None, action_description: str = "", camera_angle: str = "medium_shot", insert_at: int = None) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        new_frame = StoryboardFrame(
            id=f"frame_{uuid.uuid4().hex[:8]}",
            owner_user_id=script.owner_user_id,
            owner_profile_id=script.owner_profile_id,
            scene_id=scene_id or (script.scenes[0].id if script.scenes else ""),
            character_ids=[],
            action_description=action_description,
            camera_angle=camera_angle
        )
        
        if insert_at is not None and 0 <= insert_at <= len(script.frames):
            script.frames.insert(insert_at, new_frame)
        else:
            script.frames.append(new_frame)
            
        self._save_data()
        return script

    def copy_frame(self, script_id: str, frame_id: str, insert_at: int = None) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        original_frame = next((f for f in script.frames if f.id == frame_id), None)
        if not original_frame:
            raise ValueError(f"Frame {frame_id} not found")
            
        # Create a deep copy with new ID
        new_frame = original_frame.copy()
        new_frame.id = f"frame_{uuid.uuid4().hex[:8]}"
        new_frame.updated_at = time.time()
        # Reset generation status and URLs for the copy? 
        # Usually copy implies copying content, but maybe we want to keep the image?
        # Let's keep the image/content but reset status if it was processing?
        # Actually, if we copy, we probably want the same image reference initially.
        # But we should reset the "locked" status maybe?
        new_frame.locked = False
        
        if insert_at is not None and 0 <= insert_at <= len(script.frames):
            script.frames.insert(insert_at, new_frame)
        else:
            # Insert after the original frame by default
            try:
                original_index = script.frames.index(original_frame)
                script.frames.insert(original_index + 1, new_frame)
            except ValueError:
                script.frames.append(new_frame)
                
        self._save_data()
        return script

    def delete_frame(self, script_id: str, frame_id: str) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        script.frames = [f for f in script.frames if f.id != frame_id]
        self._save_data()
        return script

    def reorder_frames(self, script_id: str, frame_ids: List[str]) -> Script:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        frame_map = {f.id: f for f in script.frames}
        new_frames = []
        for fid in frame_ids:
            if fid in frame_map:
                new_frames.append(frame_map[fid])
        
        script.frames = new_frames
        self._save_data()
        return script

    def generate_motion_ref(
        self,
        script_id: str,
        asset_id: str,
        asset_type: str,  # 'full_body' | 'head_shot' for characters; 'scene' | 'prop' for scenes and props
        prompt: Optional[str] = None,
        audio_url: Optional[str] = None,
        duration: int = 5,
        batch_size: int = 1
    ) -> Script:
        """Generate Motion Reference video for an asset (Character Full Body/Headshot, Scene, or Prop).

        Args:
            script_id: ID of the project/script
            asset_id: ID of the asset (character, scene, or prop)
            asset_type: 'full_body' | 'head_shot' for characters; 'scene' or 'prop' for scenes and props
            prompt: Custom prompt for motion generation
            audio_url: URL of driving audio for lip-sync
            duration: Video duration in seconds (5 or 10)
            batch_size: Number of videos to generate
        """
        from .models import VideoVariant, AssetUnit, VideoTask

        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        # Find the target asset based on type
        target_asset = None
        asset_display_name = ""

        if asset_type in ["full_body", "head_shot"]:
            # Find the character
            target_asset = next((c for c in script.characters if c.id == asset_id), None)
            asset_display_name = "Character"
        elif asset_type == "scene":
            # Find the scene
            target_asset = next((s for s in script.scenes if s.id == asset_id), None)
            asset_display_name = "Scene"
        elif asset_type == "prop":
            # Find the prop
            target_asset = next((p for p in script.props if p.id == asset_id), None)
            asset_display_name = "Prop"
        else:
            raise ValueError(f"Invalid asset_type: {asset_type}. Must be 'full_body', 'head_shot', 'scene', or 'prop'")

        if not target_asset:
            raise ValueError(f"{asset_display_name} {asset_id} not found")

        # Get the appropriate AssetUnit or image URL based on the asset type
        asset_unit = None  # For characters with AssetUnit
        generated_videos = []  # Store generated videos

        if asset_type in ["full_body", "head_shot"]:
            # Handle character asset
            asset_unit = getattr(target_asset, asset_type, None)
            # The canonical reference sheet is the master image in R2V v2.
            # Use its selected image for full-body motion while keeping the
            # legacy full_body container as the video-output destination.
            reference_sheet = getattr(target_asset, "reference_sheet", None) if asset_type == "full_body" else None
            reference_variants = getattr(reference_sheet, "image_variants", None) or []
            reference_selected_id = getattr(reference_sheet, "selected_image_id", None)
            cover_id = self._explicit_asset_cover_variant_id(target_asset, "character")
            cover_variant = next((item for item in self._asset_image_variants(target_asset, "character")
                                  if item.id == cover_id), None) if cover_id else None
            if cover_variant is not None:
                source_image_url = image_variant_storage_key(cover_variant)
            elif reference_selected_id and reference_variants:
                source_img = next((v for v in reference_variants if v.id == reference_selected_id), None)
                if source_img is None or not image_variant_storage_key(source_img):
                    raise ValueError("Selected reference image is missing; select it again")
                source_image_url = image_variant_storage_key(source_img)
            elif reference_selected_id and not reference_variants:
                raise ValueError("Selected reference image is missing; select it again")
            elif reference_variants:
                source_image_url = image_variant_storage_key(reference_variants[0])
            # Fall back to the legacy selected image or URL when no canonical
            # reference image exists.
            elif asset_unit and asset_unit.selected_image_id:
                source_img = next(
                    (v for v in asset_unit.image_variants if v.id == asset_unit.selected_image_id),
                    None
                )
                source_image_url = image_variant_storage_key(source_img) if source_img else (
                    target_asset.full_body_image_url if asset_type == "full_body" else target_asset.headshot_image_url
                )
            else:
                source_image_url = (
                    target_asset.full_body_image_url if asset_type == "full_body"
                    else target_asset.headshot_image_url
                )

            # Default prompt for character
            if not prompt:
                if audio_url:
                    prompt = f"{asset_type.replace('_', ' ').title()} character reference video. {target_asset.description}. The character is speaking naturally matching the audio, with accurate lip-sync and facial expressions. Stable camera, high quality, 4k."
                else:
                    prompt = f"{asset_type.replace('_', ' ').title()} character reference video. {target_asset.description}. Looking around, breathing, slight movement, subtle gestures. Stable camera, high quality, 4k."
        else:
            # Handle scene or prop assets
            source_image_url = target_asset.image_url
            # Default prompt for scene and prop
            if not prompt:
                if asset_type == "scene":
                    if audio_url:
                        prompt = f"Cinematic scene video reference of {target_asset.name}. {target_asset.description}. Ambient motion, lighting changes, natural elements moving, birds, clouds. Soundscape matching the audio. High quality, 4k."
                    else:
                        prompt = f"Cinematic scene video reference of {target_asset.name}. {target_asset.description}. Ambient motion, lighting changes, natural elements moving, birds, clouds. Slow pan across the scene. High quality, 4k."
                else:  # prop
                    if audio_url:
                        prompt = f"Cinematic prop video reference of {target_asset.name}. {target_asset.description}. Rotating object, detailed textures visible, ambient motion, subtle movements matching audio. High quality, 4k."
                    else:
                        prompt = f"Cinematic prop video reference of {target_asset.name}. {target_asset.description}. Rotating object, detailed textures visible, ambient motion, subtle movements. High quality, 4k."

        # Check if source image exists
        if not source_image_url:
            raise ValueError(f"No source image available for {asset_type}. Please generate a static image first.")

        # Generate videos based on the asset type
        for i in range(batch_size):
            try:
                # Call video generator (I2V)
                video_result = self.video_generator.generate_i2v(
                    image_url=source_image_url,
                    prompt=prompt,
                    duration=duration,
                    audio_url=audio_url,
                    owner_profile_id=script.owner_profile_id,
                )

                if video_result and video_result.get("video_url"):
                    if asset_type in ["full_body", "head_shot"]:
                        # For characters, create VideoVariant in AssetUnit
                        video_variant = VideoVariant(
                            id=f"video_{uuid.uuid4().hex[:8]}",
                            url=video_result["video_url"],
                            prompt_used=prompt,
                            audio_url=audio_url,
                            source_image_id=None  # Don't set this to avoid complications
                        )
                        asset_unit.video_variants.append(video_variant)

                        # Auto-select the first generated video
                        if not asset_unit.selected_video_id:
                            asset_unit.selected_video_id = video_variant.id

                        generated_videos.append(video_variant)
                        self._register_asset_media(target_asset, script.owner_profile_id)
                        logger.info(f"Generated motion ref video: {video_variant.id}")
                    else:
                        # For scenes and props, create VideoTask and add to asset's video_assets
                        video_task = VideoTask(
                            id=f"video_{uuid.uuid4().hex[:8]}",
                            project_id=script_id,
                            owner_user_id=script.owner_user_id,
                            owner_profile_id=script.owner_profile_id,
                            asset_id=asset_id,
                            image_url=source_image_url,
                            prompt=prompt,
                            status="completed",  # Since generation is done in this step
                            video_url=video_result["video_url"],
                            duration=duration,
                            created_at=time.time(),
                            generate_audio=bool(audio_url),
                            model="wan2.6-i2v",
                            generation_mode="i2v"  # Image to video (motion reference)
                        )

                        # Add to the asset's video_assets
                        target_asset.video_assets.append(video_task)
                        generated_videos.append(video_task)
                        self._register_asset_media(target_asset, script.owner_profile_id)
                        logger.info(f"Generated motion ref video for {asset_type}: {video_task.id}")
            except Exception as e:
                logger.error(f"Failed to generate motion ref video for {asset_type}: {e}")

        # For character assets, update the AssetUnit
        if asset_type in ["full_body", "head_shot"]:
            # Ensure AssetUnit exists
            if asset_unit is None:
                asset_unit = AssetUnit()
                setattr(target_asset, asset_type, asset_unit)

            asset_unit.video_prompt = prompt
            asset_unit.video_updated_at = time.time()
        # For scene and prop assets, the video tasks are already added in the generation loop above

        if batch_size > 0 and not generated_videos:
            raise RuntimeError(f"Failed to generate any motion reference videos for {asset_type}")

        self._save_data()
        return script

    def preview_storyboard_render_prompt(self, script_id: str, frame_id: str, prompt: str) -> str:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        if not prompt.strip():
            raise ValueError("Storyboard prompt cannot be empty")
        _, visual_issues = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        if visual_issues:
            raise ValueError("Storyboard asset visual source changed; review references: " + ", ".join(visual_issues))
        polished = (frame.image_prompt_en or "").strip()
        if polished and polished == prompt.strip() and not (
            frame.reference_visual_projection and frame.reference_visual_projection.selected_fields
        ):
            return prompt
        projected = self.storyboard_render_prompt_projection(script, frame, prompt)
        characters = self.resolve_project_assets(script)["characters"]
        asset_visual_context, _ = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        if asset_visual_context:
            return projected
        return append_storyboard_character_descriptions(projected, frame.character_ids, characters)

    def _storyboard_image_polish_source(self, script: Script, frame: StoryboardFrame) -> Dict[str, Any]:
        resolved = self.resolve_project_assets(script)
        scenes = {item.id: item for item in resolved["scenes"]}
        characters = {item.id: item for item in resolved["characters"]}
        scene = scenes.get(frame.scene_id)
        shot_state = {
            "action": frame.action_description,
            "visual": frame.visual_description,
            "shot_size": frame.shot_size,
            "camera_angle": frame.camera_angle,
            "camera_movement": frame.camera_movement,
            "transition": frame.transition_hint,
            "lighting": frame.lighting.model_dump(mode="json") if frame.lighting else None,
            "style_override": frame.style_prompt_override,
            "lighting_override": frame.lighting_override,
            "director_context": frame.director_shot_context,
        }
        return {
            "scene_id": frame.scene_id,
            "scene_revision": self._confirmed_asset_design_revision(scene, "scene") if scene else None,
            "characters": {
                item_id: self._confirmed_asset_design_revision(characters[item_id], "character")
                if item_id in characters else None
                for item_id in frame.character_ids
            },
            "shot_hash": hashlib.sha256(json.dumps(shot_state, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
        }

    def _storyboard_image_polish_design_context(self, script: Script, frame: StoryboardFrame) -> str:
        resolved = self.resolve_project_assets(script)
        scenes = {item.id: item for item in resolved["scenes"]}
        characters = {item.id: item for item in resolved["characters"]}
        lines = []
        scene = scenes.get(frame.scene_id)
        scene_revision, scene_design = self._confirmed_scene_design(scene)
        if scene_revision is not None:
            selected = {key: scene_design[key] for key in (
                "visual_notes", "style", "ambient_lighting", "reference_viewpoint",
                "reference_framing", "visual_constraints",
            ) if scene_design.get(key)}
            lines.append((f"Scene {scene.name} r{scene_revision}: " + json.dumps(selected, ensure_ascii=False))[:2000])
        for item_id in frame.character_ids:
            character = characters.get(item_id)
            if not character:
                continue
            revisions = (character.character_design or {}).get("design_revisions") or []
            if revisions and isinstance(revisions[-1], dict):
                design = revisions[-1].get("design") or {}
                selected = {key: design[key] for key in ("identity", "look") if design.get(key)}
                lines.append((f"Character {character.name} r{revisions[-1].get('revision')}: "
                              + json.dumps(selected, ensure_ascii=False))[:1000])
        return "\n".join(lines)[:4000]

    def storyboard_image_polish_review(self, script_id: str, frame_id: str, prompt: str) -> Optional[str]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        if not frame.image_prompt_en or prompt.strip() != frame.image_prompt_en.strip():
            return None
        source = frame.image_polish_source
        if not source:
            return "已采用的润色正文没有设计来源记录，请核对当前场景与角色设计。"
        import hashlib
        if source.get("prompt_hash") != hashlib.sha256(prompt.strip().encode("utf-8")).hexdigest():
            return "已采用的润色正文与来源快照不匹配，请核对当前场景与角色设计。"
        current = self._storyboard_image_polish_source(script, frame)
        changed = []
        if (source.get("scene_id"), source.get("scene_revision")) != (current["scene_id"], current["scene_revision"]):
            changed.append("场景设计")
        if source.get("characters") != current["characters"]:
            changed.append("角色设计")
        if "shot_hash" in source and source["shot_hash"] != current["shot_hash"]:
            changed.append("镜头设定")
        return "、".join(changed) + "已变化；请核对润色正文后再生成。" if changed else None

    def storyboard_render_scene_design_source(self, script_id: str, frame_id: str) -> Optional[str]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        scene = self._storyboard_scene_asset(script, frame)
        revision, _ = self._confirmed_scene_design(scene)
        return f"关联场景设计：{scene.name} r{revision}" if scene and revision is not None else None

    def storyboard_render_omitted_plan_lighting(self, script_id: str, frame_id: str) -> Optional[str]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        _, design = self._confirmed_scene_design(self._storyboard_scene_asset(script, frame))
        if not self._scene_design_has_light(design):
            return None
        context = frame.director_shot_context or {}
        shot = context.get("shot") if isinstance(context.get("shot"), dict) else context
        lighting = shot.get("lighting") if isinstance(shot, dict) else None
        if isinstance(lighting, dict):
            values = [str(lighting.get(key) or "").strip() for key in ("key_source", "color_tone", "contrast")]
            values += [str(item).strip() for item in (lighting.get("practical_sources") or [])]
            return "；".join(item for item in values if item) or None
        return lighting.strip() if isinstance(lighting, str) and lighting.strip() else None

    def _validate_reference_visual_projection(self, script: Script, frame: StoryboardFrame) -> None:
        """Reject a confirmed projection after its selected source changed."""
        snapshot = frame.reference_visual_projection
        if snapshot is None:
            return
        if not snapshot.source_preset_id:
            raise ValueError("Selected visual reference source is missing; review it again")
        source_asset = None
        source_variant = None
        if snapshot.source_asset_id:
            source_asset, _ = self._find_asset_with_source(script, snapshot.source_asset_id, "scene")
            if source_asset is None:
                raise ValueError("Selected visual reference asset is no longer available")
            source_variant = next((item for item in (source_asset.image_asset.variants or [])
                                   if item.id == snapshot.source_variant_id), None)
        elif snapshot.source_frame_id:
            source_frame = next((item for item in script.frames if item.id == snapshot.source_frame_id), None)
            if source_frame is None:
                raise ValueError("Selected visual reference frame is no longer available")
            asset = source_frame.rendered_image_asset or source_frame.image_asset
            source_variant = next((item for item in (asset.variants or [])
                                   if item.id == snapshot.source_variant_id), None)
        if snapshot.source_variant_id and source_variant is None:
            raise ValueError("Selected visual reference variant is no longer available")
        if source_variant is not None:
            if snapshot.source_media_id and source_variant.media_id != snapshot.source_media_id:
                raise ValueError("Selected visual reference media changed; review it again")
        if source_asset is not None:
            variant_has_design_snapshot = bool(
                source_variant and (
                    source_variant.storyboard_visual_snapshot is not None
                    or (source_variant.submission_snapshot is not None
                        and source_variant.submission_snapshot.visual_design is not None)
                )
            )
            if not variant_has_design_snapshot:
                if snapshot.source_asset_revision and source_asset.asset_revision != snapshot.source_asset_revision:
                    raise ValueError("Selected visual reference asset changed; review it again")
                design_revision = self._confirmed_asset_design_revision(source_asset, "scene")
                if snapshot.source_scene_design_revision != design_revision:
                    raise ValueError("Selected visual reference design changed; review it again")
        _, current_projection, _, _, _, _ = self._visual_reference_projection_candidate(
            script, frame, snapshot.source_preset_id,
        )
        if snapshot.source_projection_hash != self._reference_projection_hash(current_projection):
            raise ValueError("Selected visual reference changed; review it again")

    def storyboard_render_context_token(self, script_id: str, frame_id: str) -> str:
        """Fingerprint inputs that can change a prepared storyboard render."""
        import hashlib

        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        self._validate_reference_visual_projection(script, frame)
        resolved = self.resolve_project_assets(script)
        characters = {item.id: item for item in resolved["characters"]}
        scenes = {item.id: item for item in resolved["scenes"]}
        props = {item.id: item for item in resolved.get("props", [])}
        series = self.series_store.get(script.series_id) if script.series_id else None
        state = {
            "source_revision": script.source_revision,
            "director_profile_revision": frame.director_profile_revision,
            "shot_id": frame.shot_id,
            "shot_context": frame.director_shot_context,
            "action_description": frame.action_description,
            "visual_description": frame.visual_description,
            "shot_size": frame.shot_size,
            "camera_angle": frame.camera_angle,
            "composition": frame.composition,
            "camera_movement": frame.camera_movement,
            "camera_movement_structured": frame.camera_movement_structured.model_dump(mode="json") if frame.camera_movement_structured else None,
            "transition_hint": frame.transition_hint,
            "lighting": frame.lighting.model_dump(mode="json") if frame.lighting else None,
            "dialogue": frame.dialogue,
            "character_ids": frame.character_ids,
            "character_use_ids": frame.character_use_ids,
            "workbench_reference_variant_ids": frame.workbench_reference_variant_ids,
            "reference_package": frame.reference_package.model_dump(mode="json") if frame.reference_package else None,
            "reference_visual_projection": frame.reference_visual_projection.model_dump(mode="json") if frame.reference_visual_projection else None,
            "characters": [characters[item_id].model_dump(mode="json") if item_id in characters else None
                           for item_id in frame.character_ids],
            "scene": scenes[frame.scene_id].model_dump(mode="json") if frame.scene_id in scenes else None,
            "prop_ids": frame.prop_ids,
            "props": [props[item_id].model_dump(mode="json") if item_id in props else None
                      for item_id in frame.prop_ids],
            "image_prompt_en": frame.image_prompt_en,
            "micro_expression_timing": frame.micro_expression_timing,
            "image_polish_source": frame.image_polish_source,
            "image_polish_candidate": frame.image_polish_candidate,
            "material_references": [item.model_dump(mode="json") for item in frame.workbench_material_references],
            "material_semantic_prompt": self._reference_semantic_prompt(script, "", frame.workbench_material_references),
            "style_prompt_override": frame.style_prompt_override,
            "lighting_override": frame.lighting_override,
            "negative_prompt_override": frame.negative_prompt_override,
            "art_direction": script.art_direction.model_dump(mode="json") if script.art_direction else None,
            "legacy_style": [script.style_preset, script.style_prompt],
            "series_art_direction": series.art_direction.model_dump(mode="json") if series and series.art_direction else None,
            "model_settings": script.model_settings.model_dump(mode="json"),
            "series_model_settings": series.model_settings.model_dump(mode="json") if series else None,
        }
        payload = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def storyboard_render_preview_token(context_token: str, prompt: str,
                                        negative_prompt: Optional[str] = None) -> str:
        """Bind the complete preview text to its source context."""
        import hashlib

        payload = json.dumps([context_token, prompt, negative_prompt or ""], ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def generate_storyboard_render(
        self,
        script_id: str,
        frame_id: str,
        composition_data: Optional[Dict[str, Any]],
        prompt: str,
        batch_size: int = 1,
        negative_prompt: Optional[str] = None,
        *,
        prompt_is_complete: bool = False,
        context_token: Optional[str] = None,
    ) -> Script:
        """Step 3b: Render a specific frame from composition data."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")
        _, visual_issues = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        if visual_issues:
            raise ValueError("Storyboard asset visual source changed; review references: " + ", ".join(visual_issues))
        if prompt_is_complete and not prompt.strip():
            raise ValueError("Complete storyboard prompt cannot be empty")
        if context_token:
            current_context = self.storyboard_render_context_token(script_id, frame_id)
            expected = self.storyboard_render_preview_token(current_context, prompt, negative_prompt)
            if not prompt_is_complete or context_token != expected:
                raise ValueError("Storyboard render preview is outdated; preview the current frame again")
        explicit_refs = list((composition_data or {}).get("reference_image_urls") or [])
        single_ref = (composition_data or {}).get("reference_image_url")
        if single_ref:
            explicit_refs.append(single_ref)
        if explicit_refs and frame.character_use_ids:
            resolved_refs = {
                resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root)
                if ref.startswith("/studio/") else ref
                for ref in explicit_refs if ref
            }
            for project_character_id, use_id in frame.character_use_ids.items():
                use = next((item for item in script.episode_character_uses
                            if item.use_id == use_id and item.project_character_id == project_character_id), None)
                if use is None:
                    raise ValueError("Storyboard character look is no longer available")
                asset, _ = self._find_asset_with_source(script, use.selected_asset_id, "character")
                variant = next((item for item in self._asset_image_variants(asset, "character")
                                if item.id == use.selected_variant_id), None) if asset else None
                if variant is None or variant.media_id != use.selected_media_id:
                    raise ValueError("Storyboard character look media has changed")
                expected_refs = {value for value in (image_variant_storage_key(variant), variant.url) if value}
                if not expected_refs.intersection(resolved_refs):
                    raise ValueError("Storyboard references omit the selected episode character look")
                family = [item for item in self.resolve_project_assets(script)["characters"]
                          if item.id == project_character_id or item.base_character_id == project_character_id]
                for relative in family:
                    for other in self._asset_image_variants(relative, "character"):
                        if relative.id == use.selected_asset_id and other.id == use.selected_variant_id:
                            continue
                        old_refs = {value for value in (image_variant_storage_key(other), other.url) if value}
                        if old_refs.intersection(resolved_refs):
                            raise ValueError("Storyboard references mix another look of the selected character")
            
        frame.status = GenerationStatus.PROCESSING
        if composition_data:
            frame.composition_data = composition_data
        frame.image_prompt = prompt
        self._save_data()
        
        try:
            # Extract reference image URL from composition data if available
            ref_image_url = None
            ref_image_urls = []
            
            if composition_data:
                ref_image_url = composition_data.get('reference_image_url')
                ref_image_urls = composition_data.get('reference_image_urls', [])

            # The selected reference supplements automatic shot references.
            # Keeping this list separate means a scene reference does not
            # suppress the frame's selected character anchors.
            selected_source_variant_id = (
                frame.shot_visual_design.source_variant_id
                if frame.shot_visual_design and frame.shot_visual_design.apply_mode == "parameters_with_reference"
                else None
            )
            supplemental_ref_image_paths = [
                (resolve_studio_reference(item.url, script.owner_profile_id, output_root=self.output_root)
                 if item.url.startswith("/studio/media/") else item.url)
                for item in frame.reference_package.references
                if item.url and item.kind != "reference_video"
                and selected_source_variant_id and item.source_variant_id == selected_source_variant_id
            ]
            
            ref_image_paths = []
            
            # Resolve multiple paths
            for url in ref_image_urls:
                if not url:
                    continue
                if url.startswith("/studio/media/"):
                    url = resolve_studio_reference(url, script.owner_profile_id, output_root=self.output_root)
                if is_object_key(url) or url.startswith("http"):
                    ref_image_paths.append(url)
                else:
                    potential_path = self._local_output_path(url)
                    if os.path.exists(potential_path):
                        ref_image_paths.append(potential_path)
            
            # Also handle single path if provided (legacy support)
            if ref_image_url and ref_image_url not in ref_image_urls:
                if ref_image_url.startswith("/studio/media/"):
                    ref_image_url = resolve_studio_reference(ref_image_url, script.owner_profile_id, output_root=self.output_root)
                if is_object_key(ref_image_url) or ref_image_url.startswith("http"):
                    if ref_image_url not in ref_image_paths:
                        ref_image_paths.append(ref_image_url)
                else:
                    potential_path = self._local_output_path(ref_image_url)
                    if os.path.exists(potential_path):
                        if potential_path not in ref_image_paths:
                            ref_image_paths.append(potential_path)
            
            # Use the first path as ref_image_path for legacy generator support if needed
            ref_image_path = ref_image_paths[0] if ref_image_paths else None
            
            # Complete prompts own their final wording. Legacy drafts still
            # receive the current shot projection until preview is migrated.
            polished = (frame.image_prompt_en or "").strip()
            preserve_prompt = prompt_is_complete or bool(polished and polished == prompt.strip())
            final_prompt = prompt if preserve_prompt else self.storyboard_render_prompt_projection(script, frame, prompt)
            
            final_prompt = self._reference_semantic_prompt(script, final_prompt, frame.workbench_material_references)

            # Update frame with final prompt
            frame.image_prompt = final_prompt
            
            # Resolve project membership and its owning series only. Global
            # candidates require explicit import; frame IDs remain unchanged.
            resolved = self.resolve_project_assets(script)
            # Find scene for this frame
            scene = next((s for s in resolved["scenes"] if s.id == frame.scene_id), None)

            # Get effective size from storyboard_aspect_ratio
            from .assets import ASPECT_RATIO_TO_SIZE
            storyboard_aspect_ratio = script.model_settings.storyboard_aspect_ratio
            effective_size = ASPECT_RATIO_TO_SIZE.get(storyboard_aspect_ratio, "1024*576")  # Default to landscape
            
            # Series settings own asset and storyboard image generation for episodes.
            series = self.series_store.get(script.series_id) if script.series_id else None
            i2i_model = series.model_settings.i2i_model if series else script.model_settings.i2i_model
            logger.info(f"Rendering frame {frame_id} using model {i2i_model} with {len(ref_image_paths)} reference images")
            if len(ref_image_urls) > 0:
                logger.debug(f"Original reference URLs from frontend: {ref_image_urls}")

            # Call generator
            supplemental_ref_image_paths += self._frame_material_paths(script, frame)
            self.storyboard_generator.generate_frame(
                frame,
                resolved["characters"],
                scene,
                ref_image_path=ref_image_path,
                ref_image_paths=ref_image_paths,
                supplemental_ref_image_paths=supplemental_ref_image_paths,
                prompt=final_prompt,
                negative_prompt=negative_prompt,
                batch_size=batch_size,
                size=effective_size,
                model_name=i2i_model,
                preserve_prompt=preserve_prompt,
                output_dir=self._owner_output_dir(script, "storyboard"),
            )
            self._register_storyboard_frame_media(frame, script.owner_profile_id)
            
            self._save_data()
            return script
        except Exception as e:
            frame.status = GenerationStatus.FAILED
            self._save_data()
            raise e

    def _frame_material_paths(self, script: Script, frame: StoryboardFrame) -> List[str]:
        from ..reference_materials import materialize_image, reference_context
        from ...utils.managed_media_root import ManagedMediaRoot
        paths = []
        for reference in frame.workbench_material_references:
            source, _ = self._resolve_asset_library_reference(script, reference)
            if source.startswith(("http://", "https://")) or is_object_key(source):
                paths.append(source)
                continue
            material = materialize_image(script.owner_profile_id, source, output_root=self.output_root,
                                         context=reference_context(reference, script.owner_profile_id, output_root=self.output_root))
            paths.append(str(ManagedMediaRoot(self.output_root).resolve(material["storage_key"])))
        return paths

    def generate_storyboard_candidate(
        self,
        script_id: str,
        frame_id: str,
        prompt: str,
        negative_prompt: Optional[str] = None,
        context_token: Optional[str] = None,
    ) -> str:
        """Render an isolated frame candidate for a first/last-frame slot.

        This deliberately does not call ``generate_storyboard_render``: that
        method owns the Storyboard image and updates ``image_url`` and
        ``rendered_image_url``. A last-frame candidate is a video input and
        must never replace the Storyboard's canonical first frame.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        source = next((f for f in script.frames if f.id == frame_id), None)
        if not source:
            raise ValueError(f"Frame {frame_id} not found")
        if not prompt.strip() or not context_token or context_token != self.storyboard_candidate_preview_token(
            script_id, frame_id, prompt, negative_prompt
        ):
            raise ValueError("Storyboard candidate preview is missing or outdated")
        resolved = self.resolve_project_assets(script)
        scene = next((s for s in resolved["scenes"] if s.id == source.scene_id), None)
        candidate = copy.deepcopy(source)
        candidate.id = f"{source.id}_candidate_{uuid.uuid4().hex[:8]}"
        candidate.rendered_image_asset = None
        candidate.image_url = None
        candidate.rendered_image_url = None
        from .assets import ASPECT_RATIO_TO_SIZE
        series = self.series_store.get(script.series_id) if script.series_id else None
        model = series.model_settings.i2i_model if series else script.model_settings.i2i_model
        supplemental_ref_image_paths = [
            (resolve_studio_reference(item.url, script.owner_profile_id, output_root=self.output_root)
             if item.url.startswith("/studio/media/") else item.url)
            for item in candidate.reference_package.references
            if item.url and item.kind != "reference_video"
        ] if candidate.reference_package.confirmed else []
        supplemental_ref_image_paths += self._frame_material_paths(script, source)
        prompt = self._reference_semantic_prompt(script, prompt, source.workbench_material_references)
        self.storyboard_generator.generate_frame(
            candidate,
            resolved["characters"],
            scene,
            supplemental_ref_image_paths=supplemental_ref_image_paths,
            prompt=prompt,
            negative_prompt=negative_prompt,
            batch_size=1,
            size=ASPECT_RATIO_TO_SIZE.get(script.model_settings.storyboard_aspect_ratio, "1024*576"),
            model_name=model,
            preserve_prompt=True,
            output_dir=self._owner_output_dir(script, "storyboard"),
        )
        self._register_storyboard_frame_media(candidate, script.owner_profile_id)
        selected = candidate.rendered_image_asset.selected_id if candidate.rendered_image_asset else None
        variant = next((v for v in (candidate.rendered_image_asset.variants if candidate.rendered_image_asset else []) if v.id == selected), None)
        if not variant:
            raise RuntimeError("Storyboard candidate render returned no image")
        return image_variant_storage_key(variant)

    def preview_storyboard_candidate_prompt(self, script_id: str, frame_id: str, prompt: str,
                                            slot: str = "first") -> str:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")
        if not prompt.strip():
            raise ValueError("Storyboard prompt cannot be empty")
        _, visual_issues = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        if visual_issues:
            raise ValueError("Storyboard asset visual source changed; review references: " + ", ".join(visual_issues))
        from .micro_expression import frame_static_expression_descriptions
        static_states = frame_static_expression_descriptions(frame.micro_expression_timing, slot)
        self._validate_reference_visual_projection(script, frame)
        scene = self._storyboard_scene_asset(script, frame)
        revision, design = self._confirmed_scene_design(scene)
        scene_parts = []
        baseline = design.get("asset_baseline") if isinstance(design, dict) else None
        if scene:
            scene_parts.append(f"场景：{scene.name}" if isinstance(baseline, dict) and baseline.get("scene_identity")
                               else f"场景：{scene.name}。{scene.description}")
        if revision is not None:
            if isinstance(baseline, dict) and baseline.get("scene_identity"):
                for key, label in (("scene_identity", "场景资产基线"), ("location_type", "地点类型"),
                                   ("fixed_geometry", "固定结构"), ("fixed_landmarks", "固定地标"),
                                   ("materials", "材质"), ("environment", "环境"),
                                   ("time_baseline", "默认时间"), ("lighting_baseline", "世界光影"),
                                   ("composition_tendency", "构图倾向"),
                                   ("reusable_constraints", "复用约束")):
                    value = baseline.get(key)
                    if isinstance(value, list):
                        value = "、".join(item for item in value if isinstance(item, str) and item.strip())
                    if isinstance(value, str) and value.strip():
                        scene_parts.append(f"{label}：{value.strip()}")
            for key, label in (
                (("style", "场景风格"), ("ambient_lighting", "环境光"),
                 ("reference_viewpoint", "基础视角"), ("reference_framing", "占位与深度"))
                if isinstance(baseline, dict) and baseline.get("scene_identity") else
                (("visual_notes", "空间与内容"), ("style", "场景风格"),
                 ("ambient_lighting", "环境光"), ("reference_viewpoint", "基础视角"),
                 ("reference_framing", "占位与深度"))
            ):
                value = design.get(key)
                if isinstance(value, str) and value.strip():
                    scene_parts.append(f"{label}：{value.strip()}")
            constraints = design.get("visual_constraints")
            if isinstance(constraints, dict):
                light_names = {"front": "正面光", "back": "背面光", "side": "侧面光",
                               "top": "顶部光", "bottom": "底部光", "mixed": "混合光"}
                direction = constraints.get("key_light_direction")
                if direction in light_names:
                    scene_parts.append(f"主光方向：{light_names[direction]}")
        reference_clauses = reference_projection_prompt_clauses(frame.reference_visual_projection, frame, scene)
        asset_visual_context, _ = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
        additions = [item for item in [*scene_parts, *reference_clauses] if item and item not in prompt]
        if asset_visual_context and asset_visual_context not in prompt:
            additions.append("已确认资产外观：\n" + asset_visual_context)
        if static_states:
            label = "首帧静态表情" if slot == "first" else "尾帧静态表情"
            clause = f"{label}：{'；'.join(static_states)}"
            if clause not in prompt:
                additions.append(clause)
        return self._reference_semantic_prompt(script, "\n".join([prompt.strip(), *additions]), frame.workbench_material_references)

    def storyboard_candidate_preview_token(
        self, script_id: str, frame_id: str, prompt: str, negative_prompt: Optional[str]
    ) -> str:
        """Bind the candidate's complete visible text to its current frame and assets."""
        import hashlib

        payload = json.dumps(
            [self.storyboard_render_context_token(script_id, frame_id), prompt, negative_prompt or ""],
            ensure_ascii=False, separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    def generate_video(self, script_id: str) -> Script:
        """Step 4: Generate video clips."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        script = self.video_generator.generate_video(script)
        self._save_data()
        return script

    def create_video_task(self, script_id: str, image_url: str, prompt: str, duration: int = 5, seed: int = None, resolution: str = "720p", generate_audio: bool = False, audio_url: str = None, prompt_extend: bool = True, negative_prompt: str = None, model: str = "wan2.7-i2v", frame_id: str = None, shot_type: str = "single", generation_mode: str = "i2v", reference_video_urls: list = None, reference_image_urls: list = None, ratio: str = None, watermark: Optional[bool] = None, mode: str = None, sound: str = None, cfg_scale: float = None, vidu_audio: bool = None, movement_amplitude: str = None, workbench_tab: Optional[str] = None, pose_reference_variant_ids: Optional[Dict[str, List[str]]] = None, director_snapshot_media_id: Optional[str] = None, last_frame_url: Optional[str] = None, last_frame_media_id: Optional[str] = None, reference_asset_inputs: Optional[List[VideoReferenceIdentity]] = None) -> Tuple[Script, str]:
        """Creates a new video generation task."""
        script = self.get_script(script_id)
        if not script:
            raise ValueError("Script not found")
        frame = next((item for item in script.frames if item.id == frame_id), None) if frame_id else None
        if frame:
            _, visual_issues = self._shot_asset_visual_context(script, frame, self.resolve_project_assets(script))
            if visual_issues:
                raise ValueError("Shot asset visual source changed; review references: " + ", ".join(visual_issues))
        validated_reference_inputs: List[VideoReferenceIdentity] = []
        if reference_asset_inputs is not None:
            submitted_urls = reference_image_urls or []
            if generation_mode != "r2v" or len(reference_asset_inputs) != len(submitted_urls):
                raise ValueError("Reference asset identities must match the ordered R2V image list")
            available = {
                (entry.asset_type, entry.asset_id): entry
                for entry in self.get_asset_reference_index(script_id, scope="project").assets
            }
            for identity, submitted_url in zip(reference_asset_inputs, submitted_urls):
                entry = available.get((identity.asset_type, identity.asset_id))
                variant = next((item for item in entry.variants if item.id == identity.variant_id), None) if entry else None
                if variant is None:
                    raise ValueError("Reference asset variant changed; review references")
                stored_key = image_variant_storage_key(variant)
                if not stored_key or (identity.media_id is not None and identity.media_id != variant.media_id):
                    raise ValueError("Reference asset media changed; review references")
                try:
                    submitted_key = resolve_studio_reference(
                        submitted_url, script.owner_profile_id, output_root=self.output_root,
                    )
                    expected_key = resolve_studio_reference(
                        stored_key, script.owner_profile_id, output_root=self.output_root,
                    )
                except ValueError as exc:
                    raise ValueError("Reference asset media unavailable; review references") from exc
                if submitted_key != expected_key:
                    raise ValueError("Reference asset media changed; review references")
                validated_reference_inputs.append(VideoReferenceIdentity(
                    asset_type=identity.asset_type, asset_id=identity.asset_id,
                    variant_id=identity.variant_id, media_id=variant.media_id,
                    storage_key=stored_key,
                ))
        if frame and generation_mode == "r2v" and model != "wan2.6-r2v":
            material_paths = self._frame_material_paths(script, frame)
            prompt = self._reference_semantic_prompt(script, prompt, frame.workbench_material_references)
            reference_image_urls = list(reference_image_urls or []) + material_paths
            for reference, path in zip(frame.workbench_material_references, material_paths):
                validated_reference_inputs.append(VideoReferenceIdentity(
                    asset_type=reference.asset_type, asset_id=reference.asset_id,
                    variant_id=reference.variant_id, storage_key=path,
                ))
        prompt_warning = None
        if (frame and frame.workbench_prompt_is_optimized and frame.workbench_visual_source_hash
                and frame.workbench_visual_source_hash != self._workbench_visual_source_hash(script, frame)):
            prompt_warning = "完整优化稿基于旧版镜头字段；本次仍按当前镜头设置提交，如需完全匹配请重新优化。"
            logger.warning(
                "Submitting video task with stale optimized prompt: script=%s frame=%s",
                script_id, frame_id,
            )
        
        task_id = str(uuid.uuid4())
        
        if model and model.startswith("uniart/minimax-h3"):
            if seed is not None:
                raise ValueError("H3 V2 does not support seed")

        # Accept the H3 client alias at the boundary; persist the existing
        # storyboard mode so frame history and reference identity keep one owner.
        if generation_mode == "f2v":
            if not (model and model.startswith("uniart/minimax-h3") and model != "uniart/minimax-h3-ir"):
                raise ValueError("Studio f2v alias requires an H3 V2 model")
            generation_mode = "first_last_frame"
        if last_frame_url and generation_mode != "first_last_frame":
            raise ValueError("Last frame requires first/last-frame mode")

        # If R2V mode is selected, use the appropriate R2V model
        from ...models.nsfw_new_one import WAN_IDS
        is_nsfw_wan = model in WAN_IDS
        is_uniart_video = bool(model and model.startswith("uniart/"))
        if generation_mode not in ("t2v", "i2v", "first_last_frame", "r2v"):
            raise ValueError(f"Unsupported video generation mode: {generation_mode}")
        if generation_mode == "first_last_frame":
            if not image_url or not last_frame_url:
                raise ValueError("First/last-frame video requires both first and last frame images")
            if image_url == last_frame_url:
                raise ValueError("First and last frame images must be different")
            if not is_uniart_video:
                raise ValueError("First/last-frame mode is currently supported by UniArt Seedance and MiniMax H3")
        if generation_mode == "t2v" and (image_url or last_frame_url):
            raise ValueError("Text-to-video cannot accept first/last frame images")
        if generation_mode == "r2v" and not (is_uniart_video or is_nsfw_wan):
            # Skip auto-switch if user already selected an R2V model directly
            if not (model and model.endswith("-r2v")):
                if model and model.startswith("happyhorse-"):
                    model = "happyhorse-1.1-r2v"
                elif model and model.startswith("wan2.7-"):
                    model = "wan2.7-r2v"
                elif model and model.startswith("kling"):
                    model = "kling-v3-r2v"
                elif model and model.startswith("pixverse"):
                    model = "pixverse-c1-r2v"
                elif model and model.startswith("vidu"):
                    model = "viduq3-pro-r2v"
                elif model and model.startswith("seedance"):
                    model = "seedance-2.0-r2v"
                else:
                    model = "wan2.7-r2v"

        # Defensive guard against model⇄mode⇄refs mismatch. Every R2V
        # model needs reference inputs; without them the underlying
        # provider call raises mid-generation, the BG task crashes,
        # and the user sees nothing but a spinner. Catch the
        # inconsistency at task-creation time so the frontend gets a
        # clean 400 instead of a permanently-failed task.
        #
        # Originally we only checked wan2.7-r2v / wan2.6-r2v (the
        # first reported case). Production added happyhorse-1.0-r2v,
        # kling-v3-r2v, pixverse-c1-r2v, pixverse-v5.6-r2v,
        # viduq3-pro-r2v, viduq3-turbo-r2v — all need refs too. We
        # now match on the "-r2v" suffix so new R2V families inherit
        # the check automatically. Only wan2.6-r2v (legacy) takes
        # video refs; everything else takes image refs.
        if is_nsfw_wan:
            if generation_mode not in ("r2v", "i2v", "t2v"):
                raise ValueError("Unsupported Wan 3.0 generation mode")
            if reference_video_urls or audio_url or generate_audio:
                raise ValueError("Wan 3.0 accepts image references only")
            if generation_mode == "r2v" and not reference_image_urls:
                raise ValueError("Wan 3.0 reference-to-video requires images")
            if generation_mode == "i2v" and not image_url:
                raise ValueError("Wan 3.0 image-to-video requires an input image")
            if generation_mode == "t2v" and (image_url or reference_image_urls):
                raise ValueError("Wan 3.0 text-to-video cannot accept images")
            if len(reference_image_urls or []) + bool(image_url) > 10:
                raise ValueError("Wan 3.0 accepts at most 10 reference images")
            reference_image_urls = [resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root) for ref in reference_image_urls or []]
            if image_url:
                image_url = resolve_studio_reference(image_url, script.owner_profile_id, output_root=self.output_root)
        if is_uniart_video:
            references = (reference_image_urls or []) + (reference_video_urls or [])
            if generation_mode == "r2v" and not references and not audio_url:
                raise ValueError("Reference-to-video requires image, video or audio references")
            if generation_mode not in ("r2v", "i2v", "t2v", "first_last_frame"):
                raise ValueError("Unsupported Studio UniArt generation mode")
            if generation_mode != "r2v" and references:
                raise ValueError("Reference lists require reference-to-video mode")
            if generation_mode == "r2v" and image_url:
                raise ValueError("Use the ordered reference list instead of an additional input image")
            if generation_mode == "i2v" and not image_url:
                raise ValueError("Image-to-video requires an input image")
            if generation_mode == "first_last_frame" and (not image_url or not last_frame_url):
                raise ValueError("First/last-frame video requires both frame images")
            if generation_mode in ("i2v", "first_last_frame") and audio_url:
                raise ValueError("Audio references require reference-to-video mode")
            if generation_mode == "t2v" and (image_url or audio_url):
                raise ValueError("Text-to-video cannot accept media references")
            if "minimax-h3" in model.lower() and len(reference_image_urls or []) > 9:
                raise ValueError("MiniMax H3 accepts at most 9 reference images per video request")
            reference_image_urls = [resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root) for ref in reference_image_urls or []]
            reference_video_urls = [resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root) for ref in reference_video_urls or []]
            if image_url:
                image_url = resolve_studio_reference(image_url, script.owner_profile_id, output_root=self.output_root)
            if last_frame_url:
                last_frame_url = resolve_studio_reference(last_frame_url, script.owner_profile_id, output_root=self.output_root)
            if audio_url:
                audio_url = resolve_studio_reference(audio_url, script.owner_profile_id, output_root=self.output_root)

        is_r2v_model = isinstance(model, str) and model.endswith("-r2v")
        if is_r2v_model:
            needs_video_refs = model == "wan2.6-r2v"
            refs = (
                (reference_video_urls or []) if needs_video_refs
                else (reference_image_urls or [])
            )
            if not refs:
                kind = "video" if needs_video_refs else "image"
                raise ValueError(
                    f"Model '{model}' is reference-to-video and requires {kind} references, "
                    f"but none were provided. Attach reference {kind}s (use @ in the prompt "
                    "to reference characters / scenes / props) or switch to an I2V model "
                    "(e.g. wan2.7-i2v)."
                )

        # Snapshot the input image to ensure consistency
        snapshot_url = image_url
        try:
            # Resolve source path
            if image_url and not image_url.startswith("http"):
                # Assume relative to output dir
                src_path = self._local_output_path(image_url)
                if os.path.exists(src_path) and os.path.isfile(src_path):
                    # Create snapshot dir
                    snapshot_dir = self._owner_output_dir(script, "video_inputs")
                    os.makedirs(snapshot_dir, exist_ok=True)

                    # Define snapshot path
                    ext = os.path.splitext(os.path.basename(image_url))[1] or ".png"
                    _validate_safe_id(task_id, "task_id")
                    snapshot_filename = f"{task_id}{ext}"
                    snapshot_path = _safe_resolve_path(snapshot_dir, snapshot_filename)
                    
                    # Copy file
                    import shutil
                    shutil.copy2(src_path, snapshot_path)
                    
                    # Update URL to relative path
                    snapshot_url = os.path.relpath(snapshot_path, self.output_root)
        except Exception as e:
            logger.error(f"Failed to snapshot input image: {e}")
            # Fallback to original URL

        # Enrich prompt with dialogue cue when a frame has dialogue text.
        # This gives the video model explicit mouth-movement instructions.
        if frame_id and prompt:
            frame = next((f for f in script.frames if f.id == frame_id), None)
            if frame:
                from .prompt_assembly import enrich_prompt_with_dialogue
                prompt = enrich_prompt_with_dialogue(prompt, frame)

        source_frame = next((item for item in script.frames if item.id == frame_id), None) if frame_id else None
        input_media_id = None
        effective_last_frame_media_id = last_frame_media_id
        reference_media_ids: List[str] = []
        storyboard_reference_revision = None
        if source_frame:
            package = source_frame.reference_package
            storyboard_reference_revision = package.revision
            asset_revision_pins = (package.asset_revision_pins if package.confirmed
                                   else self._pin_frame_assets(script, source_frame))
            reference_media_ids.extend(item for item in (
                package.first_frame_media_id,
                package.last_frame_media_id,
                *(ref.media_id for ref in package.references),
            ) if item)
            rendered = source_frame.rendered_image_asset
            selected_id = rendered.selected_id if rendered else None
            selected = next((item for item in (rendered.variants if rendered else []) if item.id == selected_id), None)
            input_media_id = selected.media_id if selected else None
            effective_last_frame_media_id = effective_last_frame_media_id or package.last_frame_media_id
        else:
            asset_revision_pins = []

        reference_media_ids.extend(
            item.media_id for item in validated_reference_inputs if item.media_id
        )

        consistency_manifest = (
            self._build_consistency_manifest(script, source_frame, prompt=prompt)
            if source_frame else None
        )
        if source_frame and consistency_manifest:
            source_frame.consistency_manifest = consistency_manifest.model_copy(deep=True)

        task = VideoTask(
            id=task_id,
            project_id=script_id,
            owner_user_id=script.owner_user_id,
            owner_profile_id=script.owner_profile_id,
            frame_id=frame_id,
            pose_reference_variant_ids={
                key: list(value)
                for key, value in (pose_reference_variant_ids or {}).items()
                if isinstance(key, str) and isinstance(value, list)
            },
            director_snapshot_media_id=(
                director_snapshot_media_id.strip()
                if isinstance(director_snapshot_media_id, str) and director_snapshot_media_id.strip()
                else None
            ),
            image_url=snapshot_url,
            last_frame_url=last_frame_url,
            last_frame_media_id=effective_last_frame_media_id,
            input_media_id=input_media_id,
            prompt=prompt,
            warning=prompt_warning,
            status="pending",
            duration=duration,
            seed=seed,
            resolution=resolution,
            generate_audio=generate_audio,
            audio_url=audio_url,
            prompt_extend=prompt_extend,
            negative_prompt=negative_prompt,
            model=model,
            shot_type=shot_type,
            generation_mode=generation_mode,
            reference_video_urls=reference_video_urls or [],
            reference_media_ids=list(dict.fromkeys(reference_media_ids)),
            reference_asset_inputs=validated_reference_inputs,
            consistency_manifest=consistency_manifest.model_copy(deep=True) if consistency_manifest else None,
            storyboard_reference_revision=storyboard_reference_revision,
            reference_image_urls=reference_image_urls or [],
            ratio=ratio,
            watermark=watermark,
            mode=mode,
            sound=sound,
            cfg_scale=cfg_scale,
            vidu_audio=vidu_audio,
            movement_amplitude=movement_amplitude,
            workbench_tab=workbench_tab,
            created_at=time.time()
        )

        if not script.video_tasks:
            script.video_tasks = []
        script.video_tasks.append(task)

        self._save_data()
        return script, task_id

    def extract_last_frame(self, script_id: str, frame_id: str, video_task_id: str) -> Script:
        """Extract the last frame from a video task and add it as a variant of the frame's rendered_image_asset."""
        from .models import ImageVariant, ImageAsset

        script = self.get_script(script_id)
        if not script:
            raise ValueError("Script not found")

        frame_index = next((i for i, item in enumerate(script.frames) if item.id == frame_id), -1)
        if frame_index < 0:
            raise ValueError("Frame not found")
        if frame_index == 0:
            raise ValueError("First frame has no previous shot")
        frame = script.frames[frame_index]
        previous_frame = script.frames[frame_index - 1]
        if previous_frame.selected_video_id != video_task_id:
            raise ValueError("Video task is not the previous shot's selected video")

        # Find the video task
        video_task = next((t for t in script.video_tasks if t.id == video_task_id), None)
        if (not video_task or video_task.frame_id != previous_frame.id
                or video_task.status != "completed" or not video_task.video_url):
            raise ValueError("Video task not found or not completed")

        # Resolve video path (managed output/ files, temp downloads, or URLs)
        video_path = video_task.video_url
        if video_path.startswith("http"):
            # Download to temp file first
            video_path = self._download_temp_image(video_path)
        elif video_path.startswith("/"):
            # Legacy absolute path: must stay inside the managed output/ tree
            resolved = os.path.realpath(video_path)
            out_base = os.path.realpath(self.output_root)
            if not resolved.startswith(out_base + os.sep):
                raise ValueError(f"Video path outside managed output directory: {video_task.video_url}")
            video_path = resolved
        else:
            video_path = self._local_output_path(video_path)

        if not os.path.exists(video_path):
            raise ValueError(f"Video file not found: {video_path}")

        # Extract last frame using FFmpeg
        ffmpeg_path = get_ffmpeg_path()
        if not ffmpeg_path:
            raise RuntimeError("FFmpeg is required for frame extraction but was not found.")

        output_dir = self._owner_output_dir(script, "storyboard")
        os.makedirs(output_dir, exist_ok=True)
        # Use the store-backed frame.id (identical to the request frame_id by
        # the lookup above) so the ffmpeg arg carries no request-parameter taint.
        safe_frame_id = _validate_safe_id(frame.id, "frame_id")
        output_filename = f"frame_{safe_frame_id}_lastframe_{uuid.uuid4().hex[:8]}.jpg"
        output_path = _safe_resolve_path(output_dir, output_filename)

        cmd = [
            ffmpeg_path, "-sseof", "-0.1",
            "-i", video_path,
            "-frames:v", "1",
            "-q:v", "2",
            "-y", output_path
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                raise RuntimeError(f"FFmpeg error: {result.stderr}")
        except subprocess.TimeoutExpired:
            raise RuntimeError("FFmpeg frame extraction timed out")

        if not os.path.exists(output_path):
            raise RuntimeError("Failed to extract last frame from video")

        # Upload to OSS if configured
        from ...utils.oss_utils import OSSImageUploader
        uploader = OSSImageUploader()
        oss_url = uploader.upload_image(output_path, output_root=self.output_root)
        image_url = oss_url if oss_url else os.path.relpath(output_path, self.output_root)

        # Create new variant
        variant = ImageVariant(
            id=str(uuid.uuid4()),
            url=image_url,
            storage_key=os.path.relpath(output_path, self.output_root),
            prompt_used="Extracted last frame from video",
            is_uploaded_source=True,
            upload_type="image",
            source_origin="upload",
        )

        # Initialize rendered_image_asset if needed
        if not frame.rendered_image_asset:
            frame.rendered_image_asset = ImageAsset()

        frame.rendered_image_asset.variants.append(variant)
        frame.rendered_image_asset.selected_id = variant.id
        self._register_storyboard_frame_media(frame, script.owner_profile_id)
        # Also update rendered_image_url so VideoCreator can pick it up
        frame.rendered_image_url = variant.storage_key

        script.updated_at = time.time()
        self._save_data()
        return script

    def upload_frame_image(self, script_id: str, frame_id: str, image_path: str) -> Script:
        """Upload an image as a variant of the frame's rendered_image_asset."""
        from .models import ImageVariant, ImageAsset

        # Validate that image_path is inside the output directory
        safe_path = self._local_output_path(os.path.relpath(image_path, self.output_root) if os.path.isabs(image_path) else image_path)

        script = self.get_script(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")

        # Upload to OSS if configured
        from ...utils.oss_utils import OSSImageUploader
        uploader = OSSImageUploader()
        oss_url = uploader.upload_image(safe_path, output_root=self.output_root)
        image_url = oss_url if oss_url else os.path.relpath(safe_path, self.output_root)

        # Create new variant
        variant = ImageVariant(
            id=str(uuid.uuid4()),
            url=image_url,
            prompt_used="User uploaded image",
            is_uploaded_source=True,
            upload_type="image",
            source_origin="upload",
        )

        if not frame.rendered_image_asset:
            frame.rendered_image_asset = ImageAsset()

        frame.rendered_image_asset.variants.append(variant)
        frame.rendered_image_asset.selected_id = variant.id
        self._register_storyboard_frame_media(frame, script.owner_profile_id)
        # Also update rendered_image_url so VideoCreator can pick it up
        frame.rendered_image_url = image_url

        script.updated_at = time.time()
        self._save_data()
        return script

    def _download_temp_image(self, url: str) -> str:
        """Downloads an image to a temporary file."""
        import requests
        import tempfile
        
        # If it's a local file path (relative to output)
        if not url.startswith("http"):
            local_path = self._local_output_path(url)
            if os.path.exists(local_path):
                return local_path
                
        # Download from URL
        try:
            response = requests.get(url, stream=True)
            response.raise_for_status()
            
            # Create temp file
            fd, path = tempfile.mkstemp(suffix=".png")
            with os.fdopen(fd, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
            return path
        except Exception as e:
            logger.error(f"Failed to download image: {e}")
            raise
    def select_video_for_frame(self, script_id: str, frame_id: str, video_id: str) -> Script:
        """Manual select: user pins this video as the active take.

        Sets is_video_pinned=True so subsequent auto_select_latest_video
        calls (fired by polling completion) skip this frame and don't
        overwrite the user's hand-picked choice.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")

        video = next((v for v in script.video_tasks if v.id == video_id), None)
        if not video:
            raise ValueError("Video task not found")

        previous_video_id = frame.selected_video_id
        frame.selected_video_id = video_id
        frame.video_url = video.video_url
        frame.is_video_pinned = True
        self._sync_assembly_selected_take(script, frame_id, previous_video_id, video_id)

        self._save_data()
        return script

    def auto_select_latest_video(self, script_id: str, frame_id: str) -> Script:
        """Auto select: pick the latest completed video task for this frame.

        Idempotent. Skips the update entirely if the frame is pinned by the
        user (is_video_pinned=True). Called by the frontend on every task
        completion poll — the pin check is what makes latest-wins respect
        user intent.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")

        if frame.is_video_pinned:
            return script  # user has manually pinned — don't overwrite

        # Latest completed task wins. VideoTask carries created_at
        # (default_factory=time.time); we use it as the "completion order"
        # proxy. Backend doesn't track per-task completion time, but tasks
        # in the same batch are queued at roughly the same created_at and
        # complete in arrival order — close enough for "show me what just
        # came out" UX.
        frame_tasks = [
            t for t in script.video_tasks
            if t.frame_id == frame_id
            and t.status == GenerationStatus.COMPLETED
            and t.video_url
        ]
        if not frame_tasks:
            return script  # nothing to select yet

        latest = max(frame_tasks, key=lambda t: getattr(t, "created_at", 0) or 0)
        if frame.selected_video_id == latest.id and frame.video_url == latest.video_url:
            return script  # already selected — no-op

        previous_video_id = frame.selected_video_id
        frame.selected_video_id = latest.id
        frame.video_url = latest.video_url
        self._sync_assembly_selected_take(script, frame_id, previous_video_id, latest.id)
        # is_video_pinned stays False — this is an auto-select

        self._save_data()
        return script

    def _sync_assembly_selected_take(self, script: Script, frame_id: str,
                                     previous_id: Optional[str], selected_id: str) -> None:
        """Keep clips following the previous frame take in sync with selection.

        Explicit clips using a different take retain their editorial choice.
        Revision changes also invalidate renders compiled from the old plan.
        """
        if not previous_id or previous_id == selected_id:
            return
        with self._save_lock:
            resources = [script] + [series for series in self.series_store.values()
                if series.owner_profile_id == script.owner_profile_id]
            series_changed = False
            for resource in resources:
                plan = getattr(resource, "assembly_plan", None)
                if plan is None:
                    continue
                updated = plan.model_copy(deep=True)
                changed = False
                for lane in updated.lanes:
                    if lane.kind != "video":
                        continue
                    for clip in lane.clips:
                        project_id = clip.source_project_id or clip.source_episode_id
                        if (project_id == script.id and clip.source_frame_id == frame_id
                                and clip.source_task_id == previous_id):
                            clip.source_task_id = selected_id
                            changed = True
                if changed:
                    updated.revision += 1
                    resource.assembly_plan = updated
                    resource.updated_at = time.time()
                    series_changed = series_changed or resource is not script
            if series_changed:
                self._save_series_data_unlocked()

    def unpin_video(self, script_id: str, frame_id: str) -> Script:
        """Clear the manual pin so auto_select_latest_video resumes.

        Intentionally does NOT touch selected_video_id or video_url — the
        user keeps seeing the same take until the next generation runs
        and auto_select picks a newer one.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")

        if not frame.is_video_pinned:
            return script  # already unpinned — no-op

        frame.is_video_pinned = False
        self._save_data()
        return script

    def _resolve_media_path(self, url: str, suffix: str = "") -> Optional[str]:
        """Resolve a media URL to a local file path.

        Handles three cases:
        1. Local relative path (e.g. 'video/xxx.mp4') → resolve under output/
        2. OSS object key (e.g. 'lumenx/videos/xxx.mp4') → sign URL then download
        3. Full HTTP URL → download directly
        """
        if not url:
            return None

        # Case 1: Try as local path first
        if not url.startswith("http"):
            local_path = self._local_output_path(url)
            if os.path.exists(local_path):
                return local_path
            # Not found locally — might be an OSS object key
            if is_object_key(url):
                from ...utils.oss_utils import OSSImageUploader
                uploader = OSSImageUploader()
                if uploader.is_configured:
                    url = uploader.sign_url_for_api(url)
                else:
                    logger.error(f"[DUB] File not local and OSS not configured: {url}")
                    return None
            else:
                return None

        # Case 2 & 3: Download from HTTP URL
        import hashlib
        url_hash = hashlib.md5(url.split("?")[0].encode()).hexdigest()[:12]
        cache_dir = os.path.join(self.output_root, "cache")
        os.makedirs(cache_dir, exist_ok=True)
        cached = os.path.join(cache_dir, f"{url_hash}{suffix}")
        if os.path.exists(cached) and os.path.getsize(cached) > 0:
            return cached
        try:
            import requests
            resp = requests.get(url, stream=True, timeout=60)
            resp.raise_for_status()
            with open(cached, "wb") as f:
                for chunk in resp.iter_content(chunk_size=65536):
                    f.write(chunk)
            logger.info(f"[DUB] Downloaded remote media -> {cached}")
            return cached
        except Exception as e:
            logger.error(f"[DUB] Failed to download media: {e}")
            if os.path.exists(cached):
                os.remove(cached)
            return None

    def _warmup_demucs_model(self):
        """Pre-download htdemucs model at startup so first dub request is fast."""
        try:
            from demucs.pretrained import get_model
            get_model("htdemucs")
            logger.info("[DUB] Demucs htdemucs model ready")
            self._demucs_ready.set()
        except Exception as e:
            self._demucs_error = str(e)
            self._demucs_ready.set()
            logger.warning(f"[DUB] Demucs model warmup failed: {e}")

    def _separate_background_audio(self, video_path: str, work_dir: str) -> Optional[str]:
        """Extract audio from video and separate background (no_vocals) using Demucs.

        Returns the path to the background audio WAV file, or None if
        separation fails (caller falls back to simple replacement).
        """
        ffmpeg_path = get_ffmpeg_path()
        extracted_audio = os.path.join(work_dir, "original_audio.wav")

        # Step 1: Extract audio from video
        extract_cmd = [
            ffmpeg_path, "-y",
            "-i", video_path,
            "-vn", "-acodec", "pcm_s16le", "-ar", "44100", "-ac", "2",
            extracted_audio,
        ]
        try:
            result = subprocess.run(extract_cmd, capture_output=True, timeout=30)
            if result.returncode != 0 or not os.path.exists(extracted_audio):
                logger.warning("[DUB] No audio track in source video, skipping separation")
                return None
        except Exception as e:
            logger.warning(f"[DUB] Audio extraction failed: {e}")
            return None

        # Check if extracted audio has any content (some videos are silent)
        if os.path.getsize(extracted_audio) < 1000:
            logger.info("[DUB] Source video has negligible audio, skipping separation")
            return None

        # Step 2: Run Demucs separation (two-stems: vocals + no_vocals)
        # Wait for background model warmup to finish (avoids duplicate download)
        if not self._demucs_ready.wait(timeout=120):
            raise RuntimeError("Demucs 模型正在下载中（首次约需30秒），请稍后重试。")

        try:
            import demucs.separate
            demucs.separate.main([
                "--two-stems", "vocals",
                "-n", "htdemucs",
                "--out", work_dir,
                extracted_audio,
            ])
        except Exception as e:
            logger.warning(f"[DUB] Demucs separation failed: {e}, falling back to simple replacement")
            return None

        # Demucs outputs to: {work_dir}/htdemucs/original_audio/no_vocals.wav
        bg_path = os.path.join(work_dir, "htdemucs", "original_audio", "no_vocals.wav")
        if not os.path.exists(bg_path):
            # Try alternate path structures
            for root, dirs, files in os.walk(work_dir):
                if "no_vocals.wav" in files:
                    bg_path = os.path.join(root, "no_vocals.wav")
                    break

        if os.path.exists(bg_path):
            logger.info(f"[DUB] Background audio separated successfully: {bg_path}")
            return bg_path

        logger.warning("[DUB] Demucs output not found, falling back to simple replacement")
        return None

    def _ensure_bg_audio_cached(self, frame, video_path: str, video_url: str) -> Optional[str]:
        """Ensure background audio is separated and cached for this frame's video.

        Returns absolute path to bg audio WAV, or None if video has no audio.
        Caches result to output/audio/bg_{frame_id}.wav — only re-runs Demucs
        if video source changed.
        """
        if frame.bg_audio_url and frame.bg_audio_source_video == video_url:
            cached_path = self._local_output_path(frame.bg_audio_url)
            if os.path.exists(cached_path):
                logger.info(f"[DUB] Background audio cache hit: {frame.bg_audio_url}")
                return cached_path

        import tempfile
        import shutil
        work_dir = tempfile.mkdtemp(prefix="demucs_")
        try:
            bg_path = self._separate_background_audio(video_path, work_dir)
            if not bg_path:
                frame.bg_audio_url = None
                frame.bg_audio_source_video = video_url
                return None

            cache_filename = f"bg_{frame.id}.wav"
            cache_path = _safe_resolve_path(os.path.join(self.output_root, "audio"), cache_filename)
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            shutil.copy2(bg_path, cache_path)

            frame.bg_audio_url = f"audio/{cache_filename}"
            frame.bg_audio_source_video = video_url
            logger.info(f"[DUB] Background audio cached: {cache_filename}")
            return cache_path
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def preview_dub(self, script_id: str, frame_id: str, video_task_id: str, offset_ms: int = 0) -> "Script":
        """Generate a preview dubbed video (Demucs cached + fast adelay+amix+mux).

        Replaces any existing preview_video_url (lazy cleanup).
        Does NOT touch dubbed_video_url.
        """
        _validate_safe_id(script_id, "script_id")
        # Force numeric type so the adelay filter string is provably shell-safe.
        offset_ms = int(offset_ms)
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")

        if not frame.audio_url:
            raise ValueError("Frame has no TTS audio (audio_url). Generate dialogue audio first.")

        video_task = next((t for t in script.video_tasks if t.id == video_task_id), None)
        if not video_task or not video_task.video_url:
            raise ValueError(f"Video task {video_task_id} not found or has no video_url")

        ffmpeg_path = get_ffmpeg_path()
        if not ffmpeg_path:
            raise RuntimeError("FFmpeg is required for audio dubbing but was not found.")

        video_path = self._resolve_media_path(video_task.video_url, suffix=".mp4")
        tts_path = self._resolve_media_path(frame.audio_url, suffix=".mp3")

        if not video_path or not os.path.exists(video_path):
            raise ValueError(f"Video file not found: {video_task.video_url}")
        if not tts_path or not os.path.exists(tts_path):
            raise ValueError(f"Audio file not found: {frame.audio_url}")
        if os.path.getsize(tts_path) < 1000:
            raise ValueError("TTS audio file is invalid or empty. Please regenerate dialogue audio.")

        # Delete old preview (lazy cleanup)
        if frame.preview_video_url:
            old_preview = self._local_output_path(frame.preview_video_url)
            if os.path.exists(old_preview):
                try:
                    os.remove(old_preview)
                except OSError:
                    pass

        # frame.id comes from the store (== frame_id), keeping ffmpeg args taint-free.
        output_filename = f"preview_{frame.id}_{int(time.time())}.mp4"
        output_path = _safe_resolve_path(self._owner_output_dir(script, "video"), output_filename)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        # Ensure background audio is cached (Demucs runs only on first call or video change)
        bg_audio_path = self._ensure_bg_audio_cached(frame, video_path, video_task.video_url)

        import tempfile
        work_dir = tempfile.mkdtemp(prefix="dub_mix_")
        try:
            if bg_audio_path:
                mixed_audio = os.path.join(work_dir, "mixed.wav")
                delay_str = f"{offset_ms}|{offset_ms}"

                mix_cmd = [
                    ffmpeg_path, "-y",
                    "-i", bg_audio_path,
                    "-i", tts_path,
                    "-filter_complex",
                    f"[1:a]adelay={delay_str}[tts];[0:a][tts]amix=inputs=2:duration=first:weights=1 1[out]",
                    "-map", "[out]",
                    "-ac", "2", "-ar", "44100",
                    mixed_audio,
                ]

                logger.info(f"[DUB] Mixing TTS with background (adelay={offset_ms}ms)")
                subprocess.run(mix_cmd, check=True, capture_output=True, timeout=60)

                if not os.path.exists(mixed_audio):
                    raise RuntimeError("Audio mixing failed: output file not created")

                mux_cmd = [
                    ffmpeg_path, "-y",
                    "-i", video_path,
                    "-i", mixed_audio,
                    "-map", "0:v",
                    "-map", "1:a",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart",
                    output_path,
                ]
                subprocess.run(mux_cmd, check=True, capture_output=True, timeout=60)
            else:
                delay_str = f"{offset_ms}|{offset_ms}"
                cmd = [
                    ffmpeg_path, "-y",
                    "-i", video_path,
                    "-i", tts_path,
                    "-filter_complex",
                    f"[1:a]adelay={delay_str}[tts];[tts]apad[out]",
                    "-map", "0:v",
                    "-map", "[out]",
                    "-c:v", "copy",
                    "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart",
                    output_path,
                ]
                logger.info(f"[DUB] Simple replacement with adelay={offset_ms}ms")
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)

        except subprocess.CalledProcessError as e:
            stderr_msg = e.stderr.decode() if e.stderr else "No error output"
            logger.error(f"[DUB] FFmpeg failed: {stderr_msg[:400]}")
            raise RuntimeError(f"Audio dubbing failed: {stderr_msg[:200]}")
        finally:
            import shutil
            shutil.rmtree(work_dir, ignore_errors=True)

        if not os.path.exists(output_path):
            raise RuntimeError("Preview video was not created")

        frame.preview_video_url = os.path.relpath(output_path, self.output_root)
        frame.dubbed_video_task_id = video_task_id
        frame.dub_offset_ms = offset_ms
        self._save_data()

        logger.info(f"[DUB] Preview generated: {output_filename}")
        return script

    def apply_dub(self, script_id: str, frame_id: str) -> "Script":
        """Promote preview_video_url to dubbed_video_url."""
        _validate_safe_id(script_id, "script_id")
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")

        if not frame.preview_video_url:
            raise ValueError("No preview to apply. Generate a preview first.")

        # Delete old dubbed file
        if frame.dubbed_video_url:
            old_path = self._local_output_path(frame.dubbed_video_url)
            if os.path.exists(old_path):
                try:
                    os.remove(old_path)
                except OSError:
                    pass

        frame.dubbed_video_url = frame.preview_video_url
        frame.preview_video_url = None
        self._save_data()

        logger.info(f"[DUB] Applied: {frame.dubbed_video_url}")
        return script

    def revert_dub(self, script_id: str, frame_id: str) -> "Script":
        """Revert dubbing — clear dubbed and preview, keep bg cache."""
        _validate_safe_id(script_id, "script_id")
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError(f"Frame {frame_id} not found")

        for url_field in ("dubbed_video_url", "preview_video_url"):
            url = getattr(frame, url_field)
            if url:
                path = self._local_output_path(url)
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                setattr(frame, url_field, None)

        frame.dub_offset_ms = 0
        frame.dubbed_video_task_id = None
        self._save_data()
        return script

    def merge_videos(self, script_id: str) -> Script:
        """Step 5b: Merge selected videos into a single file."""
        _validate_safe_id(script_id, "script_id")
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        logger.info(f"[MERGE] Starting video merge for script {script_id}")
        
        # Check if ffmpeg is available (prioritize bundled version)
        ffmpeg_path = get_ffmpeg_path()
        if not ffmpeg_path:
            install_instructions = get_ffmpeg_install_instructions()
            error_msg = (
                "FFmpeg is required for video merging but was not found.\n\n"
                f"{install_instructions}\n\n"
                "After installation, restart the application."
            )
            logger.error(f"[MERGE] FFmpeg not found. {error_msg}")
            raise RuntimeError(error_msg)
        
        # Log ffmpeg version for debugging
        try:
            version_result = subprocess.run(
                [ffmpeg_path, "-version"],
                capture_output=True,
                text=True,
                timeout=5
            )
            if version_result.returncode == 0:
                version_line = version_result.stdout.split('\n')[0] if version_result.stdout else "Unknown"
                logger.debug(f"[MERGE] Using FFmpeg: {version_line}")
                logger.debug(f"[MERGE] FFmpeg path: {ffmpeg_path}")
            else:
                logger.warning(f"[MERGE] Could not get FFmpeg version (exit code {version_result.returncode})")
        except Exception as e:
            logger.warning(f"[MERGE] Could not get FFmpeg version: {e}")
            
        # Collect video paths
        video_paths = []
        for i, frame in enumerate(script.frames):
            logger.info(f"[MERGE] Processing frame {i+1}/{len(script.frames)}: {frame.id}")

            # Prefer dubbed version (TTS audio already overlaid with lip-sync offset)
            if frame.dubbed_video_url:
                dubbed_path = self._local_output_path(frame.dubbed_video_url)
                if os.path.exists(dubbed_path):
                    logger.debug(f"[MERGE]   -> Using dubbed video: {frame.dubbed_video_url}")
                    video_paths.append(frame.dubbed_video_url)
                    continue
                else:
                    logger.warning(f"[MERGE]   -> Dubbed video file missing: {dubbed_path}, falling back")

            if not frame.selected_video_id:
                # Try to find a default completed video
                default_video = next((v for v in script.video_tasks if v.frame_id == frame.id and v.status == "completed"), None)
                if default_video and default_video.video_url:
                    logger.debug(f"[MERGE]   -> Using default video: {default_video.video_url}")
                    video_paths.append(default_video.video_url)
                else:
                    logger.warning(f"[MERGE]   -> No video selected or available, skipping")
                continue
                
            video = next((v for v in script.video_tasks if v.id == frame.selected_video_id), None)
            if video and video.video_url:
                logger.debug(f"[MERGE]   -> Selected video: {video.video_url}")
                video_paths.append(video.video_url)
            else:
                logger.warning(f"[MERGE]   -> Selected video {frame.selected_video_id} not found or has no URL")
                
        if not video_paths:
            logger.error("[MERGE] No videos found to merge!")
            raise ValueError("No videos selected to merge. Please select videos for each frame first.")
        
        logger.info(f"[MERGE] Found {len(video_paths)} videos to merge")
            
        # Create file list for ffmpeg
        # script.id comes from the store (== script_id), keeping ffmpeg args taint-free.
        list_path = self._local_output_path(f"merge_list_{script.id}.txt")
        abs_video_paths = []

        with open(list_path, "w") as f:
            for path in video_paths:
                # Resolve to absolute path
                if not path.startswith("http"):
                    abs_path = self._local_output_path(path)
                    if os.path.exists(abs_path):
                        f.write(f"file '{abs_path}'\n")
                        abs_video_paths.append(abs_path)
                        logger.debug(f"[MERGE] Added to list: {abs_path}")
                    else:
                        logger.warning(f"[MERGE] Video file not found: {abs_path}")
                        
        if not abs_video_paths:
            logger.error("[MERGE] No valid video files found on disk!")
            raise ValueError("No valid video files found. The video files may have been deleted or moved.")
        
        logger.info(f"[MERGE] Merge list created with {len(abs_video_paths)} videos")

        # Output path
        output_filename = f"merged_{script.id}_{int(time.time())}.mp4"
        output_path = _safe_resolve_path(self._owner_output_dir(script, "video"), output_filename)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        
        logger.debug(f"[MERGE] Output path: {output_path}")
        
        # Log video file details for debugging
        for i, path in enumerate(abs_video_paths):
            try:
                size_mb = os.path.getsize(path) / (1024 * 1024)
                logger.debug(f"[MERGE] Input video {i+1}: {os.path.basename(path)} ({size_mb:.2f} MB)")
            except Exception as e:
                logger.warning(f"[MERGE] Could not get size for video {i+1}: {e}")
        
        # Run ffmpeg
        # Use re-encoding for better compatibility (slower but more reliable)
        # -c:v libx264 -c:a aac ensures consistent output format
        cmd = [
            ffmpeg_path, "-y",  # Use the detected ffmpeg path
            "-f", "concat",
            "-safe", "0",
            "-i", list_path,
            "-c:v", "libx264",  # Re-encode video with H.264
            "-crf", "23",       # Quality (lower = better, 23 is default)
            "-preset", "fast",  # Encoding speed
            "-c:a", "aac",      # Re-encode audio with AAC
            "-b:a", "128k",     # Audio bitrate
            "-movflags", "+faststart",  # Web optimization
            output_path
        ]
        
        logger.debug(f"[MERGE] Running FFmpeg command: {' '.join(cmd)}")
        logger.debug(f"[MERGE] Platform: {platform.system()} {platform.release()}")
        
        try:
            result = subprocess.run(cmd, check=True, capture_output=True, timeout=600)  # 10 min timeout for re-encoding
            logger.debug(f"[MERGE] FFmpeg stdout: {result.stdout.decode()[:500] if result.stdout else 'empty'}")
            logger.info(f"[MERGE] FFmpeg completed successfully")
            
            # Persist the owner-scoped path; API responses convert it into a
            # short-lived signed media URL for the browser.
            script.merged_video_url = os.path.relpath(output_path, self.output_root)

            # Verify file was created and log details
            if os.path.exists(output_path):
                file_size_mb = os.path.getsize(output_path) / (1024 * 1024)
                logger.info(f"[MERGE] ✅ Merged video created successfully: {output_filename} ({file_size_mb:.2f} MB)")
                logger.info(f"[MERGE] ✅ Video stored at: {script.merged_video_url}")
            else:
                logger.error(f"[MERGE] ❌ Merged video file NOT found at: {output_path}")
                raise RuntimeError(f"Video merge completed but output file not found: {output_path}")

            # PR-3l · Pass 2: BGM mux. If script.bgm_url is set and the BGM
            # file exists, overlay it under the existing audio track at the
            # configured mix level. Dialogue stays on the original track of
            # the per-frame videos (sound-driven I2V already embedded it);
            # a future enhancement can swap to per-frame dialogue overlay.
            try:
                mixed_path = self._maybe_apply_bgm_mux(
                    script, output_path, ffmpeg_path,
                )
                if mixed_path:
                    # Replace the concat output with the mixed one (same filename)
                    os.replace(mixed_path, output_path)
                    logger.info(f"[MERGE] ✅ BGM mux applied — final file: {output_filename}")
            except Exception as bgm_err:
                # BGM is optional; log + carry on with the silent video
                logger.warning(f"[MERGE] BGM mux skipped due to error: {bgm_err}")

            self._save_data()

            # Cleanup list file
            if os.path.exists(list_path):
                os.remove(list_path)

            return script
        except subprocess.TimeoutExpired:
            logger.error("[MERGE] FFmpeg timed out after 600 seconds")
            raise RuntimeError("FFmpeg timed out. The videos may be too large.")
        except subprocess.CalledProcessError as e:
            stderr_msg = e.stderr.decode() if e.stderr else "No error output"
            stdout_msg = e.stdout.decode() if e.stdout else "No output"
            
            # Log full details for debugging
            logger.error(f"[MERGE] FFmpeg failed with exit code {e.returncode}")
            logger.error(f"[MERGE] FFmpeg command: {' '.join(cmd)}")
            logger.error(f"[MERGE] FFmpeg stderr: {stderr_msg}")
            logger.error(f"[MERGE] FFmpeg stdout: {stdout_msg}")
            logger.error(f"[MERGE] Video files attempted: {[os.path.basename(p) for p in abs_video_paths]}")
            
            # Extract user-friendly error message
            user_msg = self._extract_ffmpeg_error_message(stderr_msg, abs_video_paths)
            raise RuntimeError(user_msg)
    
    def _maybe_apply_bgm_mux(
        self,
        script: Script,
        video_path: str,
        ffmpeg_path: str,
    ) -> Optional[str]:
        """PR-3l · Overlay BGM at the configured mix level on top of the
        already-merged video. Returns the path of the new file, or None
        when no BGM is configured / the file is missing.

        Strategy: 2-input filter — amix the existing video audio (volume =
        dialogue_level/100) with the looped BGM (volume = bgm_level/100).
        SFX track will be added in a later pass when SFX files exist.
        """
        bgm_rel = (script.bgm_url or "").strip()
        if not bgm_rel:
            return None
        bgm_abs = self._local_output_path(bgm_rel)
        if not os.path.exists(bgm_abs):
            logger.info(f"[MERGE/BGM] preset file missing — {bgm_abs}; skipping mux")
            return None

        mix = script.mix_settings or {"dialogue": 100, "bgm": 35, "sfx": 60}
        dial = max(0, min(100, int(mix.get("dialogue", 100)))) / 100.0
        bgm_lvl = max(0, min(100, int(mix.get("bgm", 35)))) / 100.0

        mixed_path = video_path.replace(".mp4", "_mixed.mp4")
        # -stream_loop -1 loops BGM until shortest (the video) ends.
        # apad on the dialogue side avoids amix cutting early on silence.
        filter_complex = (
            f"[0:a]volume={dial:.3f},apad[a0];"
            f"[1:a]volume={bgm_lvl:.3f},aloop=loop=-1:size=2e9[a1];"
            f"[a0][a1]amix=inputs=2:duration=first:dropout_transition=0[aout]"
        )
        cmd = [
            ffmpeg_path, "-y",
            "-i", video_path,
            "-stream_loop", "-1", "-i", bgm_abs,
            "-filter_complex", filter_complex,
            "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            "-movflags", "+faststart",
            mixed_path,
        ]
        logger.info(f"[MERGE/BGM] muxing BGM dial={dial:.2f} bgm={bgm_lvl:.2f} — {os.path.basename(bgm_abs)}")
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
        except subprocess.CalledProcessError as e:
            stderr_msg = e.stderr.decode() if e.stderr else ""
            logger.warning(f"[MERGE/BGM] ffmpeg failed: {stderr_msg[:400]}")
            return None
        if not os.path.exists(mixed_path):
            logger.warning(f"[MERGE/BGM] mixed output not found: {mixed_path}")
            return None
        return mixed_path

    def _extract_ffmpeg_error_message(self, stderr: str, video_paths: List[str]) -> str:
        """
        Extract a user-friendly error message from ffmpeg stderr output.
        
        Args:
            stderr: The stderr output from ffmpeg
            video_paths: List of video file paths that were being processed
            
        Returns:
            A user-friendly error message
        """
        if not stderr:
            return "FFmpeg merge failed with no error output. Please check the log files."
        
        stderr_lower = stderr.lower()
        
        # Common error patterns with user-friendly messages
        if "no such file or directory" in stderr_lower:
            return (
                "One or more video files could not be found.\n"
                "The videos may have been deleted or moved.\n"
                "Please try regenerating the missing videos."
            )
        
        if "invalid data found" in stderr_lower or "invalid file" in stderr_lower or "moov atom not found" in stderr_lower:
            return (
                "One or more video files are corrupted or incomplete.\n"
                "This can happen if video generation was interrupted.\n"
                "Please try regenerating the affected videos."
            )
        
        if ("codec" in stderr_lower and ("not supported" in stderr_lower or "unknown" in stderr_lower)):
            return (
                "Video codec compatibility issue detected.\n"
                "The video format may not be supported by your FFmpeg installation.\n"
                "Try updating FFmpeg to the latest version."
            )
        
        if "permission denied" in stderr_lower or "access is denied" in stderr_lower:
            return (
                "Permission denied when accessing video files.\n"
                "Please check that the application has read/write permissions\n"
                "for the output directory."
            )
        
        if "disk full" in stderr_lower or "no space" in stderr_lower:
            return (
                "Insufficient disk space to create the merged video.\n"
                "Please free up some space and try again."
            )
        
        if "height not divisible" in stderr_lower or "width not divisible" in stderr_lower:
            return (
                "Video resolution compatibility issue.\n"
                "The videos have incompatible dimensions.\n"
                "This should not happen - please report this issue."
            )
        
        if "invalid argument" in stderr_lower:
            # Check if it's related to file list
            if any("filelist" in line.lower() or "concat" in line.lower() for line in stderr.split('\n')):
                return (
                    "FFmpeg could not read the video file list.\n"
                    "This might be a file path encoding issue.\n"
                    "Please ensure video filenames don't contain special characters."
                )
        
        # Fallback: extract the most relevant error line
        # Usually the last non-empty line before the final summary
        error_lines = [line.strip() for line in stderr.split('\n') if line.strip()]
        if error_lines:
            # Look for lines that seem like actual errors (contain "error", "failed", etc.)
            for line in reversed(error_lines):
                line_lower = line.lower()
                if any(keyword in line_lower for keyword in ['error', 'failed', 'invalid', 'cannot', 'unable']):
                    # Truncate if too long
                    if len(line) > 200:
                        line = line[:200] + "..."
                    return f"FFmpeg error: {line}\n\nPlease check the application logs for more details."
            
            # If no error keyword found, use last line
            last_line = error_lines[-1]
            if len(last_line) > 200:
                last_line = last_line[:200] + "..."
            return f"FFmpeg merge failed: {last_line}\n\nPlease check the application logs for more details."
        
        return "FFmpeg merge failed with unknown error. Please check the application logs for details."

    def create_asset_video_task(self, script_id: str, asset_id: str, asset_type: str, prompt: str, duration: int = 5, aspect_ratio: str = None) -> Tuple[Script, str]:
        """Creates a new video generation task for an asset (R2V)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        # Find asset
        target_asset = None
        if asset_type == "character":
            target_asset = next((c for c in script.characters if c.id == asset_id), None)
        elif asset_type == "scene":
            target_asset = next((s for s in script.scenes if s.id == asset_id), None)
        elif asset_type == "prop":
            target_asset = next((p for p in script.props if p.id == asset_id), None)
            
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
            
        # Use main image as reference
        image_url = target_asset.image_url
        if not image_url:
             # Try fallback for character
             if asset_type == "character":
                 image_url = target_asset.full_body_image_url or target_asset.avatar_url
        
        if not image_url:
            raise ValueError("Asset has no reference image")

        # Save prompt to asset
        if prompt:
            target_asset.video_prompt = prompt
            
        task_id = str(uuid.uuid4())
        
        # Create VideoTask
        task = VideoTask(
            id=task_id,
            project_id=script_id,
            owner_user_id=script.owner_user_id,
            owner_profile_id=script.owner_profile_id,
            asset_id=asset_id, # Link to asset
            image_url=image_url,
            prompt=prompt or f"Cinematic shot of {target_asset.name}",
            status="pending",
            duration=duration,
            model=script.model_settings.r2v_model if hasattr(script.model_settings, 'r2v_model') and script.model_settings.r2v_model else "wan2.7-r2v",
            generation_mode="r2v",
            created_at=time.time()
        )
        
        # Add to script.video_tasks for global tracking
        if not script.video_tasks:
            script.video_tasks = []
        script.video_tasks.append(task)
        
        # Add to asset's video_assets list
        if not target_asset.video_assets:
            target_asset.video_assets = []
        target_asset.video_assets.append(task)
        
        self._save_data()
        return script, task_id

    def process_video_task(self, script_id: str, task_id: str):
        """Processes a video task."""
        script = self.get_script(script_id)
        if not script:
            logger.error(f"Script {script_id} not found for task {task_id}")
            return
            
        task = next((t for t in script.video_tasks if t.id == task_id), None)
        
        if not task:
            logger.error(f"Task {task_id} not found in script {script_id}")
            return

        try:
            # Update status to processing
            task.status = "processing"
            self._save_data()

            # Persisted tasks and asset motion tasks also need ownership validation.
            from ...models.nsfw_new_one import WAN_IDS
            is_nsfw_wan = task.model in WAN_IDS
            is_uniart_task = (task.model or "").startswith("uniart/")
            if is_uniart_task and not (task.provider_name == "uniart" and task.provider_task_id):
                task.reference_image_urls = [resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root) for ref in task.reference_image_urls]
                task.reference_video_urls = [resolve_studio_reference(ref, script.owner_profile_id, output_root=self.output_root) for ref in task.reference_video_urls]
                if task.image_url:
                    task.image_url = resolve_studio_reference(task.image_url, script.owner_profile_id, output_root=self.output_root)
                if task.last_frame_url:
                    task.last_frame_url = resolve_studio_reference(task.last_frame_url, script.owner_profile_id, output_root=self.output_root)
                if task.audio_url:
                    task.audio_url = resolve_studio_reference(task.audio_url, script.owner_profile_id, output_root=self.output_root)
            
            # Download image to temp file
            img_path = None
            if task.image_url and not (is_nsfw_wan or (task.provider_name == "uniart" and task.provider_task_id)):
                img_path = self._download_temp_image(task.image_url)
            
            # Generate video
            output_filename = f"video_{task_id}.mp4"
            output_path = os.path.join(self._owner_output_dir(script, "video"), output_filename)
            os.makedirs(os.path.dirname(output_path), exist_ok=True)
            
            # Handle Audio Logic
            # 1. Silent: audio_url=None, audio=False
            # 2. AI Sound: audio_url=None, audio=True
            # 3. Sound Driven: audio_url=URL (audio param ignored)
            
            final_audio_url = None
            final_generate_audio = False
            
            if task.audio_url:
                # Sound Driven Mode
                final_audio_url = task.audio_url
                final_generate_audio = False # API says audio param ignored if url present, but let's be explicit
            elif task.generate_audio:
                # AI Sound Mode
                final_audio_url = None
                final_generate_audio = True
            else:
                # Silent Mode
                final_audio_url = None
                final_generate_audio = False

            # Ensure img_url is passed correctly for OSS
            img_url = task.image_url

            # Route to the appropriate model based on task.model
            model_name = task.model or ""
            model_name_lower = model_name.lower()
            backend = "nsfw_new_one" if is_nsfw_wan else self._resolve_video_backend(model_name)
            use_vendor_kling = backend == "vendor" and (
                model_name_lower.startswith("kling-") or model_name_lower.startswith("kling/kling-")
            )
            use_vendor_vidu = backend == "vendor" and (
                model_name_lower.startswith("vidu")
                or model_name_lower.startswith("viduq2")
                or model_name_lower.startswith("viduq3")
                or model_name_lower.startswith("vidu/vidu")
            )
            use_uniart = model_name_lower.startswith("uniart/")
            use_mulerouter = backend == "mulerouter" and model_name_lower.startswith("seedance")

            if is_nsfw_wan:
                from ...models.nsfw_new_one import NSFWNewOneVideoModel
                if not script.owner_user_id or not script.owner_profile_id:
                    raise RuntimeError("Video task has no authenticated owner")
                adapter = NSFWNewOneVideoModel(runtime_nsfw_for_owner(
                    script.owner_user_id, script.owner_profile_id,
                ))

                def save_nsfw_task(provider_task_id):
                    task.provider_name = "nsfw_new_one"
                    task.provider_task_id = provider_task_id
                    self._save_data()

                video_path, _ = adapter.generate(
                    prompt=task.prompt, output_path=output_path, model=task.model,
                    img_url=task.image_url if task.generation_mode == "i2v" else None,
                    ref_image_urls=task.reference_image_urls if task.generation_mode == "r2v" else [],
                    duration=task.duration, resolution=task.resolution,
                    aspect_ratio=task.ratio or "16:9",
                    on_task_submitted=save_nsfw_task,
                    resume_task_id=task.provider_task_id if task.provider_name == "nsfw_new_one" else None,
                )
            elif use_uniart:
                from ...models.uniart import UniArtVideoModel
                script_owner = self.get_script(script_id)
                if not script_owner or not script_owner.owner_user_id or not script_owner.owner_profile_id:
                    raise RuntimeError("Video task has no authenticated owner")
                uniart_model = UniArtVideoModel(
                    runtime_gateway_for_owner(
                        script_owner.owner_user_id,
                        script_owner.owner_profile_id,
                        "uniart",
                    )
                )
                def save_provider_task(provider_task_id):
                    task.provider_name = "uniart"
                    task.provider_task_id = provider_task_id
                    if "minimax-h3" in model_name_lower:
                        task.provider_api_version = "v2"
                    self._save_data()

                reference_images = list(task.reference_image_urls)
                # Asset motion references use image_url as their sole visual input.
                if task.generation_mode == "r2v" and task.image_url and task.image_url not in reference_images:
                    reference_images.insert(0, task.image_url)
                from .reference_prompt import bind_storyboard_prompt
                image_count = 2 if task.generation_mode == "first_last_frame" else 1 if task.generation_mode == "i2v" else len(reference_images)
                submitted_prompt = bind_storyboard_prompt(
                    task.prompt, task.model, image_count,
                    single_frame_anchor=task.generation_mode == "i2v",
                )
                # Storyboard cuts can be shorter than the provider's output
                # window. Normalize at the submission boundary as protection
                # for mobile clients or cached frontends that predate the UI
                # validation. The authored shot duration remains unchanged.
                max_duration = 15 if "minimax-h3" in model_name_lower else 30
                provider_duration = max(4, min(max_duration, task.duration))
                video_path, _ = uniart_model.generate(
                    prompt=submitted_prompt, output_path=output_path,
                    img_url=img_url if task.generation_mode != "first_last_frame" else None,
                    img_path=img_path if task.generation_mode != "first_last_frame" else None,
                    first_frame=task.image_url if task.generation_mode == "first_last_frame" else None,
                    last_frame=task.last_frame_url if task.generation_mode == "first_last_frame" else None,
                    duration=provider_duration, resolution=task.resolution,
                    aspect_ratio=task.ratio or (
                        "adaptive" if "minimax-h3" in model_name_lower
                        and task.generation_mode == "first_last_frame" else "16:9"
                    ),
                    model=task.model,
                    mode={"r2v": "reference2video", "i2v": "image2video", "first_last_frame": "frames2video", "t2v": "text2video"}[task.generation_mode],
                    ref_image_urls=reference_images if task.generation_mode == "r2v" else [],
                    ref_video_urls=task.reference_video_urls if task.generation_mode == "r2v" else [],
                    ref_audio_urls=[task.audio_url] if task.audio_url and task.generation_mode == "r2v" else [],
                    generate_audio=task.generate_audio,
                    seed=task.seed,
                    on_task_submitted=save_provider_task,
                    resume_task_id=task.provider_task_id if task.provider_name == "uniart" else None,
                    h3_api_version=(task.provider_api_version or "v1") if task.provider_task_id else "v2",
                )
            elif use_mulerouter:
                if self._mulerouter_video_model is None:
                    from ...models.mulerouter import MuleRouterVideoModel
                    self._mulerouter_video_model = MuleRouterVideoModel({})
                video_path, _ = self._mulerouter_video_model.generate(
                    prompt=task.prompt,
                    output_path=output_path,
                    img_url=img_url,
                    img_path=img_path,
                    duration=task.duration,
                    resolution=task.resolution,
                    aspect_ratio=task.ratio or "16:9",
                    seed=task.seed,
                    watermark=bool(task.watermark) if task.watermark is not None else False,
                    generation_mode=task.generation_mode,
                    ref_image_urls=task.reference_image_urls if task.generation_mode == "r2v" else None,
                )
            elif use_vendor_kling:
                # Use Kling model (cached)
                if self._kling_model is None:
                    from ...models.kling import KlingModel
                    self._kling_model = KlingModel({})
                video_path, _ = self._kling_model.generate(
                    prompt=task.prompt,
                    output_path=output_path,
                    img_url=img_url,
                    img_path=img_path,
                    duration=task.duration,
                    model=task.model,
                    negative_prompt=task.negative_prompt,
                    aspect_ratio="16:9",
                    mode=task.mode or "std",
                    sound=task.sound or "off",
                    cfg_scale=task.cfg_scale,
                )
            elif use_vendor_vidu:
                # Use Vidu model (cached)
                if self._vidu_model is None:
                    from ...models.vidu import ViduModel
                    self._vidu_model = ViduModel({})
                video_path, _ = self._vidu_model.generate(
                    prompt=task.prompt,
                    output_path=output_path,
                    img_url=img_url,
                    img_path=img_path,
                    duration=task.duration,
                    model=task.model,
                    resolution=task.resolution,
                    aspect_ratio="16:9",
                    seed=task.seed or 0,
                    audio=task.vidu_audio if task.vidu_audio is not None else True,
                    movement_amplitude=task.movement_amplitude or "auto",
                )
            else:
                # Default: Wanx model
                # Issue 17: persist provider IDs (Bailian / DashScope task_id +
                # request_id) onto our VideoTask the moment wanx gets them, BEFORE
                # the long polling loop. Lets the user copy them from the queue
                # panel even mid-generation if the task hangs.
                def _capture_provider_ids(provider_name: str, ptask_id: Optional[str], preq_id: Optional[str]) -> None:
                    task.provider_name = provider_name
                    task.provider_task_id = ptask_id
                    task.provider_request_id = preq_id
                    try:
                        self._save_data()
                    except Exception:
                        logger.warning("Failed to persist provider IDs mid-flight; will retry at task completion")
                video_path, _ = self.video_generator.model.generate(
                    prompt=task.prompt,
                    output_path=output_path,
                    img_path=img_path,
                    img_url=img_url,
                    duration=task.duration,
                    seed=task.seed,
                    resolution=task.resolution,
                    # Pass new params
                    audio_url=final_audio_url,
                    audio=final_generate_audio,
                    prompt_extend=task.prompt_extend,
                    negative_prompt=task.negative_prompt,
                    model=task.model,
                    shot_type=task.shot_type,
                    ref_video_urls=task.reference_video_urls if task.generation_mode == "r2v" else None,
                    ref_image_urls=task.reference_image_urls if task.generation_mode == "r2v" else None,
                    ratio=task.ratio,
                    # Pass watermark explicitly; wanx.generate's default is False so
                    # None becomes False, matching "leave to provider default = off".
                    watermark=bool(task.watermark) if task.watermark is not None else False,
                    audio_setting=task.audio_setting,
                    camera_motion=None,
                    subject_motion=None,
                    on_provider_ids=_capture_provider_ids,
                )
            
            task.video_url = os.path.relpath(output_path, self.output_root)
            task.status = "completed"
            task.error = None
            
            # Sync with asset if this is an asset video
            if task.asset_id:
                self._sync_asset_video_task(script, task)
            
        except Exception as e:
            import traceback
            logger.exception("Failed to process video task")
            logger.error(f"Video generation failed: {e}")
            task.status = "failed"
            task.error = str(e)
            if task.asset_id:
                self._sync_asset_video_task(script, task)
            
        self._save_data()

    def _sync_asset_video_task(self, script: Script, task: VideoTask):
        """Syncs the updated task status/url back to the asset's video_assets list."""
        target_asset = None
        # Search in all asset types
        for char in script.characters:
            if char.id == task.asset_id:
                target_asset = char
                break
        if not target_asset:
            for scene in script.scenes:
                if scene.id == task.asset_id:
                    target_asset = scene
                    break
        if not target_asset:
            for prop in script.props:
                if prop.id == task.asset_id:
                    target_asset = prop
                    break
        
        if target_asset:
            # Find and update the task in the asset's list
            for i, t in enumerate(target_asset.video_assets):
                if t.id == task.id:
                    target_asset.video_assets[i] = task
                    break
            else:
                # Not found, append it (shouldn't happen if created correctly, but good fallback)
                target_asset.video_assets.append(task)

    def delete_asset_video(self, script_id: str, asset_id: str, asset_type: str, video_id: str) -> Script:
        """Deletes a video from an asset."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        # Find asset
        target_asset = None
        if asset_type == "character":
            target_asset = next((c for c in script.characters if c.id == asset_id), None)
        elif asset_type == "scene":
            target_asset = next((s for s in script.scenes if s.id == asset_id), None)
        elif asset_type == "prop":
            target_asset = next((p for p in script.props if p.id == asset_id), None)
        
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        
        # Find the task first to get video_url for file deletion
        video_task_to_delete = None
        if script.video_tasks:
            video_task_to_delete = next((v for v in script.video_tasks if v.id == video_id), None)
        
        # Remove from asset's video_assets
        if target_asset.video_assets:
            original_len = len(target_asset.video_assets)
            target_asset.video_assets = [v for v in target_asset.video_assets if v.id != video_id]
            if len(target_asset.video_assets) == original_len and not video_task_to_delete:
                 # Only raise if not found in either place, or just log warning?
                 # If found in global list but not asset list, it's weird but we should proceed.
                 pass

        # Also remove from script.video_tasks
        if script.video_tasks:
            script.video_tasks = [v for v in script.video_tasks if v.id != video_id]
        
        # Try to delete the video file
        try:
            if video_task_to_delete and video_task_to_delete.video_url:
                video_path = self._local_output_path(video_task_to_delete.video_url)
                if os.path.exists(video_path):
                    os.remove(video_path)
                    logger.info(f"Deleted video file: {video_path}")
        except Exception as e:
            logger.warning(f"Failed to delete video file: {e}")
        
        self._save_data()
        return script

    def generate_audio(self, script_id: str) -> Script:
        """Step 5: Generate audio (Dialogue & SFX)."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        logger.info(f"Generating audio for script {script.id}")
        
        for frame in script.frames:
            # Generate Dialogue
            if frame.dialogue:
                speaker = None
                if frame.character_ids:
                    speaker = next((c for c in script.characters if c.id == frame.character_ids[0]), None)
                
                if speaker:
                    self.audio_generator.generate_dialogue(
                        frame, speaker,
                        speed=speaker.voice_speed,
                        pitch=speaker.voice_pitch,
                        volume=speaker.voice_volume
                    )
            
            # Generate SFX (Text-to-Audio)
            if frame.action_description:
                self.audio_generator.generate_sfx(frame)
                
            # Generate SFX (Video-to-Audio) - if video exists
            if frame.video_url:
                self.audio_generator.generate_sfx_from_video(frame)
                
            # Generate BGM
            # Simple logic: generate BGM for every frame (or scene start)
            self.audio_generator.generate_bgm(frame)
                
        self._save_data()
        return script

    def generate_dialogue_line(
        self,
        script_id: str,
        frame_id: str,
        speed: float = 1.0,
        pitch: float = 1.0,
        volume: int = 50,
        instructions: Optional[str] = None,
    ) -> Script:
        """Generates audio for a specific frame with parameters.

        PR-3j: accepts `instructions` (chip emotion + free text). For
        custom voices (clone/design) we resolve the target_model/family
        override here so generation reuses the registered voice model.
        """
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        frame = next((f for f in script.frames if f.id == frame_id), None)
        if not frame:
            raise ValueError("Frame not found")

        dialogue_text = (
            (frame.dialogue_structured.line if frame.dialogue_structured else None)
            or frame.dialogue
        )
        if dialogue_text:
            speaker = None
            if frame.character_ids:
                speaker = next((c for c in script.characters if c.id == frame.character_ids[0]), None)
            speaker_name = frame.speaker or (
                frame.dialogue_structured.speaker if frame.dialogue_structured else None
            )
            if not speaker and speaker_name:
                key = speaker_name.strip().lower()
                speaker = next(
                    (c for c in script.characters if c.name.strip().lower() == key
                     or key in c.name.strip().lower()
                     or c.name.strip().lower() in key),
                    None,
                )

            if speaker:
                model_override = None
                family_override = None
                if speaker.voice_id:
                    custom = self.find_custom_voice(speaker.voice_id)
                    if custom:
                        model_override = custom.target_model
                        family_override = custom.family
                self.audio_generator.generate_dialogue(
                    frame, speaker, speed, pitch, volume,
                    instructions=instructions,
                    model_override=model_override,
                    family_override=family_override,
                )

        self._save_data()
        return script

    def bind_voice(self, script_id: str, char_id: str, voice_id: str, voice_name: str) -> Script:
        """Binds a voice to a character."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        char = next((c for c in script.characters if c.id == char_id), None)
        if not char:
            raise ValueError("Character not found")
            
        char.voice_id = voice_id
        char.voice_name = voice_name
        self._save_data()
        return script

    def _select_variant_in_asset(self, image_asset: Any, variant_id: str) -> Any:
        """Helper to select a variant in an ImageAsset. Returns the selected variant if found."""
        from .models import AssetUnit
        if image_asset is None:
            return None
        variants = image_asset.image_variants if isinstance(image_asset, AssetUnit) else image_asset.variants
        for variant in variants:
            if variant.id == variant_id:
                if isinstance(image_asset, AssetUnit):
                    image_asset.selected_image_id = variant_id
                else:
                    image_asset.selected_id = variant_id
                return variant
        return None

    def _delete_variant_in_asset(self, image_asset: Any, variant_id: str) -> bool:
        """Delete an image variant from either ImageAsset or AssetUnit."""
        from .models import AssetUnit
        if image_asset is None:
            return False
        variants_attr = "image_variants" if isinstance(image_asset, AssetUnit) else "variants"
        selected_attr = "selected_image_id" if isinstance(image_asset, AssetUnit) else "selected_id"
        variants = getattr(image_asset, variants_attr, [])
        if not variants:
            return False

        remaining = [variant for variant in variants if variant.id != variant_id]
        if len(remaining) < len(variants):
            setattr(image_asset, variants_attr, remaining)
            if getattr(image_asset, selected_attr, None) == variant_id:
                setattr(image_asset, selected_attr, remaining[-1].id if remaining else None)
            return True
        return False

    @staticmethod
    def _selected_image_variant(image_asset: Any) -> Any:
        """Return the selected image variant for ImageAsset or AssetUnit."""
        from .models import AssetUnit
        if image_asset is None:
            return None
        variants = image_asset.image_variants if isinstance(image_asset, AssetUnit) else image_asset.variants
        selected_id = image_asset.selected_image_id if isinstance(image_asset, AssetUnit) else image_asset.selected_id
        return next((variant for variant in variants if variant.id == selected_id), None)

    @staticmethod
    def _asset_image_containers(target_asset: Any, asset_type: str) -> List[Any]:
        """Return every image-variant container owned by a semantic asset."""
        if asset_type == "character":
            return [
                getattr(target_asset, "reference_sheet", None),
                getattr(target_asset, "full_body_asset", None),
                getattr(target_asset, "three_view_asset", None),
                getattr(target_asset, "headshot_asset", None),
            ]
        return [getattr(target_asset, "image_asset", None)]

    def get_asset_revisions(self, script_id: str, asset_id: str, asset_type: str) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if asset is None:
            raise ValueError("Asset not found")
        commit_asset_revision(asset)
        return {"asset_type": asset_type, "asset_id": asset_id, "source": source,
                "current_revision": asset.asset_revision,
                "revisions": [item.model_dump() for item in asset.asset_revisions]}

    def _project_character_for_pack(self, script_id: str, character_id: str):
        """Resolve the project owner, never an inherited/global candidate."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        if script.series_id:
            series = self.get_series(script.series_id, script.owner_profile_id)
            if not series:
                raise ValueError("Series not found")
            character = next((item for item in series.characters if item.id == character_id), None)
            source = "series"
        else:
            character = next((item for item in script.characters if item.id == character_id), None)
            source = "script"
        if character is None:
            raise ValueError("Project character not found")
        return character, source

    def get_project_character_asset_pack(self, script_id: str, character_id: str) -> Dict[str, Any]:
        with self._save_lock:
            character, source = self._project_character_for_pack(script_id, character_id)
            asset_revision = commit_asset_revision(character)
            script = self.scripts[script_id]
            return {
                "character_id": character.id,
                "source_scope": "series" if source == "series" else "project",
                "source_container_id": script.series_id if source == "series" else script.id,
                "asset_revision": asset_revision.revision,
                "pack": character.asset_pack.model_dump() if character.asset_pack else None,
            }

    def confirm_project_character_anchor(
        self, script_id: str, character_id: str, variant_id: str,
        expected_asset_revision: int, expected_pack_revision: int,
        verified_front_full_body: bool,
    ) -> Dict[str, Any]:
        """Append a reviewed identity anchor without changing media selection."""
        with self._save_lock:
            character, source = self._project_character_for_pack(script_id, character_id)
            asset_revision = commit_asset_revision(character)
            pack = character.asset_pack
            if (asset_revision.revision != expected_asset_revision
                    or (pack.current_revision if pack else 0) != expected_pack_revision):
                raise ValueError("Character asset pack revision changed; reload before confirming")
            if not verified_front_full_body:
                raise ValueError("Confirm that the selected image is a front full-body anchor")
            design_revisions = (character.character_design or {}).get("design_revisions") or []
            if not design_revisions:
                raise ValueError("Confirm the character visual design before selecting an anchor")
            design_revision = design_revisions[-1].get("revision")
            if not isinstance(design_revision, int) or design_revision < 1:
                raise ValueError("Confirmed character design revision is invalid")
            containers = (character.reference_sheet, character.full_body_asset)
            variants = [item for container in containers if container is not None
                        for item in (getattr(container, "image_variants", None)
                                     or getattr(container, "variants", None) or [])
                        if item.id == variant_id]
            if not variants or any((item.media_id, image_variant_storage_key(item)) !=
                                   (variants[0].media_id, image_variant_storage_key(variants[0]))
                                   for item in variants[1:]):
                raise ValueError("Anchor variant must belong to the project character reference sheet")
            variant = variants[0]
            new_revision = expected_pack_revision + 1
            anchor = CharacterAssetPackRevision(
                revision=new_revision, variant_id=variant.id, media_id=variant.media_id,
                source_asset_revision=asset_revision.revision,
                source_design_revision=design_revision,
            )
            character.asset_pack = CharacterAssetPack(
                pack_id=pack.pack_id if pack else f"character-pack-{character.id}",
                current_revision=new_revision,
                revisions=[*(pack.revisions if pack else []), anchor],
            )
            commit_asset_revision(character, "user_confirmed")
            self._save_after_asset_mutation(source)
            return self.get_project_character_asset_pack(script_id, character_id)

    def confirm_episode_character_use(
        self, script_id: str, project_character_id: str, use_id: str,
        label: str, condition: str, selected_asset_id: str,
        selected_variant_id: str, expected_pack_revision: int, reviewed: bool,
    ) -> EpisodeCharacterUse:
        """Confirm a look already visible to the reviewer; never copy its media."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            project_character, project_source = self._project_character_for_pack(
                script_id, project_character_id)
            pack = project_character.asset_pack
            if not pack or pack.current_revision != expected_pack_revision:
                raise ValueError("Character asset pack revision changed; reload before confirming")
            if not reviewed:
                raise ValueError("Review the selected episode character image before confirming")
            if any(item.use_id == use_id for item in script.episode_character_uses):
                raise ValueError("Episode character use ID already exists")
            if not label.strip() or not use_id.strip():
                raise ValueError("Episode character use ID and label are required")
            anchor = pack.revisions[-1]
            if selected_asset_id == project_character_id:
                # An episode-local shadow would make the saved character ID
                # resolve to different media in storyboard generation.
                if project_source == "series" and any(
                    item.id == project_character_id for item in script.characters):
                    raise ValueError("Episode-local asset shadows the project character")
                if selected_variant_id != anchor.variant_id:
                    raise ValueError("Project look must use the confirmed anchor variant")
                selected_asset = project_character
                selected_scope = "series" if project_source == "series" else "project"
                container_id = script.series_id if project_source == "series" else script.id
            else:
                selected_asset = next((item for item in script.characters
                                       if item.id == selected_asset_id), None)
                if not selected_asset or selected_asset.base_character_id != project_character_id:
                    raise ValueError("Episode look must belong to the same project character")
                selected_scope = "episode"
                container_id = script.id
            variants = {item.id: item for item in self._asset_image_variants(selected_asset, "character")}
            selected_variant = variants.get(selected_variant_id)
            if selected_variant is None:
                raise ValueError("Selected episode look variant is not available")
            selected_revision = commit_asset_revision(selected_asset)
            use = EpisodeCharacterUse(
                use_id=use_id, project_character_id=project_character_id,
                label=label.strip(), condition=condition.strip(),
                source_pack_id=pack.pack_id, source_pack_revision=anchor.revision,
                source_design_revision=anchor.source_design_revision,
                source_anchor_variant_id=anchor.variant_id,
                source_anchor_media_id=anchor.media_id,
                selected_asset_id=selected_asset_id,
                selected_asset_revision=selected_revision.revision,
                selected_variant_id=selected_variant.id,
                selected_media_id=selected_variant.media_id,
                selected_source_scope=selected_scope,
                selected_source_container_id=container_id,
            )
            script.episode_character_uses.append(use)
            script.updated_at = time.time()
            self._save_data()
            return use

    def select_frame_character_use(
        self, script_id: str, frame_id: str, project_character_id: str,
        use_id: str, expected_reference_revision: int,
    ) -> StoryboardFrame:
        """Apply one reviewed look to exactly one shot and its media selection."""
        with self._save_lock:
            script = self.scripts.get(script_id)
            if not script:
                raise ValueError("Script not found")
            frame = next((item for item in script.frames if item.id == frame_id), None)
            if not frame:
                raise ValueError("Frame not found")
            if frame.reference_package.revision != expected_reference_revision:
                raise ValueError("Storyboard reference revision changed; reload before selecting")
            use = next((item for item in script.episode_character_uses
                        if item.use_id == use_id and item.project_character_id == project_character_id), None)
            if use is None:
                raise ValueError("Character use is not available in this episode")
            project_character, _ = self._project_character_for_pack(script_id, project_character_id)
            asset = (project_character if use.selected_asset_id == project_character_id
                     else next((item for item in script.characters
                                if item.id == use.selected_asset_id
                                and item.base_character_id == project_character_id), None))
            if asset is None:
                raise ValueError("Selected episode look asset is no longer available")
            variant = next((item for item in self._asset_image_variants(asset, "character")
                            if item.id == use.selected_variant_id), None)
            if variant is None or variant.media_id != use.selected_media_id:
                raise ValueError("Selected episode look media has changed")
            family_ids = {item.id for item in self.resolve_project_assets(script)["characters"]
                          if item.id == project_character_id
                          or item.base_character_id == project_character_id}
            insert_at = next((index for index, item in enumerate(frame.character_ids)
                              if item in family_ids), len(frame.character_ids))
            character_ids = [item for item in frame.character_ids if item not in family_ids]
            character_ids.insert(insert_at, use.selected_asset_id)
            selections = {key: list(value) for key, value in frame.workbench_reference_variant_ids.items()
                          if key not in family_ids}
            selections[use.selected_asset_id] = [use.selected_variant_id]
            if (frame.character_use_ids.get(project_character_id) == use_id
                    and frame.character_ids == character_ids
                    and frame.workbench_reference_variant_ids == selections):
                return frame
            frame.character_ids = character_ids
            frame.character_use_ids[project_character_id] = use_id
            frame.workbench_reference_variant_ids = selections
            if frame.reference_package.confirmed:
                frame.reference_package.confirmed = False
                frame.reference_package.asset_revision_pins = []
            frame.reference_package.revision += 1
            frame.reference_package.updated_at = time.time()
            frame.updated_at = time.time()
            script.updated_at = frame.updated_at
            self._save_data()
            return frame

    def confirm_asset_revision(
        self, script_id: str, asset_id: str, asset_type: str,
        expected_revision: int, active_variant_ids: Optional[List[str]] = None,
        selected_variant_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        with self._save_lock:
            asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if asset is None:
                raise ValueError("Asset not found")
            commit_asset_revision(asset)
            if asset.asset_revision != expected_revision:
                raise ValueError("Asset revision changed; reload before confirming")
            containers = [item for item in self._asset_image_containers(asset, asset_type) if item]
            available = {item.id for item in self._asset_image_variants(asset, asset_type)}
            active = set(active_variant_ids) if active_variant_ids is not None else available
            if ((active_variant_ids is not None and len(active_variant_ids) != len(active))
                    or not active.issubset(available)):
                raise ValueError("Active variants must be unique members of this asset")
            if selected_variant_id and selected_variant_id not in active:
                raise ValueError("Selected variant must remain active on this asset")
            if asset_type == "character" and asset.asset_pack:
                anchors = {item.variant_id for item in asset.asset_pack.revisions
                           if item.revision == asset.asset_pack.current_revision}
                if not anchors.issubset(active):
                    raise ValueError("Confirmed character anchors cannot be removed")
            if asset_type == "character" and any(
                item.selected_asset_id == asset_id and item.selected_variant_id not in active
                for item in script.episode_character_uses
            ):
                raise ValueError("Variants used by a confirmed episode look cannot be removed")
            from .models import AssetUnit
            for container in containers:
                variant_field = "image_variants" if isinstance(container, AssetUnit) else "variants"
                selected_field = "selected_image_id" if isinstance(container, AssetUnit) else "selected_id"
                kept = [item for item in getattr(container, variant_field) if item.id in active]
                setattr(container, variant_field, kept)
                if getattr(container, selected_field) not in {item.id for item in kept}:
                    setattr(container, selected_field, None)
                if selected_variant_id in {item.id for item in kept}:
                    setattr(container, selected_field, selected_variant_id)
            if asset.cover_variant_id not in active:
                asset.cover_variant_id = None
            if asset_type in ("scene", "prop"):
                selected = self._selected_image_variant(asset.image_asset)
                asset.image_url = selected.url if selected else None
            elif asset_type == "character":
                selected = (self._selected_image_variant(asset.reference_sheet)
                            or self._selected_image_variant(asset.full_body_asset))
                asset.image_url = selected.url if selected else None
                for container_name, url_field in (
                    ("full_body_asset", "full_body_image_url"),
                    ("three_view_asset", "three_view_image_url"),
                    ("headshot_asset", "headshot_image_url"),
                ):
                    selected = self._selected_image_variant(getattr(asset, container_name))
                    setattr(asset, url_field, selected.url if selected else None)
                asset.avatar_url = asset.headshot_image_url
            revision = commit_asset_revision(asset, "user_confirmed")
            self._save_after_asset_mutation(source)
            return {"asset_type": asset_type, "asset_id": asset_id,
                    "revision": revision.model_dump()}

    def restore_asset_revision(
        self, script_id: str, asset_id: str, asset_type: str,
        revision: int, expected_revision: int,
    ) -> Dict[str, Any]:
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        with self._save_lock:
            asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if asset is None:
                raise ValueError("Asset not found")
            commit_asset_revision(asset)
            if asset.asset_revision != expected_revision:
                raise ValueError("Asset revision changed; reload before restoring")
            old = next((item for item in asset.asset_revisions if item.revision == revision), None)
            if old is None:
                raise ValueError("Asset revision not found")
            if old.snapshot.get("id") != asset.id:
                raise ValueError("Asset revision identity mismatch")
            candidate = type(asset).model_validate({
                **old.snapshot,
                "owner_user_id": asset.owner_user_id,
                "owner_profile_id": asset.owner_profile_id,
                "asset_revision": asset.asset_revision,
                "asset_revisions": asset.asset_revisions,
            })
            if asset_type == "character" and asset.asset_pack:
                if candidate.asset_pack != asset.asset_pack:
                    raise ValueError("Cannot restore a revision that changes confirmed character anchors")
                anchored_ids = {item.variant_id for item in asset.asset_pack.revisions}
                if not anchored_ids.issubset({item.id for item in self._asset_image_variants(candidate, "character")}):
                    raise ValueError("Cannot restore a revision that removes confirmed character anchors")
            for field in old.snapshot:
                if field != "id":
                    setattr(asset, field, getattr(candidate, field))
            restored = commit_asset_revision(asset, "user_confirmed", force_new=True)
            self._save_after_asset_mutation(source)
            return {"asset_type": asset_type, "asset_id": asset_id,
                    "restored_from_revision": revision, "revision": restored.model_dump()}

    def update_asset_variant_metadata(
        self,
        script_id: str,
        asset_id: str,
        asset_type: str,
        variant_id: str,
        reference_view_role: Optional[str] = None,
        reference_distance: Optional[str] = None,
        display_name: Optional[str] = None,
    ) -> Script:
        """Label a child reference view while preserving its semantic asset identity."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if target_asset is None:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")

        for container in self._asset_image_containers(target_asset, asset_type):
            if container is None:
                continue
            from .models import AssetUnit
            variants = container.image_variants if isinstance(container, AssetUnit) else container.variants
            variant = next((item for item in variants if item.id == variant_id), None)
            if variant is None:
                continue
            if display_name is None or reference_view_role is not None:
                variant.reference_view_role = reference_view_role or None
            if display_name is None or reference_distance is not None:
                variant.reference_distance = reference_distance or None
            if display_name is not None:
                variant.display_name = display_name.strip() or None
            self._save_after_asset_mutation(source)
            return script
        raise ValueError(f"Variant {variant_id} not found")

    def set_asset_cover_variant(self, script_id: str, asset_id: str, asset_type: str, variant_id: str) -> Dict[str, Any]:
        """Persist a library cover independently from generation-container selections."""
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Unsupported asset type: {asset_type}")
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
        if target_asset is None:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        variant = next(
            (item for item in self._asset_image_variants(target_asset, asset_type) if item.id == variant_id),
            None,
        )
        if variant is None:
            raise ValueError(f"Variant {variant_id} does not belong to asset {asset_id}")

        target_asset.cover_variant_id = variant_id
        commit_asset_revision(target_asset, "user_confirmed")
        self._save_after_asset_mutation(source)
        return {
            "asset_type": asset_type,
            "asset_id": asset_id,
            "cover_variant_id": variant_id,
            "variant": {
                "id": variant.id,
                "url": variant.url,
                "created_at": variant.created_at,
            },
        }

    def select_asset_variant(self, script_id: str, asset_id: str, asset_type: str, variant_id: str, generation_type: str = None) -> Script:
        """Selects a specific variant for an asset."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
            
        target_asset = None
        source = "script"
        if asset_type in ("character", "scene", "prop"):
            target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target_asset is None:
                raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        if asset_type == "character":
            if target_asset:
                # If generation_type is specified, only select from that specific asset
                if generation_type == "full_body":
                    variant = self._select_variant_in_asset(target_asset.full_body_asset, variant_id)
                    if variant:
                        target_asset.full_body_image_url = variant.url
                        target_asset.image_url = variant.url  # Legacy sync
                elif generation_type == "three_view":
                    variant = self._select_variant_in_asset(target_asset.three_view_asset, variant_id)
                    if variant:
                        target_asset.three_view_image_url = variant.url
                elif generation_type == "headshot":
                    variant = self._select_variant_in_asset(target_asset.headshot_asset, variant_id)
                    if variant:
                        target_asset.headshot_image_url = variant.url
                        target_asset.avatar_url = variant.url  # Sync avatar
                elif generation_type == "reference_sheet":
                    # R2V v2: reference_sheet is the canonical asset unit for
                    # the CastWorkbench flow. Selecting a variant here updates
                    # selected_image_id + legacy image_url so the rest of the
                    # app (storyboard reference, etc.) sees the pick.
                    variant = self._select_variant_in_asset(getattr(target_asset, "reference_sheet", None), variant_id)
                    if variant:
                        if target_asset.reference_sheet:
                            target_asset.reference_sheet.selected_image_id = variant.id
                        target_asset.image_url = variant.url
                else:
                    # Legacy fallback: search all assets (for backward compatibility)
                    variant = self._select_variant_in_asset(target_asset.reference_sheet, variant_id)
                    if not variant:
                        variant = self._select_variant_in_asset(target_asset.full_body_asset, variant_id)
                        if variant:
                            target_asset.full_body_image_url = variant.url
                            target_asset.image_url = variant.url

                    if not variant:
                        variant = self._select_variant_in_asset(target_asset.three_view_asset, variant_id)
                        if variant:
                            target_asset.three_view_image_url = variant.url

                    if not variant:
                        variant = self._select_variant_in_asset(target_asset.headshot_asset, variant_id)
                        if variant:
                            target_asset.headshot_image_url = variant.url
                            target_asset.avatar_url = variant.url
                        
        elif asset_type == "scene":
            if target_asset:
                variant = self._select_variant_in_asset(target_asset.image_asset, variant_id)
                if variant:
                    target_asset.image_url = variant.url

        elif asset_type == "prop":
            if target_asset:
                variant = self._select_variant_in_asset(target_asset.image_asset, variant_id)
                if variant:
                    target_asset.image_url = variant.url

        elif asset_type == "storyboard_frame":
            target_asset = next((f for f in script.frames if f.id == asset_id), None)
            if target_asset:
                # Check rendered_image_asset
                variant = self._select_variant_in_asset(target_asset.rendered_image_asset, variant_id)
                if variant:
                    target_asset.rendered_image_url = variant.url
                    target_asset.image_url = variant.url # Main image is rendered one
                
                # Also check image_asset (sketch)?
                if not variant:
                    variant = self._select_variant_in_asset(target_asset.image_asset, variant_id)
                    # If sketch, maybe don't update main image_url if rendered exists?
                    # For now, let's assume we only select rendered variants for frames usually.

        if asset_type in ("character", "scene", "prop"):
            if variant is None:
                raise ValueError(f"Variant {variant_id} does not belong to asset {asset_id}")
            if asset_type == "character":
                target_asset.cover_variant_id = variant.id
                target_asset.image_url = variant.url
            commit_asset_revision(target_asset, "user_confirmed")
        self._save_after_asset_mutation(source)
        return script

    def delete_asset_variant(self, script_id: str, asset_id: str, asset_type: str, variant_id: str) -> Script:
        """Deletes a specific variant from an asset."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        source = "script"
        deleted = False
        target_asset = None
        if asset_type in ("character", "scene", "prop"):
            target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target_asset is None:
                raise ValueError(f"Asset {asset_id} of type {asset_type} not found")

        if asset_type == "character":
            if target_asset.asset_pack and any(
                item.variant_id == variant_id and item.revision == target_asset.asset_pack.current_revision
                for item in target_asset.asset_pack.revisions
            ):
                raise ValueError("当前角色锚点不能删除，请先选择其他图片作为锚点")
            related_scripts = [script] if source == "script" else [
                item for item in self.scripts.values()
                if source != "series" or item.series_id == script.series_id
            ]
            if any(item.selected_asset_id == asset_id and item.selected_variant_id == variant_id
                   for project in related_scripts for item in project.episode_character_uses):
                raise ValueError("此变体仍用于已确认的剧集造型，请先更换该造型")
            for field, legacy_url_field in (
                ("reference_sheet", "image_url"),
                ("full_body_asset", "image_url"),
                ("three_view_asset", "three_view_image_url"),
                ("headshot_asset", "headshot_image_url"),
            ):
                image_asset = getattr(target_asset, field, None)
                if self._delete_variant_in_asset(image_asset, variant_id):
                    selected = self._selected_image_variant(image_asset)
                    setattr(target_asset, legacy_url_field, selected.url if selected else None)
                    if field == "headshot_asset":
                        target_asset.avatar_url = selected.url if selected else None
                    deleted = True
                    break

        elif asset_type in ("scene", "prop"):
            deleted = self._delete_variant_in_asset(target_asset.image_asset, variant_id)
            if deleted:
                selected = self._selected_image_variant(target_asset.image_asset)
                target_asset.image_url = selected.url if selected else None

        elif asset_type == "storyboard_frame":
            target_asset = next((f for f in script.frames if f.id == asset_id), None)
            if target_asset:
                if self._delete_variant_in_asset(target_asset.rendered_image_asset, variant_id):
                    deleted = True
                    if target_asset.rendered_image_asset.selected_id:
                        selected = next((v for v in target_asset.rendered_image_asset.variants if v.id == target_asset.rendered_image_asset.selected_id), None)
                        target_asset.rendered_image_url = selected.url if selected else None
                        target_asset.image_url = selected.url if selected else None
                    else:
                        target_asset.rendered_image_url = None
                        # Don't clear image_url if it might fall back to sketch? 
                        # For now, clear it if rendered is cleared.
                        target_asset.image_url = None

        if not deleted:
            raise ValueError(f"Variant {variant_id} not found")

        if (
            asset_type in ("character", "scene", "prop")
            and target_asset is not None
            and getattr(target_asset, "cover_variant_id", None) == variant_id
        ):
            target_asset.cover_variant_id = None

        if asset_type in ("character", "scene", "prop"):
            commit_asset_revision(target_asset, "user_confirmed")

        cleaned_frame_selection = False
        cleaned_cross_project_references = False
        # A deleted variant must not remain a live Shot Design input.  VideoTask
        # keeps its own immutable asset/media snapshot, so clearing frame-owned
        # references does not alter an already generated or locked video.
        for owner_script in self.scripts.values():
            for frame in owner_script.frames:
                package = frame.reference_package
                package_refs = [item for item in package.references
                                if not (item.source_asset_id == asset_id
                                        and item.source_variant_id == variant_id)]
                package_pins = [item for item in package.asset_revision_pins
                                if not (item.asset_id == asset_id and item.variant_id == variant_id)]
                package_changed = len(package_refs) != len(package.references) or len(package_pins) != len(package.asset_revision_pins)
                if package_changed:
                    package.references = package_refs
                    package.asset_revision_pins = package_pins
                    package.confirmed = False
                    package.revision += 1
                    package.updated_at = time.time()
                    cleaned_cross_project_references = True
                projection = frame.reference_visual_projection
                if (projection and projection.source_asset_id == asset_id
                        and projection.source_variant_id == variant_id):
                    frame.reference_visual_projection = None
                    cleaned_cross_project_references = True
                visual_design = frame.shot_visual_design
                if (visual_design and visual_design.source_asset_id == asset_id
                        and visual_design.source_variant_id == variant_id):
                    frame.shot_visual_design = None
                    cleaned_cross_project_references = True
                manifest = frame.consistency_manifest
                if manifest and any(
                    pin.asset_id == asset_id and pin.variant_id == variant_id
                    for pin in manifest.asset_revision_pins
                ):
                    frame.consistency_manifest = None
                    cleaned_cross_project_references = True
                selection = frame.workbench_reference_variant_ids
                if not selection:
                    continue
                next_ids = [item for item in selection.get(asset_id, []) if item != variant_id]
                if next_ids == selection.get(asset_id, []):
                    continue
                if next_ids:
                    selection[asset_id] = next_ids
                else:
                    selection.pop(asset_id, None)
                cleaned_frame_selection = True

        self._save_after_asset_mutation(source)
        if source != "script" and (cleaned_frame_selection or cleaned_cross_project_references):
            self._save_data()
        elif source == "script" and cleaned_cross_project_references:
            self._save_data()
        return script

    def update_model_settings(self, script_id: str, t2i_model: str = None, i2i_model: str = None, i2v_model: str = None, r2v_model: str = None, character_aspect_ratio: str = None, scene_aspect_ratio: str = None, prop_aspect_ratio: str = None, storyboard_aspect_ratio: str = None, image_model: str = None) -> Script:
        """Updates the model settings for a script."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")

        if t2i_model:
            script.model_settings.t2i_model = t2i_model
        if i2i_model:
            script.model_settings.i2i_model = i2i_model
        if i2v_model:
            script.model_settings.i2v_model = i2v_model
        if r2v_model:
            script.model_settings.r2v_model = r2v_model
        if image_model:
            script.model_settings.image_model = image_model
        if character_aspect_ratio:
            script.model_settings.character_aspect_ratio = character_aspect_ratio
        if scene_aspect_ratio:
            script.model_settings.scene_aspect_ratio = scene_aspect_ratio
        if prop_aspect_ratio:
            script.model_settings.prop_aspect_ratio = prop_aspect_ratio
        if storyboard_aspect_ratio:
            script.model_settings.storyboard_aspect_ratio = storyboard_aspect_ratio

        self._save_data()
        return script

    def _set_variant_favorite(self, image_asset: Any, variant_id: str, is_favorited: bool) -> bool:
        """Helper to set favorite status of a variant. Returns True if found."""
        if not image_asset:
            return False
        variants = getattr(image_asset, "image_variants", None)
        if variants is None:
            variants = getattr(image_asset, "variants", None)
        if not variants:
            return False
        for v in variants:
            if v.id == variant_id:
                v.is_favorited = is_favorited
                return True
        return False

    def toggle_variant_favorite(self, script_id: str, asset_id: str, asset_type: str, variant_id: str, is_favorited: bool, generation_type: str = None) -> Script:
        """Toggles the favorite status of a variant."""
        script = self.scripts.get(script_id)
        if not script:
            raise ValueError("Script not found")
        
        found = False
        source = "script"
        target_asset = None
        if asset_type in ("character", "scene", "prop"):
            target_asset, source = self._find_asset_with_source(script, asset_id, asset_type)
            if target_asset is None:
                raise ValueError(f"Asset {asset_id} of type {asset_type} not found")
        if asset_type == "character":
            fields = {
                "reference_sheet": "reference_sheet", "full_body": "full_body_asset",
                "three_view": "three_view_asset", "headshot": "headshot_asset",
            }
            containers = [fields[generation_type]] if generation_type in fields else list(fields.values())
            found = any(self._set_variant_favorite(getattr(target_asset, field, None), variant_id, is_favorited)
                        for field in containers)
        elif asset_type in ("scene", "prop"):
            found = self._set_variant_favorite(target_asset.image_asset, variant_id, is_favorited)
        elif asset_type == "storyboard_frame":
            target_asset = next((f for f in script.frames if f.id == asset_id), None)
            if target_asset:
                found = self._set_variant_favorite(target_asset.rendered_image_asset, variant_id, is_favorited) or \
                        self._set_variant_favorite(target_asset.image_asset, variant_id, is_favorited)

        if not found:
            raise ValueError(f"Variant {variant_id} not found")

        self._save_after_asset_mutation(source)
        return script

    # ============================================================
    # Series Storage & CRUD
    # ============================================================

    @staticmethod
    def _assembly_resource_kind(kind: str) -> str:
        if kind not in ("project", "series"):
            raise AssemblyPlanValidationError(
                "assembly scope must be 'project' or 'series'"
            )
        return kind

    def _validate_assembly_plan_references(
        self,
        scope: str,
        resource_id: str,
        plan: AssemblyEditPlan,
    ) -> None:
        """Validate stable source IDs against the current owner-scoped store.

        Pydantic validates the shape and timeline geometry.  This second
        boundary is intentionally here, next to persistence, because only the
        pipeline can prove that an episode/frame/task belongs to the resource
        being edited.  We do not resolve or persist signed URLs.
        """
        self._assembly_resource_kind(scope)
        if plan.scope != scope:
            raise AssemblyPlanValidationError(
                f"plan scope {plan.scope!r} does not match {scope!r} resource"
            )

        if scope == "project":
            resource = self.get_script(resource_id)
            if not resource:
                raise AssemblyPlanValidationError("Project not found")
            projects = {resource.id: resource}
        else:
            resource = self.get_series(resource_id)
            if not resource:
                raise AssemblyPlanValidationError("Series not found")
            projects = {}
            for episode_id in resource.episode_ids:
                episode = self.get_script(episode_id, resource.owner_profile_id)
                if episode:
                    projects[episode.id] = episode

        for lane in plan.lanes:
            # A marker lane is retained for editor compatibility, but markers
            # themselves live in plan.markers and never need media ownership.
            for clip in lane.clips:
                project_id = clip.source_project_id or clip.source_episode_id
                if project_id is not None and project_id not in projects:
                    raise AssemblyPlanValidationError(
                        f"clip {clip.id} references project outside {scope}: {project_id}"
                    )

                if clip.source_episode_id is not None:
                    if clip.source_episode_id not in projects:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} references episode outside series: "
                            f"{clip.source_episode_id}"
                        )
                    if scope == "project" and clip.source_episode_id != resource_id:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} references a different project episode"
                        )

                if clip.source_project_id is not None and scope == "project":
                    if clip.source_project_id != resource_id:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} references a different project"
                        )

                # Editorial video clips must have an unambiguous project and a
                # durable frame or task identity.  Audio clips may be external
                # or carry only a source_ref, so they remain less restrictive.
                if lane.kind == "video":
                    if project_id is None:
                        raise AssemblyPlanValidationError(
                            f"video clip {clip.id} requires source_project_id"
                        )
                    if not clip.source_frame_id and not clip.source_task_id:
                        raise AssemblyPlanValidationError(
                            f"video clip {clip.id} requires source_frame_id or source_task_id"
                        )

                source_project = projects.get(project_id) if project_id else None
                frame = None
                task = None
                if clip.source_frame_id:
                    if source_project is None:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} has a frame without a valid source project"
                        )
                    frame = next(
                        (item for item in source_project.frames
                         if item.id == clip.source_frame_id),
                        None,
                    )
                    if frame is None:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} references unknown frame "
                            f"{clip.source_frame_id}"
                        )

                if clip.source_task_id:
                    if source_project is None:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} has a task without a valid source project"
                        )
                    task = next(
                        (item for item in source_project.video_tasks
                         if item.id == clip.source_task_id),
                        None,
                    )
                    if task is None:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} references unknown video task "
                            f"{clip.source_task_id}"
                        )
                    task_project_id = getattr(task, "project_id", None)
                    if task_project_id and task_project_id != source_project.id:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} video task belongs to another project"
                        )
                    task_frame_id = getattr(task, "frame_id", None)
                    if clip.source_frame_id and task_frame_id and task_frame_id != clip.source_frame_id:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} task/frame references do not match"
                        )

                if frame is not None and clip.source_episode_id:
                    # The frame lookup above is deliberately episode-local;
                    # this check makes the relation explicit for series plans.
                    if source_project.id != clip.source_episode_id:
                        raise AssemblyPlanValidationError(
                            f"clip {clip.id} frame is not owned by source episode"
                        )
                if clip.source_media_id:
                    if source_project is None or not source_project.owner_profile_id:
                        raise AssemblyPlanValidationError(f"clip {clip.id} media has no valid owner")
                    media = get_media(source_project.owner_profile_id, clip.source_media_id, output_root=self.output_root)
                    if media is None:
                        raise AssemblyPlanValidationError(f"clip {clip.id} references unknown media {clip.source_media_id}")

        for marker in plan.markers:
            if marker.source_episode_id is None:
                continue
            if marker.source_episode_id not in projects:
                raise AssemblyPlanValidationError(
                    f"marker {marker.id} references episode outside {scope}: "
                    f"{marker.source_episode_id}"
                )
            if scope == "project" and marker.source_episode_id != resource_id:
                raise AssemblyPlanValidationError(
                    f"marker {marker.id} references a different project"
                )

    def get_assembly_plan(
        self,
        scope: str,
        resource_id: str,
    ) -> Optional[AssemblyEditPlan]:
        """Return an owner-scoped plan, or ``None`` for legacy resources."""
        self._assembly_resource_kind(scope)
        resource = (
            self.get_script(resource_id)
            if scope == "project"
            else self.get_series(resource_id)
        )
        if not resource:
            return None
        plan = getattr(resource, "assembly_plan", None)
        if plan is not None and plan.scope != scope:
            # Old/corrupt records should fail closed instead of being silently
            # interpreted as a plan for the other resource kind.
            raise AssemblyPlanValidationError(
                f"stored plan scope {plan.scope!r} does not match {scope!r}"
            )
        return plan

    def _resolve_assembly_video_source(
        self,
        clip: Any,
        source_project: Script,
    ) -> str:
        """Resolve one clip to a local, owner-scoped Motion output."""
        task = None
        frame = None
        if clip.source_frame_id:
            frame = next(
                (item for item in source_project.frames if item.id == clip.source_frame_id),
                None,
            )

        if clip.source_task_id:
            task = next(
                (item for item in source_project.video_tasks if item.id == clip.source_task_id),
                None,
            )
        elif frame and frame.selected_video_id:
            task = next(
                (item for item in source_project.video_tasks
                 if item.id == frame.selected_video_id),
                None,
            )

        if task is not None:
            if task.status != "completed":
                raise AssemblyPlanValidationError(
                    f"clip {clip.id} video task is not completed"
                )
            if task.owner_profile_id and task.owner_profile_id != source_project.owner_profile_id:
                raise AssemblyPlanValidationError(
                    f"clip {clip.id} video task belongs to another owner"
                )
            source_ref = task.video_url
        else:
            source_ref = frame.video_url if frame is not None else None

        if not source_ref:
            raise AssemblyPlanValidationError(
                f"clip {clip.id} has no rendered Motion output"
            )
        if source_ref.startswith(("http://", "https://")):
            raise AssemblyPlanValidationError(
                f"clip {clip.id} must use a local managed output"
            )

        try:
            if source_project.owner_profile_id:
                relative = resolve_studio_reference(
                    source_ref,
                    source_project.owner_profile_id,
                    output_root=self.output_root,
                )
                source_path = self._local_output_path(relative)
            else:
                source_path = self._local_output_path(source_ref)
        except (OSError, ValueError) as exc:
            raise AssemblyPlanValidationError(
                f"clip {clip.id} source is outside local managed output"
            ) from exc

        if not os.path.isfile(source_path):
            raise AssemblyPlanValidationError(
                f"clip {clip.id} source media is missing"
            )
        return source_path

    def render_assembly_plan(
        self,
        scope: str,
        resource_id: str,
        owner_profile_id: Optional[str] = None,
    ) -> Any:
        """Compile a saved Assembly timeline with source audio into one local MP4.

        This compiler mixes source audio with local project audio; subtitles export separately.
        Saving an edit plan never calls this method, and this method never submits a
        provider generation task.
        """
        self._assembly_resource_kind(scope)
        _validate_safe_id(resource_id, f"{scope}_id")
        resource = (
            self.get_script(resource_id, owner_profile_id)
            if scope == "project"
            else self.get_series(resource_id, owner_profile_id)
        )
        if not resource:
            raise AssemblyPlanValidationError(
                "Project not found" if scope == "project" else "Series not found"
            )
        plan = getattr(resource, "assembly_plan", None)
        if plan is None:
            raise AssemblyPlanValidationError("Assembly plan not found")

        # Revalidate at execution time: a referenced task or episode may have
        # changed since the plan was saved.
        self._validate_assembly_plan_references(scope, resource_id, plan)
        plan_revision = plan.revision

        audio_clips = [(lane.kind, clip) for lane in plan.lanes
                       if lane.kind in ("dialogue", "bgm", "sfx") and not lane.muted
                       for clip in lane.clips if clip.enabled]

        clips = sorted(
            [
                clip
                for lane in plan.lanes
                if lane.kind == "video" and not lane.muted
                for clip in lane.clips
                if clip.enabled
            ],
            key=lambda item: (item.timeline_start_ms, item.timeline_end_ms, item.id),
        )
        if not clips:
            raise AssemblyPlanValidationError("Assembly plan has no enabled video clips")

        cursor = 0
        for clip in clips:
            if clip.timeline_start_ms != cursor:
                if cursor == 0:
                    raise AssemblyPlanValidationError(
                        "Assembly video timeline must begin at 0"
                    )
                raise AssemblyPlanValidationError(
                    f"Assembly video timeline has a gap or overlap before clip {clip.id}"
                )
            cursor = clip.timeline_end_ms
        if cursor != plan.target_duration_ms:
            raise AssemblyPlanValidationError(
                "Assembly video timeline must end at target_duration_ms"
            )

        if scope == "project":
            projects = {resource.id: resource}
        else:
            projects = {
                episode_id: self.get_script(episode_id, resource.owner_profile_id)
                for episode_id in resource.episode_ids
            }

        source_paths: List[str] = []
        for clip in clips:
            project_id = clip.source_project_id or clip.source_episode_id
            source_project = projects.get(project_id)
            if source_project is None:
                raise AssemblyPlanValidationError(
                    f"clip {clip.id} source project is unavailable"
                )
            source_paths.append(
                self._resolve_assembly_video_source(clip, source_project)
            )

        audio_paths = []
        for kind, clip in audio_clips:
            project_id = clip.source_project_id or clip.source_episode_id
            source_project = projects.get(project_id)
            if source_project is None:
                raise AssemblyPlanValidationError(f"audio clip {clip.id} requires a valid source project")
            frame = next((item for item in source_project.frames if item.id == clip.source_frame_id), None)
            media = get_media(source_project.owner_profile_id, clip.source_media_id, output_root=self.output_root) if clip.source_media_id and source_project.owner_profile_id else None
            source_ref = (media.get("storage_key") if media else None) or (source_project.bgm_url if kind == "bgm" else
                          getattr(frame, "audio_url" if kind == "dialogue" else "sfx_url", None))
            if not source_ref or source_ref.startswith(("http://", "https://")):
                raise AssemblyPlanValidationError(f"audio clip {clip.id} requires local project audio")
            try:
                relative = (resolve_studio_reference(source_ref, source_project.owner_profile_id,
                            output_root=self.output_root) if source_project.owner_profile_id else source_ref)
                path = self._local_output_path(relative)
            except (OSError, ValueError) as exc:
                raise AssemblyPlanValidationError(f"audio clip {clip.id} is outside managed output") from exc
            if not os.path.isfile(path):
                raise AssemblyPlanValidationError(f"audio clip {clip.id} source media is missing")
            audio_paths.append(path)

        ffmpeg_path = get_ffmpeg_path()
        if not ffmpeg_path:
            raise RuntimeError(
                "FFmpeg is required for Assembly rendering. "
                + get_ffmpeg_install_instructions()
            )
        ffprobe_path = get_ffprobe_path(ffmpeg_path)
        if not ffprobe_path:
            raise RuntimeError("FFprobe is required for Assembly source audio inspection")
        output_dir = self._owner_output_dir(resource, "video")
        os.makedirs(output_dir, exist_ok=True)
        output_path = _safe_resolve_path(output_dir, f"assembly_{scope}_{resource_id}_{uuid.uuid4().hex}.mp4")
        from .assembly_compiler import compile_assembly
        try:
            compile_assembly(plan, source_paths, audio_clips, audio_paths, output_path, ffmpeg_path, ffprobe_path)
        except ValueError as exc:
            raise AssemblyPlanValidationError(str(exc)) from exc

        with self._save_lock:
            current = (
                self.get_script(resource_id, owner_profile_id)
                if scope == "project"
                else self.get_series(resource_id, owner_profile_id)
            )
            current_plan = getattr(current, "assembly_plan", None) if current else None
            if current_plan is None or current_plan.revision != plan_revision:
                try:
                    os.remove(output_path)
                except OSError:
                    pass
                raise AssemblyPlanConflictError(
                    "assembly plan changed while rendering",
                    current_revision=(current_plan.revision if current_plan else None),
                )
            current.merged_video_url = os.path.relpath(output_path, self.output_root)
            current.updated_at = time.time()
            if scope == "project":
                self._save_data()
            else:
                self._save_series_data_unlocked()
        return current

    def save_assembly_plan(
        self,
        scope: str,
        resource_id: str,
        plan: AssemblyEditPlan,
        expected_revision: Optional[int] = None,
    ) -> AssemblyEditPlan:
        """Persist a validated plan with optimistic revision checking.

        New plans start at revision 1.  Existing plans require the caller to
        send the current revision (either ``expected_revision`` or the plan's
        revision) and are returned with an incremented revision.
        """
        self._assembly_resource_kind(scope)
        with self._save_lock:
            resource = (
                self.get_script(resource_id)
                if scope == "project"
                else self.get_series(resource_id)
            )
            if not resource:
                raise AssemblyPlanValidationError(
                    "Project not found" if scope == "project" else "Series not found"
                )

            current = getattr(resource, "assembly_plan", None)
            if current is None:
                if expected_revision not in (None, 1):
                    raise AssemblyPlanConflictError(
                        "assembly plan does not exist; expected_revision must be 1",
                        current_revision=None,
                    )
                if plan.revision != 1:
                    raise AssemblyPlanConflictError(
                        "new assembly plan must start at revision 1",
                        current_revision=None,
                    )
                saved = plan
            else:
                requested_revision = (
                    expected_revision
                    if expected_revision is not None
                    else plan.revision
                )
                if requested_revision != current.revision:
                    raise AssemblyPlanConflictError(
                        "stale assembly plan revision",
                        current_revision=current.revision,
                    )
                saved = plan.model_copy(
                    update={"revision": current.revision + 1}
                )

            # Check the references after the optimistic-concurrency boundary.
            # A stale client receives 409 even if another editor changed or
            # removed one of its now-old source references.
            self._validate_assembly_plan_references(scope, resource_id, plan)

            resource.assembly_plan = saved
            resource.updated_at = time.time()
            if scope == "project":
                self._save_data()
            else:
                self._save_series_data_unlocked()
            return saved

    def _load_series_data(self) -> Dict[str, Series]:
        if not os.path.exists(self.series_data_file):
            return {}
        try:
            with open(self.series_data_file, 'r') as f:
                data = json.load(f)
                return {k: Series(**v) for k, v in data.items()}
        except Exception as e:
            logger.error(f"Failed to load series data: {e}")
            return {}

    def _save_series_data_unlocked(self):
        """Save series data without acquiring the lock (caller must hold self._save_lock)."""
        try:
            for series in self.series_store.values():
                for asset in series.characters + series.scenes + series.props:
                    commit_asset_revision(asset)
            _atomic_json_write(
                self.series_data_file,
                {k: v.model_dump() for k, v in self.series_store.items()},
            )
        except Exception as e:
            logger.error(f"Failed to save series data: {e}")
            raise

    def _save_series_data(self):
        """Save series data with thread lock."""
        with self._save_lock:
            self._save_series_data_unlocked()

    # ============================================================
    # Global Asset Library Storage (project-independent shared pool)
    # ============================================================

    def _load_library_data(self) -> GlobalAssetLibrary:
        if not os.path.exists(self.library_data_file):
            return GlobalAssetLibrary()
        try:
            with open(self.library_data_file, 'r') as f:
                data = json.load(f)
                return GlobalAssetLibrary(**data)
        except Exception as e:
            logger.error(f"Failed to load library data: {e}")
            return GlobalAssetLibrary()

    def _save_library_data_unlocked(self):
        """Save global library data without acquiring the lock (caller must hold self._save_lock)."""
        try:
            for asset in (self.library_store.characters + self.library_store.scenes
                          + self.library_store.props):
                commit_asset_revision(asset)
            _atomic_json_write(self.library_data_file, self.library_store.model_dump())
        except Exception as e:
            logger.error(f"Failed to save library data: {e}")
            raise

    def _save_library_data(self):
        """Save global library data with thread lock."""
        with self._save_lock:
            self._save_library_data_unlocked()

    # ------------------------------------------------------------------
    # Global Asset Library — CRUD + feed channels (iFrame Core shared pool)
    # ------------------------------------------------------------------
    # These methods are the single source of truth for mutating the
    # project-independent library. Both the /library/assets endpoints and
    # the Playground "录入资产库" flow call them, so the wiring stays
    # consistent. The library is curated/opt-in (anti-bloat): nothing is
    # auto-ingested here.

    def _library_raw_list_for_type(self, asset_type: str) -> List:
        """Return the live list backing the given asset type in the global
        library (so callers can append/iterate). Raises on unknown type."""
        if asset_type == "character":
            return self.library_store.characters
        elif asset_type == "scene":
            return self.library_store.scenes
        elif asset_type == "prop":
            return self.library_store.props
        raise ValueError(f"Invalid asset type: {asset_type}")

    def _library_list_for_type(
        self,
        asset_type: str,
        owner_profile_id: Optional[str] = None,
    ) -> List:
        raw = self._library_raw_list_for_type(asset_type)
        requested_owner = self._requested_owner_profile_id(owner_profile_id)
        if not requested_owner:
            return raw
        return [asset for asset in raw if owned_by(asset, requested_owner)]

    def _find_library_asset(self, asset_type: str, asset_id: str):
        """Locate a global library asset by (type, id). Raises ValueError
        when the type is invalid or the id is absent."""
        target_list = self._library_list_for_type(asset_type)
        asset = next((a for a in target_list if a.id == asset_id), None)
        if asset is None:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found in library")
        return asset

    @staticmethod
    def _validated_asset_name(name: Any) -> str:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise InvalidAssetName("Asset name must be between 1 and 200 characters")
        return name.strip()

    def list_library_assets(self) -> GlobalAssetLibrary:
        """Return the global shared asset pool container (characters /
        scenes / props). Mirrors get_series for the library scope."""
        owner_profile_id = self._requested_owner_profile_id()
        if not owner_profile_id:
            return self.library_store
        return GlobalAssetLibrary(
            characters=self._library_list_for_type("character", owner_profile_id),
            scenes=self._library_list_for_type("scene", owner_profile_id),
            props=self._library_list_for_type("prop", owner_profile_id),
        )

    def create_library_asset(self, asset_type: str, payload: Dict[str, Any]):
        """Create a new global library asset of `asset_type`
        ("character" | "scene" | "prop") from a plain payload dict, persist
        it, and return the created asset object.

        Mirrors the series quick-create endpoints
        (create_series_character/scene/prop) but targets the
        project-independent global pool. Tolerates a partial payload (used
        by the Playground录入 flow, which calls this directly rather than
        through a request model). Recognized payload keys: name,
        description, image_url, image_origin, persona (characters), voice_id
        (characters)."""
        from .models import Character, Scene, Prop, AssetUnit, ImageAsset, ImageVariant
        with self._save_lock:
            payload = dict(payload or {})
            owner_user_id = self._requested_owner_user_id()
            owner_profile_id = self._requested_owner_profile_id()
            name = payload.get("name") or "未命名"
            description = payload.get("description") or ""
            image_url = payload.get("image_url")
            image_origin = payload.get("image_origin")
            if image_origin not in (None, "upload", "workbench"):
                raise ValueError("Invalid image origin")
            initial_variant = None
            initial_variants: List[ImageVariant] = []
            for item in payload.get("initial_variants") or []:
                if not isinstance(item, dict) or not item.get("image_url"):
                    continue
                initial_variants.append(ImageVariant(
                    id=f"img_{uuid.uuid4().hex[:12]}",
                    url=item["image_url"],
                    is_uploaded_source=item.get("image_origin") == "upload",
                    upload_type=item.get("upload_type") or "image",
                    source_origin=item.get("image_origin"),
                    reference_view_role=item.get("reference_view_role"),
                    reference_distance=item.get("reference_distance"),
                ))
            if image_url:
                initial_variant = ImageVariant(
                    id=f"img_{uuid.uuid4().hex[:12]}",
                    url=image_url,
                    is_uploaded_source=image_origin == "upload",
                    upload_type="image" if image_origin == "upload" else None,
                    source_origin=image_origin,
                    source_generation_id=payload.get("source_generation_id") if image_origin == "workbench" else None,
                    source_output_id=payload.get("source_output_id") if image_origin == "workbench" else None,
                )
                initial_variants.insert(0, initial_variant)
            if asset_type == "character":
                ref_sheet = AssetUnit()
                if initial_variants:
                    ref_sheet.image_variants.extend(initial_variants)
                    ref_sheet.selected_image_id = initial_variants[0].id
                asset = Character(
                    id=f"char_{uuid.uuid4().hex[:12]}",
                    owner_user_id=owner_user_id,
                    owner_profile_id=owner_profile_id,
                    name=name,
                    description=description,
                    persona=payload.get("persona") or "",
                    voice_id=payload.get("voice_id"),
                    reference_sheet=ref_sheet,
                )
            elif asset_type == "scene":
                image_asset = ImageAsset()
                if initial_variants:
                    image_asset.variants.extend(initial_variants)
                    image_asset.selected_id = initial_variants[0].id
                asset = Scene(
                    id=f"scene_{uuid.uuid4().hex[:12]}",
                    owner_user_id=owner_user_id,
                    owner_profile_id=owner_profile_id,
                    name=name,
                    description=description,
                    image_url=image_url,
                    image_asset=image_asset,
                )
            elif asset_type == "prop":
                image_asset = ImageAsset()
                if initial_variants:
                    image_asset.variants.extend(initial_variants)
                    image_asset.selected_id = initial_variants[0].id
                asset = Prop(
                    id=f"prop_{uuid.uuid4().hex[:12]}",
                    owner_user_id=owner_user_id,
                    owner_profile_id=owner_profile_id,
                    name=name,
                    description=description,
                    image_url=image_url,
                    image_asset=image_asset,
                )
            else:
                raise ValueError(f"Invalid asset type: {asset_type}")
            self._library_raw_list_for_type(asset_type).append(asset)
            self._save_library_data_unlocked()
            return asset

    def update_library_asset(self, asset_type: str, asset_id: str, patch: Dict[str, Any]):
        """Patch attributes of a global library asset and persist. Mirrors
        update_series_asset_attributes — only sets keys that exist on the
        asset, and never touches id/status (use create/delete to manage
        those)."""
        with self._save_lock:
            asset = self._find_library_asset(asset_type, asset_id)
            if "name" in patch:
                patch = {**patch, "name": self._validated_asset_name(patch["name"])}
            for key, value in (patch or {}).items():
                if hasattr(asset, key) and key not in (
                    "id",
                    "status",
                    "owner_user_id",
                    "owner_profile_id",
                ):
                    setattr(asset, key, value)
            self._save_library_data_unlocked()
            return asset

    def _scan_library_asset_references(self, asset_type: str, asset_id: str) -> List[Dict[str, Any]]:
        """Find every storyboard frame (across all projects and series) that
        references the given asset id through the type-appropriate field:
        scene -> frame.scene_id, character -> frame.character_ids,
        prop -> frame.prop_ids. Returns a list of referrer descriptors
        (empty when nothing references it). Used by delete_library_asset for
        design Q2 reference integrity.

        Note: Series currently hold no frames of their own (their frames live
        in episode Scripts, which are in self.scripts), so the series loop is
        a defensive no-op today via getattr — kept so the scan stays correct
        if Series ever gains a frames list."""
        references: List[Dict[str, Any]] = []

        def _frame_hits(frame) -> bool:
            if asset_type == "scene":
                return getattr(frame, "scene_id", None) == asset_id
            if asset_type == "character":
                return asset_id in (getattr(frame, "character_ids", None) or [])
            if asset_type == "prop":
                return asset_id in (getattr(frame, "prop_ids", None) or [])
            return False

        def _scan(owner_kind: str, owner_id: str, owner, frames) -> None:
            for frame in frames or []:
                if _frame_hits(frame):
                    references.append({
                        "owner_kind": owner_kind,
                        "owner_id": owner_id,
                        "owner_title": getattr(owner, "title", None),
                        "frame_id": getattr(frame, "id", None),
                    })

        owner_profile_id = self._requested_owner_profile_id()
        for sid, script in (getattr(self, "scripts", {}) or {}).items():
            if owner_profile_id and not owned_by(script, owner_profile_id):
                continue
            _scan("project", sid, script, getattr(script, "frames", None))
        for sid, series in (getattr(self, "series_store", {}) or {}).items():
            if owner_profile_id and not owned_by(series, owner_profile_id):
                continue
            _scan("series", sid, series, getattr(series, "frames", None))
        return references

    def delete_library_asset(self, asset_type: str, asset_id: str, force: bool = False) -> None:
        """Hard-delete a global library asset.

        Design Q2 (reference integrity): unless ``force`` is True, scan all
        project/series storyboard frames first; if any still reference this
        asset (scene_id / character_ids / prop_ids) the delete is refused via
        ``LibraryAssetInUseError`` (API maps to HTTP 409 and lists referrers).
        With ``force=True`` the asset is removed anyway, leaving those frame
        references dangling (the asset resolver simply drops the unknown id).

        Raises ValueError when the asset (or asset type) is absent — this is
        checked BEFORE the reference scan so a missing id still maps to 404."""
        with self._save_lock:
            visible_assets = self._library_list_for_type(asset_type)
            target_asset = next((a for a in visible_assets if a.id == asset_id), None)
            if target_asset is None:
                raise ValueError(f"Asset {asset_id} of type {asset_type} not found in library")
            if not force:
                refs = self._scan_library_asset_references(asset_type, asset_id)
                if refs:
                    raise LibraryAssetInUseError(asset_type, asset_id, refs)
            for episode in self.scripts.values():
                if asset_id in {item.id for item in self.resolve_episode_assets(episode)[
                    {"character": "characters", "scene": "scenes", "prop": "props"}[asset_type]]}:
                    self.retire_episode_plan_asset(episode, asset_type, asset_id)
            target_list = self._library_raw_list_for_type(asset_type)
            kept = [a for a in target_list if a is not target_asset]
            if asset_type == "character":
                self.library_store.characters = kept
            elif asset_type == "scene":
                self.library_store.scenes = kept
            else:  # prop
                self.library_store.props = kept
            self._save_library_data_unlocked()
            self._save_data()

    def promote_asset_to_library(self, source_kind: str, source_id: str, asset_type: str, asset_id: str):
        """Deep-copy an asset from a Project (episode) or Series into the
        global library with a fresh id, persist, and return the new asset.

        Reuses the import_assets_from_series deepcopy + new-uuid pattern.
        The source asset is left intact (D1 活引用: promotion is additive;
        fork-on-use of the original is a documented follow-up, design Q3).
        `source_kind` ∈ {"project", "series"}."""
        import copy
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset type: {asset_type}")
        with self._save_lock:
            if source_kind == "series":
                container = self.get_series(source_id)
                if not container:
                    raise ValueError("Source series not found")
            elif source_kind == "project":
                container = self.get_script(source_id)
                if not container:
                    raise ValueError("Source project not found")
            else:
                raise ValueError(f"Invalid source kind: {source_kind}")

            if asset_type == "character":
                src_list = container.characters
            elif asset_type == "scene":
                src_list = container.scenes
            else:  # prop
                src_list = container.props
            source_asset = next((a for a in src_list if a.id == asset_id), None)
            if source_asset is None:
                raise ValueError(
                    f"Asset {asset_id} of type {asset_type} not found in {source_kind} {source_id}"
                )

            new_asset = copy.deepcopy(source_asset)
            new_asset.id = str(uuid.uuid4())
            new_asset.owner_user_id = self._requested_owner_user_id()
            new_asset.owner_profile_id = self._requested_owner_profile_id()
            self._library_raw_list_for_type(asset_type).append(new_asset)
            self._save_library_data_unlocked()
            return new_asset

    def fork_library_asset_to_project(self, script_id: str, asset_type: str, library_asset_id: str):
        """Deep-copy a *global library* asset into a project's local asset list
        with a fresh id, persist the project, and return the new (now
        project-owned) asset.

        This is the inverse direction of promote_asset_to_library and the
        "按需 fork" of design Q3: under D1 活引用 semantics a project references
        shared library assets live; forking materializes an independent,
        editable local copy so subsequent edits no longer touch the shared
        original. The source library asset is left intact (additive).

        Raises ValueError when the project, asset type, or library asset is
        absent. ``asset_type`` ∈ {"character", "scene", "prop"}."""
        import copy
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset type: {asset_type}")
        with self._save_lock:
            script = self.get_script(script_id)
            if not script:
                raise ValueError(f"Project not found: {script_id}")
            # _find_library_asset raises ValueError when the id/type is absent.
            source_asset = self._find_library_asset(asset_type, library_asset_id)
            new_asset = copy.deepcopy(source_asset)
            prefix = {"character": "char", "scene": "scene", "prop": "prop"}[asset_type]
            new_asset.id = f"{prefix}_{uuid.uuid4().hex[:12]}"
            if asset_type == "character":
                script.characters.append(new_asset)
            elif asset_type == "scene":
                script.scenes.append(new_asset)
            else:  # prop
                script.props.append(new_asset)
            script.updated_at = time.time()
            self._save_data()
            return new_asset

    def fork_library_asset_to_series(self, series_id: str, asset_type: str, library_asset_id: str):
        """Deep-copy a global library asset into a series shared asset list."""
        import copy
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset type: {asset_type}")
        with self._save_lock:
            series = self.series_store.get(series_id)
            if not series:
                raise ValueError(f"Series not found: {series_id}")
            source_asset = self._find_library_asset(asset_type, library_asset_id)
            new_asset = copy.deepcopy(source_asset)
            prefix = {"character": "char", "scene": "scene", "prop": "prop"}[asset_type]
            new_asset.id = f"{prefix}_{uuid.uuid4().hex[:12]}"
            new_asset.owner_user_id = series.owner_user_id
            new_asset.owner_profile_id = series.owner_profile_id
            target = {"character": series.characters, "scene": series.scenes, "prop": series.props}[asset_type]
            target.append(new_asset)
            series.updated_at = time.time()
            self._save_series_data_unlocked()
            return new_asset

    def create_series(
        self,
        title: str,
        description: str = "",
        workflow_mode: str = "i2v_legacy",
        content_mode: str = "scripted",
        default_generation_mode: str = "r2v",
        owner_user_id: Optional[str] = None,
        owner_profile_id: Optional[str] = None,
        source_script_document_id: Optional[str] = None,
    ) -> Series:
        """Create a new Series."""
        initial_settings = self._initial_model_settings(owner_user_id, owner_profile_id)
        with self._save_lock:
            series = Series(
                id=str(uuid.uuid4()),
                owner_user_id=owner_user_id,
                owner_profile_id=owner_profile_id,
                source_script_document_id=source_script_document_id,
                model_settings=initial_settings,
                title=title,
                description=description,
                workflow_mode=workflow_mode,
                content_mode=content_mode,
                default_generation_mode=default_generation_mode,
                created_at=time.time(),
                updated_at=time.time(),
            )
            self.series_store[series.id] = series
            self._save_series_data_unlocked()
            return series

    def ensure_authoring_series(
        self, root_document_id: str, title: str, episode_numbers: Dict[str, int],
        workflow_mode: str, owner_user_id: str, owner_profile_id: str,
        requested_series_id: Optional[str] = None,
    ) -> Series:
        """Bind already-created authoring episodes without replacing production data.

        Called under the same lock as handoff creation. Root identity, rather
        than title or entry order, determines the series and episode numbers.
        """
        with self._save_lock:
            matches = [series for series in self.list_series(owner_profile_id)
                       if series.source_script_document_id == root_document_id]
            if len(matches) > 1:
                raise ValueError("总纲关联了多个制作系列，请先整理系列归属")
            series = matches[0] if matches else None
            if requested_series_id and (not series or series.id != requested_series_id):
                raise ValueError("分集必须进入总纲对应的制作系列")
            source_repairs = {}
            if series:
                # Older handoffs stored series membership but no source document
                # id. Validate the proposed links before changing or saving any
                # project so rejected handoffs cannot leave partial repairs.
                by_number = {number: document_id for document_id, number in episode_numbers.items()}
                for script in self.scripts.values():
                    if (script.owner_profile_id == owner_profile_id
                            and script.id in series.episode_ids
                            and not script.source_script_document_id
                            and script.episode_number in by_number):
                        source_repairs[script.id] = by_number[script.episode_number]
            episodes = [script for script in self.list_scripts(owner_profile_id)
                        if source_repairs.get(script.id, script.source_script_document_id) in episode_numbers]
            if len({source_repairs.get(script.id, script.source_script_document_id)
                    for script in episodes}) != len(episodes):
                raise ValueError("同一分集关联了多个制作项目，请先整理分集归属")
            for script in episodes:
                if (script.series_id and script.series_id != (series.id if series else None)
                        and script.series_id in self.series_store):
                    raise ValueError("分集已归入其他系列，请先确认制作系列归属")
            if series:
                for script in self.scripts.values():
                    if (script.series_id == series.id or script.id in series.episode_ids):
                        if script.owner_profile_id != owner_profile_id:
                            raise ValueError("制作系列存在无效的分集归属")
                        if script not in episodes and script.episode_number in episode_numbers.values():
                            raise ValueError("制作系列中已有相同集号，请先整理分集归属")
            else:
                series = self.create_series(
                    title, workflow_mode=workflow_mode, owner_user_id=owner_user_id,
                    owner_profile_id=owner_profile_id,
                    source_script_document_id=root_document_id,
                )
            changed = False
            for script in episodes:
                if script.id in source_repairs:
                    script.source_script_document_id = source_repairs[script.id]
                    changed = True
                number = episode_numbers[script.source_script_document_id]
                if (script.series_id != series.id or script.episode_number != number
                        or script.id not in series.episode_ids):
                    script.series_id, script.episode_number = series.id, number
                    if script.id not in series.episode_ids:
                        series.episode_ids.append(script.id)
                    changed = True
            ordered = sorted(series.episode_ids, key=lambda episode_id:
                             self.scripts[episode_id].episode_number or 0
                             if episode_id in self.scripts else 0)
            if ordered != series.episode_ids:
                series.episode_ids = ordered
                changed = True
            if changed:
                series.updated_at = time.time()
                self._save_data()
                self._save_series_data_unlocked()
            return series

    def update_series(self, series_id: str, updates: Dict[str, Any]) -> Series:
        """Update Series fields (title, description, etc.)."""
        with self._save_lock:
            series = self.get_series(series_id)
            if not series:
                raise ValueError("Series not found")
            # Validate before changing any fields; never retain caller-owned settings.
            updates = dict(updates)
            previous_settings = series.model_settings.model_dump()
            changed_defaults = {}
            if "model_settings" in updates:
                candidate = updates["model_settings"]
                if isinstance(candidate, ModelSettings):
                    candidate = candidate.model_dump()
                settings = ModelSettings.model_validate(candidate)
                updates["model_settings"] = settings
                changed_defaults = {
                    key: value for key, value in settings.model_dump().items()
                    if value != previous_settings[key]
                }
            if "extra_roster" in updates:
                if updates["extra_roster"] is None:
                    raise ValueError("Series extra roster must be a list")
                roster = [ExtraRosterEntry.model_validate(item) for item in updates["extra_roster"]]
                if len(roster) > 100 or len({item.extra_id for item in roster}) != len(roster):
                    raise ValueError("Series extra roster has duplicate IDs or exceeds 100 entries")
                roster_by_id = {item.extra_id: item for item in roster}
                for episode_id in series.episode_ids:
                    episode = self.scripts.get(episode_id)
                    if episode is None or episode.series_id != series_id:
                        continue
                    for frame in episode.frames:
                        for instance in frame.crowd_instances:
                            entry = roster_by_id.get(instance.extra_id or instance.template_id)
                            expected = "fixed_extra" if instance.extra_id else "extra_template"
                            if entry is None or entry.kind != expected:
                                raise ValueError("Series extra roster change would invalidate a shot reference")
                updates["extra_roster"] = roster
            for key, value in updates.items():
                if hasattr(series, key) and key not in ("id", "created_at", "episode_ids"):
                    if key == "art_direction" and isinstance(value, dict):
                        value = ArtDirection(**value)
                    if key == "art_direction" and series.art_direction and series.art_direction.director_profile:
                        if value is None:
                            value = ArtDirection(
                                selected_style_id="series-director", style_config={},
                                director_profile=series.art_direction.director_profile,
                            )
                        else:
                            value.director_profile = series.art_direction.director_profile
                    setattr(series, key, value)
            series.updated_at = time.time()
            self.series_store[series_id] = series
            projects_changed = False
            if changed_defaults:
                for episode_id in set(series.episode_ids):
                    episode = self.scripts.get(episode_id)
                    if (episode is None or episode.series_id != series_id
                            or episode.owner_profile_id != series.owner_profile_id):
                        continue
                    # Legacy compatibility: equality is not inheritance provenance.
                    matching_defaults = {
                        key: value for key, value in changed_defaults.items()
                        if getattr(episode.model_settings, key) == previous_settings[key]
                    }
                    if matching_defaults:
                        episode.model_settings = episode.model_settings.model_copy(
                            update=matching_defaults, deep=True,
                        )
                        episode.updated_at = series.updated_at
                        projects_changed = True
            self._save_series_data_unlocked()
            if projects_changed:
                self._save_data()
            return series

    def generate_extra_roster_proposals(self, series_id: str, brief: str, count: int = 6) -> List[Dict[str, Any]]:
        """Generate review-only extra candidates; never mutates the series roster."""
        series = self.get_series(series_id)
        if not series:
            raise ValueError("Series not found")
        if not brief.strip():
            raise ValueError("群演需求不能为空")
        count = max(1, min(int(count), 20))
        if not self.script_processor.is_configured:
            raise ValueError("LLM API Key 未配置。请在 API 配置中设置对应的 API Key 后重试。")
        context = {
            "series_title": series.title,
            "scenes": [{"name": scene.name, "description": scene.description} for scene in series.scenes[:20]],
            "existing_roster": [item.model_dump(mode="json") for item in series.extra_roster],
        }
        prompt = (
            f"你是AI短剧的群演资产设计师。根据需求生成{count}个可审核的群演候选。\\n"
            "候选只描述可观察的身份锚点、体型尺度、服装族和有限配件；不要写剧情、动作、镜头或随机抽卡保证。\\n"
            "区分 fixed_extra（近景可辨认的固定群演）和 extra_template（中远景人群模板）。\\n"
            "固定群演要有可比较的身高和体态；模板只写范围，不假装固定脸。\\n"
            "不得复用已有 extra_id。只返回 JSON 数组，每项字段：extra_id、label、kind、height、body_build、wardrobe、palette、props。\\n"
            f"项目上下文：{json.dumps(context, ensure_ascii=False)}\\n本次需求：{brief}"
        )
        content = self.script_processor.llm.chat(messages=[{"role": "user", "content": prompt}])
        from .llm import _strip_markdown_json
        data = json.loads(_strip_markdown_json(content))
        if not isinstance(data, list):
            raise ValueError("群演候选格式错误")
        existing = {item.extra_id for item in series.extra_roster}
        proposals = []
        for item in data[:count]:
            candidate = ExtraRosterEntry.model_validate(item)
            if candidate.extra_id in existing or any(row["extra_id"] == candidate.extra_id for row in proposals):
                continue
            proposals.append(candidate.model_dump(mode="json"))
        return proposals

    def delete_series(self, series_id: str) -> None:
        """Delete a Series and disassociate its episodes."""
        with self._save_lock:
            series = self.get_series(series_id)
            if not series:
                raise ValueError("Series not found")
            # Disassociate episodes
            for ep_id in series.episode_ids:
                script = self.get_script(ep_id)
                if script:
                    script.series_id = None
                    script.episode_number = None
            self._save_data()
            del self.series_store[series_id]
            self._save_series_data_unlocked()

    def delete_series_asset(self, series_id: str, asset_type: str, asset_id: str,
                            owner_profile_id: Optional[str] = None, force: bool = False) -> None:
        """Delete a shared asset while preserving confirmed shooting-plan references.

        Confirmed plan revisions are immutable history. ``force`` removes
        current storyboard/binding references while retaining historical plan
        IDs for later explicit replacement in a new revision.
        """
        collections = {"character": "characters", "scene": "scenes", "prop": "props"}
        if asset_type not in collections:
            raise ValueError("Invalid asset type")
        with self._save_lock:
            series = self.get_series(series_id, owner_profile_id)
            if not series:
                raise ValueError("Series not found")
            collection = getattr(series, collections[asset_type])
            if not any(item.id == asset_id for item in collection):
                raise ValueError("Series asset not found")
            if asset_type == "character" and any(
                item.project_character_id == asset_id or item.selected_asset_id == asset_id
                for episode in self.scripts.values() if episode.series_id == series_id
                for item in episode.episode_character_uses
            ):
                raise ValueError("Cannot delete a character used by a confirmed episode look")

            def cast_asset_ids(episode: Script, plan: DirectorShootingPlan,
                               cast: DirectorPlanCastBinding) -> List[str]:
                profiles = [item.profile for item in episode.director_profile_revisions]
                profiles.extend(item.profile for item in series.director_profile_revisions)
                if episode.art_direction and episode.art_direction.director_profile:
                    profiles.append(episode.art_direction.director_profile)
                if series.art_direction and series.art_direction.director_profile:
                    profiles.append(series.art_direction.director_profile)
                profile = next((item for item in profiles
                                if item.revision == plan.director_profile_revision
                                and item.content_hash == plan.director_profile_hash), None)
                person = next((item for item in profile.story_map.people
                               if item.person_id == cast.person_id), None) if profile and profile.story_map else None
                available = {item.id: item for item in episode.characters + series.characters}
                if person:
                    candidates = [item for item in person.variant_character_ids if item in available]
                else:
                    candidates = [item.id for item in available.values()
                                  if (item.base_character_id or item.id) == cast.person_id]
                if cast.era_variant_id in candidates:
                    return [cast.era_variant_id]
                return candidates if len(candidates) == 1 else []

            references = []
            plan_references = []
            for episode in self.get_series_episodes(series_id):
                if asset_type == "character" and asset_id in episode.episode_person_asset_bindings.values():
                    references.append({"owner_kind": "project", "owner_id": episode.id,
                                       "owner_title": episode.title, "person_asset_id": asset_id})
                if asset_type in ("scene", "prop"):
                    replacements = (episode.episode_scene_asset_replacements if asset_type == "scene"
                                    else episode.episode_prop_asset_replacements)
                    for source_id, current_id in replacements.items():
                        if current_id == asset_id:
                            references.append({"owner_kind": "project", "owner_id": episode.id,
                                               "owner_title": episode.title, "plan_asset_id": source_id})
                    if asset_type == "scene":
                        for requirement_id, current_id in episode.episode_plan_scene_asset_bindings.items():
                            if current_id == asset_id:
                                references.append({"owner_kind": "project", "owner_id": episode.id,
                                                   "owner_title": episode.title, "plan_requirement_id": requirement_id})
                for frame in episode.frames:
                    used = (frame.scene_id == asset_id if asset_type == "scene" else
                            asset_id in (frame.character_ids if asset_type == "character" else frame.prop_ids))
                    if used:
                        references.append({"owner_kind": "project", "owner_id": episode.id,
                                           "owner_title": episode.title, "frame_id": frame.id})
                for binding in episode.episode_asset_bindings:
                    if binding.asset_type == asset_type and binding.asset_id == asset_id and binding.status != "stale":
                        references.append({"owner_kind": "project", "owner_id": episode.id,
                                           "owner_title": episode.title, "binding_id": asset_id})
                for revision in episode.director_shooting_plan_revisions:
                    plan = revision.plan
                    for scene in plan.scenes:
                        if asset_type == "scene" and scene.scene_asset_id == asset_id:
                            plan_references.append({"owner_kind": "project", "owner_id": episode.id,
                                                    "owner_title": episode.title, "revision": revision.revision,
                                                    "plan_path": f"scene:{scene.scene_id}.scene_asset_id"})
                        if asset_type == "prop" and asset_id in scene.prop_ids:
                            plan_references.append({"owner_kind": "project", "owner_id": episode.id,
                                                    "owner_title": episode.title, "revision": revision.revision,
                                                    "plan_path": f"scene:{scene.scene_id}.prop_ids"})
                        for beat in scene.beats:
                            for shot in beat.shots:
                                if asset_type == "character":
                                    cast_ids = [character_id for binding in shot.cast_bindings
                                                for character_id in cast_asset_ids(episode, plan, binding)]
                                    if asset_id in shot.character_ids or asset_id in cast_ids:
                                        plan_references.append({"owner_kind": "project", "owner_id": episode.id,
                                                                "owner_title": episode.title, "revision": revision.revision,
                                                                "plan_path": f"shot:{shot.shot_id}.character_ids"})
                                elif asset_type == "scene":
                                    binding = shot.scene_binding
                                    if binding and binding.scene_asset_id == asset_id:
                                        plan_references.append({"owner_kind": "project", "owner_id": episode.id,
                                                                "owner_title": episode.title, "revision": revision.revision,
                                                                "plan_path": f"shot:{shot.shot_id}.scene_binding.scene_asset_id"})
                                elif asset_type == "prop":
                                    binding_ids = [binding.prop_id for binding in shot.prop_bindings]
                                    if asset_id in shot.prop_ids or asset_id in binding_ids:
                                        plan_references.append({"owner_kind": "project", "owner_id": episode.id,
                                                                "owner_title": episode.title, "revision": revision.revision,
                                                                "plan_path": f"shot:{shot.shot_id}.prop_ids"})
            references.extend(plan_references)
            if references and not force:
                raise LibraryAssetInUseError(asset_type, asset_id, references)
            if references:
                for episode in self.get_series_episodes(series_id):
                    self.retire_episode_plan_asset(episode, asset_type, asset_id)
                    for frame in episode.frames:
                        if asset_type == "character":
                            frame.character_ids = [item for item in frame.character_ids if item != asset_id]
                        elif asset_type == "scene" and frame.scene_id == asset_id:
                            frame.scene_id = ""
                        elif asset_type == "prop":
                            frame.prop_ids = [item for item in frame.prop_ids if item != asset_id]
                    episode.episode_asset_bindings = [binding for binding in episode.episode_asset_bindings
                                                      if not (binding.asset_type == asset_type and binding.asset_id == asset_id)]
                    if asset_type == "character":
                        episode.episode_person_asset_bindings = {
                            person_id: bound_id for person_id, bound_id in episode.episode_person_asset_bindings.items()
                            if bound_id != asset_id
                        }
                self._save_data()
            setattr(series, collections[asset_type], [item for item in collection if item.id != asset_id])
            series.updated_at = time.time()
            self._save_series_data_unlocked()

    def add_episode_to_series(
        self,
        series_id: str,
        script_id: str,
        episode_number: Optional[int] = None,
        owner_profile_id: Optional[str] = None,
    ) -> Series:
        """Add an existing Script/Project as an Episode to a Series."""
        with self._save_lock:
            requested_owner = self._requested_owner_profile_id(owner_profile_id)
            series = self.get_series(series_id, requested_owner)
            if not series:
                raise ValueError("Series not found")
            script = self.get_script(script_id, requested_owner)
            if not script:
                raise ValueError("Script not found")
            # If script already belongs to another series, remove it from the old one
            if script.series_id and script.series_id != series_id:
                old_series = self.get_series(script.series_id, requested_owner)
                if old_series and script_id in old_series.episode_ids:
                    old_series.episode_ids.remove(script_id)
            if script_id not in series.episode_ids:
                series.episode_ids.append(script_id)
            script.series_id = series_id
            script.episode_number = episode_number or len(series.episode_ids)
            series.updated_at = time.time()
            self._save_data()
            self._save_series_data_unlocked()
            return series

    def remove_episode_from_series(self, series_id: str, script_id: str) -> Series:
        """Remove an Episode from a Series (does not delete the project)."""
        with self._save_lock:
            series = self.get_series(series_id)
            if not series:
                raise ValueError("Series not found")
            if script_id in series.episode_ids:
                series.episode_ids.remove(script_id)
            script = self.get_script(script_id)
            if script:
                script.series_id = None
                script.episode_number = None
            series.updated_at = time.time()
            self._save_data()
            self._save_series_data_unlocked()
            return series

    # ─────────────────────────────────────────────────────────────
    # PR-3h/i · Custom voice (clone + design) management
    # Per Q16.1: series-level pool. Episodes / characters in the series
    # share access via VoicePickerModal's 我的复刻 / 我的设计 tabs.
    # ─────────────────────────────────────────────────────────────

    def create_voice_clone(
        self,
        series_id: str,
        audio_url: str,
        label: str,
        target_model: str = "cosyvoice-v3.5-plus",
    ) -> 'CustomVoice':
        """Clone a voice from a reference audio URL via dashscope customization.

        Calls /services/audio/tts/customization with model='voice-enrollment'
        action='create_voice'. Persists the returned voice_id under
        series.custom_voices[]. Returns the CustomVoice entry.

        Per doc: audio must be ≤10MB, MP3/WAV/M4A, ≥16kHz, 10-20s recommended.
        Frontend should pre-validate before calling.
        """
        import requests
        from .models import CustomVoice  # local import to avoid circular

        with self._save_lock:
            series = self.series_store.get(series_id)
            if not series:
                raise ValueError(f"Series not found: {series_id}")

            api_key = os.getenv("DASHSCOPE_API_KEY")
            if not api_key:
                raise RuntimeError("DASHSCOPE_API_KEY not configured")

            # Dashscope customization endpoint (Beijing region; intl uses
            # dashscope-intl URL — TODO when iFrame supports intl deployment)
            url = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization"
            payload = {
                "model": "voice-enrollment",
                "input": {
                    "action": "create_voice",
                    "target_model": target_model,
                    "prefix": label[:20],  # API has prefix length limit
                    "url": audio_url,
                },
            }
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

            logger.info(f"[voice/clone] creating voice for series={series_id} label='{label}' target={target_model}")
            resp = requests.post(url, json=payload, headers=headers, timeout=60)
            if resp.status_code != 200:
                logger.error(f"[voice/clone] dashscope error {resp.status_code}: {resp.text[:500]}")
                raise RuntimeError(f"Voice clone failed: HTTP {resp.status_code} — {resp.text[:200]}")

            data = resp.json()
            # Per doc shape: output.voice (CosyVoice) or output.voice_id (Qwen-TTS)
            voice_id = (
                data.get("output", {}).get("voice")
                or data.get("output", {}).get("voice_id")
                or data.get("voice")
            )
            if not voice_id:
                logger.error(f"[voice/clone] no voice_id in response: {data}")
                raise RuntimeError(f"Voice clone succeeded but voice_id missing in response: {data}")

            custom = CustomVoice(
                id=str(voice_id),
                label=label,
                origin="clone",
                target_model=target_model,
                family="cosyvoice",  # PR-3h hardcodes CosyVoice clone target
                source_audio_url=audio_url,
            )
            if series.custom_voices is None:
                series.custom_voices = []
            series.custom_voices.append(custom)
            series.updated_at = time.time()
            self._save_series_data_unlocked()
            logger.info(f"[voice/clone] success voice_id={voice_id} stored on series={series_id}")
            return custom

    def list_custom_voices(self, series_id: str) -> List['CustomVoice']:
        """Return all custom voices in a series (clones + designs).
        Empty list if series has none or doesn't exist."""
        series = self.get_series(series_id)
        if not series:
            return []
        return list(series.custom_voices or [])

    def delete_custom_voice(self, series_id: str, voice_id: str) -> bool:
        """Remove a custom voice entry. Returns True if removed, False if
        not found. Note: does NOT call dashscope to delete the underlying
        voice (the platform allows re-use for 24h; cleanup is best-effort)."""
        with self._save_lock:
            series = self.series_store.get(series_id)
            if not series or not series.custom_voices:
                return False
            before = len(series.custom_voices)
            series.custom_voices = [v for v in series.custom_voices if v.id != voice_id]
            removed = before != len(series.custom_voices)
            if removed:
                series.updated_at = time.time()
                self._save_series_data_unlocked()
            return removed

    def find_custom_voice(self, voice_id: str) -> Optional['CustomVoice']:
        """Search all series for a custom voice by voice_id. Used by
        /voice/preview to resolve target_model for cloned/designed voices
        (which aren't in the static TTS_VOICE_REGISTRY)."""
        for series in self.series_store.values():
            for cv in (series.custom_voices or []):
                if cv.id == voice_id:
                    return cv
        return None

    # ─────────────────────────────────────────────────────────────
    # PR-3i · Voice design (iterate: prompt → preview → accept)
    # Unlike clone (audio-driven, 1 shot), design is text-driven and
    # users naturally iterate. Each preview mints a new voice on
    # dashscope; we only persist the voice the user explicitly accepts.
    # ─────────────────────────────────────────────────────────────

    def voice_design_preview(
        self,
        voice_prompt: str,
        preview_text: str,
        target_model: str = "cosyvoice-v3.5-plus",
    ) -> Dict[str, Any]:
        """Mint a new design voice via dashscope (preview returned inline).

        Per dashscope contract: create_voice with voice_prompt MUST be paired
        with preview_text in the same call; the API returns both the voice_id
        and a preview audio URL. We download the URL into our cache dir so
        the frontend can play it through the same /files static mount used
        by /voice/preview.

        Does NOT persist; user iterates by re-calling with tweaked params.
        """
        import requests
        import hashlib

        api_key = os.getenv("DASHSCOPE_API_KEY")
        if not api_key:
            raise RuntimeError("DASHSCOPE_API_KEY not configured")

        url = "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization"
        payload = {
            "model": "voice-enrollment",
            "input": {
                "action": "create_voice",
                "target_model": target_model,
                "prefix": "design",
                "voice_prompt": voice_prompt[:500],
                "preview_text": (preview_text or "你好，这是一段音色测试。")[:200],
            },
        }
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

        logger.info(f"[voice/design] preview voice_prompt='{voice_prompt[:60]}…' target={target_model}")
        # dashscope voice design has variable latency (10-60s); the customization
        # service occasionally returns its own timeout. Retry once on 5xx/timeout.
        resp = None
        last_err = None
        for attempt in range(2):
            try:
                resp = requests.post(url, json=payload, headers=headers, timeout=120)
                if resp.status_code == 200:
                    break
                last_err = f"HTTP {resp.status_code} — {resp.text[:200]}"
                if resp.status_code < 500 and "Timeout" not in (resp.text or ""):
                    break  # client error, don't retry
                logger.warning(f"[voice/design] attempt {attempt+1} failed: {last_err}; retrying")
            except requests.RequestException as e:
                last_err = str(e)
                logger.warning(f"[voice/design] attempt {attempt+1} network error: {e}; retrying")
        if resp is None or resp.status_code != 200:
            logger.error(f"[voice/design] all attempts failed: {last_err}")
            raise RuntimeError(f"Voice design failed: {last_err}")

        data = resp.json()
        output = data.get("output", {}) or {}
        voice_id = output.get("voice") or output.get("voice_id") or data.get("voice")
        remote_preview = output.get("preview_audio") or output.get("preview_audio_url") or output.get("audio_url")
        if not voice_id:
            logger.error(f"[voice/design] no voice_id in response: {data}")
            raise RuntimeError(f"Voice design API returned no voice_id: {data}")

        voice_id_str = str(voice_id)

        cache_dir = os.path.join(self.output_root, "cache", "voice_design_preview")
        os.makedirs(cache_dir, exist_ok=True)
        cache_key = hashlib.md5(f"{voice_id_str}|{preview_text}".encode("utf-8")).hexdigest()
        cache_path = os.path.join(cache_dir, f"{cache_key}.mp3")

        if remote_preview:
            # Download the dashscope-served preview into our cache.
            try:
                audio_resp = requests.get(remote_preview, timeout=60)
                audio_resp.raise_for_status()
                with open(cache_path, "wb") as f:
                    f.write(audio_resp.content)
            except Exception as e:
                logger.warning(f"[voice/design] preview download failed, falling back to local TTS: {e}")
                remote_preview = None

        if not remote_preview:
            if not self.audio_generator.tts:
                raise RuntimeError("TTS unavailable; cannot synthesize preview")
            self.audio_generator.tts.synthesize(
                text=preview_text,
                output_path=cache_path,
                voice=voice_id_str,
                model_override=target_model,
                family_override="cosyvoice",
            )

        preview_url = f"cache/voice_design_preview/{cache_key}.mp3"
        return {"voice_id": voice_id_str, "preview_url": preview_url, "target_model": target_model}

    def voice_design_save(
        self,
        series_id: str,
        voice_id: str,
        voice_prompt: str,
        label: str,
        target_model: str = "cosyvoice-v3.5-plus",
    ) -> 'CustomVoice':
        """Persist a previewed design voice into series.custom_voices[]."""
        from .models import CustomVoice

        with self._save_lock:
            series = self.series_store.get(series_id)
            if not series:
                raise ValueError(f"Series not found: {series_id}")

            existing = next(
                (cv for cv in (series.custom_voices or []) if cv.id == voice_id),
                None,
            )
            if existing:
                logger.info(f"[voice/design] save: voice_id={voice_id} already exists; returning existing")
                return existing

            custom = CustomVoice(
                id=voice_id,
                label=label,
                origin="design",
                target_model=target_model,
                family="cosyvoice",
                voice_prompt=voice_prompt[:500],
            )
            if series.custom_voices is None:
                series.custom_voices = []
            series.custom_voices.append(custom)
            series.updated_at = time.time()
            self._save_series_data_unlocked()
            logger.info(f"[voice/design] saved voice_id={voice_id} to series={series_id}")
            return custom

    def translate_character_to_voice_prompt(self, description: str) -> str:
        """LLM helper: convert a character description into a CosyVoice
        voice_prompt suitable for /services/audio/tts/customization.

        The prompt should describe vocal qualities (timbre, pace, age, mood)
        in concise Chinese. CosyVoice voice_prompt cap is 500 chars; we
        target ~120-200 to leave headroom for tone hints.
        """
        from .llm_adapter import LLMAdapter

        adapter = LLMAdapter()
        if not adapter.is_configured:
            raise RuntimeError("LLM adapter not configured (missing DASHSCOPE_API_KEY)")

        system_prompt = (
            "你是一个语音设计师，擅长将角色设定转化为简洁的中文音色描述。"
            "输出要求："
            "1. 只描述音色、语速、年龄、情绪，不要描写外貌或剧情。"
            "2. 用 100-200 字中文，单段无标题，不带引号或多余说明。"
            "3. 重点：性别·年龄·音色质感·语速·气质氛围。"
        )
        user_prompt = f"角色设定：\n{description.strip()[:1000]}\n\n请输出音色描述。"

        text = adapter.chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        )
        return (text or "").strip()[:500]

    def get_series_episodes(self, series_id: str) -> List[Script]:
        """Get all Episodes belonging to a Series, in order."""
        series = self.get_series(series_id)
        if not series:
            raise ValueError("Series not found")

        episodes = []
        for ep_id in series.episode_ids:
            script = self.get_script(ep_id)
            if script:
                episodes.append(script)
        return episodes

    def resolve_project_assets(self, episode: Script) -> Dict[str, List]:
        """Project membership only: local assets and its owning series.

        Global-library visibility is an import/reference candidate capability,
        not implicit membership in storyboard production context.
        """
        return self.resolve_episode_assets(episode, include_global=False)

    def resolve_episode_assets(self, episode: Script, series: Optional[Series] = None, *, include_global: bool = True) -> Dict[str, List]:
        """Merge Episode-local assets with Series shared assets and the
        project-independent global asset library. Priority by ID:
        Episode > Series > Global (local always wins). The global library
        is the lowest layer and applies to every project, with or without
        a parent series. When the global library is empty this behaves
        identically to the previous two-layer (Episode/Series) merge.
        Project production consumers use resolve_project_assets to exclude
        unimported global candidates; the broad default remains compatible.
        """
        if not series:
            # Auto-lookup series if episode has series_id
            if episode.series_id:
                series = self.get_series(episode.series_id, episode.owner_profile_id)
        if not series:
            if not include_global:
                return {
                    "characters": list(episode.characters),
                    "scenes": list(episode.scenes),
                    "props": list(episode.props),
                }
            # No parent series — episode-local assets sit on top of the
            # global library (lowest layer). With an empty library this
            # yields the episode's own assets (back-compat).
            ep_char_ids = {c.id for c in episode.characters}
            ep_scene_ids = {s.id for s in episode.scenes}
            ep_prop_ids = {p.id for p in episode.props}
            return {
                "characters": list(episode.characters) + [c for c in self._library_list_for_type("character", episode.owner_profile_id) if c.id not in ep_char_ids],
                "scenes": list(episode.scenes) + [s for s in self._library_list_for_type("scene", episode.owner_profile_id) if s.id not in ep_scene_ids],
                "props": list(episode.props) + [p for p in self._library_list_for_type("prop", episode.owner_profile_id) if p.id not in ep_prop_ids],
            }
        # Build lookup by ID for episode-local assets
        ep_char_ids = {c.id for c in episode.characters}
        ep_scene_ids = {s.id for s in episode.scenes}
        ep_prop_ids = {p.id for p in episode.props}

        merged_characters = list(episode.characters) + [c for c in series.characters if c.id not in ep_char_ids]
        merged_scenes = list(episode.scenes) + [s for s in series.scenes if s.id not in ep_scene_ids]
        merged_props = list(episode.props) + [p for p in series.props if p.id not in ep_prop_ids]

        if not include_global:
            return {"characters": merged_characters, "scenes": merged_scenes, "props": merged_props}

        # Fold the global library underneath as the lowest layer — only
        # ids absent from both the Episode and Series layers. No-op when
        # the library is empty (back-compat).
        merged_char_ids = {c.id for c in merged_characters}
        merged_scene_ids = {s.id for s in merged_scenes}
        merged_prop_ids = {p.id for p in merged_props}

        merged_characters += [c for c in self._library_list_for_type("character", episode.owner_profile_id) if c.id not in merged_char_ids]
        merged_scenes += [s for s in self._library_list_for_type("scene", episode.owner_profile_id) if s.id not in merged_scene_ids]
        merged_props += [p for p in self._library_list_for_type("prop", episode.owner_profile_id) if p.id not in merged_prop_ids]

        return {
            "characters": merged_characters,
            "scenes": merged_scenes,
            "props": merged_props,
        }

    # ============================================================
    # File Import & Episode Splitting
    # ============================================================

    def import_file_and_split(self, text: str, suggested_episodes: int = 3) -> List[Dict]:
        """Split text into episodes using LLM. Returns episode preview data."""
        _, screenplay_text = self._split_import_series_context(text)
        return self.script_processor.split_into_episodes(screenplay_text, suggested_episodes)

    def preview_series_import(self, text: str, suggested_episodes: int) -> Dict[str, Any]:
        if self._requires_import_attribution(text):
            try:
                numbered_count = len(numbered_episode_headings(text))
            except ValueError:
                numbered_count = 0
            analyzed = analyze_attribution(
                self.script_processor.llm, text, numbered_count or episode_count_hint(text) or suggested_episodes
            )
            assignments = analyzed["assignments"]
            preamble = "".join(
                text[item["start_offset"]:item["end_offset"]]
                for item in assignments if item["scope"] == "series"
            )
            episodes = [dict(item, source_layout="attributed") for item in analyzed["episodes"]]
            return {
                "episodes": episodes,
                "assignments": assignments,
                "series_context": {"schema_version": 1, "kind": "series_submission_context",
                                   "preamble": preamble, "source_layout": "attributed"},
                "screenplay_text_length": sum(
                    item["end_offset"] - item["start_offset"]
                    for item in assignments if item["scope"] == "episode"
                ),
            }
        context, screenplay = self._split_import_series_context(text)
        return {"episodes": self.script_processor.split_into_episodes(screenplay, suggested_episodes),
                "series_context": context, "screenplay_text_length": len(screenplay)}

    @staticmethod
    def _requires_import_attribution(text: str) -> bool:
        try:
            recognized_count = len(numbered_episode_headings(text))
        except ValueError:
            recognized_count = 0
        return needs_attribution(text, recognized_count)

    @staticmethod
    def _split_import_series_context(text: str) -> Tuple[Dict[str, Any], str]:
        """Separate whole-work submission material from screenplay scenes.

        The detector is conservative: when no numbered screenplay heading is
        found, the complete input remains episode source and no content is
        silently discarded.
        """
        import re

        episode_headings = numbered_episode_headings(text or "")
        if episode_headings:
            first = episode_headings[0].start()
            if first == 0:
                return {}, text
            preamble = text[:first].strip()
            if not preamble:
                return {}, text[first:]
            return {
                "schema_version": 1,
                "kind": "series_submission_context",
                "preamble": preamble,
                "body_char_count": len(text) - first,
            }, text[first:]

        heading = re.compile(
            r"(?m)^\s*\d+\s*[、.]\s*[^\n]{1,120}?\s+(?:日|夜|晨|晚)\s+(?:内|外)(?:\s|$)"
        )
        match = heading.search(text or "")
        if not match or match.start() <= 0:
            # A submission form, synopsis, or character sheet without scene
            # headings is still series-level material. Keep it out of episode
            # source while preserving the complete user input for Director.
            submission_markers = ("剧本类型", "剧本名字", "剧本看点", "剧本梗概", "人物小传")
            if any(marker in (text or "") for marker in submission_markers):
                value = (text or "").strip()
                synopsis_match = re.search(
                    r"剧本梗概\s*[：:]\s*(.*?)(?=人物小传\s*[：:]|五、|$)",
                    value,
                    re.S,
                )
                return {
                    "schema_version": 1,
                    "kind": "series_submission_context",
                    "preamble": value,
                    "synopsis": synopsis_match.group(1).strip() if synopsis_match else "",
                    "body_char_count": 0,
                }, ""
            return {}, text
        preamble = text[:match.start()].strip()
        screenplay = text[match.start():].lstrip()
        if not preamble or len(screenplay) < 200:
            return {}, text
        synopsis_match = re.search(
            r"剧本梗概\s*[：:]\s*(.*?)(?=人物小传\s*[：:]|五、|$)",
            preamble,
            re.S,
        )
        return {
            "schema_version": 1,
            "kind": "series_submission_context",
            "preamble": preamble,
            "synopsis": synopsis_match.group(1).strip() if synopsis_match else "",
            "first_scene_char_offset": match.start(),
            "body_char_count": len(screenplay),
        }, screenplay

    def create_series_from_import(
        self,
        title: str,
        text: str,
        episodes_data: List[Dict],
        description: str = "",
        owner_user_id: Optional[str] = None,
        owner_profile_id: Optional[str] = None,
        assignments: Optional[List[Dict[str, Any]]] = None,
        source_script_document_id: Optional[str] = None,
    ) -> Dict:
        """Create a Series with Episodes from import data.
        episodes_data: list of dicts with episode_number, title, start_marker, end_marker."""
        if assignments is not None:
            if [ep.get("episode_number") for ep in episodes_data] != list(range(1, len(episodes_data) + 1)):
                raise ValueError("分集编号无效；请重新预览导入")
            series_text, episode_texts, checked = materialize(text, assignments, len(episodes_data))
            series_context = {"schema_version": 1, "kind": "series_submission_context",
                              "source_layout": "attributed", "preamble": series_text,
                              "source_attribution": [
                                  {key: value for key, value in item.items() if key != "source"}
                                  for item in checked
                              ]}
        else:
            if self._requires_import_attribution(text):
                raise ValueError("缺少原文归属结果；请重新预览导入")
            series_context, screenplay_text = self._split_import_series_context(text)
            episode_texts = self._split_text_by_markers(screenplay_text, episodes_data)
        series = self.create_series(
            title,
            description,
            owner_user_id=owner_user_id,
            owner_profile_id=owner_profile_id,
            source_script_document_id=source_script_document_id,
        )
        series.source_context = series_context

        with self._save_lock:
            # Create Episode (Script) for each chunk
            created_episodes = []
            for idx, ep_data in enumerate(episodes_data):
                ep_text = episode_texts[idx] if idx < len(episode_texts) else ""
                ep_title = ep_data.get("title", f"第{idx+1}集")
                episode_number = ep_data.get("episode_number", idx + 1)

                # Create draft script (no LLM analysis yet — user can trigger later)
                script = self.script_processor.create_draft_script(ep_title, ep_text)
                script.owner_user_id = owner_user_id
                script.owner_profile_id = owner_profile_id
                self.stamp_owned_children(script)
                script.series_id = series.id
                script.episode_number = episode_number
                self.scripts[script.id] = script

                series.episode_ids.append(script.id)
                created_episodes.append({
                    "id": script.id,
                    "title": ep_title,
                    "episode_number": episode_number,
                    "text_length": len(ep_text),
                })

            self._save_data()
            self._save_series_data_unlocked()

        return {
            "series": series.model_dump(),
            "episodes": created_episodes,
        }

    def create_single_project_from_import(
        self,
        title: str,
        text: str,
        episode_data: Dict[str, Any],
        assignments: Optional[List[Dict[str, Any]]] = None,
        owner_user_id: Optional[str] = None,
        owner_profile_id: Optional[str] = None,
        source_script_document_id: Optional[str] = None,
    ) -> Script:
        """Create a standalone production project from a one-episode import."""
        if assignments is not None:
            series_text, episode_texts, _ = materialize(text, assignments, 1)
            episode_text = episode_texts[0]
        else:
            _, screenplay_text = self._split_import_series_context(text)
            episode_text = self._split_text_by_markers(screenplay_text, [episode_data])[0]
            series_text = ""
        source_text = "\n\n".join(part.strip() for part in (series_text, episode_text) if part.strip())
        return self.create_project(
            episode_data.get("title") or title,
            source_text,
            True,
            "r2v",
            None,
            owner_user_id,
            owner_profile_id,
            source_script_document_id=source_script_document_id,
        )

    def _split_text_by_markers(self, text: str, episodes_data: List[Dict]) -> List[str]:
        """Split text into chunks using start/end markers from LLM.
        Searches sequentially to avoid overlapping chunks."""
        if episodes_data and all("start_offset" in ep and "end_offset" in ep for ep in episodes_data):
            chunks = []
            previous_end = 0
            for ep in episodes_data:
                start, end = ep["start_offset"], ep["end_offset"]
                if (not isinstance(start, int) or not isinstance(end, int)
                        or start != previous_end or end <= start or end > len(text)):
                    raise ValueError("分集原文位置无效；请重新预览导入")
                chunk = text[start:end]
                if not chunk.strip():
                    raise ValueError("分集正文为空；请重新预览导入")
                chunks.append(chunk)
                previous_end = end
            if previous_end != len(text):
                raise ValueError("分集未覆盖完整原文；请重新预览导入")
            return chunks
        chunks = []
        search_from = 0  # Track position to avoid overlap

        for ep in episodes_data:
            start_marker = ep.get("start_marker", "")
            end_marker = ep.get("end_marker", "")

            start_idx = search_from
            end_idx = len(text)

            if start_marker:
                found = text.find(start_marker, search_from)
                if found >= 0:
                    start_idx = found

            if end_marker:
                found = text.find(end_marker, start_idx)
                if found >= 0:
                    end_idx = found + len(end_marker)

            chunks.append(text[start_idx:end_idx])
            search_from = end_idx  # Next episode starts after this one

        # Fallback: if markers produced empty/overlapping chunks, do equal split
        if not chunks or all(len(c.strip()) == 0 for c in chunks):
            chunk_size = max(1, len(text) // len(episodes_data))
            chunks = []
            for i in range(len(episodes_data)):
                start = i * chunk_size
                end = start + chunk_size if i < len(episodes_data) - 1 else len(text)
                chunks.append(text[start:end])

        return chunks

    # ============================================================
    # Series Asset Operations
    # ============================================================

    def _find_series_asset(self, series_id: str, asset_id: str, asset_type: str):
        """Find an asset in a Series. Returns (series, asset) tuple."""
        if asset_type not in ("character", "scene", "prop"):
            raise ValueError(f"Invalid asset type: {asset_type}")
        series = self.get_series(series_id)
        if not series:
            raise ValueError("Series not found")
        target_asset = None
        if asset_type == "character":
            target_asset = next((c for c in series.characters if c.id == asset_id), None)
        elif asset_type == "scene":
            target_asset = next((s for s in series.scenes if s.id == asset_id), None)
        elif asset_type == "prop":
            target_asset = next((p for p in series.props if p.id == asset_id), None)
        if not target_asset:
            raise ValueError(f"Asset {asset_id} of type {asset_type} not found in series")
        return series, target_asset

    def toggle_series_asset_lock(self, series_id: str, asset_id: str, asset_type: str) -> Series:
        """Toggle the locked status of a Series asset."""
        with self._save_lock:
            series, target_asset = self._find_series_asset(series_id, asset_id, asset_type)
            target_asset.locked = not target_asset.locked
            self._save_series_data_unlocked()
            return series

    def toggle_series_asset_starred(self, series_id: str, asset_id: str, asset_type: str) -> Series:
        """Toggle the starred (library shortlist) status of a Series asset."""
        with self._save_lock:
            series, target_asset = self._find_series_asset(series_id, asset_id, asset_type)
            target_asset.starred = not target_asset.starred
            self._save_series_data_unlocked()
            return series

    def update_series_asset_image(self, series_id: str, asset_id: str, asset_type: str, image_url: str) -> Series:
        """Updates the image URL of a Series asset."""
        with self._save_lock:
            series, target_asset = self._find_series_asset(series_id, asset_id, asset_type)
            target_asset.image_url = image_url
            if asset_type == "character":
                target_asset.avatar_url = image_url
            self._save_series_data_unlocked()
            return series

    def update_series_asset_attributes(self, series_id: str, asset_id: str, asset_type: str, attributes: Dict[str, Any]) -> Series:
        """Updates arbitrary attributes of a Series asset."""
        with self._save_lock:
            series, target_asset = self._find_series_asset(series_id, asset_id, asset_type)
            if asset_type == "character" and (
                "asset_pack" in attributes or
                (getattr(target_asset, "asset_pack", None) and set(attributes) & {
                    "reference_sheet", "full_body_asset", "asset_revision", "asset_revisions",
                })
            ):
                raise ValueError("Confirmed character asset pack can only change through reviewed anchor operations")
            attributes = self._validate_character_design_pages(attributes, asset_type)
            if "name" in attributes:
                attributes = {**attributes, "name": self._validated_asset_name(attributes["name"])}
            for key, value in attributes.items():
                if hasattr(target_asset, key) and key not in ("id", "status", "locked"):
                    setattr(target_asset, key, value)
            series.updated_at = time.time()
            self._save_series_data_unlocked()
            return series

    def generate_series_asset(self, series_id: str, asset_id: str, asset_type: str,
                              style_preset: str = None, reference_image_url: str = None,
                              style_prompt: str = None, generation_type: str = "all",
                              prompt: str = None, apply_style: bool = True,
                              negative_prompt: str = None, batch_size: int = 1,
                              model_name: str = None, reference: Any = None,
                              references: Any = None,
                              image_generation_mode: str = "text", preserve_prompt: bool = False,
                              expected_review_fingerprint: Optional[str] = None) -> tuple:
        """Generate a Series asset. Creates an async task like project asset generation.
        Returns (series, task_id)."""
        series = self.get_series(series_id)
        if not series:
            raise ValueError("Series not found")

        _series, target = self._find_series_asset(series_id, asset_id, asset_type)
        self._validate_character_design_page(target, asset_type, generation_type)

        if references and (reference is not None or reference_image_url):
            raise InvalidAssetReference("multiple structured references cannot be combined with a singular legacy reference")
        self._validate_asset_generation_mode(
            image_generation_mode,
            bool(reference is not None or reference_image_url or references),
        )

        normalized_reference = None
        if reference is not None:
            _resolved_reference, normalized_reference = self._resolve_asset_library_reference(
                series,
                reference,
            )
            # Keep only stable asset/variant IDs in the task snapshot when a
            # structured reference is selected. Legacy URL-only callers still
            # use ``reference_image_url`` below.
            reference_image_url = None

        normalized_references = self._normalize_asset_references(references or [])
        effective_reference_model = model_name or series.model_settings.t2i_model
        reference_limit = self._asset_reference_limit(effective_reference_model)
        reference_count = len(normalized_references) + int(bool(normalized_reference or reference_image_url))
        if reference_limit is not None and reference_count > reference_limit:
            raise InvalidAssetReference(
                f"model '{effective_reference_model}' supports at most {reference_limit} referenced images"
            )
        for structured_reference in normalized_references:
            self._resolve_asset_library_reference(series, structured_reference)

        t2i_model = model_name or series.model_settings.t2i_model

        from .assets import ASPECT_RATIO_TO_SIZE
        if asset_type == "character":
            aspect_ratio = series.model_settings.character_aspect_ratio
            default_size = "576*1024"
        elif asset_type == "scene":
            aspect_ratio = series.model_settings.scene_aspect_ratio
            default_size = "1024*576"
        elif asset_type == "prop":
            aspect_ratio = series.model_settings.prop_aspect_ratio
            default_size = "1024*1024"
        else:
            aspect_ratio = "9:16"
            default_size = "576*1024"
        effective_size = ASPECT_RATIO_TO_SIZE.get(aspect_ratio, default_size)

        effective_positive_prompt = ""
        effective_negative_prompt = negative_prompt or ""
        resolved_art_dir = series.art_direction
        if isinstance(resolved_art_dir, dict):
            resolved_art_dir = ArtDirection(**resolved_art_dir)
        if apply_style:
            if resolved_art_dir and resolved_art_dir.style_config:
                effective_positive_prompt = resolved_art_dir.style_config.get('positive_prompt', '')
                global_neg = resolved_art_dir.style_config.get('negative_prompt', '')
                if global_neg:
                    effective_negative_prompt = f"{effective_negative_prompt}, {global_neg}" if effective_negative_prompt else global_neg
            elif style_prompt:
                effective_positive_prompt = style_prompt
            elif style_preset:
                effective_positive_prompt = f"{style_preset} style"

        task_id = str(uuid.uuid4())
        with self._save_lock:
            series, target_asset = self._find_series_asset(series_id, asset_id, asset_type)
            if target_asset.status == GenerationStatus.PROCESSING:
                raise AssetGenerationInProgress("Asset generation is already processing")
            submission_snapshot = None
            if preserve_prompt and prompt and not apply_style:
                review = self.preview_asset_image_submission(
                    series_id, asset_id, asset_type, prompt=prompt,
                    negative_prompt=negative_prompt or "", model_name=model_name,
                    generation_type=generation_type, image_generation_mode=image_generation_mode,
                    batch_size=batch_size, reference=normalized_reference,
                    references=normalized_references, is_series=True,
                )
                if expected_review_fingerprint and review["fingerprint"] != expected_review_fingerprint:
                    raise AssetReviewChanged("Asset image review changed; open the submission review again")
                submission_snapshot = AssetImageSubmissionSnapshot(
                    **{key: value for key, value in review.items() if key != "fingerprint"}
                ).model_dump()
            target_asset.status = GenerationStatus.PROCESSING
            target_asset.generation_error = None
            self.asset_generation_tasks[task_id] = {
                "status": "pending",
                "progress": 0,
                "error": None,
                "script_id": series_id,  # reuse field name for task lookup
                "asset_id": asset_id,
                "asset_type": asset_type,
                "created_at": time.time(),
                "owner_user_id": series.owner_user_id,
                "owner_profile_id": series.owner_profile_id,
                "is_series": True,
                "submission_snapshot": submission_snapshot,
                "existing_variant_ids": [
                    variant.id for variant in self._asset_image_variants(target_asset, asset_type)
                ],
                "params": {
                    "style_preset": style_preset,
                    "reference_image_url": reference_image_url,
                    "reference": normalized_reference,
                    "references": normalized_references,
                    "image_generation_mode": image_generation_mode,
                    "effective_positive_prompt": effective_positive_prompt,
                    "effective_negative_prompt": effective_negative_prompt,
                    "generation_type": generation_type,
                    "prompt": prompt,
                    "apply_style": apply_style,
                    "preserve_prompt": preserve_prompt,
                    "batch_size": batch_size,
                    "t2i_model": t2i_model,
                    "effective_size": effective_size,
                }
            }
            self._save_series_data()
        return series, task_id

    def import_assets_from_series(self, target_series_id: str, source_series_id: str, asset_ids: List[str]) -> Tuple[Series, List[str], List[str]]:
        """Deep-copy selected assets from source Series to target Series.
        Returns (target_series, imported_ids, skipped_ids)."""
        with self._save_lock:
            target = self.get_series(target_series_id)
            if not target:
                raise ValueError("Target series not found")
            source = self.get_series(source_series_id)
            if not source:
                raise ValueError("Source series not found")

            # Build lookup of all source assets
            source_assets = {}
            for c in source.characters:
                source_assets[c.id] = ("character", c)
            for s in source.scenes:
                source_assets[s.id] = ("scene", s)
            for p in source.props:
                source_assets[p.id] = ("prop", p)

            imported_ids = []
            skipped_ids = []
            for aid in asset_ids:
                if aid not in source_assets:
                    skipped_ids.append(aid)
                    continue
                asset_type, asset = source_assets[aid]
                # Deep copy with new ID
                import copy
                new_asset = copy.deepcopy(asset)
                new_asset.id = str(uuid.uuid4())
                if asset_type == "character":
                    target.characters.append(new_asset)
                elif asset_type == "scene":
                    target.scenes.append(new_asset)
                elif asset_type == "prop":
                    target.props.append(new_asset)
                imported_ids.append(aid)

            target.updated_at = time.time()
            self._save_series_data_unlocked()
            return target, imported_ids, skipped_ids

    def get_effective_storyboard_model(self, episode: Script) -> str:
        """An explicit episode/series model wins over the account screenplay default."""
        from ..studio_access import studio_script_model

        return self.get_effective_polish_model(episode) or studio_script_model() or ""

    def get_effective_polish_model(self, episode: Script) -> str:
        """Resolve the LLM model selected for an episode or its series."""
        episode_model = getattr(episode.prompt_config, "polish_model", "").strip()
        if episode_model:
            return episode_model
        series = self.get_series(episode.series_id) if episode.series_id else None
        return getattr(series.prompt_config, "polish_model", "").strip() if series else ""

    def get_effective_prompt(self, prompt_type: str, episode: Script, series: Optional[Series] = None) -> str:
        """Three-level fallback: Episode -> Series -> system default."""
        valid_prompt_types = ("storyboard_polish", "video_polish", "r2v_polish", "storyboard_extraction")
        if prompt_type not in valid_prompt_types:
            raise ValueError(f"Invalid prompt_type: {prompt_type}. Must be one of {valid_prompt_types}")
        from .llm import DEFAULT_STORYBOARD_POLISH_PROMPT, DEFAULT_VIDEO_POLISH_PROMPT, DEFAULT_R2V_POLISH_PROMPT, DEFAULT_STORYBOARD_EXTRACTION_PROMPT
        defaults = {
            "storyboard_polish": DEFAULT_STORYBOARD_POLISH_PROMPT,
            "video_polish": DEFAULT_VIDEO_POLISH_PROMPT,
            "r2v_polish": DEFAULT_R2V_POLISH_PROMPT,
            "storyboard_extraction": DEFAULT_STORYBOARD_EXTRACTION_PROMPT,
        }
        episode_value = getattr(episode.prompt_config, prompt_type, "")
        if episode_value.strip():
            return episode_value
        if series:
            series_value = getattr(series.prompt_config, prompt_type, "")
            if series_value.strip():
                return series_value
        return defaults.get(prompt_type, "")
