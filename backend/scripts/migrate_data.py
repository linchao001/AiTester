"""平台数据迁移：JSON 存量 / SQLite 平台库 → SQLite 默认库或其他数据库。

覆盖平台数据轴的全部槽位：设备、项目、模型/能力/记忆/知识库配置、部署记录与日志、
自动化测试项目、执行记录与日志。智能体检查点与任务表不在本脚本范围（它们按项目
保存在 ``.AiTester/store.db`` 或 PG schema 中，由应用自动创建）。

用法（在 ``backend`` 目录执行）：

    # 默认：~/.AiTester 下的 JSON 存量 → 默认 SQLite 平台库（~/.AiTester/platform.db）
    uv run python scripts/migrate_data.py

    # 迁移到外部数据库
    uv run python scripts/migrate_data.py --to "postgresql://user:pass@127.0.0.1:5432/aitester"
    uv run python scripts/migrate_data.py --to "mariadb://..."

    # 显式指定源（SQLite 文件或 JSON 目录）
    uv run python scripts/migrate_data.py --from "sqlite:///D:/data/platform.db"
    uv run python scripts/migrate_data.py --from "json:///D:/backup"

    # 目标已有数据时默认跳过；--overwrite 整行覆盖（日志按键覆盖）
    uv run python scripts/migrate_data.py --overwrite

``--to`` 省略时优先读 ``.env`` 的 ``STORAGE_DSN``，仍未配置则写入默认 SQLite
平台库（后端启动时也会自动导入一次 JSON 存量，本脚本适合先迁移再启动、或需要
进度与覆盖控制时使用）。外部数据库须已存在（可用 ``scripts/init_db.py`` 创建）。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from aitester.config import app_data_dir, get_settings
from aitester.storage.engines import (
    PlatformStorage,
    StorageEngineError,
    StoragePaths,
    build_platform_storage,
)
from aitester.storage.engines.sqlite_platform import _db_path


class DataMigrationError(RuntimeError):
    """源数据不可读或迁移参数不合法；消息面向用户且可照做。"""


# 槽位 → 源文件（相对 JSON 根目录）；顺序即报告顺序
_JSON_CONFIGS = {
    "model_config": Path("model_config.json"),
    "capability_config": Path("capability_config.json"),
    "projects": Path("projects.json"),
    "devices": Path("devices.json"),
    "test_projects": Path("test_projects.json"),
    "memory_config": Path("memory_config.json"),
    "knowledge_config": Path("knowledge_config.json"),
    "deploy_records": Path("deploy") / "records.json",
    "test_run_records": Path("test_runs") / "records.json",
}

_LABELS = {
    "model_config": "模型配置",
    "capability_config": "能力配置",
    "projects": "项目管理",
    "devices": "设备管理",
    "test_projects": "自动化测试项目",
    "memory_config": "记忆配置",
    "knowledge_config": "知识库配置",
    "deploy_records": "部署记录",
    "test_run_records": "自动化测试执行记录",
    "deploy_logs": "部署日志",
    "test_run_logs": "自动化测试日志",
}

_LOG_SCOPES = {"deploy": "deploy_logs", "test_run": "test_run_logs"}

_ACTION_TEXT = {"copy": "复制", "overwrite": "覆盖", "skip": "跳过"}


@dataclass
class SourceData:
    """源数据快照：整文档 + 日志分块（读完再写，源文件坏了不会留下半截迁移）。"""

    docs: dict[str, dict[str, Any]]
    logs: dict[str, dict[str, list[str]]]


def _label(slot: str) -> str:
    return _LABELS.get(slot, slot)


def _strip_windows_slash(raw: str) -> Path:
    """``sqlite:///D:/x.db`` → ``D:/x.db``（与引擎的路径规则一致）。"""
    raw = raw.strip()
    if raw.startswith("/") and len(raw) > 2 and raw[1].isalpha() and raw[2] == ":":
        raw = raw[1:]
    return Path(raw)


def _has_json_data(root: Path) -> bool:
    return (
        any((root / rel).exists() for rel in _JSON_CONFIGS.values())
        or (root / "deploy" / "logs").is_dir()
        or (root / "test_runs" / "logs").is_dir()
    )


def _resolve_source(spec: str | None) -> tuple[str, Path]:
    """返回 (``sqlite`` | ``json``, 路径)。省略时优先 JSON 存量，其次默认平台库。"""
    root = app_data_dir()
    if not spec:
        if _has_json_data(root):
            return "json", root
        db = root / "platform.db"
        if db.is_file():
            return "sqlite", db
        raise DataMigrationError(f"未找到可迁移的数据：{root} 下没有 JSON，也没有 {db}")

    if spec.startswith("sqlite://"):
        path = _strip_windows_slash(spec[len("sqlite://"):])
        if not path.is_file():
            raise DataMigrationError(f"SQLite 源文件不存在：{path}")
        return "sqlite", path
    if spec.startswith("json://"):
        raw = spec[len("json://"):]
        path = root if not raw.strip() else _strip_windows_slash(raw)
        if not path.is_dir():
            raise DataMigrationError(f"JSON 源目录不存在：{path}")
        return "json", path
    path = Path(spec)
    if path.is_dir():
        return "json", path
    if path.is_file():
        return "sqlite", path
    raise DataMigrationError(f"--from 指向的路径不存在：{path}")


def _read_json_source(root: Path) -> SourceData:
    docs: dict[str, dict[str, Any]] = {}
    for slot, rel in _JSON_CONFIGS.items():
        path = root / rel
        if not path.exists():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise DataMigrationError(
                f"{_label(slot)}源文件不可读或不是合法 JSON：{path}（{exc}）"
            ) from exc
        if not isinstance(doc, dict):
            raise DataMigrationError(f"{_label(slot)}源文件内容不是 JSON 对象：{path}")
        docs[slot] = doc
    logs = {
        "deploy_logs": _read_log_dir(root / "deploy" / "logs"),
        "test_run_logs": _read_log_dir(root / "test_runs" / "logs"),
    }
    return SourceData(docs=docs, logs=logs)


def _read_log_dir(directory: Path) -> dict[str, list[str]]:
    if not directory.is_dir():
        return {}
    result: dict[str, list[str]] = {}
    for path in sorted(directory.glob("*.log")):
        try:
            result[path.stem] = [path.read_text(encoding="utf-8", errors="replace")]
        except OSError as exc:
            raise DataMigrationError(f"日志文件读取失败：{path}（{exc}）") from exc
    return result


def _read_sqlite_source(path: Path) -> SourceData:
    """只读打开默认 SQLite 平台库：按 app_config / logs 两张文档行表取全量数据。"""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise DataMigrationError(f"无法只读打开 SQLite 源库：{path}（{exc}）") from exc
    try:
        docs: dict[str, dict[str, Any]] = {}
        for slot, doc_text in conn.execute("SELECT namespace, doc FROM app_config"):
            if slot not in _JSON_CONFIGS:
                continue
            try:
                doc = json.loads(doc_text)
            except (TypeError, ValueError) as exc:
                raise DataMigrationError(
                    f"{_label(slot)}行已损坏，无法解析 JSON（{exc}）"
                ) from exc
            if not isinstance(doc, dict):
                raise DataMigrationError(f"{_label(slot)}行不是 JSON 对象")
            docs[slot] = doc

        logs: dict[str, dict[str, list[str]]] = {"deploy_logs": {}, "test_run_logs": {}}
        for scope, key, content in conn.execute(
            "SELECT scope, log_key, content FROM logs ORDER BY chunk_id"
        ):
            slot = _LOG_SCOPES.get(scope)
            if slot is not None:
                logs[slot].setdefault(str(key), []).append(str(content))
    except sqlite3.Error as exc:
        raise DataMigrationError(f"读取 SQLite 源库失败：{path}（{exc}）") from exc
    finally:
        conn.close()
    return SourceData(docs=docs, logs=logs)


def _copy(
    source: SourceData, target: PlatformStorage, overwrite: bool
) -> list[tuple[str, str, str]]:
    """按槽位复制；默认只填空行/空 key，``overwrite`` 时整行覆盖、日志按键覆盖。"""
    results: list[tuple[str, str, str]] = []
    for slot in _JSON_CONFIGS:
        doc = source.docs.get(slot)
        if doc is None:
            continue
        repo = getattr(target, slot)
        existing = repo.load()
        if existing is not None and not overwrite:
            results.append(("skip", slot, "目标已有数据（--overwrite 可覆盖）"))
            continue
        repo.save(doc)
        results.append(("overwrite" if existing is not None else "copy", slot, ""))
    for slot in _LOG_SCOPES.values():
        store = getattr(target, slot)
        for key, chunks in sorted(source.logs.get(slot, {}).items()):
            existing = store.read(key)
            if existing and not overwrite:
                results.append(("skip", slot, f"{key}（目标已有日志）"))
                continue
            if existing:
                store.delete(key)
            for chunk in chunks:
                if chunk:
                    store.append(key, chunk)
            results.append(("overwrite" if existing else "copy", slot, key))
    return results


def _default_sqlite_dsn() -> str:
    return f"sqlite://{(app_data_dir() / 'platform.db').as_posix()}"


def _resolve_target(spec: str | None) -> str:
    """省略 ``--to`` 时读 ``.env`` 的 ``STORAGE_DSN``，都没有则落到默认 SQLite 平台库。"""
    dsn = (spec or get_settings().storage_dsn).strip()
    if not dsn or dsn.lower().rstrip("/") in ("sqlite", "sqlite:"):
        return _default_sqlite_dsn()
    return dsn


def _sqlite_path(dsn: str) -> Path | None:
    if not dsn.lower().startswith("sqlite:"):
        return None
    return _db_path(dsn, Path.cwd())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把平台数据（设备/项目/配置/部署/自动化测试）迁移到数据库"
    )
    parser.add_argument(
        "--to",
        help="目标 DSN（省略时读 .env 的 STORAGE_DSN，仍未配置则默认 SQLite 平台库）",
    )
    parser.add_argument(
        "--from",
        dest="source",
        help="源：SQLite 文件路径或 sqlite:///path、JSON 目录或 json://path"
             "（省略时默认读 ~/.AiTester 下的 JSON 存量）",
    )
    parser.add_argument(
        "--overwrite", action="store_true", help="目标已有数据时覆盖（默认只填空，不覆盖）"
    )
    args = parser.parse_args(argv)

    try:
        to_dsn = _resolve_target(args.to)
        kind, source_path = _resolve_source(args.source)
        target_path = _sqlite_path(to_dsn)
        if (
            kind == "sqlite"
            and target_path is not None
            and target_path.resolve() == source_path.resolve()
        ):
            print(f"源与目标是同一个 SQLite 库：{source_path}，数据已就位，无需迁移。")
            return 0
        source = (
            _read_sqlite_source(source_path) if kind == "sqlite"
            else _read_json_source(source_path)
        )
        # 引擎构造会顺手导入 JSON 存量：用空目录当 root，避免迁移脚本产生隐式副作用
        with tempfile.TemporaryDirectory(prefix="aitester-migrate-") as tmp:
            target = build_platform_storage(to_dsn, Path(tmp), StoragePaths())
            try:
                results = _copy(source, target, args.overwrite)
            finally:
                target.close()
    except (DataMigrationError, StorageEngineError) as exc:
        print(f"迁移失败：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:                     # noqa: BLE001  驱动异常逐类不枚举
        print(f"迁移失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"源：{'SQLite 平台库' if kind == 'sqlite' else 'JSON 存量'} {source_path}")
    if not results:
        print("源数据为空，未复制任何内容。")
        return 0
    for action, slot, detail in results:
        print(f"[{_ACTION_TEXT[action]}] {_label(slot)} {detail}".rstrip())
    copied = sum(1 for action, _, _ in results if action == "copy")
    overwritten = sum(1 for action, _, _ in results if action == "overwrite")
    skipped = sum(1 for action, _, _ in results if action == "skip")
    print(f"\n完成：复制 {copied} 项，覆盖 {overwritten} 项，跳过 {skipped} 项。")
    print(
        "提示：智能体检查点与任务表不在本脚本范围（按项目存于 .AiTester/store.db，"
        "PG 模式下为各项目 schema，由应用自动创建）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())