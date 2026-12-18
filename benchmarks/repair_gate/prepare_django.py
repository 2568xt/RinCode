"""Build the interview fixture from a pinned, already-local Django module and test text.

Requires the query files and Git objects prepared by benchmarks.locator.prepare.
The only tested project input is Django's datastructures.py in a new, private copy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from benchmarks.locator.predict import git, index_tree, tree
from benchmarks.locator.prepare import pages
from rincode.locator.ranking import rank
from rincode.maintenance.patches import build_patch
from rincode.maintenance.review_inputs import load_inputs

CASE = "django__django-14089"
COMMIT = "d01709aae21de9cd2565b9c52f32732ea28a2d98"
MODULE = "django/utils/datastructures.py"
ORIGINAL = "f76723cd0ff0f4f85329703a3a0c0e6149e62295f9bea7e8ac7a342622f612c0"

PROBE = '''"""Check reverse iteration, using only the standard library and the selected Django module."""
from collections.abc import Iterator
from pathlib import Path
from runpy import run_path

OrderedSet = run_path(str(Path("django/utils/datastructures.py")))["OrderedSet"]


def check(values, expected):
    items = OrderedSet(values)
    try:
        result = reversed(items)
    except TypeError:
        raise SystemExit("reverse iteration unavailable") from None
    if not isinstance(result, Iterator) or list(result) != expected:
        raise SystemExit("wrong reverse iteration")


# The input and two assertions are modeled on the issue's added regression test.
check([1, 2, 3], [3, 2, 1])
'''
MORE = """# Additional acceptance cases, deliberately not attributed to the Django team.
check([3, 1, 3, 2], [2, 1, 3])
check([], [])
check(["z", "a"], ["a", "z"])
"""
DONE = 'print("reverse iteration checks passed")\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("new_folder", type=Path)
    args = parser.parse_args()
    data = args.data
    repo = data / "repos" / "django__django.git"
    row = next(r for r in pages(data) if r["instance_id"] == CASE)
    if row["base_commit"] != COMMIT:
        raise RuntimeError("Unexpected commit")
    sources = index_tree(repo, tree(repo, COMMIT), {})
    result = rank(sources, row["problem_statement"], 10, compare=True)
    first = result.best[0]
    if (first.path, first.symbol, first.line) != (MODULE, "OrderedSet", 5) or MODULE in result.bm25:
        raise RuntimeError("Unexpected file ranking")
    out = args.new_folder
    out.mkdir(exist_ok=False)
    original = git(repo, "cat-file", "blob", f"{COMMIT}:{MODULE}")
    if hashlib.sha256(original).hexdigest() != ORIGINAL:
        raise RuntimeError("Unknown file")
    (out / "LICENSE-Django.txt").write_bytes(git(repo, "cat-file", "blob", f"{COMMIT}:LICENSE"))
    lines = row["patch"].splitlines()
    addition = "\n".join(x[1:] for x in lines if x.startswith("+") and not x.startswith("+++")) + "\n"
    expected = "    def __reversed__(self):\n        return reversed(self.dict)\n\n"
    if addition != expected or "reversed(OrderedSet([1, 2, 3]))" not in row["test_patch"]:
        raise ValueError("Different reference patch or test")
    base = original.decode()
    marker = "    def __contains__(self, item):"
    reference = base.replace(marker, addition + marker, 1)
    incorrect = reference.replace("return reversed(self.dict)", "return reversed(sorted(self.dict))", 1)
    project = out / "project"
    (project / MODULE).parent.mkdir(parents=True)
    (project / MODULE).write_bytes(original)
    for name, body in (("sample", PROBE + DONE), ("boundary", PROBE + MORE + DONE)):
        entry = name + ".py"
        (project / entry).write_text(body)
        manifest = {
            "workspace": "project",
            "files": [MODULE, entry],
            "allowed_paths": [MODULE],
            "protected_paths": [entry],
            "command": ["@python", "-I", "-B", entry],
            "failure_marker": "reverse iteration unavailable",
            "success_marker": "reverse iteration checks passed",
            "verification_runs": 3,
            "timeout_seconds": 5,
        }
        path = out / (name + ".json")
        path.write_text(json.dumps(manifest, indent=2) + "\n")
        inputs = load_inputs(path)
        for tag, source in (("sorting", incorrect), ("reference", reference)):
            artifact = build_patch(inputs, inputs.candidate({MODULE: source}))
            change = out / (tag + ".patch")
            if not change.exists():
                change.write_text(artifact["diff"])
            elif change.read_text() != artifact["diff"]:
                raise ValueError("Patch changed between scenarios")
    context = dict(
        case=CASE,
        commit=COMMIT,
        files=len(sources),
        bm25=result.bm25,
        locator=[x.path for x in result.best],
        definition=first.symbol,
        line=first.line,
        file_sha256=ORIGINAL,
        reference="Django code change from original diff. One module, no other Django test suites.",
        sorting="Intentionally incorrect synthetic change, not a historical model response.",
    )
    (out / "context.json").write_text(json.dumps(context, indent=2) + "\n")


if __name__ == "__main__":
    main()
