from aitester.kernel import FoldState, delta_event, step_event, trace_of
from aitester.kernel.orchestration import stage_of


def test_stage_of_strips_checkpoint_suffix() -> None:
    assert stage_of(("stage_a:83fb5c77-76d9",)) == "stage_a"
    assert stage_of(("stage_a:83fb5c77", "inner:9f")) == "stage_a"
    assert stage_of(()) == ""


def test_stage_of_handles_namespace_without_suffix() -> None:
    assert stage_of(("converse",)) == "converse"


def test_single_graph_event_keys_are_unchanged_without_stage() -> None:
    assert set(delta_event(1, "x")) == {"type", "round", "text"}
    trace = trace_of("read", "ok", True, 1, "{}")
    assert set(step_event(trace)) == {"type", "tool", "ok", "round", "detail"}


def test_stage_appears_only_when_non_empty() -> None:
    assert delta_event(1, "x", stage="clarify")["stage"] == "clarify"
    trace = trace_of("read", "ok", True, 1, "{}")
    assert step_event(trace, stage="clarify")["stage"] == "clarify"


def test_fold_state_reports_every_event_but_delta_to_the_sink() -> None:
    written: list[tuple[str, dict]] = []
    state = FoldState(on_event=lambda t, p: written.append((t, p)))
    # feed 是生成器：不消费就不会执行体，副作用（含日志回调）都不会发生
    list(state.feed(("delta", {"round": 1, "text": "逐字"})))
    list(state.feed(("turn", {"round": 1, "text": "整轮", "stopped": False, "tool_calls": []})))
    list(state.feed(("tool", {"tool_call_id": "c1", "tool": "read", "result": "ok",
                              "ok": True, "call": {"name": "read", "args": {}},
                              "artifact": None})))
    assert [t for t, _ in written] == ["turn", "step"]


def test_turn_keeps_its_own_stage_even_though_reply_is_overwritten() -> None:
    """两个子图各说一句：finish.reply 只剩后者，但日志两条 turn 都在且各自带 stage。"""
    written: list[tuple[str, dict]] = []
    state = FoldState(on_event=lambda t, p: written.append((t, p)))
    list(state.feed(("turn", {"round": 1, "text": "前一段", "stopped": False,
                              "tool_calls": [], "stage": "converse"})))
    list(state.feed(("turn", {"round": 1, "text": "后一段", "stopped": False,
                              "tool_calls": [], "stage": "clarify"})))
    assert state.finish()["reply"] == "后一段"
    turns = [p for t, p in written if t == "turn"]
    assert [p["text"] for p in turns] == ["前一段", "后一段"]
    assert [p["stage"] for p in turns] == ["converse", "clarify"]
