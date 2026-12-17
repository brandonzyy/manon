"""kg sync/deep-query 本地增量索引测试：.manon/ 布局、SHA256 增量、删除清理、向量必需语义。"""
from __future__ import annotations

import json
import sys
from collections import Counter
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
    """脚本化的硅基流动 /embeddings。

    status(texts, sent) 返回非 None 状态码时按该码拒绝（400 回硅基流动的 20015 体），否则逐条回首维为
    文本长度的向量；sent 是含本次在内每条文本被发送过的次数。
    """

    _BODIES = {400: {"code": 20015, "message": "The parameter is invalid. Please check again.", "data": None},
               401: {"message": "Invalid token"}}

    def __init__(self) -> None:
        self.sent: Counter[str] = Counter()
        self.status = lambda texts, sent: None

    def handle(self, request):
        import httpx

        texts = json.loads(request.content)["input"]
        self.sent.update(texts)
        code = self.status(texts, self.sent)
        if code is not None:
            return httpx.Response(code, json=self._BODIES[code])
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [float(len(t))] + [0.0] * 7} for i, t in enumerate(texts)]})


@pytest.fixture()
def provider(tmp_path, monkeypatch):
    """小项目 + 真 EmbeddingClient，只把 httpx 传输层换成 ScriptedProvider，退避等待归零。"""
    import httpx

    scripted = ScriptedProvider()
    real_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(scripted.handle), **kw))
    monkeypatch.setattr("matrixone_graph.embed._PACE_SECONDS", 0)
    monkeypatch.setattr("matrixone_graph.embed._wait_seconds", lambda retry_after, attempt: 0)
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


def _rejects_while(pred, times: int):
    """含满足 pred 的文本、且该文本前 times 次发送内的请求回 400。"""
    return lambda texts, sent: 400 if any(pred(t) and sent[t] <= times for t in texts) else None


def test_sync_survives_sticky_intermittent_400(provider):
    """实测：合法输入整批被拒后紧接着单发也被拒，数分钟后才放行；退避重发须熬过窗口，向量逐一对位。"""
    provider.status = _rejects_while(lambda t: t.startswith("function: add"), times=3)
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


def test_sync_names_every_entity_still_rejected_after_backoff(provider):
    (Path("src") / "many.py").write_text(
        "".join(f"def f{i}():\n    return {i}\n\n" for i in range(40)), encoding="utf-8")
    rejected = {f"function: f{i}" for i in range(30, 40)}
    provider.status = _rejects_while(lambda t: t.split(" | ")[0] in rejected, times=99)
    result = CliRunner().invoke(kg, ["sync", "-j"])

    assert result.exit_code != 0
    assert "实体向量化失败：第 2 批" in result.output
    assert "仍有 10 条被拒收" in result.output
    flagged = {line.split("（")[0].strip() for line in result.output.splitlines() if "（src/" in line}
    assert flagged == {f"src.many.f{i}" for i in range(30, 40)}
    assert '"code":20015' in result.output.replace(" ", "")
    assert not (Path(".manon") / "graph" / "graph.json").exists()


def test_sync_names_chunk_still_rejected_after_backoff(provider):
    provider.status = _rejects_while(lambda t: "return a + b" in t, times=99)
    result = CliRunner().invoke(kg, ["sync", "-j"])

    assert result.exit_code != 0
    assert "分块向量化失败：第 1 批" in result.output
    assert "（src/util.py）" in result.output
    assert not (Path(".manon") / "graph" / "graph.json").exists()


def test_sync_recheck_raises_non_400_as_is(provider):
    provider.status = lambda texts, sent: 400 if len(texts) > 1 else 401
    result = CliRunner().invoke(kg, ["sync", "-j"])

    import httpx
    assert isinstance(result.exception, httpx.HTTPStatusError)
    assert result.exception.response.status_code == 401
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
