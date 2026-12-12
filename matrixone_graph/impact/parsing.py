"""Git diff parsing and symbol extraction for impact analysis."""
from __future__ import annotations

import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath

from codeindex.parser import Symbol, parse_file

from .models import ChangedFile, ChangedSymbol, ChangeType

_FILE_RE = re.compile(r"^diff --git a/(.+) b/(.+)$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class GitDiffParser:
    """Parse git diff output into ChangedFile objects."""

    def __init__(self, repo_path: Path = Path(".")) -> None:
        self.repo_path = repo_path

    def _git(self, *args: str) -> str:
        # Diff bodies carry file content in whatever encoding the repo uses; only paths and
        # hunk headers are read, so undecodable bytes are replaced rather than fatal.
        r = subprocess.run(
            ["git", "-C", str(self.repo_path), *args],
            capture_output=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
        return r.stdout

    def _rev(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").strip()

    def commit_range(self, commit: str = "HEAD") -> tuple[str, str]:
        """(parent, commit) as full SHAs — the two sides of a single commit's diff."""
        return self._rev(f"{commit}~1"), self._rev(commit)

    def branch_range(self, base: str) -> tuple[str, str]:
        """(merge-base, HEAD) as full SHAs — the two sides ``git diff base...HEAD`` compares."""
        head = self._rev("HEAD")
        return self._git("merge-base", self._rev(base), head).strip(), head

    def diff(self, old: str, new: str) -> list[ChangedFile]:
        # quotepath off: non-ASCII paths come out verbatim instead of as quoted octal escapes
        return self._parse(self._git("-c", "core.quotepath=false", "diff", old, new, "--unified=0"))

    def blobs(self, specs: list[tuple[str, str]]) -> list[bytes | None]:
        """Content of each ``(rev, path)`` — None where that revision has no such file — read
        through a single ``git cat-file --batch`` so large diffs cost one process, not one per file."""
        if not specs:
            return []
        r = subprocess.run(
            ["git", "-C", str(self.repo_path), "cat-file", "--batch"],
            input="".join(f"{rev}:{path}\n" for rev, path in specs).encode(),
            capture_output=True, timeout=60,
        )
        if r.returncode != 0:
            raise RuntimeError(f"git cat-file --batch: {r.stderr.decode(errors='replace').strip()}")
        out, pos, contents = r.stdout, 0, []
        for _ in specs:
            eol = out.index(b"\n", pos)
            header = out[pos:eol].split()  # "<oid> <type> <size>", or "<spec> missing|ambiguous"
            pos = eol + 1
            if len(header) == 3 and header[2].isdigit():
                end = pos + int(header[2])
                contents.append(out[pos:end] if header[1] == b"blob" else None)
                pos = end + 1
            else:
                contents.append(None)
        return contents

    def current_commit(self) -> str:
        return self._git("rev-parse", "--short", "HEAD").strip()

    def _parse(self, diff: str) -> list[ChangedFile]:
        files: list[ChangedFile] = []
        cur: ChangedFile | None = None
        is_new = is_del = False
        for line in diff.split("\n"):
            if line.startswith("diff --git "):
                if cur:
                    files.append(cur)
                # a path git still quotes (control characters, quotes, backslashes) is skipped,
                # so its hunks cannot fall into the previous file
                m = _FILE_RE.match(line)
                cur = (ChangedFile(path=m.group(2), change_type=ChangeType.MODIFIED, old_path=m.group(1))
                       if m else None)
                is_new = is_del = False
                continue
            if cur:
                if line.startswith("new file"):
                    is_new = True
                    cur.change_type = ChangeType.ADDED
                    continue
                if line.startswith("deleted file"):
                    is_del = True
                    cur.change_type = ChangeType.DELETED
                    continue
            hm = _HUNK_RE.match(line)
            if hm and cur:
                os, oc = int(hm.group(1)), int(hm.group(2) or 1)
                ns, nc = int(hm.group(3)), int(hm.group(4) or 1)
                if oc > 0 and not is_new:
                    cur.deleted_lines.append((os, os + oc - 1))
                if nc > 0 and not is_del:
                    cur.added_lines.append((ns, ns + nc - 1))
        if cur:
            files.append(cur)
        return files


def _overlap(sym: Symbol, ranges: list[tuple[int, int]]) -> int:
    """Number of lines in ``ranges`` that fall inside ``sym``."""
    return sum(
        min(sym.line_end, end) - max(sym.line_start, start) + 1
        for start, end in ranges if sym.line_start <= end and start <= sym.line_end
    )


class ChangedSymbolExtractor:
    """Map diff hunks to code symbols, reading each side of the diff at its own revision.

    Added lines are numbered in the new revision and deleted lines in the old one, so each is
    matched against the symbols parsed from that revision's content — never the working tree,
    which may hold neither.
    """

    def __init__(self, git: GitDiffParser) -> None:
        self._git = git

    def extract(self, files: list[ChangedFile], old_rev: str, new_rev: str) -> list[ChangedSymbol]:
        specs: list[tuple[str, str]] = []
        for f in files:
            if f.change_type != ChangeType.DELETED:
                specs.append((new_rev, f.path))
            if f.change_type == ChangeType.MODIFIED:
                specs.append((old_rev, f.old_path))
        content = dict(zip(specs, self._git.blobs(specs)))
        symbols: list[ChangedSymbol] = []
        for f in files:
            symbols.extend(self._from_file(
                f, content.get((new_rev, f.path)), content.get((old_rev, f.old_path)),
            ))
        return symbols

    @staticmethod
    def _symbols_of(path: str, data: bytes | None) -> list[Symbol] | None:
        if data is None:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            # parse_file picks the language from the file name, so keep it
            fp = Path(tmp) / PurePosixPath(path).name
            fp.write_bytes(data)
            try:
                pr = parse_file(fp)
            except Exception:
                return None
        return None if pr.error else pr.symbols

    def _from_file(
        self, cf: ChangedFile, new_data: bytes | None, old_data: bytes | None,
    ) -> list[ChangedSymbol]:
        if cf.change_type == ChangeType.DELETED:
            return [ChangedSymbol(
                name=f"<deleted:{Path(cf.path).stem}>",
                file=cf.path, change_type=ChangeType.DELETED,
            )]
        new_syms = self._symbols_of(cf.path, new_data)
        if new_syms is None:
            return []
        if cf.change_type == ChangeType.ADDED:
            return [
                ChangedSymbol(
                    name=s.name, file=cf.path, change_type=ChangeType.ADDED,
                    line_start=s.line_start, line_end=s.line_end,
                    lines_changed=s.line_end - s.line_start + 1,
                )
                for s in new_syms
            ]
        # MODIFIED — an old side that is not parseable code (e.g. renamed from .txt) has no symbols
        old_syms = self._symbols_of(cf.old_path, old_data) or []
        deleted_in: Counter[str] = Counter()
        for s in old_syms:
            deleted_in[s.name] += _overlap(s, cf.deleted_lines)
        old_names = {s.name for s in old_syms}
        new_names = {s.name for s in new_syms}
        result: list[ChangedSymbol] = []
        for s in new_syms:
            changed = _overlap(s, cf.added_lines) + deleted_in[s.name]
            if changed:
                result.append(ChangedSymbol(
                    name=s.name, file=cf.path,
                    change_type=ChangeType.MODIFIED if s.name in old_names else ChangeType.ADDED,
                    line_start=s.line_start, line_end=s.line_end, lines_changed=changed,
                ))
        for s in old_syms:
            changed = _overlap(s, cf.deleted_lines)
            if changed and s.name not in new_names:
                result.append(ChangedSymbol(
                    name=s.name, file=cf.path, change_type=ChangeType.DELETED,
                    line_start=s.line_start, line_end=s.line_end, lines_changed=changed,
                ))
        return result
