"""Creative Agent Evaluation Harness inspired by tau-bench (pass^k) & AgentBench.

Evaluates CutFlow-Agent across 16 diverse creative editing scenarios spanning:
1. Fuzzy creative briefs
2. Cross-session user preference memory & explicit override conflicts
3. Multimodal aspect-ratio / pacing / A-V synchronization constraints
4. Forbidden-pattern & duration-budget compliance
5. Fault resilience (injected transient MCP errors + first-pass planner slips)

Runs a 3-configuration ablation:
- baseline_single_pass: no LongTermMemory, max_replans=0
- multi_agent_replan:   no LongTermMemory, max_replans=2
- full_cutflow_agent:   LongTermMemory ON, max_replans=2
"""

from __future__ import annotations

import statistics
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .llm_client import DeterministicCreativePlanner
from .mcp_protocol import build_creative_mcp_server
from .memory import LongTermMemory
from .state_graph import SQLiteCheckpointer
from .workflow import CutFlowOrchestrator


@dataclass
class EvalScenario:
    scenario_id: str
    category: str
    user_id: str
    prompt: str
    seed_preferences: dict[str, Any] = field(default_factory=dict)
    expected_aspect_ratio: str | None = None
    expected_require_vo: bool | None = None
    expected_forbidden_clean: list[str] = field(default_factory=list)
    inject_mcp_fault_tool: str | None = None
    inject_mcp_fault_count: int = 0
    flaky_first_pass_rate: float = 0.0


def build_benchmark_suite() -> list[EvalScenario]:
    """Returns 16 curated creative-agent test scenarios."""
    return [
        # 1) Fuzzy creative prompts
        EvalScenario("S01", "fuzzy_prompt", "u_fuzzy_1", "帮我把海边日落旅行素材剪一个温暖治愈的Vlog", expected_aspect_ratio="9:16"),
        EvalScenario("S02", "fuzzy_prompt", "u_fuzzy_2", "做一个10秒都市夜景卡点大片，节奏要快", expected_aspect_ratio="9:16"),
        EvalScenario("S03", "fuzzy_prompt", "u_fuzzy_3", "给我的手冲咖啡探店视频配文案和字幕，大概12秒", expected_aspect_ratio="9:16"),
        # 2) Long-term preference memory & override conflicts
        EvalScenario(
            "S04",
            "memory_preference",
            "u_mem_1",
            "剪一个雪山自驾航拍旅行视频，15秒",
            seed_preferences={"aspect_ratio": "16:9", "tone": "cinematic", "forbidden_patterns": ["！", "!"]},
            expected_aspect_ratio="16:9",
            expected_forbidden_clean=["！", "!"],
        ),
        EvalScenario(
            "S05",
            "memory_preference",
            "u_mem_2",
            "做一段美食烘焙日常短片，12秒",
            seed_preferences={"aspect_ratio": "1:1", "pacing": "slow", "forbidden_patterns": ["！"]},
            expected_aspect_ratio="1:1",
            expected_forbidden_clean=["！"],
        ),
        EvalScenario(
            "S06",
            "memory_preference",
            "u_mem_3",
            "这次帮我改用竖屏9:16做一个高燃街舞卡点视频，10秒",
            seed_preferences={"aspect_ratio": "16:9", "pacing": "slow"},
            expected_aspect_ratio="9:16",
        ),
        EvalScenario(
            "S07",
            "memory_preference",
            "u_mem_4",
            "做一期极客桌面科普开场视频，12秒",
            seed_preferences={"aspect_ratio": "16:9", "forbidden_patterns": ["！", "!"]},
            expected_aspect_ratio="16:9",
            expected_forbidden_clean=["！", "!"],
        ),
        # 3) Multimodal & format constraints
        EvalScenario("S08", "multimodal_sync", "u_mm_1", "做一个16:9横屏国风茶室光影静物大片，15秒，无配音", expected_aspect_ratio="16:9", expected_require_vo=False),
        EvalScenario("S09", "multimodal_sync", "u_mm_2", "剪一个1:1方屏烘焙可颂探店视频，12秒", expected_aspect_ratio="1:1", expected_require_vo=True),
        EvalScenario("S10", "multimodal_sync", "u_mm_3", "给无线降噪耳机做15秒竖屏电商种草带货视频", expected_aspect_ratio="9:16", expected_require_vo=True),
        EvalScenario("S11", "multimodal_sync", "u_mm_4", "萌宠橘猫窗台晒太阳治愈日常，10秒", expected_aspect_ratio="9:16", expected_require_vo=True),
        # 4) Strict compliance + critic self-correction under first-pass slips
        EvalScenario(
            "S12",
            "constraint_replan",
            "u_comp_1",
            "做一个12秒校园青春毕业回忆录，温暖风格，不要感叹号",
            expected_aspect_ratio="9:16",
            expected_forbidden_clean=["！", "!"],
            flaky_first_pass_rate=1.0,
        ),
        EvalScenario(
            "S13",
            "constraint_replan",
            "u_comp_2",
            "做一个10秒护肤精华种草视频，禁用感叹号",
            expected_aspect_ratio="9:16",
            expected_forbidden_clean=["！", "!"],
            flaky_first_pass_rate=1.0,
        ),
        EvalScenario(
            "S14",
            "constraint_replan",
            "u_comp_3",
            "雨夜车窗氛围书单文案视频，12秒，不要感叹号",
            expected_aspect_ratio="9:16",
            expected_forbidden_clean=["！", "!"],
            flaky_first_pass_rate=1.0,
        ),
        # 5) Fault injection resilience (transient MCP tool timeouts + first-pass slip)
        EvalScenario(
            "S15",
            "fault_resilience",
            "u_fault_1",
            "做一个12秒火锅美食探店短视频，不要感叹号",
            expected_aspect_ratio="9:16",
            expected_forbidden_clean=["！", "!"],
            inject_mcp_fault_tool="synthesize_voiceover",
            inject_mcp_fault_count=2,
            flaky_first_pass_rate=1.0,
        ),
        EvalScenario(
            "S16",
            "fault_resilience",
            "u_fault_2",
            "做一个10秒晨跑健身燃脂高燃卡点视频，9:16",
            expected_aspect_ratio="9:16",
            inject_mcp_fault_tool="generate_storyboard_frame",
            inject_mcp_fault_count=2,
            flaky_first_pass_rate=1.0,
        ),
    ]


def _check_scenario_success(sc: EvalScenario, state: dict[str, Any]) -> tuple[bool, list[str]]:
    reasons: list[str] = []
    draft = state.get("draft") or {}
    val = state.get("timeline_validation") or {}
    critic = state.get("critic_feedback") or {}

    if not val.get("valid"):
        reasons.append("timeline_invalid")
    if not critic.get("passed"):
        reasons.append(f"critic_failed:{critic.get('issues')}")
    if sc.expected_aspect_ratio and draft.get("aspect_ratio") != sc.expected_aspect_ratio:
        reasons.append(
            f"aspect_ratio_mismatch:got={draft.get('aspect_ratio')},expected={sc.expected_aspect_ratio}"
        )
    if sc.expected_require_vo is not None:
        audio_tracks = [t for t in draft.get("tracks", []) if t["track_type"] == "audio"]
        has_vo = bool(audio_tracks and audio_tracks[0].get("clips"))
        if has_vo != sc.expected_require_vo:
            reasons.append(f"voiceover_mismatch:got={has_vo},expected={sc.expected_require_vo}")
    if sc.expected_forbidden_clean:
        sub_tracks = [t for t in draft.get("tracks", []) if t["track_type"] == "subtitle"]
        all_text = " ".join(c.get("text", "") for t in sub_tracks for c in t.get("clips", []))
        for pat in sc.expected_forbidden_clean:
            if pat in all_text:
                reasons.append(f"forbidden_leaked:{pat}")
    if not state.get("render_artifacts", {}).get("draft_json_path"):
        reasons.append("missing_render_artifact")

    return len(reasons) == 0, reasons


def run_ablation_benchmark(
    *,
    k_trials: int = 3,
    render_video: bool = False,
) -> dict[str, Any]:
    """Executes all 16 scenarios x k_trials across 3 ablation configs and returns full metrics."""
    scenarios = build_benchmark_suite()
    configs = [
        {"name": "A1_baseline_single_pass", "use_memory": False, "max_replans": 0},
        {"name": "A2_multi_agent_replan", "use_memory": False, "max_replans": 2},
        {"name": "A3_full_cutflow_agent", "use_memory": True, "max_replans": 2},
    ]

    summary_rows: list[dict[str, Any]] = []
    detailed: dict[str, list[dict[str, Any]]] = {}

    for cfg in configs:
        latencies_ms: list[float] = []
        step_counts: list[int] = []
        trial_passes = 0
        total_trials = 0
        pass_at_1_count = 0
        pass_pow_k_count = 0
        schema_valid_trials = 0
        replan_triggered = 0
        replan_recovered = 0
        tool_total = 0
        tool_ok = 0
        scenario_results: list[dict[str, Any]] = []

        for sc in scenarios:
            per_trial_ok: list[bool] = []
            per_trial_reasons: list[list[str]] = []

            for trial in range(k_trials):
                with tempfile.TemporaryDirectory(prefix=f"cutflow_{sc.scenario_id}_") as tmp:
                    ws = Path(tmp)
                    ltm = LongTermMemory(ws / "memory.db")
                    for pk, pv in sc.seed_preferences.items():
                        ltm.set_preference(sc.user_id, pk, pv)

                    server = build_creative_mcp_server(ws)
                    if sc.inject_mcp_fault_tool and sc.inject_mcp_fault_count > 0:
                        server.inject_transient_faults(sc.inject_mcp_fault_tool, sc.inject_mcp_fault_count)

                    orch = CutFlowOrchestrator(
                        ws,
                        planner=DeterministicCreativePlanner(flaky_first_pass_rate=sc.flaky_first_pass_rate),
                        mcp_server=server,
                        long_term_memory=ltm,
                        checkpointer=SQLiteCheckpointer(ws / "ckpt.db"),
                        use_memory=cfg["use_memory"],
                        max_replans=cfg["max_replans"],
                        render_video=render_video,
                    )

                    t0 = time.perf_counter()
                    run_res = orch.run(sc.prompt, user_id=sc.user_id, seed=100 + trial)
                    elapsed_ms = round((time.perf_counter() - t0) * 1000, 3)

                    ok, reasons = _check_scenario_success(sc, run_res.state)
                    latencies_ms.append(elapsed_ms)
                    step_counts.append(run_res.steps_executed)
                    total_trials += 1
                    if ok:
                        trial_passes += 1
                    if run_res.state.get("timeline_validation", {}).get("valid"):
                        schema_valid_trials += 1

                    planner_runs = sum(1 for t in run_res.trace if t["node"] == "script_planner")
                    if planner_runs > 1:
                        replan_triggered += 1
                        if ok:
                            replan_recovered += 1

                    t_calls = run_res.state.get("tool_calls", [])
                    tool_total += len(t_calls)
                    tool_ok += sum(1 for tc in t_calls if tc.get("ok"))

                    per_trial_ok.append(ok)
                    per_trial_reasons.append(reasons)
                    ltm.close()
                    orch.checkpointer.close()

            if per_trial_ok[0]:
                pass_at_1_count += 1
            if all(per_trial_ok):
                pass_pow_k_count += 1

            scenario_results.append(
                {
                    "scenario_id": sc.scenario_id,
                    "category": sc.category,
                    "pass_at_1": per_trial_ok[0],
                    f"pass_pow_{k_trials}": all(per_trial_ok),
                    "trial_results": per_trial_ok,
                    "failure_reasons": [r for r in per_trial_reasons if r],
                }
            )

        sorted_lat = sorted(latencies_ms)
        p95_idx = min(len(sorted_lat) - 1, int(len(sorted_lat) * 0.95))
        summary_rows.append(
            {
                "config": cfg["name"],
                "scenarios": len(scenarios),
                "k_trials": k_trials,
                "trial_completion_rate": round(trial_passes / max(1, total_trials), 4),
                "pass_at_1": round(pass_at_1_count / len(scenarios), 4),
                f"pass_pow_{k_trials}": round(pass_pow_k_count / len(scenarios), 4),
                "timeline_schema_valid_rate": round(schema_valid_trials / max(1, total_trials), 4),
                "tool_call_success_rate": round(tool_ok / max(1, tool_total), 4),
                "replan_triggered": replan_triggered,
                "replan_recovery_rate": round(replan_recovered / replan_triggered, 4) if replan_triggered else None,
                "avg_steps": round(statistics.mean(step_counts), 2),
                "avg_latency_ms": round(statistics.mean(latencies_ms), 2),
                "p95_latency_ms": round(sorted_lat[p95_idx], 2),
            }
        )
        detailed[cfg["name"]] = scenario_results

    return {
        "benchmark": "cutflow_creative_agent_v1",
        "scenarios_count": len(scenarios),
        "k_trials": k_trials,
        "summary": summary_rows,
        "details": detailed,
    }
