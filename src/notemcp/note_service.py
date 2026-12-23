"""Note operations on the standalone Store: dir tree, search, read, grep, recent."""

from __future__ import annotations

import difflib
import re
import time

from .config import settings
from .grep import grep as grep_corpus
from .store import maybe_refresh

class NoteService:
    """Read-only access to the notes corpus."""

    # -- browsing -----------------------------------------------------------

    def list_dir(self, path: str | None = None) -> dict:
        """Tree node for the corpus root (or a subdirectory), plus totals."""
        maybe_refresh()
        st = self._store()
        if path:
            node = self._find_dir(st.tree, path.strip("/"))
            if node is None:
                return None
        else:
            node = st.tree
        return {"tree": node, "total": len(st.docs), "version": st.version}

    def _find_dir(self, node: dict, path: str):
        parts = [p for p in path.split("/") if p]
        cur = node
        for part in parts:
            nxt = None
            for c in cur.get("children", []):
                if c["type"] == "dir" and (c["name"] == part or c["path"] == part):
                    nxt = c
                    break
            if nxt is None:
                return None
            cur = nxt
        return cur

    def _store(self):
        from .store import get_store

        return get_store()

    # -- search (inverted index) --------------------------------------------

    def search(self, q: str, limit: int | None = None):
        maybe_refresh()
        st = self._store()
        limit = max(1, min(limit or settings.default_search_limit, settings.max_search_limit))
        from .grep import get_index

        idx = get_index(st)
        hits = idx.query(q, limit=limit)
        truncated = len(hits) >= limit
        out = []
        for key, score in hits:
            d = st.docs[key]
            # snippet: first occurrence of any query token in the lowercased body
            body = d.text[d.body_off:]
            bl = body.lower()
            pos = -1
            for tok in re.findall(r"[\w\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+", q.lower()):
                pos = bl.find(tok)
                if pos >= 0:
                    break
            st_ = max(0, pos - 40) if pos >= 0 else 0
            snippet = body[st_:st_ + 160].replace("\n", " ")
            out.append({"path": key, "title": d.title, "score": score, "mtime": d.mtime, "snippet": snippet})
        return out, truncated

    def tags(self):
        maybe_refresh()
        return self._store().tags()

    def recent(self, hours: int | None = None, limit: int | None = None):
        maybe_refresh()
        st = self._store()
        from .config import settings

        limit = max(1, min(limit or settings.default_recent, settings.max_recent))
        now = int(time.time())
        items = []
        for key in st.order:
            d = st.docs[key]
            if d.mtime and (hours is None or now - d.mtime <= hours * 3600):
                items.append({"path": key, "mtime": d.mtime})
        items.sort(key=lambda x: -x["mtime"])
        return items[:limit]

    # -- reading -------------------------------------------------------------

    def resolve(self, path: str):
        maybe_refresh()
        return self._store().find(path)

    def suggestions(self, path: str, n: int = 5) -> list[str]:
        st = self._store()
        p = path.strip().lower().removesuffix(".md")
        keys = list(st.docs.keys())
        close = difflib.get_close_matches(p, [k.lower() for k in keys], n=n, cutoff=0.4)
        lower_map = {k.lower(): k for k in keys}
        out = [lower_map[c] for c in close if c in lower_map]
        if not out:
            stems = {v: k for k, v in st.by_stem.items()}
            stem = p.rsplit("/", 1)[-1]
            close2 = difflib.get_close_matches(stem, list(stems.keys()), n=n, cutoff=0.5)
            out = [stems[s] for s in close2 if s in stems]
        return out[:n]

    def read_lines(self, key: str, start_line: int, end_line: int):
        st = self._store()
        d = st.docs[key]
        text = d.text
        total_lines = text.count("\n") + (0 if text.endswith("\n") else 1)
        cap = settings.max_read_lines
        s = max(1, start_line)
        e = max(s, end_line)
        truncated = e - s + 1 > cap
        actual_end = min(e, s + cap - 1, total_lines)
        lines = []
        for line_no, line in enumerate(d.lines(), start=1):
            if line_no < s:
                continue
            if line_no > actual_end:
                break
            lines.append((line_no, line))
        return lines, truncated, total_lines

    def read_full(self, key: str):
        """Whole-note read: source, TOC with line numbers, meta."""
        st = self._store()
        d = st.docs[key]
        total_lines = d.text.count("\n") + (0 if d.text.endswith("\n") else 1)
        cap = settings.max_read_lines
        toc = st.headings(key)
        truncated = total_lines > cap
        lines = [(i + 1, ln) for i, ln in enumerate(d.lines()[:cap])]
        meta = {k: v for k, v in d.meta.items() if k in ("date", "description", "author", "updated", "tags")}
        return {
            "lines": lines,
            "truncated": truncated,
            "total_lines": total_lines,
            "toc": toc,
            "meta": meta,
            "title": d.title,
        }

    # -- grep ----------------------------------------------------------------

    def grep(self, pattern: str, path: str | None = None, context_lines: int = 2, max_matches: int | None = None):
        maybe_refresh()
        st = self._store()
        from .config import settings

        max_matches = max_matches if max_matches and max_matches > 0 else settings.default_grep_matches
        keys: list[str] | None
        if path:
            path = path.strip("/")
            st_ = st.find(path)
            if st_:
                keys = [st_]
            else:
                node = self._find_dir(st.tree, path)
                if node is None:
                    return None, [], max_matches
                keys = []

                def collect(n):
                    for c in n.get("children", []):
                        if c["type"] == "file":
                            keys.append(c["path"])
                        else:
                            collect(c)

                collect(node)
        else:
            keys = None
        total, results = grep_corpus(st, pattern, keys=keys, context_lines=context_lines, max_matches=max_matches)
        return total, results, max_matches


def _dir_note_count(node: dict) -> int:
    n = 0
    for c in node.get("children", []):
        if c["type"] == "file":
            n += 1
        else:
            n += _dir_note_count(c)
    return n


def _newest_mtime(node: dict) -> int:
    mt = int(node.get("mtime") or 0)
    for c in node.get("children", []):
        mt = max(mt, _newest_mtime(c))
    return mt
