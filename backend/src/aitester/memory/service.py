"""Hy Memory 的唯一封装点：进程内单例 client + 召回/写入的降级口径。

三条硬约束（都来自 hy-memory 2.0.4 的实测行为，改动前先读这些注释）：

1. **落点必须由这里钉死。** 库的全部本地存储都由 ``MEMORY_DATA_DIR`` 派生，缺省
   ``~/.hy_memory``；但各子配置在 ``MemoryConfig()`` 构造时就已读 env，所以必须
   *先* 设 env、*再* 建 config，并用 ``from_dict`` 逐项再钉一遍，双保险。
2. **构造是重活且会硬失败。** 构造即预热 writer/reader，ultra 下 Kuzu 不可用直接抛，
   本地精排模型缺失也抛。所以绝不在请求路径里造 client：只在 ``warm()``（后台线程）
   或 ``reload()``（显式重建）里造，失败只把状态置 ``failed``。
3. **记忆坏了不能打断回答。** ``recall()`` 与 ``remember()`` 一律吞异常：与
   ``ChatService._task_try`` 同一口径——旁路设施失败只降级，不影响主链路。
"""

from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from aitester.config import Settings
from aitester.memory.paths import memory_data_dir, memory_db_paths, memory_root
from aitester.services.memory_config import MemoryConfigService
from aitester.services.model_config import ModelConfigService

logger = logging.getLogger(__name__)

# 本机单用户：hy-memory 要求 user_ids 非空，这里给一个固定的一级隔离键。
USER_ID = "local"

# 召回块标题：模型据此判断这是参考信息而非当前事实。
RECALL_HEADER = (
    "## 相关记忆（来自本机记忆库，仅作参考；与当前项目事实冲突时以当前事实为准）"
)

# 单条记忆在块里的截断长度：防止一条长记忆把 system prompt 撑爆。
_ENTRY_MAX_CHARS = 400


def _trim(text: str, limit: int = _ENTRY_MAX_CHARS) -> str:
    value = " ".join((text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def format_recall_block(memories: list[dict[str, Any]]) -> str:
    """把 Hy Memory 的命中项拼成注入用的文本块（空输入 → 空串）。"""
    rows: list[str] = []
    seen: set[str] = set()
    for mem in memories:
        content = _trim(str(mem.get("content") or ""))
        if not content or content in seen:
            continue
        seen.add(content)
        layer = str(mem.get("layer") or "").strip()
        score = mem.get("score")
        tag = f"{layer} {score:.2f}".strip() if isinstance(score, (int, float)) else layer
        rows.append(f"- [{tag}] {content}" if tag else f"- {content}")
    if not rows:
        return ""
    return RECALL_HEADER + "\n" + "\n".join(rows)


class MemoryService:
    """记忆层门面：懒建 client、后台写、召回文本拼装。"""

    def __init__(
        self,
        config: MemoryConfigService,
        settings: Settings,
        model_config: ModelConfigService,
        *,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config
        self._settings = settings
        self._model_config = model_config
        # 测试缝：注入假 client 就不必真的建 Hy Memory（构造代价高且要真 Key）
        self._client_factory = client_factory or self._build_client
        self._client: Any | None = None
        self._state = "disabled" if not config.enabled else "idle"
        self._error = ""
        self._lock = threading.Lock()
        # 代号：close()/reload() 递增，在途的预热线程发现代号变了就自行销毁，
        # 否则「启动中再点一次重建」会留下一个没人持有的 client（两套事件循环线程）
        self._generation = 0
        # 写入串行单线程：ultra 的 LLM 抽取很慢，绝不占 SSE 泵线程
        self._writer = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="memory-write"
        )

    # ── 生命周期 ────────────────────────────────────────────────────

    def _build_client(self) -> Any:
        """按当前配置构造 Hy Memory client：先钉 env，再钉 config，最后造。"""
        from hy_memory import HyMemoryClient
        from hy_memory.config import MemoryConfig as HyConfig

        root = memory_root()
        data = memory_data_dir()
        data.mkdir(parents=True, exist_ok=True)
        # 子配置在 MemoryConfig() 构造时就读 env，所以 env 必须先落定
        os.environ["MEMORY_DATA_DIR"] = str(root)

        paths = memory_db_paths()
        embedding = self._config.embedding_settings()
        llm = self._config.llm_credentials()
        os.environ["MEMORY_EMBEDDING_DIMS"] = str(embedding["dimensions"])

        hy_config = HyConfig.from_dict(
            {
                # 维度必须与 embedder 一致：collection 名由 vector_store.embedding_dims
                # 派生（agent_memories_<dims>），不一致会写进名字对不上实际向量的集合
                "vector_store": {
                    "persist_directory": paths["vector_db"],
                    "embedding_dims": embedding["dimensions"],
                },
                "graph_store": {
                    "db_path": paths["kuzu_db"],
                    "embedding_dims": embedding["dimensions"],
                },
                "cache": {"db_path": paths["cache"]},
                "history": {"db_path": paths["history"]},
                "coding": {"db_path": paths["coding_memory"]},
                "llm": {
                    "api_key": llm["api_key"],
                    "base_url": llm["base_url"],
                    "model": llm["model"],
                    "agent_max_tokens": llm["max_tokens"],
                },
                "embedder": {
                    "api_key": embedding["api_key"],
                    "base_url": embedding["base_url"],
                    "model": embedding["model"],
                    "embedding_dims": embedding["dimensions"],
                },
                # 只是解锁 finalize_session，不会让写入自动产出 L3：会话摘要仍由
                # 上层显式调用 MemoryService.finalize_session() 才生成。
                "recall": {"session_episode_enabled": True},
            }
        )
        return HyMemoryClient(config=hy_config, mode=self._config.mode)

    def warm(self) -> None:
        """后台预热：失败只记状态与日志，绝不向上抛（否则一个配置错误拦下整个后端）。"""
        if not self._config.enabled:
            with self._lock:
                self._state = "disabled"
            return
        with self._lock:
            if self._client is not None:
                return
            self._state = "starting"
            generation = self._generation

        def _boot() -> None:
            try:
                client = self._client_factory()
            except Exception as exc:
                logger.warning("记忆层启动失败（记忆功能停用，对话不受影响）", exc_info=True)
                with self._lock:
                    if generation != self._generation:
                        return
                    self._client = None
                    self._error = f"{type(exc).__name__}: {exc}"
                    self._state = "failed"
                return
            with self._lock:
                stale = generation != self._generation
                if not stale:
                    self._client = client
                    self._error = ""
                    self._state = "ready"
            if stale:
                # 构造期间被 close()/reload() 作废：这个 client 没人持有，必须自己关掉
                try:
                    client.close()
                except Exception:
                    logger.warning("作废的记忆 client 关闭失败", exc_info=True)

        threading.Thread(target=_boot, name="memory-warm", daemon=True).start()

    def reload(self) -> dict[str, Any]:
        """配置变更后重建：先关旧 client（它自持两个事件循环线程），再后台预热。"""
        self.close()
        with self._lock:
            self._state = "disabled" if not self._config.enabled else "idle"
            self._error = ""
        self.warm()
        return self.status()

    def close(self) -> None:
        with self._lock:
            client, self._client = self._client, None
            self._generation += 1      # 让在途预热线程作废
        if client is None:
            return
        try:
            client.close()
        except Exception:
            logger.warning("记忆层关闭失败", exc_info=True)

    def shutdown(self) -> None:
        """进程退出：等在途写入落完再关 client，避免半截记忆。"""
        self._writer.shutdown(wait=True)
        self.close()

    def status(self) -> dict[str, Any]:
        with self._lock:
            state, error = self._state, self._error
        return {
            "state": state,
            "error": error,
            "mode": self._config.mode,
            "enabled": self._config.enabled,
            "root": str(memory_root()),
        }

    # ── 读 ──────────────────────────────────────────────────────────

    def recall(
        self,
        query: str,
        *,
        agent_id: str,
        project_id: str = "",
        limit: int | None = None,
    ) -> str:
        """召回并拼装成可注入的文本块；任何异常或未就绪一律返回空串。"""
        client = self._client
        if client is None or not (query or "").strip():
            return ""
        count = limit or self._config.recall_limit
        try:
            resp = client.search(
                query=query,
                user_ids=[USER_ID],
                agent_ids=[agent_id] if agent_id else [],
                session_ids=[],
                limit=count,
                min_score=self._config.recall_min_score,
                # default 模式的单 query 是纯向量检索，零额外 LLM 调用
                search_mode="default",
                # 项目维度只作软标签：chat 链路忽略它，coding 链路按它过滤
                workspace_id=project_id or None,
            )
        except Exception:
            logger.warning("记忆召回失败（本轮按无记忆处理）", exc_info=True)
            return ""

        return format_recall_block(_collect_memories(resp, count))

    # ── 写 ──────────────────────────────────────────────────────────

    def remember(
        self,
        *,
        user_text: str,
        reply: str,
        agent_id: str,
        project_id: str = "",
        session_id: str = "",
    ) -> None:
        """把一轮问答提交给后台抽取；调用方立即返回（不阻塞 SSE 泵线程）。"""
        if self._client is None or not self._config.write_enabled:
            return
        if not (user_text or "").strip() or not (reply or "").strip():
            return
        messages = [
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": reply},
        ]
        try:
            self._writer.submit(
                self._add, messages, agent_id, project_id, session_id
            )
        except RuntimeError:
            # 解释器已经在拆 executor（退出期）：丢掉这一条比抛错好
            logger.debug("记忆写入器已关闭，跳过本轮写入")

    def _add(
        self,
        messages: list[dict[str, str]],
        agent_id: str,
        project_id: str,
        session_id: str,
    ) -> None:
        client = self._client
        if client is None:
            return
        try:
            client.add(
                messages,
                user_id=USER_ID,
                agent_id=agent_id,
                session_id=session_id or "default_session",
                source="aitester",
                workspace_id=project_id or None,
                meta={"project_id": project_id, "session_id": session_id},
            )
        except Exception:
            logger.warning("记忆写入失败（不影响本轮回答）", exc_info=True)

    # ── 总结 ────────────────────────────────────────────────────────

    def finalize_session(
        self,
        *,
        agent_id: str,
        session_id: str,
    ) -> dict[str, Any]:
        """显式把已结束的会话总结成 L3（同步阻塞，调用方自行放后台线程）。

        写入链路永远不自动生成 L3；只有调用这个方法才会产出会话摘要。
        ``agent_id`` / ``session_id`` 必须与 ``remember`` 时一致，否则 hy-memory
        找不到这个会话的原始轨迹。

        复用单线程写入器：同一会话在途的 ``add`` 会先落完，再开始总结，避免总结
        读到半截会话。返回值不抛异常，调用方按 ``state`` 判断：
        ``done`` / ``skipped`` / ``not_ready`` / ``failed``，``result`` 保留
        hy-memory 的原始响应。
        """
        session = (session_id or "").strip()
        if not session:
            return {"state": "failed", "error": "session_id 不能为空", "result": None}
        client = self._client
        if client is None:
            return {"state": "not_ready", "error": "记忆层未就绪", "result": None}
        try:
            future = self._writer.submit(
                self._finalize, client, agent_id, session
            )
            return future.result()
        except RuntimeError:
            # 解释器正在拆 executor（退出期）：总结不是主链路，丢掉即可
            logger.debug("记忆写入器已关闭，跳过会话总结")
            return {"state": "not_ready", "error": "记忆写入器已关闭", "result": None}
        except Exception as exc:
            logger.warning("会话总结失败（已有记忆不受影响）", exc_info=True)
            return {
                "state": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "result": None,
            }

    @staticmethod
    def _finalize(client: Any, agent_id: str, session_id: str) -> dict[str, Any]:
        try:
            raw = client.finalize_session(
                user_id=USER_ID,
                agent_id=agent_id,
                session_id=session_id,
            )
        except Exception as exc:
            logger.warning("会话总结失败（已有记忆不受影响）", exc_info=True)
            return {
                "state": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "result": None,
            }
        return _finalize_outcome(raw)

    # ── L6 心智模型归纳 ─────────────────────────────────────────────

    def summarize_schemas(
        self,
        *,
        agent_id: str,
        max_batches: int | None = None,
    ) -> dict[str, Any]:
        """显式触发 L6 心智模型（Schema）归纳：对已写入的事实做一次全量二次加工。

        对应 hy-memory 的 ``evolve()``——它把 VDB 里的 L2 事实聚类归纳成
        ``L6_SCHEMA``（抽象叙事模板），再跑一次 cross-domain sweeper。这一步要花
        LLM 且是全量扫描，所以底层绝不会在 ``remember()`` 里自动产出，只能由上层
        显式调用、由调用方决定何时付出代价。

        仅 ultra 模式提供该能力；lite/pro、未就绪、executor 已关闭一律按 ``state``
        返回而不抛异常（记忆坏了不能打断主链路）。复用单线程写入器：同一 Agent
        在途的 ``add`` 先落完再归纳，避免归纳到半截事实。

        ``agent_id`` 必须与 ``remember`` 时一致，否则 hy-memory 归纳不到该场景。
        返回值：``done`` / ``not_ready`` / ``failed``，``result`` 保留原始响应。
        """
        mode = self._config.mode
        if mode != "ultra":
            return {
                "state": "not_ready",
                "error": f"L6 心智模型归纳需要 ultra 模式（当前 {mode}）",
                "result": None,
            }
        client = self._client
        if client is None:
            return {"state": "not_ready", "error": "记忆层未就绪", "result": None}
        try:
            future = self._writer.submit(
                self._evolve, client, agent_id, max_batches
            )
            return future.result()
        except RuntimeError:
            logger.debug("记忆写入器已关闭，跳过 L6 归纳")
            return {"state": "not_ready", "error": "记忆写入器已关闭", "result": None}
        except Exception as exc:
            logger.warning("L6 心智模型归纳失败（已有记忆不受影响）", exc_info=True)
            return {
                "state": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "result": None,
            }

    @staticmethod
    def _evolve(
        client: Any, agent_id: str, max_batches: int | None
    ) -> dict[str, Any]:
        try:
            raw = client.evolve(
                user_id=USER_ID,
                agent_id=agent_id,
                max_batches=max_batches,
            )
        except Exception as exc:
            logger.warning("L6 心智模型归纳失败（已有记忆不受影响）", exc_info=True)
            return {
                "state": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "result": None,
            }
        return _evolve_outcome(raw)


def _finalize_outcome(raw: Any) -> dict[str, Any]:
    """把 hy-memory 的 finalize 响应归一成稳定的四态结果。"""
    if isinstance(raw, dict):
        status = str(raw.get("status") or "").strip().lower()
        if raw.get("success") is False:
            return {
                "state": "failed",
                "error": str(raw.get("error_message") or status or "会话总结失败"),
                "result": raw,
            }
        if status == "disabled":
            return {
                "state": "not_ready",
                "error": str(raw.get("error_message") or "会话摘要未启用"),
                "result": raw,
            }
        if status == "skipped":
            return {"state": "skipped", "error": "", "result": raw}
    return {"state": "done", "error": "", "result": raw}


def _evolve_outcome(raw: Any) -> dict[str, Any]:
    """把 hy-memory 的 evolve 响应归一成稳定的三态结果。

    ``evolve`` 只返回 ``success``（System 2 是否跑完）与明细；不是 finalize 的
    disabled/skipped 四态，所以这里只需区分失败与完成，明细一律留在 ``result``。
    """
    if isinstance(raw, dict) and raw.get("success") is False:
        return {
            "state": "failed",
            "error": str(raw.get("error_message") or "L6 心智模型归纳失败"),
            "result": raw,
        }
    return {"state": "done", "error": "", "result": raw}


def _collect_memories(resp: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """从 search 响应里取记忆桶，按分数降序、按正文去重后截断。

    chat 链路返回 ``{"memories": {"schema": [...], "proactive": [...], "normal": [...]}}``；
    coding 链路返回 ``{"facts": [...], "experiences": [...]}``。两种都收，避免场景
    判定漂移时召回直接变空。
    """
    if not isinstance(resp, dict):
        return []
    buckets = resp.get("memories")
    rows: list[dict[str, Any]] = []
    if isinstance(buckets, dict):
        for key in ("normal", "schema", "proactive"):
            rows.extend(b for b in buckets.get(key) or [] if isinstance(b, dict))
    for key in ("facts", "experiences"):
        rows.extend(b for b in resp.get(key) or [] if isinstance(b, dict))

    def _score(item: dict[str, Any]) -> float:
        value = item.get("score")
        return float(value) if isinstance(value, (int, float)) else 0.0

    rows.sort(key=_score, reverse=True)
    # 先按正文去重再截断：重复项先砍掉，否则前 N 条里占了名额就白少一条
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in rows:
        content = _trim(str(item.get("content") or ""))
        if not content or content in seen:
            continue
        seen.add(content)
        unique.append(item)
        if len(unique) >= max(1, limit):
            break
    return unique
