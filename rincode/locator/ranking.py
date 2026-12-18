"""Local Python file ranking shared by the Agent, CLI and offline evaluator.

No embedding service, import of the target project, or access to the benchmark
labels.  Scores order the results for one query and are not probabilities.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

MAX_BYTES = 1024 * 1024
MAX_QUERY = 32_768
MAX_TERMS = 256
_SKIP = {"__pycache__", "node_modules", "build", "dist", "venv", "htmlcov", "site-packages"}
_TEST_DIRS = {"test", "tests", "testing", "testsuite", "testdata"}
_WORD = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*|[\u3400-\u9fff]+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_DEFINITION = re.compile(r"^[ \t]*(?:async[ \t]+)?(?:class|def)[ \t]+([A-Za-z_]\w*)", re.M)
_COMMON = frozenset(
    """
a an at as and are be been by can did do does for from has have had if in into is it its
me my no not of on or so than that the their then there these this to was were when which
will with would you your all after before should would could also how why where but about
what using use used here some just like if see in new only any one more still issue problem
self none true false import def class else try except return while pass raise str int list
python py file files lib line site packages usr local src home example examples
""".split()
)


def included(path: str) -> bool:
    """Same candidate set in a live checkout and a Git tree, including tests."""
    parts = path.split("/")
    return path.endswith(".py") and all(p and not p.startswith(".") and p not in _SKIP for p in parts)


@lru_cache(maxsize=32768)
def _parts(word: str) -> tuple[str, ...]:
    if word[0] >= "\u3400":
        return tuple(word[i : i + 2] for i in range(min(len(word) - 1, 128)))
    full = word.lower().strip("_")
    terms = [full]
    if "_" in word or not word.islower():
        terms.extend(_CAMEL.sub("_", word).lower().split("_"))
    return tuple(dict.fromkeys(t for t in terms if len(t) > 1 and t not in _COMMON and not t.isdigit()))


def tokens(text: str) -> Iterable[str]:
    for w in _WORD.findall(text):
        if 1 < len(w) <= 128:
            yield from _parts(w)


@dataclass(frozen=True, slots=True)
class Source:
    path: str
    counts: Counter[str]
    length: int
    definitions: dict[str, tuple[int, str]]
    prior: float


def index_source(path: str, raw: bytes) -> Source | None:
    """Index only plain, bounded UTF-8 Python files, never execute their code."""
    if not included(path) or len(raw) > MAX_BYTES or b"\0" in raw:
        return None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    p = PurePosixPath(path)
    counts = Counter(tokens(path))
    counts.update(tokens(text))
    definitions = {}
    line, pos = 1, 0
    for match in _DEFINITION.finditer(text):
        line += text.count("\n", pos, match.start())
        pos = match.start()
        name = match[1][:128]
        definitions.setdefault(name.lower().strip("_"), (line, name))
    prior = 1.0
    if _TEST_DIRS.intersection(p.parts) or p.name.startswith("test_") or p.name.endswith("_test.py"):
        prior = 0.35
    elif {"examples", "doc", "docs", "benchmarks", "bench"}.intersection(p.parts):
        prior = 0.55
    return Source(path, counts, sum(counts.values()), definitions, prior)


@dataclass(frozen=True, slots=True)
class Hit:
    path: str
    line: int | None
    symbol: str | None
    matched: tuple[str, ...]
    path_match: bool
    score: float


@dataclass(frozen=True, slots=True)
class Ranking:
    best: list[Hit]
    bm25: list[str]
    bm25_prior: list[str]


def _tf(freq: int, relative_length: float, b: float) -> float:
    k1 = 1.2
    return (k1 + 1) * freq / (freq + k1 * (1 - b + b * relative_length))


def _explicit_path(path: str, query: str) -> bool:
    # Dotted module names, installed-package paths and traceback suffixes.
    lower = path.lower().removeprefix("src/")
    module = lower[:-3]
    if "/" in module and module.replace("/", ".") + "." in query:
        return True
    start = query.find(lower)
    while start != -1:
        end = start + len(lower)
        if (not start or not (query[start - 1].isalnum() or query[start - 1] == "_")) and (
            end == len(query) or not (query[end].isalnum() or query[end] == "_")
        ):
            return True
        start = query.find(lower, start + 1)
    return False


def rank(sources: Sequence[Source], question: str, limit: int = 5, *, compare: bool = False) -> Ranking:
    """Rank files. Enable reference rankers only when running an offline comparison."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
        raise ValueError("limit must be 1–20")
    if not question.strip() or len(question) > MAX_QUERY:
        raise ValueError(f"query must contain 1–{MAX_QUERY} characters")
    if not sources:
        return Ranking([], [], [])
    title = set(tokens(question.strip().splitlines()[0][:300]))
    raw = question.lower().replace("\\", "/")
    counts = Counter(tokens(question))
    if not counts and ".py" not in raw:
        return Ranking([], [], [])
    # Capping unique terms also bounds the cost of enormous pasted logs.
    query = dict(counts.most_common(MAX_TERMS))
    df: Counter[str] = Counter()
    for doc in sources:
        df.update(query.keys() & doc.counts.keys())
    n = len(sources)
    mean = max(1.0, sum(doc.length for doc in sources) / n)
    idf = {t: math.log(1 + (n - v + 0.5) / (v + 0.5)) for t, v in df.items()}
    # Give the issue title and repeated identifiers more weight than boilerplate.
    weight = {t: idf[t] * (1.5 if t in title else 1.0) * (1 + 0.3 * math.log(min(query[t], 5))) for t in df}
    scores: list[Hit] = []
    reference: list[tuple[float, float, str]] = []
    for doc in sources:
        terms = sorted(weight.keys() & doc.counts.keys())
        explicit = _explicit_path(doc.path, raw)
        if not terms and not explicit:
            continue
        relative = doc.length / mean
        if compare and terms:
            base = sum(idf[t] * _tf(doc.counts[t], relative, 0.75) for t in terms)
            reference.append((base, base * doc.prior, doc.path))
        # Reduce BM25's length penalty for large implementation modules. A method
        # definition is a stronger clue than many invocations in unrelated files.
        stem = doc.path.rsplit("/", 1)[-1][:-3].lower().strip("_")
        match = None
        total = 0.0
        evidence = []
        for t in terms:
            value = _tf(doc.counts[t], relative, 0.3)
            if t in doc.definitions:
                value += 3.0
                if match is None or weight[t] > weight[match]:
                    match = t
            if t == stem:
                value += 2.0
            contribution = weight[t] * value
            total += contribution
            evidence.append((contribution, t))
        if explicit:
            total += 6.0 * math.log1p(n)
        line, name = doc.definitions[match] if match is not None else (None, None)
        best = tuple(t for _, t in sorted(evidence, reverse=True)[:4])
        scores.append(Hit(doc.path, line, name, best, explicit, total * doc.prior))
    scores.sort(key=lambda item: (-item.score, item.path))
    return Ranking(
        scores[:limit],
        [p for _, _, p in sorted(reference, key=lambda r: (-r[0], r[2]))[:limit]],
        [p for _, _, p in sorted(reference, key=lambda r: (-r[1], r[2]))[:limit]],
    )
