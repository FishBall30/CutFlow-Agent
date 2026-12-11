"""Native Model Context Protocol (MCP) JSON-RPC 2.0 Server & Client.

Implements the core MCP 2024-11-05 JSON-RPC 2.0 contract:
- Lifecycle: `initialize`, `ping`
- Tools: `tools/list`, `tools/call` with JSON Schema validation & parameter coercion
- Resources: `resources/list`, `resources/read`
- Transports: newline-delimited stdio (`serve_stdio`) and direct in-process client
- Chaos hook: injectable tool failure rules for resilience benchmarking
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .media_engine import (
    compose_timeline_artifacts,
    generate_storyboard_frame,
    synthesize_voiceover_wav,
)
from .models import AspectRatio, Clip, TimelineDraft, Track
from .rag import CloudAlbumRAG, build_default_cloud_album
from .timeline import TimelineCompiler

MCP_PROTOCOL_VERSION = "2024-11-05"


class SchemaValidationError(ValueError):
    """Raised when tool arguments fail strict JSON Schema validation."""


def validate_and_coerce_arguments(
    schema: dict[str, Any],
    arguments: dict[str, Any],
    *,
    auto_repair: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    """Validates tool arguments against a JSON Schema subset with optional safe coercion."""
    if not isinstance(arguments, dict):
        raise SchemaValidationError("Tool arguments must be a JSON object.")

    props: dict[str, dict[str, Any]] = schema.get("properties", {})
    required: list[str] = schema.get("required", [])
    cleaned = dict(arguments)
    repairs: list[str] = []

    for key in required:
        if key not in cleaned or cleaned[key] is None:
            if auto_repair and key in props and "default" in props[key]:
                cleaned[key] = props[key]["default"]
                repairs.append(f"filled_default:{key}")
            else:
                raise SchemaValidationError(f"Missing required parameter '{key}'.")

    for key, spec in props.items():
        if key not in cleaned or cleaned[key] is None:
            if "default" in spec:
                cleaned[key] = spec["default"]
            continue
        expected = spec.get("type")
        val = cleaned[key]
        if expected == "integer" and type(val) is not int:
            if auto_repair and isinstance(val, str) and re.fullmatch(r"[+-]?\d+", val):
                cleaned[key] = int(val)
                repairs.append(f"coerced_int:{key}")
            else:
                raise SchemaValidationError(f"Parameter '{key}' must be integer.")
        elif expected == "number" and not isinstance(val, (int, float)):
            if auto_repair:
                try:
                    cleaned[key] = float(val)
                    repairs.append(f"coerced_number:{key}")
                except (TypeError, ValueError) as exc:
                    raise SchemaValidationError(f"Parameter '{key}' must be number.") from exc
            else:
                raise SchemaValidationError(f"Parameter '{key}' must be number.")
        elif expected == "string" and not isinstance(val, str):
            if auto_repair:
                cleaned[key] = str(val)
                repairs.append(f"coerced_str:{key}")
            else:
                raise SchemaValidationError(f"Parameter '{key}' must be string.")
        elif expected == "boolean" and not isinstance(val, bool):
            if auto_repair and isinstance(val, str) and val.lower() in {"true", "false"}:
                cleaned[key] = val.lower() == "true"
                repairs.append(f"coerced_bool:{key}")
            else:
                raise SchemaValidationError(f"Parameter '{key}' must be boolean.")
        elif expected == "array":
            if not isinstance(val, list):
                raise SchemaValidationError(f"Parameter '{key}' must be array.")
            if spec.get("items", {}).get("type") == "string" and any(not isinstance(item, str) for item in val):
                raise SchemaValidationError(f"Parameter '{key}' must contain strings.")
        elif expected == "object" and not isinstance(val, dict):
            raise SchemaValidationError(f"Parameter '{key}' must be object.")
        if expected == "number" and (isinstance(cleaned[key], bool) or not math.isfinite(cleaned[key])):
            raise SchemaValidationError(f"Parameter '{key}' must be finite number.")

        enum_vals = spec.get("enum")
        if enum_vals and cleaned[key] not in enum_vals:
            if auto_repair and "default" in spec and spec["default"] in enum_vals:
                cleaned[key] = spec["default"]
                repairs.append(f"clamped_enum:{key}")
            else:
                raise SchemaValidationError(
                    f"Parameter '{key}'={cleaned[key]!r} not in allowed enum {enum_vals}."
                )

    return cleaned, repairs


@dataclass
class MCPTool:
    """Registered MCP tool descriptor and executable handler."""

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]


@dataclass
class MCPResource:
    """Registered read-only MCP resource."""

    uri: str
    name: str
    mime_type: str
    description: str
    reader: Callable[[], str]


@dataclass
class ToolCallMetric:
    """Captured execution telemetry for every MCP tool invocation."""

    tool_name: str
    ok: bool
    latency_ms: float
    repairs: list[str] = field(default_factory=list)
    error: str | None = None


class MCPServer:
    """JSON-RPC 2.0 MCP Server with schema enforcement, metrics, and fault injection."""

    def __init__(self, name: str = "cutflow-creative-mcp", version: str = "0.1.0") -> None:
        self.name = name
        self.version = version
        self._tools: dict[str, MCPTool] = {}
        self._resources: dict[str, MCPResource] = {}
        self._fault_budget: dict[str, int] = {}
        self.metrics: list[ToolCallMetric] = []
        self._initialize_requested = False
        self.initialized = False

    def register_tool(self, tool: MCPTool) -> None:
        self._tools[tool.name] = tool

    def register_resource(self, resource: MCPResource) -> None:
        self._resources[resource.uri] = resource

    def inject_transient_faults(self, tool_name: str, fail_count: int) -> None:
        """Causes the next `fail_count` invocations of `tool_name` to raise a transient error."""
        self._fault_budget[tool_name] = max(0, fail_count)

    def handle_request(self, request: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(request, dict):
            return self._error(None, -32600, "Invalid JSON-RPC object")
        req_id = request.get("id")
        method = request.get("method")
        params = request.get("params") or {}

        if request.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return self._error(req_id, -32600, "Invalid JSON-RPC 2.0 Request")
        if "id" not in request:
            if method == "notifications/initialized" and self._initialize_requested:
                self.initialized = True
            return None  # JSON-RPC notifications never receive responses.
        if not isinstance(params, dict):
            return self._error(req_id, -32602, "params must be an object")

        try:
            if method == "initialize":
                self._initialize_requested = True
                self.initialized = False
                return self._ok(
                    req_id,
                    {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "serverInfo": {"name": self.name, "version": self.version},
                        "capabilities": {
                            "tools": {"listChanged": False},
                            "resources": {"subscribe": False, "listChanged": False},
                        },
                    },
                )
            if method == "ping":
                return self._ok(req_id, {})
            if not self.initialized:
                return self._error(req_id, -32002, "Initialization not completed")
            if method == "tools/list":
                return self._ok(
                    req_id,
                    {
                        "tools": [
                            {
                                "name": t.name,
                                "description": t.description,
                                "inputSchema": t.input_schema,
                            }
                            for t in self._tools.values()
                        ]
                    },
                )
            if method == "tools/call":
                return self._handle_tool_call(req_id, params)
            if method == "resources/list":
                return self._ok(
                    req_id,
                    {
                        "resources": [
                            {
                                "uri": r.uri,
                                "name": r.name,
                                "mimeType": r.mime_type,
                                "description": r.description,
                            }
                            for r in self._resources.values()
                        ]
                    },
                )
            if method == "resources/read":
                uri = params.get("uri")
                if uri not in self._resources:
                    return self._error(req_id, -32004, f"Resource not found: {uri}")
                res = self._resources[uri]
                return self._ok(
                    req_id,
                    {
                        "contents": [
                            {
                                "uri": res.uri,
                                "mimeType": res.mime_type,
                                "text": res.reader(),
                            }
                        ]
                    },
                )
            return self._error(req_id, -32601, f"Method not found: {method}")
        except Exception as exc:
            return self._error(req_id, -32603, f"Internal error: {exc}")

    def _handle_tool_call(self, req_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        tool_name = params.get("name")
        raw_args = params.get("arguments") or {}
        auto_repair = bool(params.get("_auto_repair", True))

        if tool_name not in self._tools:
            return self._error(req_id, -32602, f"Unknown tool: {tool_name}")

        tool = self._tools[tool_name]
        t0 = time.perf_counter()
        try:
            validated_args, repairs = validate_and_coerce_arguments(
                tool.input_schema, raw_args, auto_repair=auto_repair
            )
            remaining = self._fault_budget.get(tool_name, 0)
            if remaining > 0:
                self._fault_budget[tool_name] = remaining - 1
                raise RuntimeError(f"Injected transient upstream timeout on '{tool_name}'")

            output = tool.handler(validated_args)
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            self.metrics.append(
                ToolCallMetric(tool_name=tool_name, ok=True, latency_ms=latency_ms, repairs=repairs)
            )
            payload = {"result": output, "repairs": repairs, "latency_ms": latency_ms}
            return self._ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "structuredContent": payload,
                    "isError": False,
                },
            )
        except SchemaValidationError as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            self.metrics.append(
                ToolCallMetric(tool_name=tool_name, ok=False, latency_ms=latency_ms, error=str(exc))
            )
            return self._error(req_id, -32602, str(exc))
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000, 3)
            self.metrics.append(
                ToolCallMetric(tool_name=tool_name, ok=False, latency_ms=latency_ms, error=str(exc))
            )
            return self._ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, ensure_ascii=False)}],
                    "structuredContent": {"error": str(exc)},
                    "isError": True,
                },
            )

    def serve_stdio(self) -> None:  # pragma: no cover
        """Runs a standard newline-delimited JSON-RPC 2.0 MCP server over stdin/stdout."""
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = self._error(None, -32700, f"Parse error: {exc}")
            else:
                resp = self.handle_request(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class MCPClient:
    """Local MCP client supporting a bounded number of immediate retries.

    No remote transport/backoff policy is implied by this in-process client.
    """

    def __init__(self, server: MCPServer, max_retries: int = 2) -> None:
        self._server = server
        self._max_retries = max_retries
        self._req_seq = 0
        self.initialized = False

    def _next_id(self) -> int:
        self._req_seq += 1
        return self._req_seq

    def initialize(self) -> dict[str, Any]:
        resp = self._server.handle_request(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {"protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
                           "clientInfo": {"name": "cutflow-agent-client", "version": "0.1.0"}},
            }
        )
        self.initialized = "result" in resp
        if self.initialized:
            self._server.handle_request({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return resp["result"]

    def list_tools(self) -> list[dict[str, Any]]:
        resp = self._server.handle_request(
            {"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list", "params": {}}
        )
        return resp["result"]["tools"]

    def list_resources(self) -> list[dict[str, Any]]:
        resp = self._server.handle_request(
            {"jsonrpc": "2.0", "id": self._next_id(), "method": "resources/list", "params": {}}
        )
        return resp["result"]["resources"]

    def read_resource(self, uri: str) -> str:
        resp = self._server.handle_request(
            {"jsonrpc": "2.0", "id": self._next_id(), "method": "resources/read", "params": {"uri": uri}}
        )
        if "error" in resp:
            raise RuntimeError(resp["error"]["message"])
        return resp["result"]["contents"][0]["text"]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        auto_repair: bool = True,
    ) -> dict[str, Any]:
        last_error = ""
        for attempt in range(self._max_retries + 1):
            resp = self._server.handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments, "_auto_repair": auto_repair},
                }
            )
            if "error" in resp:
                # JSON-RPC validation errors are non-retryable
                raise SchemaValidationError(resp["error"]["message"])
            result_obj = resp["result"]
            if not result_obj.get("isError"):
                structured = result_obj["structuredContent"]
                structured["attempts"] = attempt + 1
                return structured
            last_error = result_obj["structuredContent"].get("error", "Unknown tool error")
        raise RuntimeError(f"MCP tool '{name}' failed after {self._max_retries + 1} attempts: {last_error}")


def build_creative_mcp_server(
    workspace_dir: str | Path,
    album_rag: CloudAlbumRAG | None = None,
) -> MCPServer:
    """Creates a ready-to-use Creative Media MCP Server with 5 creative tools & 2 resources."""
    ws = Path(workspace_dir).expanduser().resolve()
    ws.mkdir(parents=True, exist_ok=True)
    rag = album_rag or build_default_cloud_album()
    server = MCPServer(name="cutflow-creative-mcp", version="0.1.0")

    def safe_id(value: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
            raise ValueError("Invalid artifact identifier")
        return value

    def _search_cloud_album(args: dict[str, Any]) -> dict[str, Any]:
        ar: AspectRatio | None = args.get("aspect_ratio") or None
        hits = rag.search(args["query"], top_k=args["top_k"], aspect_ratio=ar)
        return {
            "count": len(hits),
            "hits": [
                {
                    "asset": h.asset.to_dict(),
                    "rrf_score": h.rrf_score,
                    "bm25_score": h.bm25_score,
                    "vector_score": h.vector_score,
                }
                for h in hits
            ],
        }

    def _generate_frame(args: dict[str, Any]) -> dict[str, Any]:
        out_path = ws / "frames" / f"{safe_id(args['shot_id'])}.png"
        return generate_storyboard_frame(
            shot_id=args["shot_id"],
            visual_prompt=args["visual_prompt"],
            narration=args.get("narration", ""),
            output_path=out_path,
            aspect_ratio=args["aspect_ratio"],
            mood=args["mood"],
        )

    def _synthesize_vo(args: dict[str, Any]) -> dict[str, Any]:
        out_path = ws / "audio" / f"{safe_id(args['shot_id'])}.wav"
        return synthesize_voiceover_wav(
            text=args["text"],
            output_path=out_path,
            pacing=args["pacing"],
        )

    def _rewrite_caption(args: dict[str, Any]) -> dict[str, Any]:
        raw = args["text"].strip()
        style = args["style"]
        forbidden = args.get("forbidden_patterns") or []
        rewritten = raw
        for pat in forbidden:
            if pat:
                rewritten = rewritten.replace(pat, "")
        if style == "concise" and len(rewritten) > 22:
            rewritten = rewritten[:22].rstrip("，。！？,.")
        elif style == "energetic" and not rewritten.endswith("！"):
            if "!" not in forbidden and "！" not in forbidden:
                rewritten = rewritten.rstrip("。") + "！"
        elif style == "warm":
            rewritten = rewritten.replace("！", "。").replace("!", ".")
        return {"original": raw, "rewritten": rewritten.strip(), "style": style}

    def _compose_video(args: dict[str, Any]) -> dict[str, Any]:
        draft_dict = args["draft"]
        tracks: list[Track] = []
        for t in draft_dict.get("tracks", []):
            clips = [
                Clip(
                    clip_id=c["clip_id"],
                    track_type=c["track_type"],
                    start_ms=int(c["start_ms"]),
                    end_ms=int(c["end_ms"]),
                    source_uri=c.get("source_uri", ""),
                    text=c.get("text", ""),
                    transition=c.get("transition", "none"),
                    metadata=c.get("metadata") or {},
                )
                for c in t.get("clips", [])
            ]
            tracks.append(Track(track_id=t["track_id"], track_type=t["track_type"], clips=clips))
        canvas = draft_dict.get("canvas") or {"width": 720, "height": 1280}
        draft = TimelineDraft(
            draft_id=draft_dict["draft_id"],
            aspect_ratio=draft_dict.get("aspect_ratio", "9:16"),
            fps=int(draft_dict.get("fps", 24)),
            canvas_width=int(canvas["width"]),
            canvas_height=int(canvas["height"]),
            tracks=tracks,
            version=int(draft_dict.get("version", 1)),
            metadata=draft_dict.get("metadata") or {},
        )
        validation = TimelineCompiler.validate(draft)
        if not validation.valid:
            draft = TimelineCompiler.repair_overlaps_and_gaps(draft)
        out_dir = ws / "renders" / safe_id(draft.draft_id) / f"v{draft.version}"
        return compose_timeline_artifacts(draft, out_dir, render_video=bool(args.get("render_video", True)))

    server.register_tool(
        MCPTool(
            name="search_cloud_album",
            description="Hybrid RAG search (BM25 + Vector + RRF) over the user's cloud album assets.",
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "default": 4},
                    "aspect_ratio": {"type": "string", "enum": ["9:16", "16:9", "1:1", ""], "default": ""},
                },
                "required": ["query"],
            },
            handler=_search_cloud_album,
        )
    )
    server.register_tool(
        MCPTool(
            name="generate_storyboard_frame",
            description="Generate a stylized storyboard frame PNG matching the shot prompt and aspect ratio.",
            input_schema={
                "type": "object",
                "properties": {
                    "shot_id": {"type": "string"},
                    "visual_prompt": {"type": "string"},
                    "narration": {"type": "string", "default": ""},
                    "aspect_ratio": {"type": "string", "enum": ["9:16", "16:9", "1:1"], "default": "9:16"},
                    "mood": {"type": "string", "enum": ["warm", "energetic", "tech", "calm", "cinematic"], "default": "warm"},
                },
                "required": ["shot_id", "visual_prompt"],
            },
            handler=_generate_frame,
        )
    )
    server.register_tool(
        MCPTool(
            name="synthesize_voiceover",
            description="Synthesize a paced 16kHz mono WAV voiceover and return exact audio duration in ms.",
            input_schema={
                "type": "object",
                "properties": {
                    "shot_id": {"type": "string"},
                    "text": {"type": "string"},
                    "pacing": {"type": "string", "enum": ["fast", "balanced", "slow"], "default": "balanced"},
                },
                "required": ["shot_id", "text"],
            },
            handler=_synthesize_vo,
        )
    )
    server.register_tool(
        MCPTool(
            name="rewrite_caption",
            description="Rewrite narration/subtitle copy to match creative tone and forbidden-pattern constraints.",
            input_schema={
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "style": {"type": "string", "enum": ["warm", "energetic", "concise"], "default": "warm"},
                    "forbidden_patterns": {"type": "array", "items": {"type": "string"}, "default": []},
                },
                "required": ["text"],
            },
            handler=_rewrite_caption,
        )
    )
    server.register_tool(
        MCPTool(
            name="compose_timeline_video",
            description="Render a validated TimelineDraft into draft_content.json, SRT subtitles, WAV master audio, and AVI preview.",
            input_schema={
                "type": "object",
                "properties": {
                    "draft": {"type": "object"},
                    "render_video": {"type": "boolean", "default": True},
                },
                "required": ["draft"],
            },
            handler=_compose_video,
        )
    )

    server.register_resource(
        MCPResource(
            uri="album://catalog",
            name="Cloud Album Asset Catalog",
            mime_type="application/json",
            description="Indexed multimodal asset catalog available for creative editing.",
            reader=lambda: json.dumps([a.to_dict() for a in rag.assets], ensure_ascii=False, indent=2),
        )
    )
    server.register_resource(
        MCPResource(
            uri="draft://schema",
            name="CutFlow TimelineDraft JSON Schema",
            mime_type="application/json",
            description="Canonical multi-track timeline schema inspired by Jianying / CapCut drafts.",
            reader=lambda: json.dumps(
                {
                    "type": "object",
                    "required": ["draft_id", "aspect_ratio", "fps", "canvas", "tracks"],
                    "tracks": ["video", "audio", "subtitle", "effect"],
                },
                indent=2,
            ),
        )
    )
    return server
