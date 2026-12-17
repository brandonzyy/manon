# Manon — CLAUDE.md

## 项目概述

Manon (马浓) 是纯本地的代码知识图谱引擎：把仓库解析成实体/关系图，落盘到项目
`.manon/` 目录，经 `manon-kg` CLI 供会话内查询（语义搜索、图遍历、影响分析、
LLM 多轮问答）。无服务器、无数据库服务、无 SaaS 依赖。公开仓，BSL-1.1。

## 项目结构

```
codeindex/       — 源码解析与语言探测（tree-sitter parser 装配）
core/            — AST 增量同步、脚本归属分类
matrixone_graph/ — 图构建、查询、影响分析、嵌入、健康度、CLI（manon-kg）
skills/          — 随仓发布的 skill：manon
scripts/         — 技能校验、钩子安装与发版脚本
tests/           — 单元与集成用例
```

## manon-kg CLI

入口：`<仓根>/manon-kg`（包装 venv 解释器，任意 cwd 可用）。在项目根目录运行：

```bash
~/manon/manon-kg sync          # 增量索引（SHA256 内容增量）→ <项目>/.manon/graph/
~/manon/manon-kg query "..."   # 语义搜索（需 embedding key）
~/manon/manon-kg deep-query "..." --max-rounds 2   # LLM 多轮图谱问答
~/manon/manon-kg graph SYM --direction both --depth 1   # 符号调用关系遍历
~/manon/manon-kg impact --commit HEAD                  # commit 级影响传播
~/manon/manon-kg health                                # 8 维健康度
~/manon/manon-kg status | clear
```

embedding：硬编码硅基流动 `BAAI/bge-m3`；key 经 `MANON_EMBEDDING_API_KEY` 注入
（sync/query 必需）。deep-query 的 LLM 硬编码 verispring `deepseek-flash`，key 经
`VERISPRING_API_KEY` 注入。所有网络调用带 4 次指数退避重试。sync 嵌入遇整批 400 时逐条
重发，仍被拒的条目按 20s 起、封顶 120s 逐轮退避重发至多 6 轮（硅基流动对合法输入也会间歇
回 400，且会粘在同一条上数分钟）；轮次耗尽仍被拒收，sync 连同批次、实体/分块 id、文件与
服务端响应报错退出，不跳过。

查询状态：当 `<项目>/.manon/graph/graph.json` 存在且成功执行 `query` / `deep-query` /
`graph` / `impact` / `health` 时，会在 `<项目>/.manon/last_query.json` 原子写入
`{"timestamp": <float>, "command": <str>}`（`clear` 时一并清理），供外部会话钩子判定
近期是否已查图谱。

## 门禁与质量验证

- **机外强制**：GitHub Actions（`.github/workflows/ci.yml`）+ `master` 分支保护。
  `master` 要求 `tests`（`scripts/check_skills.py` + `pytest tests/`）与 `secrets`
  （`gitleaks` 零基线密钥扫描）两项通过，且 `strict: true`。
- **本地提交轻快无阻**：本机 `pre-commit` 仅做零依赖冲突标记与空白错误快检，不跑重型工具链。
- **推 PR 前独立复核**：冷启动独立规范复核子 Agent（`independent-spec-review` +
  `spec_review_log.py`）对照全局《代码写作规范》《智能体工程规范》审全量差异。

```bash
python3 scripts/install-hooks.py          # 安装轻量 pre-commit 钩子
python3 scripts/install-hooks.py --check  # 检查本机钩子是否同源
python3 scripts/check_skills.py           # skills 装块覆盖 + 交叉引用校验
.venv/bin/python -m pytest tests/ -q      # 运行全量行为测试
```

## 历史注记

- v1.x 时代的 MCP 服务（`manon_mcp/`）与自建 SaaS 后端（`saas/`，R760 部署）已在
  v2.0.0 移除，git 历史（tag v1.7.1 及之前）保留全部实现与部署记录。
- Web 客户端在 `ed6eb5f` 移除。
- `/assurance`（含 `/dao`）、`core/contract_audit/` 与 L1 存量基线棘轮已退役移除。
