"""Store, download, switching and worker. Identical in hermes-verba and hermes-vox. Offline."""

import argparse
import contextlib
import hashlib
import io
import os
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from support import models, plugin

cli = plugin.cli
DATA = {"a.bin": b"a" * 3000, "cfg.json": b'{"x": 1}'}


def spec(name, data, git=False):
    digest = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() if git else hashlib.sha256(data).hexdigest()
    return {"path": name, "size": len(data), "git" if git else "sha256": digest}


def entry(variant, files=None, **extra):
    return {"family": "fake", "variant": variant, "slot": "fake", "languages": ["de", "en"], "license": "MIT",
            "license_url": "https://example.invalid/license", "revision": "r1",
            "base": f"https://example.invalid/{variant}/",
            "files": files or [spec("a.bin", DATA["a.bin"]), spec("cfg.json", DATA["cfg.json"], git=True)], **extra}


class Server:
    """``opener`` replacement: ``fail`` maps a file name to the responses to give first."""

    def __init__(self, data=DATA, fail=None):
        self.data, self.fail, self.requests = data, fail or {}, []

    def __call__(self, url, timeout):
        name = url.rsplit("/", 1)[1]
        self.requests.append(name)
        if self.fail.get(name):
            failure = self.fail[name].pop(0)
            if isinstance(failure, BaseException):
                raise failure
            return io.BytesIO(failure)
        return io.BytesIO(self.data[name])


class Base(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.store = models.Store(self.work / "store", {"fake/one": entry("one"), "fake/two": entry("two")})

    def install(self, *ids):
        for model_id in ids or ("fake/one",):
            self.store.download(model_id, accept_license=True, opener=Server())

    def no_partials(self):
        self.assertEqual(list(self.store.root.rglob("*.part")), [])


class DownloadTest(Base):
    def test_needs_the_license_to_be_accepted(self):
        server = Server()
        with self.assertRaisesRegex(models.ModelError, "license not accepted"):
            self.store.download("fake/one", opener=server)
        self.assertEqual(server.requests, [])

    def test_verified_install_with_progress(self):
        seen = []
        self.store.download("fake/one", accept_license=True, opener=Server(), progress=lambda *a: seen.append(a))
        self.assertTrue(self.store.verify("fake/one"))
        self.assertIn(("a.bin", 3000, 3000), seen)
        self.assertFalse(self.store.usable("fake/one"))  # installed is not yet activated

    def test_retries_network_errors_and_bad_content(self):
        server = Server(fail={"a.bin": [OSError(), b"wrong"]})
        with mock.patch.object(threading.Event, "wait", return_value=False):
            self.store.download("fake/one", accept_license=True, opener=server)
        self.assertEqual(server.requests.count("a.bin"), 3)
        self.assertTrue(self.store.verify("fake/one"))

    def test_corrupt_and_oversized_content_is_never_installed(self):
        for bad in (b"b" * 3000, b"a" * 3001):
            server = Server(fail={"a.bin": [bad]})
            with self.assertRaisesRegex(models.ModelError, "failed"):
                self.store.download("fake/one", accept_license=True, opener=server, retries=1)
            self.assertFalse(self.store.installed("fake/one"))
            self.no_partials()

    def test_cancel_keeps_verified_files_for_the_next_run(self):
        cancel = threading.Event()

        def progress(name, *_):
            if name == "cfg.json":
                cancel.set()

        with self.assertRaises(models.Cancelled):
            self.store.download("fake/one", accept_license=True, opener=Server(), progress=progress, cancel=cancel)
        self.assertFalse(self.store.installed("fake/one"))
        self.no_partials()
        server = Server()
        self.store.download("fake/one", accept_license=True, opener=server)
        self.assertEqual(server.requests, ["cfg.json"])

    def test_keyboard_interrupt_leaves_no_partial_file(self):
        class Interrupted(io.BytesIO):
            def read(self, *_):
                raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.store.download("fake/one", accept_license=True, opener=lambda *a, **k: Interrupted())
        self.no_partials()

    def test_damage_is_detected_and_repaired_by_downloading_again(self):
        self.install()
        target = self.store.path("fake/one") / "a.bin"
        target.write_bytes(b"c" * 3000)  # same size: only the checksum shows it
        self.assertTrue(self.store.installed("fake/one"))
        self.assertFalse(self.store.verify("fake/one"))
        self.install()
        self.assertTrue(self.store.verify("fake/one"))
        target.write_bytes(b"short")
        self.assertFalse(self.store.installed("fake/one"))

    def test_only_https_sources(self):
        self.store.catalog["fake/one"] = entry("one", base="http://example.invalid/")
        with self.assertRaisesRegex(models.ModelError, "https"):
            self.store.download("fake/one", accept_license=True, opener=Server())

    def test_two_writers_are_refused(self):
        with models._file_lock(self.store.root / ".staging" / "fake--one.lock"):
            with self.assertRaisesRegex(models.ModelError, "another process"):
                self.store.download("fake/one", accept_license=True, opener=Server())


class ArchiveTest(Base):
    def archive(self, names):
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:bz2") as tar:
            for name in names:
                info = tarfile.TarInfo(name)
                info.size = 2
                tar.addfile(info, io.BytesIO(b"ok"))
        return out.getvalue()

    def add(self, names, **extra):
        data = self.archive(names)
        self.store.catalog["fake/tar"] = entry("tar", [spec("m.tar.bz2", data)], archive=True, **extra)
        self.store.download("fake/tar", accept_license=True, opener=Server({"m.tar.bz2": data}))

    def test_extracts_without_the_top_folder(self):
        self.add(["top/model.onnx", "top/data/de"], required=["model.onnx"])
        folder = self.store.path("fake/tar")
        self.assertEqual((folder / "data" / "de").read_bytes(), b"ok")
        self.assertTrue(self.store.verify("fake/tar"))
        (folder / "data" / "de").write_bytes(b"no")
        self.assertFalse(self.store.verify("fake/tar"))

    def test_refuses_paths_outside_the_folder(self):
        for name in ("top/../../escape", "/abs/file", "top/c:/file"):
            with self.assertRaisesRegex(models.ModelError, "unsafe"):
                self.add([name])
            self.assertFalse(self.store.installed("fake/tar"))
        self.assertEqual(list(self.work.rglob("escape")), [])

    def test_missing_required_file(self):
        with self.assertRaisesRegex(models.ModelError, "missing model.onnx"):
            self.add(["top/other"], required=["model.onnx"])


def passing(*_):
    return {"seconds_total": 1.0, "peak_rss_bytes": 1024}


def failing(*_):
    raise models.ModelError("model check failed: boom")


class SwitchTest(Base):
    def test_switch_failure_and_rollback(self):
        self.install("fake/one", "fake/two")
        self.store.activate("fake/one", passing)
        with self.assertRaises(models.ModelError):
            self.store.activate("fake/two", failing)
        self.assertEqual(self.store.resolve("fake"), "fake/one")
        self.assertFalse(self.store.usable("fake/two"))
        self.store.activate("fake/two", passing)
        self.assertEqual(self.store.resolve("fake"), "fake/two")
        self.assertEqual(self.store.resolve("fake", "one"), "fake/one")  # tested, so it can be pinned
        with self.assertRaises(models.ModelError):
            self.store.rollback("fake", failing)
        self.assertEqual(self.store.resolve("fake"), "fake/two")
        self.assertEqual(self.store.rollback("fake", passing), "fake/one")
        self.assertEqual(self.store.resolve("fake"), "fake/one")
        self.assertTrue(self.store.installed("fake/two"))  # nothing is deleted

    def test_damaged_model_is_not_activated(self):
        self.install("fake/one", "fake/two")
        self.store.activate("fake/one", passing)
        (self.store.path("fake/two") / "a.bin").write_bytes(b"c" * 3000)
        with self.assertRaisesRegex(models.ModelError, "damaged"):
            self.store.activate("fake/two", passing)
        self.assertEqual(self.store.resolve("fake"), "fake/one")

    def test_new_pinned_revision_needs_a_new_test(self):
        self.install()
        self.store.activate("fake/one", passing)
        self.store.catalog["fake/one"] = entry("one", revision="r2")
        with self.assertRaises(models.ModelError):
            self.store.resolve("fake")

    def test_profiles_do_not_share_models(self):
        roots = []
        for name in ("alpha", "beta"):
            with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.work / name)}):
                with mock.patch.dict("sys.modules", {"hermes_constants": None}):
                    roots.append(models.profile_root("p"))
        self.assertEqual([r.parent.name for r in roots], ["alpha", "beta"])
        first, second = (models.Store(r, self.store.catalog) for r in roots)
        first.download("fake/one", accept_license=True, opener=Server())
        first.activate("fake/one", passing)
        self.assertFalse(second.installed("fake/one"))
        with self.assertRaises(models.ModelError):
            second.resolve("fake")


class WorkerTest(Base):
    def run_script(self, body, **kwargs):
        worker = self.work / "worker.py"
        worker.write_text("import json, os, sys, time\n" + body, encoding="utf-8")
        return models.run_worker("fake/one", self.work, entry("one"), worker=worker, **kwargs)

    def test_report(self):
        result = self.run_script("open(sys.argv[2], 'w').write(json.dumps({'ok': os.environ['HF_HUB_OFFLINE']}))")
        self.assertEqual(result, {"ok": "1"})

    def test_crash_timeout_and_cancel(self):
        with self.assertRaisesRegex(models.ModelError, "exit code 7"):
            self.run_script("os._exit(7)")
        with self.assertRaisesRegex(models.ModelError, "timed out"):
            self.run_script("time.sleep(60)", timeout=0.5)
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        with self.assertRaises(models.Cancelled):
            self.run_script("time.sleep(60)", cancel=cancel)


class CliTest(Base):
    def cli(self, *argv, smoke=passing):
        parser = argparse.ArgumentParser()
        cli.setup(parser)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.run(parser.parse_args(argv), self.store, lambda family: [], smoke)
        return code, out.getvalue()

    def test_list_activate_and_errors(self):
        code, text = self.cli("download", "fake/one")
        self.assertEqual(code, 2)
        self.assertIn("--accept-license", text)
        self.assertIn("not installed; RAM not measured", self.cli("list")[1])
        self.install()
        self.assertIn("installed, untested", self.cli("list")[1])
        self.assertEqual(self.cli("activate", "fake/one")[0], 0)
        self.assertIn("active; RAM 0 MiB; check 1.0 s", self.cli("list")[1])
        self.assertEqual(self.cli("verify", "fake/one")[0], 0)
        self.assertEqual(self.cli("activate", "fake/nope")[0], 1)
        self.assertEqual(self.cli("rollback", "fake")[0], 1)


class CatalogTest(unittest.TestCase):
    def test_every_entry_is_pinned_and_licensed(self):
        for model_id, meta in models.load_catalog().items():
            with self.subTest(model_id):
                self.assertTrue(meta["base"].startswith("https://"))
                self.assertNotIn("/main/", meta["base"])
                self.assertTrue(meta["license"] and meta["license_url"].startswith("https://"))
                self.assertTrue(meta["revision"] and set(meta["languages"]) <= {"de", "en"})
                for item in meta["files"]:
                    self.assertGreater(item["size"], 0)
                    self.assertEqual(len(item.get("sha256") or item["git"]), 64 if "sha256" in item else 40)


if __name__ == "__main__":
    unittest.main()
