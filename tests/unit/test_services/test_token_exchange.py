"""Unit tests for OBO token exchange service."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
import requests

from reinvention_ai_tools.mcp_server.services.auth import AuthenticationError
from reinvention_ai_tools.mcp_server.services.token_exchange import exchange_token


class TestExchangeToken:
    @patch("reinvention_ai_tools.mcp_server.services.token_exchange.requests.post")
    def test_successful_exchange(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.json.return_value = {"access_token": "new-token-123"}
        mock_post.return_value = mock_resp

        result = exchange_token("subject-tok", "downstream-service")
        assert result == "new-token-123"
        mock_post.assert_called_once()
        call_data = mock_post.call_args
        assert (
            call_data.kwargs.get("data", call_data[1].get("data", {})).get("grant_type")
            == "urn:ietf:params:oauth:grant-type:token-exchange"
        )
        
    @patch("reinvention_ai_tools.mcp_server.services.token_exchange.requests.post")
    def test_keycloak_error(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.ok = False
        mock_resp.status_code = 400
        mock_resp.text = '{"error":"invalid_grant"}'
        mock_post.return_value = mock_resp

        with pytest.raises(AuthenticationError) as exc_info:
            exchange_token("bad-tok", "target")
        assert exc_info.value.error == "token_exchange_failed"
        assert exc_info.value.status_code == 502

    @patch("reinvention_ai_tools.mcp_server.services.token_exchange.requests.post")
    def test_connection_error(self, mock_post: MagicMock) -> None:
        mock_post.side_effect = requests.ConnectionError("unreachable")
        with pytest.raises(AuthenticationError) as exc_info:
            exchange_token("tok", "target")
        assert exc_info.value.error == "network_error"
        assert exc_info.value.status_code == 502

    @patch("reinvention_ai_tools.mcp_server.services.token_exchange.requests.post")
    def test_timeout(self, mock_post: MagicMock) -> None:
        mock_post.side_effect = requests.Timeout("timeout")
        with pytest.raises(AuthenticationError) as exc_info:
            exchange_token("tok", "target")
        assert exc_info.value.error == "network_error"

    @patch("reinvention_ai_tools.mcp_server.services.token_exchange.requests.post")
    def test_missing_access_token_in_response(self, mock_post: MagicMock) -> None:
        mock_resp = MagicMock()
        mock_resp.ok = True
        mock_resp.status_code = 200
        mock_resp.text = "{}"
        mock_resp.json.return_value = {}
        mock_post.return_value = mock_resp

        with pytest.raises(AuthenticationError) as exc_info:
            exchange_token("tok", "target")
        assert exc_info.value.error == "token_exchange_failed"
