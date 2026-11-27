"""HTML 原型的离线抽取：把一份页面还原成带层级的可见文本，并交代剪掉了什么。

纯能力，不含任何智能体领域的判据——谁需要「从原型页面里读出内容」都可以用：

- 标题带级别、弹窗有开闭标记、重复面板只留一份（否则并列多态会被读成「同时成立」）；
- 白名单属性翻成可见文本（占位提示 / 按钮文案 / 默认值 / 图片说明）；
- 字段约束与选中/隐藏状态标出来（必填 / 禁用 / 最多 N 字 / 标签页当前 / 隐藏内容）；
- JS 渲染的壳页从脚本文案兜底，只认含中文的引号串，代码形状的串按账本舍弃；
- **不按字数截断**：抽到什么给什么，剪掉了什么由 `Coverage` 逐类记账。

只用标准库 `html.parser` 建一棵轻量树：要的是「谁属于谁」，不是完整的 DOM 能力。
OCR 不在这里——识别引擎在 `adapters/tools/ocr_tools`，本模块只处理 HTML 文本。

两个消费者：同包的 `read_html.py`（模型可调用）与澄清子图的 `clarify_materials.py`
（读进 state）。改这里的抽取规则两边同时生效，不要另起第二套。
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from pathlib import Path

__all__ = [
    "Coverage",
    "ScriptCopy",
    "analyze_page",
    "html_title",
    "html_to_text",
    "prototype_body",
    "read_html",
    "script_copy",
]


# input 的 value 是按钮文案或默认值，只有这两种类型不算可见信息。
_SKIP_VALUE_TYPES = frozenset({"hidden", "password"})
_BUTTON_VALUE_TYPES = frozenset({"submit", "button", "reset"})
# text 是 input 的默认类型，submit 已由按钮文案表达，标出来只是噪音；其余类型本身就是校验语义。
_PLAIN_INPUT_TYPES = frozenset({"", "text", "hidden"})
# 属性只有挂在「本身没有内文」的元素上才是唯一信息来源：button/a 的内文本来就在，
# 再补 aria-label 只会让同一句话出现两遍。
_ATTR_ELEMS = frozenset({"input", "textarea", "img", "select"})
# 校验正则常写成一大串：留前 40 字够看清校验意图，整串抄进来只会挤掉正文。
_MAX_MARK_CHARS = 40


_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title>", re.DOTALL | re.IGNORECASE)
_H1_RE = re.compile(r"<h[1-3]\b[^>]*>(.*?)</h[1-3]>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t\u3000]+")
# 行内拼接时把源码里的缩进换行也压成空格：那是排版，不是版面换行。
_INLINE_WS_RE = re.compile(r"[ \t\r\n\u3000]+")
# 表格行尾的「 | 」是列分隔符剩的，不该留在正文里。
_CELL_TAIL_RE = re.compile(r"(?:\s*\|\s*)+$")
_MULTILINE_RE = re.compile(r"\n\s*\n+")
_JUNK_LINE_RE = re.compile(r"""^[\s|、,，。.·\-—–:：/\\|~`"'“”()（）\[\]{}<>#*+]*$""")

# ---- 轻量结构树：块级独占一行，其余按行内拼接
_VOID_ELEMS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})
_BLOCK_ELEMS = frozenset({
    "address", "article", "aside", "blockquote", "button", "dd", "details", "dialog",
    "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1",
    "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol",
    "option", "p", "pre", "section", "summary", "table", "tbody", "tfoot", "thead",
    "tr", "ul",
})
# 单元格按行内处理：「 | 」得和同行其他格子拼在同一行，由 tr 结束统一换行。
_HEADING_ELEMS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# 跨面板去重只认容器：行内元素和 li 这类碎片不参与，免得误伤相邻短文本。
_DEDUP_ELEMS = frozenset({
    "article", "aside", "blockquote", "dialog", "div", "dl", "fieldset", "figure",
    "footer", "form", "header", "main", "nav", "ol", "section", "table", "ul",
})
# 只认词尾：projModal 是弹窗，projModalTitle / modal-body 是它内部的标题与主体，不能当容器。
_DIALOG_HINT_RE = re.compile(
    r"(?:^|[-_])(?:dialog|modal|popup|drawer|popover|sheet|layer|弹窗|弹层)"
    r"(?:[-_](?:wrap|root|container|mask|overlay|dialog))?$",
    re.IGNORECASE,
)
# 页面内标题从 4 级起：页级标题已被 _prototype_block 的「### 文件名」占掉。
_HEADING_DEPTH = 4
# 可见性：hidden 属性、display:none / visibility:hidden 内联样式、工具类里的 hidden 一类。
# 只认词边界：id="hiddenInput" 是名字带 hidden 的输入框，不是隐藏区块。
_HIDDEN_CLASS_RE = re.compile(
    r"(?:^|[-_])(?:hidden|hide|is-hidden|d-none)(?:$|[-_])", re.IGNORECASE
)
_STYLE_HIDDEN_RE = re.compile(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", re.IGNORECASE)
# 选中态：tab 走 aria-selected，其余界面多用工具类 active / current / selected。
_ACTIVE_CLASS_RE = re.compile(
    r"(?:^|[-_])(?:active|current|selected|is-active)(?:$|[-_])", re.IGNORECASE
)
# JS 渲染兜底：脚本体 → 引号串 → 带中文的那几条就是业务文案。
_SCRIPT_BODY_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)
_STYLE_BODY_RE = re.compile(r"<style\b[^>]*>(.*?)</style>", re.DOTALL | re.IGNORECASE)
_QUOTED_RE = re.compile(
    r"""'((?:[^'\\\n]|\\.){2,200})'|"((?:[^"\\\n]|\\.){2,200})"|`([^`\\]{2,200})`"""
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
# 英文文案的粗判据：字母开头、多词、带空格与常见标点——`submit` 这种单词量太低的
# 多半是 id/class/关键字，不记账，免得把「英语文案的盲区」写成一个虚高的数字。
_EN_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 _\-./&%:()（）,;!?]{5,80}$")
# 带这些片段的引号串是代码而不是文案：函数体、对象字面量、模板插值、URL 与色值。
# 对象键（`desc:`）与花括号是最明显的信号——中文文案里不会出现半角冒号和花括号；
# 正则字面量与内联 SVG 属性（不设字数上限后才露头的两类）单独列，靠 `replace(` / `(?:` /
# `stroke-` / `=\"` 这些只有源码才有的片段挡住。
_CODE_HINT_RE = re.compile(
    r"(?:=>|\bfunction\b|\b(?:var|const|let|return|if|for|document|window)\b"
    r"|://|#[0-9a-fA-F]{3,8}\b|\$\{|\{|\}|;|[A-Za-z_$][\w$]*\s*:"
    r"|\.replace\(|\(\?:|/g[,)]|\\\""
    r"|\b(?:aria|stroke|fill|class|xmlns)-?[a-z]*=|stroke-|innerHTML|querySelector)"
)
# 短于这个长度的块不算重复：一屏十个「确定」是正常界面，不是重复面板。
_DEDUP_MIN_CHARS = 40
_DEDUP_NOTE_CHARS = 24
# 可见文本少到这个程度（或占原文件比例低到不合理），就认为页面由 JS 渲染：DOM 里只有壳。
_SPARSE_MIN_CHARS = 300
_SPARSE_RATIO = 0.05
_SCRIPT_MARK = "［脚本内文案：本页由 JS 渲染，以下文字不在 DOM 里］"


@dataclass(frozen=True)
class ScriptCopy:
    """脚本兜底的结果：留下哪些文案、按什么理由丢了多少条。"""

    text: str = ""
    kept: int = 0
    code: int = 0
    non_cjk: int = 0


@dataclass(frozen=True)
class Coverage:
    """一页原型的读取账本：读到多少、剥掉多少、哪些是标记保留的。

    剪枝必须可对账：只说「截断过」而说不出丢了什么，模型就没法判断材料缺不缺。
    """

    raw: int = 0
    visible: int = 0
    style: int = 0
    script: int = 0
    code_strings: int = 0
    non_cjk_strings: int = 0
    copy_kept: int = 0
    deduped: int = 0
    hidden: int = 0

    def line(self) -> str:
        parts = [f"原文 {self.raw} 字 → 可见 {self.visible} 字"]
        if self.style or self.script:
            parts.append(f"样式 {self.style} 字、脚本 {self.script} 字未进正文")
        if self.code_strings:
            parts.append(f"脚本里 {self.code_strings} 条引号串判为代码舍弃")
        if self.non_cjk_strings:
            parts.append(f"另有 {self.non_cjk_strings} 条非中文引号串未取（可能是英文文案）")
        if self.copy_kept:
            parts.append(f"脚本文案用 {self.copy_kept} 条（全量）")
        if self.deduped:
            parts.append(f"重复面板省略 {self.deduped} 处")
        if self.hidden:
            parts.append(f"隐藏区块 {self.hidden} 个（已标注保留）")
        return "；".join(parts)


# ---------------------------------------------------------------- HTML 原型


def _flag(attrs: dict[str, str], name: str) -> bool:
    """布尔属性：写 `<input required>` 时值是空串，判的是「有没有这个键」。"""
    value = attrs.get(name)
    return value is not None and value.strip().lower() not in {"false", "0", "off"}


def _constraint_marks(typing: str, attrs: dict[str, str]) -> list[str]:
    """字段约束与状态：原型里这些只写在属性上，删标签就全丢了，而 PRD 最常漏写的就是它们。"""
    marks: list[str] = []
    if typing not in _PLAIN_INPUT_TYPES and typing not in _BUTTON_VALUE_TYPES:
        marks.append(f"［类型：{typing}］")
    if _flag(attrs, "required") or attrs.get("aria-required", "").lower() == "true":
        marks.append("［必填］")
    if _flag(attrs, "disabled") or attrs.get("aria-disabled", "").lower() == "true":
        marks.append("［禁用］")
    if _flag(attrs, "readonly"):
        marks.append("［只读］")
    if _flag(attrs, "checked"):
        marks.append("［已勾选］")
    if _flag(attrs, "multiple"):
        marks.append("［可多选］")
    maxlength = attrs.get("maxlength", "").strip()
    if maxlength.isdigit():
        marks.append(f"［最多 {maxlength} 字］")
    for key, label in (("min", "最小值"), ("max", "最大值"), ("step", "步长")):
        value = attrs.get(key, "").strip()
        if value:
            marks.append(f"［{label} {value}］")
    pattern = attrs.get("pattern", "").strip()
    if pattern:
        marks.append(f"［校验规则：{pattern[:_MAX_MARK_CHARS]}］")
    return marks


def _attr_marks(kind: str, attrs: dict[str, str]) -> str:
    """把白名单属性翻成可见文本：占位提示、按钮文案、默认值、图片说明，外加字段约束。

    属性是原型语义的一部分（placeholder 常写着填写示例与校验提示，
    input[type=submit] 的 value 就是按钮文字），删标签时会被一并抹掉；
    required / disabled / maxlength 这类约束只在属性上，正文里通常一句都没有。
    """
    if not attrs:
        return ""
    if kind == "img":
        marks = [f"［图片说明：{attrs['alt']}］" if attrs.get("alt") else ""]
        marks.append(f"［说明：{attrs['title']}］" if attrs.get("title") else "")
        return "".join(marks)
    typing = attrs.get("type", "").lower()
    marks = [f"［提示：{attrs['placeholder']}］" if attrs.get("placeholder") else ""]
    value = attrs.get("value")
    if value and typing not in _SKIP_VALUE_TYPES:
        label = "按钮" if typing in _BUTTON_VALUE_TYPES else "默认值"
        marks.append(f"［{label}：{value}］")
    marks.append(f"［控件名：{attrs['aria-label']}］" if attrs.get("aria-label") else "")
    marks.append(f"［说明：{attrs['title']}］" if attrs.get("title") else "")
    return "".join(marks) + "".join(_constraint_marks(typing, attrs))


def _option_marks(node: _Node) -> str:
    """选项：默认选中，以及和显示文案不一致的提交值（表单真正提交的是它）。"""
    marks: list[str] = []
    if _flag(node.attrs, "selected"):
        marks.append("［默认选中］")
    value = node.attrs.get("value", "").strip()
    if value and value != _node_text(node):
        marks.append(f"［提交值：{value}］")
    return "".join(marks)


def _state_marks(node: _Node) -> str:
    """元素级状态：tab 当前项、展开/收起、工具类里的激活态、非控件的禁用。

    并列的 tab 与状态过去会被读成「同时成立」；标出当前态之后，至少知道哪一块是
    眼前这一屏，材料仍不据此推断状态机。
    """
    attrs = node.attrs
    marks: list[str] = []
    role = attrs.get("role", "").lower()
    selected = attrs.get("aria-selected", "").lower()
    if role == "tab":
        marks.append("［标签页：当前］" if selected == "true" else "［标签页：未选中］")
    elif selected == "true":
        marks.append("［当前选中］")
    else:
        tokens = f"{attrs.get('class', '')} {attrs.get('id', '')}".split()
        if any(_ACTIVE_CLASS_RE.search(token) for token in tokens):
            marks.append("［当前选中］")
    expanded = attrs.get("aria-expanded", "").lower()
    if expanded == "true":
        marks.append("［已展开］")
    elif expanded == "false":
        marks.append("［已收起］")
    if node.tag not in _ATTR_ELEMS and _flag(attrs, "disabled"):
        marks.append("［禁用］")
    return "".join(marks)


def _is_hidden(node: _Node) -> bool:
    """不在当前可见状态的区块：hidden 属性、aria-hidden、内联样式与工具类三种口径。"""
    attrs = node.attrs
    if _flag(attrs, "hidden") or attrs.get("aria-hidden", "").lower() == "true":
        return True
    if _STYLE_HIDDEN_RE.search(attrs.get("style", "")):
        return True
    tokens = f"{attrs.get('class', '')} {attrs.get('id', '')}".split()
    return any(_HIDDEN_CLASS_RE.search(token) for token in tokens)


class _Node:
    """轻量节点：只留标签、属性和子节点，够还原「谁属于谁」就行。"""

    __slots__ = ("tag", "attrs", "children", "_text")

    def __init__(self, tag: str, attrs: dict[str, str] | None = None) -> None:
        self.tag = tag
        self.attrs = attrs or {}
        self.children: list[_Node | str] = []
        self._text: str | None = None


def _node_text(node: _Node) -> str:
    """子树可见文本（含属性标记），带缓存：标题取文、弹窗取名、重复指纹三处共用。"""
    if node._text is None:
        parts: list[str] = []
        if node.tag in _ATTR_ELEMS:
            parts.append(_attr_marks(node.tag, node.attrs))
        for child in node.children:
            parts.append(child if isinstance(child, str) else _node_text(child))
        node._text = _INLINE_WS_RE.sub(" ", "".join(parts)).strip()
    return node._text


def _first_heading(node: _Node) -> str:
    """弹窗标题常掘在几层 div 里：深度优先找第一个非空标题。"""
    for child in node.children:
        if not isinstance(child, _Node):
            continue
        if child.tag in _HEADING_ELEMS:
            title = _node_text(child)
            if title:
                return title
        found = _first_heading(child)
        if found:
            return found
    return ""


class _TreeBuilder(HTMLParser):
    """把 HTML 解析成轻量树：注释与 script/style 整段丢掉，其余保留层级。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root")
        self._stack: list[_Node] = [self.root]
        self._raw = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._raw += 1
            return
        if self._raw:
            return
        node = _Node(tag, {name.lower(): (value or "") for name, value in attrs})
        self._stack[-1].children.append(node)
        if tag not in _VOID_ELEMS:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        if self._raw:
            return
        self.handle_starttag(tag, attrs)
        if tag not in _VOID_ELEMS and self._stack[-1].tag == tag:
            self._stack.pop()

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._raw = max(0, self._raw - 1)
            return
        if self._raw:
            return
        # 容错回退：原型里标签常不闭合，弹到同名祖先为止，别把后续内容误当子节点。
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data):
        if not self._raw:
            self._stack[-1].children.append(data)


def _is_dialog(node: _Node) -> bool:
    """弹窗/弹层判定：role 与 aria-modal 是硬信号，class/id 带 modal 一类是软信号。"""
    if node.attrs.get("role", "").lower() in {"dialog", "alertdialog"}:
        return True
    if node.attrs.get("aria-modal", "").lower() == "true":
        return True
    hint = f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}"
    return any(_DIALOG_HINT_RE.search(token) for token in hint.split())


def _dialog_name(node: _Node) -> str:
    """弹窗叫什么：优先内部标题，其次 aria-label/data-title，最后才看 class/id。"""
    title = _first_heading(node)
    if title:
        return title
    for key in ("aria-label", "data-title", "title"):
        value = node.attrs.get(key, "").strip()
        if value:
            return value
    # class 常是一整串工具类（fixed inset-0 … hidden），只挑带关键词的那一个词。
    for token in f"{node.attrs.get('class', '')} {node.attrs.get('id', '')}".split():
        if _DIALOG_HINT_RE.search(token):
            return token
    return "未命名"


class _Renderer:
    """把树铺成文本行：块级独占一行、行内拼接、标题带级别、弹窗加开闭标记。"""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._buffer: list[str] = []
        self._seen: set[str] = set()
        # 账本计数：剪枝与标记各发生了几次，供 Coverage 汇总。
        self.deduped = 0
        self.hidden = 0

    def flush(self) -> None:
        text = _INLINE_WS_RE.sub(" ", "".join(self._buffer)).strip()
        self._buffer.clear()
        text = _CELL_TAIL_RE.sub("", text)
        if text:
            self.lines.append(text)

    def write(self, text: str) -> None:
        self._buffer.append(text)

    def render(
        self, node: _Node, ancestors: frozenset[str] = frozenset(), hidden: bool = False,
    ) -> None:
        tag = node.tag
        if tag in ("script", "style", "head", "title", "meta", "link", "noscript"):
            return
        fingerprint = _node_text(node) if tag in _DEDUP_ELEMS else ""
        # 父子同文本不算重复（两个面板才是），所以祖先链上的指纹先排除。
        if fingerprint and len(fingerprint) >= _DEDUP_MIN_CHARS:
            if fingerprint in ancestors:
                fingerprint = ""
            elif fingerprint in self._seen:
                self.deduped += 1
                self.flush()
                excerpt = fingerprint[:_DEDUP_NOTE_CHARS]
                self.lines.append(f"［重复内容已省略：与前面的「{excerpt}…」一致］")
                return
            else:
                self._seen.add(fingerprint)
        if tag == "br":
            self.flush()
            return
        if tag in _HEADING_ELEMS:
            self.flush()
            title = _node_text(node)
            if title:
                # 标题级别保住层级差，最深停在 6 级（markdown 上限）。
                depth = min(_HEADING_DEPTH + int(tag[1]) - 1, 6)
                self.lines.append(f"{'#' * depth} {title}")
            return
        block = tag in _BLOCK_ELEMS
        if block:
            self.flush()
        inner = (ancestors | {fingerprint}) if fingerprint else ancestors
        # 隐藏内容不删也不并进正文：标出来，模型才知道这一屏不是当前显示的那一屏。
        hidden_here = (
            not hidden and tag not in _VOID_ELEMS
            and _is_hidden(node) and bool(_node_text(node))
        )
        if hidden_here:
            self.hidden += 1
            self.flush()
            self.lines.append("［隐藏内容：以下不在当前可见状态］")
        down = hidden or (tag not in _VOID_ELEMS and _is_hidden(node))
        if _is_dialog(node):
            self.flush()
            self.lines.append(f"［弹窗：{_dialog_name(node)}］")
            self._render_children(node, inner, down)
            self.flush()
            self.lines.append("［/弹窗］")
        else:
            state = _state_marks(node)
            if state:
                self.write(state)
            if tag in _ATTR_ELEMS:
                marks = _attr_marks(tag, node.attrs)
                if marks:
                    self.write(marks)
            if tag == "option":
                self.write(_option_marks(node))
            if tag in ("td", "th"):
                self._render_children(node, inner, down)
                self.write(" | ")
            else:
                self._render_children(node, inner, down)
            if block:
                self.flush()
        if hidden_here:
            self.flush()
            self.lines.append("［/隐藏内容］")

    def _render_children(
        self, node: _Node, ancestors: frozenset[str], hidden: bool = False,
    ) -> None:
        for child in node.children:
            if isinstance(child, str):
                self.write(child)
            else:
                self.render(child, ancestors, hidden)


def _render(raw: str) -> tuple[str, _Renderer]:
    """铺模板：返回可见文本全文与渲染器（渲染器带着剪枝计数的账本）。"""
    builder = _TreeBuilder()
    try:
        builder.feed(raw or "")
        builder.close()
    except Exception:
        # 脏 HTML 不该把澄清链路带崩：已解析到的部分照常输出。
        pass
    renderer = _Renderer()
    renderer.render(builder.root)
    renderer.flush()
    lines = [line for line in renderer.lines if line and not _JUNK_LINE_RE.match(line)]
    deduped: list[str] = []
    for line in lines:
        if deduped and deduped[-1] == line:
            continue
        deduped.append(line)
    return _MULTILINE_RE.sub("\n", "\n".join(deduped)).strip(), renderer


def html_to_text(raw: str) -> str:
    """把 HTML 还原成带层级的可见文本：标题带级别、弹窗有开闭标记、重复面板只留一份。

    只用标准库 `html.parser` 建一棵轻量树，不做 DOM 查询也不引第三方解析库：
    要的是「谁属于谁」这层关系，不是完整的 DOM 能力。不截断——剪掉了什么由 `Coverage` 交代。
    """
    return _render(raw)[0]


def _looks_like_english_copy(text: str) -> bool:
    """英文文案的粗判据：多词、字母开头、不含代码片段。"""
    return " " in text and bool(_EN_LABEL_RE.match(text)) and not _CODE_HINT_RE.search(text)


def _script_scan(raw: str) -> tuple[list[str], int, int]:
    """脚本里带中文的引号串：JS 渲染原型的业务文案（提示语、选项、字段名）都在这里。

    只认中文是一条便宜的精度规则——变量名、选择器、URL、色值都不含中文，代码自动出局；
    剩下的再按「是不是代码片段」剔一遍，模板串里的标签剥掉只留文字。
    返回（文案, 判为代码的条数, 无中文的条数）：后两个数字是账本，说明这次剪枝舍弃了什么
    ——英文文案也落在「无中文」里，它确实是这套规则的盲区，不该悄悄消失。
    """
    seen: set[str] = set()
    picked: list[str] = []
    code = 0
    other = 0
    for body in _SCRIPT_BODY_RE.findall(raw or ""):
        for match in _QUOTED_RE.finditer(body):
            value = next((group for group in match.groups() if group is not None), "")
            text = value.strip()
            if len(text) < 2:
                continue
            if not _CJK_RE.search(text):
                if _looks_like_english_copy(text):
                    other += 1
                continue
            if _CODE_HINT_RE.search(text):
                code += 1
                continue
            if "<" in text:
                text = _TAG_RE.sub(" ", text)
            text = _INLINE_WS_RE.sub(" ", text).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            picked.append(text)
    return picked, code, other


def script_copy(raw: str, visible: str = "") -> ScriptCopy:
    """JS 渲染页的兜底：把脚本里的业务文案捞出来，并标明它不在 DOM 里。

    已经出现在可见文本里的不再捞一遍——同一句话出现两次只会让材料显得更可信，
    而不是更清楚。
    """
    strings, code, other = _script_scan(raw)
    lines: list[str] = []
    for text in strings:
        if text in visible:
            continue
        lines.append(f"- {text}")
    if not lines:
        return ScriptCopy(code=code, non_cjk=other)
    body = "\n".join(lines)
    return ScriptCopy(text=f"{_SCRIPT_MARK}\n{body}\n［/脚本内文案］",
                      kept=len(lines), code=code, non_cjk=other)


def _script_is_source(visible: str, raw: str) -> bool:
    """页面是不是 JS 渲染的壳：DOM 里可见文本太少，或占原文件比例低到不合理。"""
    if not raw.strip():
        return False
    if len(visible) < _SPARSE_MIN_CHARS:
        return True
    return len(visible) / len(raw) < _SPARSE_RATIO


def analyze_page(raw: str) -> tuple[str, Coverage]:
    """一页原型 → （进材料的正文, 读取账本）。"""
    visible, renderer = _render(raw)
    coverage = Coverage(
        raw=len(raw),
        visible=len(visible),
        style=sum(len(block) for block in _STYLE_BODY_RE.findall(raw or "")),
        script=sum(len(block) for block in _SCRIPT_BODY_RE.findall(raw or "")),
        deduped=renderer.deduped,
        hidden=renderer.hidden,
    )
    if not _script_is_source(visible, raw):
        return visible, coverage
    copy = script_copy(raw, visible)
    coverage = replace(
        coverage, code_strings=copy.code,
        non_cjk_strings=copy.non_cjk,
        copy_kept=copy.kept,
    )
    if not copy.text:
        return visible, coverage
    return (f"{visible}\n\n{copy.text}" if visible else copy.text), coverage


def prototype_body(raw: str) -> str:
    """原型页正文：可见文本打底，JS 渲染页再补一段脚本里的业务文案。

    静态页只出可见文本（省预算、少噪音）；空壳页补脚本文案，免得整页原型被读成「没有内容」。
    """
    return analyze_page(raw)[0]


def html_title(raw: str, fallback: str = "") -> str:
    for pattern in (_TITLE_RE, _H1_RE):
        match = pattern.search(raw or "")
        if match is None:
            continue
        title = _WS_RE.sub(" ", _html.unescape(_TAG_RE.sub(" ", match.group(1)))).strip()
        if title:
            return title
    return fallback


def read_html(path: Path) -> str:
    for encoding in ("utf-8", "gbk"):
        try:
            return path.read_text(encoding=encoding)
        except (OSError, UnicodeDecodeError):
            continue
    return ""


