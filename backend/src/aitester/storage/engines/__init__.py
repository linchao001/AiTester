"""存储引擎包：每个引擎一个自包含单元，实现 storage.ports 的端口。

接入新引擎 = 在本包下新增模块/子包 + ``register_engine(scheme, factory)`` 注册，
服务层与 main.py 零改动（注册表与 bundle 定义见 __init__，Task 3 引入）。
"""