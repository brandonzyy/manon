"""Tests for matrixone_graph/cli.py CLI commands."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
from click.testing import CliRunner

from matrixone_graph.cli import LAST_QUERY_FILE, MANON_DIR, _get_embedding_url, kg, record_query
from matrixone_graph.store import Chunk, CodeGraph, Entity, VectorIndex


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
