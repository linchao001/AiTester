"""设备连接探测：用设备登记的 SSH 账号真实登录一次，认证成功才算已连接。

为什么不用 ping / TCP 建连：两者只能证明「某个实体替这个 IP 回了包」，网关 ICMP 代理、
防火墙 SYN 代理、DHCP 地址复用都会造成误报。SSH 登录要求目标主机上的 sshd 完成协议握手
并用设备账号认证通过，等于证明「这台机器确实在，且账号可用」——正是设备管理要的口径。

paramiko 是阻塞库，探测走 ``asyncio.to_thread``，避免拖住事件循环（Windows 上 uvicorn
用的是 SelectorEventLoop，连子进程都不支持，更不能用同步调用直接阻塞）。
"""

from __future__ import annotations

import asyncio
import socket
import time
from dataclasses import dataclass
from typing import Protocol

import paramiko


@dataclass(frozen=True)
class ProbeResult:
    connected: bool
    latency_ms: int | None = None
    reason: str = ""


class DeviceProbe(Protocol):
    async def probe(
        self, host: str, port: int, user: str, password: str
    ) -> ProbeResult: ...


def host_of(addr: str) -> str:
    """从 ``host[:port]`` / ``[ipv6][:port]`` 里取出主机部分（SSH 端口单独登记）。"""
    value = (addr or "").strip()
    if value.startswith("["):
        return value[1:].split("]", 1)[0]
    return value.split(":", 1)[0]


class SshDeviceProbe:
    def __init__(self, timeout: float = 5.0) -> None:
        self._timeout = timeout

    async def probe(
        self, host: str, port: int, user: str, password: str
    ) -> ProbeResult:
        if not host:
            return ProbeResult(False, reason="设备地址为空")
        if not user or not password:
            return ProbeResult(False, reason="设备类型缺少默认 SSH 账号")
        return await asyncio.to_thread(self._probe, host, port, user, password)

    def _probe(self, host: str, port: int, user: str, password: str) -> ProbeResult:
        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        started = time.perf_counter()
        try:
            client.connect(
                hostname=host,
                port=port,
                username=user,
                password=password,
                timeout=self._timeout,
                banner_timeout=self._timeout,
                auth_timeout=self._timeout,
                allow_agent=False,
                look_for_keys=False,
            )
        except paramiko.AuthenticationException:
            return ProbeResult(False, reason="SSH 认证失败（用户名或密码错误）")
        except paramiko.BadHostKeyException:
            return ProbeResult(False, reason="SSH 主机密钥校验失败")
        except paramiko.SSHException as exc:
            return ProbeResult(False, reason=f"SSH 连接失败：{exc}")
        except (socket.timeout, TimeoutError):
            return ProbeResult(False, reason="SSH 连接超时")
        except OSError:
            return ProbeResult(False, reason="网络不可达或 SSH 端口拒绝连接")
        finally:
            client.close()
        elapsed = int((time.perf_counter() - started) * 1000)
        return ProbeResult(True, latency_ms=elapsed)
