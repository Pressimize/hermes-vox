"""Dashboard backend, mounted by Hermes at ``/api/plugins/<name>/``.

Hermes authenticates every ``/api/`` request and binds the requested profile (home and secrets)
before a handler runs. Keys are write-only: no response ever contains one. Request bodies,
config values, audio and exception messages are never logged.

This file is identical in hermes-verba and hermes-vox; what differs lives in ``dashboard_spec.py``.
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import importlib.util
import json
import logging
import math
import re
import sys
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

ROOT = Path(__file__).resolve().parents[1]
NAME = json.loads((ROOT / "dashboard" / "manifest.json").read_text(encoding="utf-8"))["name"]
MAX_BODY = 64 * 1024
TEST_TIMEOUT = 50.0  # below the 60 s Hermes allows a request that runs in a profile's plugin host
MAX_TEXT = 500

logger = logging.getLogger(__name__)


def _load_package():
    """The plugin directory as a package of its own, fresh after an update of the plugin."""
    package = f"_{NAME}_dashboard"
    for key in [key for key in sys.modules if key == package or key.startswith(package + ".")]:
        del sys.modules[key]
    spec = importlib.util.spec_from_file_location(
        package, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules[package] = module
    spec.loader.exec_module(module)
    return module, importlib.import_module(package + ".dashboard_spec")


plugin, spec = _load_package()
models = importlib.import_module(plugin.__name__ + ".models")
routing = importlib.import_module(plugin.__name__ + ".routing")
cloud = importlib.import_module(plugin.__name__ + ".cloud")
catalogs = importlib.import_module(plugin.__name__ + ".catalogs")
selfhosted = importlib.import_module(plugin.__name__ + ".selfhosted")

router = APIRouter()
_save_lock = threading.Lock()


class Refused(Exception):
    """A request this backend rejects. ``message`` is fixed German text, never request content."""

    def __init__(self, message: str, status: int = 400, **extra: Any):
        super().__init__(message)
        self.status, self.body = status, {"error": message, **extra}


# -- config ----------------------------------------------------------------

def _dig(value: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _settings_in(config: Mapping[str, Any]) -> dict[str, Any]:
    """The settings ``ctx.get_config`` would resolve, with the same precedence."""
    found: dict[str, Any] = {}
    for source in (_dig(config, "plugins", NAME), _dig(config, "plugins", "entries", NAME, "config"),
                   _dig(config, "plugins", "entries", NAME, "settings")):
        if isinstance(source, Mapping):
            found.update(source)
    return {key: value for key, value in found.items() if key in plugin._KEYS and value is not None}


def _raw_config() -> dict[str, Any]:
    """config.yaml as written: ``${VAR}`` references stay references."""
    from hermes_cli.config import read_raw_config

    return read_raw_config() or {}


def _expanded_config() -> dict[str, Any]:
    from hermes_cli.config import load_config_readonly

    return load_config_readonly() or {}


def _chain_of(settings: Mapping[str, Any]) -> list:
    chain = settings.get("chain")
    return [entry for entry in chain if isinstance(entry, Mapping)] if isinstance(chain, list) else []


def _local_only(settings: Mapping[str, Any]) -> bool:
    return settings.get("local_only", True) is not False


def _global_values(config: Mapping[str, Any]) -> dict[str, Any]:
    settings = _settings_in(config)
    values = {}
    for field in spec.GLOBAL_FIELDS:
        source = _dig(config, spec.SECTION, NAME) if field.get("target") == "hermes" else settings
        values[field["key"]] = _dig(source, field["key"])
    values["local_only"] = _local_only(settings)
    return values


def _revision(config: Mapping[str, Any]) -> str:
    seen = [_settings_in(config), _dig(config, spec.SECTION, NAME)]
    return hashlib.sha256(json.dumps(seen, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _managed_keys(stage: str) -> set:
    return {"stage", "enabled", "cloud_opt_in", "timeout"} | {f["key"] for f in spec.STAGES[stage]["fields"]}


def _public_entry(index: int, entry: Mapping[str, Any]) -> dict[str, Any]:
    """Only the options the page edits. Anything else in the entry (a proxy URL may carry a
    password) stays on the server."""
    stage = entry.get("stage")
    known = isinstance(stage, str) and stage in spec.STAGES
    options = {f["key"]: entry[f["key"]] for f in spec.STAGES[stage]["fields"] if f["key"] in entry} if known else {}
    if "@" in str(options.get("base_url", "")):  # refused at run time; never show a password
        options["base_url"] = ""
    return {"source_index": index, "stage": stage if isinstance(stage, str) else "", "known": known,
            "enabled": entry.get("enabled") is True, "cloud_opt_in": entry.get("cloud_opt_in") is True,
            "timeout": entry.get("timeout"), "options": options, "proxy_configured": bool(entry.get("proxy"))}


def _destinations(settings: Mapping[str, Any]) -> set:
    """(stage, own server address or "") of everything that would send data off this process."""
    local_only = _local_only(settings)
    return {(entry["stage"], str(entry.get("base_url") or "")) for entry in _chain_of(settings)
            if not routing.gate(entry, plugin.STAGES, local_only) and routing.is_remote(plugin.STAGES[entry["stage"]])}


def _live_remote(settings: Mapping[str, Any]) -> set:
    """Stages that would send data to a vendor or a server with these settings."""
    return {stage for stage, _ in _destinations(settings)}


def _own_servers(settings: Mapping[str, Any]) -> set:
    """(stage, address) of every own server that may be contacted: for its catalog the opt-in is
    enough, the stage need not be switched on."""
    if _local_only(settings):
        return set()
    return {(entry["stage"], str(entry["base_url"])) for entry in _chain_of(settings)
            if entry.get("base_url") and entry.get("cloud_opt_in") is True
            and getattr(plugin.STAGES.get(str(entry.get("stage"))), "self_hosted", False)}


# -- validation ------------------------------------------------------------

def _number(value: Any, low: float, high: float, label: str, integer: bool = False) -> float | int:
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if not ok or not low <= value <= high or (integer and value != int(value)):
        raise Refused(f"{label}: Zahl zwischen {low:g} und {high:g} erwartet", 422)
    return int(value) if integer else value


def _text(value: Any, field: Mapping[str, Any]) -> str:
    label = field["label"]
    if not isinstance(value, str) or len(value) > field.get("max_length", MAX_TEXT):
        raise Refused(f"{label}: Text ist zu lang oder ungültig", 422)
    if field.get("pattern") and not re.fullmatch(field["pattern"], value):
        raise Refused(f"{label}: unerwartetes Format", 422)
    return value


def _voice(value: Any, field: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        return _text(value, field)
    if not isinstance(value, Mapping) or not set(value) <= {"de", "en"}:
        raise Refused(f"{field['label']}: eine Stimme je Sprache erwartet", 422)
    out = {code: _text(voice, field) for code, voice in value.items() if voice != ""}
    if field.get("locale") and any(not voice.lower().startswith(code + "-") for code, voice in out.items()):
        raise Refused(f"{field['label']}: die Stimme passt nicht zur Sprache", 422)
    return out


def _records(stage: str, entry: Mapping[str, Any]) -> dict:
    """Model ID -> record of a cloud stage, from its curated list and cache. Offline."""
    adapter = plugin.STAGES[stage]
    if not routing.is_remote(adapter):
        return {}
    return {record["id"]: record for record in adapter.catalog(entry)["models"]}


def _validate(field: Mapping[str, Any], value: Any, models_known: Any = ()) -> Any:
    """The value to store, or None to leave the option out. ``models_known``: what a model field takes."""
    kind, label = field["type"], field["label"]
    if value is None or value == "" or (kind in ("voice", "blend") and value == {}):
        return None
    if kind in ("number", "int"):
        return _number(value, field["min"], field["max"], label, kind == "int")
    if kind == "speed":
        if isinstance(value, list) and len(value) == 2:
            pair = sorted(_number(v, field["min"], field["max"], label) for v in value)
            return pair
        return _number(value, field["min"], field["max"], label)
    if kind == "bool":
        if not isinstance(value, bool):
            raise Refused(f"{label}: Ja oder Nein erwartet", 422)
        return value
    if kind == "url":
        url = selfhosted.base_url(value)
        if not url:
            raise Refused(f"{label}: http(s)://host[:port] ohne Zugangsdaten; http nur für private Adressen", 422)
        return url
    if kind == "model":
        known = isinstance(value, str) and value in models_known
        if not known and not (field.get("manual") and catalogs.valid_id(value)):
            raise Refused(f"{label}: unbekanntes Modell. Katalog aktualisieren oder ein anderes wählen.", 422)
        return value
    if kind == "select":
        if value not in [option["value"] for option in field["options"]]:
            raise Refused(f"{label}: unbekannte Auswahl", 422)
        return value
    if kind == "text":
        return _text(value, field)
    if kind in ("list", "multi"):
        if not isinstance(value, list) or len(value) > 100 or not all(
                isinstance(v, str) and len(v) <= 100 for v in value):
            raise Refused(f"{label}: Liste kurzer Einträge erwartet", 422)
        if kind == "multi" and not set(value) <= {option["value"] for option in field["options"]}:
            raise Refused(f"{label}: unbekannte Auswahl", 422)
        return [v.strip() for v in value if v.strip()]
    if kind == "voice":
        return _voice(value, field) or None
    if kind == "blend":
        names = {option["value"] for option in field["options"]}
        if not isinstance(value, Mapping) or not set(value) <= names:
            raise Refused(f"{label}: unbekannte Stimme", 422)
        weights = {name: _number(weight, 0, 100, label) for name, weight in value.items()}
        if weights and sum(weights.values()) <= 0:
            raise Refused(f"{label}: mindestens ein Gewicht über 0 nötig", 422)
        return weights or None
    raise Refused(f"{label}: unbekannter Feldtyp", 500)


def _applies(field: Mapping[str, Any], stage: str, options: Mapping[str, Any], records: Mapping) -> bool:
    """``models``: a fixed list; ``needs`` / ``unless``: a property of the model's catalog record."""
    chosen = options.get("model") or spec.STAGES[stage].get("default_model")
    if field.get("models"):
        return chosen in field["models"]
    record = records.get(chosen) if isinstance(chosen, str) else None
    record = record or {}
    if field.get("needs"):
        return bool(record.get(field["needs"]))
    return not (field.get("unless") and record.get(field["unless"]))


def _build_entry(sent: Any, original: list) -> dict[str, Any]:
    if not isinstance(sent, Mapping):
        raise Refused("Ungültiger Ketteneintrag", 422)
    stage, index = sent.get("stage"), sent.get("source_index")
    before = original[index] if type(index) is int and 0 <= index < len(original) else None
    if before is not None and (not isinstance(before, Mapping) or before.get("stage") != stage):
        before = None
    if not isinstance(stage, str) or stage not in spec.STAGES:
        # An entry this version does not know is kept as it is, and only moves.
        if before is None:
            raise Refused("Unbekannte Stufe", 422)
        return copy.deepcopy(dict(before))
    managed = _managed_keys(stage)
    entry = {key: copy.deepcopy(value) for key, value in (before or {}).items() if key not in managed}
    enabled, opt_in = sent.get("enabled"), sent.get("cloud_opt_in", False)
    if not isinstance(enabled, bool) or not isinstance(opt_in, bool):
        raise Refused("Schalter: Ja oder Nein erwartet", 422)
    entry = {"stage": stage, "enabled": enabled, **entry}
    if routing.is_remote(plugin.STAGES[stage]):
        entry["cloud_opt_in"] = opt_in
    if sent.get("timeout") not in (None, ""):
        entry["timeout"] = _number(sent["timeout"], 1, routing.MAX_TIMEOUT, "Zeitlimit")
    options = sent.get("options") or {}
    fields = spec.STAGES[stage]["fields"]
    if not isinstance(options, Mapping) or not set(options) <= {f["key"] for f in fields}:
        raise Refused("Unbekannte Option", 422)
    records = _records(stage, entry if before is None else before)
    # What is already saved stays savable, even if the key changed and the cache no longer counts.
    known = set(records) | {(before or {}).get("model")}
    for field in fields:
        if field["key"] in options and _applies(field, stage, options, records):
            value = _validate(field, options[field["key"]], known)
            if value is not None:
                entry[field["key"]] = value
    return entry


def _save(body: Mapping[str, Any]) -> dict[str, Any]:
    from hermes_cli import config as hermes_config

    sent_chain, sent_globals = body.get("chain"), body.get("globals")
    if not isinstance(sent_chain, list) or len(sent_chain) > 32 or not isinstance(sent_globals, Mapping):
        raise Refused("Ungültige Einstellungen", 422)
    with _save_lock:
        config = _raw_config()
        if body.get("revision") != _revision(config):
            raise Refused("Die Konfiguration wurde inzwischen geändert. Seite neu laden.", 409, code="stale")
        before = _settings_in(config)
        chain_before = before.get("chain") if isinstance(before.get("chain"), list) else []
        settings = dict(before)
        settings["chain"] = [_build_entry(entry, chain_before) for entry in sent_chain]
        hermes: dict[str, Any] = {}
        cleared: list[str] = []
        for field in spec.GLOBAL_FIELDS:
            key = field["key"]
            if key not in sent_globals:
                continue
            value = _validate(field, sent_globals[key])
            if field.get("target") == "hermes":
                if value is not None or _dig(config, spec.SECTION, NAME, key) is not None:
                    hermes[key] = value or ""
            elif value is not None:
                settings[key] = value
            elif key in settings:
                settings[key] = None  # the writer merges: null reads as unset, a removed key would stay
                cleared.append(key)
        # A new address for an enabled server needs consent again.
        new_remote = {stage for stage, _ in (_destinations(settings) - _destinations(before))
                      | (_own_servers(settings) - _own_servers(before))}
        confirmed = body.get("confirm_remote")
        if not new_remote <= set(confirmed if isinstance(confirmed, list) else []):
            raise Refused("Netzwerk-Stufen müssen bestätigt werden", 409, code="confirm_remote",
                          stages=sorted(new_remote))
        path = ("plugins", "entries", NAME, "settings")
        managed = Refused("Diese Einstellungen werden zentral verwaltet; Ändern ist hier gesperrt.", 403)
        if hermes_config.is_managed():
            raise managed
        partial: dict[str, Any] = {"plugins": {"entries": {NAME: {"settings": settings}}}}
        preserve = {path + (key,) for key in settings}
        if hermes:
            partial[spec.SECTION] = {NAME: hermes}
            preserve |= {(spec.SECTION, NAME, key) for key in hermes}
        hermes_config.save_config(partial, preserve_keys=preserve, merge_existing=True)
        # Administrator-managed keys are dropped silently by the writer: check what arrived.
        written = _settings_in(_raw_config())
        if any(written.get(key) != settings.get(key) for key in plugin._KEYS):
            raise managed
    return _state()


# -- state -----------------------------------------------------------------

def _catalog_settings(config: Mapping[str, Any]) -> dict[str, Any]:
    """Settings for showing a catalog. ``${VAR}`` references (an Edge proxy) are resolved only if the
    config has any: loading the expanded config creates a new profile's home folders."""
    settings = _settings_in(config)
    return _settings_in(_expanded_config()) if "${" in json.dumps(settings, default=str) else settings


def _entry_of(settings: Mapping[str, Any], stage: str, opted_in: bool = False) -> Mapping[str, Any]:
    return next((entry for entry in _chain_of(settings) if entry.get("stage") == stage
                 and (not opted_in or entry.get("cloud_opt_in") is True)), {})


def _catalog_view(stage: str, settings: Mapping[str, Any]) -> Any:
    try:
        return plugin.STAGES[stage].catalog(_entry_of(settings, stage))
    except Exception as error:
        logger.warning("%s: catalog of %s unreadable (%s)", NAME, stage, type(error).__name__)
        return None


def _refresh(stage: str, body: Mapping[str, Any]) -> dict[str, Any]:
    """Ask the vendor for its models and voices: only for a stage that was saved as opted in."""
    if stage not in spec.STAGES or not routing.is_remote(plugin.STAGES[stage]):
        raise Refused("Unbekannte Cloud-Stufe", 404)
    settings = _settings_in(_expanded_config())
    entry = _entry_of(settings, stage, opted_in=True)
    if _local_only(settings) or not entry:
        raise Refused("Erst „Nur lokal“ ausschalten, diese Stufe freigeben und speichern.",
                      409, code="needs_opt_in")
    error = ""
    try:
        plugin.STAGES[stage].refresh_catalog(entry, force=body.get("refresh") is True)
    except routing.StageError as failed:
        error = failed.status
    return {"error": error}


def _stage_info(settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for name, info in spec.STAGES.items():
        remote = routing.is_remote(plugin.STAGES[name])
        try:
            missing = spec.missing(name)
        except Exception as error:
            logger.warning("%s: prerequisite check of %s failed (%s)", NAME, name, type(error).__name__)
            missing = ["Prüfung fehlgeschlagen"]
        out.append({"name": name, "remote": remote, "missing": missing, **info,
                    "catalog": _catalog_view(name, settings) if remote else None})
    return out


def _catalog(store) -> list[dict[str, Any]]:
    state = store.state()
    out = []
    for model_id, meta in store.catalog.items():
        report = state["tested"].get(model_id, {})
        slot = state["slots"].get(meta["slot"], {})
        installed = store.installed(model_id)
        current = installed and report.get("revision") == meta["revision"]
        out.append({
            "id": model_id, "family": meta["family"], "variant": meta["variant"], "slot": meta["slot"],
            "languages": meta["languages"], "license": meta["license"], "license_url": meta["license_url"],
            "note": meta.get("note", ""), "size": sum(item["size"] for item in meta["files"]),
            "installed": installed, "tested": bool(current), "active": slot.get("active") == model_id,
            "previous": slot.get("previous") == model_id,
            "ram_bytes": report.get("peak_rss_bytes") if current else None,
            "seconds_load": report.get("seconds_load") if current else None,
            "seconds_total": report.get("seconds_total") if current else None,
        })
    return out


def _secrets() -> list[dict[str, Any]]:
    return [{**key, "set": bool(cloud.secret(key["name"]))} for key in spec.KEYS]


def _scope() -> str:
    """Opaque id of the profile this request is bound to."""
    return hashlib.sha256(str(plugin.store().root.resolve()).encode("utf-8")).hexdigest()[:16]


def _profile_name(home: Path) -> str:
    return home.name if home.parent.name == "profiles" else "default"


def _state() -> dict[str, Any]:
    config = _raw_config()
    store = plugin.store()
    settings = _settings_in(config)
    return {
        "scope": _scope(), "plugin": NAME, "title": spec.TITLE, "intro": spec.INTRO, "test_note": spec.TEST_NOTE,
        "profile": _profile_name(store.root.parent),
        "provider": {"key": f"{spec.SECTION}.provider", "value": _dig(config, spec.SECTION, "provider") or ""},
        "revision": _revision(config),
        "global_fields": spec.GLOBAL_FIELDS, "globals": _global_values(config),
        "chain": [_public_entry(i, entry) for i, entry in enumerate(settings.get("chain") or [])
                  if isinstance(entry, Mapping)],
        "stages": _stage_info(_catalog_settings(config)), "keys": _secrets(), "models": _catalog(store),
        "families": spec.FAMILIES, "jobs": _jobs.list(str(store.root)),
    }


# -- keys ------------------------------------------------------------------

def _key_name(name: str) -> str:
    if name not in {key["name"] for key in spec.KEYS}:
        raise Refused("Unbekannter Schlüssel", 404)
    return name


def _set_key(name: str, value: Any) -> dict[str, Any]:
    from hermes_cli.config import get_env_value, save_env_value

    name = _key_name(name)
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 4096 or not value.strip().isprintable():
        raise Refused("Der Wert ist leer, zu lang oder enthält Steuerzeichen", 422)
    try:
        save_env_value(name, value.strip())
    except Exception as error:  # the message may quote the value
        logger.warning("%s: writing %s failed (%s)", NAME, name, type(error).__name__)
        raise Refused("Der Schlüssel konnte nicht gespeichert werden", 500) from None
    if get_env_value(name) != value.strip():  # managed installs drop the write silently
        raise Refused("Hermes hat das Speichern abgelehnt (verwaltete Installation?)", 403)
    return {"name": name, "set": True}


def _delete_key(name: str) -> dict[str, Any]:
    from hermes_cli.config import remove_env_value

    name = _key_name(name)
    try:
        remove_env_value(name, only_if_stored=True)
    except Exception as error:
        logger.warning("%s: removing %s failed (%s)", NAME, name, type(error).__name__)
        raise Refused("Der Schlüssel konnte nicht entfernt werden", 500) from None
    # A value that only the shell exports stays; say so instead of claiming it is gone.
    return {"name": name, "set": bool(cloud.secret(name))}


# -- model jobs ------------------------------------------------------------

class Jobs:
    """Downloads and model checks in background threads, one at a time per profile's model store.
    Kept in memory: a dashboard restart forgets them; verified files stay."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, list[dict]] = {}

    def _public(self, job: dict) -> dict:
        return {key: value for key, value in job.items() if key not in ("cancel", "thread")}

    def list(self, root: str) -> list[dict]:
        with self._lock:
            return [self._public(job) for job in self._jobs.get(root, [])]

    def start(self, root: str, kind: str, target: str, work: Callable[[dict, threading.Event], None],
              total: int = 0) -> dict:
        with self._lock:
            jobs = self._jobs.setdefault(root, [])
            if any(job["state"] == "running" for job in jobs):
                raise Refused("Es läuft bereits eine Modellaktion in diesem Profil", 409)
            job = {"id": uuid.uuid4().hex[:12], "kind": kind, "target": target, "state": "running",
                   "done_bytes": 0, "total_bytes": total, "error": "", "cancel": threading.Event()}
            jobs[:] = [old for old in jobs if old["target"] != target][-9:] + [job]

        def run() -> None:
            try:
                work(job, job["cancel"])
                job["state"] = "done"
            except models.Cancelled:
                job["state"] = "cancelled"
            except models.ModelError as error:  # fixed texts and catalog names only
                job["state"], job["error"] = "failed", str(error)
            except Exception as error:
                logger.warning("%s: %s of %s failed (%s)", NAME, kind, target, type(error).__name__)
                job["state"], job["error"] = "failed", type(error).__name__

        job["thread"] = threading.Thread(target=run, daemon=True)
        job["thread"].start()
        return self._public(job)

    def cancel(self, root: str, job_id: str) -> dict:
        with self._lock:
            for job in self._jobs.get(root, []):
                if job["id"] == job_id:
                    job["cancel"].set()
                    return self._public(job)
        raise Refused("Unbekannte Aktion", 404)

    def wait(self, root: str) -> None:
        for job in list(self._jobs.get(root, [])):
            job["thread"].join(30)


_jobs = Jobs()


def _require_engine(family: str) -> None:
    missing = plugin.engines.missing(family)
    if missing:
        raise Refused(f"Voraussetzung fehlt: Python-Paket {', '.join(missing)}", 409)


def _smoke(cancel: threading.Event) -> Callable:
    return lambda model_id, folder, meta: models.run_worker(model_id, folder, meta, cancel=cancel)


def _model_action(action: str, body: Mapping[str, Any]) -> dict[str, Any]:
    store = plugin.store()  # resolved now: the job keeps this profile's directory
    root = str(store.root)
    if action == "rollback":
        slot = body.get("slot")
        previous = store.state()["slots"].get(slot, {}).get("previous") if isinstance(slot, str) else None
        if previous not in store.catalog:
            raise Refused("Kein vorheriges Modell vorhanden", 409)
        _require_engine(store.meta(previous)["family"])
        return _jobs.start(root, "rollback", previous,
                           lambda job, cancel: store.rollback(slot, _smoke(cancel)))
    model_id = body.get("model")
    if not isinstance(model_id, str) or model_id not in store.catalog:
        raise Refused("Unbekanntes Modell", 404)
    meta = store.meta(model_id)
    if action == "activate":
        _require_engine(meta["family"])
        return _jobs.start(root, "activate", model_id,
                           lambda job, cancel: store.activate(model_id, _smoke(cancel)))
    if action != "download":
        raise Refused("Unbekannte Aktion", 404)
    if body.get("accept_license") is not True:
        raise Refused("Die Lizenz muss zuerst bestätigt werden", 409, code="license")
    sizes = {item["path"]: item["size"] for item in meta["files"]}
    names = list(sizes)

    def download(job: dict, cancel: threading.Event) -> None:
        def progress(name: str, done: int, _total: int) -> None:
            job["done_bytes"] = sum(sizes[n] for n in names[: names.index(name)]) + done

        store.download(model_id, accept_license=True, progress=progress, cancel=cancel)
        job["done_bytes"] = job["total_bytes"]

    return _jobs.start(root, "download", model_id, download, total=sum(sizes.values()))


# -- tests -----------------------------------------------------------------

_test_lock = threading.Lock()


def _test(body: Mapping[str, Any]) -> dict[str, Any]:
    """Run one stage or the chain on synthetic input, with the saved settings."""
    config = _expanded_config()
    if body.get("revision") != _revision(_raw_config()):
        raise Refused("Die Konfiguration wurde inzwischen geändert. Seite neu laden.", 409, code="stale")
    language = body.get("language")
    if language not in ("", "de", "en"):
        raise Refused("Sprache muss automatisch, de oder en sein", 422)
    settings = _settings_in(config)
    chain = _chain_of(settings)
    target = body.get("target")
    if target != "chain":
        if type(target) is not int or not 0 <= target < len(chain):
            raise Refused("Diese Stufe ist nicht gespeichert", 422)
        # A single stage may be tried before it is switched on; local-only and opt-in still apply.
        chain = [dict(chain[target], enabled=True)]
    snapshot = dict(settings, chain=[dict(entry) for entry in chain], chain_timeout=min(
        routing._seconds(settings.get("chain_timeout"), routing.DEFAULT_CHAIN_TIMEOUT), TEST_TIMEOUT))
    remote = _live_remote(snapshot)
    confirmed = body.get("confirm_remote")
    if not remote <= set(confirmed if isinstance(confirmed, list) else []):
        raise Refused("Dieser Test sendet Daten an Anbieter und muss bestätigt werden", 409,
                      code="confirm_remote", stages=sorted(remote))
    if not _test_lock.acquire(blocking=False):
        raise Refused("Es läuft bereits ein Test", 409)
    try:
        return spec.run_test(snapshot, language)
    except Refused:
        raise
    except Exception as error:
        logger.warning("%s: test failed (%s)", NAME, type(error).__name__)
        raise Refused(f"Test fehlgeschlagen ({type(error).__name__})", 500) from None
    finally:
        _test_lock.release()


# -- routes ----------------------------------------------------------------

async def _body(request: Request) -> Mapping[str, Any]:
    """Parsed by hand: FastAPI's validation errors would echo the input, and it may hold a key."""
    raw = bytearray()
    async for block in request.stream():
        raw += block
        if len(raw) > MAX_BODY:
            raise Refused("Anfrage zu groß", 413)
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise Refused("JSON erwartet", 415)
    try:
        value = json.loads(bytes(raw))
    except (ValueError, RecursionError):
        raise Refused("Ungültiges JSON", 400) from None
    if not isinstance(value, dict):
        raise Refused("JSON-Objekt erwartet", 400)
    return value


async def _answer(work: Callable[[], Any], request: Request | None = None) -> Any:
    def bound() -> Any:
        # A page that shows one profile must never read or change another. Older pages send nothing.
        expected = request.query_params.get("scope") if request else None
        if expected and expected != _scope():
            raise Refused("Das Profil hat gewechselt; an diesem Profil wurde nichts geändert.", 409, code="profile")
        return work()

    try:
        return JSONResponse(await run_in_threadpool(bound), headers={"Cache-Control": "no-store"})
    except Refused as refused:
        return JSONResponse(refused.body, status_code=refused.status)
    except models.ModelError as error:
        return JSONResponse({"error": str(error)}, status_code=409)
    except Exception as error:  # messages may hold config content or keys: keep the type only
        logger.warning("%s dashboard request failed (%s)", NAME, type(error).__name__)
        return JSONResponse({"error": f"Interner Fehler ({type(error).__name__})"}, status_code=500)


async def _with_body(request: Request, work: Callable[[Mapping[str, Any]], Any]) -> Any:
    try:
        body = await _body(request)
    except Refused as refused:
        return JSONResponse(refused.body, status_code=refused.status)
    return await _answer(lambda: work(body), request)


@router.get("/state")
async def get_state():
    return await _answer(_state)


@router.get("/jobs")
async def get_jobs(request: Request):
    return await _answer(lambda: {"jobs": _jobs.list(str(plugin.store().root))}, request)


@router.put("/settings")
async def put_settings(request: Request):
    return await _with_body(request, _save)


@router.put("/keys/{name}")
async def put_key(name: str, request: Request):
    return await _with_body(request, lambda body: _set_key(name, body.get("value")))


@router.delete("/keys/{name}")
async def delete_key(name: str, request: Request):
    return await _answer(lambda: _delete_key(name), request)


@router.post("/catalog/{stage}")
async def post_catalog(stage: str, request: Request):
    return await _with_body(request, lambda body: _refresh(stage, body))


@router.post("/models/{action}")
async def post_model(action: str, request: Request):
    return await _with_body(request, lambda body: _model_action(action, body))


@router.post("/jobs/{job_id}/cancel")
async def post_cancel(job_id: str, request: Request):
    return await _answer(lambda: _jobs.cancel(str(plugin.store().root), job_id), request)


@router.post("/test")
async def post_test(request: Request):
    return await _with_body(request, _test)
