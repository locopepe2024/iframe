"""Playground API routes — generation, history, and template management."""

import os
import hashlib
import hmac
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Optional, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, Header, HTTPException, UploadFile, File, Form, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .models import (
    CreateSessionRequest,
    CreateTemplateRequest,
    GenerateRequest,
    PlaygroundTemplate,
    SaveToLibraryRequest,
    UpdateTemplateRequest,
    UpdateSessionRequest,
)
from .service import PlaygroundService
from .storage import PlaygroundStorage
from ..identity import BROWSER_PROFILE_COOKIE, UserContext, _resolve_request_context, require_user_context
from ..user_config import get_user_config_store
from ..media_registry import register_media
from ...utils.managed_media_root import ManagedMediaRoot
from ...utils import get_logger
from ...utils.storage_config import media_root

logger = get_logger(__name__)

router = APIRouter(tags=["playground"])

_storage_lock = threading.RLock()
_storages: dict[str, PlaygroundStorage] = {}


def _storage_for(identity: UserContext) -> PlaygroundStorage:
    with _storage_lock:
        storage = _storages.get(identity.owner_profile_id)
        if storage is None:
            storage = PlaygroundStorage(
                owner_user_id=identity.user_id,
                owner_profile_id=identity.owner_profile_id,
                output_root=media_root(),
            )
            _storages[identity.owner_profile_id] = storage
            # Only recover tasks read from disk on first access after restart.
            # Never submit a new paid generation during recovery.
            service = PlaygroundService(
                storage,
                provider_config_loader=lambda: get_user_config_store().get_runtime_gateway(identity, "uniart"),
                nsfw_config_loader=lambda: get_user_config_store().get_runtime_nsfw(identity),
            )
            for generation in storage.list_history(limit=1000000):
                if generation.status == "processing" and generation.provider_tasks:
                    threading.Thread(
                        target=service.process_generation,
                        args=(generation.id,),
                        kwargs={"resume_only": True},
                        daemon=True,
                    ).start()
        return storage


def _service_for(identity: UserContext) -> PlaygroundService:
    storage = _storage_for(identity)
    return PlaygroundService(
        storage,
        provider_config_loader=lambda: get_user_config_store().get_runtime_gateway(identity, "uniart"),
        nsfw_config_loader=lambda: get_user_config_store().get_runtime_nsfw(identity),
    )


def _media_signature(profile_id: str, generation_id: str, output_id: str, thumbnail: int, expires: int) -> str:
    key = (os.getenv("LUMENX_MEDIA_SIGNING_KEY") or os.getenv("LUMENX_CONFIG_MASTER_KEY") or os.getenv("UNIART_API_KEY") or os.getenv("OPENAI_API_KEY"))
    if not key:
        raise HTTPException(status_code=503, detail="LUMENX_MEDIA_SIGNING_KEY is not configured")
    message = f"{profile_id}:{generation_id}:{output_id}:{thumbnail}:{expires}".encode("utf-8")
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _media_url(identity: UserContext, generation_id: str, output_id: str, thumbnail: int = 0) -> str:
    expires = int(time.time()) + 3600
    signature = _media_signature(identity.owner_profile_id, generation_id, output_id, thumbnail, expires)
    return (
        f"/playground/media/{generation_id}/{output_id}"
        f"?thumbnail={thumbnail}&expires={expires}&signature={signature}"
    )


def _public_reference_fields(payload, identity: UserContext):
    storage = _storage_for(identity)
    names = payload.get("media_names", {})
    public_names = {}
    references = []
    for value in payload.get("input_media", []):
        reference = storage.browser_media_reference(value)
        key = urlsplit(value).path if value.startswith(("/playground/", "/studio/media/")) else value
        name = names.get(key) or names.get(value)
        if reference.startswith("/playground/media/"):
            parts = reference.removeprefix("/playground/media/").split("/")
            if len(parts) == 2:
                try:
                    storage.resolve_media_reference(reference)
                except (ValueError, FileNotFoundError):
                    pass
                else:
                    reference = _media_url(identity, parts[0], parts[1])
        elif reference.startswith("/studio/media/"):
            from ..studio_access import studio_media_url, resolve_studio_reference
            try:
                resolved = resolve_studio_reference(reference, identity.owner_profile_id, output_root=storage.media_root)
            except (ValueError, FileNotFoundError):
                pass
            else:
                reference = studio_media_url(identity.owner_profile_id, resolved, output_root=storage.media_root)
        if name:
            public_names[reference] = name
        references.append(reference)
    payload["input_media"] = references
    payload["media_names"] = public_names
    return payload


def _public_session(session, identity: UserContext):
    payload = session.model_dump()
    payload["draft"] = _public_reference_fields(payload["draft"], identity)
    return payload


def _public_generation(generation, identity: UserContext):
    payload = generation.model_dump()
    _public_reference_fields(payload, identity)
    for output in payload.get("outputs", []):
        output["media_path"] = _media_url(identity, generation.id, output["id"])
        output["thumbnail_path"] = _media_url(identity, generation.id, output["id"], 1)
    return payload

# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


def generate(
    request: GenerateRequest,
    background_tasks: BackgroundTasks,
    identity: UserContext = Depends(require_user_context),
):
    """Create a generation record and kick off processing in the background."""
    service = _service_for(identity)
    if request.mode.value.endswith("2v") and request.model_id.lower().startswith("uniart/"):
        resolution = (request.parameters or {}).get("resolution")
        if not isinstance(resolution, str) or not resolution.strip():
            raise HTTPException(status_code=422, detail="请选择视频分辨率后再提交。")
    gen = service.create_generation(request)
    background_tasks.add_task(service.process_generation, gen.id)
    return _public_generation(gen, identity)


router.add_api_route("/generate", generate, methods=["POST"])

# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------


def list_history(
    limit: int = 50,
    offset: int = 0,
    session_id: Optional[str] = None,
    identity: UserContext = Depends(require_user_context),
):
    """Return paginated generation history, newest first."""
    return [
        _public_generation(item, identity)
        for item in _storage_for(identity).list_history(limit=limit, offset=offset, session_id=session_id, source='workbench')
    ]


def get_generation(generation_id: str, identity: UserContext = Depends(require_user_context)):
    """Return full details for a single generation."""
    gen = _storage_for(identity).get_generation(generation_id)
    if not gen:
        raise HTTPException(status_code=404, detail="Generation not found")
    return _public_generation(gen, identity)


def get_generation_status(generation_id: str, identity: UserContext = Depends(require_user_context)):
    """Return lightweight status payload for polling."""
    gen = _storage_for(identity).get_generation(generation_id)
    if not gen:
        raise HTTPException(status_code=404, detail="Generation not found")
    payload = _public_generation(gen, identity)
    if payload.get("error") and len(payload["error"]) > 2000:
        payload["error"] = payload["error"][:2000] + "..."
    return payload


def get_generation_media_url(
    generation_id: str,
    output_id: str,
    thumbnail: int = Query(0, ge=0, le=1),
    identity: UserContext = Depends(require_user_context),
):
    """Issue a delivery URL from an owned generation/output identity."""
    if os.getenv("IFRAME_STORAGE_BACKEND") == "cos":
        raise HTTPException(status_code=404, detail="Local media is outside the active COS storage")
    storage = _storage_for(identity)
    generation = storage.get_generation(generation_id)
    output = next((item for item in generation.outputs if item.id == output_id), None) if generation else None
    if output is None:
        raise HTTPException(status_code=404, detail="Media not found")
    path = output.thumbnail_path if thumbnail and output.thumbnail_path else output.media_path
    try:
        resolved = ManagedMediaRoot(storage.media_root).resolve(path)
    except (TypeError, ValueError):
        raise HTTPException(status_code=404, detail="Media not found")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="Media not found")
    if thumbnail:
        from ...utils.media_thumbnails import create_media_thumbnail
        try:
            create_media_thumbnail(str(resolved), storage.output_dir, 320)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=415, detail="Media preview unavailable") from exc
    return {"url": _media_url(identity, generation_id, output_id, thumbnail)}


def delete_generation(generation_id: str, identity: UserContext = Depends(require_user_context)):
    """Delete a generation record and its outputs."""
    if not _storage_for(identity).delete_generation(generation_id):
        raise HTTPException(status_code=404, detail="Generation not found")
    return {"ok": True}


def save_to_library(
    generation_id: str,
    output_id: str,
    request: Optional[SaveToLibraryRequest] = None,
    identity: UserContext = Depends(require_user_context),
):
    """Save a specific generation output to the project library."""
    category = request.category if request else "general"
    try:
        saved = _service_for(identity).save_to_library(generation_id, output_id, category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not saved:
        raise HTTPException(status_code=404, detail="Generation or output not found")
    return {"ok": True}


router.add_api_route("/history", list_history, methods=["GET"])
router.add_api_route("/history/{generation_id}", get_generation, methods=["GET"])
router.add_api_route("/history/{generation_id}/outputs/{output_id}/media-url", get_generation_media_url, methods=["GET"])
router.add_api_route(
    "/history/{generation_id}/status", get_generation_status, methods=["GET"]
)


def get_generation_media(
    generation_id: str,
    output_id: str,
    thumbnail: int = 0,
    expires: int = 0,
    signature: str = "",
    authorization: str | None = Header(default=None),
    browser_profile: str | None = Cookie(default=None, alias=BROWSER_PROFILE_COOKIE),
):
    if os.getenv("IFRAME_STORAGE_BACKEND") == "cos":
        raise HTTPException(status_code=404, detail="Local media is outside the active COS storage")
    # Original downloads use the same browser identity as history and uploads.
    # Signed previews still validate their signature; invalid bearer credentials
    # must not silently fall back to a different browser owner.
    if authorization or (browser_profile and not signature and not expires):
        identity, _ = _resolve_request_context(authorization, browser_profile)
    else:
        if expires < int(time.time()):
            raise HTTPException(status_code=401, detail="Media URL expired")
        identity = None
        for candidate in list(_storages.values()):
            expected = _media_signature(candidate.owner_profile_id, generation_id, output_id, thumbnail, expires)
            if hmac.compare_digest(expected, signature):
                identity = UserContext(
                    user_id=candidate.owner_user_id,
                    owner_profile_id=candidate.owner_profile_id,
                    display_name="",
                    access_token="",
                )
                break
        if identity is None:
            raise HTTPException(status_code=401, detail="Invalid media signature")
    generation = _storage_for(identity).get_generation(generation_id)
    if not generation:
        raise HTTPException(status_code=404, detail="Media not found")
    output = next((item for item in generation.outputs if item.id == output_id), None)
    if not output:
        raise HTTPException(status_code=404, detail="Media not found")
    path = output.thumbnail_path if thumbnail and output.thumbnail_path else output.media_path
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Media not found")
    if thumbnail:
        from ...utils.media_thumbnails import create_media_thumbnail
        try:
            path = create_media_thumbnail(path, _storage_for(identity).output_dir, 320)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=415, detail="Media preview unavailable") from exc
    return FileResponse(path, media_type="image/webp" if thumbnail else None)


router.add_api_route(
    "/media/{generation_id}/{output_id}",
    get_generation_media,
    methods=["GET"],
)

# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------


def list_sessions(identity: UserContext = Depends(require_user_context)):
    return [_public_session(session, identity) for session in _storage_for(identity).list_sessions()]


def create_session(
    request: Optional[CreateSessionRequest] = None,
    identity: UserContext = Depends(require_user_context),
):
    return _public_session(_storage_for(identity).create_session(request.title if request and request.title else "新建创作"), identity)


def get_session(session_id: str, identity: UserContext = Depends(require_user_context)):
    storage = _storage_for(identity)
    session = storage.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return _public_session(session, identity)


def update_session(
    session_id: str,
    request: UpdateSessionRequest,
    identity: UserContext = Depends(require_user_context),
):
    storage = _storage_for(identity)
    session = storage.get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    if request.title is not None:
        session.title = request.title.strip() or session.title
    if request.draft is not None:
        draft = request.draft
        names = draft.media_names or {}
        resolved_media = []
        resolved_names = {}
        for value in draft.input_media:
            resolved = storage.resolve_media_reference(value)
            key = urlsplit(value).path if value.startswith(("/playground/", "/studio/")) else value
            name = names.get(key) or names.get(value)
            resolved_media.append(resolved)
            if name:
                resolved_names[resolved] = name
        session.draft = draft.model_copy(update={
            "input_media": resolved_media,
            "media_names": resolved_names,
        })
    session.updated_at = datetime.now(timezone.utc).isoformat()
    return _public_session(storage.update_session(session), identity)


def delete_session(session_id: str, identity: UserContext = Depends(require_user_context)):
    try:
        deleted = _storage_for(identity).delete_session(session_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True}


router.add_api_route("/sessions/{session_id}", delete_session, methods=["DELETE"])
router.add_api_route("/sessions", list_sessions, methods=["GET"])
router.add_api_route("/sessions", create_session, methods=["POST"])
router.add_api_route("/sessions/{session_id}", get_session, methods=["GET"])
router.add_api_route("/sessions/{session_id}", update_session, methods=["PATCH"])
router.add_api_route(
    "/history/{generation_id}", delete_generation, methods=["DELETE"]
)
router.add_api_route(
    "/history/{generation_id}/outputs/{output_id}/save-to-library",
    save_to_library,
    methods=["POST"],
)

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------


def list_templates(identity: UserContext = Depends(require_user_context)):
    """Return all saved prompt templates."""
    return _storage_for(identity).list_templates()


def create_template(
    request: CreateTemplateRequest,
    identity: UserContext = Depends(require_user_context),
):
    """Create a new prompt template."""
    now = datetime.now(timezone.utc).isoformat()
    template = PlaygroundTemplate(
        id=str(uuid.uuid4()),
        name=request.name,
        category=request.category or "general",
        prompt=request.prompt,
        negative_prompt=request.negative_prompt,
        default_mode=request.default_mode,
        default_model_id=request.default_model_id,
        default_parameters=request.default_parameters or {},
        created_at=now,
        updated_at=now,
        owner_user_id=identity.user_id,
        owner_profile_id=identity.owner_profile_id,
    )
    _storage_for(identity).add_template(template)
    return template


def update_template(
    template_id: str,
    request: UpdateTemplateRequest,
    identity: UserContext = Depends(require_user_context),
):
    """Update an existing prompt template (partial update)."""
    storage = _storage_for(identity)
    template = storage.get_template(template_id)
    if not template:
        raise HTTPException(status_code=404, detail="Template not found")
    update_data = request.model_dump(exclude_none=True)
    for key, value in update_data.items():
        setattr(template, key, value)
    template.updated_at = datetime.now(timezone.utc).isoformat()
    storage.update_template(template)
    return template


def delete_template(template_id: str, identity: UserContext = Depends(require_user_context)):
    """Delete a prompt template."""
    if not _storage_for(identity).delete_template(template_id):
        raise HTTPException(status_code=404, detail="Template not found")
    return {"ok": True}


router.add_api_route("/templates", list_templates, methods=["GET"])
router.add_api_route("/templates", create_template, methods=["POST"])
router.add_api_route("/templates/{template_id}", update_template, methods=["PUT"])
router.add_api_route("/templates/{template_id}", delete_template, methods=["DELETE"])

# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

async def upload_media(
    file: UploadFile = File(...),
    identity: UserContext = Depends(require_user_context),
):
    """Upload a media file for use as playground input (reference image, first frame, etc.)."""
    storage = _storage_for(identity)
    upload_dir = os.path.join(storage.output_dir, "uploads")
    ext = os.path.splitext(file.filename or "file")[1] or ".bin"
    filename = f"{uuid.uuid4()}{ext}"
    dest = os.path.join(upload_dir, filename)
    storage_key = ManagedMediaRoot(storage.media_root).key(os.path.abspath(dest))
    os.makedirs(upload_dir, exist_ok=True)
    contents = await file.read()
    with open(dest, "wb") as f:
        f.write(contents)
    media_id = register_media(
        identity.owner_profile_id,
        storage_key,
        kind="temporary_input",
        output_root=storage.media_root,
        display_name=os.path.basename(file.filename or filename),
        sha256=hashlib.sha256(contents).hexdigest(),
    )
    # Return an owner-scoped browser reference, never the server filesystem
    # path. The corresponding endpoint verifies the current owner before
    # serving the file.
    return {"media_id": media_id, "path": f"/playground/input-media/{filename}"}


def get_input_media(
    filename: str,
    identity: UserContext = Depends(require_user_context),
):
    if not filename or os.path.basename(filename) != filename:
        raise HTTPException(status_code=404, detail="Media not found")
    path = os.path.join(_storage_for(identity).output_dir, "uploads", filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail="Media not found")
    return FileResponse(path)


router.add_api_route("/upload", upload_media, methods=["POST"])
router.add_api_route("/input-media/{filename}", get_input_media, methods=["GET"])


@router.get("/media-inventory")
def media_inventory(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                    query: str = Query('', max_length=200), media_type: Optional[Literal['image', 'video', 'audio']] = None,
                    created_after: Optional[float] = Query(None, ge=0, allow_inf_nan=False),
                    created_before: Optional[float] = Query(None, ge=0, allow_inf_nan=False),
                    utc_offset_minutes: int = Query(0, ge=-840, le=840), temporary_only: bool = False,
                    timezone_name: Optional[str] = Query(None, max_length=100),
                    identity: UserContext = Depends(require_user_context)):
    """Read-only retention review; never grants deletion permission."""
    from .media_inventory import owner_inventory
    if created_after is not None and created_before is not None and created_after >= created_before:
        raise HTTPException(422, 'Invalid date range')
    return owner_inventory(identity, media_root(), limit=limit, offset=offset, query=query, media_type=media_type,
                           created_after=created_after, created_before=created_before,
                           utc_offset_minutes=utc_offset_minutes, timezone_name=timezone_name, temporary_only=temporary_only)


# Local image editing is separate from paid generation.
@router.post("/image-editor/library-import")
def image_editor_library_import(source_scope: str = Form(...), source_container_id: str = Form(default=""),
                                asset_type: str = Form(...), asset_id: str = Form(...), variant_id: str = Form(...),
                                identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore
    from ..comic_gen.api import pipeline
    if source_scope not in ("episode", "project", "series", "global") or asset_type not in ("character", "scene", "prop"):
        raise HTTPException(422, "Invalid library selection")
    index = pipeline.get_asset_library_reference_index(identity.owner_profile_id)
    return ImageEditStore(_storage_for(identity)).import_library_variant(
        index, source_scope, source_container_id, asset_type, asset_id, variant_id,
        pipeline._resolve_stored_reference_value)


@router.get("/image-editor/source")
def image_editor_source(reference: str = Query(max_length=2000), identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore
    return ImageEditStore(_storage_for(identity)).source(reference)


@router.get("/image-editor/preview")
def image_editor_preview(reference: str = Query(max_length=2000), expected_sha256: str = Query(pattern=r"^[0-9a-f]{64}$"),
                         identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore
    data, source = ImageEditStore(_storage_for(identity)).source_bytes(reference)
    if source["sha256"] != expected_sha256:
        raise HTTPException(409, "Source changed; reopen the editor")
    return Response(data, media_type=source["mime"], headers={"Cache-Control": "private, no-store"})


@router.get("/image-edits")
def image_edits(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore
    from .material_library import MaterialLibrary
    storage = _storage_for(identity)
    saved = {row['reference']: row for row in MaterialLibrary(storage).list()}
    return [{**row, **({'retention_state': 'permanent', 'asset_id': saved[row['path']]['asset_id'], 'version_id': saved[row['path']]['id']} if row['path'] in saved else {'retention_state': 'temporary'})}
            for row in ImageEditStore(storage).list(limit, offset)]


@router.get("/panorama-assets")
def panorama_assets(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0),
                    identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore
    return ImageEditStore(_storage_for(identity)).list_panorama_assets(limit, offset)


@router.post("/image-edits", status_code=201)
def save_image_edit(file: UploadFile = File(...), reference: str = Form(max_length=2000),
                    source_sha256: str = Form(pattern=r"^[0-9a-f]{64}$"), operation_key: str = Form(min_length=8, max_length=200),
                    projection_type: str = Form(default="perspective_plane"),
                    identity: UserContext = Depends(require_user_context)):
    from .image_editor import ImageEditStore, MAX_IMAGE_BYTES
    from .material_library import MaterialLibrary
    storage = _storage_for(identity)
    library = MaterialLibrary(storage)
    parent = library.parent_for_edit(reference)
    record = ImageEditStore(storage).save(reference, source_sha256,
        file.file.read(MAX_IMAGE_BYTES + 1), file.filename or "edited.png", operation_key, projection_type)
    # Retryable promotion: edit save is immutable/idempotent; failed collection
    # promotion can be retried with the same operation key without another copy.
    if parent:
        saved = library.promote(record['path'], record['title'], parent_reference=reference)
        return {**record, 'retention_state': 'permanent', 'asset_id': saved['asset_id'], 'version_id': saved['id']}
    return {**record, 'retention_state': 'temporary'}


class PromoteMaterialRequest(BaseModel):
    reference: str = Field(min_length=1, max_length=2000)
    title: str = Field(default='', max_length=200)


@router.get('/material-library')
def material_library(identity: UserContext = Depends(require_user_context)):
    from .material_library import MaterialLibrary
    from .material_trash import MaterialTrash
    hidden = MaterialTrash(identity.owner_profile_id, media_root()).hidden('saved')
    # Listing must not initialize Playground storage or recover generation tasks.
    from types import SimpleNamespace
    owner_dir = PlaygroundStorage._owner_dir(identity.owner_profile_id, output_root=media_root())
    storage = SimpleNamespace(asset_dir=os.path.join(owner_dir, 'assets'), media_root=media_root())
    return [row for row in MaterialLibrary(storage).list() if row['id'] not in hidden]


class TrashMaterialRequest(BaseModel):
    scope: Literal['temporary', 'saved']
    material_id: str = Field(min_length=1, max_length=300)


@router.get('/material-trash')
def material_trash(identity: UserContext = Depends(require_user_context)):
    from .material_trash import MaterialTrash
    return MaterialTrash(identity.owner_profile_id, media_root()).list()


@router.post('/material-trash', status_code=201)
def trash_material(body: TrashMaterialRequest, identity: UserContext = Depends(require_user_context)):
    from .material_trash import MaterialTrash
    from .media_inventory import owner_inventory
    store = MaterialTrash(identity.owner_profile_id, media_root())
    prior = next((row for row in store.list() if row['scope'] == body.scope and row['material']['id'] == body.material_id), None)
    if prior:
        return prior
    if body.scope == 'temporary':
        report = owner_inventory(identity, media_root(), limit=1_000_000)
        if report['diagnostics']:
            raise HTTPException(409, 'Material history could not be fully read; retry after reconciliation')
        rows = report['items']
    else:
        rows = material_library(identity)
    item = next((row for row in rows if row['id'] == body.material_id), None)
    if not item:
        raise HTTPException(404, 'Material not found')
    return store.move(body.scope, item)


@router.delete('/material-trash/{trash_id}')
def restore_material(trash_id: str, identity: UserContext = Depends(require_user_context)):
    from .material_trash import MaterialTrash
    return MaterialTrash(identity.owner_profile_id, media_root()).restore(trash_id)


@router.post('/material-library', status_code=201)
def promote_material(body: PromoteMaterialRequest, identity: UserContext = Depends(require_user_context)):
    from .material_library import MaterialLibrary
    return MaterialLibrary(_storage_for(identity)).promote(body.reference, body.title)


@router.get('/material-library/{version_id}/content')
def saved_material_content(version_id: str, identity: UserContext = Depends(require_user_context)):
    from .material_library import MaterialLibrary
    return FileResponse(MaterialLibrary(_storage_for(identity)).content(version_id))


@router.get('/material-preview')
def material_preview(reference: str = Query(max_length=2000), identity: UserContext = Depends(require_user_context)):
    """Return a cached still for an owner-scoped temporary or saved video."""
    from .material_library import MaterialLibrary
    from ...utils.media_thumbnails import create_media_thumbnail

    storage = _storage_for(identity)
    source = MaterialLibrary(storage).resolve(reference)
    if source.suffix.lower() not in {'.mp4', '.mov', '.webm', '.mkv'}:
        raise HTTPException(status_code=415, detail='Video preview is only available for video materials')
    try:
        preview = create_media_thumbnail(str(source), storage.media_root, 320)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=415, detail='Video preview unavailable') from exc
    return FileResponse(preview, media_type='image/webp', headers={'Cache-Control': 'private, no-store'})
