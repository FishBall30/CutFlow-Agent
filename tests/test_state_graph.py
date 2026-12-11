from pathlib import Path

from cutflow_agent.state_graph import END, SQLiteCheckpointer, StateGraph


def test_cyclic_replan_and_loop_guard(tmp_path: Path):
    ckpt = SQLiteCheckpointer(tmp_path / "ckpt.db")
    g = StateGraph(checkpointer=ckpt)

    def plan(state: dict) -> dict:
        return {"attempts": state.get("attempts", 0) + 1}

    def check(state: dict) -> dict:
        return {"ok": state["attempts"] >= 3}

    g.add_node("plan", plan)
    g.add_node("check", check)
    g.set_entry_point("plan")
    g.add_edge("plan", "check")
    g.add_conditional_edges("check", lambda s: "done" if s["ok"] else "retry", {"done": END, "retry": "plan"})

    res = g.invoke({}, thread_id="t_cycle", max_steps=10)
    assert res.status == "completed"
    assert res.state["attempts"] == 3
    assert len(ckpt.list_history("t_cycle")) == 6

    # Verify recursion / loop guard stops infinite loops
    res_guard = g.invoke({}, thread_id="t_guard", max_steps=3)
    assert res_guard.status == "max_steps_exceeded"
    ckpt.close()


def test_hitl_interrupt_and_durable_resume(tmp_path: Path):
    db_file = tmp_path / "hitl.db"
    ckpt = SQLiteCheckpointer(db_file)
    g = StateGraph(checkpointer=ckpt)
    g.add_node("draft", lambda s: {"draft_ready": True, "title": s.get("title", "v1")})
    g.add_node("publish", lambda s: {"published": True, "final_title": s["title"]})
    g.set_entry_point("draft")
    g.add_edge("draft", "publish")
    g.add_edge("publish", END)

    paused = g.invoke({"title": "原始标题"}, thread_id="t_hitl", interrupt_before={"publish"})
    assert paused.status == "paused"
    assert paused.next_node == "publish"
    assert paused.state["draft_ready"] is True

    # Simulate process restart with new StateGraph instance pointing to same SQLite DB
    ckpt.close()
    ckpt2 = SQLiteCheckpointer(db_file)
    g2 = StateGraph(checkpointer=ckpt2)
    g2.add_node("draft", lambda s: {"draft_ready": True})
    g2.add_node("publish", lambda s: {"published": True, "final_title": s["title"]})
    g2.set_entry_point("draft")
    g2.add_edge("draft", "publish")
    g2.add_edge("publish", END)

    resumed = g2.resume("t_hitl", state_patch={"title": "人工审核后的标题"})
    assert resumed.status == "completed"
    assert resumed.state["published"] is True
    assert resumed.state["final_title"] == "人工审核后的标题"
    ckpt2.close()
