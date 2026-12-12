"""Git diff parsing and symbol extraction for impact analysis."""
from __future__ import annotations

import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath

from codeindex.parser import Symbol, parse_file

from .models import ChangedFile, ChangedSymbol, ChangeType

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_INDEX_RE = re.compile(r"^index ([0-9a-f]+)\.\.([0-9a-f]+)")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
# The patch format _parse reads, pinned against user config: path prefixes, colour, external
# diff drivers, textconv filters, hunk merging, the diff algorithm, rename detection (on, with
# git's default candidate limit of 1000 so huge ranges cannot stall), file order, how submodule
# changes are shown and subdirectory-relative paths all change it. Binary detection is left to
# git: forcing text would push whole binaries through the diff. A modified file git deems
# binary therefore has no hunks and no changed symbols; added and deleted files are whole-file.
# quotepath on C-quotes every path with a byte outside printable ASCII, so paths survive the
# text decode byte-exact; full blob ids keep the content reads unambiguous.
_DIFF_ARGS = (
    "-c", "core.quotepath=true", "diff",
    "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
    "--diff-algorithm=myers", "-M", "-l1000", "-O/dev/null",
    "--submodule=short", "--ignore-submodules=none", "--no-relative",
    "--full-index", "--unified=0", "--inter-hunk-context=0",
)


def _take_quoted(s: str) -> tuple[str, str]:
    """Undo git's C-style quoting of the path that opens ``s``; return it and the text after it.

    Bytes that do not form UTF-8 come back as ``\\xNN`` escapes: such names cannot be written
    to the graph or printed as text, but their changes are still reported.
    """
    out, i = bytearray(), 1
    while s[i] != '"':
        if s[i] != "\\":
            out += s[i].encode()
            i += 1
        elif s[i + 1] in "0123":
            out.append(int(s[i + 1:i + 4], 8))
            i += 4
        else:
            out.append(_C_ESCAPES[s[i + 1]])
            i += 2
    return out.decode("utf-8", "backslashreplace"), s[i + 1:]


def _path(field: str) -> str:
    """A path as printed after ``rename to`` / ``copy to``: quoted when it needs to be."""
    return _take_quoted(field)[0] if field.startswith('"') else field


def _header_path(rest: str) -> str:
    """New-side path from the ``<a> <b>`` part of ``diff --git``, or "" when the two sides name
    different files (renames and copies — their ``rename to`` / ``copy to`` line names it)."""
    if rest.startswith('"'):
        a, tail = _take_quoted(rest)
        b = _take_quoted(tail[1:])[0] if tail.startswith(' "') else ""
    else:  # unquoted sides that name the same P read "a/P b/P", so split at the middle
        half = (len(rest) - 1) // 2
        a, b = rest[:half], rest[half + 1:]
    return b[2:] if a[:2] == "a/" and b[:2] == "b/" and a[2:] == b[2:] else ""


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
        return self._parse(self._git(*_DIFF_ARGS, old, new))

    def blobs(self, oids: list[str]) -> list[bytes | None]:
        """Content of each blob id — None where the repository has no such blob — read through a
        single ``git cat-file --batch`` so large diffs cost one process, not one per file."""
        if not oids:
            return []
        r = subprocess.run(
            ["git", "-C", str(self.repo_path), "cat-file", "--batch"],
            input="".join(f"{oid}\n" for oid in oids).encode(),
            capture_output=True, timeout=60,
        )
        if r.returncode != 0:
            raise RuntimeError(f"git cat-file --batch: {r.stderr.decode(errors='replace').strip()}")
        out, pos, contents = r.stdout, 0, []
        for _ in oids:
            eol = out.index(b"\n", pos)
            header = out[pos:eol].split()  # "<oid> <type> <size>", or "<oid> missing"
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
        for line in diff.split("\n"):
            if line.startswith("diff --git "):
                cur = ChangedFile(path=_header_path(line[len("diff --git "):]), change_type=ChangeType.MODIFIED)
                files.append(cur)
            elif cur is None:
                continue
            elif line.startswith("new file mode"):
                cur.change_type = ChangeType.ADDED
            elif line.startswith("deleted file mode"):
                cur.change_type = ChangeType.DELETED
            elif line.startswith(("rename from ", "copy from ")):
                cur.old_path = _path(line.split(" ", 2)[2])
            elif line.startswith(("rename to ", "copy to ")):
                cur.path = _path(line.split(" ", 2)[2])
            elif im := _INDEX_RE.match(line):
                cur.old_blob, cur.new_blob = (oid if oid.strip("0") else None for oid in im.groups())
            elif hm := _HUNK_RE.match(line):
                os, oc = int(hm.group(1)), int(hm.group(2) or 1)
                ns, nc = int(hm.group(3)), int(hm.group(4) or 1)
                if oc > 0:
                    cur.deleted_lines.append((os, os + oc - 1))
                if nc > 0:
                    cur.added_lines.append((ns, ns + nc - 1))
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

    def extract(self, files: list[ChangedFile]) -> list[ChangedSymbol]:
        wanted = {f.new_blob for f in files} | {
            f.old_blob for f in files if f.change_type == ChangeType.MODIFIED}
        oids = sorted(oid for oid in wanted if oid)
        content = dict(zip(oids, self._git.blobs(oids)))
        symbols: list[ChangedSymbol] = []
        for f in files:
            symbols.extend(self._from_file(f, content.get(f.new_blob), content.get(f.old_blob)))
        return symbols

    @staticmethod
    def _symbols_of(path: str, data: bytes | None) -> list[Symbol] | None:
        if data is None:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            # parse_file picks the language from the suffix alone
            fp = Path(tmp) / f"blob{PurePosixPath(path).suffix}"
            try:
                fp.write_bytes(data)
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
