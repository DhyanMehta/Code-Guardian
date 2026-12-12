"""Version-pinned semantic retrieval with authoritative PostgreSQL citations."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
import math
import re
from typing import Protocol
from urllib.parse import urlsplit

import httpx

from backend.rag.ingest import _chunk_markdown
from backend.rag.retriever import RetrievedPassage, RetrievalResult, RetrieverError

MODEL = "all-MiniLM-L6-v2"
DIMENSION = 384
_MAX_RESPONSE = 2 * 1024 * 1024
_BATCH_SIZE = 24


class StandardsUnavailable(RetrieverError):
    """The selected standards cannot be safely accessed."""


class StandardsQuotaError(StandardsUnavailable):
    """The vector index has reached its current quota."""


class StandardsReader(Protocol):
    def retrieve(self, query_text: str, *, installation_id: int | None, collection_name: str | None,
                 top_k: int) -> RetrievalResult: ...

    def load_policy_passages(self, *, installation_id: int | None,
                             collection_name: str | None) -> list[RetrievedPassage]: ...


@dataclass(frozen=True)
class StandardsSource:
    installation_id: int
    version: str
    filename: str
    markdown: str
    embedding_model: str = MODEL

    @property
    def namespace(self) -> str:
        if type(self.installation_id) is not int or self.installation_id <= 0:
            raise StandardsUnavailable("Standards installation identity is unavailable.")
        return f"installation-{self.installation_id}"

    def chunks(self) -> dict[str, RetrievedPassage]:
        if not re.fullmatch(r"[0-9a-f]{64}", self.version) or self.embedding_model != MODEL:
            raise StandardsUnavailable("Unsupported standards version or embedding model.")
        chunks = _chunk_markdown(self.markdown, self.filename)
        if not 0 < len(chunks) <= 256:
            raise StandardsUnavailable("Unsupported standards passage count.")
        return {
            f"{self.version}:{chunk['id']}": RetrievedPassage(chunk["text"], self.filename, 0.0, chunk["id"])
            for chunk in chunks
        }


class PineconeIndex:
    """Minimal data-plane API. Construction and imports make no requests."""

    def __init__(self, host: str, api_key: str, *, transport: httpx.BaseTransport | None = None):
        origin = urlsplit(host)
        if (
            origin.scheme != "https" or not (origin.hostname or "").endswith(".pinecone.io")
            or origin.netloc != origin.hostname or origin.path not in {"", "/"}
            or origin.query or origin.fragment or not api_key
        ):
            raise ValueError("A configured HTTPS Pinecone index origin is required.")
        self._client = httpx.Client(
            base_url=host, timeout=8, follow_redirects=False, transport=transport,
            headers={"Api-Key": api_key, "X-Pinecone-API-Version": "2025-10"},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _request(self, method: str, path: str, **kwargs) -> dict:
        try:
            with self._client.stream(method, path, **kwargs) as response:
                if response.status_code == 429:
                    raise StandardsQuotaError("Standards vector quota is unavailable.")
                response.raise_for_status()
                contents = bytearray()
                for chunk in response.iter_bytes():
                    contents.extend(chunk)
                    if len(contents) > _MAX_RESPONSE:
                        raise StandardsUnavailable("Standards vector response exceeded its size limit.")
            value = json.loads(contents)
        except (httpx.HTTPError, ValueError, RecursionError):
            raise StandardsUnavailable("Standards vector request could not be completed.") from None
        if not isinstance(value, dict):
            raise StandardsUnavailable("Invalid standards vector response.")
        return value

    def query(self, **body) -> dict:
        return self._request("POST", "/query", json=body)

    def upsert(self, **body) -> dict:
        return self._request("POST", "/vectors/upsert", json=body)

    def fetch(self, *, namespace: str, ids: Sequence[str]) -> dict:
        return self._request("GET", "/vectors/fetch", params=[("namespace", namespace), *[("ids", key) for key in ids]])


class PineconeStandardsStore:
    def __init__(
        self, index: PineconeIndex, embed: Callable[[list[str]], list[list[float]]],
        load_ready_source: Callable[[int, str], StandardsSource | None], *, max_distance: float,
    ):
        if not math.isfinite(max_distance) or max_distance < 0:
            raise ValueError("A calibrated nonnegative distance limit is required.")
        self._index = index
        self._embed = embed
        self._load = load_ready_source
        self._max_distance = max_distance

    def _source(self, installation_id, version) -> StandardsSource:
        if type(installation_id) is not int or installation_id <= 0 or not version:
            raise StandardsUnavailable("Standards require a pinned installation version.")
        source = self._load(installation_id, version)
        if source is None or (source.installation_id, source.version) != (installation_id, version):
            raise StandardsUnavailable("The pinned standards version is unavailable.")
        return source

    def _vectors(self, texts: list[str]) -> list[list[float]]:
        try:
            vectors = self._embed(texts)
            if len(vectors) != len(texts) or any(
                len(vector) != DIMENSION or not all(math.isfinite(value) for value in vector)
                for vector in vectors
            ):
                raise ValueError
            return vectors
        except Exception:
            raise StandardsUnavailable("Local standards embedding failed or has the wrong dimensions.") from None

    def load_policy_passages(self, *, installation_id: int | None, collection_name: str | None):
        return list(self._source(installation_id, collection_name).chunks().values())

    def retrieve(self, query_text: str, *, installation_id: int | None,
                 collection_name: str | None, top_k: int) -> RetrievalResult:
        source = self._source(installation_id, collection_name)
        passages = source.chunks()
        if not query_text.strip() or len(query_text.encode("utf-8")) > 64 * 1024:
            raise StandardsUnavailable("Invalid standards query size.")
        response = self._index.query(
            namespace=source.namespace, vector=self._vectors([query_text])[0],
            topK=min(max(top_k, 1), 20), filter={"version": {"$eq": source.version}},
            includeValues=False, includeMetadata=False,
        )
        matches = response.get("matches")
        if not isinstance(matches, list) or len(matches) > min(max(top_k, 1), 20):
            raise StandardsUnavailable("Invalid ranked standards response.")
        seen, ranked = set(), []
        for match in matches:
            if not isinstance(match, Mapping) or not isinstance(match.get("id"), str):
                raise StandardsUnavailable("Invalid ranked standards record.")
            key, score = match["id"], match.get("score")
            if key not in passages or key in seen or type(score) not in (float, int) or not math.isfinite(score) or score < 0:
                raise StandardsUnavailable("Ranked standards do not match the pinned version.")
            seen.add(key)
            if score <= self._max_distance:
                passage = passages[key]
                ranked.append(RetrievedPassage(passage.text, passage.source_file, score, passage.chunk_id))
        ranked.sort(key=lambda passage: passage.distance)
        return RetrievalResult(passages=ranked, query_text=query_text,
                               error=None if ranked else "No sufficiently relevant standards passages.")

    def index(self, source: StandardsSource) -> None:
        records = list(source.chunks().items())
        for start in range(0, len(records), _BATCH_SIZE):
            batch = records[start:start + _BATCH_SIZE]
            vectors = self._vectors([passage.text for _, passage in batch])
            body = [
                {"id": key, "values": vector, "metadata": {"version": source.version}}
                for (key, _), vector in zip(batch, vectors, strict=True)
            ]
            receipt = self._index.upsert(namespace=source.namespace, vectors=body)
            if receipt.get("upsertedCount") != len(batch):
                raise StandardsUnavailable("Standards vector indexing was incomplete.")

    def verify_indexed(self, source: StandardsSource) -> None:
        keys = list(source.chunks())
        for start in range(0, len(keys), _BATCH_SIZE):
            batch = keys[start:start + _BATCH_SIZE]
            records = self._index.fetch(namespace=source.namespace, ids=batch).get("vectors")
            if not isinstance(records, dict) or set(records) != set(batch):
                raise StandardsUnavailable("Standards vectors are not yet visible.")
            for record in records.values():
                if not isinstance(record, dict) or record.get("metadata") != {"version": source.version}:
                    raise StandardsUnavailable("Stored vectors do not match the pinned standards version.")
