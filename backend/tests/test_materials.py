"""需求材料读取：HTML 原型结构还原、属性补漏、图片化原型兜底。

解析器用标准库 html.parser 建轻量树，测试钉的是「什么信息必须留下」：

- 标题层级、弹窗归属、重复面板只留一份——否则多个状态会被读成「同时成立」；
- 占位提示 / 按钮文案 / 默认值 / 图片说明不能被删标签顺手吃掉；
- 字段约束与选中/隐藏状态要标在材料里，不能只留在属性上；
- 剪枝与标记都要可对账：原文多少字、丢在哪一类、标了什么，材料里要写清楚；
- 不截断：长页、多页、多文案都完整进材料，剪枝只按「是不是代码 / 是不是重复」判；
- 没有可见文本的页面要说明是图片原型，并把图交给 OCR。

识别本身（RapidOCR）不在这里钉——它依赖本机装了什么，统一替身掉。
"""

from __future__ import annotations

from pathlib import Path

from aitester.adapters.tools.html_tools import extract as html_module
from aitester.adapters.tools.html_tools.extract import html_to_text
from aitester.adapters.tools.ocr_tools.engine import OcrEngineMissing
from aitester.agents.case_design.subgraphs import clarify_materials as materials_module
from aitester.agents.case_design.subgraphs.clarify_materials import collect_prototypes


def _page(folder: Path, name: str, html: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(html, encoding="utf-8")
    return path


def _image(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"\x89PNG\r\n\x1a\n")
    return path


# ---------- 属性补漏 ----------


def test_attribute_hints_survive_tag_stripping() -> None:
    raw = (
        "<form><label>项目名称 *</label>"
        '<input type="text" placeholder="请输入项目名称" value="订单系统">'
        '<input type="submit" value="保存">'
        '<img src="shot.png" alt="列表页截图">'
        "</form>"
    )

    text = html_to_text(raw)

    assert "［提示：请输入项目名称］" in text
    assert "［默认值：订单系统］" in text
    assert "［按钮：保存］" in text
    assert "［图片说明：列表页截图］" in text
    # text / submit 是默认语义，不额外打类型标；文本输入框的 value 依旧是默认值。
    assert "［类型：text］" not in text
    assert "［类型：submit］" not in text


def test_field_constraints_survive_tag_stripping() -> None:
    raw = (
        '<input type="tel" placeholder="手机号" required maxlength="11">'
        '<input value="不可改" disabled>'
        '<input value="只读值" readonly>'
        '<input type="checkbox" checked>'
        '<input type="number" min="1" max="99" step="1">'
        '<input pattern="^\\d{11}$">'
    )

    text = html_to_text(raw)

    assert "［类型：tel］" in text
    assert "［必填］" in text
    assert "［最多 11 字］" in text
    assert "［禁用］" in text
    assert "［只读］" in text
    assert "［已勾选］" in text
    assert "［最小值 1］" in text
    assert "［最大值 99］" in text
    assert "［校验规则：^\\d{11}$］" in text


def test_select_option_state_and_submit_value() -> None:
    raw = (
        '<select multiple><option value="启用" selected>启用</option>'
        '<option value="off">停用</option></select>'
    )

    text = html_to_text(raw)

    assert "［可多选］" in text
    assert "［默认选中］" in text
    # 提交值只在和显示文案不一致时才标：一样的值重复一遍只是噪音。
    assert "［提交值：off］" in text
    assert "［提交值：启用］" not in text


def test_tab_and_active_state_are_marked() -> None:
    text = html_to_text(
        '<div role="tab" aria-selected="true">基本</div>'
        '<div role="tab" aria-selected="false">高级</div>'
        '<div class="nav-item active">当前项</div>'
        '<button aria-expanded="true">收起</button>'
    )

    assert "［标签页：当前］" in text
    assert "［标签页：未选中］" in text
    assert "［当前选中］" in text
    assert "［已展开］" in text


def test_hidden_block_is_marked_not_dropped() -> None:
    text = html_to_text(
        '<div style="display:none"><p>审核中状态</p></div><p>列表页</p>'
    )

    # 内容仍然保留（它也是界面的一部分），只是明确标注不在当前可见状态。
    assert "［隐藏内容：以下不在当前可见状态］" in text
    assert "审核中状态" in text
    assert "［/隐藏内容］" in text


def test_nested_hidden_block_is_marked_once() -> None:
    text = html_to_text('<div hidden><div hidden><p>甲</p></div></div>')

    assert text.count("［隐藏内容") == 1


def test_visible_block_is_not_marked_hidden() -> None:
    text = html_to_text('<div class="panel"><p>正文</p></div>')

    assert "［隐藏内容" not in text


def test_hidden_and_password_values_are_dropped() -> None:
    text = html_to_text(
        '<input type="hidden" value="csrf-token">'
        '<input type="password" value="s3cret">'
    )

    assert "csrf-token" not in text
    assert "s3cret" not in text


def test_table_rows_stay_one_line() -> None:
    text = html_to_text(
        "<table><tr><th>名称</th><th>状态</th></tr>"
        "<tr><td>甲</td><td>启用</td></tr></table>"
    )

    assert "名称 | 状态" in text
    assert "甲 | 启用" in text


# ---------- 结构还原：标题层级、弹窗归属、重复面板 ----------


def test_heading_levels_are_kept() -> None:
    text = html_to_text("<h1>项目管理</h1><h2>列表</h2><h3>字段</h3>")

    assert "#### 项目管理" in text
    assert "##### 列表" in text
    assert "###### 字段" in text


def test_inline_text_stays_on_one_line() -> None:
    text = html_to_text("<p>甲<span>乙</span>丙</p>")

    assert "甲乙丙" in text


def test_dialog_content_is_wrapped_and_named() -> None:
    raw = (
        "<p>列表页</p><div class=\"modal\">"
        "<div class=\"modal-head\"><h2>新建项目</h2></div>"
        '<input placeholder="例如：订单系统"></div>'
        "<p>页脚</p>"
    )

    text = html_to_text(raw)

    assert "［弹窗：新建项目］" in text
    assert "［/弹窗］" in text
    # 标记包住的才是弹窗内容：前后页面的文字不能被卷进去，弹窗里的也不能漏。
    start = text.index("［弹窗：新建项目］")
    end = text.index("［/弹窗］")
    assert start < text.index("例如：订单系统") < end
    assert text.index("列表页") < start
    assert text.index("页脚") > end


def test_dialog_keyword_inside_a_word_is_not_a_dialog() -> None:
    # projModalTitle / modal-body 是弹窗内部的标题与主体，不能各自再算一个弹窗。
    text = html_to_text(
        '<div class="projModalTitle">标题</div><div class="modal-body">正文</div>'
    )

    assert "［弹窗" not in text


def test_role_dialog_is_enough() -> None:
    text = html_to_text('<div role="dialog" aria-label="删除确认">确定删除？</div>')

    assert "［弹窗：删除确认］" in text


def test_repeated_panels_are_deduplicated() -> None:
    body = "会议纪要正文" * 10
    raw = (
        '<div class="panel"><h3>左侧</h3><div class="body">' + body + "</div></div>"
        '<div class="panel"><h3>右侧</h3><div class="body">' + body + "</div></div>"
    )

    text = html_to_text(raw)

    assert "［重复内容已省略" in text
    # 整段正文只剩一份：提示里那 24 字摘录是索引，不算第二份内容。
    assert text.count(body) == 1


def test_wrapper_with_same_text_is_not_skipped() -> None:
    body = "同一段正文" * 10

    text = html_to_text(f'<div class="wrap"><div class="inner">{body}</div></div>')

    assert "［重复内容已省略" not in text
    assert body in text


def test_short_repeats_are_kept() -> None:
    text = html_to_text('<div class="cell">确定</div><div class="cell">取消</div>')

    assert "［重复内容已省略" not in text
    assert "确定" in text and "取消" in text


def test_script_and_style_are_dropped() -> None:
    text = html_to_text(
        "<style>.modal{color:red}</style><script>var modal = 1;</script><p>正文</p>"
    )

    assert "color:red" not in text
    assert "var modal" not in text
    assert "正文" in text


# ---------- 不截断 ----------


def test_long_page_is_not_clipped() -> None:
    raw = "".join(f"<p>第{index}段</p>" for index in range(200))

    text = html_to_text(raw)

    assert "第0段" in text and "第199段" in text
    assert "截断" not in text


def test_all_prototypes_are_expanded(tmp_path: Path) -> None:
    """原型页面不限量也不限字：一页都不该因为预算被丢掉。"""
    pages = [
        _page(tmp_path, f"{name}.html", "<p>" + "内容" * 30 + "</p>")
        for name in ("a", "b", "c", "d", "e")
    ]

    block = materials_module._prototype_block(pages)

    for page in pages:
        assert f"### {page.name}" in block
    assert "未展开" not in block


# ---------- 图片化原型兜底 ----------


def test_image_prototype_falls_back_to_ocr(monkeypatch, tmp_path: Path) -> None:
    _image(tmp_path, "shot.png")
    page = _page(tmp_path, "page.html", '<img src="shot.png">')
    calls: list[str] = []

    def _lines(path: Path) -> list[str]:
        calls.append(path.name)
        return ["登录页", "用户名 / 密码", "确定"]

    monkeypatch.setattr(materials_module, "ocr_lines", _lines)

    block = materials_module._prototype_block([page])

    assert "疑似图片原型" in block
    assert "登录页" in block and "确定" in block
    assert calls == ["shot.png"]


def test_image_prototype_without_engine_says_so(monkeypatch, tmp_path: Path) -> None:
    _image(tmp_path, "shot.png")
    page = _page(tmp_path, "page.html", '<img src="shot.png">')

    def _boom(_path: Path) -> list[str]:
        raise OcrEngineMissing()

    monkeypatch.setattr(materials_module, "ocr_lines", _boom)

    block = materials_module._prototype_block([page])

    assert "RapidOCR" in block
    assert "shot.png" in block


def test_image_prototype_without_images_says_so(tmp_path: Path) -> None:
    page = _page(tmp_path, "page.html", "<html><body></body></html>")

    block = materials_module._prototype_block([page])

    assert "未找到可识别的配图" in block


# ---------- JS 渲染页：脚本文案兜底 ----------


def test_js_rendered_page_mines_script_copy() -> None:
    script = (
        'const tip = "请输入正确的手机号";'
        'const err = "手机号已注册";'
        'const sel = "projModalTitle";'
        'const url = "https://example.com/a";'
        "const bg = '#fff';"
        'const obj = "}, {id:\'a2\', name:\'测试执行智能体\'}";'
        'const tpl = "已产出 ${CASE_TABLE} 条用例";'
    )
    raw = (
        "<html><head><title>登录</title></head><body><div id=\"app\"></div>"
        f"<script>{script}</script></body></html>"
    )

    text = html_module.prototype_body(raw)

    assert "［脚本内文案：本页由 JS 渲染" in text
    assert "请输入正确的手机号" in text
    assert "手机号已注册" in text
    # 变量名、URL、色值都不含中文，只认中文这条规则把它们挡在外面。
    assert "projModalTitle" not in text
    assert "example.com" not in text
    assert "#fff" not in text
    # 对象字面量与模板插值带花括号 / 半角冒号 / ${}：那是代码形状，不是文案。
    assert "id:" not in text
    assert "CASE_TABLE" not in text


def test_text_rich_page_skips_script_copy() -> None:
    raw = (
        "<p>" + "正文内容" * 200 + "</p>"
        '<script>var tip = "这条不该进来";</script>'
    )

    text = html_module.prototype_body(raw)

    assert "脚本内文案" not in text
    assert "这条不该进来" not in text


def test_script_copy_skips_text_already_visible() -> None:
    raw = '<p>提交成功</p><script>var a = "提交成功";</script>'

    text = html_module.prototype_body(raw)

    assert "［脚本内文案" not in text


def test_script_copy_keeps_every_string() -> None:
    """脚本文案不按字数截：短页面里几十条提示全都要进来。"""
    items = "".join(f'var a{index} = "这是第{index}条提示文案";' for index in range(80))
    raw = f'<div id="app"></div><script>{items}</script>'

    text = html_module.prototype_body(raw)

    for index in range(80):
        assert f"这是第{index}条提示文案" in text
    assert "未展开" not in text


def test_prototype_block_names_source_path(tmp_path: Path) -> None:
    page = _page(tmp_path, "详情页.html", "<p>" + "详情正文" * 60 + "</p>")

    block = materials_module._prototype_block([page])

    assert f"来源：`{page}`" in block


# ---------- 剪枝账本 ----------


def test_coverage_reports_each_pruning_reason(tmp_path: Path) -> None:
    body = "会议纪要正文" * 10
    style = ".a{color:red}"
    raw = (
        f"<style>{style}</style>"
        f'<div class="panel">{body}</div><div class="panel">{body}</div>'
        "<div hidden><p>审核中</p></div>"
        '<script>var ok = "提交成功"; var bad = "desc:用户名称"; var en = "Save changes";</script>'
    )
    page = _page(tmp_path, "详情页.html", raw)

    block = materials_module._prototype_block([page])

    assert f"> 覆盖：原文 {len(raw)} 字" in block
    assert f"样式 {len(style)} 字" in block
    assert "脚本里 1 条引号串判为代码舍弃" in block
    assert "另有 1 条非中文引号串未取（可能是英文文案）" in block
    assert "脚本文案用 1 条" in block
    assert "重复面板省略 1 处" in block
    assert "隐藏区块 1 个（已标注保留）" in block


def test_coverage_of_plain_page_has_no_script_copy(tmp_path: Path) -> None:
    raw = "<p>" + "正文内容" * 200 + "</p>"
    page = _page(tmp_path, "列表页.html", raw)

    block = materials_module._prototype_block([page])

    assert f"原文 {len(raw)} 字" in block
    assert "脚本" not in block.split("> 覆盖：")[1].split("\n")[0]


# ---------- 收集 ----------


def test_prototypes_found_in_material_folder(tmp_path: Path) -> None:
    page = _page(tmp_path / "图片和附件", "详情页.html", "<p>详情</p>")

    pages = collect_prototypes(tmp_path, "")

    assert [item.name for item in pages] == [page.name]
