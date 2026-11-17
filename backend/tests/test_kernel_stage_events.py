from aitester.kernel import delta_event, step_event, trace_of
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

