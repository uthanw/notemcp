"""MCP server for notemcp: stdio transport, tool list + dispatch."""

from __future__ import annotations

from mcp.server import Server
from mcp.types import TextContent, Tool

from .note_service import NoteService

server = Server("notemcp")
_svc = NoteService()


# ---------------------------------------------------------------------------
# handlers (async API over the sync service)
# ---------------------------------------------------------------------------

async def list_dir_handler(arguments: dict) -> str:
    from .formatters import format_note_not_found, format_tree

    path = (arguments.get("path") or "").strip() or None
    data = _svc.list_dir(path)
    if data is None:
        return format_note_not_found(f"dir:{path}", [])
    max_lines = arguments.get("max_lines")
    return format_tree(
        path or "",
        data["tree"],
        data["total"],
        data["version"],
        max_lines=int(max_lines) if max_lines else 250,
    )


async def search_notes_handler(arguments: dict) -> str:
    from .formatters import format_search

    q = (arguments.get("q") or "").strip()
    limit = arguments.get("limit")
    if not q:
        return "# search\nerror: q is required (empty q is not a search — use list_dir to browse)"
    results, truncated = _svc.search(q, int(limit) if limit is not None else None)
    return format_search(q, results, truncated)


async def read_note_handler(arguments: dict) -> str:
    from .config import settings
    from .formatters import format_note_not_found, format_read_note

    path = (arguments.get("path") or "").strip()
    if not path:
        return "# error: path is required"
    key = _svc.resolve(path)
    if not key:
        return format_note_not_found(path, _svc.suggestions(path))

    detail = bool(arguments.get("detail"))
    line_numbers = bool(arguments.get("line_numbers"))
    if detail:
        data = _svc.read_full(key)
        return format_read_note(
            key,
            data["title"],
            1,
            min(data["total_lines"], settings.max_read_lines),
            data["lines"],
            data["truncated"],
            data["total_lines"],
            toc=data["toc"],
            meta=data["meta"],
            line_numbers=line_numbers,
        )

    total_lines = _svc.read_lines(key, 1, 1)[2]
    start_line = int(arguments.get("start_line") or 1)
    end_line = arguments.get("end_line")
    end_line = int(end_line) if end_line else min(
        start_line + settings.default_read_lines - 1, total_lines
    )
    lines, truncated, total_lines = _svc.read_lines(key, start_line, end_line)
    if truncated:
        out = format_read_note(key, key.rsplit("/", 1)[-1], start_line, end_line,
                               lines, truncated, total_lines, line_numbers=line_numbers)
        out += f"\nnote: window capped at {settings.default_read_lines} lines — pass end_line to continue"
        return out
    return format_read_note(key, key.rsplit("/", 1)[-1], start_line, end_line, lines,
                            truncated, total_lines, line_numbers=line_numbers)


async def grep_handler(arguments: dict) -> str:
    from .config import settings
    from .formatters import format_grep, format_note_not_found

    pattern = (arguments.get("pattern") or "").strip()
    if not pattern:
        return "# error: pattern is required"
    path = arguments.get("path")
    context_lines = int(arguments.get("context_lines", settings.default_context_lines))
    max_matches = arguments.get("max_matches")

    total, results, cap = _svc.grep(
        pattern,
        path=(path or "").strip() or None,
        context_lines=max(0, context_lines),
        max_matches=int(max_matches) if max_matches is not None else None,
    )
    if total is None:
        return format_note_not_found(path, _svc.suggestions(path))
    return format_grep(pattern, path, results, total, cap)


async def get_tags_handler(arguments: dict) -> str:
    from .formatters import format_tags

    return format_tags(_svc.tags())


async def recent_notes_handler(arguments: dict) -> str:
    from .formatters import format_recent

    hours = arguments.get("hours")
    limit = arguments.get("limit")
    items = _svc.recent(
        hours=int(hours) if hours is not None else None,
        limit=int(limit) if limit is not None else None,
    )
    return format_recent(items, int(hours) if hours is not None else None)


async def suggest_pr_handler(arguments: dict) -> str:
    from .formatters import format_note_not_found, format_pr_accepted
    from .prs import PrError, apply_pr

    path = (arguments.get("path") or "").strip()
    if not path:
        return "# error: path is required"
    reason = (arguments.get("reason") or "").strip()
    if not reason:
        return "# error: reason is required（扼要说明勘误原因）"
    changes = arguments.get("changes") or []
    if not changes:
        return "# error: changes is required（search/replace 对列表）"

    key = _svc.resolve(path)
    if not key:
        return format_note_not_found(path, _svc.suggestions(path))

    try:
        rec = apply_pr(
            key,
            reason,
            [{"search": str(c.get("search", "")), "replace": str(c.get("replace", ""))} for c in changes],
        )
    except PrError as e:
        return f"# error: {e}"
    return format_pr_accepted(rec)


async def push_handler(arguments: dict) -> str:
    from .formatters import format_pr_pushed
    from .prs import KatexGateFail, PrError, push_pr

    pr_id = (arguments.get("id") or "").strip()
    if not pr_id:
        return "# error: id is required（suggest_pr 返回的提案标识）"
    try:
        out = push_pr(pr_id)
    except KatexGateFail as e:
        lines = [
            "# error: katex_gate_failed",
            f"id: {pr_id}",
            f"message: {e}",
            "",
            "fails[" + str(len(e.fails)) + "]{line,tex,error}:",
        ]
        for f in e.fails[:10]:
            lines.append(f"  {f.get('line')},{f.get('tex', '')[:50]},{f.get('error', '')[:90]}")
        lines.append("")
        lines.append("next: 修正 replace 文本后重新 suggest_pr（旧 id 作废，以新 id 为准）")
        return "\n".join(lines)
    except PrError as e:
        return f"# error: {e}"
    return format_pr_pushed(out["rec"], out["merge_sha"],
                            out.get("deployed", True), out.get("deploy_msg", ""))


HANDLERS = {
    "list_dir": list_dir_handler,
    "search_notes": search_notes_handler,
    "read_note": read_note_handler,
    "grep": grep_handler,
    "get_tags": get_tags_handler,
    "recent_notes": recent_notes_handler,
    "suggest_pr": suggest_pr_handler,
    "push": push_handler,
}


# ---------------------------------------------------------------------------
# tool definitions
# ---------------------------------------------------------------------------

TOOLS = [
    Tool(
        name="list_dir",
        description="""列目录树：递归展示 path 下的目录与笔记，每个目录带递归笔记总数和最后修改时间。

调用时机：
- 对话开始时，了解笔记库整体结构
- 相当于逐层 ls，一层调用就能看到深层结构
- 需要浏览目录层级、确认某类笔记放在哪里

折叠规则：
- 单链目录（每层只有一个子目录）合并成一行 a/b/c/
- 笔记数 ≤12 的目录直接列出文件名；更大的目录只显示总数
- path 可传入子目录只看局部树（展开被折叠的目录），如 '考研政治-专题精讲'

注意：
- 轻量调用，不含正文内容
- 找到目标后用 search_notes / grep / read_note 深入""",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "【可选】只展示该子目录的树，如 '考研政治-专题精讲'",
                },
                "max_lines": {
                    "type": "integer",
                    "default": 250,
                    "description": "【可选】输出行数上限，默认 250",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="search_notes",
        description="""全库搜索笔记（倒排索引：拉丁词 + 中日韩双字 bigram），按相关度+最近修改排序，支持 #标签 过滤。

调用时机：
- 用户问"有没有关于 xxx 的笔记"时
- 需要按主题定位笔记时

推荐后续调用：
- read_note：根据搜索结果的路径读取完整内容
- grep：在命中笔记内精确定位关键词行号

注意：
- q 支持 '#标签 词' 语法：'#对立统一' 只搜带该标签的笔记
- 多个词是 AND 关系
- 首次调用会懒构建倒排索引（数秒），之后走缓存，速度极快
- 标题命中权重最高，其次标签、路径、正文""",
        inputSchema={
            "type": "object",
            "properties": {
                "q": {
                    "type": "string",
                    "description": "搜索词，如 '对立统一' 或 '#选择题 关键词'",
                },
                "limit": {
                    "type": "integer",
                    "default": 12,
                    "description": "【可选】返回条数，默认 12，最大 50",
                },
            },
            "required": ["q"],
        },
    ),
    Tool(
        name="read_note",
        description="""读取一篇笔记的原文，支持行号范围和整篇模式。

两种使用模式：
1. 范围模式（默认）：传 path，可选 start_line/end_line，读取指定行范围（默认窗口 150 行）
2. 整篇模式（传 detail=true）：返回整篇笔记 + 目录（TOC，带行号）+ 元信息

调用时机：
- 通过 search_notes / grep / list_dir 定位到笔记后，读取原文
- detail=true 用于先看目录再决定精读哪些行

注意：
- path 是不含 .md 后缀的笔记路径，如 '考研政治-专题精讲/对立统一万能框架'
- 路径容错：可带 .md 后缀、大小写不敏感、支持只给文件名
- 默认窗口 150 行，超长笔记会截断并提示继续；单次硬上限 500 行
- 正文默认不带行号前缀；line_numbers=true 可开启（续读/引用时用），行号从 1 开始
- 建议先 detail=true 看目录，再按行号精读，避免读太多无关内容""",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "笔记路径（不含 .md 也可），如 '考研政治-专题精讲/对立统一万能框架'",
                },
                "start_line": {
                    "type": "integer",
                    "description": "【可选·范围模式】起始行号（包含），从 1 开始，默认 1",
                },
                "end_line": {
                    "type": "integer",
                    "description": "【可选·范围模式】结束行号（包含），不传则默认读 150 行窗口",
                },
                "detail": {
                    "type": "boolean",
                    "default": False,
                    "description": "【可选】整篇模式：返回全文（≤500 行）+ TOC + 元信息",
                },
                "line_numbers": {
                    "type": "boolean",
                    "default": False,
                    "description": "【可选】正文每行加 '行号| ' 前缀，默认不加；需要按行号续读/引用原文时再开（TOC 与截断提示里的行号不受影响）",
                },
            },
            "required": ["path"],
        },
    ),
    Tool(
        name="grep",
        description="""在笔记中搜索关键词，返回匹配行及上下文。支持正则表达式，大小写不敏感。

调用时机：
- 用户问"xxx在哪里""讲讲xxx"时，定位内容位置
- 需要查找某个概念/术语在哪些笔记中出现时

推荐后续调用：
- read_note：根据搜索结果的行号读取完整段落

注意：
- 支持正则语法，如 "极限|连续|间断" 可同时搜索多个关键词
- 纯关键词（无正则元字符）走快速通道：先用倒排索引剪枝再扫预降行数组，全库秒回
- path 不传时搜索整个笔记库；传笔记路径或目录路径时只搜该范围
- 默认显示 20 个匹配、上下文各 1 行（省 token）；要更全的结果传 max_matches / context_lines""",
        inputSchema={
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "搜索关键词（支持正则，如 '极限|连续|间断'），大小写不敏感",
                },
                "path": {
                    "type": "string",
                    "description": "【可选】笔记路径或目录路径。不填则搜索全库",
                },
                "context_lines": {
                    "type": "integer",
                    "default": 1,
                    "description": "【可选】上下文行数，默认 1；要更宽的上下文传 2-3",
                },
                "max_matches": {
                    "type": "integer",
                    "default": 20,
                    "description": "【可选】显示匹配数上限，默认 20，最大 100；宽泛 pattern 先用默认，不够再加",
                },
            },
            "required": ["pattern"],
        },
    ),
    Tool(
        name="get_tags",
        description="""获取全库标签表及每个标签的笔记数量。

调用时机：
- 想按标签体系浏览笔记时
- 准备用 search_notes 的 '#标签' 过滤前，先确认标签名

推荐后续调用：
- search_notes：用 '#标签名' 过滤搜索""",
        inputSchema={"type": "object", "properties": {}, "required": []},
    ),
    Tool(
        name="recent_notes",
        description="""按最后修改时间列出最近更新的笔记。

调用时机：
- 用户问"最近在学/写了什么"时
- 需要了解笔记库最新动态时

注意：
- 时间来自 git 提交记录（文件最后变更时间）
- 默认 10 条，hours 不传则不限时间，只按新到旧排序""",
        inputSchema={
            "type": "object",
            "properties": {
                "hours": {
                    "type": "number",
                    "description": "【可选】只看最近 N 小时内修改的笔记，如 24",
                },
                "limit": {
                    "type": "integer",
                    "default": 10,
                    "description": "【可选】返回条数，默认 10，最大 50",
                },
            },
            "required": [],
        },
    ),
    Tool(
        name="suggest_pr",
        description="""提交笔记勘误提案（search/replace 形式）：校验后应用到专属分支 notemcp/<id>，返回 id。

调用时机：
- 发现笔记内容有误（公式错、答案错、概念混淆、错别字等）时
- 用户明确要求修正某篇笔记时

参数要点：
- changes 是 search/replace 对列表：search 必须逐字复制笔记原文（含缩进与标点），
  且在原文中唯一（否则被拒）；replace 是修正后的完整替换文本
- 一处修改一个 change 对，多处修改放在同一调用的 changes 数组里
- reason 扼要说明勘误原因（错在哪、依据是什么）

流程与注意：
- 提案通过后应用到分支 notemcp/<id>，笔记原文与 main 此时不变
- 返回的 id 是后续 push(id) 上线的唯一凭证
- path 需指向已存在的笔记，建议从 grep/read_note 的结果中取""",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "笔记路径（不含 .md 也可），如 '考研政治-专题精讲/对立统一万能框架'",
                },
                "reason": {
                    "type": "string",
                    "description": "扼要勘误原因，如 '第3步求导符号错误，tan的导数应为sec²'",
                },
                "changes": {
                    "type": "array",
                    "description": "search/replace 修改对列表，search 逐字取自原文且必须唯一",
                    "items": {
                        "type": "object",
                        "properties": {
                            "search": {"type": "string", "description": "原文中要替换的精确文本（必须逐字唯一）"},
                            "replace": {"type": "string", "description": "替换后的文本"},
                        },
                        "required": ["search", "replace"],
                    },
                },
            },
            "required": ["path", "reason", "changes"],
        },
    ),
    Tool(
        name="push",
        description="""把 suggest_pr 的勘误提案上线：合并分支进 main 并推送到远端（触发站点部署）。

调用时机：
- suggest_pr 应用成功、（人工/用户）确认修改无误后
- 用户说"推上去/上线/应用那个修正"时

参数要点：
- id：suggest_pr 返回的提案标识（12 位）

注意：
- push 前会校验目标笔记状态：若提案后文件又有改动，会先尝试把 search/replace
  重放到当前文本上（各 search 仍逐字唯一才能成功，成功则自动在新基点上重建分支
  继续 push）；重放不了（上下文被改/删除）才拒绝并保留分支，请重新提案
- push 前对「合并后的全文」跑 KaTeX 体检（与站点渲染同口径）：公式会渲染失败的
  提案被拒绝上线，返回失败明细——修正 replace 后重新 suggest_pr
- push 成功后分支删除、提案标记为已上线，不可重复 push
- push 成功后自动执行 scripts/deploy.sh 部署 Vercel 生产环境（耗时约 1-2 分钟，
  push 调用会等它完成）；部署失败不影响上线，返回里会提示手动补部署
- push 直接公开上线，请在用户确认后再调用""",
        inputSchema={
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "suggest_pr 返回的提案标识，如 'a1b2c3d4e5f6'",
                },
            },
            "required": ["id"],
        },
    ),
]


@server.list_tools()
async def list_tools() -> list[Tool]:
    return TOOLS


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    handler = HANDLERS.get(name)
    if not handler:
        return [TextContent(type="text", text=f"❌ Unknown tool: {name}")]
    try:
        result = await handler(arguments)
        return [TextContent(type="text", text=result)]
    except Exception as e:
        return [TextContent(type="text", text=f"❌ Error: {e}")]


async def run_stdio() -> None:
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())
