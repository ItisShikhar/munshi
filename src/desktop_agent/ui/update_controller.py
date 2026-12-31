"""Update discovery, background download, and installer hand-off."""

from dataclasses import replace
import logging
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread

from PySide6.QtCore import QObject, QTimer, Signal

from desktop_agent.i18n import translate
from desktop_agent.infrastructure.model_packs import (
    REQUIRED, ModelStore, bundled_model_directory, installed_plan,
)
from desktop_agent.infrastructure.model_releases import (
    ReleaseOffer, discover_compatible_offer, discover_offer, stage_offer, stage_pack,
)
from desktop_agent.infrastructure.release_signing import trusted_public_key
from desktop_agent.infrastructure.update_download import (
    cached_installer, download_installer, latest_release, trusted_certificate, verify_installer,
)

_LOGGER = logging.getLogger(__name__)
_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000


class UpdateController(QObject):
    _completed = Signal(str, object, object)
    models_changed = Signal()

    @classmethod
    def for_installation(cls, window, data_dir, load_settings, prepare_exit, is_busy, quit_app, restart_app):
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return None
        from desktop_agent.infrastructure.windows_installation import existing_installation

        version, location = existing_installation()
        package = Path(__file__).parents[1]
        public_key_file = package / "release_public_key_ed25519.txt"
        pin = (
            trusted_public_key(public_key_file) if public_key_file.exists()
            else trusted_certificate(package / "update_signer_sha256.txt")
        )
        if not version or not location or not pin:
            return None
        if (location / "Munshi.exe").resolve() != Path(sys.executable).resolve():
            return None
        cache = data_dir / "updates"
        return cls(window, cache, version, pin, load_settings, prepare_exit, is_busy, quit_app,
                   discover=lambda current: discover_offer(current, pin, cache),
                   discover_models=lambda current: discover_compatible_offer(current, pin, cache),
                   model_store=ModelStore(data_dir / "models"), model_plan=installed_plan(),
                   restart_app=restart_app)

    def __init__(self, window, cache, version, pin, load_settings, prepare_exit, is_busy, quit_app,
                 *, discover=latest_release, download=download_installer, verify=verify_installer,
                 start_installer=subprocess.Popen, model_store=None, model_plan=None,
                 restart_app=None, discover_models=None):
        super().__init__(window)
        self.window = window
        self.cache, self.version, self.pin = cache, version, pin
        self._load_settings = load_settings
        self._prepare_exit = prepare_exit
        self._is_busy = is_busy
        self._quit = quit_app
        self._discover, self._download, self._verify = discover, download, verify
        self._start_installer = start_installer
        self._discover_models = discover_models
        self.model_plan = model_plan
        self.model_offer = None
        self.model_error = False
        self.model_restart_needed = False
        self._model_store = model_store
        self._restart = restart_app
        self._installer_release = None
        self._models_ready = False
        self._stop = Event()
        self._download_cancel = Event()
        self._automatic_download = False
        self._operation = None
        self._cache_checked = False
        self.release = None
        self.path = None
        self.dialog = None
        self._failed = False
        self._waiting = False
        self._completed.connect(self._finish)
        self._timer = QTimer(self, interval=_CHECK_INTERVAL_MS)
        self._timer.timeout.connect(self.check)
        self._timer.start()
        self._wait = QTimer(self, interval=250)
        self._wait.timeout.connect(self._install_when_idle)
        QTimer.singleShot(8000, self.check)

    def stop(self):
        self._stop.set()
        self._timer.stop()
        self._wait.stop()

    def check(self):
        if self._operation is not None or self._waiting:
            return
        if not self._cache_checked:
            self._cache_checked = True
            self._run("cache", lambda: cached_installer(self.version, self.cache, self.pin, verify=self._verify))
        else:
            self._run("check", self._check_releases)

    def _check_releases(self):
        update = self._discover(self.version)
        compatible = None
        if isinstance(update, ReleaseOffer) and update.version == self.version:
            compatible = update
        elif self.model_plan is not None and self._discover_models is not None:
            try:
                compatible = self._discover_models(self.version)
            except Exception as error:
                _LOGGER.warning("Compatible model catalog check failed: %s", error)
        return update, compatible

    def retry_retired_cleanup(self):
        self._model_store.retire(self.model_plan, legacy_root=bundled_model_directory("dekho"))

    def model_state(self, model_id):
        current = self.model_plan.by_id(model_id)
        offered = self.model_offer.plan.by_id(model_id) if self.model_offer else None
        present = current is not None and self._model_store.has_files(current)
        current_release = self.model_offer and self.model_offer.plan.sequence >= self.model_plan.sequence
        return present, bool(current_release and offered is not None and (not present or current != offered))

    def download_model(self, model_id):
        if (self._operation or self._waiting or not self.model_offer or not self.model_plan
                or not self.model_state(model_id)[1]):
            return
        offer, plan = self.model_offer, self.model_plan

        def work():
            pack = stage_pack(offer, model_id, self._model_store, self.cache, self._stop.is_set)
            packs = tuple(item for item in plan.packs if item.model_id != model_id) + (pack,)
            retired = tuple(item for item in plan.retired if item != model_id)
            selected = replace(plan, packs=packs, retired=retired)
            self._model_store.activate(selected)
            return selected

        self.model_error = False
        self._run("model-download", work)

    def remove_model(self, model_id):
        if self._operation or self._waiting or model_id in REQUIRED or self._is_busy():
            return
        self.model_error = False
        self._run("model-remove", lambda: self._model_store.remove(model_id))

    @property
    def model_controls_busy(self):
        return self._operation is not None or self._waiting

    def preference_changed(self, enabled):
        if not enabled and self._automatic_download:
            self._download_cancel.set()
        if enabled and not self._operation and self.release and not self.path and not self._models_ready:
            self._begin_download(automatic=True)

    def _run(self, operation, work):
        self._operation = operation
        self._render()
        self.models_changed.emit()

        def run():
            try:
                value, error = work(), None
            except Exception as exc:
                value, error = None, exc
            if not self._stop.is_set():
                self._completed.emit(operation, value, error)

        Thread(target=run, daemon=True, name=f"munshi-update-{operation}").start()

    def _finish(self, operation, value, error):
        if self._stop.is_set():
            return
        self._operation = None
        self._automatic_download = False
        if error is not None:
            _LOGGER.warning("Update %s failed: %s", operation, error)
            if operation == "verify":
                self.path = None
                self._models_ready = False
            if operation.startswith("model-") or operation == "check":
                self.model_error = True
            self._failed = operation != "check" and not self._download_cancel.is_set()
        elif operation == "check":
            self.model_error = False
            value, compatible = value
            if isinstance(compatible, ReleaseOffer) and compatible.version == self.version:
                if self.model_offer is None or compatible.plan.sequence >= self.model_offer.plan.sequence:
                    self.model_offer = compatible
            if isinstance(value, ReleaseOffer) and value.version == self.version:
                if self.model_plan is None or value.plan.sequence <= self.model_plan.sequence:
                    value = None
            if (isinstance(value, ReleaseOffer) and self.path is not None
                    and self._installer_release in (value.slim, value.full)):
                self.release = value
            if value != self.release:
                self.path = None
                self._installer_release = None
                self._models_ready = False
                self._failed = False
            self.release = value
            if self.release and not self.path and not self._models_ready:
                if isinstance(self.release, ReleaseOffer):
                    if self._load_settings().auto_download_updates:
                        self._begin_download(automatic=True)
                elif (self.cache / self.release.name).is_file():
                    release = self.release
                    path = self.cache / release.name
                    def reuse():
                        self._verify(path, release, self.pin)
                        return path
                    self._run("reuse", reuse)
                elif self._load_settings().auto_download_updates:
                    self._begin_download(automatic=True)
        elif operation == "download":
            self._installer_release, self.path = value
            self._models_ready = self._installer_release is None
            self._failed = False
        elif operation == "reuse":
            self.path = value
            self._installer_release = self.release
            self._failed = False
        elif operation.startswith("model-"):
            if operation == "model-download":
                self.model_plan = value
            self._models_ready = False
            self.model_restart_needed = True
        elif operation == "verify" and self.dialog is not None:
            self._waiting = True
            self._wait.start()
            self._install_when_idle()
        if operation == "cache":
            if error is None and value is not None:
                self.release, self.path = value
                self._installer_release = self.release
            self._render()
            self.check()
            return
        if operation == "reuse" and error is not None and self._load_settings().auto_download_updates:
            self._begin_download(automatic=True)
        self._render()
        self.models_changed.emit()

    def _begin_download(self, *, automatic=False):
        if not self.release or self._operation:
            return
        release = self.release
        self._download_cancel.clear()
        self._automatic_download = automatic
        self._failed = False
        def cancelled():
            return self._stop.is_set() or self._download_cancel.is_set()

        def work():
            installer = release
            if isinstance(release, ReleaseOffer):
                installer = stage_offer(release, self._model_store, self.cache, cancelled,
                                        legacy_models=self.model_plan is None)
            if installer is None:
                return None, None
            return installer, self._download(installer, self.cache, self.pin, cancelled=cancelled)

        self._run("download", work)

    def open_dialog(self):
        if not self.release:
            return
        if self.dialog is not None:
            self.dialog.raise_()
            return
        from desktop_agent.ui.update_dialog import UpdateCard, UpdateDialog

        card = UpdateCard(dark=self.window._dark)
        dialog = UpdateDialog(card, centered=True, movable=True)
        self.dialog = dialog
        card.confirm.clicked.connect(self._confirm)
        dialog.finished.connect(self._dismiss)
        self._render()
        dialog.open()

    def _dismiss(self, _result):
        self._waiting = False
        self._wait.stop()
        dialog, self.dialog = self.dialog, None
        if dialog is not None:
            dialog.deleteLater()

    def _confirm(self):
        if self._operation or self._waiting or not self.release:
            return
        if self._models_ready:
            plan = self.release.plan
            def verify_models():
                for pack in plan.packs:
                    selected = pack.model_id in REQUIRED or self._model_store.has_model(pack.model_id)
                    if selected and not self._model_store.valid(pack):
                        raise ValueError("A staged model is missing or damaged")
            self._run("verify", verify_models)
        elif self.path is None:
            self._begin_download()
        else:
            path, release = self.path, self._installer_release or self.release
            self._run("verify", lambda: self._verify(path, release, self.pin))

    def _install_when_idle(self):
        if self._is_busy():
            return
        self._waiting = False
        self._wait.stop()
        if not self._prepare_exit():
            self._render()
            return
        try:
            if self._models_ready:
                self._model_store.activate(self.release.plan, verify_required=False)
                self._restart()
            else:
                self._start_installer([str(self.path), "--update-from", self.version], cwd=self.cache)
        except (OSError, ValueError):
            self.window._exit_requested = False
            self.window.restore_from_tray()
            self._failed = True
            self._render()
            return
        self._quit()

    def _render(self):
        button = self.window._title_bar.update_button
        available = self.release is not None
        button.setVisible(available)
        tray = getattr(self.window, "_system_tray", None)
        ready = self.path is not None or self._models_ready
        label = translate("Restart to update" if ready else "Munshi update available")
        if available:
            button.setToolTip(label)
            button.setAccessibleName(label)
        if tray is not None:
            tray.update_action.setText(label)
            tray.update_action.setVisible(available)
        if self.dialog is None or not available:
            return
        card = self.dialog.content
        card.set_version(self.release.version)
        if self._waiting:
            detail = translate("Waiting for the current task to finish.")
        elif self._operation == "verify":
            detail = translate("Verifying the update…")
        elif self._operation in {"download", "reuse"}:
            detail = translate("Downloading the update…")
        elif self._failed:
            detail = translate("Could not prepare the update. Try again.")
        elif ready:
            detail = translate("The update is ready. Munshi will reopen after installing it.")
        else:
            detail = translate("Download the update to install it.")
        card.detail.setText(detail)
        card.progress.setVisible(self._waiting or self._operation is not None)
        card.confirm.setText(translate("Restart to update" if ready else "Download"))
        card.confirm.setEnabled(not self._operation and not self._waiting)
