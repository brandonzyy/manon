"""kg sync/deep-query 本地增量索引测试：.manon/ 布局、SHA256 增量、删除清理、向量必需语义。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))  # chdir 到临时项目后仍可解析 codeindex/core

import pytest
from click.testing import CliRunner

from matrixone_graph.cli import kg

DUMMY_KEY = "sk-test-embedding"


class StubEmbeddingClient:
    """离线向量桩：文本哈希派生 8 维向量，同文本同向量。"""

    def __init__(self, *_args, **_kwargs):
        pass

    async def embed(self, texts):
        return [self._vec(t) for t in texts]

    async def embed_single(self, text):
        return self._vec(text)

    async def close(self):
        pass

    @staticmethod
    def _vec(text: str) -> list[float]:
        return [(hash((text, i)) % 97) / 97 for i in range(8)]


def _write_project(tmp_path: Path, monkeypatch) -> Path:
    """一个 2 文件互调的小项目 + cwd 切入 + 测试 key。"""
    src = tmp_path / "src"
    src.mkdir()
    (src / "util.py").write_text(
        "def add(a, b):\n    return a + b\n", encoding="utf-8")
    (src / "app.py").write_text(
        "from util import add\n\ndef run(x):\n    return add(x, 1)\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MANON_EMBEDDING_API_KEY", DUMMY_KEY)
    return tmp_path


@pytest.fixture()
def proj(tmp_path, monkeypatch):
    """小项目 + 注入向量桩。"""
    monkeypatch.setattr("matrixone_graph.embed.EmbeddingClient", StubEmbeddingClient)
    return _write_project(tmp_path, monkeypatch)


class ScriptedProvider:
    """脚本化的硅基流动 /embeddings：rejects(texts, call_no) 为真时回 400/20015，否则逐条回首维为文本长度的向量。"""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.rejects = lambda texts, call_no: False

    def handle(self, request):
        import httpx

        texts = json.loads(request.content)["input"]
        self.calls.append(texts)
        if self.rejects(texts, len(self.calls)):
            return httpx.Response(400, json={
                "code": 20015, "message": "The parameter is invalid. Please check again.", "data": None})
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [float(len(t))] + [0.0] * 7} for i, t in enumerate(texts)]})


@pytest.fixture()
def provider(tmp_path, monkeypatch):
    """小项目 + 真 EmbeddingClient，只把 httpx 传输层换成 ScriptedProvider。"""
    import httpx

    scripted = ScriptedProvider()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(scripted.handle), **kw))
    monkeypatch.setattr("matrixone_graph.embed._PACE_SECONDS", 0)
    _write_project(tmp_path, monkeypatch)
    return scripted


def _sync(*args: str) -> dict:
    result = CliRunner().invoke(kg, ["sync", "-j", *args])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def _graph_entity_ids(proj: Path) -> list[str]:
    g = json.loads((proj / ".manon" / "graph" / "graph.json").read_text(encoding="utf-8"))
    nodes = g.get("entities") or g.get("nodes") or []
    return [n["id"] if isinstance(n, dict) else n for n in nodes]


def test_sync_requires_embedding_key(tmp_path, monkeypatch):
    src = tmp_path / "src"
    src.mkdir()
    (src / "util.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MANON_EMBEDDING_API_KEY", raising=False)
    result = CliRunner().invoke(kg, ["sync", "-j"])
    assert result.exit_code != 0
    assert "MANON_EMBEDDING_API_KEY" in result.output + result.stderr


def test_query_requires_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("MANON_EMBEDDING_API_KEY", raising=False)
    result = CliRunner().invoke(kg, ["query", "add"])
    assert result.exit_code != 0
    assert "MANON_EMBEDDING_API_KEY" in result.output + result.stderr


def test_sync_builds_graph_with_vectors(proj):
    summary = _sync()
    assert (proj / ".manon" / "graph" / "graph.json").exists()
    assert (proj / ".manon" / "graph" / "vectors.npz").exists()
    assert summary["files_synced"] == 2
    assert summary["vectors"] == "embedded"
    meta = json.loads((proj / ".manon" / "graph" / "meta.json").read_text(encoding="utf-8"))
    assert meta["vectors"] == "embedded"
    ids = _graph_entity_ids(proj)
    assert any("add" in i for i in ids)
    assert any("run" in i for i in ids)


def test_query_semantic_path(proj):
    _sync()
    assert (proj / ".manon" / "graph" / "vectors.npz").exists()
    result = CliRunner().invoke(kg, ["query", "add", "-j"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert isinstance(payload["entities"], list)


def test_sync_incremental_noop(proj):
    _sync()
    assert (proj / ".manon" / "graph" / "meta.json").exists()
    again = _sync()
    assert again["files_synced"] == 0


def test_sync_picks_up_new_symbol(proj):
    _sync()
    src = proj / "src" / "util.py"
    src.write_text(
        "def add(a, b):\n    return a + b\n\n\ndef div(a, b):\n    return a / b\n",
        encoding="utf-8")
    summary = _sync()
    assert summary["files_synced"] == 1
    assert any("div" in i for i in _graph_entity_ids(proj))


def test_sync_removes_deleted_file_entities(proj):
    _sync()
    (proj / "src" / "app.py").unlink()
    summary = _sync()
    assert summary["files_deleted"] == 1
    ids = _graph_entity_ids(proj)
    assert not any("run" in i for i in ids)


def test_full_rebuild_ignores_hashes(proj):
    _sync()
    summary = _sync("--full")
    assert summary["files_synced"] == 2
    assert (proj / ".manon" / "graph" / "meta.json").exists()


def test_sync_survives_intermittent_400_on_valid_batch(provider):
    """实测：硅基流动对合法批次间歇回 400/20015，同样输入重发即过；不得让整轮 sync 失败。"""
    provider.rejects = lambda texts, call_no: call_no == 1
    summary = _sync()
    assert summary["vectors"] == "embedded"

    kg_dir = Path(".manon") / "graph"
    ids = json.loads((kg_dir / "vectors.ids.json").read_text(encoding="utf-8"))["entity_ids"]
    descriptions = {n["id"]: n["description"]
                    for n in json.loads((kg_dir / "graph.json").read_text(encoding="utf-8"))["nodes"]}
    import numpy as np
    vecs = np.load(kg_dir / "vectors.npz")["entity_vecs"]
    assert sorted(ids) == sorted(descriptions)
    assert [v[0] for v in vecs] == [float(len(descriptions[i])) for i in ids]


def test_sync_names_batch_and_entity_rejected_after_item_recheck(provider):
    provider.rejects = lambda texts, call_no: any(t.startswith("function: add") for t in texts)
    result = CliRunner().invoke(kg, ["sync", "-j"])

    assert result.exit_code != 0
    assert "实体向量化失败：第 1 批" in result.output
    assert "src.util.add（src/util.py）" in result.output
    assert '"code":20015' in result.output.replace(" ", "")
    assert not (Path(".manon") / "graph" / "graph.json").exists()


def test_deep_query_requires_llm_key(proj, monkeypatch):
    _sync()
    assert (proj / ".manon" / "graph" / "vectors.npz").exists()
    monkeypatch.delenv("VERISPRING_API_KEY", raising=False)
    result = CliRunner().invoke(kg, ["deep-query", "add 在哪"])
    assert result.exit_code != 0
    assert "VERISPRING_API_KEY" in result.output + result.stderr


def test_deep_query_rounds_with_stubbed_llm(proj, monkeypatch):
    """LLM 桩返回一个 follow-up，验证两轮累积与解析链路。"""
    _sync()

    class StubLLM:
        async def __call__(self, messages, **_kwargs):
            if "Follow-up" not in messages[1]["content"]:
                return ('{"sub_questions":["add 的调用方"],"covered":["定位 add"],'
                        '"missing":[],"queries":["util add"],"reason":"need callers"}')
            return ('{"sub_questions":["add 的调用方"],"covered":["定位 add","调用方已查"],'
                    '"missing":[],"queries":[],"reason":"done"}')

    monkeypatch.setenv("VERISPRING_API_KEY", "sk-stub-verispring")
    monkeypatch.setattr("matrixone_graph.cli._llm_chat", StubLLM())

    class StubMG:
        def __init__(self, _repo_path, **_kwargs):
            self.kg_path = proj / ".manon" / "graph"
        async def query(self, q, **_kwargs):
            from matrixone_graph.pipeline import QueryResult
            return QueryResult(entities=[{"id": "src.util.add", "name": "add"}],
                               relations=[], chunks=[], context=f"ctx[{q}]")
        async def close(self):
            pass

    monkeypatch.setattr("matrixone_graph.MatrixoneGraph", StubMG)
    result = CliRunner().invoke(kg, ["deep-query", "add 的调用方是谁", "-j"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["context"]
    assert len(payload["rounds"]) >= 2
    assert payload["sub_questions"] == ["add 的调用方"]
