import io
import json
import urllib.error
from types import SimpleNamespace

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
    monkeypatch.setattr("urllib.request.build_opener", lambda *a: SimpleNamespace(open=lambda *a, **k: io.BytesIO(response)))
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    with pytest.raises(RuntimeError):
        client.plan_storyboard(BRIEF)
    assert client.calls[-1]["source"] == "error"


def test_http_provenance_and_valid_storyboard(monkeypatch):
    data = {"shots": [{"shot_id": "s1", "order": 1, "duration_ms": 2000, "visual_prompt": "sea", "narration": "海风"}]}
    response = json.dumps({"choices": [{"message": {"content": json.dumps(data)}}]}).encode()
    monkeypatch.setattr("urllib.request.build_opener", lambda *a: SimpleNamespace(open=lambda *a, **k: io.BytesIO(response)))
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    assert client.plan_storyboard(BRIEF)[0].shot_id == "s1"
    assert client.calls[-1]["source"] == "http"


def test_http_error_does_not_expose_body(monkeypatch):
    def fail(*args, **kwargs):
        raise urllib.error.URLError("sensitive upstream diagnostic")
    monkeypatch.setattr("urllib.request.build_opener", lambda *a: SimpleNamespace(open=fail))
    client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture-only"))
    with pytest.raises(RuntimeError) as exc:
        client.plan_storyboard(BRIEF)
    assert "sensitive" not in str(exc.value)


def test_remote_plaintext_and_url_credentials_rejected():
    for url in ("http://example.com/v1", "https://user:password@example.com/v1", "https://example.com/v1?api_key=secret"):
        with pytest.raises(ValueError):
            OpenAICompatibleLLMClient(LLMConfig(api_key="fixture", base_url=url))


def test_redirect_does_not_forward_authorization():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(self.path)
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/capture")
            self.end_headers()

        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        client = OpenAICompatibleLLMClient(LLMConfig(api_key="fixture", base_url=f"http://127.0.0.1:{server.server_port}/v1"))
        with pytest.raises(RuntimeError):
            client.plan_storyboard(BRIEF)
        assert calls == ["/v1/chat/completions"]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)
