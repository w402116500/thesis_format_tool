
import json
import urllib.error
from pathlib import Path

import pytest

from tools.rebuild import (
    PDF_VISUAL_REVIEW_SCHEMA_VERSION,
    PdfVisualReviewItem,
    PdfVisualReviewResult,
    ZaGeminiConfig,
    ZaGeminiVisualQaClient,
    load_za_gemini_config,
)
from tools.rebuild.visual_qa import ZA_GEMINI_PROVIDER_NAME
from tools.rebuild import visual_qa


def _fake_pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF")
    return path


def test_za_gemini_config_loads_env_without_exposing_secret(tmp_path: Path, monkeypatch):
    for key in ["ZA_GEMINI_BASE_URL", "ZA_GEMINI_API_KEY", "ZA_GEMINI_MODEL_NAME"]:
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / ".env"
    env.write_text(
        "ZA_GEMINI_BASE_URL=https://docs.example.invalid/v1\n"
        "ZA_GEMINI_API_KEY=secret-token\n"
        "ZA_GEMINI_MODEL_NAME=gemini-test\n",
        encoding="utf-8",
    )

    config = load_za_gemini_config(env_path=env, environ={})

    assert config.is_configured is True
    assert config.model_name == "gemini-test"
    assert config.redacted()["api_key_present"] is True
    assert "secret-token" not in json.dumps(config.redacted(), ensure_ascii=False)
    assert config.capability_probe()["non_streaming_http"] is True
    assert config.capability_probe()["streaming"] == "not_assumed"
    assert config.api_version == "v1beta"


def test_missing_config_returns_unavailable_visual_review(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")
    out_json = tmp_path / "pdf_visual_review.json"
    client = ZaGeminiVisualQaClient(ZaGeminiConfig(), transport=lambda *_: pytest.fail("transport must not run"))

    result = client.review_pdf(pdf, task_id="task-visual", out_json=out_json)

    assert result.schema_version == PDF_VISUAL_REVIEW_SCHEMA_VERSION
    assert result.status == "UNAVAILABLE"
    assert result.items[0].issue_type == "visual_qa_unavailable"
    persisted = out_json.read_text(encoding="utf-8")
    assert "ZA_GEMINI_API_KEY" not in persisted
    assert "secret" not in persisted.lower()
    assert "%PDF" not in persisted


def test_successful_pdf_review_uses_non_streaming_generate_content_payload(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")
    out_json = tmp_path / "pdf_visual_review.json"
    captured = {}

    def transport(url, headers, payload, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["payload"] = payload
        captured["timeout"] = timeout
        assert headers["Authorization"] == "Bearer secret-token"
        assert payload["generationConfig"]["response_mime_type"] == "application/json"
        parts = payload["contents"][0]["parts"]
        assert parts[1]["inline_data"]["mime_type"] == "application/pdf"
        assert parts[1]["inline_data"]["data"]
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    {
                                        "schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION,
                                        "summary": {"status": "WARNING", "page_count": 1},
                                        "items": [
                                            {
                                                "visual_issue_id": "V-000001",
                                                "page": 1,
                                                "severity": "WARNING",
                                                "issue_type": "margin_suspicious",
                                                "region": "页面上半部分",
                                                "description": "标题区域疑似留白过大",
                                                "suggestion": "请人工核对模板标题区",
                                                "position_id": "P-000001",
                                            }
                                        ],
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        ]
                    }
                }
            ]
        }

    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(
            base_url="https://gateway.example.invalid/v1",
            api_key="secret-token",
            model_name="gemini-3-flash-preview",
        ),
        transport=transport,
        timeout_seconds=30,
    )

    result = client.review_pdf(pdf, task_id="task-visual", out_json=out_json)

    assert result.status == "WARNING"
    assert result.provider == ZA_GEMINI_PROVIDER_NAME
    assert result.model_name == "gemini-3-flash-preview"
    assert result.items[0].position_id == "P-000001"
    assert captured["url"] == "https://gateway.example.invalid/v1/models/gemini-3-flash-preview:generateContent"
    persisted = json.loads(out_json.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == PDF_VISUAL_REVIEW_SCHEMA_VERSION
    assert "secret-token" not in out_json.read_text(encoding="utf-8")
    assert captured["payload"]["contents"][0]["parts"][1]["inline_data"]["data"] not in out_json.read_text(encoding="utf-8")


def test_root_base_url_uses_gemini_v1beta_api_path_by_default(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")

    def transport(*_):
        return {"schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION, "items": []}

    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(base_url="https://api.zetatechs.com", api_key="k", model_name="gemini-test"),
        transport=transport,
    )

    result = client.review_pdf(pdf, task_id="task-root-url")

    assert result.status == "PASS"
    assert client.endpoint_url() == "https://api.zetatechs.com/v1beta/models/gemini-test:generateContent"


def test_explicit_api_version_is_used_for_root_base_url():
    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(
            base_url="https://gateway.example.invalid",
            api_key="k",
            model_name="gemini-test",
            api_version="v1",
        ),
        transport=lambda *_: {"schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION, "items": []},
    )

    assert client.endpoint_url() == "https://gateway.example.invalid/v1/models/gemini-test:generateContent"


def test_urllib_transport_retries_transient_url_errors(monkeypatch):
    calls = {"count": 0}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"schema_version":"pdf_visual_review.v1","items":[]}'

    def fake_urlopen(*_, **__):
        calls["count"] += 1
        if calls["count"] == 1:
            raise urllib.error.URLError("temporary EOF")
        return _Response()

    monkeypatch.setattr(visual_qa.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(visual_qa.time, "sleep", lambda *_: None)

    response = visual_qa._urllib_transport(
        "https://gateway.example.invalid/v1beta/models/m:generateContent",
        {"Content-Type": "application/json"},
        {"contents": []},
        1,
        attempts=2,
    )

    assert response["schema_version"] == PDF_VISUAL_REVIEW_SCHEMA_VERSION
    assert calls["count"] == 2


def test_visual_review_response_can_be_direct_json_and_infers_pass(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")

    def transport(*_):
        return {"schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION, "items": []}

    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(base_url="https://example.invalid/{model}:generateContent", api_key="k", model_name="m"),
        transport=transport,
    )

    result = client.review_pdf(pdf, task_id="task-pass")

    assert result.status == "PASS"
    assert result.items == []
    assert client.endpoint_url() == "https://example.invalid/m:generateContent"


def test_visual_review_normalizes_provider_severity_and_status_aliases(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")

    def transport(*_):
        return {
            "schema_version": PDF_VISUAL_REVIEW_SCHEMA_VERSION,
            "summary": {"status": "warn"},
            "items": [
                {
                    "visual_issue_id": "V-ALIAS-1",
                    "page": 1,
                    "severity": "ERROR",
                    "issue_type": "layout",
                    "description": "严重版式问题",
                },
                {
                    "visual_issue_id": "V-ALIAS-2",
                    "page": 2,
                    "severity": "low",
                    "issue_type": "spacing",
                    "description": "轻微留白问题",
                },
            ],
        }

    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(base_url="https://example.invalid/v1", api_key="k", model_name="m"),
        transport=transport,
    )

    result = client.review_pdf(pdf, task_id="task-alias")

    assert result.status == "BLOCKING"
    assert [item.severity for item in result.items] == ["BLOCKING", "INFO"]
    assert result.summary["severity_counts"] == {"BLOCKING": 1, "INFO": 1}


def test_invalid_provider_response_degrades_to_unavailable_and_redacts_key(tmp_path: Path):
    pdf = _fake_pdf(tmp_path / "formatted.pdf")
    out_json = tmp_path / "pdf_visual_review.json"

    def transport(*_):
        raise RuntimeError("boom secret-token")

    client = ZaGeminiVisualQaClient(
        ZaGeminiConfig(base_url="https://example.invalid/v1", api_key="secret-token", model_name="gemini-test"),
        transport=transport,
    )

    result = client.review_pdf(pdf, task_id="task-error", out_json=out_json)

    assert result.status == "UNAVAILABLE"
    assert result.summary["error_type"] == "RuntimeError"
    assert "secret-token" not in result.summary["message"]
    assert "***REDACTED***" in result.summary["message"]
    assert "secret-token" not in out_json.read_text(encoding="utf-8")


def test_pdf_visual_review_schema_validation_round_trip(tmp_path: Path):
    result = PdfVisualReviewResult.create(
        task_id="task-schema",
        status="BLOCKING",
        pdf_path=tmp_path / "formatted.pdf",
        model_name="gemini-test",
        items=[
            PdfVisualReviewItem(
                visual_issue_id="V-000001",
                page=2,
                severity="BLOCKING",
                issue_type="table_overflow",
                region="页面下方",
                description="表格超出版心",
                suggestion="调整表格宽度",
                position_id="P-000002",
            )
        ],
    )
    path = result.write_json(tmp_path / "pdf_visual_review.json")

    loaded = PdfVisualReviewResult.read_json(path)

    assert loaded.status == "BLOCKING"
    assert loaded.summary["requires_human_review"] is True
    assert loaded.items[0].issue_type == "table_overflow"
    with pytest.raises(ValueError, match="PASS visual review"):
        PdfVisualReviewResult.create(
            task_id="bad",
            status="PASS",
            items=[
                PdfVisualReviewItem(
                    visual_issue_id="V-1",
                    page=1,
                    severity="BLOCKING",
                    issue_type="x",
                    region=None,
                    description="blocking",
                )
            ],
        )
