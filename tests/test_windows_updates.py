"""Exercise the Windows updater against a mock GitHub release and isolated install."""

from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from desktop_agent.infrastructure.update_download import (
    UpdateError, cached_installer, download_installer, latest_release, verify_authenticode, verify_installer,
)
from desktop_agent.ui.update_controller import UpdateController

app = QApplication.instance() or QApplication([])

_PAYLOAD = b"mock signed Munshi setup"
_NAME = "Munshi-Setup-0.1.1-win-x64.exe"
_URL = "https://github.com/ItisShikhar/munshi/releases/download/v0.1.1/" + _NAME
_PIN = "c" * 64


def mock_release(*, prerelease=False):
    return {
        "tag_name": "v0.1.1", "draft": False, "prerelease": prerelease,
        "assets": [{
            "state": "uploaded", "name": _NAME, "browser_download_url": _URL,
            "size": len(_PAYLOAD), "digest": "sha256:" + hashlib.sha256(_PAYLOAD).hexdigest(),
        }],
    }


def discover(current):
    return latest_release(current, open_url=lambda _: io.BytesIO(json.dumps(mock_release()).encode()))


def wait_until(condition, timeout=4000):
    for _ in range(timeout // 20):
        if condition():
            return
        QTest.qWait(20)
    raise AssertionError("Timed out waiting for the mock update")


class ReleaseTests(unittest.TestCase):
    def test_ignore_prerelease_current_release_or_wrong_asset(self):
        self.assertIsNone(discover("0.1.1"))
        self.assertIsNone(latest_release("0.1.0", open_url=lambda _: io.BytesIO(
            json.dumps(mock_release(prerelease=True)).encode()
        )))
        metadata = mock_release()
        metadata["assets"][0]["browser_download_url"] = "https://example.com/" + _NAME
        with self.assertRaises(UpdateError):
            latest_release("0.1.0", open_url=lambda _: io.BytesIO(json.dumps(metadata).encode()))

    def test_bad_signature_or_hash_never_reaches_ready_cache(self):
        release = discover("0.1.0")
        with TemporaryDirectory() as folder:
            cache = Path(folder)
            for candidate, signer in [
                (release, Mock(side_effect=UpdateError("Wrong signer"))),
                (replace(release, sha256="0" * 64), Mock()),
            ]:
                with self.assertRaises(UpdateError):
                    download_installer(candidate, cache, _PIN, open_url=lambda _: io.BytesIO(_PAYLOAD),
                                       verify_signature=signer)
                self.assertEqual(list(cache.iterdir()), [])

    def test_download_stays_ready_offline_and_is_reverified(self):
        release = discover("0.1.0")
        with TemporaryDirectory() as folder:
            cache = Path(folder)
            signature = Mock()
            path = download_installer(release, cache, _PIN, open_url=lambda _: io.BytesIO(_PAYLOAD),
                                      verify_signature=signature)
            def verify(path, release, pin):
                verify_installer(path, release, pin, verify_signature=signature)
            self.assertEqual(cached_installer("0.1.0", cache, _PIN, verify=verify), (release, path))
            self.assertEqual(signature.call_count, 2)
            self.assertIsNone(cached_installer("0.1.1", cache, _PIN, verify=verify))
            path.write_bytes(b"!" * len(_PAYLOAD))
            self.assertIsNone(cached_installer("0.1.0", cache, _PIN, verify=verify))

    @unittest.skipUnless(os.name == "nt", "Windows Authenticode")
    def test_windows_rejects_unsigned_installer(self):
        with TemporaryDirectory() as folder:
            executable = Path(folder) / "unsigned.exe"
            executable.write_bytes(_PAYLOAD)
            with self.assertRaises(UpdateError):
                verify_authenticode(executable, _PIN)


class UpdateFlowTests(unittest.TestCase):
    def test_manual_download_waits_for_current_task_and_hands_off(self):
        self.exercise_update(auto=False)

    def test_automatic_download_is_ready_without_opening_dialog(self):
        self.exercise_update(auto=True)

    def exercise_update(self, *, auto):
        with TemporaryDirectory() as folder:
            cache = Path(folder)
            available = SimpleNamespace(auto_download_updates=auto)
            window = QWidget()
            window._title_bar = SimpleNamespace(update_button=QPushButton(window))
            window._dark = True
            busy = Mock(return_value=True)
            prepare_exit, quit_app, launch = Mock(return_value=True), Mock(), Mock()
            signature = Mock()

            def download(release, directory, pin, *, cancelled):
                return download_installer(release, directory, pin, verify_signature=signature,
                                          open_url=lambda _: io.BytesIO(_PAYLOAD), cancelled=cancelled)

            def verify(path, release, pin):
                verify_installer(path, release, pin, verify_signature=signature)

            controller = UpdateController(window, cache, "0.1.0", _PIN, lambda: available,
                                          prepare_exit, busy, quit_app, discover=discover,
                                          download=download, verify=verify, start_installer=launch)
            try:
                controller.check()
                wait_until(lambda: controller.release is not None)
                if auto:
                    wait_until(lambda: controller.path is not None)
                    self.assertIsNone(controller.dialog)
                else:
                    self.assertIsNone(controller.path)
                    self.assertFalse((cache / _NAME).exists())
                    controller.open_dialog()
                    self.assertTrue(controller.dialog.content.confirm.isEnabled())
                    controller.dialog.content.confirm.click()
                    wait_until(lambda: controller.path is not None)
                controller.open_dialog()
                controller.dialog.content.confirm.click()
                wait_until(lambda: controller._waiting)
                launch.assert_not_called()
                busy.return_value = False
                wait_until(lambda: launch.called)
                prepare_exit.assert_called_once()
                launch.assert_called_once_with([str(cache / _NAME), "--update-from", "0.1.0"], cwd=cache)
                quit_app.assert_called_once()
                self.assertEqual(signature.call_count, 2)
            finally:
                controller.stop()
                if controller.dialog:
                    controller.dialog.close()
                window.close()

    @unittest.skipUnless(os.name == "nt", "Windows installer")
    def test_detached_updater_reopens_expected_install_on_success(self):
        from scripts.installer import setup_entry

        with TemporaryDirectory() as folder:
            root = Path(folder)
            destination = root / "Custom Munshi"
            destination.mkdir()
            registered = ["0.1.0", destination]
            launch = Mock()

            def install(worker):
                self.assertEqual(worker.update_from, "0.1.0")
                self.assertEqual(worker.destination, destination)
                self.assertEqual(worker.payload, root / "MunshiInstall.exe")
                (destination / "Munshi.exe").write_bytes(b"mock installed application")
                registered[0] = worker.version

            with patch.object(setup_entry, "existing_installation", side_effect=lambda: tuple(registered)), \
                 patch.object(setup_entry, "settings_file_path", return_value=root / "state" / "settings.json"), \
                 patch.object(setup_entry._InstallWorker, "_install", install):
                result = setup_entry.run_update(root, "0.1.1", "0.1.0", dark=True, launch=launch)
            self.assertEqual(result, 0)
            self.assertEqual(registered[0], "0.1.1")
            launch.assert_called_once_with([str(destination / "Munshi.exe")], cwd=destination)

    @unittest.skipUnless(os.name == "nt", "Windows installer")
    def test_backend_uses_existing_path_and_rejects_unverified_install(self):
        from PySide6.QtCore import QProcess
        from scripts.installer import setup_entry

        with TemporaryDirectory() as folder:
            root = Path(folder)
            destination = root / "Custom Munshi"
            destination.mkdir()
            (destination / "Munshi.exe").touch()
            payload = root / "MunshiInstall.exe"
            process = Mock()
            process.waitForStarted.return_value = True
            process.waitForFinished.return_value = True
            process.exitStatus.return_value = QProcess.ExitStatus.NormalExit
            process.exitCode.return_value = 0
            worker = setup_entry._InstallWorker(payload, "0.1.1", destination, root / "data",
                                                check_empty=False, update_from="0.1.0", parent=None)
            process_class = Mock(return_value=process)
            process_class.ExitStatus = QProcess.ExitStatus
            process_class.ProcessState = QProcess.ProcessState
            with patch.object(setup_entry, "QProcess", process_class), \
                 patch.object(setup_entry, "existing_installation", side_effect=[
                     ("0.1.0", destination), ("0.1.0", destination),
                 ]):
                worker.run()
            command, args = process.start.call_args.args
            self.assertEqual(command, str(payload))
            self.assertIn("/VERYSILENT", args)
            self.assertIn(f"/DIR={destination}", args)
            self.assertIn("Could not verify", worker.error)
