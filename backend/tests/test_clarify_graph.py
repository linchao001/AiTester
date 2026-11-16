"""澄清子图：自定义工作流（读原文 → 提关键词 → 召回落地 → 结构化解析 → 全域扫模糊点
→ 报给用户裁决 → 改写落盘）。

零网络：工具用 `streaming_fakes.local_tools`（cwd 落在 tmp_path），模型用 `ScriptedProvider`。
三组：
- 纯函数：目录名清洗、需求文档定位、JSON 剥壳、截断、尾注六分支、诉求词判定；
- 全链路：有工具（真落盘）与无工具（只出正文、报告未落盘）两条路径；
- 问答卡：真挂一次 interrupt，空作答按默认结论补。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from aitester.agents.case_design import CLARIFY_SYSTEM
from aitester.agents.case_design.subgraphs import clarify_materials as materials_module
from aitester.agents.case_design.subgraphs.clarify import (
    _ASK_CALL_ID,
    _clip,
    _find_prd,
    _json_object,
    _merge_answers,
    _prototype_lines,
    _safe_name,
    _write_tail,
    build_clarify_graph,
    wants_clarification,
)
from aitester.kernel import new_thread_id
from streaming_fakes import ScriptedProvider, local_tools

OUT = ".AiTester/design/{name}/澄清后需求prd.md"


def _graph(provider, tools):
    return build_clarify_graph(provider, tools)


def _run(graph, text: str, thread_id: str = "") -> dict:
    """从输入端口投喂 request；返回值从检查点取，才能看到子图私有状态。

    私有流水在退出节点会被清空，所以中途产生过的消息另外收一份到 `_seen_messages`，
    供「到底发起了几次写调用」这类断言使用。
    """
    config = {"configurable": {"thread_id": thread_id or new_thread_id()}}
    seen: list = []
    for chunk in graph.stream({"request": text}, config, stream_mode="updates"):
        for update in chunk.values():
            if isinstance(update, dict):
                seen.extend(update.get("messages") or [])
    state = dict(graph.get_state(config).values)
    state["_seen_messages"] = seen
    return state


def _reply(state: dict) -> str:
    return str(state.get("reply") or "")


# ---------------------------------------------------------------- 纯函数

def test_safe_name_drops_illegal_chars_and_falls_back() -> None:
    assert _safe_name("订单/支付:需求?") == "订单支付需求"
    assert _safe_name("...") == "未命名需求"          # 只剩点 = 什么也没有
    assert _safe_name("") == "未命名需求"


def test_find_prd_prefers_named_doc_then_newest_in_common_dirs(tmp_path: Path) -> None:
    old = tmp_path / "旧需求.md"
    old.write_text("旧", encoding="utf-8")
    new = tmp_path / "新需求.md"
    new.write_text("新", encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))             # 按 mtime 取最新，得拉开先后
    os.utime(new, (2_000_000, 2_000_000))

    assert _find_prd(tmp_path, "随便说说") == new.resolve()
    assert _find_prd(tmp_path, "看看 旧需求.md 这份") == old.resolve()
    assert _find_prd(tmp_path / "docs", "") is None   # 目录不存在 → 没有


def test_find_prd_does_not_recurse_into_delivery_dir(tmp_path: Path) -> None:
    """上一次的交付物不能被当成需求原文：产物目录不递归扫。"""
    delivered = tmp_path / ".AiTester" / "design" / "订单需求" / "澄清后需求prd.md"
    delivered.parent.mkdir(parents=True)
    delivered.write_text("上一轮的产物", encoding="utf-8")
    assert _find_prd(tmp_path, "") is None


def test_json_object_strips_fence_and_chatter() -> None:
    assert _json_object('```json\n{"keywords": ["支付"]}\n```', "关键词") == {"keywords": ["支付"]}
    assert _json_object('好的：{"gaps": []}。以上。', "模糊点") == {"gaps": []}

    with pytest.raises(ValueError) as exc:
        _json_object("不是 JSON", "裁决")
    assert str(exc.value).startswith("裁决没有返回可解析的 JSON：")

    with pytest.raises(ValueError) as exc:
        _json_object("[1]", "裁决")
    assert str(exc.value) == "裁决返回的 JSON 不是对象"


def test_clip_marks_truncation() -> None:
    assert _clip("abc", 5) == "abc"
    assert _clip("abcdef", 3) == "abc\n\n（原文过长，此处截止；未覆盖的段落请保留原意。）"


def test_write_tail_reports_every_outcome() -> None:
    ok = [ToolMessage(content="<path>x.md</path>", tool_call_id="write-prd")]
    bad = [ToolMessage(content="权限不足\n第二行", tool_call_id="write-prd", status="error")]

    assert _write_tail([], "x.md", "write-prd", True, True) == \
        "本轮已停止：澄清后的需求文档没有写入工作空间。"
    assert _write_tail([], "x.md", "write-prd", False, False) == \
        "本轮没有产出澄清后的需求文档，请补充需求原文后重试。"
    assert _write_tail(ok, "", "write-prd", True, False) == "澄清后的需求文档正文见上。"
    assert _write_tail([], "x.md", "write-prd", True, False) == \
        "澄清后的需求文档没有落盘（`x.md` 未写入）。"
    assert _write_tail(ok, "x.md", "write-prd", True, False) == \
        "澄清后的需求文档已写入 `x.md`。"
    assert _write_tail(bad, "x.md", "write-prd", True, False) == "写入 `x.md` 失败：权限不足"


def test_merge_answers_puts_conclusions_into_the_listing() -> None:
    """第二轮不重拆清单：结论并进原要素，对不上的单列一条，入参不改。"""
    items = [{"id": "s1", "type": "规则与约束", "title": "支付时限",
              "detail": "30 分钟", "source": "30 分钟内支付"}]
    lines = [
        {"round": "1", "category": "数据口径", "element": "支付时限",
         "conclusion": "超时自动关闭"},
        {"round": "1", "category": "角色权限", "element": "操作人",
         "conclusion": "仅运营"},
    ]
    merged = _merge_answers(items, lines)

    assert merged[0]["detail"] == "30 分钟（第1轮已澄清：超时自动关闭）"
    assert merged[1] == {"id": "s2", "type": "规则与约束", "title": "操作人",
                         "detail": "（第1轮已澄清：仅运营）", "source": ""}
    assert items[0]["detail"] == "30 分钟"          # 不改传入的清单


def test_wants_clarification_reads_only_the_latest_human() -> None:
    assert wants_clarification([HumanMessage(content="这个需求不清楚，先做需求澄清")])
    assert not wants_clarification([
        HumanMessage(content="先做需求澄清"),
        AIMessage(content="好"),
        HumanMessage(content="帮我生成用例"),
    ])


# ---------------------------------------------------------------- 全链路

def test_full_chain_writes_the_clarified_doc(tmp_path: Path) -> None:
    """一般路径：第一轮扫出阻塞级、都用知识裁决；第二轮扫干净 → 只落一次盘。"""
    prd = tmp_path / "订单需求.md"
    prd.write_text("# 订单需求\n下单后 30 分钟内需完成支付。", encoding="utf-8")
    doc = "# 订单需求\n\n下单后 30 分钟内完成支付，超时自动关闭订单并释放库存。"
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["支付", "订单关闭"]}'),
        AIMessage(content='{"items": [{"type": "规则与约束", "title": "支付时限",'
                          ' "detail": "下单后 30 分钟内需完成支付",'
                          ' "source": "下单后 30 分钟内需完成支付"}]}'),
        AIMessage(content='{"gaps": [{"element": "支付时限", "category": "数据口径",'
                          ' "level": "阻塞", "question": "超时后订单如何处理？",'
                          ' "default": "超时未支付自动关闭订单"}]}'),
        AIMessage(content='{"resolved": [{"id": "g1", "answer": "超时自动关闭，并释放库存"}]}'),
        AIMessage(content=doc),
        # 第二轮：结论已并进清单，直接从清单再扫一遍，扫不出阻塞级就收敛
        AIMessage(content='{"gaps": []}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content=doc),
    ])
    state = _run(_graph(provider, local_tools(tmp_path)), "先做需求澄清：订单需求.md")

    assert state["prd_path"] == str(prd.resolve())
    assert state["prd_name"] == "订单需求"
    assert state["out_path"] == OUT.format(name="订单需求")
    assert state["round"] == 2                        # 第一轮还有阻塞级 → 再扫一轮
    assert state["base_text"] == doc                  # 第二轮底稿 = 第一轮的产出
    assert state["decisions"] == [{"round": "1", "category": "数据口径",
                                   "element": "支付时限",
                                   "conclusion": "超时自动关闭，并释放库存"}]
    assert state["gaps"] == []                        # 第二轮扫干净 → 收敛
    assert state["open_ids"] == []                    # 全被知识裁决 → 不问用户
    assert state["phase"] == "done"
    # 第二轮不重拆清单：第一轮的结论并进原要素，gaps 扫的就是这份
    assert state["structured"] == [{
        "id": "s1", "type": "规则与约束", "title": "支付时限",
        "detail": "下单后 30 分钟内需完成支付（第1轮已澄清：超时自动关闭，并释放库存）",
        "source": "下单后 30 分钟内需完成支付",
    }]

    written = tmp_path / OUT.format(name="订单需求")
    assert written.read_text(encoding="utf-8") == doc
    assert _reply(state) == (
        f"{doc}\n\n---\n\n需求共澄清 2 轮。"
        f"澄清后的需求文档已写入 `{OUT.format(name='订单需求')}`。"
    )
    # 第二轮改写带上原始原文护栏，模糊点扫描看到的是并入结论的清单
    second_compose = "\n".join(str(m.content) for m in provider.calls[7])
    assert "## 原始需求原文" in second_compose
    second_gaps = "\n".join(str(m.content) for m in provider.calls[5])
    assert "## 已澄清结论" in second_gaps
    assert "第1轮已澄清：超时自动关闭，并释放库存" in second_gaps
    # 第一轮五个判断点、第二轮三个（不重挑关键词、不重拆清单），都吃同一份规程
    assert len(provider.calls) == 8
    assert all(str(call[0].content) == CLARIFY_SYSTEM for call in provider.calls)


def test_without_tools_it_reports_the_doc_was_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有工具就没有读写：正文照出，尾注说实话（未落盘）。"""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["支付"]}'),
        AIMessage(content='{"items": []}'),           # 没有可拆的要素，直接看完事
        AIMessage(content='{"gaps": []}'),            # 没有模糊点 → 不打断用户
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="澄清后的需求：支付超时 30 分钟自动关闭。"),
    ])
    state = _run(_graph(provider, []), "先做需求澄清：支付超时要写清楚")

    assert state["prd_path"] == ""                    # 没找到需求原文 → 用用户这句话当底稿
    assert state["prd_name"] == "未命名需求"
    out = OUT.format(name="未命名需求")
    assert _reply(state) == (
        "澄清后的需求：支付超时 30 分钟自动关闭。"
        f"\n\n---\n\n澄清后的需求文档没有落盘（`{out}` 未写入）。"
    )
    assert not (cwd / out).exists()


def test_empty_question_skips_the_model_entirely(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """没有需求原文就没有可澄清的对象：一次模型调用都不发，直接说实话。"""
    monkeypatch.chdir(tmp_path)
    provider = ScriptedProvider([])
    state = _run(_graph(provider, []), "")

    assert provider.calls == []
    assert _reply(state) == "本轮没有产出澄清后的需求文档，请补充需求原文后重试。"


# ---------------------------------------------------------------- 问答卡

def test_open_gap_hangs_an_ask_card_and_resume_fills_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """知识裁决不了的只留给人：挂一张问答卡，空作答按默认结论写进正文。"""
    monkeypatch.chdir(tmp_path)
    doc = "订单在 30 分钟未支付后自动关闭，仅运营角色可手动关闭。"
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["订单关闭"]}'),
        AIMessage(content='{"items": [{"type": "流程与状态", "title": "订单超时关闭",'
                          ' "detail": "下单后 30 分钟未支付自动关闭",'
                          ' "source": "30 分钟未支付自动关闭"}]}'),
        AIMessage(content='{"gaps": ['
                          '{"element": "订单超时关闭", "category": "数据口径",'
                          ' "level": "阻塞", "question": "超时多久关闭订单？",'
                          ' "default": "30 分钟未支付自动关闭"},'
                          '{"element": "订单超时关闭", "category": "角色权限",'
                          ' "level": "影响", "question": "谁能手动关闭订单？",'
                          ' "default": "仅运营角色可手动关闭"},'
                          '{"element": "订单超时关闭", "category": "交互流程",'
                          ' "level": "参考", "question": "关闭后发通知吗？",'
                          ' "default": "关闭后给下单用户发一条站内消息"}]}'),
        AIMessage(content='{"resolved": [{"id": "g1", "answer": "30 分钟"}]}'),
        AIMessage(content=doc),
        # 第二轮：结论已并进清单，直接从清单扫，干净就收敛
        AIMessage(content='{"gaps": []}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content=doc),
    ])
    graph = _graph(provider, [])
    config = {"configurable": {"thread_id": new_thread_id()}}

    chunks = list(graph.stream(
        {"request": "先做需求澄清：订单关闭规则"},
        config, stream_mode="updates",
    ))
    hits = [chunk["__interrupt__"][0] for chunk in chunks if "__interrupt__" in chunk]
    assert len(hits) == 1
    card = hits[0].value
    assert card["type"] == "wait"
    assert card["kind"] == "ask"
    assert card["call_id"] == f"{_ASK_CALL_ID}-r1"    # 卡号带轮次：第二轮的卡才不会被去重吞掉
    assert card["title"] == "需求澄清：还有 1 个问题需要你拍板"
    assert card["questions"] == [{
        "id": "g2", "question": "谁能手动关闭订单？", "default": "仅运营角色可手动关闭",
    }]
    assert len(provider.calls) == 4                   # 关键词、结构化、模糊点、裁决；改写还没跑
    assert [gap["level"] for gap in graph.get_state(config).values["gaps"]] == [
        "阻塞", "影响", "参考"]                     # 参考级不进问答卡

    graph.invoke(
        Command(resume={"decision": "answer", "answers": {"g2": ""}}), config,
    )
    state = graph.get_state(config).values
    assert state["round"] == 2                        # 第一轮还有阻塞/影响级 → 再扫一轮
    assert state["decisions"][1] == {
        "round": "1", "category": "角色权限", "element": "订单超时关闭",
        "conclusion": "仅运营角色可手动关闭",         # 空作答 → 补默认
    }
    assert state["decisions"][2]["conclusion"] == "关闭后给下单用户发一条站内消息"
    assert state["gaps"] == []                        # 第二轮扫干净 → 收敛
    # 三条结论都并进原要素：g1 用知识裁决、g2 用用户作答、g3 用默认结论
    assert state["structured"][0]["detail"] == (
        "下单后 30 分钟未支付自动关闭"
        "（第1轮已澄清：30 分钟）"
        "（第1轮已澄清：仅运营角色可手动关闭）"
        "（第1轮已澄清：关闭后给下单用户发一条站内消息）"
    )
    assert _reply(state) == (
        f"{doc}\n\n---\n\n需求共澄清 2 轮。"
        f"澄清后的需求文档没有落盘（`{OUT.format(name='未命名需求')}` 未写入）。"
    )
    compose_seen = "\n".join(str(m.content) for m in provider.calls[4])
    assert "- 角色权限（订单超时关闭）：仅运营角色可手动关闭" in compose_seen
    assert "- 数据口径（订单超时关闭）：30 分钟" in compose_seen
    second_gaps = "\n".join(str(m.content) for m in provider.calls[5])
    assert "（第1轮已澄清：仅运营角色可手动关闭）" in second_gaps


# ---------------------------------------------------------------- 多轮迭代

def test_round_cap_stops_after_three_rounds_and_writes_once(tmp_path: Path) -> None:
    """一直扫出阻塞级也不无限兜圈：第三轮封顶，只落一次盘。"""
    prd = tmp_path / "并发需求.md"
    prd.write_text("# 并发需求\n同时下单的人数上限待定。", encoding="utf-8")
    docs = [f"# 并发需求\n\n第 {n} 轮改写稿。" for n in (1, 2, 3)]

    def scan_round(question: str, doc: str) -> list[AIMessage]:
        """第二轮起：不重挑关键词、不重拆清单，只扫清单 + 裁决 + 改写。"""
        return [
            AIMessage(content='{"gaps": [{"element": "并发上限", "category": "数据口径",'
                              f' "level": "阻塞", "question": "{question}",'
                              ' "default": "上限 1000"}]}'),
            AIMessage(content='{"resolved": [{"id": "g1", "answer": "上限 1000"}]}'),
            AIMessage(content=doc),
        ]

    def first_round(question: str, doc: str) -> list[AIMessage]:
        return [
            AIMessage(content='{"keywords": ["并发", "下单"]}'),
            AIMessage(content='{"items": [{"type": "规则与约束", "title": "并发上限",'
                              ' "detail": "同时下单的人数上限待定", "source": "上限待定"}]}'),
            *scan_round(question, doc),
        ]

    provider = ScriptedProvider([
        *first_round("并发上限是多少？", docs[0]),
        *scan_round("上限超过之后怎么办？", docs[1]),
        *scan_round("超限提示文案是什么？", docs[2]),
    ])
    state = _run(_graph(provider, local_tools(tmp_path)), "先做需求澄清：并发需求.md")

    assert state["round"] == 3                        # 到上限就收，不再开第四轮
    assert len(state["decisions"]) == 2               # 翻篇的轮次才进 decisions，终轮结论留在 gaps
    assert state["gaps"][0]["level"] == "阻塞"
    assert (tmp_path / OUT.format(name="并发需求")).read_text(encoding="utf-8") == docs[2]
    writes = [call for msg in state["_seen_messages"] if isinstance(msg, AIMessage)
              for call in (msg.tool_calls or []) if call["name"] == "write"]
    assert len(writes) == 1                           # 中间轮只改状态，终轮才落盘
    assert "需求共澄清 3 轮。" in _reply(state)
    assert len(provider.calls) == 11


def test_reference_only_gaps_do_not_start_another_round(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """参考级自带默认结论，不进收敛判据：第一轮就不再开第二轮。"""
    monkeypatch.chdir(tmp_path)
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["支付"]}'),
        AIMessage(content='{"items": [{"type": "规则与约束", "title": "支付时限",'
                          ' "detail": "30 分钟", "source": "30 分钟内支付"}]}'),
        AIMessage(content='{"gaps": [{"element": "支付时限", "category": "交互流程",'
                          ' "level": "参考", "question": "超时提示文案是什么？",'
                          ' "default": "提示「订单已超时关闭」"}]}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="支付时限 30 分钟，超时提示「订单已超时关闭」。"),
    ])
    state = _run(_graph(provider, []), "先做需求澄清：支付超时")

    assert state["round"] == 1
    assert state["open_ids"] == []                    # 参考级不进问答卡
    assert state["decisions"] == []                   # 没有翻篇的轮次，结论留在 gaps
    assert state["gaps"][0]["level"] == "参考"
    assert len(provider.calls) == 5                   # 一轮走完，没有第二轮
    assert "需求共澄清" not in _reply(state)          # 单轮的老尾注逐字不变


def test_repeated_questions_are_dropped_in_the_next_round(tmp_path: Path) -> None:
    """第二轮把第一轮的问题原样复读：字面兜底直接丢弃，不重复算模糊点。"""
    prd = tmp_path / "订单需求.md"
    prd.write_text("# 订单需求\n下单后需在 30 分钟内完成支付。", encoding="utf-8")
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["支付"]}'),
        AIMessage(content='{"items": []}'),
        AIMessage(content='{"gaps": [{"element": "支付时限", "category": "数据口径",'
                          ' "level": "阻塞", "question": "超时后订单如何处理？",'
                          ' "default": "超时自动关闭"}]}'),
        AIMessage(content='{"resolved": [{"id": "g1", "answer": "超时自动关闭"}]}'),
        AIMessage(content="# 订单需求\n\n30 分钟内完成支付，超时自动关闭。"),
        # 第二轮：模型复读同一问题（只是多了空格），应被丢弃 → 收敛
        AIMessage(content='{"gaps": [{"element": "支付时限", "category": "数据口径",'
                          ' "level": "阻塞", "question": "超时后 订单如何处理？",'
                          ' "default": "超时自动关闭"}]}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="# 订单需求\n\n30 分钟内完成支付，超时自动关闭。"),
    ])
    state = _run(_graph(provider, local_tools(tmp_path)), "先做需求澄清：订单需求.md")

    assert state["round"] == 2
    assert state["gaps"] == []                        # 复读被字面兜底丢掉
    assert state["seen"] == ["超时后订单如何处理？"]
    assert state["decisions"][0]["conclusion"] == "超时自动关闭"
    assert len(provider.calls) == 8                   # 第二轮只扫清单，不重提关键词


def test_each_round_hangs_its_own_ask_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两轮都有做不了主的问题：两张卡的 call_id 必须不同（同 id 会被待批注册表吞掉）。"""
    monkeypatch.chdir(tmp_path)
    provider = ScriptedProvider([
        AIMessage(content='{"keywords": ["订单关闭"]}'),
        AIMessage(content='{"items": []}'),
        AIMessage(content='{"gaps": [{"element": "订单关闭", "category": "数据口径",'
                          ' "level": "阻塞", "question": "超时多久关闭订单？",'
                          ' "default": "30 分钟未支付自动关闭"}]}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="订单在 30 分钟未支付后自动关闭。"),
        AIMessage(content='{"gaps": [{"element": "订单关闭", "category": "角色权限",'
                          ' "level": "影响", "question": "谁能手动关闭订单？",'
                          ' "default": "仅运营角色可手动关闭"}]}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="订单在 30 分钟未支付后自动关闭，仅运营角色可手动关闭。"),
        AIMessage(content='{"gaps": []}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="订单在 30 分钟未支付后自动关闭，仅运营角色可手动关闭。"),
    ])
    graph = _graph(provider, [])
    config = {"configurable": {"thread_id": new_thread_id()}}
    text = "先做需求澄清：订单关闭规则"

    first = list(graph.stream(
        {"request": text}, config, stream_mode="updates",
    ))
    card1 = [chunk["__interrupt__"][0].value
             for chunk in first if "__interrupt__" in chunk][0]
    assert card1["call_id"] == f"{_ASK_CALL_ID}-r1"
    assert card1["title"] == "需求澄清：还有 1 个问题需要你拍板"

    second = list(graph.stream(
        Command(resume={"decision": "answer", "answers": {"g1": "超时 60 分钟"}}),
        config, stream_mode="updates",
    ))
    card2 = [chunk["__interrupt__"][0].value
             for chunk in second if "__interrupt__" in chunk][0]
    assert card2["call_id"] == f"{_ASK_CALL_ID}-r2"   # 换了轮次就换卡号
    assert card2["title"] == "需求澄清（第 2 轮）：还有 1 个问题需要你拍板"

    graph.invoke(
        Command(resume={"decision": "answer", "answers": {"g1": ""}}), config,
    )
    state = graph.get_state(config).values
    assert state["round"] == 3                        # 第二轮还有影响级 → 第三轮确认
    assert state["decisions"][:2] == [
        {"round": "1", "category": "数据口径", "element": "订单关闭",
         "conclusion": "超时 60 分钟"},
        {"round": "2", "category": "角色权限", "element": "订单关闭",
         "conclusion": "仅运营角色可手动关闭"},
    ]
    assert state["gaps"] == []
    # 两轮清单都是空的：结论逐轮单列成同一条要素
    assert state["structured"] == [{
        "id": "s1", "type": "规则与约束", "title": "订单关闭",
        "detail": "（第1轮已澄清：超时 60 分钟）（第2轮已澄清：仅运营角色可手动关闭）",
        "source": "",
    }]


# ---------------------------------------------------------------- 补充材料

def test_image_and_prototype_materials_reach_every_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配图 OCR 与 HTML 原型：读进状态，一次成摘要，之后每个提示词都带同一份材料。"""
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "弹窗.png").write_bytes(b"png")
    (tmp_path / "prototype").mkdir()
    (tmp_path / "prototype" / "新增.html").write_text(
        "<html><head><title>新增用户</title></head>"
        "<body><div>确定</div><div>取消</div></body></html>",
        encoding="utf-8",
    )
    (tmp_path / "需求.md").write_text(
        "# 需求\n弹窗见 ![弹窗](images/弹窗.png)，原型 prototype/新增.html。",
        encoding="utf-8",
    )
    scanned: list[str] = []

    def fake_ocr(path: Path, *args: object, **kwargs: object) -> list[str]:
        scanned.append(path.name)
        return ["新增用户 确定 取消"]

    monkeypatch.setattr(materials_module, "ocr_lines", fake_ocr)
    provider = ScriptedProvider([
        AIMessage(content=(
            '{"pages": [{"file": "新增.html", "title": "新增用户",'
            ' "screens": ["新增用户弹窗（当前可见）"],'
            ' "fields": ["用户名称：文本，必填"], "copy": ["确定", "取消"]}]}'
        )),
        AIMessage(content='{"keywords": ["新增用户"]}'),
        AIMessage(content='{"items": []}'),
        AIMessage(content='{"gaps": []}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="新增用户弹窗：确定、取消。"),
    ])
    state = _run(_graph(provider, local_tools(tmp_path)), "先做需求澄清：需求.md")

    assert "新增用户 确定 取消" in state["image_ocr"]
    assert "新增用户" in state["prototype"] and "取消" in state["prototype"]
    assert "控件与约束" in state["prototype_summary"]
    assert scanned == ["弹窗.png"]                    # 一次运行只识别一次，不重复跑 OCR
    # 第一个回合是原型摘要本身，吃的是原文材料；其余四个判断点吃的是摘要。
    assert "## 原型材料" in "\n".join(str(m.content) for m in provider.calls[0])
    for call in provider.calls[1:]:
        seen = "\n".join(str(m.content) for m in call)
        assert "## 需求配图 OCR" in seen
        assert "## HTML 原型摘要" in seen
        # 摘要替代了原文：剪枝账本只出现在原文材料里，出现在这里说明又塞了一遍原文。
        assert "> 覆盖：" not in seen


def test_prototype_summary_renders_sections_for_every_page() -> None:
    """摘要按固定五节展开；一页都不截断，长页也照写。"""
    data = {"pages": [
        {"file": "a.html", "title": "新增用户",
         "screens": ["弹窗"], "fields": ["用户名称：文本，必填"], "copy": ["确定"]},
        {"file": "b.html", "title": "列表页", "screens": ["列" * 100]},
    ]}

    text = _prototype_lines(data)

    assert text.startswith("## HTML 原型摘要（")
    assert "### a.html（新增用户）" in text and "### b.html（列表页）" in text
    # 五节的顺序固定，模型给的键名映射成人话标签。
    assert text.index("- 界面与区块：") < text.index("- 控件与约束：") < text.index("- 关键文案：")
    assert "未展开" not in text


def test_prototype_summary_of_empty_pages_is_empty() -> None:
    assert _prototype_lines({"pages": []}) == ""
    assert _prototype_lines({"pages": [{"file": "a.html"}]}) == ""


def test_prototype_summary_falls_back_to_raw_materials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """摘要整理失败不该丢材料：退回原文，五个判断点照样读到原型内容。"""
    (tmp_path / "prototype").mkdir()
    (tmp_path / "prototype" / "新增.html").write_text(
        "<html><body><div>确定</div></body></html>", encoding="utf-8"
    )
    (tmp_path / "需求.md").write_text("# 需求\n原型 prototype/新增.html。", encoding="utf-8")
    provider = ScriptedProvider([
        RuntimeError("原型摘要这一步挂了"),
        AIMessage(content='{"keywords": ["新增"]}'),
        AIMessage(content='{"items": []}'),
        AIMessage(content='{"gaps": []}'),
        AIMessage(content='{"resolved": []}'),
        AIMessage(content="正文"),
    ])

    state = _run(_graph(provider, local_tools(tmp_path)), "先做需求澄清：需求.md")

    assert state["prototype_summary"] == ""
    assert "## HTML 原型（仅作参考" in "\n".join(
        str(m.content) for m in provider.calls[-1]
    )
