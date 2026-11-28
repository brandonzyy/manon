# Manon 开源清单（纯本地版）

## ✅ 已符合开源标准

1. **敏感信息管理**
   - ✅ API keys 经环境变量注入（`MANON_EMBEDDING_API_KEY` / `VERISPRING_API_KEY`）
   - ✅ 仓库内无硬编码密钥；CI 运行 `gitleaks` 零基线密钥扫描
2. **许可**
   - ✅ BSL-1.1，LICENSE 文件在位
3. **文档与现实一致**
   - ✅ README / README_CN / CLAUDE.md / docs/PRODUCT.md 均为纯本地定位
   - ✅ 过时的 ARCHITECTURE/DEPLOYMENT 已删除
4. **门禁**
   - ✅ GitHub Actions（`tests`：skills 校验 + pytest 行为测试；`secrets`：gitleaks）+ `master` 分支保护
5. **安装体验**
   - ✅ `./install.sh` 一条命令完成 venv + 依赖 + `manon-kg` 包装器

## 纯本地改造与瘦身记录

- v2.0.0 删除：`manon_mcp/`（MCP 服务）、`saas/`（自建后端）、R760 部署脚本、docker-compose、e2e/管理类/配额类测试、过时架构文档。
- 门禁瘦身删除：`skills/assurance/`（含 `/dao`）、`core/contract_audit/` 与 `.manon-contract.yaml`、L1 存量基线棘轮与重型本地钩子。
- 保留：`codeindex` / `core` / `matrixone_graph` / `skills/manon` / `scripts` / `tests`；查询能力全落 `manon-kg` CLI。
