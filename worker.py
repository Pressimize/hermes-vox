"""Child process of ``models.run_worker``: ``worker.py JOB REPORT``. Network access is refused."""

import importlib
import json
import socket
import sys
import time
import types


def _offline(*_args, **_kwargs):
    raise OSError("network access is disabled during the model check")


def peak_rss():
    """Peak memory of this process in bytes, or None where it cannot be read."""
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024
    except ImportError:
        try:
            import psutil
            return psutil.Process().memory_info().peak_wset
        except (ImportError, AttributeError):
            return None


def main(job_path, report_path):
    with open(job_path, encoding="utf-8") as source:
        job = json.load(source)
    sys.path[:] = job["sys_path"]
    socket.socket.connect = socket.socket.connect_ex = socket.getaddrinfo = _offline
    # Import the plugin's modules without running its __init__, which needs Hermes.
    package = types.ModuleType("_model_check")
    package.__path__ = [job["plugin_dir"]]
    sys.modules["_model_check"] = package
    started = time.monotonic()
    try:
        engines = importlib.import_module("_model_check.engines")
        report = engines.check(job["meta"], job["model_dir"], job["args"])
        report.update(seconds_total=round(time.monotonic() - started, 3), peak_rss_bytes=peak_rss())
    except BaseException as error:  # reported to the parent, which keeps the previous model
        report = {"error": f"{type(error).__name__}: {error}"[:500]}
    with open(report_path, "w", encoding="utf-8") as out:
        json.dump(report, out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
