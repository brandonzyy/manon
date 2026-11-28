#!/usr/bin/env python3
"""安装并校验本仓轻量 git 钩子。

强制校验在机外（GitHub Actions + master 分支保护，要求 tests 与 secrets 通过）；
本机钩子仅提供零依赖提交前快检（冲突标记与空白错误），保持本地提交无阻。

用法：
    python3 scripts/install-hooks.py          # 安装并校验
    python3 scripts/install-hooks.py --check  # 只检查是否已装且同源
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts" / "hooks"


def hooks_dir() -> Path:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    q = Path(out)
    return (q if q.is_absolute() else ROOT / q) / "hooks"


def _source_hooks() -> list[Path]:
    return sorted(p for p in SRC.iterdir() if p.is_file() and not p.name.startswith("."))


def check() -> int:
    dst_dir = hooks_dir()
    bad: list[str] = []
    sources = _source_hooks()
    if not sources:
        bad.append(f"{SRC} 下没有可安装的钩子")
    for src in sources:
        dst = dst_dir / src.name
        if not dst.exists():
            bad.append(f"{src.name} 没装")
        elif dst.read_bytes() != src.read_bytes():
            bad.append(f"{src.name} 与仓内这一版不一致")
        elif not os.access(dst, os.X_OK):
            bad.append(f"{src.name} 没有执行位 —— git 会安静地跳过它")
    for line in bad:
        print(f"  ❌ {line}")
    if not bad:
        print(f"  ✅ 轻量钩子已装且与仓内同源（{len(sources)} 个）")
    return 1 if bad else 0


def main() -> int:
    if "--check" in sys.argv[1:]:
        return check()

    dst_dir = hooks_dir()
    dst_dir.mkdir(parents=True, exist_ok=True)
    for src in _source_hooks():
        dst = dst_dir / src.name
        shutil.copyfile(src, dst)
        dst.chmod(0o755)
        print(f"装上 {src.name} → {dst}")
    return check()


if __name__ == "__main__":
    sys.exit(main())
