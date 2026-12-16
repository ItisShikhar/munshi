"""Coordinate replacement of the current per-user Munshi process."""

import hashlib
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket


class SingleInstance(QObject):
    """Keep the lock until the old process has finished shutting down."""

    def __init__(self, data_directory: Path, parent=None):
        super().__init__(parent)
        data_directory.mkdir(parents=True, exist_ok=True)
        self._lock = QLockFile(str(data_directory / "instance.lock"))
        self._lock.setStaleLockTime(0)
        identity = hashlib.sha256(str(data_directory.resolve()).casefold().encode()).hexdigest()[:24]
        self._server_name = f"munshi-{identity}"
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        self._shutdown = None
        self._requested = False
        self._shutdown_dispatched = False

    def acquire(self, timeout_seconds: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while not self._lock.tryLock(0):
            if time.monotonic() >= deadline:
                return False
            socket = QLocalSocket()
            socket.connectToServer(self._server_name)
            if socket.waitForConnected(200):
                socket.write(b"replace\n")
                socket.flush()
                socket.waitForBytesWritten(200)
                socket.disconnectFromServer()
            time.sleep(0.2)
        QLocalServer.removeServer(self._server_name)
        if not self._server.listen(self._server_name):
            self._lock.unlock()
            return False
        return True

    def set_shutdown_handler(self, handler) -> None:
        self._shutdown = handler
        if self._requested:
            self._shutdown_dispatched = True
            QTimer.singleShot(0, handler)

    def _on_connection(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            # The endpoint is local and user-scoped; a connection requests replacement.
            self._requested = True
            socket.disconnectFromServer()
            socket.deleteLater()
        if self._requested and self._shutdown is not None and not self._shutdown_dispatched:
            self._shutdown_dispatched = True
            self._shutdown()

    def release(self) -> None:
        self._server.close()
        self._lock.unlock()
