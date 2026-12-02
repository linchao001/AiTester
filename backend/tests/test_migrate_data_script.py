"""数据迁移脚本：SQLite/JSON 存量 → 数据库（本测试用 SQLite 当目标，覆盖复制/跳过/覆盖）。"""
import importlib.util
import json
import sys
import types
from pathlib import Path

from aitester.storage import StoragePaths, build_platform_storage

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "migrate_data.py"


def _load_script():
    name = "migrate_data_script"
    spec = importlib.util.spec_from_file_location(name, _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module          # dataclass 需要能从 sys.modules 找到模块
    spec.loader.exec_module(module)
    return module


migrate_script = _load_script()


def _dsn(path: Path) -> str:
    return f"sqlite:///{path.as_posix()}"


def _seed_sqlite(db_path: Path, root: Path) -> None:
    storage = build_platform_storage(_dsn(db_path), root, StoragePaths())
    try:
        storage.devices.save({"version": 1, "devices": [{"id": "d1", "name": "设备A"}]})
        storage.test_projects.save({"version": 1, "projects": [{"id": "p1"}]})
        storage.deploy_records.save({"version": 1, "records": [{"task_id": "t1"}]})
        storage.deploy_logs.append("t1", "第一段\n")
        storage.deploy_logs.append("t1", "第二段\n")
    finally:
        storage.close()


def test_migrate_sqlite_to_sqlite_copy_skip_and_overwrite(tmp_path: Path):
    source = tmp_path / "source.db"
    target = tmp_path / "target.db"
    _seed_sqlite(source, tmp_path / "src_root")

    assert migrate_script.main(
        ["--to", _dsn(target), "--from", _dsn(source)]) == 0

    def read_target():
        storage = build_platform_storage(_dsn(target), tmp_path / "dst_root", StoragePaths())
        try:
            return (
                storage.devices.load(),
                storage.test_projects.load(),
                storage.deploy_logs.read("t1"),
            )
        finally:
            storage.close()

    devices, projects, log = read_target()
    assert devices == {"version": 1, "devices": [{"id": "d1", "name": "设备A"}]}
    assert projects == {"version": 1, "projects": [{"id": "p1"}]}
    assert log == "第一段\n第二段\n"           # 分块顺序保留

    # 再跑一次：目标已有数据 → 全部跳过，不覆盖
    assert migrate_script.main(
        ["--to", _dsn(target), "--from", _dsn(source)]) == 0
    assert read_target()[0]["devices"][0]["name"] == "设备A"

    # 源数据变更 + --overwrite → 整行覆盖
    storage = build_platform_storage(_dsn(source), tmp_path / "src_root", StoragePaths())
    try:
        storage.devices.save({"version": 1, "devices": [{"id": "d2", "name": "设备B"}]})
        storage.deploy_logs.delete("t1")
        storage.deploy_logs.append("t1", "新日志")
    finally:
        storage.close()
    assert migrate_script.main(
        ["--to", _dsn(target), "--from", _dsn(source), "--overwrite"]) == 0
    devices, _, log = read_target()
    assert devices["devices"][0]["name"] == "设备B"
    assert log == "新日志"


def test_migrate_json_source_to_sqlite(tmp_path: Path):
    root = tmp_path / "json_root"
    (root / "deploy" / "logs").mkdir(parents=True)
    (root / "devices.json").write_text(
        json.dumps({"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
                   ensure_ascii=False), encoding="utf-8")
    (root / "deploy" / "records.json").write_text(
        json.dumps({"version": 1, "records": [{"task_id": "t1"}]}), encoding="utf-8")
    (root / "deploy" / "logs" / "t1.log").write_text("部署输出", encoding="utf-8")

    target = tmp_path / "target.db"
    assert migrate_script.main(["--to", _dsn(target), "--from", str(root)]) == 0

    storage = build_platform_storage(_dsn(target), tmp_path / "dst_root", StoragePaths())
    try:
        assert storage.devices.load()["devices"][0]["name"] == "旧设备"
        assert storage.deploy_records.load()["records"][0]["task_id"] == "t1"
        assert storage.deploy_logs.read("t1") == "部署输出"
    finally:
        storage.close()


def test_default_run_migrates_json_to_default_sqlite(tmp_path: Path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "devices.json").write_text(
        json.dumps({"version": 1, "devices": [{"id": "d1", "name": "旧设备"}]},
                   ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(migrate_script, "app_data_dir", lambda: home)
    monkeypatch.setattr(
        migrate_script, "get_settings", lambda: types.SimpleNamespace(storage_dsn="")
    )

    # 不传任何参数：JSON 存量 → ~/.AiTester/platform.db
    assert migrate_script.main([]) == 0
    db = home / "platform.db"
    assert db.is_file()
    storage = build_platform_storage(_dsn(db), tmp_path / "root", StoragePaths())
    try:
        assert storage.devices.load()["devices"][0]["name"] == "旧设备"
    finally:
        storage.close()

    # 再跑一次：目标已有数据 → 跳过，不覆盖
    assert migrate_script.main([]) == 0

    # JSON 已清理后：源落到默认库，与目标同库 → 提示无需迁移
    (home / "devices.json").unlink()
    assert migrate_script.main([]) == 0


def test_same_source_and_target_is_noop(tmp_path: Path):
    db = tmp_path / "platform.db"
    _seed_sqlite(db, tmp_path / "root")
    assert migrate_script.main(["--to", _dsn(db), "--from", _dsn(db)]) == 0