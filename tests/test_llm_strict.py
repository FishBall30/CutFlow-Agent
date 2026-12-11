import io
import json
import urllib.error

import pytest

from cutflow_agent.llm_client import LLMConfig, OpenAICompatibleLLMClient
from cutflow_agent.models import CreativeBrief

BRIEF = CreativeBrief("test", "12秒海边旅行", "海边")


def test_missing_key_is_explicit():
    client = OpenAICompatibleLLMClient(LLMConfig(api_key=None))
    with pytest.raises(RuntimeError, match="missing_api_key"):
        client.plan_storyboard(BRIEF)
    assert client.calls == [{"source": "error", "category": "missing_api_key"}]
    fallback = OpenAICompatibleLLMClient(LLMConfig(api_key=None), allow_fallback=True)
    assert fallback.plan_storyboard(BRIEF)
    assert fallback.calls[0]["source"] == "fallback"


@pytest.mark.parametrize("payload", ["broken json", "[]", '{"shots":[]}', '{"shots":[{"shot_id":"../escape"}]}'])
def test_invalid_json_or_schema_never_silently_falls_back(monkeypatch, payload):
    response = json.dumps({"choices": [{"message": {"content": payload}}]}).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: io.BytesIO(response))
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    with pytest.raises(RuntimeError):
        client.plan_storyboard(BRIEF)
    assert client.calls[-1]["source"] == "error"


def test_http_provenance_and_valid_storyboard(monkeypatch):
    data = {"shots": [{"shot_id": "s1", "order": 1, "duration_ms": 2000, "visual_prompt": "sea", "narration": "海风"}]}
    response = json.dumps({"choices": [{"message": {"content": json.dumps(data)}}]}).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: io.BytesIO(response))
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    assert client.plan_storyboard(BRIEF)[0].shot_id == "s1"
    assert client.calls[-1]["source"] == "http"


def test_http_error_does_not_expose_body(monkeypatch):
    def fail(*args, **kwargs):
        raise urllib.error.URLError("sensitive upstream diagnostic")
    monkeypatch.setattr("urllib.request.urlopen", fail)
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    with pytest.raises(RuntimeError) as exc:
        client.plan_storyboard(BRIEF)
    assert "sensitive" not in str(exc.value)
