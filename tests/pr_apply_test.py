#!/usr/bin/env python3
"""Roundtrip test for prs.apply_pr / push_pr in an isolated sandbox.

Builds a throwaway git repo + content dir, monkeypatches settings, then
exercises the full lifecycle WITHOUT touching the real repo or GitHub:

  1. apply_pr: happy path (branch created, main/disk unchanged, record open)
  2. apply_pr: non-unique search → PrError
  3. apply_pr: search not found → PrError
  4. push_pr: merges into main, status→pushed, branch deleted, disk updated
  5. push_pr: stale content (file changed since apply) → PrError, branch kept
  6. push_pr: already pushed → PrError
  7. push_pr: unknown id → PrError

Run: notemcp/.venv/bin/python tests/pr_apply_test.py
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, "/root/note-site/notemcp/src")

from notemcp import prs
from notemcp.config import settings

NOTE = "目录一/示例笔记.md"
ORIG = "# 示例\n\n原本的结论是错的：勾股定理适用于所有三角形。\n"
REASON = "e2e 勘误：勾股定理仅适用于直角三角形"


def git(repo: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(repo), *args],
                       capture_output=True, text=True)
    assert r.returncode == 0, f"git {args}: {r.stderr}"
    return r.stdout.strip()


def sandbox():
    root = Path(tempfile.mkdtemp(prefix="notemcp-pr-test-"))
    content = root / "content"
    (content / "目录一").mkdir(parents=True)
    (content / NOTE).write_text(ORIG, encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@local")
    git(root, "add", ".")
    git(root, "commit", "-m", "init")
    # bare "origin" so push_pr's git push has somewhere local to go
    origin = root / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    git(root, "remote", "add", "origin", str(origin))
    git(root, "push", "-u", "origin", "main")

    settings.content_dir = content
    prs._PRS_DIR = root / "prs"  # redirect JSONL store out of the package
    return root


def main() -> int:
    fails: list[str] = []
    root = sandbox()
    try:
        target = root / "content" / NOTE
        branch_rec = None

        # --- 1. happy path apply -------------------------------------------
        rec = prs.apply_pr("目录一/示例笔记", REASON,
                           [{"search": "所有三角形", "replace": "直角三角形"}])
        assert rec["branch"] == f"notemcp/{rec['id']}", rec
        assert rec["status"] == "open", rec
        assert git(root, "branch", "--list", rec["branch"]), "branch missing"
        assert target.read_text(encoding="utf-8") == ORIG, "disk changed on apply!"
        assert git(root, "rev-parse", "main") == rec["base"], "main moved on apply!"
        # branch content carries the fix
        bt = subprocess.run(["git", "-C", str(root), "show",
                             rec["branch"] + ":content/" + NOTE], capture_output=True, text=True)
        assert "直角三角形" in bt.stdout, "branch content not fixed"
        print(f"[1] apply ok: id={rec['id']} branch={rec['branch']}")
        branch_rec = rec

        # --- 2. non-unique search rejected ---------------------------------
        (root / "content" / NOTE).write_text(ORIG + "\n重复行\n重复行\n", encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "dup line")
        try:
            prs.apply_pr("目录一/示例笔记", "x", [{"search": "重复行", "replace": "y"}])
            fails.append("[2] non-unique search was accepted")
        except prs.PrError as e:
            assert "不唯一" in str(e), e
            print(f"[2] non-unique rejected: {e}")

        # --- 3. search not found rejected ----------------------------------
        try:
            prs.apply_pr("目录一/示例笔记", "x", [{"search": "不存在的原文", "replace": "y"}])
            fails.append("[3] missing search was accepted")
        except prs.PrError as e:
            assert "找不到" in str(e), e
            print(f"[3] missing search rejected: {e}")

        # --- 4. push happy path --------------------------------------------
        # restore original content on disk first (undo [2]'s edit)
        (root / "content" / NOTE).write_text(ORIG, encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "restore")
        out = prs.push_pr(branch_rec["id"])
        assert git(root, "rev-parse", "main") == git(root, "rev-parse", "HEAD")
        assert not git(root, "branch", "--list", branch_rec["branch"]), "branch kept"
        assert "直角三角形" in target.read_text(encoding="utf-8") and "所有三角形" not in target.read_text(encoding="utf-8")
        assert prs.find_pr(branch_rec["id"])["status"] == "pushed", "status not flipped"
        assert "直角三角形" in git(root, "show", f"main:content/{NOTE}"), "main not fixed"
        print(f"[4] push ok: merge={out['merge_sha']}")

        # --- 5. (retired) stale snapshot used to be rejected outright -------
        # push now auto-replays search/replace onto changed text when each
        # search is still verbatim-unique ([10] replayable / [11] unreplayable).
        print("[5] retired: stale guard replaced by auto-rebase ([10]/[11])")

        # --- 6. double push rejected ----------------------------------------
        try:
            prs.push_pr(branch_rec["id"])
            fails.append("[6] double push accepted")
        except prs.PrError as e:
            assert "已 push" in str(e), e
            print(f"[6] double push rejected: {e}")

        # --- 7. unknown id ----------------------------------------------------
        try:
            prs.push_pr("deadbeef0000")
            fails.append("[7] unknown id accepted")
        except prs.PrError as e:
            assert "找不到提案" in str(e), e
            print(f"[7] unknown id rejected: {e}")

        # --- 8. katex gate passes good math ---------------------------------
        # (disk still shows [5]'s "# 示例 + 别的改动"; fix that first so
        # the file on main matches what [8] will search in)
        target.write_text("# 示例（修订）\n\n原本的结论是错的：勾股定理适用于所有三角形。\n",
                          encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "reset for gate tests")
        rec3 = prs.apply_pr("目录一/示例笔记", "公式体检·好公式",
                            [{"search": "所有三角形",
                              "replace": "直角三角形（满足 $a^2+b^2=c^2$）"}])
        out3 = prs.push_pr(rec3["id"])
        assert "pushed" == prs.find_pr(rec3["id"])["status"]
        print(f"[8] katex gate pass-through ok (merge={out3['merge_sha']})")

        # --- 9. katex gate blocks broken latex -------------------------------
        rec4 = prs.apply_pr("目录一/示例笔记", "公式体检·坏公式",
                            [{"search": "$a^2+b^2=c^2$",
                              "replace": "$a^2+b^2=\\fracl{c}{2}$"}])
        try:
            prs.push_pr(rec4["id"])
            fails.append("[9] broken latex accepted by gate")
        except prs.KatexGateFail as e:
            assert e.fails and "\\fracl" in str(e), e
            assert git(root, "branch", "--list", rec4["branch"]), "gate must keep branch"
            assert prs.find_pr(rec4["id"])["status"] == "open", "gate must not mark pushed"
            assert "\\fracl" not in git(root, "show", f"main:content/{NOTE}"), "main polluted"
            print(f"[9] broken latex blocked, branch kept: {str(e)[:60]}…")

        # --- 10. stale snapshot but replayable → auto-rebase then push ------
        # (simulates the "two PRs on the same note, #1 merged first" case:
        # PR#3 was snapshotted before [8]'s merge, so its content_sha is stale,
        # but its search still occurs exactly once in the current text)
        rec5 = prs.apply_pr("目录一/示例笔记", "重放成功路径",
                            [{"search": "# 示例（修订）", "replace": "# 示例（修订·定稿）"}])
        target.write_text(
            "# 示例（修订）\n\n原本的结论是错的：勾股定理适用于所有三角形。\n\n"
            "补充：这里的“所有三角形”指勾股定理适用范围的前置表述。\n",
            encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "upstream edit lands before pr5 pushes")
        out5 = prs.push_pr(rec5["id"])
        cur = target.read_text(encoding="utf-8")
        assert "# 示例（修订·定稿）" in cur, "rebase did not apply the fix"
        assert "前置表述" in cur, "upstream edit lost!"
        assert not git(root, "branch", "--list", rec5["branch"]), "branch kept after rebase push"
        rec5b = prs.find_pr(rec5["id"])
        assert rec5b["status"] == "pushed" and rec5b.get("rebased"), rec5b
        print(f"[10] auto-rebase + push ok (merge={out5['merge_sha']})")

        # --- 11. stale snapshot, search no longer present → refused ---------
        rec6 = prs.apply_pr("目录一/示例笔记", "重放失败路径",
                            [{"search": "勾股定理适用于所有三角形",
                              "replace": "勾股定理适用于直角三角形"}])
        target.write_text("# 示例（修订·定稿）\n\n这一段整段被上游重写了，原句没了。\n",
                          encoding="utf-8")
        git(root, "add", ".")
        git(root, "commit", "-m", "upstream rewrite kills the anchor")
        try:
            prs.push_pr(rec6["id"])
            fails.append("[11] unreplayable stale push was accepted")
        except prs.PrError as e:
            assert "重放" in str(e) or "重新 suggest_pr" in str(e), e
            assert git(root, "branch", "--list", rec6["branch"]), "guard must keep branch"
            assert prs.find_pr(rec6["id"])["status"] == "open", "refusal must not mark pushed"
            print(f"[11] unreplayable stale rejected, branch kept: {str(e)[:50]}…")

        if fails:
            print("\nFAILED checks:")
            for f in fails:
                print("  ✗ " + f)
            return 1
        print("\nALL PR TESTS OK")
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
