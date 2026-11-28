# Contributing to Manon

## Welcome

Thanks for your interest in contributing to Manon! This guide will help you get started.

## Development Setup

```bash
# Fork and clone
git clone https://github.com/YOUR_USERNAME/manon.git
cd manon

# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install runtime and test dependencies
pip install -r requirements.txt pytest pytest-asyncio

# Install lightweight pre-commit hook
python3 scripts/install-hooks.py
```

## Project Structure

```
codeindex/       - Tree-sitter parsing and language detection
core/            - Incremental AST sync and script classification
matrixone_graph/ - Graph build, vector index, query pipeline, CLI (manon-kg)
skills/          - Bundled skill (manon)
scripts/         - Skill invariant checks, hook installer, release helpers
tests/           - Unit and integration tests
docs/            - Documentation
```

## Making Changes

### 1. Create a Branch

```bash
git checkout -b feat/your-feature-name
# or
git checkout -b fix/bug-description
```

### 2. Code Style

- Follow PEP 8 for Python code
- Use type hints where possible
- Add docstrings for public functions
- Keep functions focused and small

### 3. Testing

```bash
python3 scripts/check_skills.py
.venv/bin/python -m pytest tests/ -q
```

### 4. Commit Messages

Use clear, descriptive commit messages:

```
feat: add TypeScript import resolution
fix: correct language detection for .mjs files
docs: update product guide
refactor: simplify AST sync logic
```

## Pull Request Process

1. **Update documentation** if you changed CLI options or behavior
2. **Run tests and skill checks** locally before pushing
3. **Update CHANGELOG.md** for release-worthy changes
4. **Submit PR** targeting `master` with a clear description of what and why

## License

By contributing, you agree that your contributions will be licensed under the BSL-1.1 License (see `LICENSE`).

## Release Checklist

- [ ] `VERSION` 与 `CHANGELOG.md` 新条目同改
- [ ] **版本表加行时 README / README_CN 的 skill 章节必须同改**——判例见
      `docs/incidents/2026-08-27-readme-skills-stale-three-versions.md`
- [ ] `python3 scripts/check_skills.py && .venv/bin/python -m pytest tests/ -q` 本机全绿再推（CI 跑同一套检查与 gitleaks 密钥扫描）
