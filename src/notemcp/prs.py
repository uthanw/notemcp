"""PR collect → apply → push: search/replace proposals as git branches.

suggest_pr calls apply_pr: validate each search occurs exactly once in the
note, then apply the changes on a dedicated branch `notemcp/<id>`. The branch
is built in a temporary linked worktree, so the main checkout — including its
possibly dirty state — is never touched; main and the note's on-disk content
stay unchanged until push.

push_pr merges the branch into main (--no-ff), pushes origin/main, deletes
the branch and marks the record `pushed`. If the target file changed since
the snapshot (content_sha), push first tries to auto-replay the stored
search/replace pairs onto the current text (each search must still be
verbatim-unique): on success the branch is rebuilt on current main and the
push proceeds; otherwise it refuses, keeping the branch for re-suggest.
Merge conflicts abort too, also keeping the branch. Before merging, the
merged full text must pass a KaTeX health check (same chain as the site
renderer); failures refuse the push and return per-formula details.

Storage: `<package>/prs/YYYY-MM.jsonl`, one JSON object per line:
  {"id", "ts", "path", "reason", "changes": [{"search", "replace"}],
   "branch", "base", "content_sha", "status": "open|pushed"}
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

from .config import settings

_PRS_DIR = Path(__file__).resolve().parent / "prs"

# push 前的 KaTeX 体检：与 katex-fix skill / studynote 管线同一条检测链路
# （站点引擎提取公式 + KaTeX 0.16.9 throwOnError 硬校验），对「合并后的文本」
# 做 stdin 检测，不落盘。检测器不可用时放行（gate 是尽力而为的护栏，不是依赖）。
KATEXFIX = os.environ.get(
    "KATEXFIX_SCRIPT", "/root/.agents/skills/katex-fix/scripts/katexfix.py")


class PrError(Exception):
    """Validation/git failure; the message goes straight to the LLM caller."""


class KatexGateFail(PrError):
    """提案文本没过 KaTeX 体检；carries 结构化 fails 供上层回显。"""

    def __init__(self, message: str, fails: list[dict]):
        super().__init__(message)
        self.fails = fails


# ---------------------------------------------------------------------------
# storage (append-only JSONL; status flips via atomic rewrite)
# ---------------------------------------------------------------------------

def _append(rec: dict) -> None:
    _PRS_DIR.mkdir(parents=True, exist_ok=True)
    month = time.strftime("%Y-%m", time.localtime(rec["ts"]))
    with (_PRS_DIR / f"{month}.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def find_pr(pr_id: str) -> dict | None:
    if not _PRS_DIR.is_dir():
        return None
    for f in sorted(_PRS_DIR.glob("*.jsonl"), reverse=True):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip() and json.loads(line).get("id") == pr_id:
                return json.loads(line)
    return None


def list_prs(limit: int = 50) -> list[dict]:
    """Newest-first read of collected proposals (review convenience)."""
    if not _PRS_DIR.is_dir():
        return []
    recs: list[dict] = []
    for f in sorted(_PRS_DIR.glob("*.jsonl"), reverse=True):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                recs.append(json.loads(line))
    recs.sort(key=lambda r: -r["ts"])
    return recs[:limit]


def _update_rec(pr_id: str, **fields) -> dict:
    """Update fields on one record in place (atomic tmp-file rewrite)."""
    if not _PRS_DIR.is_dir():
        raise PrError(f"找不到提案 {pr_id}")
    for f in sorted(_PRS_DIR.glob("*.jsonl")):
        lines = f.read_text(encoding="utf-8").splitlines()
        changed = False
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("id") == pr_id:
                rec.update(fields)
                lines[i] = json.dumps(rec, ensure_ascii=False)
                changed = True
                break
        if changed:
            tmp = f.with_suffix(".tmp")
            tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.replace(tmp, f)
            return rec
    raise PrError(f"找不到提案 {pr_id}")


def mark_pr_status(pr_id: str, status: str) -> dict:
    """Flip one record's status in place (atomic tmp-file rewrite)."""
    return _update_rec(pr_id, status=status)


def _replay(text: str, changes: list[dict]) -> str:
    """Apply search/replace pairs to `text`; each search must occur exactly once.

    Same validation contract as apply_pr (counts checked against the original
    text, replacements applied sequentially); raises PrError with a change[i]
    message otherwise.
    """
    for i, c in enumerate(changes, 1):
        n = text.count(c["search"])
        if n == 0:
            raise PrError(f"change[{i}] 的 search 在原文中找不到——必须逐字复制原文（含缩进标点）")
        if n > 1:
            raise PrError(f"change[{i}] 的 search 在原文中命中 {n} 处，不唯一——请加长上下文再试")
    new_text = text
    for c in changes:
        new_text = new_text.replace(c["search"], c["replace"], 1)
    return new_text


# ---------------------------------------------------------------------------
# git plumbing
# ---------------------------------------------------------------------------

def _repo_root() -> Path:
    d = settings.content_dir.resolve()
    for p in [d, *d.parents]:
        if (p / ".git").exists():
            return p
    raise PrError("content 目录向上找不到 .git——笔记库不在 git 仓库中，无法应用提案")


def _git(repo: Path, *args: str, timeout: int = 30) -> str:
    r = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",  # git 输出可能截断多字节中文（diffstat 等）
    )
    if r.returncode != 0:
        raise PrError(f"git {args[0]} 失败: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def _sha16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _katex_check_text(rel: str, text: str) -> tuple[int, list[dict]]:
    """Run the katex-fix checker on in-memory text (stdin mode, no disk writes).

    Returns (fail_count, fails). Checker missing/broken → (0, []) so the gate
    stays a best-effort guardrail, never a hard dependency.
    """
    if not os.path.exists(KATEXFIX):
        return 0, []
    try:
        proc = subprocess.run(
            [sys.executable, KATEXFIX, "check", "--stdin", rel, "--"],
            input=text, capture_output=True, text=True, timeout=120,
            encoding="utf-8", errors="replace",
        )
    except Exception:
        return 0, []
    if proc.returncode not in (0, 2):  # anything else = checker itself broke
        return 0, []
    try:
        result = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        return 0, []
    fails = result.get("fails") or []
    return len(fails), fails


# ---------------------------------------------------------------------------
# suggest_pr → apply_pr: branch notemcp/<id> in a throwaway worktree
# ---------------------------------------------------------------------------

def apply_pr(key: str, reason: str, changes: list[dict]) -> dict:
    """Validate + apply changes on branch `notemcp/<id>`; record it; return rec.

    The main worktree is untouched (branch is built in a linked worktree under
    the gitignored prs/ dir); the note on disk only changes after push.
    """
    repo = _repo_root()
    base = _git(repo, "rev-parse", "--verify", "main")
    branch_state = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    if branch_state != "main":
        raise PrError(f"当前检出于 {branch_state} 而非 main——已取消，请先切回 main")

    rel = key + ".md"
    target = settings.content_dir / rel
    if not target.is_file():
        raise PrError(f"笔记文件不存在: {rel}")
    text = target.read_text(encoding="utf-8")
    new_text = _replay(text, changes)
    if new_text == text:
        raise PrError("replace 与 search 相同，修改无效果")

    pr_id = uuid.uuid4().hex[:12]
    branch = f"notemcp/{pr_id}"
    wt = _PRS_DIR / "wt" / pr_id
    wt.parent.mkdir(parents=True, exist_ok=True)
    grel = os.path.relpath(target, repo)  # repo-relative path for git plumbing
    try:
        _git(repo, "worktree", "add", "-b", branch, str(wt), base)
        wfile = wt / grel
        if not wfile.is_file():
            raise PrError("worktree 中缺少目标文件（分支基点异常）——已中止")
        wfile.write_text(new_text, encoding="utf-8")
        if wfile.read_text(encoding="utf-8") != new_text:
            raise PrError("写回校验失败——已中止")
        _git(wt, "add", grel)
        _git(wt, "commit", "-m", f"note(pr/{pr_id}): {reason}")
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                       capture_output=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)

    rec = {
        "id": pr_id,
        "ts": int(time.time()),
        "path": key,
        "reason": reason,
        "changes": [{"search": c["search"], "replace": c["replace"]} for c in changes],
        "branch": branch,
        "base": base,
        "content_sha": _sha16(text),
        "status": "open",
    }
    _append(rec)
    return rec


# ---------------------------------------------------------------------------
# push: merge branch into main + push origin, then clean up
# ---------------------------------------------------------------------------

def _rebuild_branch(repo: Path, rec: dict, base: str, grel: str,
                    new_text: str, reason: str) -> None:
    """Rebuild `notemcp/<id>` on `base` carrying `new_text` (auto-rebase path).

    Deletes the stale branch first, then re-creates it at `base` in a temp
    linked worktree with the replayed text committed — same construction as
    apply_pr, so the main checkout is never touched.
    """
    pr_id = rec["id"]
    branch = rec["branch"]
    subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)
    _git(repo, "branch", "-D", branch)
    wt = _PRS_DIR / "wt" / pr_id
    wt.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(repo, "worktree", "add", "-b", branch, str(wt), base)
        wfile = wt / grel
        if not wfile.is_file():
            raise PrError("worktree 中缺少目标文件（分支基点异常）——已中止")
        wfile.write_text(new_text, encoding="utf-8")
        _git(wt, "add", grel)
        _git(wt, "commit", "-m", f"note(pr/{pr_id}): {reason}（重放于最新文本）")
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                       capture_output=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True)


def _deploy(repo: Path) -> tuple[bool, str]:
    """Run scripts/deploy.sh (Vercel prod deploy of committed HEAD).

    Best-effort: missing script → skip; failure/timeout never invalidates the
    push (content is already on origin/main) — the caller just reports it.
    """
    script = Path(os.environ.get("NOTEMCP_DEPLOY_SCRIPT") or repo / "scripts" / "deploy.sh")
    if not script.is_file():
        return True, "未找到 deploy 脚本，跳过部署"
    try:
        r = subprocess.run(["bash", str(script)], cwd=str(repo),
                           capture_output=True, text=True, timeout=600,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return False, "部署超时（600s）——稍后可手动 bash scripts/deploy.sh"
    out = (r.stdout + r.stderr).strip()
    url = ""
    for tok in out.replace("]", " ").replace(",", " ").split():
        if tok.startswith("https://") and "vercel.app" in tok:
            url = tok.rstrip("）。")
    if r.returncode != 0:
        tail = "\n".join(out.splitlines()[-3:])[:300]
        return False, f"部署失败：{tail or '无输出'}"
    return True, (f"已部署生产环境 {url}" if url else "已执行部署脚本")


def push_pr(pr_id: str) -> dict:
    """Merge `notemcp/<id>` into main, push origin/main, delete the branch."""
    repo = _repo_root()
    rec = find_pr(pr_id)
    if not rec:
        raise PrError(f"找不到提案 {pr_id}（提案记录只存在服务器本地 prs/ 目录）")
    branch = rec.get("branch")
    if rec.get("status") == "pushed":
        raise PrError(f"提案 {pr_id} 已 push 过，不能重复上线")
    if not branch:
        raise PrError("该提案是旧版「仅收集」记录（无分支），无法 push")
    if not _git(repo, "branch", "--list", branch):
        raise PrError(f"分支 {branch} 不存在（可能已被删除或手动合并）")

    key = rec["path"]
    target = settings.content_dir / (key + ".md")
    grel = os.path.relpath(target, repo)
    if not target.is_file():
        raise PrError("目标笔记已不存在——已取消 push；分支保留，请人工处理")
    cur_text = target.read_text(encoding="utf-8")
    cur = _sha16(cur_text)
    rebased = False
    if cur != rec.get("content_sha"):
        # 同文件顺序提案的常见情形：前面的提案先合并，本提案快照过期。
        # 先尝试把 search/replace 重放到当前文本（每个 search 仍须逐字唯一）：
        # 成功则在新 main 上重建分支（id 不变）继续正常 push；重放不了才拒绝。
        cur_main = _git(repo, "rev-parse", "--verify", "main")
        try:
            new_text = _replay(cur_text, rec["changes"])
        except PrError:
            raise PrError(
                "目标文件在提案之后又有改动，且 search 已无法在当前文本上重放"
                "（上下文被改动/删除，或不再唯一）——已取消 push；"
                f"分支 {branch} 保留，请 read_note 最新内容后重新 suggest_pr 提交"
            )
        if new_text == cur_text:
            raise PrError(
                "提案的修改在当前文本上已是现状（可能已被其他提案应用）——已取消 push；分支保留"
            )
        _rebuild_branch(repo, rec, cur_main, grel, new_text, rec["reason"])
        rec = _update_rec(pr_id, base=cur_main, content_sha=cur, rebased=True)
        rebased = True

    # merge refuses to touch a file with uncommitted changes; the branch commit
    # already contains the snapshot, so restoring the file to HEAD loses nothing
    dirty = subprocess.run(["git", "-C", str(repo), "diff", "--quiet", "HEAD", "--", grel],
                           capture_output=True).returncode
    if dirty != 0:
        _git(repo, "checkout", "HEAD", "--", grel)

    # KaTeX 体检（上线路径的硬门槛）：对「合并后的全文」做 stdin 检测——
    # 即提案分支上的版本，不改工作区。挂了就拒绝合并，把失败明细还给调用方
    # 去修正 re-suggest；分支保留（记录不标失败，提案本体仍有效）。
    branch_text = _git(repo, "show", f"{branch}:{grel}")
    n_fails, fails = _katex_check_text(key + ".md", branch_text)
    if n_fails:
        detail = "; ".join(
            f"行{f.get('line')}: {f.get('tex', '')[:40]!r} → {f.get('error', '')[:80]}"
            for f in fails[:5])
        more = f"（另有 {n_fails - 5} 处略）" if n_fails > 5 else ""
        raise KatexGateFail(
            f"KaTeX 体检未通过（{n_fails} 处公式会渲染失败），已拒绝上线；"
            f"分支 {branch} 保留。请修正 replace 后重新 suggest_pr 提交。失败明细：{detail}{more}",
            fails,
        )

    reason_short = rec["reason"][:60]
    try:
        _git(repo, "merge", "--no-ff", "-m",
             f"Merge branch '{branch}': apply pr/{pr_id} ({reason_short})", branch)
    except PrError:
        subprocess.run(["git", "-C", str(repo), "merge", "--abort"], capture_output=True)
        raise PrError(f"合并冲突（main 上该笔记已变化）——分支 {branch} 保留，请人工处理")

    merge_sha = _git(repo, "rev-parse", "--short", "HEAD")
    r = subprocess.run(["git", "-C", str(repo), "push", "origin", "main"],
                       capture_output=True, text=True, timeout=120,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise PrError(
            f"已合并进 main（{merge_sha}）但 git push 失败: {r.stderr.strip()[-300:]}；"
            f"分支 {branch} 保留，可稍后手动 git push origin main"
        )
    _git(repo, "branch", "-D", branch)
    mark_pr_status(pr_id, "pushed")
    if rebased:
        rec = dict(rec, rebased=True)
    # 上线后自动部署：origin/main 已是目标内容，部署失败不回滚、只回报
    dep_ok, dep_msg = _deploy(repo)
    return {"rec": rec, "merge_sha": merge_sha, "deployed": dep_ok, "deploy_msg": dep_msg}
