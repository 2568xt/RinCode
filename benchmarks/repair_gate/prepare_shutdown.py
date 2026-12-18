"""Create a portable, offline shutdown comparison from the original Feishu snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tempfile
from pathlib import Path

from rincode.maintenance.patches import build_patch, import_patch
from rincode.maintenance.review_inputs import load_inputs
from scripts import prepare_review_cases as cases


def prepare(destination: Path):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("Choose a new output directory")
    data = json.loads((cases.FIXTURES / "feishu_incomplete.json").read_bytes())
    folder = Path(__file__).parent
    source = cases.FEISHU.source
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        original = tmp / "original"
        meta = cases.prepare(original, case_id="feishu")["cases"][0]
        current = original / "feishu"
        inputs = load_inputs(current / "task.json")
        model_patch = tmp / "archived.patch"
        model_patch.write_bytes(data["diff"].encode())
        overlay, checksum = import_patch(inputs, model_patch)
        model = build_patch(inputs, inputs.candidate(overlay))
        if (
            inputs.base_sha256 != data["base_sha256"]
            or checksum != data["patch_sha256"]
            or model["candidate_sha256"] != data["candidate_sha256"]
        ):
            raise ValueError("Historical Feishu snapshots have changed")
        working = inputs.read_overlay(current / "reference")
        reference = build_patch(inputs, inputs.candidate(working))
        out = tmp / "prepared"
        module = out / "project" / source
        module.parent.mkdir(parents=True)
        module.write_bytes(inputs.files[source])
        shutil.copyfile(folder / "shutdown_probe.py", out / "project/probe.py")
        shutil.copyfile(folder / "replay_shutdown.py", out / "replay.py")
        shutil.copyfile(model_patch, out / "archived.patch")
        (out / "working.patch").write_bytes(reference["diff"].encode())
        for name in ("exception", "cleanup"):
            spec = dict(
                workspace="project",
                files=[source, "probe.py"],
                allowed_paths=[source],
                protected_paths=["probe.py"],
                command=["@python", "-I", "-B", "probe.py", name],
                failure_marker="shutdown check failed",
                success_marker="shutdown check passed",
                verification_runs=3,
                timeout_seconds=20,
            )
            (out / f"{name}.json").write_text(json.dumps(spec, indent=2) + "\n")
        context = dict(
            model=data["model"],
            base_commit=meta["base_commit"],
            module=source,
            source_sha256={
                "base": meta["base_sha256"],
                "archived": hashlib.sha256(overlay[source].encode()).hexdigest(),
                "working": meta["reference_sha256"],
            },
            patch_sha256={"archived": checksum, "working": reference["patch_sha256"]},
            note="Controlled shutdown with a real asyncio loop, a stub message, no Feishu client or model calls.",
            files={
                str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(out.rglob("*"))
                if p.is_file()
            },
        )
        (out / "context.json").write_text(json.dumps(context, indent=2) + "\n")
        shutil.copytree(out, destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination)
