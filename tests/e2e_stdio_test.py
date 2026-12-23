#!/usr/bin/env python3
"""End-to-end stdio test for notemcp: initialize handshake + every tool."""
import json
import subprocess
import sys
import time
from pathlib import Path

PROC = ["/root/note-site/notemcp/.venv/bin/notemcp"]

req_id = [0]


def send(proc, method, params=None):
    req_id[0] += 1
    msg = {"jsonrpc": "2.0", "id": req_id[0], "method": method}
    if params is not None:
        msg["params"] = params
    data = json.dumps(msg, ensure_ascii=False)
    proc.stdin.write(data + "\n")
    proc.stdin.flush()
    return req_id[0]


def recv_until(proc, want_id):
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("EOF from server")
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("id") == want_id:
            return msg


def call(proc, name, args=None):
    """Send tools/call, return (result text, elapsed seconds)."""
    t0 = time.time()
    rid = send(proc, "tools/call", {"name": name, "arguments": args or {}})
    resp = recv_until(proc, rid)
    dt = time.time() - t0
    if "error" in resp:
        return f"!! JSON-RPC error: {resp['error']}", dt
    return resp["result"]["content"][0]["text"], dt


def head(text, n=8):
    lines = text.splitlines()
    shown = lines[:n]
    tail = f"\n  ... (+{len(lines) - n} more lines)" if len(lines) > n else ""
    return "\n".join(shown) + tail


def main():
    proc = subprocess.Popen(
        PROC,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd="/root/note-site",
    )
    ok = True
    try:
        # 1) initialize handshake
        rid = send(proc, "initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "e2e-test", "version": "0.0.1"},
        })
        init = recv_until(proc, rid)
        info = init["result"]["serverInfo"]
        print(f"[init] server={info['name']} v{info['version']}")
        send(proc, "notifications/initialized")

        # 2) tools/list
        rid = send(proc, "tools/list")
        tools = recv_until(proc, rid)["result"]["tools"]
        print(f"[tools/list] {len(tools)} tools: {', '.join(t['name'] for t in tools)}")

        # 3) exercise every tool
        print("\n=== list_dir (root tree) ===")
        out, dt = call(proc, "list_dir")
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== list_dir subtree (考研政治-专题精讲) ===")
        out, dt = call(proc, "list_dir", {"path": "考研政治-专题精讲"})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== search_notes (对立统一) — first call builds the index ===")
        out, dt = call(proc, "search_notes", {"q": "对立统一", "limit": 5})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== search_notes (对立统一) — warm cache ===")
        out, dt = call(proc, "search_notes", {"q": "对立统一", "limit": 5})
        print(head(out, 3))
        print(f"({dt:.2f}s)  <-- should be near-instant")

        print("\n=== read_note (range mode) ===")
        out, dt = call(proc, "read_note", {
            "path": "考研政治-专题精讲/大纲_考研政治选择题关键词体系",
            "start_line": 1, "end_line": 6,
        })
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== read_note (detail=true, head only) ===")
        out, dt = call(proc, "read_note", {
            "path": "考研政治-专题精讲/大纲_考研政治选择题关键词体系", "detail": True,
        })
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== read_note (bad path → suggestions) ===")
        out, dt = call(proc, "read_note", {"path": "考研政治-专题精讲/不存在笔记xx"})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== grep plain keyword, whole corpus (fast path) ===")
        out, dt = call(proc, "grep", {"pattern": "对立统一规律", "max_matches": 5})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== grep regex, single note ===")
        out, dt = call(proc, "grep", {
            "pattern": "矛盾",
            "path": "考研政治-专题精讲/大纲_考研政治选择题关键词体系",
            "max_matches": 5,
        })
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== grep regex alternation across corpus ===")
        out, dt = call(proc, "grep", {"pattern": "驻点|极值", "max_matches": 6})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== get_tags ===")
        out, dt = call(proc, "get_tags")
        print(head(out, 4))
        print(f"({dt:.2f}s)")

        print("\n=== recent_notes ===")
        out, dt = call(proc, "recent_notes", {"limit": 6})
        print(head(out))
        print(f"({dt:.2f}s)")

        print("\n=== suggest_pr (apply to branch) ===")
        out, dt = call(proc, "suggest_pr", {
            "path": "考研政治-专题精讲/大纲_考研政治选择题关键词体系",
            "reason": "e2e 测试提案：仅验证分支应用链路，测试后即清理",
            "changes": [{"search": "素材范围：**20 篇笔记 / 609 KB**",
                          "replace": "素材范围：**20 篇笔记 / 609 KB**（e2e 校验）"}],
        })
        print(head(out))
        print(f"({dt:.2f}s)")
        # extract branch name and clean up (branch + JSONL record) so the
        # e2e run leaves no residue in the real repo
        import re as _re
        m = _re.search(r"^branch: (\S+)", out, _re.M)
        if m:
            br = m.group(1)
            subprocess.run(["git", "-C", "/root/note-site", "branch", "-D", br],
                           capture_output=True)
            prs_dir = Path("/root/note-site/notemcp/src/notemcp/prs")
            for jl in prs_dir.glob("*.jsonl"):
                kept = [l for l in jl.read_text(encoding="utf-8").splitlines()
                        if l.strip() and br not in l]
                jl.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            print(f"[cleanup] deleted test branch {br} + its JSONL record")

        print("\n=== push (bad id → error) ===")
        out, dt = call(proc, "push", {"id": "000000000000"})
        print(head(out, 3))
        print(f"({dt:.2f}s)")

        print("\nALL TOOLS OK")
    except Exception as e:
        ok = False
        print(f"\nFAILED: {e}")
        raise
    finally:
        proc.stdin.close()
        proc.terminate()
        err = proc.stderr.read()
        if err.strip():
            print("\n[server stderr]\n" + err[-1500:], file=sys.stderr)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
