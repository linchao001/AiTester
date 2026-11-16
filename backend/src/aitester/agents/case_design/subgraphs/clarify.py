"""需求澄清子图：一条「先查清楚、再改写」的确定性工作流，不是 react 循环。

把「澄清需求」拆成固定的一串节点，模型只在五个点上做内容判断（关键词、结构化、模糊点、
裁决、改写），批次化的工具调用由本文件自己编排。一轮澄清往往扫不干净，所以改写之后
还会把本轮结论并进结构化清单再扫一轮，直到扫不出阻塞级模糊点（或到轮次上限）：

    probe → gate → tools → keywords → gate → tools → recall → structure → gaps
          → gate → tools → triage →（有未决问题）ask → compose
          →（还有阻塞级问题且未到上限）iterate（结论并进清单）→ gaps
          →（收敛或封顶）write_plan → gate → tools → report → END

- probe：定位需求文档（消息里点了名就按名字找，否则在工作空间的需求目录里找最新一份），
  读出原文，并算好交付路径 `.AiTester/design/<需求文档名>/澄清后需求prd.md`；顺手把配图
  OCR 与 HTML 原型读成材料，并把原型材料整理成一份**一次性的原型摘要**——后面几个节点读
  摘要，不重复把原文塞进提示词；
- keywords：模型从原文提取业务关键词（最多 5 个）；只在第一轮跑；
- recall：按关键词逐个检索知识库，并把召回块收进 `recall` 状态——后面几个节点都读它，
  不是随手算一遍就丢；只在第一轮跑，后续轮沿用这份召回；
- structure：需求要素结构化拆解，产出结构化需求清单（类型 / 内容 / 原文依据）；只在第一轮跑；
- gaps：拿清单做多维度的模糊点全域扫描（第二轮起扫的是并入历轮结论的清单），
  产出分级分类的模糊点列表：
  维度（角色权限 / 状态流转 / 数据口径 / 边界与异常 / 交互流程 / 依赖与集成 / 非功能 / 其他）、
  级别（阻塞 / 影响 / 参考），每条自带一个可直接写进正文的默认结论；
- lookup：拿阻塞与影响两级的问题再检索一次知识库，先让知识自己回答；
- triage：知识库裁决得了的给出结论，裁决不了的留给用户；参考级不问人，直接按默认结论写；
- ask：只把真正做不了主的问题挂成问答卡（`kind="ask"`），用户不答就按默认结论写；
- compose：以本轮底稿为底稿，把结论写进去，产出一份完整需求文档（只输出正文）；
- iterate：底稿换成这一轮的产物，把本轮结论并进结构化清单，再澄清一轮；不重挑关键词、
  不重查知识库、不重拆清单；只清本轮临时键，历轮结论与问过的问题留着；
- write_plan / report：收敛后经授权闸门落一次盘，并在回复末尾说明写在哪儿。

与通用对话子图的两点差别：不包装 react（拓扑是本文件自己拼的，模型不决定读哪个文件）；
挂起用问答卡而不是授权卡，作答经 `/api/chat/answer` 回到 `ask` 节点。

本模块仍是澄清的单一住处：子图名、诉求词、分诊判据、规程、构建函数全在这里；
监督者只负责「看用户这句话要不要进这里」，不自己持有澄清的任何细节。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Annotated, Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode
from langgraph.types import interrupt
from typing_extensions import TypedDict

from aitester.adapters.llm import LlmProvider
from aitester.adapters.tools.base import AiTooler
from aitester.agents.case_design.gate import plan_items
from aitester.agents.case_design.subgraphs.clarify_materials import (
    Materials,
    read_materials,
)
from aitester.kernel import (
    answers_from,
    control_of,
    gate_of,
    get_checkpointer,
    make_gate_node,
    round_no,
    stream_round,
    tool_error_message,
    unanswered,
)

# 子图名：登记表与监督者都按它指认本子图。
CLARIFY = "clarify"

# 「先澄清需求」的诉求词。宁可漏判（退回通用子图）也不误判：
# 误判会把一次正常任务拦进澄清流程，而漏判只是多问一轮。
CLARIFY_CUES = (
    "澄清",
    "需求确认",
    "确认需求",
    "需求不清晰",
    "需求不清楚",
    "需求不明",
    "理清需求",
    "梳理需求",
    "对齐需求",
    "先问清",
    "把需求问",
)

# 澄清规程：四个判断点（关键词/模糊点/裁决/改写）共用一份入参规程。
# 只写可执行的行为约束，不引入新的输出格式——各节点的 JSON 形状写在各自的任务里。
CLARIFY_SYSTEM = """\
[本轮职责：需求澄清]
在开始测试设计之前，把需求改写到可执行的程度，本次只做这件事。

- 原文是唯一底稿：需求文档里已经写明的范围、规则、字段与流程原样保留，不新增也不删减。
- 先查后问：业务关键词、场景规则与数据口径先查项目文件与知识库；能查到的事实直接给结论，
  不拿它去问用户。
- 只问做不了主的：知识库也裁决不了的业务取舍才列给用户；每个问题都给出可直接采纳的默认
  结论，用户不答就按默认结论写进正文。
- 只出口一份正文：最终交付是澄清后的完整需求文档，不含提问过程、分析过程与建议清单；
  确实无法确定的条目在正文里标注「（待确认）」。
- 配图与原型只是补充材料：配图 OCR 只补全正文写到的细节，与正文冲突以正文为准；
  HTML 原型只作参考，正文没写的内容不据此新增；原型里的「必填 / 禁用 / 最多 N 字 /
  当前标签页 / 隐藏内容」标记只用来确认正文已写到的控件与校验，不据此推断流程或状态机。
"""

# 交付落点：工作空间下按需求文档名建目录，正文只写澄清后的需求。
_OUT_TEMPLATE = ".AiTester/design/{name}/澄清后需求prd.md"
_UNNAMED = "未命名需求"
# 找需求文档的范围与文件名线索：只扫工作空间的常用需求目录，不递归整棵树
# （递归会把上一次的「澄清后需求prd.md」当成需求原文）。
_PRD_DIRS = ("", "docs", "doc", "prd", "requirements", ".AiTester")
_PRD_GLOBS = ("*prd*.md", "*需求*.md", "*requirement*.md")
_PRD_TOKEN = re.compile(r"""[^\s"'`，。；：、）】]+\.md""")
_MAX_KEYWORDS = 5
# 一轮扫不干净时拿新稿再扫一轮；轮次上限同时是「不收敛」的兜底开关。
_MAX_ROUNDS = 3
# 模糊点是全域扫描的产物，清单本身可以长；但真正花检索预算的只有阻塞与影响两级。
_MAX_GAPS = 8
_MAX_LOOKUP = 5
_MAX_PRD_CHARS = 40000
_MAX_KNOWLEDGE_CHARS = 12000
_MAX_TOOL_CHARS = 2000
# 摘要按固定五节展开：模型只往这些桶里放东西，下游也按同一顺序读。
_SUMMARY_SECTIONS = (
    ("界面与区块", "screens"),
    ("控件与约束", "fields"),
    ("状态与分支", "flows"),
    ("关键文案", "copy"),
    ("本页未读到", "gaps"),
)
# 模糊点必须分维度、分级别：模型只能从这两组里选，节点再兜一次底。
_GAP_CATEGORIES = ("角色权限", "状态流转", "数据口径", "边界与异常",
                   "交互流程", "依赖与集成", "非功能", "其他")
_GAP_LEVELS = ("阻塞", "影响", "参考")
# 只有阻塞与影响两级会去检索、会挂到问答卡上：参考级自带默认结论，问了也是默认值。
_GAP_ASK_LEVELS = ("阻塞", "影响")

# 问答卡的调用 id 必须确定性：resume 会重跑 ask 节点，载荷要能逐字重放。
# 末尾按轮次拼后缀：待批注册表按 call_id 去重与查重，同 id 的第二张卡会被直接吞掉。
_ASK_CALL_ID = "ask-clarify"
_WRITE_CALL_ID = "write-prd"
_READ_PRD_CALL_ID = "read-prd"
_READ_OUT_CALL_ID = "read-out"


class ClarifyState(TypedDict, total=False):
    """子图私有状态：父图只共享 `messages`，其余键在本子图内闭环。

    私有键每轮由 probe 全量重置——检查点会跨轮留下一轮的残留值，靠「没写就不覆盖」会读旧账。
    """

    messages: Annotated[list[BaseMessage], add_messages]
    request: str           # 父图投喂的本轮用户输入（只读）
    reply: str             # 交给父图的正文出口
    prd_path: str          # 需求原文的绝对路径（找不到为空）
    prd_name: str          # 交付目录名（需求文档名）
    prd_text: str          # 需求原文（直读全量，不经过 read 工具的行号前缀与截断；永不改写）
    base_text: str         # 本轮分析底稿：首轮 = 原文，之后 = 上一轮的产出
    image_ocr: str         # 需求配图的 OCR 文字：补全原文细节，冲突以原文为准（没有材料为空）
    prototype: str         # HTML 原型的可见文本（JS 渲染页另附脚本文案）：原文材料，留作兜底与追溯
    prototype_summary: str # 原型材料的一次性摘要：下游读它，不再反复把原文塞进提示词
    out_path: str          # 交付路径（相对工作空间，写进 write 调用）
    round: int             # 当前澄清轮次（1 起）：轮次上限与问答卡 id 都按它算
    phase: str             # read / recall / lookup / write：决定 gate 之后去哪
    keywords: list[str]
    recall: str            # 关键词召回的知识块（第一轮落定，后续轮沿用，只读）
    recall_calls: dict[str, str]     # knowledge_search 的 call_id → 关键词
    structured: list[dict[str, str]] # 结构化需求清单：{id, type, title, detail, source}；
                                     # 第二轮起 detail 末尾挂着历轮澄清结论
    gaps: list[dict[str, str]]       # {id, element, category, level, question, default}
    lookup_calls: dict[str, str]     # knowledge_search 的 call_id → 问题 id
    resolved: list[dict[str, str]]   # {id, answer}：知识库裁决出来的结论
    open_ids: list[str]              # 知识库裁决不了、需要用户拍板的问题 id
    answers: dict[str, str]          # 用户作答（缺答已用 default 补齐）
    decisions: list[dict[str, str]]  # 历轮已澄清结论：{round, category, element, conclusion}
    seen: list[str]                  # 历轮问过的问题（字面兜底去重）
    doc: str                         # compose 产出的正文
    write_call_id: str               # write 调用的 id（没发起写盘为空）


class ClarifyInput(TypedDict, total=False):
    """输入端口：父图只投喂本轮用户这句话，不共享公共对话。"""

    request: str


class ClarifyOutput(TypedDict, total=False):
    """输出端口：交回最终回复；messages 只为让内部 tool 更新不被过滤，退出时清空。"""

    messages: list[BaseMessage]
    reply: str


def _last_human(messages: list[BaseMessage]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            return str(msg.content or "")
    return ""


def wants_clarification(messages: list[BaseMessage]) -> bool:
    """用户最近这句话里有没有「先澄清需求」的诉求。"""
    text = _last_human(messages)
    return any(cue in text for cue in CLARIFY_CUES)


def _text_of(message: Any) -> str:
    """消息正文 → 纯文本：兼容 content 为分段列表的 provider。"""
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(
            str(part.get("text", "")) if isinstance(part, dict) else str(part)
            for part in content
        )
    return str(content or "")


def _emit_calls(calls: list[dict[str, Any]], round_index: int) -> None:
    """把「这一批要调的工具」告诉前端。

    子图自己拼调用清单（不是 provider 返回的），折流只认 custom turn 里的 tool_calls：
    不发这一条，过程块就只有 step 没有 call，卡片上也看不到参数。
    """
    if not calls:
        return
    get_stream_writer()({"type": "turn", "round": round_index, "text": "",
                         "stopped": False, "tool_calls": calls})


def _tool_names(tools: list[AiTooler]) -> set[str]:
    return {str(getattr(tool, "name", "")) for tool in tools}


def _cwd_of(tools: list[AiTooler]) -> Path:
    """工作空间根：工具各自持有 cwd（装配层注入项目根），取第一个有 cwd 的即可。"""
    for tool in tools:
        cwd = getattr(tool, "cwd", None)
        if isinstance(cwd, str) and cwd.strip():
            return Path(cwd).expanduser()
    return Path.cwd()


def _safe_name(stem: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]', "", stem).strip().strip(".")
    return cleaned or _UNNAMED


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n\n（原文过长，此处截止；未覆盖的段落请保留原意。）"


def _find_prd(cwd: Path, text: str) -> Path | None:
    """定位需求原文：先认消息里点名的 .md，再在常用需求目录取最新一份。"""
    for token in _PRD_TOKEN.findall(text):
        target = Path(token)
        if not target.is_absolute():
            target = cwd / target
        if target.is_file():
            return target.resolve()
    newest: Path | None = None
    newest_at = 0.0
    for rel in _PRD_DIRS:
        base = cwd / rel if rel else cwd
        if not base.is_dir():
            continue
        for pattern in _PRD_GLOBS:
            for path in base.glob(pattern):
                if not path.is_file():
                    continue
                try:
                    stamp = path.stat().st_mtime
                except OSError:
                    continue
                if stamp > newest_at:
                    newest, newest_at = path, stamp
    return newest.resolve() if newest else None


def _json_object(text: str, what: str) -> dict[str, Any]:
    """模型的 JSON 结果 → dict。剥代码围栏、取首尾花括号，仍解析不了就响亮失败。"""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = "\n".join(raw.splitlines()[1:])
    if raw.endswith("```"):
        raw = "\n".join(raw.splitlines()[:-1])
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start:end + 1]
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what}没有返回可解析的 JSON：{(text or '')[:200]}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{what}返回的 JSON 不是对象")
    return data


def _ask_model(provider: LlmProvider, task: str, what: str,
               system: str = CLARIFY_SYSTEM) -> dict[str, Any]:
    reply = provider.invoke_messages(
        [SystemMessage(content=system), HumanMessage(content=task)]
    )
    return _json_object(_text_of(reply), what)


def _results(messages: list[BaseMessage], calls: dict[str, str]) -> list[tuple[str, str]]:
    """按 call_id 把本批工具结果取回来：键是计划时登记的关键词/问题 id。"""
    found: list[tuple[str, str]] = []
    for msg in messages:
        if isinstance(msg, ToolMessage):
            key = calls.get(str(msg.tool_call_id))
            if key is not None:
                found.append((key, _text_of(msg)))
    return found


def _knowledge(items: list[tuple[str, str]]) -> str:
    """知识块：逐条截断再拼，整体也有上限——召回结果不是越多越好。"""
    blocks: list[str] = []
    total = 0
    for key, text in items:
        body = text.strip()
        if not body:
            continue
        if len(body) > _MAX_TOOL_CHARS:
            body = body[:_MAX_TOOL_CHARS] + "…"
        block = f"### {key}\n{body}"
        if total + len(block) > _MAX_KNOWLEDGE_CHARS:
            break
        blocks.append(block)
        total += len(block)
    return "\n\n".join(blocks)


def _write_result(messages: list[BaseMessage], call_id: str) -> tuple[bool, str] | None:
    if not call_id:
        return None
    for msg in reversed(messages):
        if isinstance(msg, ToolMessage) and str(msg.tool_call_id) == call_id:
            ok = str(getattr(msg, "status", "success")) != "error"
            return ok, _text_of(msg)
    return None


def _write_tail(
    messages: list[BaseMessage], out_path: str, call_id: str,
    has_doc: bool, cancelled: bool,
) -> str:
    """回复末尾的一行去向说明：只说文档写到哪、成没成，不复述正文。"""
    if cancelled:
        return "本轮已停止：澄清后的需求文档没有写入工作空间。"
    if not has_doc:
        return "本轮没有产出澄清后的需求文档，请补充需求原文后重试。"
    if not out_path:
        return "澄清后的需求文档正文见上。"
    result = _write_result(messages, call_id)
    if result is None:
        return f"澄清后的需求文档没有落盘（`{out_path}` 未写入）。"
    ok, body = result
    if ok:
        return f"澄清后的需求文档已写入 `{out_path}`。"
    first = body.strip().splitlines()[0] if body.strip() else "未知原因"
    return f"写入 `{out_path}` 失败：{first}"


def _materials_block(ocr: str, prototype: str) -> str:
    """配图与原型材料段：紧跟在需求底稿后面；没有材料就整段不出现。"""
    blocks = [block.strip() for block in (ocr, prototype) if block.strip()]
    return "".join(f"\n\n{block}" for block in blocks)


def _materials_of(state: ClarifyState) -> str:
    """状态里的补充材料段：probe 读好一次，各轮各节点沿用，不重读不重识别。

    原型优先用摘要：它是一次性产物，比原文材料省一个数量级，却被五个判断点重复引用；
    摘要整理不出来（模型抽风或没产出）就退回原文材料，功能不受影响。
    """
    prototype = str(state.get("prototype_summary") or state.get("prototype") or "")
    return _materials_block(str(state.get("image_ocr") or ""), prototype)


def _prototype_prompt(materials: str) -> str:
    """原型摘要素材：只让模型整理材料里已有的东西，不许它凭界面常识补需求。"""
    return (
        "下面是 HTML 原型的清洗材料。确定性脚本已经剥掉样式与脚本、还原了弹窗/标签页/"
        "隐藏区块的边界、补上了控件约束（必填 / 上限 / 默认值 / 校验），每页还带着剪枝账本。"
        "请把它整理成「原型摘要」，只描述材料里出现的东西，不补充、不推测：\n"
        "- screens：界面与区块（页面、弹窗、标签页、步骤），标明哪个当前可见、哪个隐藏；\n"
        "- fields：控件名称、形态与约束，一行一个；\n"
        "- flows：材料里能看出的状态与分支（看不出的不要写）；\n"
        "- copy：校验提示、按钮、枚举选项等关键文案；\n"
        "- gaps：这页读不到或读不全的地方（只有标记没有内容、文字在图片里、疑似运行时生成）。\n"
        "页面是图片原型时，screens 里写「图片原型」，读到的文字放进 copy。\n\n"
        "只输出 JSON："
        '{"pages": [{"file": "页面文件名", "title": "页面标题", "screens": ["…"], '
        '"fields": ["…"], "flows": ["…"], "copy": ["…"], "gaps": ["…"]}]}\n\n'
        f"## 原型材料\n{materials}"
    )


def _prototype_lines(data: dict[str, Any]) -> str:
    """原型摘要 → 材料段：按页分节，段头保留「只作参考」的边界。

    摘要不截断：一页一块，抽到多少写多少；少页只是没写出来，不是被预算切掉。
    """
    pages = data.get("pages")
    blocks: list[str] = []
    for raw in pages if isinstance(pages, list) else []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        name = str(raw.get("file") or "").strip() or title
        if not name:
            continue
        lines = [f"### {name}" + (f"（{title}）" if title and title != name else "")]
        for label, key in _SUMMARY_SECTIONS:
            values = raw.get(key)
            items = [str(item).strip() for item in values] if isinstance(values, list) else []
            items = [item for item in items if item]
            if not items:
                continue
            lines.append(f"- {label}：")
            lines.extend(f"  - {item}" for item in items)
        if len(lines) == 1:
            continue
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    header = ("## HTML 原型摘要（由离线抽取的原型材料整理；仅作参考：PRD 没写的内容"
              "一律忽略，不得据此新增需求）")
    return f"{header}\n\n" + "\n\n".join(blocks)


def _summarize_prototypes(provider: LlmProvider, materials: str,
                          system: str = CLARIFY_SYSTEM) -> str:
    """原型材料 → 结构化摘要：读一次、落成产物，后续节点读它而不是原文。

    这一步只做「整理」不做「发明」；整理不出来就返回空串，调用方退回原文材料——
    材料是补充，不该把澄清链路带崩。
    """
    try:
        data = _ask_model(provider, _prototype_prompt(materials), "原型理解", system)
    except Exception:
        return ""
    return _prototype_lines(data)


def _keywords_prompt(base_text: str, materials: str = "") -> str:
    return (
        "下面是本轮需求底稿。请提取这条需求涉及的业务关键词（功能名、业务对象、角色、场景），"
        f"用于去知识库检索业务规则。最多 {_MAX_KEYWORDS} 个，按重要性排序，只要词本身。\n\n"
        '只输出 JSON：{"keywords": ["关键词1", "关键词2"]}\n\n'
        f"## 需求底稿\n{base_text}{materials}"
    )


def _structure_prompt(base_text: str, recall: str, materials: str = "") -> str:
    return (
        "下面是本轮需求底稿，以及从知识库召回的业务知识。请做「需求要素结构化拆解」："
        "把这条需求拆成可逐条核对的需求要素清单。每条给出：\n"
        "- type：要素类型，只能取 功能 / 角色 / 业务对象 / 字段与数据 / 流程与状态 / "
        "规则与约束 / 异常与边界 / 集成与依赖；\n"
        "- title：要素名称（名词短语，方便后续逐条引用）；\n"
        "- detail：该要素在原文里写明的内容（紧贴原文，不补充、不推断）；\n"
        "- source：原文里的依据（引用一句原文；原文没写就留空）。\n"
        "知识只用来理解术语，不改变「只拆原文写了什么」这条边界；原文没写的要素不要凭空补。\n"
        "配图与原型里出现、正文没写的东西也不算要素；原文说得含糊的，可以拿配图确认控件与文案。\n\n"
        '只输出 JSON：{"items": [{"type": "功能", "title": "…", "detail": "…", '
        '"source": "…"}]}\n\n'
        f"## 需求底稿\n{base_text}{materials}\n\n"
        f"## 知识库召回\n{recall or '（无）'}"
    )


def _listing(items: list[dict[str, str]]) -> str:
    """结构化清单 → 逐条文本：组装下游提示词用，也能直接看日志对齐。"""
    lines: list[str] = []
    for item in items:
        line = f"- [{item['type']}] {item['title']}：{item['detail']}"
        if item.get("source"):
            line += f"（原文：{item['source']}）"
        lines.append(line)
    return "\n".join(lines)


def _round_tag(state: ClarifyState) -> str:
    """检索与挂起用的轮次标签：同一个 thread 里多轮的 call_id 不能重名。"""
    return f"r{int(state.get('round') or 1)}"


def _question_key(text: str) -> str:
    """问题去重的字面键：去掉空白后比较，抓「原样复读」而不是同义改写。"""
    return re.sub(r"\s+", "", text)


def _decided_lines(state: ClarifyState) -> list[dict[str, str]]:
    """本轮每条模糊点的最终结论：知识库裁决优先，其次用户作答，最后默认结论。"""
    resolved = {item["id"]: item["answer"] for item in state.get("resolved") or []}
    answers = dict(state.get("answers") or {})
    round_tag = str(state.get("round") or 1)
    lines: list[dict[str, str]] = []
    for gap in state.get("gaps") or []:
        lines.append({
            "round": round_tag,
            "category": gap["category"],
            "element": gap["element"],
            "conclusion": (resolved.get(gap["id"]) or answers.get(gap["id"])
                           or gap["default"]),
        })
    return lines


def _merge_answers(
    structured: list[dict[str, str]], lines: list[dict[str, str]]
) -> list[dict[str, str]]:
    """把本轮结论并进要素清单：对得上要素就补在 detail 后，对不上就单列一条。

    第二轮不再重拆清单，gaps 只扫这份更新后的清单——结论必须落在清单里，
    否则清单仍是「原文写了什么」，扫描时看不出这些已经定了。
    """
    items = [dict(item) for item in structured]
    index = {_question_key(item["title"]): item for item in items}
    for line in lines:
        note = f"（第{line['round']}轮已澄清：{line['conclusion']}）"
        key = _question_key(str(line["element"]))
        target = index.get(key) if key else None
        if target is not None:
            if note not in target["detail"]:
                target["detail"] = f"{target['detail']}{note}"
            continue
        title = str(line["element"]).strip() or f"{line['category']}结论"
        fresh = {"id": f"s{len(items) + 1}", "type": "规则与约束",
                 "title": title, "detail": note, "source": ""}
        items.append(fresh)
        index[_question_key(title)] = fresh
    return items


def _earlier_block(decisions: list[dict[str, str]]) -> str:
    """历轮结论段：这些在底稿里都已经有答案，不该再被列成模糊点。"""
    if not decisions:
        return ""
    lines = [f"- 第{item['round']}轮｜{item['category']}｜{item['element'] or '整体'}："
             f"{item['conclusion']}" for item in decisions]
    return "\n\n## 已澄清结论（已经定下来的，不要再问）\n" + "\n".join(lines)


def _gaps_prompt(
    base_text: str, structured: str, recall: str,
    decisions: list[dict[str, str]] | None = None, materials: str = "",
) -> str:
    return (
        "下面是本轮需求底稿、结构化需求清单，以及从知识库召回的业务知识。"
        "请做「模糊点全域扫描」：对清单里的每个要素，逐个维度检查是否存在"
        "「模糊或不明确、会直接影响测试设计」的地方。\n"
        f"维度只能取：{' / '.join(_GAP_CATEGORIES)}。\n"
        f"按影响从大到小最多列 {_MAX_GAPS} 条。每条给出：\n"
        "- element：对应清单里的要素名称（照抄 title）；\n"
        "- category：维度，只能取上面列出的维度；\n"
        "- level：分级，只能取「阻塞」（不澄清就无法设计用例）/「影响」（影响用例覆盖面）/ "
        "「参考」（可按默认结论补全）；\n"
        "- question：要问用户的业务语言问题；\n"
        "- default：用户不回答时直接写进正文的结论——必须是完整、可落地的一句话，"
        "不能是「待定」「需要确认」。\n"
        "知识库里已经写明的内容不要再问；已经有结论的不要再问；"
        "配图与原型里写明的控件、文案、状态名算已写明，那些不要再问，但也不要据此新增需求；"
        "需求已经足够明确就返回空数组。\n\n"
        '只输出 JSON：{"gaps": [{"element": "…", "category": "…", "level": "…", '
        '"question": "…", "default": "…"}]}\n\n'
        f"## 需求底稿\n{base_text}{materials}\n\n"
        f"## 结构化需求清单\n{structured or '（无）'}\n\n"
        f"## 知识库召回\n{recall or '（无）'}"
        f"{_earlier_block(decisions or [])}"
    )


def _triage_prompt(
    prd_text: str, recall: str, lookup: str, gaps: list[dict[str, str]],
    materials: str = "",
) -> str:
    lines = [
        f"- {gap['id']}｜{gap['category']}｜{gap['level']}｜{gap['question']}"
        f"（默认：{gap['default']}）"
        for gap in gaps
    ]
    listing = "\n".join(lines) or "（无）"
    return (
        "下面是需求原文、业务知识，以及待裁决的问题清单。"
        "请优先用业务知识逐条裁决：能裁决的在 resolved 里给出结论（answer 直接写结论，"
        "必要时附一句依据）；业务知识不足以裁决的不要猜，不要放进 resolved。\n\n"
        '只输出 JSON：{"resolved": [{"id": "g1", "answer": "…"}]}\n\n'
        f"## 待裁决问题\n{listing}\n\n"
        f"## 业务知识\n{lookup or recall or '（无）'}\n\n"
        f"## 需求底稿\n{prd_text}{materials}"
    )


def _compose_prompt(state: ClarifyState, materials: str = "") -> str:
    decided = [*(state.get("decisions") or []), *_decided_lines(state)]
    decisions = "\n".join(
        f"- {item['category']}（{item['element'] or '整体'}）：{item['conclusion']}"
        for item in decided
    ) or "（无）"
    base = str(state.get("base_text") or state.get("prd_text") or "")
    rounds = int(state.get("round") or 1)
    # 第二轮起底稿已是上一轮的改写稿：把原始原文一并给到，免得越改越丢原文的范围与规则。
    anchor = (
        f"\n\n## 原始需求原文（写明的范围、规则、字段与流程不得删减）\n"
        f"{state.get('prd_text') or ''}"
        if rounds > 1 else ""
    )
    return (
        "请基于下面的材料，输出澄清后的完整需求文档。要求：\n"
        "1. 以需求底稿为唯一底稿：底稿写明的范围、规则、字段与流程原样保留，不新增也不删减；\n"
        "2. 把下面的裁决结论写进对应位置，正文里不要留「问题—回答」的痕迹；\n"
        "3. 只输出 Markdown 文档正文，不要解释澄清过程，不要附问题清单或修改说明；\n"
        "4. 仍然无法确定的条目在正文里标注「（待确认）」。\n\n"
        f"## 需求底稿\n{base}{materials}\n\n"
        f"## 结构化需求清单\n{_listing(state.get('structured') or []) or '（无）'}\n\n"
        f"## 业务关键词\n{'、'.join(state.get('keywords') or []) or '（无）'}\n\n"
        f"## 业务知识\n{state.get('recall') or '（无）'}\n\n"
        f"## 裁决结论\n{decisions}{anchor}"
    )


def build_clarify_graph(
    provider: LlmProvider, tools: list[AiTooler], *, system: str = CLARIFY_SYSTEM,
) -> CompiledStateGraph:
    """澄清子图：六段分析 + 一次问答 + 一次改写 + 一次落盘（授权闸门不放松）。

    `system` 是本子图的规程，由登记表上的 `ContextPolicy` 注入；默认值只在直调时兜底。
    """
    names = _tool_names(tools)
    can_read = "read" in names
    can_write = "write" in names
    can_search = "knowledge_search" in names
    cwd = _cwd_of(tools)

    def ask_json(task: str, what: str) -> dict[str, Any]:
        """本子图的模型调用：规程与任务分开拼，不把历轮对话塞进提示词。"""
        return _ask_model(provider, task, what, system)

    def probe(state: ClarifyState) -> dict[str, Any]:
        """一轮的起点：定原文、定交付路径，并把上一轮的私有键全部清零。"""
        # 私有流水每回合从公共区投喂的这句话重建：同线程再跑一轮也不继承上一轮的中间消息。
        previous = list(state.get("messages") or [])
        question = (str(state.get("request") or "").strip()
                    or _last_human(previous))
        messages = [HumanMessage(content=question)] if question else []
        found = _find_prd(cwd, question)
        if found is not None:
            prd_path = str(found)
            prd_name = _safe_name(found.stem)
            prd_text = _read_text(found) or question
        else:
            prd_path = ""
            prd_name = _UNNAMED
            prd_text = question
        out_path = _OUT_TEMPLATE.format(name=prd_name)
        text = _clip(prd_text, _MAX_PRD_CHARS)
        # 配图 OCR 与 HTML 原型只在本节点读一次：clarify 轮次沿用同一份，不重读不重识别
        # （材料读不出来也只是空串，不把整条澄清链路带崩）。
        materials = read_materials(found, cwd, text) if text.strip() else Materials()
        # 原型材料顺手整理成摘要：这一步也只在用户回合跑一次，逐轮复用。
        summary = (_summarize_prototypes(provider, materials.prototype, system)
                   if materials.prototype else "")
        clear = [RemoveMessage(id=m.id) for m in previous]
        reset: dict[str, Any] = {
            "request": question,
            "messages": [*clear, *messages],
            "prd_path": prd_path,
            "prd_name": prd_name,
            "prd_text": text,
            "base_text": text,
            "image_ocr": materials.ocr,
            "prototype": materials.prototype,
            "prototype_summary": summary,
            "out_path": out_path,
            "round": 1,
            "phase": "read",
            "keywords": [],
            "recall": "",
            "recall_calls": {},
            "structured": [],
            "gaps": [],
            "lookup_calls": {},
            "resolved": [],
            "open_ids": [],
            "answers": {},
            "decisions": [],
            "seen": [],
            "doc": "",
            "write_call_id": "",
        }
        if not prd_text.strip():
            # 没有需求原文就没有可澄清的对象：直接去收尾，别让模型对着空串编文档。
            reset["phase"] = "write"
            return reset
        calls: list[dict[str, Any]] = []
        if can_read:
            if prd_path:
                calls.append({"id": _READ_PRD_CALL_ID, "name": "read",
                              "args": {"file_path": prd_path}})
            # 交付文件已存在时要先读一次：write 的「改前必读」守卫只认观察记录，
            # 这里顺手读完，第二次澄清才不会撞上 not_observed。
            if (cwd / out_path).is_file():
                calls.append({"id": _READ_OUT_CALL_ID, "name": "read",
                              "args": {"file_path": out_path}})
        if calls:
            _emit_calls(calls, round_no(messages))
            reset["messages"] = [*clear, *messages, AIMessage(content="", tool_calls=calls)]
        return reset

    def keywords(state: ClarifyState) -> dict[str, Any]:
        """业务关键词：只挑词，不让模型顺便推理。底稿换了就重新挑一遍。"""
        base_text = str(state.get("base_text") or "")
        data = ask_json(_keywords_prompt(base_text, _materials_of(state)), "业务关键词分析")
        words: list[str] = []
        for item in data.get("keywords") or []:
            word = str(item).strip()
            if word and word not in words:
                words.append(word)
        words = words[:_MAX_KEYWORDS]
        calls: list[dict[str, Any]] = []
        pairs: dict[str, str] = {}
        if can_search:
            # call_id 带轮次：`_results` 按 tool_call_id 从全部历史消息里取结果，
            # 同名的话第二轮会把上一轮的检索结果一并拼进来。
            tag = _round_tag(state)
            for index, word in enumerate(words, start=1):
                call_id = f"kb-{tag}-k{index}"
                pairs[call_id] = word
                calls.append({"id": call_id, "name": "knowledge_search",
                              "args": {"query": word, "limit": 6, "bucket": "all"}})
        out: dict[str, Any] = {"keywords": words, "recall_calls": pairs,
                               "phase": "recall"}
        if calls:
            _emit_calls(calls, round_no(state.get("messages") or []))
            out["messages"] = [AIMessage(content="", tool_calls=calls)]
        return out

    def recall(state: ClarifyState) -> dict[str, Any]:
        """召回落地：把关键词那一批检索结果收成知识块存进状态，后续节点都读它。

        没有检索工具就是空串——「查过但没有」和「没查」在状态里必须分得开。
        """
        messages = list(state.get("messages") or [])
        blocks = _knowledge(_results(messages, state.get("recall_calls") or {}))
        return {"recall": blocks}

    def structure(state: ClarifyState) -> dict[str, Any]:
        """结构化解析：把底稿拆成要素清单，每条留下依据（可回溯，不靠印象）。"""
        data = ask_json(
            _structure_prompt(str(state.get("base_text") or ""),
                              str(state.get("recall") or ""), _materials_of(state)),
            "需求结构化解析",
        )
        items: list[dict[str, str]] = []
        for raw in data.get("items") or []:
            if not isinstance(raw, dict):
                continue
            detail = str(raw.get("detail") or "").strip()
            if not detail:
                continue
            items.append({
                "id": f"s{len(items) + 1}",
                "type": str(raw.get("type") or "").strip() or "功能",
                "title": str(raw.get("title") or "").strip() or f"要素{len(items) + 1}",
                "detail": detail,
                "source": str(raw.get("source") or "").strip(),
            })
        return {"structured": items}

    def gaps(state: ClarifyState) -> dict[str, Any]:
        """模糊点：多维度全域扫描，每条带维度、级别与能直接写进正文的默认结论。"""
        messages = list(state.get("messages") or [])
        data = ask_json(
            _gaps_prompt(str(state.get("base_text") or ""),
                         _listing(list(state.get("structured") or [])),
                         str(state.get("recall") or ""),
                         list(state.get("decisions") or []), _materials_of(state)),
            "需求模糊点分析",
        )
        # 字面兜底：问过的问题即使模型换个措辞又问一次，只要字面重合就直接丢弃。
        seen = {_question_key(str(item)) for item in state.get("seen") or []}
        items: list[dict[str, str]] = []
        for raw in data.get("gaps") or []:
            if not isinstance(raw, dict):
                continue
            question = str(raw.get("question") or "").strip()
            if not question:
                continue
            key = _question_key(question)
            if key in seen:
                continue
            seen.add(key)
            category = str(raw.get("category") or "").strip()
            level = str(raw.get("level") or "").strip()
            items.append({
                "id": f"g{len(items) + 1}",
                "element": str(raw.get("element") or "").strip(),
                "category": category if category in _GAP_CATEGORIES else "其他",
                "level": level if level in _GAP_LEVELS else "影响",
                "question": question,
                "default": str(raw.get("default") or "").strip() or "按需求原文执行",
            })
            if len(items) >= _MAX_GAPS:
                break
        # 只给阻塞与影响两级花检索预算：参考级自带默认结论，查了也不会拿去问用户。
        wanted = [item for item in items if item["level"] in _GAP_ASK_LEVELS][:_MAX_LOOKUP]
        calls: list[dict[str, Any]] = []
        pairs: dict[str, str] = {}
        if can_search:
            tag = _round_tag(state)
            for item in wanted:
                call_id = f"kb-{tag}-{item['id']}"
                pairs[call_id] = item["id"]
                calls.append({"id": call_id, "name": "knowledge_search",
                              "args": {"query": item["question"], "limit": 6,
                                       "bucket": "all"}})
        out: dict[str, Any] = {"gaps": items, "lookup_calls": pairs, "phase": "lookup"}
        if calls:
            _emit_calls(calls, round_no(messages))
            out["messages"] = [AIMessage(content="", tool_calls=calls)]
        return out

    def triage(state: ClarifyState) -> dict[str, Any]:
        """裁决：模型只回答知识库答得了的，剩下一律留给人（不静默丢问题）。

        参考级不参与裁决：它自带默认结论，问了用户也只是默认值，白白占注意力。
        """
        messages = list(state.get("messages") or [])
        gap_list = [gap for gap in state.get("gaps") or []
                    if gap["level"] in _GAP_ASK_LEVELS]
        knowledge = _knowledge(_results(messages, state.get("lookup_calls") or {}))
        data = ask_json(
            _triage_prompt(str(state.get("base_text") or ""),
                           str(state.get("recall") or ""), knowledge, gap_list,
                           _materials_of(state)),
            "需求裁决",
        )
        known = {gap["id"] for gap in gap_list}
        resolved: list[dict[str, str]] = []
        for raw in data.get("resolved") or []:
            if not isinstance(raw, dict):
                continue
            gap_id = str(raw.get("id") or "").strip()
            answer = str(raw.get("answer") or "").strip()
            if gap_id in known and answer:
                resolved.append({"id": gap_id, "answer": answer})
        answered = {item["id"] for item in resolved}
        open_ids = [gap["id"] for gap in gap_list if gap["id"] not in answered]
        return {"resolved": resolved, "open_ids": open_ids, "phase": "triage"}

    def ask(state: ClarifyState) -> dict[str, Any]:
        """问用户：一张卡挂完全部未决问题，阻塞级排前面；用户不答的按默认结论兜。"""
        gap_list = list(state.get("gaps") or [])
        by_id = {gap["id"]: gap for gap in gap_list}
        order = {level: index for index, level in enumerate(_GAP_LEVELS)}
        picked = sorted(
            (by_id[gap_id] for gap_id in (state.get("open_ids") or []) if gap_id in by_id),
            key=lambda gap: (order.get(gap["level"], len(order)), int(gap["id"][1:] or 0)),
        )
        questions = [
            {"id": gap["id"], "question": gap["question"], "default": gap["default"]}
            for gap in picked
        ]
        rounds = int(state.get("round") or 1)
        title = (f"需求澄清（第 {rounds} 轮）：还有 {len(questions)} 个问题需要你拍板"
                 if rounds > 1 else f"需求澄清：还有 {len(questions)} 个问题需要你拍板")
        value = interrupt({
            "type": "wait",
            "kind": "ask",
            # 每轮一张卡：待批注册表按 call_id 去重、作答也按它查重，沿用同一个 id
            # 会把第二轮的卡直接吞掉，用户看不到问题、run 挂死。
            "call_id": f"{_ASK_CALL_ID}-r{rounds}",
            "title": title,
            "questions": questions,
        })
        given = answers_from(value)
        answers: dict[str, str] = {}
        for item in questions:
            answer = str(given.get(item["id"]) or "").strip()
            answers[item["id"]] = answer or item["default"]
        return {"answers": answers, "phase": "asked"}

    def compose(state: ClarifyState, config: RunnableConfig) -> dict[str, Any]:
        """改写：只产出正文，走流式通道边写边下发；取消即在下一个检查点停笔。"""
        reply = stream_round(
            provider,
            [SystemMessage(content=system),
             HumanMessage(content=_compose_prompt(state, _materials_of(state)))],
            round_no(state.get("messages") or []),
            control_of(config),
        )
        return {"doc": _text_of(reply).strip(), "phase": "write"}

    def iterate(state: ClarifyState) -> dict[str, Any]:
        """进下一轮：底稿换成这一轮的产物，本轮临时键清零，历轮结论与问过的问题留着。

        与 probe 的分工：probe 是用户回合级（连原文一起重定），这里只走澄清轮次级——
        原文、交付路径、轮次结论都不动。

        第二轮不重挑关键词、不重查知识库、不重拆清单：知识沿用第一轮的召回，本轮结论
        直接并进结构化清单，下一轮 gaps 就扫这份更新后的清单。
        """
        rounds = int(state.get("round") or 1)
        doc = str(state.get("doc") or "").strip()
        questions = [gap["question"] for gap in state.get("gaps") or []]
        lines = _decided_lines(state)
        return {
            "round": rounds + 1,
            "base_text": doc or str(state.get("base_text") or ""),
            "decisions": [*(state.get("decisions") or []), *lines],
            "seen": [*(state.get("seen") or []), *questions],
            # 清单带上本轮结论：第二轮不再重拆，gaps 只扫这份更新后的清单。
            "structured": _merge_answers(list(state.get("structured") or []), lines),
            # 第二轮从 gaps 直接开始；phase 只是过渡占位，gaps 会改成 lookup。
            "phase": "read",
            "gaps": [],
            "lookup_calls": {},
            "resolved": [],
            "open_ids": [],
            "answers": {},
            "doc": "",
            "write_call_id": "",
        }

    def write_plan(state: ClarifyState, config: RunnableConfig) -> dict[str, Any]:
        """落盘计划：只有真的有正文、有写入工具、且没被停止时才发起写调用。"""
        control = control_of(config)
        doc = str(state.get("doc") or "")
        out_path = str(state.get("out_path") or "")
        if not doc or not out_path or not can_write or (
            control is not None and control.cancelled
        ):
            return {"phase": "write"}
        call = {"id": _WRITE_CALL_ID, "name": "write",
                "args": {"file_path": out_path, "content": doc}}
        _emit_calls([call], round_no(state.get("messages") or []))
        return {"phase": "write", "write_call_id": _WRITE_CALL_ID,
                "messages": [AIMessage(content="", tool_calls=[call])]}

    def report(state: ClarifyState, config: RunnableConfig) -> dict[str, Any]:
        """收尾：整篇回复 = 正文 + 一行为去向说明（写没写成、写到哪）。"""
        messages = list(state.get("messages") or [])
        doc = str(state.get("doc") or "").strip()
        rounds = int(state.get("round") or 1)
        control = control_of(config)
        tail = _write_tail(
            messages,
            str(state.get("out_path") or ""),
            str(state.get("write_call_id") or ""),
            bool(doc),
            control is not None and control.cancelled,
        )
        if rounds > 1 and doc:
            # 多轮才提：一轮走完的老回复保持逐字不变。
            tail = f"需求共澄清 {rounds} 轮。{tail}"
        reply = f"{doc}\n\n---\n\n{tail}" if doc else tail
        # 手写 turn 而不是借 stream_round：这一条只补尾注，正文已经在 compose 发过 delta。
        get_stream_writer()({"type": "turn", "round": round_no(messages),
                             "text": reply, "stopped": False, "tool_calls": []})
        # 私有流水的清理由宿主在边界统一做（build_stage_graph 的 _crop_removals）：
        # 子图只负责把正文交到 reply，不再各自 RemoveMessage。
        return {
            "reply": reply,
            "phase": "done",
        }

    tool_node = ToolNode(tools, handle_tool_errors=tool_error_message) if tools else None

    def run_tools(state: ClarifyState, config: RunnableConfig) -> dict[str, Any]:
        """只把没答过的调用交给 ToolNode——它自己会跑清单里的每一条（实测不过滤）。"""
        if tool_node is None:
            return {"messages": []}
        messages = list(state.get("messages") or [])
        idx, calls = unanswered(messages)
        if not calls:
            return {"messages": []}
        trimmed = messages[idx].model_copy(update={"tool_calls": calls})
        return tool_node.invoke(
            {"messages": [*messages[:idx], trimmed, *messages[idx + 1:]]}, config)

    next_phase = {
        "read": "keywords",
        "recall": "recall",
        "lookup": "triage",
        "write": "report",
    }

    def after_gate(state: ClarifyState) -> str:
        """还有没执行的批准调用就去 tools，否则按当前阶段前进。"""
        if unanswered(list(state.get("messages") or []))[1]:
            return "tools"
        phase = str(state.get("phase") or "")
        if phase not in next_phase:
            raise ValueError(f"澄清子图停在未知阶段：「{phase}」")
        return next_phase[phase]

    def after_triage(state: ClarifyState) -> str:
        return "ask" if state.get("open_ids") else "compose"

    def after_compose(state: ClarifyState, config: RunnableConfig) -> str:
        """改写之后：本轮还有阻塞/影响级模糊点、且没到上限，就拿新稿再扫一轮。

        收敛看「本轮扫出来的问题」而不是「还有没有挂卡」：裁决本身会引入新结论，
        得用写进了新结论的稿再校一遍才算干净。取消就收尾，不重开一轮。
        """
        control = control_of(config)
        if control is not None and control.cancelled:
            return "write_plan"
        if not str(state.get("doc") or "").strip():
            return "write_plan"
        rounds = int(state.get("round") or 1)
        blocking = [gap for gap in state.get("gaps") or []
                    if gap["level"] in _GAP_ASK_LEVELS]
        return "iterate" if blocking and rounds < _MAX_ROUNDS else "write_plan"

    graph = StateGraph(
        ClarifyState, input_schema=ClarifyInput, output_schema=ClarifyOutput,
    )
    graph.add_node("probe", probe)
    graph.add_node("gate", make_gate_node(gate_of, plan_items))
    graph.add_node("tools", run_tools)
    graph.add_node("keywords", keywords)
    graph.add_node("recall", recall)
    graph.add_node("structure", structure)
    graph.add_node("gaps", gaps)
    graph.add_node("triage", triage)
    graph.add_node("ask", ask)
    graph.add_node("compose", compose)
    graph.add_node("iterate", iterate)
    graph.add_node("write_plan", write_plan)
    graph.add_node("report", report)

    routes = {"tools": "tools", "keywords": "keywords", "recall": "recall",
              "gaps": "gaps", "triage": "triage", "report": "report"}
    graph.add_edge(START, "probe")
    graph.add_edge("probe", "gate")
    graph.add_conditional_edges("gate", after_gate, routes)
    graph.add_conditional_edges("tools", after_gate, routes)
    graph.add_edge("keywords", "gate")
    graph.add_edge("recall", "structure")
    graph.add_edge("structure", "gaps")
    graph.add_edge("gaps", "gate")
    graph.add_conditional_edges("triage", after_triage,
                                {"ask": "ask", "compose": "compose"})
    graph.add_edge("ask", "compose")
    graph.add_conditional_edges("compose", after_compose,
                                {"iterate": "iterate", "write_plan": "write_plan"})
    graph.add_edge("iterate", "gaps")
    graph.add_edge("write_plan", "gate")
    graph.add_edge("report", END)
    return graph.compile(checkpointer=get_checkpointer())
