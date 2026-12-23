"""Version-pinned release entry for the current iFrame host topology.

Run on the host: python3 scripts/iframe_release.py inspect
                 sudo python3 scripts/iframe_release.py prepare|deploy --revision <full-sha>
"""

import argparse
import json
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import time
from urllib.request import urlopen


BACKEND = "iframe-backend"
FRONTEND = "lumenx-frontend"
OUTPUT = Path("/srv/lumenx/output")
STATIC = Path("/srv/lumenx/chat-static")
RELEASES = Path("/srv/lumenx/iframe-static-releases")
ENV_FILE = Path("/srv/lumenx/repo/.env")
VOICE_MODEL = Path('/srv/lumenx/models/sensevoice-zh-v1')
VOICE_MOUNT = '/opt/iframe/sensevoice'
NETWORK = "lumenx-net"
BACKEND_PORT = 17177
CANDIDATE_PORT = 17178
REQUIRED_PATHS = {"/asset-index/preview", "/projects", "/series"}
KNOWLEDGE_SECRETS = Path("/srv/lumenx/runtime/knowledge-pg-provision")
KNOWLEDGE_MOUNT = "/run/iframe-knowledge"
REVIEW_CONFIG = Path("/opt/.iframe")
REVIEW_CONFIG_MOUNT = "/run/iframe-review-key"
DIRECTOR_SSH = Path("/srv/lumenx/runtime/director-depth-ssh")
DIRECTOR_SSH_MOUNT = "/root/.ssh"
KNOWLEDGE_PATHS = {"/knowledge/collections", "/knowledge/search", "/knowledge/collections/{collection_id}/sources"}


def run(*args, capture=True):
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None)
    return result.stdout.strip() if capture else ""


def docker_inspect(name):
    return json.loads(run("docker", "inspect", name))[0]


def revision(repo, expected=None):
    value = run("git", "-C", str(repo), "rev-parse", "HEAD")
    if len(value) != 40 or run("git", "-C", str(repo), "status", "--porcelain"):
        raise RuntimeError("Release source must be a clean, pinned Git commit")
    if expected is not None and value != expected:
        raise RuntimeError(f"Host source revision differs from requested release: {value}")
    return value


def github_branch_revision(repo, branch):
    owner = pwd.getpwuid(repo.stat().st_uid).pw_name
    return run("sudo", "-n", "-u", owner, "git", "-C", str(repo), "ls-remote",
               "git@github.com:locopepe2024/iframe.git", f"refs/heads/{branch}")


def require_release_authority(repo, expected):
    if os.geteuid() != 0:
        raise RuntimeError("prepare/deploy require root for owner-scoped data snapshots")
    if not expected or len(expected) != 40 or any(c not in "0123456789abcdef" for c in expected):
        raise RuntimeError("Provide the full 40-character --revision")
    current = revision(repo, expected)
    branch = run("git", "-C", str(repo), "branch", "--show-current")
    if not branch.startswith(("feature/", "fix/")):
        raise RuntimeError(f"Unexpected release branch: {branch}")
    remote = github_branch_revision(repo, branch)
    if not remote or remote.split()[0] != current:
        raise RuntimeError("GitHub feature branch differs from host source")
    return current


def manifest_revision(path):
    data = json.loads(path.read_text())
    value = data.get("source_revision")
    if not isinstance(value, str) or len(value) != 40:
        raise RuntimeError(f"Invalid static manifest: {path}")
    return value


def static_asset_paths(root):
    assets = root / "_next/static"
    return sorted(str(path.relative_to(root)) for path in assets.rglob("*") if path.is_file())


def preserve_static_assets(current, staged, paths):
    for name in paths:
        relative = Path(name)
        if relative.parts[:2] != ("_next", "static") or ".." in relative.parts:
            raise RuntimeError(f"Invalid previous static asset: {name}")
        source = current / relative
        target = staged / relative
        if not source.is_file() or source.is_symlink():
            raise RuntimeError(f"Missing previous static asset: {name}")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def verify_topology(backend, frontend):
    mounts = backend["Mounts"]
    output = [m for m in mounts if m["Destination"] == "/app/output"]
    if len(output) != 1 or output[0]["Type"] != "bind" or output[0]["Source"] != str(OUTPUT) or not output[0]["RW"]:
        raise RuntimeError("Unexpected backend output mount")
    extra = [mount for mount in mounts if mount["Destination"] != "/app/output"]
    allowed_extra = {
        (str(VOICE_MODEL), VOICE_MOUNT),
        (str(KNOWLEDGE_SECRETS), KNOWLEDGE_MOUNT),
        (str(REVIEW_CONFIG), REVIEW_CONFIG_MOUNT),
        (str(DIRECTOR_SSH), DIRECTOR_SSH_MOUNT),
    }
    if any(
        mount["Type"] != "bind"
        or (mount["Source"], mount["Destination"]) not in allowed_extra
        or mount["RW"]
        for mount in extra
    ) or NETWORK not in backend["NetworkSettings"]["Networks"]:
        raise RuntimeError("Unexpected backend mounts or network")
    binding = backend["HostConfig"]["PortBindings"].get("17177/tcp")
    if binding != [{"HostIp": "127.0.0.1", "HostPort": str(BACKEND_PORT)}]:
        raise RuntimeError("Unexpected backend port binding")
    front_mounts = {m["Destination"]: m for m in frontend["Mounts"]}
    static_mount = front_mounts.get("/usr/share/nginx/html")
    if not static_mount or static_mount["Source"] != str(STATIC):
        raise RuntimeError("Unexpected frontend static mount")
    if NETWORK not in frontend["NetworkSettings"]["Networks"]:
        raise RuntimeError("Unexpected frontend network")
    frontend_runtime(frontend)


def frontend_runtime(frontend):
    mounts = {mount["Destination"]: mount for mount in frontend["Mounts"]}
    config = mounts.get("/etc/nginx/conf.d/default.conf")
    if not config or config["Type"] != "bind" or config["RW"]:
        raise RuntimeError("Unexpected frontend nginx config mount")
    binding = frontend["HostConfig"]["PortBindings"].get("80/tcp")
    if binding != [{"HostIp": "", "HostPort": "3000"}]:
        raise RuntimeError("Unexpected frontend port binding")
    return config["Source"]


def store_identity(image, output):
    result = run(
        "docker", "run", "--rm", "-e", "PYTHONPATH=/app", "-v", f"{output}:/app/output:ro", image,
        "python", "scripts/check_project_store_compatibility.py", "/app/output",
    )
    return json.loads(result.splitlines()[-1])


def store_ids(output):
    result = {}
    for filename in ("projects.json", "series.json"):
        data = json.loads((output / filename).read_text())
        if not isinstance(data, dict):
            raise RuntimeError(f"Invalid {filename}: expected an object")
        result[filename] = sorted(data)
    return result


STATE_FILES = ("projects.json", "series.json", "library_assets.json")


def copy_state_snapshot(source, destination):
    """Copy only durable startup state; media can be multiple gigabytes."""
    destination.mkdir(parents=True)
    names = set(STATE_FILES)
    names.update(path.name for path in source.glob("*.sqlite3*"))
    names.update(path.name for path in source.glob("*.db*"))
    for name in sorted(names):
        path = source / name
        if path.is_symlink():
            raise RuntimeError(f"Unsafe state path: {path}")
        if not path.exists():
            if name in ("projects.json", "series.json"):
                raise RuntimeError(f"Missing required state: {path}")
            continue
        if not path.is_file():
            raise RuntimeError(f"Unsafe state path: {path}")
        shutil.copy2(path, destination / name)


def require_disk_budget(source, target):
    files = list(source.glob("*.json")) + list(source.glob("*.sqlite3*")) + list(source.glob("*.db*"))
    required = sum(path.stat().st_size for path in files if path.is_file()) * 3 + 256 * 1024 * 1024
    available = shutil.disk_usage(target).free
    if available < required:
        raise RuntimeError(f"Insufficient disk space for state snapshots: need {required}, free {available}")


def image_revision(image):
    value = docker_inspect(image)["Config"].get("Labels", {}).get("org.opencontainers.image.revision")
    if not value or len(value) != 40:
        raise RuntimeError(f"Missing revision label on {image}")
    return value


def wait_http(url, expected_paths=None, expected_revision=None, attempts=30):
    error = None
    for _ in range(attempts):
        try:
            with urlopen(url, timeout=3) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status}")
                if expected_paths is not None or expected_revision is not None:
                    payload = json.load(response)
                if expected_paths is not None:
                    paths = payload["paths"]
                    missing = expected_paths - paths.keys()
                    if missing:
                        raise RuntimeError(f"Missing API routes: {sorted(missing)}")
                if expected_revision is not None and payload.get("source_revision") != expected_revision:
                    raise RuntimeError("Live static response has the wrong revision")
            return
        except Exception as exc:
            error = exc
            time.sleep(2)
    raise RuntimeError(f"Health check failed at {url}: {error}")


def managed_env():
    if ENV_FILE.is_symlink() or not ENV_FILE.is_file():
        raise RuntimeError(f"Missing managed backend environment: {ENV_FILE}")
    metadata = ENV_FILE.stat()
    if metadata.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise RuntimeError(f"Managed backend environment must be private: {ENV_FILE}")
    if metadata.st_size == 0:
        raise RuntimeError(f"Managed backend environment is empty: {ENV_FILE}")
    return ENV_FILE


def knowledge_runtime(env_path):
    values = {}
    for line in env_path.read_text().splitlines():
        if line.startswith("IFRAME_KNOWLEDGE_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value
    if not values:
        return False
    required = {
        "IFRAME_KNOWLEDGE_PG_HOST", "IFRAME_KNOWLEDGE_PG_USER",
        "IFRAME_KNOWLEDGE_PG_PASSWORD_FILE", "IFRAME_KNOWLEDGE_PG_CA_FILE",
        "IFRAME_KNOWLEDGE_BLOB_BACKEND", "IFRAME_KNOWLEDGE_COS_REGION",
        "IFRAME_KNOWLEDGE_COS_BUCKET", "IFRAME_KNOWLEDGE_COS_SECRET_ID_FILE",
        "IFRAME_KNOWLEDGE_COS_SECRET_KEY_FILE",
    }
    if not required <= values.keys() or not all(values[name] for name in required) or not KNOWLEDGE_SECRETS.is_dir():
        raise RuntimeError("Incomplete knowledge runtime configuration")
    expected = {
        "IFRAME_KNOWLEDGE_PG_PASSWORD_FILE": f"{KNOWLEDGE_MOUNT}/knowledge-pg-app-password",
        "IFRAME_KNOWLEDGE_PG_CA_FILE": f"{KNOWLEDGE_MOUNT}/knowledge-pg-ca.pem",
        "IFRAME_KNOWLEDGE_COS_SECRET_ID_FILE": f"{KNOWLEDGE_MOUNT}/knowledge-cos-secret-id",
        "IFRAME_KNOWLEDGE_COS_SECRET_KEY_FILE": f"{KNOWLEDGE_MOUNT}/knowledge-cos-secret-key",
        "IFRAME_KNOWLEDGE_BLOB_BACKEND": "cos",
    }
    if any(values[name] != value for name, value in expected.items()):
        raise RuntimeError("Knowledge runtime paths or backend are invalid")
    if KNOWLEDGE_SECRETS.is_symlink() or KNOWLEDGE_SECRETS.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise RuntimeError("Knowledge secret directory is unsafe")
    for name in ("knowledge-pg-app-password", "knowledge-pg-ca.pem",
                 "knowledge-cos-secret-id", "knowledge-cos-secret-key"):
        path = KNOWLEDGE_SECRETS / name
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise RuntimeError(f"Missing or unsafe knowledge secret: {name}")
    return True


def voice_runtime(env_path):
    settings = {}
    for line in env_path.read_text().splitlines():
        key, _, value = line.partition('=')
        if key.startswith('IFRAME_VOICE_'):
            settings[key] = value.strip()
    owners = settings.get('IFRAME_VOICE_OWNERS', '')
    if owners:
        if any(not owner.strip() or '*' in owner or owner != owner.strip() for owner in owners.split(',')):
            raise RuntimeError('Expected explicit voice test owners')
        if not all(settings.get('IFRAME_VOICE_' + field) for field in ('TURN_URL', 'TURN_USER', 'TURN_PASSWORD', 'STUN_URL')):
            raise RuntimeError('Incomplete companion relay settings')
    if not owners and not VOICE_MODEL.exists():
        return []
    if VOICE_MODEL.is_symlink() or not VOICE_MODEL.is_dir():
        raise RuntimeError('Missing voice model directory')
    for name in ('model.int8.onnx', 'tokens.txt'):
        source = VOICE_MODEL / name
        if source.is_symlink() or not source.is_file() or not source.stat().st_size:
            raise RuntimeError('Incomplete voice model')
    return ['-v', f'{VOICE_MODEL}:{VOICE_MOUNT}:ro', '-e', f'IFRAME_SENSEVOICE_DIR={VOICE_MOUNT}']


def create_backend(name, image, env_path, output, host_port, *, restart=False):
    args = ["docker", "create", "--name", name, "--network", NETWORK, "--network-alias", "backend" if restart else name,
            "--env-file", str(env_path), "-v", f"{output}:/app/output", "-p", f"127.0.0.1:{host_port}:17177"]
    args += voice_runtime(env_path)
    if knowledge_runtime(env_path):
        args += ["-v", f"{KNOWLEDGE_SECRETS}:{KNOWLEDGE_MOUNT}:ro"]
    if REVIEW_CONFIG.is_file():
        args += ["-v", f"{REVIEW_CONFIG}:{REVIEW_CONFIG_MOUNT}:ro", "-e", f"IFRAME_PLATFORM_REVIEW_CONFIG={REVIEW_CONFIG_MOUNT}"]
    remote_depth = any(line.partition("=")[0].strip() == "DIRECTOR_DEPTH_MEDIA_SSH_TARGET"
                       and line.partition("=")[2].strip().strip("\"'")
                       for line in env_path.read_text().splitlines())
    if remote_depth:
        if DIRECTOR_SSH.is_symlink() or not DIRECTOR_SSH.is_dir() or DIRECTOR_SSH.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise RuntimeError("Missing or unsafe media SSH directory")
        args += ["-v", f"{DIRECTOR_SSH}:{DIRECTOR_SSH_MOUNT}:ro"]
    if restart:
        args += ["--restart", "unless-stopped"]
    run(*(args + [image]))


def create_frontend(name, frontend):
    config_source = frontend_runtime(frontend)
    run("docker", "create", "--name", name, "--network", NETWORK,
        "--restart", "unless-stopped", "-p", "3000:80",
        "-v", f"{STATIC}:/usr/share/nginx/html:ro",
        "-v", f"{config_source}:/etc/nginx/conf.d/default.conf:ro",
        frontend["Config"]["Image"])


def remove_container(name):
    subprocess.run(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def inspect(repo):
    rev = revision(repo)
    backend = docker_inspect(BACKEND)
    frontend = docker_inspect(FRONTEND)
    verify_topology(backend, frontend)
    running = backend["Config"]["Labels"]["org.opencontainers.image.revision"]
    static = manifest_revision(STATIC / "build-manifest.json")
    if running != static:
        raise RuntimeError(f"Production backend/static mismatch: {running} != {static}")
    print(json.dumps({"source": rev, "backend": running, "static": static, "topology": "verified"}))
    return rev, backend


def prepare(repo, expected):
    require_release_authority(repo, expected)
    rev, backend = inspect(repo)
    release = RELEASES / rev
    if (release / "prepared.json").exists() or (release / "static").exists():
        raise RuntimeError("Release is already prepared; remove or archive it explicitly")
    release.mkdir(parents=True, exist_ok=True)
    image = f"iframe-backend:git-{rev[:12]}"
    candidate = f"iframe-backend-candidate-{rev[:12]}"
    isolated = release / "candidate-output"
    if isolated.exists():
        raise RuntimeError(f"Candidate output already exists: {isolated}")
    if run("git", "-C", str(repo), "rev-parse", "HEAD") != rev:
        raise RuntimeError("Source changed during prepare")
    run("docker", "build", "-f", str(repo / "Dockerfile.backend"), "-t", image,
        "--label", f"org.opencontainers.image.revision={rev}", str(repo), capture=False)
    run("bash", str(repo / "scripts/build_frontend_static.sh"), capture=False)
    if image_revision(image) != rev or manifest_revision(repo / "frontend/out/build-manifest.json") != rev:
        raise RuntimeError("Built backend and frontend revisions differ from source")
    shutil.copytree(repo / "frontend/out", release / "static")

    # Candidate startup writes SQLite recovery state. Copy its durable state,
    # including sidecars, while leaving large media trees outside the sandbox.
    require_disk_budget(OUTPUT, RELEASES)
    copy_state_snapshot(OUTPUT, isolated)
    env_path = managed_env()
    try:
        baseline = store_ids(isolated)
        store_identity(image, isolated)
        create_backend(candidate, image, env_path, isolated, CANDIDATE_PORT)
        run("docker", "start", candidate)
        required_paths = REQUIRED_PATHS | (KNOWLEDGE_PATHS if knowledge_runtime(env_path) else set())
        wait_http(f"http://127.0.0.1:{CANDIDATE_PORT}/openapi.json", required_paths)
        if knowledge_runtime(env_path):
            run("docker", "exec", candidate, "python", "-c",
                "from src.apps.knowledge import store; c = store.connect(); c.close(); print('knowledge_db=ok')")
        store_identity(image, isolated)
        if store_ids(isolated) != baseline:
            raise RuntimeError("Candidate startup changed project or series identities")
        (release / "prepared.json").write_text(json.dumps({"revision": rev, "image": image, "ids": baseline,
                                                        "static_assets": static_asset_paths(release / "static")}, indent=2))
        print(f"Prepared {rev}: isolated candidate healthy; production unchanged")
    finally:
        remove_container(candidate)
        shutil.rmtree(isolated)


def deploy(repo, expected):
    require_release_authority(repo, expected)
    rev, backend = inspect(repo)
    frontend = docker_inspect(FRONTEND)
    release = RELEASES / rev
    prepared = json.loads((release / "prepared.json").read_text())
    image = prepared["image"]
    if prepared["revision"] != rev or image_revision(image) != rev or manifest_revision(release / "static/build-manifest.json") != rev:
        raise RuntimeError("Prepared release does not match source, image, and static files")
    if store_ids(OUTPUT) != prepared["ids"]:
        raise RuntimeError("Project/series identities changed since prepare; prepare again")
    old_name = f"{BACKEND}-before-{rev[:12]}"
    old_frontend = f"{FRONTEND}-before-{rev[:12]}"
    old_static = RELEASES / f"before-{rev[:12]}"
    if old_static.exists() or any(subprocess.run(["docker", "inspect", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0 for name in (old_name, old_frontend)):
        raise RuntimeError("Rollback target already exists")
    staged_static = release / "static"
    current_release = RELEASES / manifest_revision(STATIC / "build-manifest.json")
    current_deployment = current_release / "deployment.json"
    previous = json.loads(current_deployment.read_text()) if current_deployment.exists() else {}
    previous_assets = previous.get("static_assets")
    if not isinstance(previous_assets, list):
        previous_assets = static_asset_paths(STATIC)
    preserve_static_assets(STATIC, staged_static, previous_assets)
    backup = release / "data-before-switch"
    if backup.exists():
        raise RuntimeError("Data backup already exists")
    env_path = managed_env()
    backend_renamed = False
    frontend_renamed = False
    static_switched = False
    try:
        # Stop incoming writes before freezing the old process and copying data.
        run("docker", "stop", FRONTEND)
        run("docker", "stop", "--time", "210", BACKEND)
        require_disk_budget(OUTPUT, RELEASES)
        copy_state_snapshot(OUTPUT, backup)
        if store_ids(OUTPUT) != prepared["ids"] or store_ids(backup) != prepared["ids"]:
            raise RuntimeError("Project/series identities changed during freeze")
        store_identity(image, backup)
        run("docker", "rename", BACKEND, old_name)
        backend_renamed = True
        create_backend(BACKEND, image, env_path, OUTPUT, BACKEND_PORT, restart=True)
        run("docker", "start", BACKEND)
        required_paths = REQUIRED_PATHS | (KNOWLEDGE_PATHS if knowledge_runtime(env_path) else set())
        wait_http(f"http://127.0.0.1:{BACKEND_PORT}/openapi.json", required_paths)
        store_identity(image, OUTPUT)
        if store_ids(OUTPUT) != prepared["ids"]:
            raise RuntimeError("Project/series identities changed after backend start")
        STATIC.rename(old_static)
        static_switched = True
        staged_static.rename(STATIC)
        # A bind-mounted directory stays attached to its old inode after a
        # host rename, so the frontend container must be recreated.
        run("docker", "rename", FRONTEND, old_frontend)
        frontend_renamed = True
        create_frontend(FRONTEND, frontend)
        run("docker", "start", FRONTEND)
        wait_http("http://127.0.0.1:3000/build-manifest.json", expected_revision=rev)
        if manifest_revision(STATIC / "build-manifest.json") != rev:
            raise RuntimeError("Live static revision mismatch")
        (release / "deployment.json").write_text(json.dumps({"revision": rev, "rollback_backend": old_name,
            "rollback_frontend": old_frontend, "rollback_static": str(old_static),
            "static_assets": prepared.get("static_assets", static_asset_paths(STATIC))}, indent=2))
        print(f"Deployed {rev}; rollback preserved as {old_name} and {old_static}")
    except Exception:
        if frontend_renamed:
            remove_container(FRONTEND)
            run("docker", "rename", old_frontend, FRONTEND)
        if static_switched:
            if STATIC.exists():
                STATIC.rename(release / "static-failed")
            old_static.rename(STATIC)
        if backend_renamed:
            remove_container(BACKEND)
            run("docker", "rename", old_name, BACKEND)
        run("docker", "start", BACKEND)
        run("docker", "start", FRONTEND)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "prepare", "deploy"))
    parser.add_argument("--repo", type=Path, default=Path("/srv/lumenx/repo"))
    parser.add_argument("--revision", help="Full reviewed Git commit for prepare/deploy")
    args = parser.parse_args()
    if args.action == "inspect":
        inspect(args.repo.resolve())
    elif args.action == "prepare":
        prepare(args.repo.resolve(), args.revision)
    else:
        deploy(args.repo.resolve(), args.revision)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError, KeyError) as exc:
        print(f"iFrame release blocked: {exc}", file=sys.stderr)
        raise SystemExit(1)
