"""Keep Munshi available in the notification area when its window is hidden."""

from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from desktop_agent.i18n import translate
from desktop_agent.ui.wordmark import application_icon


class MunshiSystemTray(QObject):
    def __init__(self, application, window, gesture_provider=None, *, quick_input=None, request_controller=None) -> None:
        super().__init__(window)
        self._application = application
        self._request_controller = request_controller
        self._exit_pending = False
        self._window = window
        self._gesture_provider = gesture_provider or (lambda: "double-left-ctrl")
        self.icon = QSystemTrayIcon(application_icon(), self)
        # Windows owns tray icon tooltips and cannot render Munshi's custom style.
        self.icon.setToolTip("")
        self.menu = QMenu(window)
        self.open_action = self.menu.addAction(translate("Open Munshi"))
        self.open_action.triggered.connect(window.restore_from_tray)
        self.voice_action = self.menu.addAction(translate("Ask with voice"))
        self.voice_action.triggered.connect(self._ask_with_voice)
        self.text_action = self.menu.addAction(translate("Ask with text"))
        self.text_action.triggered.connect(
            quick_input.show_input if quick_input is not None else self._ask_with_text
        )
        self.menu.aboutToShow.connect(self._refresh_actions)
        self._refresh_actions()
        self.update_action = self.menu.addAction(translate("Munshi update available"))
        self.update_action.setVisible(False)
        self.menu.addSeparator()
        self.exit_action = self.menu.addAction(translate("Exit"))
        self.exit_action.triggered.connect(self.exit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        window.enable_system_tray(QSystemTrayIcon.isSystemTrayAvailable)
        application.setQuitOnLastWindowClosed(False)
        self.icon.show()

    def _refresh_actions(self) -> None:
        gesture = self._gesture_provider()
        shortcut = {
            "double-left-ctrl": translate("Double-tap Left Ctrl"),
            "hold-left-ctrl": translate("Hold Left Ctrl"),
        }.get(gesture, "")
        label = translate("Ask with voice")
        self.voice_action.setText(f"{label}\t{shortcut}" if shortcut else label)
        self.voice_action.setEnabled(
            self._window._microphone_available
            and not self._window._task_active
            and not self._window._stopping
        )

    def _ask_with_voice(self) -> None:
        self._refresh_actions()
        if not self.voice_action.isEnabled():
            return
        self._window.microphone_requested.emit()

    def _ask_with_text(self) -> None:
        self._window.show_workspace()
        self._window.restore_from_tray()
        self._window.request_input.setFocus()

    def _activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._window.restore_from_tray()

    def exit(self) -> None:
        if self._exit_pending:
            return
        self._exit_pending = True
        controller = self._request_controller
        if controller is not None and controller.is_busy(include_queued=False):
            controller.handle_cancel_activation()
        self._finish_exit()

    def _finish_exit(self) -> None:
        controller = self._request_controller
        if controller is not None and controller.is_busy(include_queued=False):
            QTimer.singleShot(100, self._finish_exit)
            return
        self._exit_pending = False
        if self._window.close_for_exit():
            self.icon.hide()
            self._application.quit()
