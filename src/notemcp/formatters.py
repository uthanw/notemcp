"""TOON-style output formatters: dense, token-cheap text for LLM readers."""

from __future__ import annotations


def escape_value(value) -> str:
    if value is None:
        return ""
    s = str(value)
    return s.replace("\\", "\\\\").replace(",", "\\,").replace("\n", "\\n")


def fmt_mtime(ts) -> str:
    if not ts:
        return "-"
    import datetime

    return datetime.datetime.fromtimestamp(int(ts)).strftime("%m-%d %H:%M")


def rel_time(ts) -> str:
    if not ts:
        return "-"
    import time

    delta = int(time.time()) - int(ts)
    if delta < 0:
        return "-"
    if delta < 3600:
        return f"{delta // 60}m"
    if delta < 86400:
        return f"{delta // 3600}h"
    return f"{delta // 86400}d"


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


# ---------------------------------------------------------------------------
# list_dir: recursive directory tree with folding
# ---------------------------------------------------------------------------

def format_tree(
    path: str,
    node: dict,
    total_notes: int,
    version: str,
    depth: int = 6,
    fold: int = 12,
    big: int = 40,
    expand: set[str] | None = None,
    max_lines: int = 250,
) -> str:
    """Recursive indented tree of the notes corpus.

    Folding rules (tuned for this corpus: 830 notes, 19 top dirs, up to 6 levels):
    - dirs always shown, annotated with total recursive note count + last change
    - chains of single-child dirs collapse into one `a/b/c/` line
    - a dir lists its own notes only when it holds ≤ `fold` of them (or is named
      in `expand`); bigger dirs fold into a one-line summary
    - dirs with > `big` notes don't descend at all (list_dir path=... to enter)
    - output capped at `max_lines` with a hint to narrow via path=
    """
    expand = expand or set()
    lines: list[str] = []
    truncated = False

    def emit(s: str) -> bool:
        nonlocal truncated
        if len(lines) >= max_lines:
            truncated = True
            return False
        lines.append(s)
        return True

    def walk(n: dict, label: str, rel: str, level: int):
        # collapse single-dir chains (no files along the way): a/b/c/ on one line
        children = n.get("children", [])
        mtime = int(n.get("mtime") or 0)
        index = bool(n.get("index"))
        while (
            len(children) == 1
            and children[0]["type"] == "dir"
            and level < depth
        ):
            nxt = children[0]
            label += nxt["name"] + "/"
            rel += "/" + nxt["name"]
            mtime = max(mtime, int(nxt.get("mtime") or 0))
            index = index or bool(nxt.get("index"))
            children = nxt.get("children", [])
        notes = _dir_note_count(n)
        if not emit(f"{'  ' * level}{label}  {notes}n · {rel_time(mtime)}"
                    + (" ★" if index else "")):
            return
        # huge dirs (archives): don't descend at all unless explicitly expanded,
        # so stale content can't crowd out the rest of the tree
        if notes > big and rel not in expand:
            n_dirs = sum(1 for c in children if c["type"] == "dir")
            emit(f"{'  ' * (level + 1)}({notes}n in {n_dirs} subdirs folded — "
                 f"list_dir path='{rel}' to descend)")
            return
        if level >= depth and children:
            emit(f"{'  ' * (level + 1)}…")
            return
        dir_children = [c for c in children if c["type"] == "dir"]
        file_lines = [
            f"{'  ' * (level + 1)}{c['name']} · {rel_time(c.get('mtime'))}"
            for c in children
            if c["type"] == "file"
        ]
        for c in dir_children:
            walk(c, f"{c['name']}/", f"{rel}/{c['name']}", level + 1)
        if file_lines:
            if notes <= fold or rel in expand:
                lines.extend(file_lines)
            elif not dir_children:
                emit(f"{'  ' * (level + 1)}({notes}n folded — list_dir path='{rel}' to unfold)")
            else:
                emit(f"{'  ' * (level + 1)}(+{len(file_lines)} notes folded — list_dir path='{rel}' to unfold)")

    header = [
        f"# notes tree{' · ' + path if path else ''}",
        f"total: {total_notes} notes · version {version}",
        f"legend: dir/  <recursive notes>n · last change (★ = index page); "
        f"single-child chains collapsed; >{fold}-note dirs fold their file list, "
        f">{big}-note dirs don't descend (list_dir path=... to enter)",
        "",
    ]

    if node.get("type") != "dir":
        emit(f"{node['name']} · {rel_time(node.get('mtime'))}")
        return "\n".join(header + lines).rstrip()

    root_files = []
    base = path.strip("/") if node.get("type") == "dir" else ""
    for c in node.get("children", []):
        if c["type"] == "dir":
            walk(c, f"{c['name']}/", f"{base}/{c['name']}" if base else c["name"], 0)
        else:
            root_files.append(f"{c['name']} · {rel_time(c.get('mtime'))}")
    if root_files:
        lines.extend("")
        lines.append("notes here:")
        lines.extend(root_files)
    if truncated:
        lines.append(f"… output capped at {max_lines} lines — narrow with path=<subdir> or raise max_lines")
    return "\n".join(header + lines).rstrip()


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

def format_search(q: str, results: list[dict], truncated: bool) -> str:
    lines = [
        f"# search: {q}",
        f"hits: {len(results)}",
    ]
    if truncated:
        lines.append(f"note: capped at {len(results)}; narrow the query or raise limit")
    lines.append("")
    if not results:
        lines.append("(no matches — try fewer terms, or grep for exact occurrences)")
        return "\n".join(lines)
    lines.append(f"results[{len(results)}]{{path,title,score,age,snippet}}:")
    for r in results:
        lines.append(
            f"  {r['path']},{escape_value(r['title'])},{r['score']:.1f},{rel_time(r['mtime'])},{escape_value(r['snippet'])}"
        )
    lines.append("")
    lines.append("next: read_note(path) for full markdown; grep(path, pattern) for exact lines.")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# read_note
# ---------------------------------------------------------------------------

def format_read_note(
    path: str,
    title: str,
    start_line: int,
    end_line: int,
    lines: list[tuple[int, str]],
    truncated: bool,
    total_lines: int,
    toc=None,
    meta: dict | None = None,
    line_numbers: bool = False,
) -> str:
    out = [
        f"# note: {path}",
        f"title: {escape_value(title)}",
        f"range: {start_line}-{end_line} ({len(lines)} of {total_lines} lines)",
    ]
    if meta:
        bits = {k: v for k, v in meta.items() if v}
        if bits:
            out.append("meta: " + ", ".join(f"{k}={escape_value(str(v))}" for k, v in bits.items()))
    if truncated:
        out.append("warning: truncated at the read cap; request a smaller range to continue")
    out.append("")
    out.append("```")
    for num, text in lines:
        if line_numbers:
            out.append(f"{num:>5}| {text}")
        else:
            out.append(text)
    out.append("```")
    if toc:
        out.append("")
        out.append(f"toc[{len(toc)}]{{level,title,line}}:")
        for lvl, txt, ln in toc:
            out.append(f"  {'  ' * (lvl - 1)}{lvl},{escape_value(txt)},{ln}")
    return "\n".join(out).rstrip()


def format_note_not_found(path: str, suggestions: list[str]) -> str:
    lines = [
        "# error: note_not_found",
        f"path: {path}",
        "message: 笔记不存在（可用 精确key / 忽略大小写 / 省略.md 后缀 / index 页匹配）",
    ]
    if suggestions:
        lines.append("")
        lines.append(f"did_you_mean[{len(suggestions)}]:")
        for s in suggestions:
            lines.append(f"  {s}")
    lines.append("")
    lines.append("next: read_note with a path, or list_dir to browse.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# suggest_pr
# ---------------------------------------------------------------------------

def format_pr_accepted(rec: dict) -> str:
    lines = [
        "# pr: applied to branch",
        f"id: {rec['id']}",
        f"branch: {rec['branch']}",
        f"path: {rec['path']}",
        f"reason: {escape_value(rec['reason'])}",
        f"changes: {len(rec['changes'])} search/replace pair(s)",
    ]
    for i, c in enumerate(rec["changes"], 1):
        lines.append(f"  [{i}] search {len(c['search'])} chars → replace {len(c['replace'])} chars")
    lines.append("")
    lines.append("status: 已应用到分支（笔记原文与 main 未变）；确认无误后 push(id) 合并上线")
    lines.append("next: push(id='" + rec["id"] + "') 合并进 main 并推送到远端")
    return "\n".join(lines)


def format_pr_pushed(rec: dict, merge_sha: str, deploy_ok: bool = True,
                     deploy_msg: str = "") -> str:
    lines = [
        "# pr: pushed",
        f"id: {rec['id']}",
        f"path: {rec['path']}",
        f"reason: {escape_value(rec['reason'])}",
        f"merge: {merge_sha} (main, 已推送 origin)",
        f"changes: {len(rec['changes'])} search/replace pair(s) applied",
    ]
    if rec.get("rebased"):
        lines.append(
            "note: 提案后目标文件曾被其他改动先行更新；push 时已自动重放到最新文本（id 不变）"
        )
    lines.append(f"deploy: {deploy_msg or ('已触发部署' if deploy_ok else '未部署')}")
    if not deploy_ok:
        lines.append("deploy_note: 站点尚未更新——稍后手动执行 bash scripts/deploy.sh")
    lines.append("")
    lines.append("status: 已合并进 main 并推送远端，分支已删除；站点随部署生效")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------

def format_grep(
    pattern: str,
    path: str | None,
    results: list[dict],
    total_matches: int,
    max_matches: int,
) -> str:
    scope = path or "(all notes)"
    shown = sum(1 for r in results for b in r["blocks"] for ln in b if ln["is_match"])
    lines = [
        f"# grep: {scope}",
        f"pattern: {pattern}",
        f"matches: {total_matches} total · {shown} shown (cap {max_matches})",
    ]
    if total_matches > shown:
        lines.append(
            f"note: {total_matches - shown} more not shown — narrow with path= or raise max_matches"
        )
    for r in results:
        lines.append("")
        lines.append(f"## {r['path']} ({r['total']} matches)")
        for block in r["blocks"]:
            lines.append("")
            for ln in block:
                marker = ">" if ln["is_match"] else " "
                lines.append(f"{ln['line_num']:>5}{marker}| {ln['text']}")
    if not results or total_matches == 0:
        lines.append("")
        lines.append("(no matches found)")
    else:
        lines.append("")
        lines.append("next: read_note(path, start_line, end_line) for wider context.")
    return "\n".join(lines).rstrip()


# ---------------------------------------------------------------------------
# tags / recent
# ---------------------------------------------------------------------------

def format_tags(tags) -> str:
    lines = [
        "# tags",
        f"total: {len(tags)}",
        "",
    ]
    if tags:
        lines.append(f"tags[{len(tags)}]{{tag,count}}:")
        for t, n in tags:
            lines.append(f"  {escape_value(t)},{n}")
        lines.append("")
        lines.append("next: search_notes 'keyword #tag' to filter by tag.")
    else:
        lines.append("(corpus has no frontmatter tags — organization is directory-based)")
    return "\n".join(lines).rstrip()


def format_recent(items: list[dict], hours: int | None) -> str:
    scope = f"last {hours}h" if hours else "all, newest first"
    lines = [
        "# recent notes",
        f"scope: {scope}",
        f"shown: {len(items)}",
        "",
    ]
    if items:
        lines.append(f"notes[{len(items)}]{{path,age,last_change}}:")
        for it in items:
            lines.append(f"  {it['path']},{rel_time(it['mtime'])},{fmt_mtime(it['mtime'])}")
    else:
        lines.append("(no notes changed in this window)")
    return "\n".join(lines).rstrip()
