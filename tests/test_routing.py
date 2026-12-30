import contextvars
import threading
import time
import unittest

import support  # noqa: F401
from vox.routing import Router, Silence, interrupted


class Fake:
    def __init__(self, result="ok", remote=False, available=True, delay=0.0):
        self.result, self.remote, self.available, self.delay = result, remote, available, delay
        self.probes, self.calls, self.cancel = 0, 0, None

    def is_available(self):
        self.probes += 1
        return self.available

    def run(self, cancel):
        self.calls += 1
        self.cancel = cancel
        if self.delay:
            cancel.wait(self.delay)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def call(stage, entry, timeout, cancel):
    return stage.run(cancel)


def chain(*names, **extra):
    return {"chain": [{"stage": n, "enabled": True, "timeout": 1, **extra} for n in names]}


def statuses(outcome):
    return [a["status"] for a in outcome.attempts]


class RoutingTest(unittest.TestCase):
    def test_success_stops_the_chain(self):
        first, second = Fake("one"), Fake("two")
        out = Router({"a": first, "b": second}).run(chain("a", "b"), call)
        self.assertEqual((out.status, out.value, second.calls), ("ok", "one", 0))

    def test_disabled_unknown_and_malformed_entries_are_skipped(self):
        off, on = Fake(), Fake("on")
        settings = {"chain": [{"stage": "off"}, {"stage": "off", "enabled": "yes"}, "junk",
                              {"stage": "sk-secret", "enabled": True}, {"stage": "on", "enabled": True}]}
        out = Router({"off": off, "on": on}).run(settings, call)
        self.assertEqual(statuses(out), ["disabled", "disabled", "invalid_config", "unknown", "ok"])
        self.assertEqual((off.probes, off.calls), (0, 0))
        self.assertNotIn("sk-secret", str(out.attempts))

    def test_unavailable_and_error_fall_back_without_leaking(self):
        stages = {"a": Fake(available=False), "b": Fake(RuntimeError("key=sk-secret")), "c": Fake("c")}
        out = Router(stages).run(chain("a", "b", "c"), call)
        self.assertEqual(statuses(out), ["unavailable", "error", "ok"])
        self.assertNotIn("sk-secret", out.summary() + str(out.attempts))

    def test_timeout_falls_back_signals_and_blocks_the_hung_stage(self):
        release = threading.Event()

        class Hung(Fake):
            def run(self, cancel):
                self.calls += 1
                self.cancel = cancel
                release.wait(5)

        hung, good = Hung(), Fake("good")
        router = Router({"hung": hung, "good": good})
        settings = chain("hung", "good", timeout=0.05)
        out = router.run(settings, call)
        self.assertEqual(statuses(out), ["timeout", "ok"])
        self.assertTrue(hung.cancel.is_set())
        self.assertGreaterEqual(out.attempts[0]["latency_ms"], 40)
        self.assertEqual(statuses(router.run(settings, call)), ["busy", "ok"])
        self.assertEqual(hung.calls, 1)
        release.set()

    def test_chain_timeout_bounds_the_whole_run(self):
        stages = {"a": Fake(delay=5), "b": Fake(delay=5), "c": Fake()}
        settings = {**chain("a", "b", "c", timeout=5), "chain_timeout": 0.1}
        started = time.monotonic()
        out = Router(stages).run(settings, call)
        self.assertEqual(out.status, "timeout")
        self.assertEqual(stages["c"].calls, 0)
        self.assertLess(time.monotonic() - started, 2)

    def test_hanging_availability_probe_is_bounded(self):
        class Slow(Fake):
            def is_available(self):
                time.sleep(0.5)
                return True

        out = Router({"a": Slow(), "b": Fake()}).run(chain("a", "b", timeout=0.05), call)
        self.assertEqual(statuses(out), ["timeout", "ok"])

    def test_cancellation_before_and_during_a_call(self):
        first, second = Fake(delay=5), Fake()
        router = Router({"a": first, "b": second})
        out = router.run(chain("a", "b"), call, cancelled=lambda: True)
        self.assertEqual((out.status, first.probes), ("cancelled", 0))
        out = router.run(chain("a", "b"), call, cancelled=lambda: first.calls > 0)
        self.assertEqual((out.status, second.calls), ("cancelled", 0))
        self.assertTrue(first.cancel.is_set())

    def test_local_only_never_touches_remote_stages(self):
        remote, unmarked, local = Fake(remote=True), Fake(remote=None), Fake(RuntimeError())
        router = Router({"cloud": remote, "unmarked": unmarked, "local": local})
        settings = chain("cloud", "local", "unmarked", cloud_opt_in=True)
        out = router.run(settings, call)
        self.assertEqual(statuses(out), ["blocked_local_only", "error", "blocked_local_only"])
        self.assertTrue(router.available(settings))
        self.assertFalse(router.available(chain("cloud", cloud_opt_in=True)))
        self.assertEqual((remote.probes, remote.calls, unmarked.probes), (0, 0, 0))

    def test_cloud_needs_local_only_off_and_opt_in(self):
        remote = Fake("cloud", remote=True)
        router = Router({"cloud": remote})
        out = router.run({**chain("cloud"), "local_only": False}, call)
        self.assertEqual(statuses(out), ["needs_opt_in"])
        out = router.run({**chain("cloud", cloud_opt_in=True), "local_only": False}, call)
        self.assertEqual(out.value, "cloud")

    def test_silence_is_terminal(self):
        second = Fake()
        out = Router({"a": Fake(Silence()), "b": second}).run(chain("a", "b"), call)
        self.assertEqual((out.status, second.calls), ("silence", 0))

    def test_worker_keeps_the_profile_context(self):
        profile = contextvars.ContextVar("profile", default="launch")
        profile.set("second")
        out = Router({"a": Fake()}).run(chain("a"), lambda *a: profile.get())
        self.assertEqual(out.value, "second")

    def test_hermes_stop_cancels_the_call(self):
        try:
            from tools.context import set_interrupt
        except ImportError:
            self.skipTest("Hermes is not importable")
        caller = threading.get_ident()
        self.addCleanup(set_interrupt, False, caller)
        stage = Fake(delay=5)
        threading.Timer(0.05, set_interrupt, (True, caller)).start()
        out = Router({"a": stage}).run(chain("a", timeout=2), call, cancelled=interrupted)
        self.assertEqual(out.status, "cancelled")
        self.assertTrue(stage.cancel.is_set())


if __name__ == "__main__":
    unittest.main()
