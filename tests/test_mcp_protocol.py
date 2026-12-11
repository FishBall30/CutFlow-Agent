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
