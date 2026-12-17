from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import openai
import pytest
from fastapi import HTTPException

from src.apps import agent_api


@pytest.mark.parametrize("status", [401, 503])
def test_tavern_upstream_error(monkeypatch, status):
    from src.apps.comic_gen import api
    monkeypatch.setattr(api, '_script_model_for_request', lambda user, requested: 'uniart/test-chat')
    store = MagicMock()
    store.get_runtime_uniart.return_value = {"api_key": "fixture", "base_url": "https://example.invalid/v1"}
    monkeypatch.setattr(agent_api, "get_user_config_store", lambda: store)
    client = MagicMock()
    monkeypatch.setattr(openai, "OpenAI", client)
    response = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid"))
    error_type = openai.AuthenticationError if status == 401 else openai.InternalServerError
    client.return_value.__enter__.return_value.chat.completions.create.side_effect = error_type(
        "private upstream detail", response=response, body=None
    )
    with pytest.raises(HTTPException) as caught:
        agent_api.tavern_chat(SimpleNamespace(messages=[]), object())
    assert caught.value.status_code == 502
    assert (caught.value.detail == "uniart_auth_failed") == (status == 401)
    assert "private upstream detail" not in caught.value.detail
    assert client.return_value.__enter__.return_value.chat.completions.create.call_args.kwargs['model'] == 'test-chat'
