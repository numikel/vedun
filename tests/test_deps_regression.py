"""Network-free regression tests for upgraded dependencies (jev-reranker, PyYAML)."""

from __future__ import annotations

import pytest

from vedun import config as C
from vedun.convert import Block, render_markdown
from vedun.rerank import RERANK_STATS, RerankError
from vedun.rerank_jev import JevBackend
from vedun.units import parse_markdown


def test_jev_backend_rerank_and_relevance_without_network(monkeypatch):
    import jev_reranker

    calls: list[tuple[str, tuple, dict]] = []

    class _StubJev:
        def __init__(self, *, dotenv_path=None):
            calls.append(("init", (), {"dotenv_path": dotenv_path}))

        def rerank(self, query, documents, **kwargs):
            calls.append(("rerank", (query, documents), kwargs))
            return {
                "results": [
                    {"document_index": 2, "score": 0.91},
                    {"document_index": 0, "score": 0.35},
                ],
                "usage": {"input_tokens": 20, "output_tokens": 5},
            }

        def relevance_rerank(self, query, documents, **kwargs):
            calls.append(("relevance_rerank", (query, documents), kwargs))
            return {
                "results": [{"document_index": 1, "score": 0.84}],
                "detail": {"usage": {"input_tokens": 11, "output_tokens": 2}},
            }

    monkeypatch.setattr(jev_reranker, "JevReranker", _StubJev)
    spec = C.RerankSpec(key="jev-unit-test", api_id="jev", backend="jev")
    RERANK_STATS.pop(spec.key, None)

    backend = JevBackend(spec)
    assert calls[0] == ("init", (), {"dotenv_path": None})

    assert backend.rerank("paint storage", []) == []
    scores = backend.rerank("paint storage", ["doc a", "doc b", "doc c"])
    assert scores == [0.35, 0.0, 0.91]
    assert backend.stats.calls == 1
    assert backend.stats.docs == 3
    assert backend.stats.tokens == 25

    rel = backend.relevance("paint storage", ["doc a", "doc b"], threshold=0.5)
    assert rel == [(1, 0.84)]
    assert calls[-1][2]["threshold"] == 0.5
    assert backend.stats.calls == 2
    assert backend.stats.tokens == 38

    RERANK_STATS.pop(spec.key, None)


def test_jev_backend_wraps_runtime_errors(monkeypatch):
    import jev_reranker

    class _FailingJev:
        def __init__(self, *, dotenv_path=None):
            pass

        def rerank(self, query, documents, **kwargs):
            raise RuntimeError("upstream timeout")

    monkeypatch.setattr(jev_reranker, "JevReranker", _FailingJev)
    spec = C.RerankSpec(key="jev-err-test", api_id="jev", backend="jev")
    RERANK_STATS.pop(spec.key, None)

    backend = JevBackend(spec)
    with pytest.raises(RerankError, match="RuntimeError: upstream timeout"):
        backend.rerank("q", ["doc"])
    assert backend.stats.failures == 1

    RERANK_STATS.pop(spec.key, None)


def test_pyyaml_render_and_parse_markdown_roundtrip():
    front = {
        "ds": "9-9",
        "title": "Magazynowanie farb i lakierów: próba",
        "edition": "2026-04",
        "edition_label": "April 2026",
        "pages": 2,
    }
    blocks = [
        Block(kind="heading", text="2.0 REQUIREMENTS", page=1, page_end=1, level=2),
        Block(kind="heading", text="2.1 Storage Limits", page=1, page_end=1, level=3),
        Block(kind="para", text="Limit stock to 45 kg per cabinet.", page=1, page_end=1),
    ]
    md = render_markdown(blocks, front, "figures/9-9_202604")
    parsed_front, units = parse_markdown(md)

    assert parsed_front == front
    ids = [u.unit_id for u in units]
    assert "2.0" in ids and "2.1" in ids
    clause = next(u for u in units if u.unit_id == "2.1")
    assert "45 kg per cabinet" in clause.text
