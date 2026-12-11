import json
from pathlib import Path

import pytest

from cutflow_agent.mcp_protocol import (
    MCPClient,
    SchemaValidationError,
    build_creative_mcp_server,
)


def test_mcp_lifecycle_tools_and_resources(tmp_path: Path):
    server = build_creative_mcp_server(tmp_path)
    client = MCPClient(server, max_retries=2)

    init_info = client.initialize()
    assert init_info["protocolVersion"] == "2024-11-05"
    assert client.initialized is True
    assert server.initialized is True

    tools = client.list_tools()
    tool_names = {t["name"] for t in tools}
    assert {"search_cloud_album", "generate_storyboard_frame", "synthesize_voiceover", "rewrite_caption", "compose_timeline_video"} <= tool_names

    resources = client.list_resources()
    assert any(r["uri"] == "album://catalog" for r in resources)
    catalog = json.loads(client.read_resource("album://catalog"))
    assert len(catalog) >= 16


def test_mcp_schema_auto_repair_and_strict_rejection(tmp_path: Path):
    server = build_creative_mcp_server(tmp_path)
    client = MCPClient(server)
    client.initialize()

    # String "3" should auto-coerce to int 3 when auto_repair=True
    res = client.call_tool("search_cloud_album", {"query": "咖啡", "top_k": "3"}, auto_repair=True)
    assert res["result"]["count"] == 3
    assert "coerced_int:top_k" in res["repairs"]

    # Missing required field must raise SchemaValidationError
    with pytest.raises(SchemaValidationError):
        client.call_tool("search_cloud_album", {"top_k": 2}, auto_repair=True)


def test_mcp_transient_fault_injection_and_retry_recovery(tmp_path: Path):
    server = build_creative_mcp_server(tmp_path)
    server.inject_transient_faults("synthesize_voiceover", fail_count=2)
    client = MCPClient(server, max_retries=2)
    client.initialize()

    res = client.call_tool("synthesize_voiceover", {"shot_id": "shot_fault", "text": "测试故障恢复配音。"})
    assert res["attempts"] == 3
    assert Path(res["result"]["audio_path"]).exists()
    assert res["result"]["duration_ms"] >= 1200


def test_notifications_and_artifact_path_boundary(tmp_path):
    server = build_creative_mcp_server(tmp_path)
    response = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response["error"]["code"] == -32002
    assert server.handle_request({"jsonrpc": "2.0", "method": "notifications/unknown"}) is None
    client = MCPClient(server, max_retries=0)
    client.initialize()
    with pytest.raises(RuntimeError, match="Invalid artifact identifier"):
        client.call_tool("generate_storyboard_frame", {"shot_id": "../escape", "visual_prompt": "sea"})
    assert not (tmp_path.parent / "escape.png").exists()


def test_no_fake_png_when_pillow_unavailable(tmp_path, monkeypatch):
    from cutflow_agent import media_engine
    monkeypatch.setattr(media_engine, "Image", None)
    output = tmp_path / "frame.png"
    with pytest.raises(RuntimeError, match="Pillow"):
        media_engine.generate_storyboard_frame("s", "sea", "caption", output)
    assert not output.exists()


@pytest.mark.parametrize("value", [True, "3.9", 3.9, "nan", float("inf")])
def test_integer_coercion_cannot_change_value(value):
    from cutflow_agent.mcp_protocol import validate_and_coerce_arguments
    with pytest.raises(SchemaValidationError):
        validate_and_coerce_arguments({"properties": {"count": {"type": "integer"}}}, {"count": value})


@pytest.mark.parametrize("patterns", ["abc", [123], {}])
def test_forbidden_patterns_require_string_array(tmp_path, patterns):
    client = MCPClient(build_creative_mcp_server(tmp_path))
    client.initialize()
    with pytest.raises(SchemaValidationError):
        client.call_tool("rewrite_caption", {"text": "abc", "forbidden_patterns": patterns})
