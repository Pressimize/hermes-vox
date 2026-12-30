"""Model catalog, explicit downloads, verification and safe switching per Hermes profile.

``models.py``, ``worker.py`` and ``cli.py`` are identical in hermes-verba and hermes-vox.

Layout below the store root: ``<family>/<variant>/`` (files plus ``installed.json``),
``.staging/`` for unfinished downloads and ``state.json``. Nothing is ever deleted except
unfinished downloads and a damaged copy that a fresh download replaces.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping, Optional

PLUGIN_DIR = Path(__file__).resolve().parent
MANIFEST = "installed.json"
CHUNK = 1024 * 1024
SMOKE_TIMEOUT = 600.0


class ModelError(Exception):
    pass


class Cancelled(ModelError):
    pass


def load_catalog(path: Path = PLUGIN_DIR / "catalog.json") -> dict[str, dict]:
    models = json.loads(path.read_text(encoding="utf-8"))["models"]
    return {f"{m['family']}/{m['variant']}": m for m in models}


def profile_root(plugin: str) -> Path:
    """``<HERMES_HOME>/<plugin>-models``, resolved per call so profiles never share a store."""
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except ImportError:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    return home / f"{plugin}-models"


def file_digest(path: Path, algorithm: str = "sha256") -> str:
    """``sha256``, or ``git`` for the blob hash Hugging Face publishes for small files."""
    if algorithm == "git":
        digest = hashlib.sha1(b"blob %d\0" % path.stat().st_size)
    else:
        digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _matches(path: Path, spec: Mapping[str, Any]) -> bool:
    if not path.is_file() or path.stat().st_size != spec["size"]:
        return False
    algorithm = "sha256" if "sha256" in spec else "git"
    return file_digest(path, algorithm) == spec[algorithm]


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, part = tempfile.mkstemp(prefix=".json-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(value, out, indent=1)
        os.replace(part, path)
    finally:
        if os.path.exists(part):
            os.unlink(part)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


@contextlib.contextmanager
def _file_lock(path: Path):
    """Non-blocking lock that the OS releases if the process dies."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ModelError("another process is changing this model store; try again later") from None
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _extract(archive: Path, target: Path) -> None:
    """Regular files and directories only, without the archive's top folder."""
    with tarfile.open(archive) as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if member.name.startswith("/") or any(p == ".." or ":" in p or "\\" in p for p in parts):
                raise ModelError("unsafe path in archive")
            if not (member.isfile() or member.isdir()):
                raise ModelError("unsupported entry in archive")
            if len(parts) < 2 or member.isdir():
                continue
            destination = target.joinpath(*parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, destination.open("wb") as out:
                shutil.copyfileobj(source, out, CHUNK)


class Store:
    def __init__(self, root: Path, catalog: Mapping[str, dict]):
        self.root = Path(root)
        self.catalog = dict(catalog)

    def meta(self, model_id: str) -> dict:
        try:
            return self.catalog[model_id]
        except KeyError:
            raise ModelError(f"unknown model: {model_id}") from None

    def path(self, model_id: str) -> Path:
        self.meta(model_id)
        return self.root.joinpath(*model_id.split("/"))

    def installed(self, model_id: str) -> bool:
        """Cheap: manifest of the pinned revision and all file sizes. ``verify`` checks content."""
        folder = self.path(model_id)
        manifest = _read_json(folder / MANIFEST)
        if manifest.get("revision") != self.meta(model_id)["revision"] or not manifest.get("files"):
            return False
        try:
            return all((folder / name).stat().st_size == spec["size"] for name, spec in manifest["files"].items())
        except OSError:
            return False

    def verify(self, model_id: str) -> bool:
        if not self.installed(model_id):
            return False
        folder = self.path(model_id)
        files = _read_json(folder / MANIFEST)["files"]
        return all(_matches(folder / name, spec) for name, spec in files.items())

    # -- download ---------------------------------------------------------

    def download(
        self,
        model_id: str,
        *,
        accept_license: bool = False,
        progress: Callable[[str, int, int], None] = lambda *_: None,
        cancel: Optional[threading.Event] = None,
        retries: int = 3,
        opener: Callable[..., Any] = urllib.request.urlopen,
    ) -> Path:
        """Fetch the pinned files, verify them, then publish the folder in one rename.

        Verified files survive a cancelled or failed run and are not fetched again.
        """
        meta = self.meta(model_id)
        if not accept_license:
            raise ModelError(f"license not accepted: {meta['license']} ({meta['license_url']})")
        cancel = cancel or threading.Event()
        final = self.path(model_id)
        staging = self.root / ".staging" / model_id.replace("/", "--")
        with _file_lock(self.root / ".staging" / (staging.name + ".lock")):
            if self.verify(model_id):
                return final
            staging.mkdir(parents=True, exist_ok=True)
            for spec in meta["files"]:
                target = staging / spec["path"]
                if not _matches(target, spec):
                    self._fetch(meta["base"] + spec["path"], target, spec, progress, cancel, retries, opener)
            if meta.get("archive"):
                content = staging / "content"
                shutil.rmtree(content, ignore_errors=True)
                for spec in meta["files"]:
                    _extract(staging / spec["path"], content)
                files = {p.relative_to(content).as_posix(): {"size": p.stat().st_size, "sha256": file_digest(p)}
                         for p in content.rglob("*") if p.is_file()}
            else:
                content = staging
                files = {s["path"]: {k: s[k] for k in ("size", "sha256", "git") if k in s} for s in meta["files"]}
            missing = [name for name in meta.get("required", []) if not (content / name).is_file()]
            if missing:
                raise ModelError(f"download is missing {', '.join(missing)}")
            _write_json(content / MANIFEST, {"revision": meta["revision"], "files": files})
            final.parent.mkdir(parents=True, exist_ok=True)
            damaged = self.root / ".staging" / (staging.name + ".damaged")
            shutil.rmtree(damaged, ignore_errors=True)
            if final.exists():
                os.replace(final, damaged)
            os.replace(content, final)
            shutil.rmtree(damaged, ignore_errors=True)
            shutil.rmtree(staging, ignore_errors=True)
        return final

    def _fetch(self, url, target: Path, spec, progress, cancel, retries, opener) -> None:
        if not url.startswith("https://"):
            raise ModelError("refusing a source without https")
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        failure = ""
        for attempt in range(max(1, retries)):
            if attempt and cancel.wait(min(2 ** attempt, 10)):
                break
            try:
                done = 0
                with opener(url, timeout=30) as response, part.open("wb") as out:
                    while not cancel.is_set():
                        block = response.read(CHUNK)
                        if not block:
                            break
                        done += len(block)
                        if done > spec["size"]:
                            raise ModelError("larger than the catalog says")
                        out.write(block)
                        progress(spec["path"], done, spec["size"])
                if cancel.is_set():
                    break
                if not _matches(part, spec):
                    raise ModelError("size or checksum mismatch")
                os.replace(part, target)
                return
            except (OSError, ValueError, ModelError) as error:
                failure = str(error) if isinstance(error, ModelError) else type(error).__name__
            finally:
                # Also on Ctrl+C: an unverified partial file never stays behind.
                part.unlink(missing_ok=True)
        if cancel.is_set():
            raise Cancelled("download cancelled")
        raise ModelError(f"download of {spec['path']} failed: {failure}")

    # -- switching --------------------------------------------------------

    def state(self) -> dict:
        state = _read_json(self.root / "state.json")
        state.setdefault("slots", {})
        state.setdefault("tested", {})
        return state

    def activate(self, model_id: str, smoke: Callable[[str, Path, dict], dict]) -> dict:
        """Verify, run the offline smoke test, and only then switch the model's slot.

        On any failure the state file is untouched, so the previous model stays active.
        """
        meta = self.meta(model_id)
        with _file_lock(self.root / "state.lock"):
            if not self.verify(model_id):
                raise ModelError(f"{model_id} is not installed or damaged; download it again")
            report = smoke(model_id, self.path(model_id), meta)
            state = self.state()
            slot = state["slots"].setdefault(meta["slot"], {"active": None, "previous": None})
            if slot["active"] != model_id:
                slot["previous"], slot["active"] = slot["active"], model_id
            state["tested"][model_id] = dict(report, revision=meta["revision"])
            _write_json(self.root / "state.json", state)
        return report

    def rollback(self, slot: str, smoke: Callable[[str, Path, dict], dict]) -> str:
        previous = self.state()["slots"].get(slot, {}).get("previous")
        if not previous or previous not in self.catalog:
            raise ModelError(f"no previous model for {slot}")
        self.activate(previous, smoke)
        return previous

    def usable(self, model_id: str) -> bool:
        """Installed and smoke-tested at the pinned revision."""
        if model_id not in self.catalog or not self.installed(model_id):
            return False
        return self.state()["tested"].get(model_id, {}).get("revision") == self.meta(model_id)["revision"]

    def resolve(self, slot: str, variant: Optional[str] = None) -> str:
        """Model ID to run for *slot*; *variant* pins another tested model of the same family."""
        if variant:
            model_id = f"{slot.split(':')[0]}/{variant}"
        else:
            model_id = self.state()["slots"].get(slot, {}).get("active")
        if not model_id or not self.usable(model_id) or self.meta(model_id)["slot"] != slot:
            raise ModelError(f"no tested model for {slot}")
        return model_id


def _kill_tree(process: subprocess.Popen) -> None:
    """The venv python on Windows is a launcher: the model runs in its child."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True,
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    process.kill()
    process.wait()


def run_worker(
    model_id: str, folder: Path, meta: Mapping[str, Any], *, args: Optional[Mapping[str, Any]] = None,
    timeout: float = SMOKE_TIMEOUT, cancel: Optional[threading.Event] = None, worker: Path = PLUGIN_DIR / "worker.py",
) -> dict:
    """Load and run a model in a separate offline process, so a native crash cannot take
    Hermes down and timeout or cancellation really stop the work."""
    with tempfile.TemporaryDirectory(prefix="model-check-", ignore_cleanup_errors=True) as work:
        job, report = Path(work, "job.json"), Path(work, "report.json")
        _write_json(job, {"sys_path": sys.path, "plugin_dir": str(PLUGIN_DIR), "model_id": model_id,
                          "model_dir": str(folder), "meta": dict(meta), "args": dict(args or {})})
        env = dict(os.environ, HF_HUB_OFFLINE="1")
        with Path(work, "log").open("w+b") as log:
            process = subprocess.Popen(
                [sys.executable, str(worker), str(job), str(report)], env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                start_new_session=os.name != "nt")
            end = time.monotonic() + timeout
            try:
                while process.poll() is None:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("model check cancelled")
                    if time.monotonic() >= end:
                        raise ModelError("model check timed out")
                    time.sleep(0.05)
            finally:
                if process.poll() is None:
                    _kill_tree(process)
        result = _read_json(report)
    if process.returncode or "error" in result or not result:
        raise ModelError(f"model check failed: {result.get('error') or f'exit code {process.returncode}'}")
    return result
