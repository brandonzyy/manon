#!/usr/bin/env python3
"""skills/ 的两条不变量 —— 每次改 skill 或 install.sh 之后跑一次。

    python3 scripts/check_skills.py        # 退出码 0 通过 / 1 不通过

1. install.sh 的装块必须覆盖 skill 的每一个文件，且不得拷贝磁盘上不存在的目录。
2. skill 内的 `/name` 交叉引用必须指向本仓真实存在的 skill。
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
INSTALLERS = {
    "install.sh": (ROOT / "install.sh").read_text(encoding="utf-8"),
}
names = sorted(p.name for p in SKILLS.iterdir() if p.is_dir())
bad = []

if not names:
    print("❌ skills/ 下一个目录都没有——解析失败必须报错，不能报成「没有问题」")
    sys.exit(1)


def _pat(n: str, rel: pathlib.PurePosixPath) -> str | None:
    """一个文件在 install.sh 里应有的 cp 模式；目录层不认识返回 None。"""
    if str(rel) == "SKILL.md":
        return f'skills/{n}/SKILL.md"'
    if rel.parts[0] == "references":
        return f'skills/{n}/references/"*.md'
    if rel.parts[0] == "scripts":
        return f'skills/{n}/scripts/"*.py'
    if rel.parts[0] == "tests":
        return f'skills/{n}/tests/"*.py'
    return None


# 不变量 1：安装脚本的装块覆盖每个文件，且不引用不存在的子目录
for installer, text in INSTALLERS.items():
    for n in names:
        d = SKILLS / n
        for f in (f for f in d.rglob("*") if f.is_file() and "__pycache__" not in str(f)):
            rel = f.relative_to(d)
            pat = _pat(n, rel)
            if pat is None:
                bad.append(f"{n}/{rel}: 不认识的目录层（只支持 references/ scripts/ tests/）")
                continue
            if pat not in text:
                bad.append(f"{installer}: {n}/{rel} 没有对应的 cp（缺 {pat}）")
        for kind, sh_pat in (
            ("references", f'skills/{n}/references/"*.md'),
            ("scripts", f'skills/{n}/scripts/"*.py'),
            ("tests", f'skills/{n}/tests/"*.py'),
        ):
            if sh_pat in text and not (d / kind).is_dir():
                bad.append(f"{installer}: {n} 要装 {kind}/ 但磁盘上没有 → cp 会报错")

# 不变量 2：交叉引用不悬空
# 文件系统根目录在反引号里恒为路径，不是 skill 引用
FS_ROOTS = {"var", "tmp", "usr", "opt", "etc", "bin", "dev", "srv", "mnt", "home", "root", "private"}
for n in names:
    for f in (f for f in (SKILLS / n).rglob("*") if f.suffix in (".md", ".py")):
        for m in re.finditer(r"`/([a-z][a-z0-9-]{2,})`", f.read_text(encoding="utf-8")):
            ref = m.group(1)
            if ref in names or ref in FS_ROOTS:
                continue
            bad.append(f"{n}/{f.relative_to(SKILLS / n)}: 引用 /{ref}，本仓没有这个 skill")

print(f"检查 {len(names)} 个 skill：{' '.join(names)}")
for b in sorted(set(bad)):
    print("  ❌", b)
print("  ✅ 装块覆盖完整，交叉引用无悬空" if not bad else f"\n{len(set(bad))} 处不成立")
sys.exit(1 if bad else 0)
