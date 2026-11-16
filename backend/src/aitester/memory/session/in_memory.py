class InMemoryMemoryStore:
    def __init__(self) -> None:
        self._messages: dict[str, list[dict[str, str]]] = {}

    def save(self, session_id: str, role: str, content: str,
             steps: list[dict] | None = None, stopped: bool = False,
             run_id: str = "") -> None:
        # 骨架实现不建模过程块、停止标注与 run 归属：三者都是真实链路的持久化产物，
        # 进程内记忆只保 role/content
        self._messages.setdefault(session_id, []).append({"role": role, "content": content})

    def recall(self, session_id: str) -> list[dict[str, str]]:
        return list(self._messages.get(session_id, []))
