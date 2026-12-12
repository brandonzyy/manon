"""Tests for matrixone_graph/cli.py CLI commands."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import CliRunner

from matrixone_graph.cli import LAST_QUERY_FILE, MANON_DIR, _get_embedding_url, kg, record_query
from matrixone_graph.store import Chunk, CodeGraph, Entity, Relation, VectorIndex


def _clean_git_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["HOME"] = str(home)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_AUTHOR_NAME"] = "test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    return env


def _seed_graph(root: Path, *, with_vectors: bool = False) -> Path:
    kg_dir = root / MANON_DIR / "graph"
    kg_dir.mkdir(parents=True, exist_ok=True)
    g = CodeGraph()
    g.add_entity(
        Entity(id="mod.foo", name="foo", kind="function", file_path="mod.py", line_start=1, line_end=2)
    )
    g.add_entity(
        Entity(id="mod.bar", name="bar", kind="function", file_path="mod.py", line_start=4, line_end=5)
    )
    g.save(kg_dir / "graph.json")
    if with_vectors:
        vi = VectorIndex()
        vi.add_entity_vectors(["mod.foo", "mod.bar"], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        vi.add_chunk_vectors(["mod.foo", "mod.bar"], [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        vi.save(kg_dir / "vectors.npz")
        c1 = Chunk(id="mod.foo", content="def foo(): pass", file_path="mod.py", line_start=1, line_end=2, symbol_name="foo")
        c2 = Chunk(id="mod.bar", content="def bar(): pass", file_path="mod.py", line_start=4, line_end=5, symbol_name="bar")
        (kg_dir / "chunks.json").write_text(
            json.dumps({c1.id: c1.to_dict(), c2.id: c2.to_dict()}),
            encoding="utf-8",
        )
        (kg_dir / "meta.json").write_text(
            json.dumps({"vectors": "embedded", "hashes": {"mod.py": "abc"}}),
            encoding="utf-8",
        )
    return kg_dir


class TestGetEmbeddingUrl:
    def test_returns_default_when_none(self):
        url = _get_embedding_url(None)
        assert url == "http://localhost:8080"

    def test_returns_given_url(self):
        url = _get_embedding_url("http://my-server:8080")
        assert url == "http://my-server:8080"

    def test_env_var_used_when_no_url(self, monkeypatch):
        monkeypatch.setenv("CODEINDEX_EMBEDDING_URL", "http://env-server:9090")
        url = _get_embedding_url(None)
        assert url == "http://env-server:9090"


class TestKgStatusCommand:
    def test_status_no_index(self, tmp_path):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(kg, ["status"])
        assert result.exit_code == 0
        assert "No knowledge graph index found" in result.output

    def test_status_shows_run_hint(self, tmp_path):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(kg, ["status"])
        assert "index" in result.output.lower()


class TestKgClearCommand:
    def test_clear_no_index(self, tmp_path):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(kg, ["clear"])
        # Should succeed (clearing a non-existent index is a no-op)
        assert result.exit_code == 0

    def test_clear_shows_confirmation(self, tmp_path):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(kg, ["clear"])
        assert "clear" in result.output.lower() or result.exit_code == 0


class TestKgGroupHelp:
    def test_help_shows_commands(self):
        runner = CliRunner()
        result = runner.invoke(kg, ["--help"])
        assert result.exit_code == 0
        assert "query" in result.output or "status" in result.output

    def test_query_requires_text(self):
        runner = CliRunner()
        with runner.isolated_filesystem():
            result = runner.invoke(kg, ["query"])
        # Missing required arg
        assert result.exit_code != 0 or "Error" in result.output or "Missing" in result.output


class TestLastQueryState:
    def test_record_query_noop_without_manon_dir(self, tmp_path):
        record_query(tmp_path, "query")
        assert not (tmp_path / MANON_DIR).exists()

    def test_clear_removes_last_query_file_and_empty_graph_does_not_rewrite(self):
        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            (root / "mod.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
            _seed_graph(root)
            record_query(root, "graph")
            state_path = root / MANON_DIR / LAST_QUERY_FILE
            assert state_path.is_file()

            res = runner.invoke(kg, ["clear"])
            assert res.exit_code == 0
            assert not state_path.exists()
            assert (root / MANON_DIR).is_dir()

            # clear 后 .manon/ 目录仍在但 graph.json 已删，空图查询不得写出 last_query.json
            record_query(root, "graph")
            assert not state_path.exists()
            assert runner.invoke(kg, ["graph", "foo"]).exit_code == 0
            assert not state_path.exists()
            assert runner.invoke(kg, ["health", "-j"]).exit_code == 0
            assert not state_path.exists()

    def test_graph_hit_and_miss_record_last_query(self):
        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            _seed_graph(root)
            state_path = root / MANON_DIR / LAST_QUERY_FILE

            res = runner.invoke(kg, ["graph", "foo", "-j"])
            assert res.exit_code == 0, res.output
            data = json.loads(state_path.read_text(encoding="utf-8"))
            assert data["command"] == "graph"
            assert isinstance(data["timestamp"], float)

            state_path.unlink()
            res_miss = runner.invoke(kg, ["graph", "nonexistent_sym"])
            assert res_miss.exit_code == 0, res_miss.output
            data_miss = json.loads(state_path.read_text(encoding="utf-8"))
            assert data_miss["command"] == "graph"

    def test_health_command_records_last_query(self):
        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            (root / "mod.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
            _seed_graph(root)

            res = runner.invoke(kg, ["health", "-j"])
            assert res.exit_code == 0, res.output
            data = json.loads((root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8"))
            assert data["command"] == "health"
            assert isinstance(data["timestamp"], float)

    def test_impact_command_records_last_query(self, tmp_path, monkeypatch):
        for key in list(os.environ):
            if key.startswith("GIT_"):
                monkeypatch.delenv(key, raising=False)
        runner = CliRunner()
        env = _clean_git_env(tmp_path)
        with runner.isolated_filesystem() as td:
            root = Path(td)
            (root / "mod.py").write_text("def foo():\n    return 1\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
            subprocess.run(["git", "add", "mod.py"], cwd=root, env=env, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, env=env, check=True)
            (root / "mod.py").write_text("def foo():\n    return 2\n", encoding="utf-8")
            subprocess.run(["git", "add", "mod.py"], cwd=root, env=env, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "update foo"], cwd=root, env=env, check=True)
            _seed_graph(root)

            res = runner.invoke(kg, ["impact", "--commit", "HEAD", "-j"], env=env)
            assert res.exit_code == 0, res.output
            data = json.loads((root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8"))
            assert data["command"] == "impact"
            assert isinstance(data["timestamp"], float)

            # 失败路径（非法 commit）不得覆盖已有 last_query.json
            before = (root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8")
            bad = runner.invoke(kg, ["impact", "--commit", "nonexistent_rev_xyz", "-j"], env=env)
            assert bad.exit_code != 0
            assert (root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8") == before

    def test_query_command_records_last_query(self, monkeypatch):
        from matrixone_graph.embed import EmbeddingClient

        monkeypatch.setenv("MANON_EMBEDDING_API_KEY", "test-key")
        monkeypatch.setattr(
            EmbeddingClient,
            "embed_single",
            AsyncMock(return_value=[1.0, 0.0, 0.0]),
        )
        monkeypatch.setattr(EmbeddingClient, "close", AsyncMock())

        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            _seed_graph(root, with_vectors=True)

            res = runner.invoke(kg, ["query", "foo", "-j"])
            assert res.exit_code == 0, res.output
            data = json.loads((root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8"))
            assert data["command"] == "query"
            assert isinstance(data["timestamp"], float)

    def test_deep_query_command_records_last_query(self, monkeypatch):
        from matrixone_graph.embed import EmbeddingClient

        monkeypatch.setenv("MANON_EMBEDDING_API_KEY", "test-key")
        monkeypatch.setenv("VERISPRING_API_KEY", "test-llm-key")
        monkeypatch.setattr(
            EmbeddingClient,
            "embed_single",
            AsyncMock(return_value=[1.0, 0.0, 0.0]),
        )
        monkeypatch.setattr(EmbeddingClient, "close", AsyncMock())

        llm_reply = json.dumps({
            "sub_questions": ["q1"],
            "covered": ["q1"],
            "missing": [],
            "queries": [],
            "reason": "done",
        })
        fake_response = httpx.Response(
            200,
            json={"choices": [{"message": {"content": llm_reply}}]},
            request=httpx.Request("POST", "https://api.verispring.cn/v1/chat/completions"),
        )
        monkeypatch.setattr(httpx.AsyncClient, "post", AsyncMock(return_value=fake_response))

        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            _seed_graph(root, with_vectors=True)

            res = runner.invoke(kg, ["deep-query", "where is foo", "--max-rounds", "1", "-j"])
            assert res.exit_code == 0, res.output
            data = json.loads((root / MANON_DIR / LAST_QUERY_FILE).read_text(encoding="utf-8"))
            assert data["command"] == "deep-query"
            assert isinstance(data["timestamp"], float)

    def test_failed_query_and_deep_query_do_not_write_last_query(self, monkeypatch):
        monkeypatch.delenv("MANON_EMBEDDING_API_KEY", raising=False)
        monkeypatch.delenv("VERISPRING_API_KEY", raising=False)
        runner = CliRunner()
        with runner.isolated_filesystem() as td:
            root = Path(td)
            _seed_graph(root, with_vectors=False)
            state_path = root / MANON_DIR / LAST_QUERY_FILE

            res_q = runner.invoke(kg, ["query", "foo"])
            assert res_q.exit_code != 0
            assert not state_path.exists()

            res_dq = runner.invoke(kg, ["deep-query", "where is foo"])
            assert res_dq.exit_code != 0
            assert not state_path.exists()


_IMPACT_MOD_V1 = """def helper():
    return 0


def foo():
    return helper() + 1


def bar():
    return foo() + baz()


def baz():
    return bar()
"""


def _git(root: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, env=env, check=True)


def _commit_file(root: Path, env: dict[str, str], text: str, msg: str) -> None:
    (root / "mod.py").write_text(text, encoding="utf-8")
    _git(root, env, "add", "mod.py")
    _git(root, env, "commit", "-q", "-m", msg)


def _seed_call_graph(root: Path) -> None:
    """helper ← foo ← bar ⇄ baz（calls），consumer 模块 imports foo；other.py 另有同名 foo ← qux。"""
    kg_dir = root / MANON_DIR / "graph"
    kg_dir.mkdir(parents=True, exist_ok=True)
    g = CodeGraph()
    for eid, name, fp, line in [
        ("mod.helper", "helper", "mod.py", 1), ("mod.foo", "foo", "mod.py", 5),
        ("mod.bar", "bar", "mod.py", 9), ("mod.baz", "baz", "mod.py", 13),
        ("other.foo", "foo", "other.py", 1), ("other.qux", "qux", "other.py", 4),
    ]:
        g.add_entity(Entity(id=eid, name=name, kind="function", file_path=fp, line_start=line))
    g.add_entity(Entity(id="consumer", name="consumer", kind="module", file_path="consumer.py"))
    for src, tgt, kind in [
        ("mod.foo", "mod.helper", "calls"), ("mod.bar", "mod.foo", "calls"),
        ("mod.bar", "mod.baz", "calls"), ("mod.baz", "mod.bar", "calls"),
        ("other.qux", "other.foo", "calls"), ("consumer", "mod.foo", "imports"),
    ]:
        g.add_relation(Relation(src_id=src, tgt_id=tgt, kind=kind))
    g.save(kg_dir / "graph.json")


class TestKgImpactCommand:
    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        for key in list(os.environ):
            if key.startswith("GIT_"):
                monkeypatch.delenv(key, raising=False)
        root = tmp_path / "repo"
        root.mkdir()
        env = _clean_git_env(tmp_path)
        _git(root, env, "init", "-q", "-b", "main")
        _commit_file(root, env, _IMPACT_MOD_V1, "init")
        _seed_call_graph(root)
        monkeypatch.chdir(root)
        return root, env

    def test_commit_reports_callers_through_calls_and_imports_edges(self, repo):
        root, env = repo
        _commit_file(root, env, _IMPACT_MOD_V1.replace("helper() + 1", "helper() + 2"), "change foo")

        res = CliRunner().invoke(kg, ["impact", "--commit", "HEAD", "-j"], env=env)

        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert [s["name"] for s in data["changed_symbols"]] == ["foo"]
        # 调用方只取入边：被调方 helper 不算；同名异文件 other.foo 的调用方 qux 不算
        assert data["direct_callers"] == [
            {"name": "bar", "file": "mod.py", "line": 9},
            {"name": "consumer", "file": "consumer.py", "line": 0},
        ]
        assert data["indirect_callers"] == [{"name": "baz", "file": "mod.py", "line": 13, "depth": 2}]
        assert data["propagation_chains"] == ["foo → bar → baz"]
        assert data["boundary_callers_count"] == 1

    def test_base_analyzes_merge_base_range(self, repo):
        root, env = repo
        _git(root, env, "checkout", "-q", "-b", "feature")
        v2 = _IMPACT_MOD_V1.replace("helper() + 1", "helper() + 2")
        _commit_file(root, env, v2, "change foo")
        _commit_file(root, env, v2.replace("    return bar()", "    return bar() + 0"), "change baz")
        # main 在分叉后另改 helper：三点区间不应把它算进 feature 的变更
        _git(root, env, "checkout", "-q", "main")
        _commit_file(root, env, _IMPACT_MOD_V1.replace("return 0", "return -1"), "change helper on main")
        _git(root, env, "checkout", "-q", "feature")

        res = CliRunner().invoke(kg, ["impact", "--base", "main", "-j"], env=env)

        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert data["commit"] == "main...HEAD"
        assert sorted(s["name"] for s in data["changed_symbols"]) == ["baz", "foo"]

    @staticmethod
    def _changed(env, *args):
        res = CliRunner().invoke(kg, ["impact", *args, "-j"], env=env)
        assert res.exit_code == 0, res.output
        return [(s["name"], s["change_type"]) for s in json.loads(res.output)["changed_symbols"]]

    def test_commit_parses_symbols_at_that_commit_not_the_working_tree(self, repo):
        root, env = repo
        v2 = _IMPACT_MOD_V1.replace("helper() + 1", "helper() + 2")
        _commit_file(root, env, v2, "change foo")
        _commit_file(root, env, "def pre():\n    return 1\n\n\n" + v2, "prepend pre")
        # 未提交改动再往前插一段：工作树的行号与两个提交都对不上
        wip = "def wip():\n    return 2\n\n\n" + (root / "mod.py").read_text(encoding="utf-8")
        (root / "mod.py").write_text(wip, encoding="utf-8")

        assert self._changed(env, "--commit", "HEAD~1") == [("foo", "modified")]
        assert self._changed(env, "--commit", "HEAD") == [("pre", "added")]

    def test_deleted_lines_are_matched_against_the_parent_revision(self, repo):
        root, env = repo
        old = ("def alpha():\n    return 1\n\n\ndef beta():\n    return 2\n\n\n"
               "def gamma():\n    x = 1\n    y = 2\n    return x\n\n\ndef delta():\n    return 4\n")
        # alpha 前插 10 行把后文整体下推：删除行若按新版本行号去对，会落进 alpha、漏掉 gamma 与 beta
        new = ("def alpha():\n" + "".join(f"    v{i} = {i}\n" for i in range(10)) + "    return 1\n\n\n"
               "def gamma():\n    x = 1\n    return x\n\n\ndef delta():\n    return 4\n\n\n"
               "def epsilon():\n    return 5\n")
        _commit_file(root, env, old, "old")
        _commit_file(root, env, new, "new")

        assert self._changed(env, "--commit", "HEAD") == [
            ("alpha", "modified"), ("gamma", "modified"), ("epsilon", "added"), ("beta", "deleted"),
        ]

    def test_renamed_file_matches_deletions_against_its_old_content(self, repo):
        root, env = repo
        # 仓库配置关掉改名检测：取差得自己钉住 -M，否则改名被拆成删除加新增
        _git(root, env, "config", "diff.renames", "false")
        body = "def keep():\n    a = 1\n    b = 2\n    return a\n\n\ndef other():\n    return 3\n"
        _commit_file(root, env, body, "multi-line keep")
        _git(root, env, "mv", "mod.py", "lib.py")
        (root / "lib.py").write_text(body.replace("    b = 2\n", ""), encoding="utf-8")
        _git(root, env, "add", "lib.py")
        _git(root, env, "commit", "-q", "-m", "rename and trim keep")

        assert self._changed(env, "--commit", "HEAD") == [("keep", "modified")]

    def test_non_ascii_path_keeps_its_own_hunks(self, repo):
        root, env = repo
        cn = root / "模块.py"
        cn_v1 = "def jia():\n    return 1\n\n\ndef yi():\n    return 2\n\n\ndef gong():\n    return 3\n"
        cn.write_text(cn_v1, encoding="utf-8")
        _git(root, env, "add", "模块.py")
        _git(root, env, "commit", "-q", "-m", "add cn module")
        # 同一提交里 mod.py 改第 6 行、模块.py 改第 10 行：后者的行号不许串进前者
        (root / "mod.py").write_text(_IMPACT_MOD_V1.replace("helper() + 1", "helper() + 2"), encoding="utf-8")
        cn.write_text(cn_v1.replace("return 3", "return 30"), encoding="utf-8")
        _git(root, env, "add", "mod.py", "模块.py")
        _git(root, env, "commit", "-q", "-m", "change both")

        res = CliRunner().invoke(kg, ["impact", "--commit", "HEAD", "-j"], env=env)

        assert res.exit_code == 0, res.output
        assert [(s["file"], s["name"]) for s in json.loads(res.output)["changed_symbols"]] == [
            ("mod.py", "foo"), ("模块.py", "gong"),
        ]

    def test_old_side_is_parsed_in_its_own_language(self, repo):
        root, env = repo
        body = "def keep():\n    a = 1\n    return a\n"
        (root / "notes.txt").write_text(body, encoding="utf-8")
        _git(root, env, "add", "notes.txt")
        _git(root, env, "commit", "-q", "-m", "notes")
        _git(root, env, "mv", "notes.txt", "keep.py")
        (root / "keep.py").write_text(body.replace("a = 1", "a = 2"), encoding="utf-8")
        _git(root, env, "add", "keep.py")
        _git(root, env, "commit", "-q", "-m", "promote notes to code")

        # 改名前是纯文本、没有符号：keep 是新出现的代码，不是改动
        assert self._changed(env, "--commit", "HEAD") == [("keep", "added")]

    def test_unusual_paths_are_analyzed_under_their_real_names(self, repo):
        root, env = repo
        # 仓库配置关掉 quotepath：取差得自己钉住转义，否则非 UTF-8 文件名以原始字节输出后解不回来
        _git(root, env, "config", "core.quotepath", "false")
        for name, fn in [("tab\there.py", "tabbed"), ('q"uote.py', "quoted"), ("back\\slash.py", "slashed")]:
            (root / name).write_text(f"def {fn}():\n    return 1\n", encoding="utf-8")
            _git(root, env, "add", "--", name)
        # 非 UTF-8 文件名在 macOS 上落不了盘，直接写进对象库与索引
        oid = subprocess.run([b"git", b"hash-object", b"-w", b"--stdin"], cwd=root, env=env, check=True,
                             input=b"def legacy():\n    return 1\n", capture_output=True).stdout.decode().strip()
        subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo",
                        f"100644,{oid},".encode() + b"g\xd6\xd0.py"], cwd=root, env=env, check=True)
        _git(root, env, "commit", "-q", "-m", "unusual names")

        res = CliRunner().invoke(kg, ["impact", "--commit", "HEAD", "-j"], env=env)

        assert res.exit_code == 0, res.output
        assert [(s["file"], s["name"]) for s in json.loads(res.output)["changed_symbols"]] == [
            ("back\\slash.py", "slashed"), ("g\\xd6\\xd0.py", "legacy"),
            ('q"uote.py', "quoted"), ("tab\there.py", "tabbed"),
        ]

    def test_user_diff_config_cannot_change_what_is_parsed(self, repo):
        root, env = repo
        one, two = "def one():\n    x = 1\n    return x\n", "def two():\n    x = 1\n    return x\n"
        renamed = {f"r{i}.py": f"def {fn}():\n    a = 1\n    b = 2\n    c = 3\n    return a\n"
                   for i, fn in ((1, "first"), (2, "second"))}
        for name, text in {"swap.py": f"{one}\n\n{two}", **renamed}.items():
            (root / name).write_text(text, encoding="utf-8")
            _git(root, env, "add", name)
        _git(root, env, "commit", "-q", "-m", "swap and rename sources")
        # 每项都改 git diff 的输出：去掉 a/ b/ 前缀、上色、改走外部 diff 程序、textconv 删前 4 行
        # 让行号整体上移、相距 10 行内的 hunk 合并（会把夹在中间的 bar 圈进来）、patience 把互换的
        # 同体函数判成整块搬移（只剩 one）、改名检测上限 1 让两处带改动的改名退化成删除加新增、
        # orderFile 打乱文件输出顺序
        (root / "order.txt").write_text("swap.py\ns2.py\n", encoding="utf-8")
        for key, value in [("diff.noprefix", "true"), ("color.diff", "always"), ("diff.external", "true"),
                           ("diff.shift.textconv", "sed 1,4d"), ("diff.interHunkContext", "10"),
                           ("diff.algorithm", "patience"), ("diff.renameLimit", "1"),
                           ("diff.orderFile", str(root / "order.txt"))]:
            _git(root, env, "config", key, value)
        (root / ".gitattributes").write_text("*.py diff=shift\n", encoding="utf-8")
        (root / "swap.py").write_text(f"{two}\n\n{one}", encoding="utf-8")
        for i, (old_name, text) in enumerate(renamed.items(), 1):
            _git(root, env, "mv", old_name, f"s{i}.py")
            (root / f"s{i}.py").write_text(text.replace("b = 2", "b = 20"), encoding="utf-8")
        _git(root, env, "add", "-A", "--", "swap.py", "s1.py", "s2.py")
        v2 = _IMPACT_MOD_V1.replace("helper() + 1", "helper() + 2").replace("    return bar()", "    return bar() + 0")
        _commit_file(root, env, v2, "change foo and baz, swap, rename")

        assert self._changed(env, "--commit", "HEAD") == [
            ("foo", "modified"), ("baz", "modified"), ("first", "modified"), ("second", "modified"),
            ("two", "modified"), ("one", "modified"),
        ]

    def test_submodule_change_is_listed_as_the_submodule_itself(self, repo, tmp_path):
        root, env = repo
        sub = tmp_path / "sub"
        sub.mkdir()
        _git(sub, env, "init", "-q")
        (sub / "s.py").write_text("def s():\n    return 1\n", encoding="utf-8")
        _git(sub, env, "add", "s.py")
        _git(sub, env, "commit", "-q", "-m", "s1")
        _git(root, env, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), "sub")
        _git(root, env, "commit", "-q", "-m", "add sub")
        (root / "sub" / "s.py").write_text("def s():\n    return 2\n", encoding="utf-8")
        _git(root / "sub", env, "commit", "-q", "-am", "s2")
        _git(root, env, "add", "sub")
        _git(root, env, "commit", "-q", "-m", "bump sub")
        # diff=diff 会把子模块内部文件当成本仓文件列出，ignoreSubmodules=all 会让这次变更整个消失
        for key, value in [("diff.submodule", "diff"), ("diff.ignoreSubmodules", "all")]:
            _git(root, env, "config", key, value)

        res = CliRunner().invoke(kg, ["impact", "--commit", "HEAD", "-j"], env=env)

        assert res.exit_code == 0, res.output
        data = json.loads(res.output)
        assert ([f["path"] for f in data["changed_files"]], data["changed_symbols"]) == (["sub"], [])

    def test_non_utf8_source_is_analyzed_without_crashing(self, repo):
        root, env = repo
        (root / "legacy.py").write_bytes('def legacy():\n    return "中文"\n'.encode("gbk"))
        _git(root, env, "add", "legacy.py")
        _git(root, env, "commit", "-q", "-m", "add gbk source")

        assert self._changed(env, "--commit", "HEAD") == [("legacy", "added")]

    def test_unknown_base_fails_without_recording_query(self, repo):
        root, env = repo
        res = CliRunner().invoke(kg, ["impact", "--base", "nonexistent_rev_xyz", "-j"], env=env)
        assert res.exit_code != 0
        assert not (root / MANON_DIR / LAST_QUERY_FILE).exists()

    def test_commit_and_base_are_mutually_exclusive(self, repo):
        _root, env = repo
        res = CliRunner().invoke(kg, ["impact", "--commit", "HEAD", "--base", "main"], env=env)
        assert res.exit_code == 2
        assert "--commit 与 --base 只能二选一" in res.output
