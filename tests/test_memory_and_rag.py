import time
from pathlib import Path

from cutflow_agent.memory import LongTermMemory, WorkingMemory
from cutflow_agent.rag import build_default_cloud_album


def test_working_memory_token_budget_compression():
    wm = WorkingMemory(max_tokens=120, keep_recent=2)
    for i in range(10):
        wm.add("user", f"这是第 {i} 轮剪辑修改意见，请把转场节奏调快并调整字幕字号与暖色调风格。")
    assert wm.compressions >= 1
    assert len(wm.messages) == 2
    assert "[Compressed Session Summary]" in wm.render_context()


def test_long_term_memory_override_decay_and_episode_recall(tmp_path: Path):
    ltm = LongTermMemory(tmp_path / "mem.db")
    now = time.time()
    ltm.set_preference("u1", "aspect_ratio", "16:9", updated_at=now - 10)
    ltm.set_preference("u1", "aspect_ratio", "9:16", updated_at=now)
    # Stale low-confidence preference from 120 days ago should decay below threshold
    ltm.set_preference("u1", "stale_filter", "sepia", confidence=0.5, updated_at=now - 120 * 86400)

    prefs = ltm.get_preferences("u1", now_ts=now)
    assert prefs["aspect_ratio"] == "9:16"
    assert "stale_filter" not in prefs

    ltm.record_episode("u1", "d1", "旅行风景Vlog", "海边日落15秒治愈剪辑")
    ltm.record_episode("u1", "d2", "咖啡烘焙探店", "拿铁拉花慢动作")
    recalled = ltm.recall_episodes("u1", query="海边 日落", limit=1)
    assert recalled[0]["draft_id"] == "d1"
    ltm.close()


def test_cloud_album_hybrid_rag_relevance():
    rag = build_default_cloud_album()
    hits = rag.search("海边 日落 旅行 治愈", top_k=3, aspect_ratio="9:16")
    assert len(hits) == 3
    assert hits[0].asset.asset_id == "album_001"
    assert hits[0].bm25_score > 0
    assert hits[0].vector_score > 0

    # Aspect ratio filtering prefers 16:9 drone landscape
    drone_hits = rag.search("雪山 航拍 横屏", top_k=2, aspect_ratio="16:9")
    assert drone_hits[0].asset.asset_id == "album_007"
