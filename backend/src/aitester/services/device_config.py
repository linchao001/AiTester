"""设备注册表：JSON 落盘为唯一真相，连接状态不落盘、由读侧用设备类型的默认 SSH 账号现探测。

地址只存 ``host[:port]``（剥掉 scheme 与尾斜杠）；SSH 账号按设备类型取默认值
（见 ``DEVICE_SSH_DEFAULTS``），不单独配置。校验失败抛 ``DeviceConfigError``，
交互层映射 400，detail 面向用户且可照做。
"""

from __future__ import annotations

import copy
import re
import time
import uuid
from typing import Any

from aitester.services.model_config import ConfigNotFoundError
from aitester.storage import JsonConfigRepository

DEVICE_ID_RE = re.compile(r"^dev_[0-9a-f]{8}$")
# 主机（域名 / IPv4 / 带方括号的 IPv6）+ 可选端口；不含 scheme，探测时统一拼 http://
ADDR_RE = re.compile(
    r"^(?:[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(?::(\d{1,5}))?$"
)
NAME_MAX = 30
ADDR_MAX = 255
DEVICE_KINDS = ("M50", "1684")
SSH_PORT = 22
# 按设备类型取默认 SSH 账号（实验室新机器的出厂/维护账号）
DEVICE_SSH_DEFAULTS: dict[str, tuple[str, str]] = {
    "M50": ("sky", "sky"),
    "1684": ("linaro", "linaro"),
}


class DeviceConfigError(RuntimeError):
    """设备配置校验失败，交互层映射 400，detail 面向用户且可照做。"""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


def _new_id(existing: list[dict[str, Any]]) -> str:
    ids = {str(d.get("id")) for d in existing}
    while True:
        did = f"dev_{uuid.uuid4().hex[:8]}"
        if did not in ids:
            return did


def normalize_addr(addr: str) -> str:
    """去空白、剥 scheme 与尾斜杠：落盘只存 host[:port]。"""
    value = (addr or "").strip()
    value = re.sub(r"^https?://", "", value, flags=re.IGNORECASE)
    return value.rstrip("/")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _validate(*, name: str, kind: str, addr: str) -> dict[str, str]:
    clean_name = (name or "").strip()
    if not clean_name:
        raise DeviceConfigError("请填写设备名称")
    if len(clean_name) > NAME_MAX:
        raise DeviceConfigError(f"设备名称不能超过 {NAME_MAX} 字")
    clean_kind = (kind or "").strip()
    if clean_kind not in DEVICE_KINDS:
        raise DeviceConfigError(f"设备类型只能是 {' / '.join(DEVICE_KINDS)}")
    clean_addr = normalize_addr(addr)
    if not clean_addr:
        raise DeviceConfigError("请填写设备地址")
    if len(clean_addr) > ADDR_MAX:
        raise DeviceConfigError(f"设备地址不能超过 {ADDR_MAX} 字")
    match = ADDR_RE.match(clean_addr)
    if match is None:
        raise DeviceConfigError(
            "设备地址格式不正确，请填 IP 或主机名，可带端口，例如 192.168.1.20 或 192.168.1.20:8080"
        )
    port = match.group(1)
    if port is not None and not 1 <= int(port) <= 65535:
        raise DeviceConfigError("设备端口必须在 1-65535 之间")
    return {"name": clean_name, "kind": clean_kind, "addr": clean_addr}


def _default_config() -> dict[str, Any]:
    return {"version": 1, "devices": []}


def _normalized(config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """坏条目自愈：地址不可解析或名称为空的行直接丢弃，与项目配置读侧同口径。"""
    raw = config.get("devices")
    raw = raw if isinstance(raw, list) else []
    devices: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        # 类型是闭集枚举：历史自由文本/空值回落到首个枚举值，不因此丢整台设备
        raw_kind = str(item.get("kind") or "").strip()
        try:
            clean = _validate(
                name=str(item.get("name") or ""),
                kind=raw_kind if raw_kind in DEVICE_KINDS else DEVICE_KINDS[0],
                addr=str(item.get("addr") or ""),
            )
        except DeviceConfigError:
            continue
        if clean["name"] in seen_names:
            continue
        seen_names.add(clean["name"])
        did = str(item.get("id") or "")
        if not DEVICE_ID_RE.match(did) or any(d["id"] == did for d in devices):
            did = _new_id(devices)
        devices.append({
            "id": did,
            **clean,
            "updated": str(item.get("updated") or _now()),
        })
    normalized = {"version": 1, "devices": devices}
    return normalized, normalized != config


class DeviceService:
    """设备真相：构造时 load（缺则种子并落盘），每次变更立即 save。"""

    def __init__(self, repo: JsonConfigRepository) -> None:
        self._repo = repo
        config = repo.load()
        if config is None:
            config = _default_config()
            repo.save(config)
        else:
            config, drifted = _normalized(config)
            if drifted:
                repo.save(config)
        self._config = config

    def _find(self, device_id: str) -> dict[str, Any]:
        for device in self._config["devices"]:
            if device["id"] == device_id:
                return device
        raise ConfigNotFoundError(f"未知设备「{device_id}」")

    def _ensure_name_free(self, name: str, exclude_id: str | None) -> None:
        for device in self._config["devices"]:
            if device["name"] == name and device["id"] != exclude_id:
                raise DeviceConfigError(f"已存在同名设备「{name}」，请换一个名称")

    def list_devices(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(d) for d in self._config["devices"]]

    def get(self, device_id: str) -> dict[str, Any]:
        return copy.deepcopy(self._find(device_id))

    def create(self, *, name: str, kind: str, addr: str) -> dict[str, Any]:
        clean = _validate(name=name, kind=kind, addr=addr)
        self._ensure_name_free(clean["name"], None)
        record = {
            "id": _new_id(self._config["devices"]),
            **clean,
            "updated": _now(),
        }
        self._config["devices"].append(record)
        self._repo.save(self._config)
        return copy.deepcopy(record)

    def update(self, device_id: str, *, name: str, kind: str, addr: str) -> dict[str, Any]:
        stored = self._find(device_id)
        clean = _validate(name=name, kind=kind, addr=addr)
        self._ensure_name_free(clean["name"], device_id)
        stored.update(clean)
        stored["updated"] = _now()
        self._repo.save(self._config)
        return copy.deepcopy(stored)

    def delete(self, device_id: str) -> None:
        stored = self._find(device_id)
        self._config["devices"].remove(stored)
        self._repo.save(self._config)
