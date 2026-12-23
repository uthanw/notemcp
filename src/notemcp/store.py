"""Standalone notes corpus store: walks a content dir of Markdown notes.

Deliberately independent — no imports from any site code. Reimplements only
what reading notes requires: frontmatter, tree, key resolution, mtimes.
Fast paths live in index.py (inverted index) and Doc's cached line arrays.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import subprocess
import threading
import time

from .config import settings

# ---------------------------------------------------------------------------
# Small text helpers (frontmatter subset, titles, natural sort)
# ---------------------------------------------------------------------------

FM_RE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)
RE_ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")


def yaml_scalar(v: str):
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [yaml_scalar(x) for x in v[1:-1].split(",") if x.strip()]
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    lv = v.lower()
    if lv in ("true", "yes", "on"):
        return True
    if lv in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v


def parse_frontmatter(text: str):
    m = FM_RE.match(text)
    if not m:
        return {}, 0
    meta, key = {}, None
    for ln in m.group(1).split("\n"):
        if not ln.strip() or ln.lstrip().startswith("#"):
            continue
        mm = re.match(r"^([A-Za-z0-9_\-]+):\s*(.*)$", ln)
        if mm:
            key = mm.group(1)
            val = mm.group(2).strip()
            meta[key] = yaml_scalar(val) if val else None
        elif key is not None and re.match(r"^\s*-\s+", ln):
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(yaml_scalar(ln.split("-", 1)[1]))
    return meta, m.end()


def first_h1(text: str, off: int):
    for ln in text[off:].split("\n")[:40]:
        m = RE_ATX.match(ln)
        if m and len(m.group(1)) == 1 and m.group(2):
            return re.sub(r"[*_`]", "", m.group(2)).strip()
    return None


def natkey(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s or "")]


# ---------------------------------------------------------------------------
# Modification times: git history is the truth, file mtimes as fallback
# ---------------------------------------------------------------------------

def fs_mtime(path: str) -> int:
    try:
        t = int(os.stat(path).st_mtime)
    except OSError:
        return 0
    return t if t > 10 ** 9 else 0


def git_mtimes(root: str):
    """{note rel path: unix time of the commit that last changed it}, or None without git.

    Walks `git log` newest-first. A pure rename (R100) is not an edit, so archiving
    a note keeps its original time; the old path is aliased to the surviving one.
    A deletion cuts the alias: whatever the path held before it is a different file.
    """

    def run(*args):
        r = subprocess.run(["git", "--no-pager", "-C", root, *args], capture_output=True, timeout=60)
        if r.returncode:
            raise OSError(r.stderr.decode("utf-8", "replace").strip() or f"git exited {r.returncode}")
        return r.stdout.decode("utf-8", "replace")

    try:
        head = {p for p in run("ls-tree", "-r", "-z", "--name-only", "HEAD", "--", ".").split("\0") if p.lower().endswith(".md")}
        toks = run("log", "-M", "-z", "--name-status", "--format=%x01%ct", "--relative", "--", ".").split("\0")
    except (OSError, subprocess.SubprocessError):
        return None

    alias, out, ts, i = {}, {}, 0, 0

    def final(p):
        return alias[p] if p in alias else (p if p in head else None)

    try:
        while i < len(toks):
            s = toks[i].lstrip("\n")
            i += 1
            if not s:
                continue
            if s[0] == "\x01":
                ts = int(s[1:])
            elif s[0] in "RC":
                old, new = toks[i], toks[i + 1]
                i += 2
                f = final(new)
                if f is not None and s != "R100" and f not in out:
                    out[f] = ts
                if s[0] == "R":
                    alias[old] = f
            else:
                p = toks[i]
                i += 1
                if s[0] == "D":
                    alias[p] = None
                elif (f := final(p)) is not None and f not in out:
                    out[f] = ts
    except (IndexError, ValueError):
        return None
    return out


# ---------------------------------------------------------------------------
# Doc + Store
# ---------------------------------------------------------------------------

class Doc:
    __slots__ = (
        "key", "rel", "stem", "dir", "title", "order", "tags", "meta",
        "body_off", "text", "explicit_title", "mtime", "_lines", "_lower_lines",
        "_headings",
    )

    def lines(self) -> list[str]:
        """Source split into lines, computed once (fast-grep line array)."""
        if self._lines is None:
            self._lines = self.text.splitlines()
        return self._lines

    def lower_lines(self) -> list[str]:
        """Pre-lowered line array — plain-substring grep never touches regex."""
        if self._lower_lines is None:
            self._lower_lines = [ln.lower() for ln in self.lines()]
        return self._lower_lines


INDEX_STEMS = ("index", "_index", "readme")


class Store:
    """Read-only snapshot of the corpus, rebuilt wholesale when it changes."""

    def __init__(self, content_dir: str):
        self.content_dir = content_dir
        self.docs: dict[str, Doc] = {}
        self.lower: dict[str, str] = {}
        self.by_stem: dict[str, str] = {}
        h = hashlib.sha256()
        if os.path.isdir(content_dir):
            for dirpath, dirnames, filenames in os.walk(content_dir):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                for fn in sorted(filenames):
                    if fn.startswith(".") or not fn.lower().endswith(".md"):
                        continue
                    full = os.path.join(dirpath, fn)
                    try:
                        with open(full, encoding="utf-8", errors="replace") as f:
                            text = f.read()
                    except OSError:
                        continue
                    rel = os.path.relpath(full, content_dir).replace(os.sep, "/")
                    h.update(rel.encode())
                    h.update(text.encode())
                    h.update(b"\0")
                    meta, off = parse_frontmatter(text)
                    if meta.get("draft") is True or str(meta.get("draft", "")).lower() == "true":
                        continue
                    d = Doc()
                    d.key, d.rel, d.stem = rel[:-3], rel, fn[:-3]
                    d.dir = posixpath.dirname(d.key)
                    d.mtime = 0
                    d.meta, d.body_off, d.text = meta, off, text
                    d.explicit_title = bool(meta.get("title")) or bool(first_h1(text, off))
                    d.title = d.stem
                    o = meta.get("order")
                    d.order = o if isinstance(o, int) and not isinstance(o, bool) else None
                    tags = meta.get("tags") or []
                    d.tags = [str(t).strip().lstrip("#") for t in (tags if isinstance(tags, list) else [tags]) if str(t).strip()]
                    d._lines = d._lower_lines = d._headings = None
                    self.docs[d.key] = d
                    self.lower[d.key.lower()] = d.key
                    self.by_stem.setdefault(d.stem.lower(), d.key)
        self.mt = git_mtimes(content_dir) or {}
        for key in sorted(self.docs):
            d = self.docs[key]
            t = int(self.mt.get(d.rel) or 0)
            d.mtime = t or fs_mtime(os.path.join(content_dir, d.rel))
            h.update(f"{key}\0{t}\0".encode())
        self.version = h.hexdigest()[:12]
        self.tree = self._build_tree()
        self.order: list[str] = []
        self._flatten(self.tree)
        self._index = None  # lazy InvertedIndex
        self._index_lock = threading.Lock()

    # -- tree ---------------------------------------------------------------

    def _build_tree(self):
        root = {"type": "dir", "name": "", "title": "notes", "path": "", "children": [], "index": None, "order": None, "mtime": 0}
        dirs = {"": root}

        def get_dir(p):
            if p in dirs:
                return dirs[p]
            parent = get_dir(p.rsplit("/", 1)[0] if "/" in p else "")
            name = p.rsplit("/", 1)[-1]
            d = {"type": "dir", "name": name, "title": name, "path": p, "children": [], "index": None, "order": None, "mtime": 0}
            parent["children"].append(d)
            dirs[p] = d
            return d

        for key, doc in self.docs.items():
            d = get_dir(doc.dir)
            if doc.stem.lower() in INDEX_STEMS:
                d["index"] = key
                if doc.explicit_title and d is not root:
                    d["title"] = doc.title
                if doc.order is not None:
                    d["order"] = doc.order
                d["mtime"] = max(d["mtime"], doc.mtime)
                continue
            d["children"].append({"type": "file", "name": doc.stem, "title": doc.title, "path": key,
                                  "tags": doc.tags, "order": doc.order, "mtime": doc.mtime})

        def sort(node):
            node["children"].sort(key=lambda c: (0 if c["type"] == "dir" else 1,
                                                 c["order"] if c["order"] is not None else 10 ** 9, natkey(c["title"])))
            for c in node["children"]:
                if c["type"] == "dir":
                    sort(c)
                node["mtime"] = max(node["mtime"], c["mtime"])

        sort(root)
        return root

    def _flatten(self, node):
        if node["type"] == "dir":
            if node["index"]:
                self.order.append(node["index"])
            for c in node["children"]:
                self._flatten(c)
        else:
            self.order.append(node["path"])

    # -- lookup -------------------------------------------------------------

    def find(self, p: str):
        """Exact key → case-insensitive → <path>/{index,_index,readme} fallback."""
        p = (p or "").strip("/")
        if p.lower().endswith(".md"):
            p = p[:-3]
        if not p:
            return self.tree["index"]
        if p in self.docs:
            return p
        k = self.lower.get(p.lower())
        if k:
            return k
        for stem in INDEX_STEMS:
            k = self.lower.get(f"{p}/{stem}".lower())
            if k:
                return k
        return None

    def tags(self):
        c = {}
        for d in self.docs.values():
            for t in d.tags:
                c[t] = c.get(t, 0) + 1
        return sorted(c.items(), key=lambda x: (-x[1], x[0]))

    def headings(self, key: str):
        """Light ATX-heading TOC with 1-based line numbers (fence-aware)."""
        d = self.docs[key]
        if d._headings is not None:
            return d._headings
        out: list[tuple[int, str, int]] = []
        fence = None
        for i, ln in enumerate(d.text[d.body_off:].split("\n")):
            s = ln.lstrip(" ")
            m = re.match(r"^(`{3,}|~{3,})", s)
            if m:
                mark = m.group(1)[0] * 3
                if fence is None:
                    fence = mark
                elif s.startswith(fence):
                    fence = None
                continue
            if fence:
                continue
            hm = RE_ATX.match(ln)
            if hm and hm.group(2):
                out.append((len(hm.group(1)), re.sub(r"[*_`]", "", hm.group(2)).strip(), i + 1))
        d._headings = out
        return out


# ---------------------------------------------------------------------------
# Process-wide store with cheap change detection
# ---------------------------------------------------------------------------

_STORE: Store | None = None
_STORE_LOCK = threading.Lock()
_SIG: tuple | None = None
_LAST_CHECK = 0.0


def _signature(content_dir: str) -> tuple:
    """Cheap corpus fingerprint: (rel path, mtime_ns, size) of every .md file."""
    sig = []
    if os.path.isdir(content_dir):
        for dirpath, dirnames, filenames in os.walk(content_dir):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for fn in sorted(filenames):
                if fn.startswith(".") or not fn.lower().endswith(".md"):
                    continue
                full = os.path.join(dirpath, fn)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                sig.append((os.path.relpath(full, content_dir), st.st_mtime_ns, st.st_size))
    return tuple(sig)


def maybe_refresh() -> None:
    """Rebuild the Store when the corpus changed on disk (checked at most every refresh_secs)."""
    global _STORE, _SIG, _LAST_CHECK
    now = time.time()
    if now - _LAST_CHECK < settings.refresh_secs and _STORE is not None:
        return
    _LAST_CHECK = now
    sig = _signature(settings.content_dir)
    if _STORE is not None and sig == _SIG:
        return
    with _STORE_LOCK:
        if _STORE is not None and sig == _SIG:
            return
        _STORE = Store(settings.content_dir)
        _SIG = sig


def get_store() -> Store:
    global _STORE, _SIG
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = Store(settings.content_dir)
            _SIG = _signature(settings.content_dir)
        return _STORE
