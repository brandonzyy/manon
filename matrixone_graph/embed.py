"""Embedding HTTP client for OpenAI-compatible / TEI endpoints."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

# 按分钟计的限流窗口（硅基流动实测 429/502），秒级退避熬不过：429 优先照服务端
# Retry-After 等，没给就 20s 起步翻倍，封顶 120s。
_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_ATTEMPTS = 6
_PACE_SECONDS = 0.3
# 硅基流动对真非法输入（超长、空列表）与对合法输入的间歇拒收回同一个 400（code 20015），
# 单看响应分不清；只有逐条重发能区分并定位到条目。
_RECHECK_STATUS = 400


@dataclass(frozen=True)
class RejectedInput:
    index: int
    status: int
    body: str


class EmbeddingRejected(Exception):
    """整批被拒后逐条复核仍被拒收：确定失败，调用方据 index 报出具体条目，不得跳过。"""

    def __init__(self, batch_no: int, start: int, end: int, rejected: list[RejectedInput]) -> None:
        self.batch_no = batch_no
        self.start = start
        self.end = end
        self.rejected = rejected
        super().__init__(
            f"第 {batch_no + 1} 批（输入下标 {start}–{end - 1}）逐条复核后仍有 {len(rejected)} 条被拒收")


def _wait_seconds(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return min(120.0, float(retry_after))
        except ValueError:
            pass
    return min(120.0, 20.0 * (2 ** attempt))


class EmbeddingClient:
    """Async HTTP client that calls a text-embedding endpoint.

    Supports two modes:
    - OpenAI-compatible (default): POST /embeddings with model + input
    - Legacy TEI: POST /embed with inputs (when model is not set)
    """

    def __init__(
        self,
        base_url: str = "https://open.bigmodel.cn/api/paas/v4",
        *,
        model: str = "",
        api_key: str = "",
        batch_size: int = 32,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.batch_size = batch_size
        self.timeout = timeout
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout)
        return self._client

    async def embed(self, texts: list[str]) -> list[list[float]]:
        all_vecs: list[list[float]] = []
        for batch_no, start in enumerate(range(0, len(texts), self.batch_size)):
            batch = texts[start : start + self.batch_size]
            if all_vecs:
                await asyncio.sleep(_PACE_SECONDS)
            try:
                vecs = await self._post_batch(batch)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != _RECHECK_STATUS:
                    raise
                vecs = await self._recheck_items(batch_no, start, batch)
            all_vecs.extend(vecs)
        return all_vecs

    async def _recheck_items(self, batch_no: int, start: int, batch: list[str]) -> list[list[float]]:
        """整批 400 后逐条单发：全部通过即用逐条向量，仍被拒收的条目汇总后抛 EmbeddingRejected。"""
        vecs: list[list[float]] = []
        rejected: list[RejectedInput] = []
        for offset, text in enumerate(batch):
            await asyncio.sleep(_PACE_SECONDS)
            try:
                vecs.extend(await self._post_batch([text]))
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != _RECHECK_STATUS:
                    raise
                rejected.append(RejectedInput(start + offset, exc.response.status_code, exc.response.text))
        if rejected:
            raise EmbeddingRejected(batch_no, start, start + len(batch), rejected)
        return vecs

    async def embed_single(self, text: str) -> list[float]:
        vecs = await self._post_batch([text])
        return vecs[0]

    async def _post_batch(self, texts: list[str]) -> list[list[float]]:
        """单批请求：连接类失败与瞬态 HTTP（429/5xx）批内退避重试，已成功的批次不重做。"""
        last: Exception | None = None
        for attempt in range(_MAX_ATTEMPTS):
            try:
                client = await self._get_client()
                if self.model:
                    return await self._post_openai(client, texts)
                return await self._post_tei(client, texts)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in _TRANSIENT_STATUS:
                    raise
                last = exc
                wait = _wait_seconds(exc.response.headers.get("retry-after"), attempt)
            except (httpx.ConnectError, httpx.RemoteProtocolError, httpx.ReadTimeout) as exc:
                last = exc
                wait = float(2 ** attempt)
            if attempt < _MAX_ATTEMPTS - 1:
                await asyncio.sleep(wait)
        raise last if last else RuntimeError("embed: retry exhausted")

    async def _post_openai(self, client: httpx.AsyncClient, texts: list[str]) -> list[list[float]]:
        """OpenAI-compatible /embeddings endpoint (GLM, OpenAI, etc.)."""
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        resp = await client.post(
            f"{self.base_url}/embeddings",
            headers=headers,
            json={"model": self.model, "input": texts},
        )
        resp.raise_for_status()
        body = resp.json()
        items = sorted(body["data"], key=lambda x: x["index"])
        return [item["embedding"] for item in items]

    async def _post_tei(self, client: httpx.AsyncClient, texts: list[str]) -> list[list[float]]:
        """Legacy TEI /embed endpoint."""
        resp = await client.post(
            f"{self.base_url}/embed",
            json={"inputs": texts},
        )
        resp.raise_for_status()
        body = resp.json()
        if isinstance(body, list):
            return body
        if isinstance(body, dict) and "data" in body:
            return [item["embedding"] for item in body["data"]]
        raise ValueError(f"Unexpected embedding response format: {type(body)}")

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
