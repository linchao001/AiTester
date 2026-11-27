"""监督者分诊：用户这一句话决定这一轮跑哪条子图。

三条契约：
- 没提澄清诉求（常态）→ 只跑通用 react 子图，澄清规程不进模型视野；
- 提了「先澄清需求」→ 跑澄清子图，规程拼在模型入参最前面；
- 同一会话的第二轮仍然能进子图（`stage_started` 随检查点留着，不能拿它当回合边界）。
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from aitester.agents.case_design import (
    CASE_DESIGN_ORCHESTRATION,
    CLARIFY,
    CLARIFY_SYSTEM,
    CONVERSE,
    make_supervisor,
)
from aitester.kernel import new_thread_id
from streaming_fakes import ScriptedProvider


def _run(provider: ScriptedProvider, text: str, thread_id: str = "") -> list[dict]:
    messages = [SystemMessage(content="主提示"), HumanMessage(content=text)]
    return list(CASE_DESIGN_ORCHESTRATION.stream(
        provider, [], messages, thread_id=thread_id or new_thread_id(),
    ))


def _contents(messages: list) -> list[str]:
    return [str(getattr(m, "content", "")) for m in messages]


def test_triage_reads_the_latest_user_sentence() -> None:
    """分诊只看用户刚说的那句；子图跑完回到中枢则读接力，没给就收尾。"""
    plan = make_supervisor()
    plain = {"messages": [HumanMessage(content="帮我按需求文档设计会议模块的用例")]}
    ask = {"messages": [HumanMessage(content="需求还不清楚，先做需求澄清再设计")]}
    assert plan(plain) == CONVERSE
    assert plan(ask) == CLARIFY

    # 子图跑完：尾条不是用户发言，读它给的下一跳；空 = 本轮结束
    done = {"messages": [HumanMessage(content="开始"), AIMessage(content="已澄清")]}
    assert plan({**done, "next_hint": CONVERSE}) == CONVERSE
    assert plan({**done, "next_hint": "", "stage_started": True}) is None


def test_plain_request_runs_converse_only() -> None:
    """常态路径：通用子图跑一轮就结束，澄清规程一个字都不进模型视野。"""
    provider = ScriptedProvider([AIMessage(content="我先看项目资料，再给设计顺序。")])
    events = _run(provider, "帮我按需求文档里的会议模块设计测试用例")

    assert events[-1]["reply"] == "我先看项目资料，再给设计顺序。"
    assert len(provider.calls) == 1
    assert CLARIFY_SYSTEM not in _contents(provider.calls[0])


# 澄清子图五个判断点各问一次模型：关键词 → 结构化 → 模糊点 → 裁决 → 改写。
# 没有工具、也没有需求文档，故不落盘，尾注说实话。
_CLARIFY_SCRIPT = [
    AIMessage(content='{"keywords": ["支付"]}'),
    AIMessage(content='{"items": []}'),
    AIMessage(content='{"gaps": []}'),               # 没有模糊点 → 不打断用户
    AIMessage(content='{"resolved": []}'),
]
_OUT = ".AiTester/design/未命名需求/澄清后需求prd.md"


def test_clarification_request_runs_clarify_procedure() -> None:
    """用户明确要澄清：换成澄清子图，规程拼在模型入参的最前面（且不落图状态）。"""
    doc = "先确认三件事：一、……"
    provider = ScriptedProvider([*_CLARIFY_SCRIPT, AIMessage(content=doc)])
    events = _run(provider, "这个需求我还没想清楚，先做需求澄清再写用例")

    assert events[-1]["reply"] == (
        f"{doc}\n\n---\n\n澄清后的需求文档没有落盘（`{_OUT}` 未写入）。"
    )
    assert len(provider.calls) == 5
    for call in provider.calls:
        seen = _contents(call)
        assert seen[0] == CLARIFY_SYSTEM              # 规程拼在最前面，各拼一次
        assert seen.count(CLARIFY_SYSTEM) == 1
    assert "这个需求我还没想清楚" in "".join(_contents(provider.calls[0]))


def test_second_turn_on_same_thread_still_routes() -> None:
    """同一线程第二轮：检查点里 `stage_started` 已是 True，仍然按这句话重新分诊。"""
    thread_id = new_thread_id()
    first = ScriptedProvider([AIMessage(content="第一轮：给你设计顺序")])
    _run(first, "帮我设计会议模块的用例", thread_id=thread_id)

    doc = "第二轮：先问清验收标准"
    second = ScriptedProvider([*_CLARIFY_SCRIPT, AIMessage(content=doc)])
    events = _run(second, "等等，需求还不清楚，先做需求澄清", thread_id=thread_id)

    assert events[-1]["reply"] == (
        f"{doc}\n\n---\n\n澄清后的需求文档没有落盘（`{_OUT}` 未写入）。"
    )
    assert len(second.calls) == 5                     # 真的进了子图，不是空跑收尾
    assert all(_contents(call)[0] == CLARIFY_SYSTEM for call in second.calls)
