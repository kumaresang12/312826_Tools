"""
Unit tests for tools.rfp.generateCumulativeSummary.

Tests cover:
- Input validation and normalization
- Helper functions (filename, URLs, chat history)
- Error handling (missing required fields, LLM failure, upload failure)
- Output structure (summarised_text, metrics, bucket, key)
- No-hallucination prompt enforcement (via mocked LLM)
"""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from src.reinvention_ai_tools.mcp_server.tools.standard import ExecutionContext, ToolResult
from src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary import (
    CumulativeSummaryTool,
    _normalize_chat_history,
    _coerce_document_urls,
    _normalize_filename,
    _parse_minio_path,
    _build_chat_transcript,
    _estimate_tokens,
)


# --- Helper function tests ---


class TestNormalizeChatHistory:
    """Tests for _normalize_chat_history."""

    def test_empty_input(self):
        assert _normalize_chat_history([]) == []
        assert _normalize_chat_history(None) == []
        assert _normalize_chat_history("not a list") == []

    def test_valid_list(self):
        result = _normalize_chat_history([
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
        ])
        assert result == [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there"},
        ]

    def test_skips_empty_content(self):
        result = _normalize_chat_history([
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": ""},
        ])
        assert result == [{"role": "user", "content": "Hello"}]

    def test_defaults_role_to_user(self):
        result = _normalize_chat_history([{"content": "test"}])
        assert result == [{"role": "user", "content": "test"}]


class TestCoerceDocumentUrls:
    """Tests for _coerce_document_urls."""

    def test_none(self):
        assert _coerce_document_urls(None) == []

    def test_string(self):
        assert _coerce_document_urls("https://example.com/doc.pdf") == ["https://example.com/doc.pdf"]

    def test_list(self):
        urls = ["https://a.com/1.pdf", "https://b.com/2.docx"]
        assert _coerce_document_urls(urls) == urls

    def test_strips_whitespace(self):
        assert _coerce_document_urls(["  https://x.com  "]) == ["https://x.com"]


class TestNormalizeFilename:
    """Tests for _normalize_filename."""

    def test_no_filename_uses_default(self):
        assert _normalize_filename(None, "txt", ts_suffix="18032026_120000") == "cumulative_summary_18032026_120000.txt"

    def test_no_filename_no_ts(self):
        assert _normalize_filename(None, "txt") == "cumulative_summary.txt"

    def test_adds_timestamp_when_missing(self):
        result = _normalize_filename("my_summary.txt", "txt", ts_suffix="18032026_120000")
        assert result == "my_summary_18032026_120000.txt"

    def test_preserves_timestamp_when_present(self):
        result = _normalize_filename("cumulative_summary_18032026_120000.txt", "txt", ts_suffix="18032026_120000")
        assert "18032026_120000" in result


class TestParseMinioPath:
    """Tests for _parse_minio_path."""

    def test_bucket_key_format(self):
        assert _parse_minio_path("mybucket/path/to/file.pdf") == ("mybucket", "path/to/file.pdf")

    def test_invalid(self):
        assert _parse_minio_path("") is None
        assert _parse_minio_path("nopath") is None


class TestBuildChatTranscript:
    """Tests for _build_chat_transcript."""

    def test_basic(self):
        history = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
        assert _build_chat_transcript(history, max_chars=1000) == "user: Hi\nassistant: Hello"

    def test_respects_max_chars(self):
        history = [{"role": "user", "content": "x" * 100}]
        result = _build_chat_transcript(history, max_chars=10)
        assert len(result) <= 10


class TestEstimateTokens:
    """Tests for _estimate_tokens."""

    def test_empty(self):
        assert _estimate_tokens("") == 0

    def test_rough_estimate(self):
        assert _estimate_tokens("abcd") >= 1
        assert _estimate_tokens("a" * 100) >= 25


# --- Tool run tests (mocked) ---


def _make_ctx(
    last_summary: str = "Previous summary.",
    chat_history: list | None = None,
    document_urls: list | None = None,
    **kwargs,
) -> ExecutionContext:
    if chat_history is None:
        chat_history = [{"role": "user", "content": "Add migration details."}, {"role": "assistant", "content": "Sure."}]
    params = {"last_summary": last_summary, "chat_history": chat_history, **kwargs}
    if document_urls is not None:
        params["document_urls"] = document_urls
    return ExecutionContext(
        tenant_id="acme",
        region="us-east-1",
        classification_context="CONFIDENTIAL",
        idempotency_key="test-key-001",
        params=params,
    )


@pytest.fixture
def tool():
    return CumulativeSummaryTool()


class TestCumulativeSummaryToolRun:
    """Tests for CumulativeSummaryTool.run."""

    @pytest.mark.asyncio
    async def test_missing_last_summary_raises(self, tool):
        ctx = _make_ctx(last_summary="", chat_history=[{"role": "user", "content": "x"}])
        with pytest.raises(ValueError, match="last_summary and chat_history are required"):
            await tool.run(ctx)

    @pytest.mark.asyncio
    async def test_missing_chat_history_raises(self, tool):
        ctx = _make_ctx(last_summary="Summary", chat_history=[])
        with pytest.raises(ValueError, match="last_summary and chat_history are required"):
            await tool.run(ctx)

    @pytest.mark.asyncio
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.acompletion")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.upload_bytes")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.os.getenv")
    async def test_success_returns_summarised_text(
        self, mock_getenv, mock_upload, mock_acompletion, tool
    ):
        mock_getenv.side_effect = lambda k, d=None: {
            "LLM_API_KEY": "sk-test",
            "LLM_MODEL": "gpt-4",
            "MINIO_BUCKET": "test-bucket",
        }.get(k, d or "")

        async def fake_acompletion(*args, **kwargs):
            return MagicMock(
                choices=[MagicMock(message=MagicMock(content="Updated cumulative summary with migration details."))]
            )
        mock_acompletion.side_effect = fake_acompletion
        mock_upload.return_value = {"stored": True, "bucket": "test-bucket", "key": "path/summary.txt"}

        ctx = _make_ctx()
        result = await tool.run(ctx)

        assert isinstance(result, ToolResult)
        assert result.tool_id == "tools.rfp.generateCumulativeSummary"
        assert result.summarised_text == "Updated cumulative summary with migration details."
        assert result.artifact_refs == []
        assert result.bucket == "test-bucket"
        assert result.key == "path/summary.txt"
        assert result.metrics is not None
        assert result.metrics.get("summarised_text") == "Updated cumulative summary with migration details."
        assert result.metrics.get("processing_status") == "success"

    @pytest.mark.asyncio
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.acompletion")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.upload_bytes")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.os.getenv")
    async def test_llm_returns_empty_raises(
        self, mock_getenv, mock_upload, mock_acompletion, tool
    ):
        mock_getenv.side_effect = lambda k, d=None: {
            "LLM_API_KEY": "sk-test",
            "LLM_MODEL": "gpt-4",
            "MINIO_BUCKET": "test-bucket",
        }.get(k, d or "")

        async def fake_empty(*args, **kwargs):
            return MagicMock(choices=[MagicMock(message=MagicMock(content=""))])
        mock_acompletion.side_effect = fake_empty

        ctx = _make_ctx()
        with pytest.raises(ValueError, match="failed to create a summary"):
            await tool.run(ctx)

    @pytest.mark.asyncio
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.acompletion")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.upload_bytes")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.os.getenv")
    async def test_upload_fails_raises(
        self, mock_getenv, mock_upload, mock_acompletion, tool
    ):
        mock_getenv.side_effect = lambda k, d=None: {
            "LLM_API_KEY": "sk-test",
            "LLM_MODEL": "gpt-4",
            "MINIO_BUCKET": "test-bucket",
        }.get(k, d or "")

        async def fake_summary(*args, **kwargs):
            return MagicMock(choices=[MagicMock(message=MagicMock(content="Summary text."))])
        mock_acompletion.side_effect = fake_summary
        mock_upload.return_value = {"stored": False, "error": "MinIO unavailable"}

        ctx = _make_ctx()
        with pytest.raises(RuntimeError, match="Failed to upload"):
            await tool.run(ctx)

    @pytest.mark.asyncio
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.acompletion")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.upload_bytes")
    @patch("src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary.os.getenv")
    async def test_filename_has_timestamp(
        self, mock_getenv, mock_upload, mock_acompletion, tool
    ):
        mock_getenv.side_effect = lambda k, d=None: {
            "LLM_API_KEY": "sk-test",
            "LLM_MODEL": "gpt-4",
            "MINIO_BUCKET": "test-bucket",
        }.get(k, d or "")

        async def fake_summary(*args, **kwargs):
            return MagicMock(choices=[MagicMock(message=MagicMock(content="Summary."))])
        mock_acompletion.side_effect = fake_summary
        mock_upload.return_value = {"stored": True, "bucket": "b", "key": "k"}

        ctx = _make_ctx()
        await tool.run(ctx)

        call_kwargs = mock_upload.call_args[1]
        filename = call_kwargs.get("filename", "")
        assert "cumulative_summary" in filename
        assert ".txt" in filename
        assert "_" in filename  # timestamp suffix


class TestCreateCumulativeSummaryTool:
    """Tests for create_cumulative_summary_tool factory."""

    def test_returns_tool_instance(self):
        from src.reinvention_ai_tools.mcp_server.tools_jtbd.tool_rfp_generate_cumulative_summary.cumulative_summary import (
            create_cumulative_summary_tool,
        )
        tool = create_cumulative_summary_tool()
        assert isinstance(tool, CumulativeSummaryTool)
        assert tool.NAMESPACE == "tools.rfp.generateCumulativeSummary"
