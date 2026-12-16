"""Refresh the Windows application catalog after installation changes."""

import ctypes
import logging
import os
import threading
from collections.abc import Callable

from PySide6.QtCore import QFileSystemWatcher, QObject, QThread, QTimer, Signal, Slot

from desktop_agent.platform.windows.application_catalog import WindowsApplicationCatalog

logger = logging.getLogger(__name__)


class _CatalogRefreshWorker(QThread):
    """Build a complete replacement catalog without blocking the UI thread."""

    refreshed = Signal(object)

    def __init__(self, refresh_trigger: str) -> None:
        super().__init__()
        self._refresh_trigger = refresh_trigger

    def run(self) -> None:
        try:
            catalog = WindowsApplicationCatalog(
                write_snapshot=False,
                refresh_trigger=self._refresh_trigger,
            )
        except Exception:
            logger.exception("Could not refresh the Windows application catalog")
            catalog = WindowsApplicationCatalog(
                discover=False, refresh_trigger=self._refresh_trigger
            )
        self.refreshed.emit(catalog)


class _RegistryChangeWatcher:
    """Listen for installed-program registry changes without polling the registry."""

    _REGISTRY_KEYS = (
        ("user", r"Software\Microsoft\Windows\CurrentVersion\Uninstall", 0),
        ("machine", r"Software\Microsoft\Windows\CurrentVersion\Uninstall", 0x0100),
        ("machine", r"Software\Microsoft\Windows\CurrentVersion\Uninstall", 0x0200),
        (
            "user",
            r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages",
            0,
        ),
    )
    _REG_NOTIFY_CHANGE_NAME = 0x00000001
    _REG_NOTIFY_CHANGE_LAST_SET = 0x00000004
    _WAIT_OBJECT_0 = 0
    _WAIT_FAILED = 0xFFFFFFFF

    def __init__(self, on_change: Callable[[], None]) -> None:
        self._on_change = on_change
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        if os.name != "nt":
            return
        for hive_name, subkey, view in self._REGISTRY_KEYS:
            thread = threading.Thread(
                target=self._watch_key,
                args=(hive_name, subkey, view),
                name=f"desktop-agent-app-catalog-registry-{hive_name}-{view}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop_event.set()
        for thread in self._threads:
            thread.join(timeout=1.0)
        self._threads.clear()

    def _watch_key(self, hive_name: str, subkey: str, view: int) -> None:
        import winreg
        from ctypes import wintypes

        hive = winreg.HKEY_CURRENT_USER if hive_name == "user" else winreg.HKEY_LOCAL_MACHINE
        try:
            key = winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ | winreg.KEY_NOTIFY | view)
        except OSError:
            # Some Windows editions/accounts do not expose every optional key.
            return

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        create_event = kernel32.CreateEventW
        create_event.argtypes = (
            wintypes.LPVOID,
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        )
        create_event.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        wait_for_single_object = kernel32.WaitForSingleObject
        wait_for_single_object.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        wait_for_single_object.restype = wintypes.DWORD
        reset_event = kernel32.ResetEvent
        reset_event.argtypes = (wintypes.HANDLE,)
        reset_event.restype = wintypes.BOOL
        notify_change = advapi32.RegNotifyChangeKeyValue
        notify_change.argtypes = (
            wintypes.HANDLE,
            wintypes.BOOL,
            wintypes.DWORD,
            wintypes.HANDLE,
            wintypes.BOOL,
        )
        notify_change.restype = wintypes.LONG

        change_handle = create_event(None, True, False, None)
        if not change_handle:
            key.Close()
            return

        try:
            while not self._stop_event.is_set():
                result = notify_change(
                    wintypes.HANDLE(int(key)),
                    True,
                    self._REG_NOTIFY_CHANGE_NAME | self._REG_NOTIFY_CHANGE_LAST_SET,
                    change_handle,
                    True,
                )
                if result != 0:
                    return
                wait_result = wait_for_single_object(change_handle, 1000)
                if wait_result == self._WAIT_OBJECT_0:
                    reset_event(change_handle)
                    self._on_change()
                elif wait_result == self._WAIT_FAILED:
                    logger.warning(
                        "Windows registry watcher stopped for %s\\%s",
                        hive_name,
                        subkey,
                    )
                    return
        finally:
            close_handle(change_handle)
            key.Close()


class WindowsApplicationCatalogMonitor(QObject):
    """Debounce OS change notifications and refresh the catalog off the UI thread."""

    _DEBOUNCE_MILLISECONDS = 1800
    _FALLBACK_REFRESH_MILLISECONDS = 15 * 60 * 1000

    class _ChangeSignal(QObject):
        changed = Signal()

    def __init__(
        self,
        publish_catalog: Callable[[WindowsApplicationCatalog], bool],
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._publish_catalog = publish_catalog
        self._watcher = QFileSystemWatcher(self)
        self._watcher.directoryChanged.connect(self._on_start_menu_changed)
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(self._DEBOUNCE_MILLISECONDS)
        self._debounce_timer.timeout.connect(self._refresh_catalog)
        self._fallback_timer = QTimer(self)
        self._fallback_timer.setInterval(self._FALLBACK_REFRESH_MILLISECONDS)
        self._worker: _CatalogRefreshWorker | None = None
        self._refresh_pending = False
        self._refresh_trigger = "start_menu_change"
        self._registry_watcher = _RegistryChangeWatcher(self._notify_registry_change)
        self._change_signal = self._ChangeSignal(self)
        self._change_signal.changed.connect(self._mark_catalog_dirty)
        self._fallback_timer.timeout.connect(self._refresh_from_fallback)

    def start(self) -> None:
        """Start Windows change listeners and schedule the initial background scan."""
        if os.name != "nt":
            return
        self._watch_start_menu_tree()
        self._registry_watcher.start()
        self._fallback_timer.start()
        self._refresh_trigger = "startup"
        self._refresh_catalog()

    def stop(self) -> None:
        """Stop timers and registry listeners during application shutdown."""
        self._debounce_timer.stop()
        self._fallback_timer.stop()
        self._registry_watcher.stop()
        if self._worker is not None and self._worker.isRunning():
            # Qt must finish the scan before disposing of the worker.
            self._worker.wait()

    def _notify_registry_change(self) -> None:
        self._change_signal.changed.emit()

    @Slot()
    def _mark_catalog_dirty(self) -> None:
        self._refresh_trigger = "registry_change"
        self._debounce_timer.start()

    @Slot(str)
    def _on_start_menu_changed(self, _path: str) -> None:
        self._watch_start_menu_tree()
        self._refresh_trigger = "start_menu_change"
        self._debounce_timer.start()

    @Slot()
    def _refresh_from_fallback(self) -> None:
        self._refresh_trigger = "periodic_fallback"
        self._refresh_catalog()

    def _watch_start_menu_tree(self) -> None:
        existing = set(self._watcher.directories())
        discovered: set[str] = set()
        for root in WindowsApplicationCatalog.start_menu_roots():
            discovered.add(str(root))
            try:
                discovered.update(str(path) for path in root.rglob("*") if path.is_dir())
            except OSError:
                logger.warning("Could not enumerate Start Menu folders under %s", root)
        to_remove = existing - discovered
        to_add = discovered - existing
        if to_remove:
            self._watcher.removePaths(sorted(to_remove))
        if to_add:
            failed = self._watcher.addPaths(sorted(to_add))
            if failed:
                logger.warning("Could not watch %s Start Menu folders", len(failed))

    @Slot()
    def _refresh_catalog(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._refresh_pending = True
            return
        self._worker = _CatalogRefreshWorker(self._refresh_trigger)
        self._worker.refreshed.connect(self._catalog_refreshed)
        self._worker.finished.connect(self._refresh_finished)
        self._worker.start()

    @Slot(object)
    def _catalog_refreshed(self, catalog: WindowsApplicationCatalog) -> None:
        published = self._publish_catalog(catalog)
        catalog.write_snapshot(published=published)
        if not published:
            logger.warning("Keeping existing app catalog after an incomplete refresh")
        if (
            not catalog.can_publish_refresh
            and catalog.diagnostics_context["application_catalog_refresh_trigger"] == "startup"
        ):
            self._refresh_trigger = "startup_retry"
            self._debounce_timer.start()

    @Slot()
    def _refresh_finished(self) -> None:
        self._watch_start_menu_tree()
        if self._refresh_pending:
            self._refresh_pending = False
            self._debounce_timer.start()
