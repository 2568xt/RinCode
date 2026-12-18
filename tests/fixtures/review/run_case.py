"""Trusted local runner copied into each projected task. No model or service required."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path


def _projected_module(source: Path):
    name = ".".join(source.with_suffix("").parts)
    parent, _, leaf = name.rpartition(".")
    package = importlib.import_module(parent)
    target = source.resolve(strict=True)
    spec = importlib.util.spec_from_file_location(name, target)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    setattr(package, leaf, module)
    spec.loader.exec_module(module)
    if Path(module.__file__).resolve() != target or importlib.import_module(name) is not module:
        raise RuntimeError("Projected module did not load")
    return module


class Outcomes:
    """Do not accept missing tests, skips, setup failures or arbitrary exception counts."""

    def __init__(self):
        self.ran = set()
        self.failures = Counter()
        self.invalid = False

    def pytest_runtest_makereport(self, item, call):
        if call.when != "call":
            if call.excinfo:
                self.invalid = True
            return
        self.ran.add(item.nodeid)
        if call.excinfo:
            name = item.name.split("[", 1)[0]
            expected = AttributeError if name == "test_invalid_envelope_is_a_cache_miss" else AssertionError
            if call.excinfo.type is not expected:
                self.invalid = True
            self.failures[name] += 1

    def pytest_runtest_logreport(self, report):
        if report.skipped or hasattr(report, "wasxfail"):
            self.invalid = True


def main() -> int:
    os.environ.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", LITELLM_LOCAL_MODEL_COST_MAP="True")
    os.chdir(Path(__file__).resolve().parent)
    spec = json.loads(Path("contract.json").read_text(encoding="utf-8"))
    if rg := spec["rg"]:
        os.environ["PATH"] = str(Path(rg).parent) + os.pathsep + os.defpath
        if shutil.which("rg") != rg:
            return 2
        probe = subprocess.run([rg, "--version"], capture_output=True, timeout=5)
        if probe.returncode or not probe.stdout.startswith(b"ripgrep "):
            return 2

    import pytest

    source = Path(spec["source"])
    module = _projected_module(source)
    results = Outcomes()
    code = pytest.main(
        [
            "--noconftest",
            "--rootdir=.",
            "--import-mode=importlib",
            "--asyncio-mode=auto",
            "-p",
            "pytest_asyncio.plugin",
            "-p",
            "no:cacheprovider",
            "-q",
            "--tb=short",
            spec["selector"],
        ],
        plugins=[results],
    )
    name, count = spec["id"], spec["test_count"]
    if (
        results.invalid
        or len(results.ran) != count
        or Path(module.__file__).resolve() != source.resolve()
        or sys.modules.get(module.__name__) is not module
    ):
        return 2
    if code == pytest.ExitCode.OK and not results.failures:
        print(f"VERIFIED {name} {count}/{count}")
        return 0
    if code == pytest.ExitCode.TESTS_FAILED and results.failures == spec["expected_failures"]:
        print(f"REPRODUCED {name} {sum(results.failures.values())}/{count}")
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
