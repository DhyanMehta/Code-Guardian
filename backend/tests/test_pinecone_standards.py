"""Local PostgreSQL and mocked Pinecone data-plane acceptance tests."""

import json
import os

import httpx
import pytest

from backend.db.models import Installation
from backend.rag.pinecone_store import DIMENSION, PineconeIndex, PineconeStandardsStore, StandardsQuotaError, StandardsUnavailable
from backend.rag.standards_repository import StandardsRepository
from backend.tests.test_postgres_pipeline import pg, pytestmark  # noqa: F401


class FakeIndex:
    def __init__(self):
        self.namespaces = {}
        self.requests = []
        self.failure = None

    def handle(self, request):
        self.requests.append(request)
        if self.failure == "timeout":
            raise httpx.ReadTimeout("synthetic transport timeout", request=request)
        if self.failure == "quota":
            return httpx.Response(429, json={"error": "synthetic billing details"})
        if request.url.path == "/vectors/upsert":
            payload = json.loads(request.content)
            records = self.namespaces.setdefault(payload["namespace"], {})
            for record in payload["vectors"]:
                records[record["id"]] = record
            return httpx.Response(200, json={"upsertedCount": len(payload["vectors"])})
        if request.url.path == "/vectors/fetch":
            params = request.url.params
            matches = self.namespaces.get(params["namespace"], {})
            return httpx.Response(200, json={"vectors": {key: matches[key] for key in params.get_list("ids") if key in matches}})
        assert request.url.path == "/query"
        payload = json.loads(request.content)
        assert payload["includeMetadata"] is False and payload["includeValues"] is False
        version = payload["filter"]["version"]["$eq"]
        records = self.namespaces.get(payload["namespace"], {})
        matches = []
        for record in records.values():
            if record["metadata"]["version"] != version:
                continue
            score = sum((a - b) ** 2 for a, b in zip(record["values"], payload["vector"], strict=True))
            matches.append({"id": record["id"], "score": score})
        if self.failure == "foreign":
            matches.append({"id": "foreign-version:untrusted", "score": 0})
        return httpx.Response(200, json={"matches": sorted(matches, key=lambda row: row["score"])[:payload["topK"]]})


def embedding(texts):
    return [[1.0 if "function length" in text.lower() else 0.0] + [0.0] * (DIMENSION - 1) for text in texts]


def mock_reader(sessions, embed=embedding, *, max_distance=0.25):
    remote = FakeIndex()
    index = PineconeIndex("https://fixture.svc.pinecone.io", "synthetic-fixture-auth", transport=httpx.MockTransport(remote.handle))
    authority = StandardsRepository(sessions)
    return index, remote, authority, PineconeStandardsStore(index, embed, authority.load_ready, max_distance=max_distance)


def test_versioning_tenant_boundaries_and_canonical_citations(pg):
    _, sessions, _ = pg
    with sessions.begin() as db:
        db.add_all([Installation(id=41, account_login="tenant-a", standards_version="local-chroma"),
                    Installation(id=42, account_login="tenant-b")])
    index, remote, authority, store = mock_reader(sessions)
    with index:
        original = authority.stage(41, "policy.md", "# Function length\nFunctions must have at most 12 lines.\n\n---\n\n"
                                                 "# Naming policy\nUse clear names for public functions.")
        assert authority.stage(41, original.filename, original.markdown) == original
        foreign = authority.stage(42, "external.md", "# Function length\nFunctions must have at most 80 lines.")
        authority.activate(store, 41, original.version, expected_active=None)
        authority.activate(store, 42, foreign.version, expected_active=None)
        assert authority.active_version(41) == original.version
        with sessions() as db:
            assert db.get(Installation, 41).standards_version == "local-chroma"
        initial_requests = len(remote.requests)
        with pytest.raises(StandardsUnavailable, match="unavailable"):
            store.retrieve("function length", installation_id=42, collection_name=original.version, top_k=5)
        assert len(remote.requests) == initial_requests
        assert len(store.load_policy_passages(installation_id=41, collection_name=original.version)) == 2
        found = store.retrieve("function length", installation_id=41, collection_name=original.version, top_k=5)
        assert [passage.source_file for passage in found.passages] == ["policy.md"]
        assert "at most 12" in found.passages[0].text
        assert found.passages[0].distance == 0

        replacement = authority.stage(41, "new.md", "# Function length\nFunctions must have at most 20 lines.")
        remote.failure = "quota"
        with pytest.raises(StandardsQuotaError):
            authority.activate(store, 41, replacement.version, expected_active=original.version)
        assert authority.active_version(41) == original.version
        assert authority.load_ready(41, replacement.version) is None
        remote.failure = None
        authority.activate(store, 41, replacement.version, expected_active=original.version)
        assert authority.active_version(41) == replacement.version
        assert store.retrieve("function length", installation_id=41, collection_name=original.version, top_k=5).passages == found.passages
        with pytest.raises(StandardsUnavailable, match="Active standards changed"):
            authority.activate(store, 41, original.version, expected_active=None)
        assert authority.active_version(41) == replacement.version

        remote.namespaces.clear()
        authority.reindex(store, 41, original.version)
        assert store.retrieve("function length", installation_id=41, collection_name=original.version, top_k=5).passages == found.passages
        remote.failure = "timeout"
        with pytest.raises(StandardsUnavailable, match="could not be completed"):
            store.retrieve("function length", installation_id=41, collection_name=original.version, top_k=5)
        remote.failure = "foreign"
        with pytest.raises(StandardsUnavailable, match="do not match"):
            store.retrieve("function length", installation_id=41, collection_name=original.version, top_k=5)


@pytest.mark.skipif(os.getenv("CODEGUARDIAN_TEST_RUNTIME") != "1", reason="Requires the local embedding model")
def test_golden_retrieval_with_local_embeddings(pg):
    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

    _, sessions, _ = pg
    with sessions.begin() as db:
        db.add(Installation(id=71, account_login="golden-fixture"))
    model = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])

    # Fixture cutoff calibrated on squared Euclidean scores with these passages.
    index, remote, authority, store = mock_reader(
        sessions, embed=lambda texts: [vector.tolist() for vector in model(texts)], max_distance=1.1,
    )
    corpus = "\n---\n".join((
        "Function size policy. Functions should not exceed 40 lines of logic. Split lengthy functions into small helpers.",
        "Naming policy. Use descriptive snake case names for variables and functions. Avoid single-letter names.",
        "Documentation policy. Document public methods with their arguments, return values, and raised exceptions.",
    ))
    probes = {
        "What is the maximum length of a function?": "Function size policy.",
        "How should I name variables?": "Naming policy.",
        "What should a public method docstring include?": "Documentation policy.",
    }
    with index:
        source = authority.stage(71, "golden.md", corpus)
        authority.activate(store, 71, source.version, expected_active=None)
        scope = {"installation_id": 71, "collection_name": source.version}
        for query, title in probes.items():
            result = store.retrieve(query, top_k=3, **scope)
            assert len(result.passages) == 1
            assert result.passages[0].text.startswith(title)
            assert result.passages[0].source_file == "golden.md"
        unrelated = store.retrieve("Travelling to distant galaxies by spacecraft.", top_k=3, **scope)
        assert not unrelated.has_context and unrelated.error
        request_count = len(remote.requests)
        assert len(store.load_policy_passages(**scope)) == 3
        assert len(remote.requests) == request_count
