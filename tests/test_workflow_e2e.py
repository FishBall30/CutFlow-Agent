from pathlib import Path

from cutflow_agent.evaluator import run_ablation_benchmark
from cutflow_agent.llm_client import DeterministicCreativePlanner
from cutflow_agent.workflow import CutFlowOrchestrator


def test_end_to_end_multimodal_render_and_replan(tmp_path: Path):
    orch = CutFlowOrchestrator(
        tmp_path,
        planner=DeterministicCreativePlanner(flaky_first_pass_rate=1.0),
        use_memory=True,
        max_replans=2,
        render_video=True,
    )
    orch.long_term_memory.set_preference("creator_1", "aspect_ratio", "9:16")
    orch.long_term_memory.set_preference("creator_1", "forbidden_patterns", ["！", "!"])

    res = orch.run("帮我做一个12秒海边日落治愈旅行Vlog，温暖旁白", user_id="creator_1", seed=42)
    assert res.status == "completed"
    assert res.state["critic_passed"] is True
    assert res.state["timeline_validation"]["valid"] is True

    # Because flaky_first_pass_rate=1.0, Critic must trigger at least 1 replan
    planner_runs = sum(1 for t in res.trace if t["node"] == "script_planner")
    assert planner_runs >= 2

    artifacts = res.state["render_artifacts"]
    assert Path(artifacts["draft_json_path"]).exists()
    assert Path(artifacts["srt_path"]).exists()
    assert artifacts["master_audio_path"] and Path(artifacts["master_audio_path"]).exists()
    assert artifacts["preview_video_path"] and Path(artifacts["preview_video_path"]).exists()
    assert artifacts["video_frames_written"] > 0

    # Ensure forbidden exclamation marks were cleaned after replan
    srt_text = Path(artifacts["srt_path"]).read_text(encoding="utf-8")
    assert "！" not in srt_text and "!" not in srt_text

    orch.long_term_memory.close()
    orch.checkpointer.close()


def test_ablation_benchmark_shows_monotonic_improvement():
    report = run_ablation_benchmark(k_trials=2, render_video=False)
    by_cfg = {row["config"]: row for row in report["summary"]}
    a1 = by_cfg["A1_baseline_single_pass"]["pass_pow_2"]
    a2 = by_cfg["A2_multi_agent_replan"]["pass_pow_2"]
    a3 = by_cfg["A3_full_cutflow_agent"]["pass_pow_2"]
    assert a1 < a2 < a3
    assert a3 == 1.0
