"""Vox: offline-first speech synthesis chains for Hermes Agent."""

from __future__ import annotations

import sys
from typing import Any

from . import catalogs, cli, cloud_tts, engines, sonora
from .models import Store, load_catalog, profile_root
from .provider import VoxProvider
from .stages import LocalStage


def store() -> Store:
    return Store(profile_root("vox"), load_catalog())


def catalog_folder():
    return profile_root("vox").with_name("vox-catalog")


STAGES: dict[str, Any] = {family: LocalStage(family, store) for family in engines.ENGINES}
STAGES.update({name: stage(cache=catalogs.Cache(catalog_folder))
               for name, stage in {"sonora": sonora.Sonora, **cloud_tts.STAGES}.items()})

_KEYS = ("local_only", "chain_timeout", "chain", "language")


def register(ctx) -> None:
    def settings() -> dict[str, Any]:
        # Read per call so edits apply without a restart and follow the active profile.
        found = {key: ctx.get_config(key) for key in _KEYS}
        return {key: value for key, value in found.items() if value is not None}

    ctx.register_tts_provider(VoxProvider(settings, STAGES))
    ctx.register_cli_command(
        "vox", "Manage local speech synthesis models", cli.setup,
        lambda args: sys.exit(cli.run(args, store(), engines.missing)))
