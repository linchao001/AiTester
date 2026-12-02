"""引擎无关的 JSON 存量迁移器：读 JSON 文件 → 往 bundle 端口写。

幂等规则：只向「空行 / 空 key」导入，绝不覆盖库内已有数据——反复重启安全，
迁移后源文件再被改动也不会污染库。源文件损坏记 warning 跳过（不拦启动）。
不删源文件：回退 json:// 引擎时数据仍在原处。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from aitester.storage.engines import PlatformStorage, StoragePaths

logger = logging.getLogger(__name__)


def migrate_json_store(
    root: Path, paths: StoragePaths, storage: PlatformStorage
) -> dict[str, int]:
    """把 root（+ 显式路径覆盖）下的 JSON 存量幂等导入 storage。返回各槽位导入计数。"""
    counts: dict[str, int] = {}
    root = Path(root)
    deploy_dir = Path(paths.deploy_dir or root / "deploy")
    test_runs_dir = Path(paths.test_runs_dir or root / "test_runs")
    sources: dict[str, Path] = {
        "model_config": paths.model_config_path or root / "model_config.json",
        "capability_config": paths.capability_config_path
        or root / "capability_config.json",
        "projects": paths.projects_path or root / "projects.json",
        "devices": paths.devices_path or root / "devices.json",
        "test_projects": paths.test_projects_path or root / "test_projects.json",
        "memory_config": paths.memory_config_path or root / "memory_config.json",
        "knowledge_config": paths.knowledge_config_path or root / "knowledge_config.json",
        "deploy_records": deploy_dir / "records.json",
        "test_run_records": test_runs_dir / "records.json",
    }
    for slot, source in sources.items():
        if not source.exists():
            continue
        repo = getattr(storage, slot)      # bundle 字段名与槽位名一致
        if repo.load() is not None:
            continue                        # 只填空行：库内已有数据绝不覆盖
        try:
            doc = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("迁移：源文件损坏，跳过 %s（%s）", slot, source)
            continue
        if isinstance(doc, dict):
            repo.save(doc)
            counts[slot] = 1
    counts.update(_migrate_logs(deploy_dir / "logs", storage.deploy_logs, "deploy_logs"))
    counts.update(_migrate_logs(test_runs_dir / "logs", storage.test_run_logs, "test_run_logs"))
    if any(counts.values()):
        logger.info("迁移：JSON 存量导入完成 %s", counts)
    return counts


def _migrate_logs(source_dir: Path, store, slot: str) -> dict[str, int]:
    if not source_dir.is_dir():
        return {}
    imported = 0
    for path in sorted(source_dir.glob("*.log")):
        key = path.stem
        if store.read(key):
            continue                        # 只填空 key
        try:
            store.append(key, path.read_text(encoding="utf-8", errors="replace"))
            imported += 1
        except OSError:
            logger.warning("迁移：日志读取失败，跳过 %s", path)
    return {slot: imported} if imported else {}