# notemcp

独立本机 MCP 服务器（stdio），用于浏览/检索一套 Markdown 笔记库。与 notesite 完全解耦——只共享同一个 `content/` 目录，不 import 任何站点代码。

## 特性

- **倒排索引搜索**（`search_notes`）：沿用 notesite 早期"索引增强"的设计——分词 = 拉丁词 + 中日韩相邻双字（bigram），字段权重 标题×10 / 标签×8 / 路径×3 / 正文 tf 归一化，前缀展开（精确 ×1、前缀 ×0.45·len/term）。首次搜索懒构建（约 9s / 830 篇 · 24 万词），之后走内存缓存，毫秒级。
- **快速 grep**（`grep`）：纯关键词（无正则元字符）两阶段——先用倒排索引剪枝出候选文档，再扫每个文档的**预拆行数组 + 预降行副本**，全程不碰正则引擎；正则模式编译一次、只扫候选文档。
- **自动感知笔记变化**：最多每 30s（`NOTEMCP_REFRESH_SECS`）做一次轻量 stat 指纹检查，变了整体重建 Store 与索引。
- **修改时间来自 git 历史**：纯重命名（R100）不算编辑，归档不刷新时间；无 git 时回退文件 mtime。
- 其余工具：`list_dir`（递归目录树：单链目录合并一行、大目录折叠，可 `path=` 看子树/展开）/ `read_note`（行范围 + detail 整篇带 TOC 行号；正文默认不带行号，`line_numbers: true` 开启）/ `get_tags` / `recent_notes` / `suggest_pr` + `push`（勘误两步流：suggest_pr 校验 search 逐字唯一后应用到专属分支 `notemcp/<id>` 并返回标识——笔记原文与 main 此时不变；push(id) 合并上线，分支在临时 linked worktree 中构建，不碰主工作区。若提案后目标文件又被改动，push 会先把 search/replace 重放到当前文本（各 search 仍逐字唯一才成功，成功则在新 main 上自动重建分支继续上线，id 不变）；重放不了或合并冲突时拒绝并保留分支。push 前对合并后全文跑 KaTeX 体检（与站点渲染同一条链路：katex-fix skill → 站点引擎提取 + KaTeX 0.16.9 throwOnError），公式会渲染失败的提案拒绝上线并返回失败明细（行号/公式/错误），修正后重新 suggest_pr；检测器不可用时放行（尽力而为的护栏）。push 成功后自动执行 `scripts/deploy.sh` 部署 Vercel 生产（失败不回滚，返回提示手动补部署）。提案存 `src/notemcp/prs/YYYY-MM.jsonl`，gitignored）。

## 部署（本机 stdio，不上 Vercel）

```bash
cd notemcp
python3 -m venv .venv
.venv/bin/pip install -e .
# 测试
.venv/bin/python tests/e2e_stdio_test.py
```

## MCP 客户端配置

### 本机 stdio

```json
{
  "mcpServers": {
    "notemcp": {
      "command": "/root/note-site/notemcp/.venv/bin/notemcp",
      "args": [],
      "env": { "NOTEMCP_CONTENT_DIR": "/root/note-site/content" }
    }
  }
}
```

### 远程 HTTP（systemd 常驻，默认 0.0.0.0:8930）

```bash
systemctl enable --now notemcp-http.service   # 开机自启 + 立即启动
journalctl -u notemcp-http -f                 # 看日志
```

客户端连接（streamable HTTP，无状态，无需 session）：

```json
{
  "mcpServers": {
    "notemcp": {
      "type": "streamable-http",
      "url": "http://64.83.18.131:8930/mcp"
    }
  }
}
```

端口 / 绑定地址改 `notemcp-http.service` 里的 `--host/--port`（或 `NOTEMCP_HTTP_HOST/PORT`）。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `NOTEMCP_CONTENT_DIR` | 自动探测 | 笔记目录 |
| `NOTEMCP_MAX_READ_LINES` | 500 | read_note 单次硬上限 |
| `NOTEMCP_DEFAULT_READ_LINES` | 150 | read_note 默认窗口（end_line 不传时） |
| `NOTEMCP_MAX_GREP_MATCHES` | 100 | grep 硬上限 |
| `NOTEMCP_DEFAULT_GREP_MATCHES` | 20 | grep 默认显示匹配数 |
| `NOTEMCP_DEFAULT_CONTEXT_LINES` | 1 | grep 默认上下文行数 |
| `NOTEMCP_DEFAULT_SEARCH_LIMIT` / `NOTEMCP_MAX_SEARCH_LIMIT` | 12 / 50 | search_notes 条数 |
| `NOTEMCP_DEFAULT_RECENT` / `NOTEMCP_MAX_RECENT` | 10 / 50 | recent_notes 条数 |
| `NOTEMCP_REFRESH_SECS` | 30 | 语料变化检查最小间隔（秒） |
