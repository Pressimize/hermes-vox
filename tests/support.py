"""Load the plugin as a package; stub the Hermes base class when Hermes is not importable."""

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    import agent.tts_provider  # noqa: F401
except ImportError:
    stub = types.ModuleType("agent.tts_provider")
    stub.TTSProvider = type("TTSProvider", (), {})
    sys.modules.setdefault("agent", types.ModuleType("agent"))
    sys.modules["agent.tts_provider"] = stub

if "vox" not in sys.modules:
    spec = importlib.util.spec_from_file_location(
        "vox", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["vox"] = module
    spec.loader.exec_module(module)

import importlib  # noqa: E402

plugin = sys.modules["vox"]
models = importlib.import_module("vox.models")
