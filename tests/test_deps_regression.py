"""Network-free characterization and regression tests for upgraded dependencies.

Tests exercise real application code paths (never library version assertions) and use only the
synthetic ACME Safety Code corpus.
"""

from __future__ import annotations

import subprocess
import sys
import warnings

import pytest
import yaml

from tests.helpers import make_pdf
from tests.helpers_server import BASIC, CSRF
from vedun import config as C
from vedun.convert import Block, blocks_from_docling, crop_figures, render_markdown
from vedun.rerank import RERANK_STATS, RerankError
from vedun.rerank_jev import JevBackend
from vedun.units import parse_markdown, split_front_matter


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


# ------------------------------------------------------------------ PyYAML
def test_split_front_matter_edge_cases_and_special_scalars():
    assert split_front_matter("---\n---\n\nBody text.\n") == ({}, "Body text.\n")
    assert split_front_matter("Plain body without front matter.\n") == ({}, "Plain body without front matter.\n")
    unclosed = "---\nds: 9-9\ntitle: Missing terminator\n"
    assert split_front_matter(unclosed) == ({}, unclosed)

    front = {
        "ds": "9-9",
        "title": 'Lakiernie: "strefa A" — próba\nwieloliniowa',
        "edition": "2026-04",
        "source_sha256": "123456e7890",
        "converted_at": "2026-12-21T20:15:00Z",
        "pages": 4,
    }
    blocks = [Block(kind="heading", text="1.0 SCOPE", page=1, page_end=1, level=2)]
    md = render_markdown(blocks, front, "../figures/9-9_202604")
    parsed_front, _units = parse_markdown(md)
    assert parsed_front == front


def test_split_front_matter_merge_keys():
    md = (
        "---\n"
        "defaults: &defaults\n"
        "  edition: '2026-04'\n"
        "  pages: 2\n"
        "  meta: &meta\n"
        "    converter: docling\n"
        "    lang: pl\n"
        "doc:\n"
        "  <<: *defaults\n"
        "  pages: 5\n"
        "  title: Workshop Rules\n"
        "  meta:\n"
        "    <<: *meta\n"
        "    lang: en\n"
        "---\n\n"
        "## 1.0 SCOPE\n\nText.\n"
    )
    front, body = split_front_matter(md)
    assert front["doc"]["edition"] == "2026-04"
    assert front["doc"]["pages"] == 5
    assert front["doc"]["title"] == "Workshop Rules"
    assert front["doc"]["meta"] == {"converter": "docling", "lang": "en"}
    assert body.startswith("## 1.0 SCOPE")


def test_split_front_matter_rejects_oversized_base60_scalar():
    """CVE-2026-142207 regression: PyYAML SafeConstructor caps base60 int places (RED on 6.0.4, GREEN on 6.0.5)."""
    oversized = "1:" + "0:" * 1001 + "0"
    md = f"---\nlimit: {oversized}\n---\n\nBody.\n"
    with pytest.raises(yaml.constructor.ConstructorError, match="sexagesimal int"):
        split_front_matter(md)


# ------------------------------------------------------------------ Docling (offline, skipped in CI)
def _table_data(rows: list[list[str]]):
    from docling_core.types.doc import TableCell, TableData

    cells = []
    for r_idx, row in enumerate(rows):
        for c_idx, text in enumerate(row):
            cells.append(
                TableCell(
                    start_row_offset_idx=r_idx,
                    end_row_offset_idx=r_idx + 1,
                    start_col_offset_idx=c_idx,
                    end_col_offset_idx=c_idx + 1,
                    text=text,
                    column_header=(r_idx == 0),
                )
            )
    return TableData(table_cells=cells, num_rows=len(rows), num_cols=len(rows[0]))


def test_docling_pipeline_options_contract_without_deprecation():
    pytest.importorskip("docling")
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
    from docling.document_converter import DocumentConverter, PdfFormatOption

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", DeprecationWarning)
        for fast_tables, expected_mode in ((True, TableFormerMode.FAST), (False, TableFormerMode.ACCURATE)):
            opts = PdfPipelineOptions()
            opts.do_ocr = False
            opts.do_table_structure = True
            opts.table_structure_options.mode = TableFormerMode.FAST if fast_tables else TableFormerMode.ACCURATE
            opts.table_structure_options.do_cell_matching = True
            conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
            assert opts.table_structure_options.mode == expected_mode
            assert opts.table_structure_options.do_cell_matching is True
            assert InputFormat.PDF in conv.format_to_options

    layout_deprecations = [
        str(w.message)
        for w in caught
        if issubclass(w.category, DeprecationWarning) and "LayoutOptions" in str(w.message)
    ]
    assert layout_deprecations == []


def test_docling_document_blocks_tables_lists_and_roundtrip():
    pytest.importorskip("docling")
    from docling_core.types.doc import (
        BoundingBox,
        CoordOrigin,
        DocItemLabel,
        DoclingDocument,
        ProvenanceItem,
        Size,
    )

    def prov(page_no: int, top: float = 100.0) -> ProvenanceItem:
        return ProvenanceItem(
            page_no=page_no,
            bbox=BoundingBox(l=40.0, t=top, r=500.0, b=top + 20.0, coord_origin=CoordOrigin.TOPLEFT),
            charspan=(0, 0),
        )

    doc = DoclingDocument(name="acme-9-9")
    doc.add_page(page_no=1, size=Size(width=595.0, height=842.0))
    doc.add_page(page_no=2, size=Size(width=595.0, height=842.0))

    # Furniture and contents before "1.0" must be skipped by blocks_from_docling
    doc.add_text(DocItemLabel.TEXT, "Test Sheet", prov=prov(1, 20.0))
    doc.add_text(DocItemLabel.TEXT, "Table of Contents", prov=prov(1, 40.0))

    # Nested section headers and list items
    doc.add_heading("1.0 SCOPE", level=1, prov=prov(1, 80.0))
    doc.add_text(DocItemLabel.TEXT, "Applies to paint cabinets.", prov=prov(1, 110.0))
    doc.add_heading("2.0 REQUIREMENTS", level=1, prov=prov(1, 140.0))
    doc.add_heading("2.1 Paint Storage", level=2, prov=prov(1, 170.0))
    list_group = doc.add_list_group()
    doc.add_list_item("Keep lids closed.", enumerated=False, marker="•", parent=list_group, prov=prov(1, 200.0))
    doc.add_list_item("Label every drum.", enumerated=True, marker="A.", parent=list_group, prov=prov(1, 220.0))

    # Captioned table continued across pages 1 -> 2 (repeated header must merge cleanly)
    cap1 = doc.add_text(DocItemLabel.CAPTION, "Table 2.1.1. Storage limits", prov=prov(1, 260.0))
    doc.add_table(
        _table_data([["Material", "Limit"], ["Paint", "45 kg"]]),
        caption=cap1,
        prov=prov(1, 280.0),
    )
    cap2 = doc.add_text(DocItemLabel.CAPTION, "Table 2.1.1. Storage limits (continued)", prov=prov(2, 60.0))
    doc.add_table(
        _table_data([["Material", "Limit"], ["Solvent", "20 kg"]]),
        caption=cap2,
        prov=prov(2, 80.0),
    )

    blocks = blocks_from_docling(doc, title="Test Sheet", ds="9-9")
    texts = [b.text for b in blocks]
    assert "Table of Contents" not in texts
    assert "1.0 SCOPE" in texts
    assert "2.0 REQUIREMENTS" in texts
    assert "2.1 Paint Storage" in texts
    assert "- Keep lids closed." in texts
    assert "A. Label every drum." in texts

    tables = [b for b in blocks if b.kind == "table"]
    assert len(tables) == 1
    assert tables[0].page == 1 and tables[0].page_end == 2
    assert tables[0].text.count("| Material") == 1
    assert "Paint" in tables[0].text and "Solvent" in tables[0].text

    front = {"ds": "9-9", "title": "Test Sheet", "edition": "2026-10", "pages": 2}
    md = render_markdown(blocks, front, "../figures/9-9_202610")
    parsed_front, units = parse_markdown(md)
    assert parsed_front == front
    by_id = {u.unit_id: u for u in units}
    assert {"1.0", "2.0", "2.1", "Table 2.1.1"} <= set(by_id)
    assert by_id["2.1"].parent == "2.0"
    assert "Solvent" in by_id["Table 2.1.1"].text


def test_docling_crop_figures_with_real_bbox_and_synthetic_pdf(tmp_path):
    pytest.importorskip("docling")
    from docling_core.types.doc import BoundingBox, CoordOrigin, DocItemLabel, DoclingDocument, ProvenanceItem, Size
    from PIL import Image

    pdf_path = make_pdf(tmp_path / "9-9_202610.pdf", [(50, 80, "1.0 SCOPE"), (50, 120, "Diagram area")])
    doc = DoclingDocument(name="acme-fig")
    doc.add_page(page_no=1, size=Size(width=595.0, height=842.0))
    doc.add_heading("1.0 SCOPE", level=1)
    cap = doc.add_text(DocItemLabel.CAPTION, "Figure 1.1. Sample layout")
    bbox = BoundingBox(l=40.0, t=220.0, r=240.0, b=100.0, coord_origin=CoordOrigin.BOTTOMLEFT)
    doc.add_picture(caption=cap, prov=ProvenanceItem(page_no=1, bbox=bbox, charspan=(0, 0)))

    blocks = blocks_from_docling(doc, title="Test Sheet", ds="9-9")
    fig_blocks = [b for b in blocks if b.kind == "figure"]
    assert len(fig_blocks) == 1

    fig_dir = tmp_path / "figures" / "9-9_202610"
    count = crop_figures(pdf_path, blocks, doc, fig_dir, ds="9-9", ed_tag="202610")
    assert count == 1
    out_file = fig_dir / fig_blocks[0].extra["file"]
    assert out_file.exists()
    with Image.open(out_file) as img:
        w, h = img.size
    # bbox is 200x120 pt (+6 pt padding on each side) rendered at 170 DPI
    assert 480 <= w <= 520
    assert 290 <= h <= 330
    assert fig_blocks[0].extra["size"] == (w, h)


# ------------------------------------------------------------------ FastAPI
def test_fastapi_import_and_app_create_emit_no_opentelemetry_logs_deprecation():
    """FastAPI 0.165.2+ regression: no opentelemetry._logs DeprecationWarning on OpenTelemetry 1.46 (RED on 0.165.1)."""
    proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "default::DeprecationWarning",
            "-c",
            "import fastapi.telemetry._api; import vedun.server.app",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "opentelemetry._logs" not in proc.stderr


def test_fastapi_sync_multipart_upload_with_all_form_flags_and_error_cleanup(client, server_kb):
    files = [
        ("files", ("1-1_202601.pdf", b"%PDF-1.7 first", "application/pdf")),
        ("files", ("2-2_202601.pdf", b"%PDF-1.7 second", "application/pdf")),
    ]
    data = {
        "fetch_from_source": "false",
        "only": "9-9 1-1",
        "include_missing": "true",
        "dry_run": "true",
        "force": "false",
        "no_embed": "true",
    }
    resp = client.post("/api/jobs/sync", files=files, data=data)
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert resp.json()["uploaded"] == ["1-1_202601.pdf", "2-2_202601.pdf"]

    params = client.get(f"/api/jobs/{job_id}").json()["params"]
    assert params["uploaded"] == ["1-1_202601.pdf", "2-2_202601.pdf"]
    assert params["fetch_from_source"] is False
    assert params["only"] == ["9-9", "1-1"]
    assert params["include_missing"] is True
    assert params["dry_run"] is True
    assert params["force"] is False
    assert params["no_embed"] is True

    # Invalid second file must reject the whole request and clean up only its staged PDFs
    incoming = server_kb.pdf_dir / ".incoming"
    bad_files = [
        ("files", ("3-3_202601.pdf", b"%PDF-1.7 valid", "application/pdf")),
        ("files", ("4-4_202601.pdf", b"not-a-pdf", "application/pdf")),
    ]
    bad = client.post("/api/jobs/sync", files=bad_files, data={"dry_run": "true"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "bad_request"
    assert not (incoming / "3-3_202601.pdf").exists()
    assert not (incoming / "4-4_202601.pdf").exists()


def test_fastapi_error_handlers_and_mcp_openapi_contract(client, raw_client):
    api_422 = client.get("/api/search", params={"q": "x", "limit": 999})
    assert api_422.status_code == 422
    err_422 = api_422.json()["error"]
    assert err_422["code"] == "validation_error" and err_422["status"] == 422 and err_422["details"]

    api_404 = client.get("/api/toc/8-8")
    assert api_404.status_code == 404
    assert api_404.json()["error"]["code"] == "not_found" and api_404.json()["error"]["status"] == 404

    web_404 = raw_client.get("/no-such-dashboard-page", headers=BASIC)
    assert web_404.status_code == 404
    assert (
        "error" not in web_404.json()
        if web_404.headers.get("content-type", "").startswith("application/json")
        else True
    )

    web_400 = raw_client.post(
        "/verify",
        headers={**BASIC, **CSRF},
        data={"doc_id": "9-9", "ref": "2.3.2.4", "quote": "x"},
    )
    assert web_400.status_code == 400
    assert "error" not in web_400.json() and "detail" in web_400.json()

    mcp_no_slash = client.get("/mcp", follow_redirects=False)
    assert mcp_no_slash.status_code == 405

    spec = client.get("/api/openapi.json").json()["paths"]
    assert "/api/collection" in spec and "/api/jobs/sync" in spec
    assert "/" not in spec and "/documents" not in spec and "/sync" not in spec

    # Ensure dashboard CSRF path also works smoothly with HTML responses
    csrf_resp = raw_client.get("/documents", headers={**BASIC, **CSRF})
    assert csrf_resp.status_code == 200 and "text/html" in csrf_resp.headers["content-type"]


def test_fastapi_lifespan_starts_and_stops_job_worker(server_kb):
    from fastapi.testclient import TestClient

    from vedun.server import jobs
    from vedun.server.app import create_app

    with TestClient(create_app()) as c:
        assert c.get("/api/health").status_code == 200
        assert jobs.worker_alive() is True
    assert jobs.worker_alive() is False


# ------------------------------------------------------------------ pypdfium2
def test_pypdfium2_pdftext_reads_pages_count_and_metadata_title(tmp_path):
    from vedun import pdftext

    pdf_titled = make_pdf(
        tmp_path / "9-9_202610.pdf",
        [(50, 80, "1.0 SCOPE"), (50, 110, "Limit paint stock to 45 kg.")],
        title="  ACME Paint Storage  ",
    )
    pdf_untitled = make_pdf(tmp_path / "1-1_202610.pdf", [(50, 80, "Plain text")])

    assert pdftext.page_count(pdf_titled) == 1
    assert pdftext.metadata_title(pdf_titled) == "ACME Paint Storage"
    assert pdftext.metadata_title(pdf_untitled) == ""

    pages = pdftext.page_texts(pdf_titled)
    assert len(pages) == 1
    assert "1.0 SCOPE" in pages[0] and "45 kg" in pages[0]
    assert "\r" not in pages[0]
    assert pdftext.page_texts(pdf_titled, max_pages=0) == []
    assert pdftext.page_texts(pdf_titled, max_pages=5) == pages


# ------------------------------------------------------------------ python-multipart
def test_multipart_sync_upload_accepts_rfc2046_preamble(client, server_kb):
    """python-multipart 0.0.37 regression (PR #260): preamble before first boundary is ignored (RED on 0.0.34)."""
    boundary = "vedunpreamblebound"
    body = (
        f"This is an RFC 2046 preamble before the first boundary.\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="dry_run"\r\n'
        f"\r\n"
        f"true\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="files"; filename="1-1_202601.pdf"\r\n'
        f"Content-Type: application/pdf\r\n"
        f"\r\n"
        f"%PDF-1.7 preamble test\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    resp = client.post(
        "/api/jobs/sync",
        content=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status_code == 202, resp.text
    assert resp.json()["uploaded"] == ["1-1_202601.pdf"]


def test_multipart_sync_upload_rejects_bare_lf_in_part_header(client, server_kb):
    """python-multipart 0.0.37 regression (PR #260): bare LF inside a part header value is rejected (RED on 0.0.34)."""
    boundary = "vedunbarelfbound"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="files"; filename="1-1_202601.pdf"\r\n'
        f"Content-Type: application/pdf\nX-Smuggled: 1\r\n"
        f"\r\n"
        f"%PDF-1.7 smuggled\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    resp = client.post(
        "/api/jobs/sync",
        content=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert resp.status_code == 400
    assert not list((server_kb.pdf_dir / ".incoming").glob("*.pdf"))


def test_multipart_sync_upload_rejects_repeated_windows_drive_prefix_filename(client, server_kb):
    """python-multipart 0.0.36 security characterization (PR #392): repeated drive prefixes never stage a file."""
    resp = client.post(
        "/api/jobs/sync",
        files=[("files", ("C:D:1-1_202601.pdf", b"%PDF-1.7 test", "application/pdf"))],
        data={"dry_run": "true"},
    )
    assert resp.status_code == 400
    assert not list((server_kb.pdf_dir / ".incoming").glob("*.pdf"))


# ------------------------------------------------------------------ MCP (2.4.x / sse-starlette 5.x)
def test_mcp_streamable_http_rejects_deeply_nested_json_with_parse_error_and_id(raw_client):
    """mcp 2.4.1 regression (PR #4170): pydantic_core.from_json rejects deep nesting as -32700 with id (RED on 2.3.0)."""
    from tests.helpers_mcp import MCP_KEY

    nested = "[" * 200 + "0" + "]" * 200
    body = '{"jsonrpc":"2.0","id":7,"method":"tools/list","params":{"deep":' + nested + "}}"
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": "tools/list",
        **MCP_KEY,
    }
    resp = raw_client.post("/mcp", headers=headers, content=body)
    assert resp.status_code == 400, resp.text
    payload = resp.json()
    assert payload["id"] == 7
    assert payload["error"]["code"] == -32700


# ------------------------------------------------------------------ Uvicorn
def test_uvicorn_config_loads_vedun_app_with_container_flags():
    import uvicorn

    from vedun.server.app import app

    cfg = uvicorn.Config("vedun.server.app:app", host="127.0.0.1", port=0, workers=1, server_header=False)
    cfg.load()
    assert cfg.loaded is True
    assert getattr(cfg.loaded_app, "app", cfg.loaded_app) is app
    assert cfg.http_protocol_class is not None
    assert cfg.server_header is False
