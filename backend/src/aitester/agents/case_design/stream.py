"""用例设计智能体的编排层：把内核的 react 拓扑与折流绑成这个智能体的 `Orchestration`。

react 拓扑的分片翻译、跑图与折返都在内核（`aitester.kernel.react_stream`）——它们认的是
拓扑形状，不是某个智能体。本文件只做绑定，`CASE_DESIGN_ORCHESTRATION` 由包根造出。
"""

from __future__ import annotations

from aitester.kernel import (
    GraphBuilder,
    Orchestration,
    ReactTranslator,
    bind,
)

__all__ = ["react_orchestration"]


def react_orchestration(build: GraphBuilder, subgraphs: bool = False) -> Orchestration:
    """把一个 react 拓扑绑成该智能体的编排层：构建器与事件流成对返回。

    形参与 create_agent 那条流对齐（`usage` 也接住），services 才能不分叉地调同一个入口；
    react 流本身不做计量——用量已由 MeteredProvider 在 provider 侧记账，这里不重复记。
    `subgraphs` 由登记表规模决定：只有一条子图时宿主不参与，事件形状与单图完全一致。
    """
    return bind(
        build,
        stream_mode=["custom", "updates"],
        make_translator=lambda **_: ReactTranslator(),
        subgraphs=subgraphs,
    )
