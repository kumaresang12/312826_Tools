"""Tests for MCP tool notification service."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from reinvention_ai_tools.mcp_server.notification import (
    _extract_artifact_info,
    _extract_org_id,
    _extract_user_info,
    _should_notify,
    fire_tool_completed,
    fire_tool_failed,
    _notify_tool_completed,
    _notify_tool_failed,
)


# ---------------------------------------------------------------------------
# _extract_user_info
# ---------------------------------------------------------------------------

class TestExtractUserInfo:
    def test_none_auth_user(self):
        uid, uname = _extract_user_info(None)
        assert uid == "unknown"
        assert uname == "unknown"

    def test_empty_dict(self):
        uid, uname = _extract_user_info({})
        assert uid == "unknown"
        assert uname == "unknown"

    def test_sub_only(self):
        uid, uname = _extract_user_info({"sub": "user-123"})
        assert uid == "user-123"
        assert uname == "user-123"  # falls back to sub

    def test_preferred_username(self):
        uid, uname = _extract_user_info({
            "sub": "user-123",
            "preferred_username": "alice",
        })
        assert uid == "user-123"
        assert uname == "alice"

    def test_name_fallback(self):
        uid, uname = _extract_user_info({
            "sub": "user-123",
            "name": "Alice Smith",
        })
        assert uid == "user-123"
        assert uname == "Alice Smith"

    def test_email_fallback(self):
        uid, uname = _extract_user_info({
            "sub": "user-123",
            "email": "alice@example.com",
        })
        assert uid == "user-123"
        assert uname == "alice@example.com"

    def test_priority_order(self):
        """preferred_username takes priority over name and email."""
        uid, uname = _extract_user_info({
            "sub": "user-123",
            "preferred_username": "alice",
            "name": "Alice Smith",
            "email": "alice@example.com",
        })
        assert uname == "alice"

    def test_non_dict_returns_unknown(self):
        uid, uname = _extract_user_info("not-a-dict")
        assert uid == "unknown"
        assert uname == "unknown"


# ---------------------------------------------------------------------------
# _extract_org_id
# ---------------------------------------------------------------------------

class TestExtractOrgId:
    def test_none_auth_user(self):
        assert _extract_org_id(None) == "unknown"

    def test_empty_dict(self):
        assert _extract_org_id({}) == "unknown"

    def test_standard_keycloak_iss(self):
        auth = {"iss": "https://dev01.riai-le.accenture.com/keycloak/realms/riai-sec"}
        assert _extract_org_id(auth) == "riai-sec"

    def test_trailing_slash(self):
        auth = {"iss": "https://host.com/keycloak/realms/my-realm/"}
        assert _extract_org_id(auth) == "my-realm"

    def test_no_iss_claim(self):
        assert _extract_org_id({"sub": "user-1"}) == "unknown"

    def test_empty_iss(self):
        assert _extract_org_id({"iss": ""}) == "unknown"


# ---------------------------------------------------------------------------
# _extract_artifact_info
# ---------------------------------------------------------------------------

class TestExtractArtifactInfo:
    def test_none_result(self):
        key, bucket = _extract_artifact_info(None)
        assert key is None
        assert bucket is None

    def test_result_with_key_and_bucket(self):
        result = SimpleNamespace(
            key="acme/structured_json/output/v1.0.0/output.pptx",
            bucket="artifacts-us-east",
        )
        key, bucket = _extract_artifact_info(result)
        assert key == "acme/structured_json/output/v1.0.0/output.pptx"
        assert bucket == "artifacts-us-east"

    def test_result_with_no_key_or_bucket(self):
        result = SimpleNamespace(tool_id="tools.test")
        key, bucket = _extract_artifact_info(result)
        assert key is None
        assert bucket is None

    def test_result_with_none_values(self):
        result = SimpleNamespace(key=None, bucket=None)
        key, bucket = _extract_artifact_info(result)
        assert key is None
        assert bucket is None


# ---------------------------------------------------------------------------
# _should_notify
# ---------------------------------------------------------------------------

class TestShouldNotify:
    @patch("reinvention_ai_tools.mcp_server.notification._is_enabled", return_value=False)
    def test_disabled(self, _mock):
        assert _should_notify("tools.rfp.generateSummary") is False

    @patch("reinvention_ai_tools.mcp_server.notification._is_enabled", return_value=True)
    @patch("reinvention_ai_tools.mcp_server.notification._get_notifiable_tools", return_value=set())
    def test_enabled_but_empty_list(self, _m1, _m2):
        assert _should_notify("tools.rfp.generateSummary") is False

    @patch("reinvention_ai_tools.mcp_server.notification._is_enabled", return_value=True)
    @patch(
        "reinvention_ai_tools.mcp_server.notification._get_notifiable_tools",
        return_value={"tools.rfp.generateSummary", "tools.rfp.generatePresentationClaudeSkills"},
    )
    def test_tool_in_list(self, _m1, _m2):
        assert _should_notify("tools.rfp.generateSummary") is True

    @patch("reinvention_ai_tools.mcp_server.notification._is_enabled", return_value=True)
    @patch(
        "reinvention_ai_tools.mcp_server.notification._get_notifiable_tools",
        return_value={"tools.rfp.generateSummary"},
    )
    def test_tool_not_in_list(self, _m1, _m2):
        assert _should_notify("tools.rfp.otherTool") is False


# ---------------------------------------------------------------------------
# fire_tool_completed / fire_tool_failed — gating
# ---------------------------------------------------------------------------

class TestFireGating:
    @patch("reinvention_ai_tools.mcp_server.notification._should_notify", return_value=False)
    @patch("reinvention_ai_tools.mcp_server.notification._fire")
    def test_fire_completed_skips_when_not_notifiable(self, mock_fire, _mock_should):
        fire_tool_completed(
            tenant_id="acme",
            tool_name="tools.rfp.something",
            auth_user={"sub": "u1"},
        )
        mock_fire.assert_not_called()

    @patch("reinvention_ai_tools.mcp_server.notification._should_notify", return_value=True)
    @patch("reinvention_ai_tools.mcp_server.notification._fire")
    def test_fire_completed_fires_when_notifiable(self, mock_fire, _mock_should):
        result = SimpleNamespace(
            key="acme/output/v1/file.pptx",
            bucket="artifacts-us-east",
        )
        fire_tool_completed(
            tenant_id="acme",
            tool_name="tools.rfp.generateSummary",
            auth_user={"sub": "u1", "preferred_username": "alice"},
            result=result,
            duration_s=2.5,
        )
        mock_fire.assert_called_once()

    @patch("reinvention_ai_tools.mcp_server.notification._should_notify", return_value=False)
    @patch("reinvention_ai_tools.mcp_server.notification._fire")
    def test_fire_failed_skips_when_not_notifiable(self, mock_fire, _mock_should):
        fire_tool_failed(
            tenant_id="acme",
            tool_name="tools.rfp.something",
            auth_user={"sub": "u1"},
            error="boom",
        )
        mock_fire.assert_not_called()

    @patch("reinvention_ai_tools.mcp_server.notification._should_notify", return_value=True)
    @patch("reinvention_ai_tools.mcp_server.notification._fire")
    def test_fire_failed_fires_when_notifiable(self, mock_fire, _mock_should):
        fire_tool_failed(
            tenant_id="acme",
            tool_name="tools.rfp.generateSummary",
            auth_user={"sub": "u1"},
            duration_s=1.0,
            error="ValueError: bad input",
        )
        mock_fire.assert_called_once()


# ---------------------------------------------------------------------------
# _notify_tool_completed — builds correct Notification
# ---------------------------------------------------------------------------

class TestNotifyToolCompleted:
    @pytest.mark.asyncio
    @patch("reinvention_ai_tools.mcp_server.notification._publish", new_callable=AsyncMock)
    async def test_builds_notification_and_publishes(self, mock_publish):
        await _notify_tool_completed(
            org_id="riai-sec",
            tool_name="tools.rfp.generateSummary",
            user_id="user-42",
            user_name="alice",
            artifact_key="acme/structured_json/output/v1.0.0/output.pptx",
            bucket_name="artifacts-us-east",
            duration_s=3.2,
        )
        mock_publish.assert_awaited_once()
        notifs = mock_publish.call_args[0][0]
        assert len(notifs) == 1
        notif = notifs[0]

        assert notif.type == "tool_completed"
        assert notif.recipient_user_id == "user-42"
        assert notif.org_id == "riai-sec"
        assert notif.org_name == "riai-sec"
        assert notif.actor_name == "tools"
        assert notif.actor_id == "tools.rfp.generateSummary"
        assert notif.entity_id == "tools.rfp.generateSummary"
        assert notif.entity_type == "tool"
        assert "completed" in notif.tags

        labels = {kd.label for kd in notif.key_details}
        assert "Tool" in labels
        assert "Triggered by" in labels
        assert "Artifact" in labels
        assert "Bucket" in labels

        # Verify artifact values
        artifact_detail = next(kd for kd in notif.key_details if kd.label == "Artifact")
        assert artifact_detail.value == "acme/structured_json/output/v1.0.0/output.pptx"
        bucket_detail = next(kd for kd in notif.key_details if kd.label == "Bucket")
        assert bucket_detail.value == "artifacts-us-east"

    @pytest.mark.asyncio
    @patch("reinvention_ai_tools.mcp_server.notification._publish", new_callable=AsyncMock)
    async def test_artifact_fields_omitted_when_none(self, mock_publish):
        await _notify_tool_completed(
            org_id="riai-sec",
            tool_name="tools.rfp.generateSummary",
            user_id="user-42",
            user_name="alice",
            artifact_key=None,
            bucket_name=None,
            duration_s=1.0,
        )
        notifs = mock_publish.call_args[0][0]
        labels = {kd.label for kd in notifs[0].key_details}
        assert "Artifact" not in labels
        assert "Bucket" not in labels


# ---------------------------------------------------------------------------
# _notify_tool_failed — builds correct Notification
# ---------------------------------------------------------------------------

class TestNotifyToolFailed:
    @pytest.mark.asyncio
    @patch("reinvention_ai_tools.mcp_server.notification._publish", new_callable=AsyncMock)
    async def test_builds_failure_notification(self, mock_publish):
        await _notify_tool_failed(
            org_id="riai-sec",
            tool_name="tools.rfp.generateSummary",
            user_id="user-42",
            user_name="alice",
            duration_s=0.5,
            error="ValueError: missing param",
        )
        mock_publish.assert_awaited_once()
        notifs = mock_publish.call_args[0][0]
        assert len(notifs) == 1
        notif = notifs[0]

        assert notif.type == "tool_failed"
        assert notif.priority.value == "high"
        assert notif.recipient_user_id == "user-42"
        assert notif.actor_name == "tools"
        assert notif.actor_id == "tools.rfp.generateSummary"
        assert "failed" in notif.tags

        labels = {kd.label for kd in notif.key_details}
        assert "Error" in labels

        error_detail = next(kd for kd in notif.key_details if kd.label == "Error")
        assert "ValueError" in error_detail.value

    @pytest.mark.asyncio
    @patch("reinvention_ai_tools.mcp_server.notification._publish", new_callable=AsyncMock)
    async def test_error_truncated_to_500_chars(self, mock_publish):
        long_error = "x" * 1000
        await _notify_tool_failed(
            org_id="riai-sec",
            tool_name="tools.rfp.generateSummary",
            user_id="user-42",
            user_name="alice",
            duration_s=0.1,
            error=long_error,
        )
        notifs = mock_publish.call_args[0][0]
        error_detail = next(kd for kd in notifs[0].key_details if kd.label == "Error")
        assert len(error_detail.value) == 500


# ---------------------------------------------------------------------------
# _fire — background task scheduling
# ---------------------------------------------------------------------------

class TestFireScheduling:
    @pytest.mark.asyncio
    async def test_fire_schedules_coroutine(self):
        """Verify _fire creates a background task in the running loop."""
        from reinvention_ai_tools.mcp_server.notification import _fire

        sentinel = MagicMock()

        async def _dummy():
            sentinel()

        _fire(_dummy())
        await asyncio.sleep(0.05)
        sentinel.assert_called_once()

    def test_fire_no_event_loop(self):
        """_fire is a no-op when no event loop is running (no crash)."""
        from reinvention_ai_tools.mcp_server.notification import _fire

        async def _dummy():
            pass

        _fire(_dummy())
