"""子图实现：本目录只放各条子图的构建代码。

一条子图一个模块（`converse.py` / `clarify.py`），对外只暴露 `build_<name>_graph()`、
子图名常量与它自己的规程；
子图在登记表里的名字、调度顺序与描述仍由上一层 `graph.py` / `supervisor.py` 决定，
本目录不感知宿主拓扑。
"""
