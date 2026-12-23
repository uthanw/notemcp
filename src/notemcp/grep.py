"""Fast grep over the notes corpus.

Two-phase: (1) candidate pruning via the inverted index when the pattern is a
plain keyword (no regex metacharacters) — only docs containing all tokens are
scanned; (2) per-doc line scan against pre-computed line arrays and pre-lowered
lines, so a plain keyword never touches the regex engine and a regex only
scans the docs it can possibly match.
"""

from __future__ import annotations

import re

_PLAIN_RE = re.compile(r"[\w\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+$")


def is_plain(pattern: str) -> bool:
    """True when the pattern is a plain keyword (letters/digits/CJK/_), no regex syntax."""
    return bool(_PLAIN_RE.match(pattern))


def get_index(store):
    """Lazy-build the store's inverted index (single build, then cached)."""
    with store._index_lock:
        if store._index is None:
            from .index import InvertedIndex

            idx = InvertedIndex(store)
            idx.build()
            store._index = idx
        return store._index


def grep(
    store,
    pattern: str,
    keys: list[str] | None = None,
    context_lines: int = 2,
    max_matches: int = 100,
):
    """Returns (total_found, results) with results = [{path, total, blocks}].

    blocks is a list of merged context windows: [{line_num, text, is_match}].
    Plain keywords use pre-lowered line arrays and index-pruned candidate docs;
    regex patterns compile once and scan pre-split line arrays.
    """
    plain = is_plain(pattern)
    plow = pattern.lower()
    regex: re.Pattern | None = None
    if not plain:
        try:
            regex = re.compile(pattern, re.IGNORECASE)
        except re.error:
            # degrade to literal substring
            regex = None
            plain = True

    if keys is None:
        keys = list(store.order)
        if plain:
            cand = get_index(store).candidate_docs(plow)
            if cand is not None:
                keys = [k for k in keys if k in cand]

    results: list[dict] = []
    total_found = 0
    for key in keys:
        if total_found >= max_matches:
            break
        d = store.docs[key]
        lines = d.lines()
        lower_lines = d.lower_lines() if plain else None
        matches: list[list[dict]] = []
        file_hits = 0
        for i, ln in enumerate(lines):
            if plain:
                hit = plow in lower_lines[i]
            else:
                hit = bool(regex.search(ln))
            if not hit:
                continue
            file_hits += 1
            if total_found >= max_matches:
                break
            total_found += 1
            start = max(0, i - context_lines)
            end = min(len(lines), i + context_lines + 1)
            matches.append([
                {"line_num": j + 1, "text": lines[j], "is_match": j == i}
                for j in range(start, end)
            ])
        if matches:
            results.append({"path": key, "total": file_hits, "blocks": _merge_blocks(matches)})
    return total_found, results


def _merge_blocks(blocks: list[list[dict]]) -> list[list[dict]]:
    """Collapse overlapping context windows so lines are not printed twice."""
    if not blocks:
        return []
    merged: list[list[dict]] = []
    last_end = -1
    for block in blocks:
        if block[0]["line_num"] <= last_end + 1:
            seen = {ln["line_num"] for ln in merged[-1]}
            for ln in block:
                if ln["line_num"] in seen:
                    if ln["is_match"]:
                        for prev in merged[-1]:
                            if prev["line_num"] == ln["line_num"]:
                                prev["is_match"] = True
                                break
                    continue
                merged[-1].append(ln)
            merged[-1].sort(key=lambda x: x["line_num"])
            last_end = merged[-1][-1]["line_num"]
        else:
            merged.append(block)
            last_end = block[-1]["line_num"]
    return merged
