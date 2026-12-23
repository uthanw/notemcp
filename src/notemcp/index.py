"""Inverted index over the notes corpus: latin words + CJK bigrams.

Ported from the notesite early-version search design (browser-side index,
commit eba703a removed it): the tokenizer segments text into latin/number
runs and CJK runs; latin runs become whole words, CJK runs become all
adjacent bigrams (a lone CJK char stays a unigram). Querying keeps the same
field weighting (title 10 / tags 8 / path 3 / body tf-norm) and prefix
expansion (exact match ×1, prefix ×0.45·len/term).

Hot-path notes:
- Bodies are indexed raw-lowered without NFKC (CJK is unaffected; full-width
  latin is rare in this corpus) — only the short query string is normalized.
- Tokenization runs as two whole-text C-level regex passes, and term counts
  via collections.Counter; postings accumulate per (term, doc).
- The sorted vocabulary is computed once at build; queries binary-search it.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter

# \w-compatible CJK sub-ranges: the design's original ranges minus the handful of
# non-word codepoints inside them (・ U+30FB, dakuten marks, unassigned slots), so a
# single combined pass tokenizes mixed latin/CJK runs exactly like the two-pass
# original (latin runs = whole words, CJK runs = adjacent bigrams, lone char = unigram).
_KC = (
    "\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fc-\u30ff"
    "\u3400-\u4dbf\u4e00-\u9ffc\uac00-\ud7a3"
)
_TOK_RUN = re.compile(rf"([{_KC}]+)|([^\W{_KC}]+)", re.UNICODE)

TAG_FILTER_RE = re.compile(r"(?:^|\s)#(\S+)")


def tokenize(s: str) -> list[str]:
    """Lowercased NFKC → latin words + CJK bigrams (for queries/short fields)."""
    low = unicodedata.normalize("NFKC", s or "").lower()
    return _tokenize_low(low, [])


def _tokenize_low(low: str, out: list[str]) -> list[str]:
    for cjk, word in _TOK_RUN.findall(low):
        if cjk:
            if len(cjk) == 1:
                out.append(cjk)
            else:
                out.extend(cjk[i:i + 2] for i in range(len(cjk) - 1))
        else:
            out.append(word)
    return out


_LOG_CACHE = [0.0, 0.0] + [math.log(n) for n in range(2, 128)]


def _log(n: int) -> float:
    return _LOG_CACHE[n] if n < 128 else math.log(n)


def body_tokens(body: str) -> Counter:
    """Whole-body token counts without NFKC (39MB corpus: NFKC alone costs seconds)."""
    return Counter(_iter_tokens_low(body.lower()))


def _iter_tokens_low(low: str):
    for cjk, word in _TOK_RUN.findall(low):
        if cjk:
            if len(cjk) == 1:
                yield cjk
            else:
                yield from (cjk[i:i + 2] for i in range(len(cjk) - 1))
        else:
            yield word


class InvertedIndex:
    """term -> {doc ordinal: weight}; docs addressed by position in store.order."""

    __slots__ = ("store", "postings", "vocab", "built")

    def __init__(self, store) -> None:
        self.store = store
        self.postings: dict[str, dict[int, float]] = {}
        self.vocab: list[str] = []
        self.built = False

    def build(self) -> None:
        store = self.store
        postings: dict[str, dict[int, float]] = {}
        pget = postings.get
        log = math.log
        for di, key in enumerate(store.order):
            d = store.docs[key]
            # title / path / tags: exact-field weights, no tf
            for t in tokenize(d.title):
                p = pget(t)
                if p is None:
                    postings[t] = {di: 10.0}
                else:
                    p[di] = p.get(di, 0.0) + 10.0
            for t in _tokenize_low(key.replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " ").lower(), []):
                p = pget(t)
                if p is None:
                    postings[t] = {di: 3.0}
                else:
                    p[di] = p.get(di, 0.0) + 3.0
            for g in d.tags:
                for t in tokenize(g):
                    p = pget(t)
                    if p is None:
                        postings[t] = {di: 8.0}
                    else:
                        p[di] = p.get(di, 0.0) + 8.0
            # body: tf-norm weight, same shape as the site's index
            bt = body_tokens(d.text[d.body_off:])
            if bt:
                norm = 1 + math.log10(1 + sum(bt.values()) / 300)
                for t, n in bt.items():
                    w = (1 + _log(n)) / norm
                    p = pget(t)
                    if p is None:
                        postings[t] = {di: w}
                    else:
                        p[di] = p.get(di, 0.0) + w
        self.postings = postings
        self.vocab = sorted(postings)
        self.built = True

    # -- query --------------------------------------------------------------

    def query(self, q: str, limit: int = 24):
        """AND across tokens, prefix-expanded; returns [(key, score)] ranked by
        recency-then-score (mirrors the site's mtime-first ordering)."""
        store = self.store
        tag = None
        m = TAG_FILTER_RE.search(q)
        if m:
            tag = m.group(1).lower()
            q = (q[: m.start()] + " " + q[m.end():]).strip()

        toks = tokenize(q)
        scores: dict[int, float] | None = None
        vocab = self.vocab

        for t in toks:
            hits: dict[int, float] = {}
            lo = _bisect(vocab, t)
            n = 0
            for i in range(lo, len(vocab)):
                term = vocab[i]
                if not term.startswith(t):
                    break
                n += 1
                if n > 80:
                    break
                f = 1.0 if term == t else 0.45 * len(t) / len(term)
                for di, w in self.postings[term].items():
                    hits[di] = hits.get(di, 0.0) + w * f
            if scores is None:
                scores = hits
            else:
                scores = {d: s + hits[d] for d, s in scores.items() if d in hits}
            if not scores:
                return []
        if scores is None:
            if not tag:
                return []
            scores = dict.fromkeys(range(len(store.order)), 1.0)

        ql = q.strip().lower()
        res = []
        for di, s0 in scores.items():
            key = store.order[di]
            d = store.docs[key]
            if tag and not any(tag in g.lower() for g in d.tags):
                continue
            s = s0
            title_l = d.title.lower()
            if ql and ql in title_l:
                s += 40
            elif ql and title_l.startswith(ql[:2]):
                s += 2
            res.append((key, s))
        res.sort(key=lambda x: (-store.docs[x[0]].mtime, x[1], store.docs[x[0]].title))
        return [(k, s) for k, s in res[:limit]]

    def candidate_docs(self, pattern_lower: str) -> set[str] | None:
        """Docs that could contain a plain pattern (exact + prefix expansion per token).

        Returns None when the pattern has no indexable tokens (caller scans all docs).
        """
        toks = tokenize(pattern_lower)
        if not toks:
            return None
        vocab = self.vocab
        cand: set[int] | None = None
        for t in toks:
            hit: set[int] = set()
            lo = _bisect(vocab, t)
            n = 0
            for i in range(lo, len(vocab)):
                term = vocab[i]
                if not term.startswith(t):
                    break
                n += 1
                if n > 80:
                    break
                hit.update(self.postings[term])
            if cand is None:
                cand = hit
            else:
                cand &= hit
            if not cand:
                return set()
        return {self.store.order[di] for di in cand} if cand else set()


def _bisect(vocab: list[str], t: str) -> int:
    lo, hi = 0, len(vocab)
    while lo < hi:
        mid = (lo + hi) >> 1
        if vocab[mid] < t:
            lo = mid + 1
        else:
            hi = mid
    return lo
