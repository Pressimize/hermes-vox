"""``hermes <plugin> list|download|verify|activate|rollback|bench``, per profile."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Callable, Optional

from .models import ModelError, Store, run_worker


def setup(parser: argparse.ArgumentParser) -> None:
    commands = parser.add_subparsers(dest="model_command", required=True)
    commands.add_parser("list", help="catalog, installed and active models")
    download = commands.add_parser("download", help="fetch a model's pinned files")
    download.add_argument("model", help="family/variant")
    download.add_argument("--accept-license", action="store_true", help="accept the model's license")
    download.add_argument("--retries", type=int, default=3)
    for name, text in (("verify", "check installed files"), ("activate", "smoke-test offline, then switch")):
        commands.add_parser(name, help=text).add_argument("model", help="family/variant")
    commands.add_parser("rollback", help="return to the previous model").add_argument("slot")
    bench = commands.add_parser("bench", help="measure latency and memory offline, without switching")
    bench.add_argument("model", help="family/variant")
    bench.add_argument("--language", choices=("de", "en"), default="de")
    bench.add_argument("--input", help="audio file (speech recognition) or text (speech synthesis)")
    bench.add_argument("--reference", help="expected transcript, adds a word error rate")


def _human(size: int) -> str:
    return f"{size / 1024 / 1024:.0f} MiB"


def _progress() -> Callable[[str, int, int], None]:
    shown: dict[str, int] = {}

    def show(name: str, done: int, total: int) -> None:
        step = done * 10 // max(total, 1)
        if shown.get(name) != step:
            shown[name] = step
            print(f"  {name}: {step * 10}% of {_human(total)}", file=sys.stderr)

    return show


def listing(store: Store, missing: Callable[[str], list]) -> str:
    state = store.state()
    active = {slot["active"] for slot in state["slots"].values()}
    lines, family = [], None
    for model_id, meta in sorted(store.catalog.items(), key=lambda item: (item[1]["family"], item[0])):
        if meta["family"] != family:
            family = meta["family"]
            absent = missing(family)
            lines.append(family + (f"  (missing: {', '.join(absent)})" if absent else ""))
        status = "not installed"
        if store.installed(model_id):
            status = "active" if model_id in active else "tested" if store.usable(model_id) else "installed, untested"
        report = state["tested"].get(model_id, {})
        ram, seconds = report.get("peak_rss_bytes"), report.get("seconds_total")
        size = sum(spec["size"] for spec in meta["files"])
        lines.append(
            f"  {meta['variant']:<28} {'/'.join(meta['languages']):<6} {_human(size):>9}  {meta['license']}"
            f"\n      {status}; RAM {_human(ram) if ram else 'not measured'};"
            f" check {f'{seconds} s' if seconds else 'not measured'}")
    return "\n".join(lines)


def run(args: argparse.Namespace, store: Store, missing: Callable[[str], list],
        smoke: Optional[Callable] = None) -> int:
    smoke = smoke or (lambda model_id, folder, meta: run_worker(model_id, folder, meta))
    try:
        command = args.model_command
        if command == "list":
            print(listing(store, missing))
        elif command == "download":
            meta = store.meta(args.model)
            if not args.accept_license:
                print(f"{args.model} is licensed {meta['license']}: {meta['license_url']}\n{meta.get('note', '')}\n"
                      "Read it, then repeat with --accept-license.")
                return 2
            print(store.download(args.model, accept_license=True, progress=_progress(), retries=args.retries))
        elif command == "verify":
            ok = store.verify(args.model)
            print("ok" if ok else "not installed or damaged")
            return 0 if ok else 1
        elif command == "activate":
            print(json.dumps(store.activate(args.model, smoke), indent=1))
        elif command == "rollback":
            print(f"active again: {store.rollback(args.slot, smoke)}")
        elif command == "bench":
            meta = store.meta(args.model)
            if not store.verify(args.model):
                raise ModelError("not installed or damaged")
            options = {"bench": True, "language": args.language, "input": args.input, "reference": args.reference}
            print(json.dumps(run_worker(args.model, store.path(args.model), meta, args=options), indent=1))
    except (ModelError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("cancelled", file=sys.stderr)
        return 130
    return 0
