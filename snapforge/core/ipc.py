"""单实例与进程间通信（QLocalSocket / QLocalServer）.

用途：当 SnapForge 已在托盘常驻时，第二次执行 ``snapforge capture`` 不应该再起一个
进程，而应把请求转发给已有实例并**取回结果**（脚本化调用的关键）。
"""

from __future__ import annotations

import json
import os
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .log import get_logger

log = get_logger(__name__)

__all__ = ["SingleInstance", "send_to_running_instance", "socket_name"]

_TIMEOUT_MS = 120_000


def socket_name() -> str:
    """按用户区分套接字名，避免多用户互相干扰。"""
    return f"snapforge-{os.getuid() if hasattr(os, 'getuid') else 0}"


class SingleInstance(QObject):
    """尝试成为唯一实例；若已有实例则把消息转发过去。"""

    message_received = Signal(dict)

    def __init__(self, name: str | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.name = name or socket_name()
        self.server: QLocalServer | None = None
        self._buffers: dict[int, bytes] = {}

    # ------------------------------------------------------------------ #
    def is_running(self) -> bool:
        """探测是否已有实例在监听。"""
        socket = QLocalSocket()
        socket.connectToServer(self.name)
        connected = socket.waitForConnected(300)
        socket.abort()
        return connected

    def listen(self) -> bool:
        """成为主实例并开始监听。"""
        QLocalServer.removeServer(self.name)  # 清理上次异常退出留下的套接字
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not self.server.listen(self.name):
            log.warning("单实例套接字监听失败：%s", self.server.errorString())
            return False
        self.server.newConnection.connect(self._on_new_connection)
        log.debug("单实例监听已就绪：%s", self.name)
        return True

    def _on_new_connection(self) -> None:
        if self.server is None:
            return
        while self.server.hasPendingConnections():
            socket = self.server.nextPendingConnection()
            if socket is None:
                continue
            key = id(socket)
            self._buffers[key] = b""
            socket.readyRead.connect(lambda s=socket, k=key: self._on_ready_read(s, k))
            socket.disconnected.connect(lambda k=key: self._buffers.pop(k, None))

    def _on_ready_read(self, socket: QLocalSocket, key: int) -> None:
        self._buffers[key] = self._buffers.get(key, b"") + bytes(socket.readAll().data())
        payload = self._buffers[key]
        if not payload.endswith(b"\n"):
            return
        self._buffers.pop(key, None)
        try:
            message = json.loads(payload.decode("utf-8").strip())
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            log.warning("收到无法解析的 IPC 消息：%s", exc)
            socket.disconnectFromServer()
            return
        if not isinstance(message, dict):
            socket.disconnectFromServer()
            return
        log.debug("收到 IPC 请求：%s", message.get("command"))
        # 必须先打标记再发信号：message_received 是同步调用，处理器里会立刻
        # 通过 respond() 查找“待回包”的套接字；顺序反了就找不到，客户端只能超时。
        socket.setProperty("snapforge_pending", True)
        self.message_received.emit(message)

    def respond(self, message: dict[str, Any], socket: QLocalSocket | None = None) -> None:
        """向客户端回写结果并断开。"""
        if self.server is None:
            return
        targets = [socket] if socket is not None else [
            child for child in self.server.findChildren(QLocalSocket)
            if child.property("snapforge_pending")
        ]
        if not targets:
            log.warning("IPC 回包失败：没有找到等待响应的连接")
            return
        payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        for target in targets:
            try:
                target.write(payload)
                target.flush()
                target.waitForBytesWritten(500)
            except RuntimeError:
                continue
            target.disconnectFromServer()

    def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            QLocalServer.removeServer(self.name)
            self.server = None


def send_to_running_instance(message: dict[str, Any], *, timeout_ms: int = _TIMEOUT_MS,
                             name: str | None = None) -> dict[str, Any] | None:
    """把请求发给已运行的实例并等待回复；没有实例或超时返回 ``None``。"""
    socket = QLocalSocket()
    socket.connectToServer(name or socket_name())
    if not socket.waitForConnected(500):
        return None
    payload = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
    socket.write(payload)
    if socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
        # 对端进程刚好退出（套接字文件还在），当作“没有实例”处理
        socket.abort()
        return None
    if not socket.waitForBytesWritten(1000):
        socket.abort()
        return None
    if not message.get("wait", True):
        socket.disconnectFromServer()
        return {"ok": True, "delegated": True}
    buffer = b""
    while b"\n" not in buffer:
        if not socket.waitForReadyRead(timeout_ms):
            socket.abort()
            log.warning("等待主实例响应超时")
            return None
        buffer += bytes(socket.readAll().data())
    socket.disconnectFromServer()
    try:
        result = json.loads(buffer.decode("utf-8").strip())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return result if isinstance(result, dict) else None
