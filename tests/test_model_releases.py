"""Mock signed releases and model-store transactions."""

import base64
from dataclasses import asdict, replace
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from unittest.mock import patch
from zipfile import ZipFile

from desktop_agent.infrastructure.model_packs import MODEL_FILES, ModelPack, ModelPlan, ModelStore
from desktop_agent.infrastructure.model_releases import discover_offer, stage_offer, stage_pack
from desktop_agent.infrastructure.release_signing import MANIFEST_NAME, SIGNING_CONTEXT
from desktop_agent.infrastructure.update_download import (
    _REPOSITORY, UpdateError, cached_installer, download_installer, verify_installer,
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def make_pack(model_id, revision):
    output = io.BytesIO()
    with ZipFile(output, "w") as archive:
        files = {}
        for name in MODEL_FILES[model_id]:
            content = f"{model_id}/{name}/{revision}".encode()
            files[name] = sha(content)
            archive.writestr(name, content)
    data = output.getvalue()
    return ModelPack(model_id, revision, files, len(data), sha(data)), data


class ModelReleaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.store = ModelStore(self.root / "models")
        self.cache = self.root / "downloads"
        self.old_packs = [make_pack(model, "1" * 16) for model in MODEL_FILES]
        self.old = ModelPlan("1.0.0", 0, tuple(model for model, _ in self.old_packs))
        self.urls = []

    def install_old(self):
        for pack, data in self.old_packs:
            archive = self.root / pack.name
            archive.write_bytes(data)
            self.store.stage(archive, pack)

    def mock_release(self, plan, packs, *, model_only=False, key=None):
        tag = f"v{plan.app_version}"
        if model_only:
            tag += f"-models.{plan.sequence}"
        prefix = f"https://github.com/{_REPOSITORY}/releases/download/{tag}/"
        assets = {pack.name: content for pack, content in packs}
        installers = {}
        if not model_only:
            for suffix in ("", "-slim"):
                name = f"Munshi-Setup-{plan.app_version}-win-x64{suffix}.exe"
                installers[name] = f"mock installer {suffix}".encode()
        assets.update(installers)
        manifest = {"schema": 1, "tag": tag, "models": asdict(plan), "installers": [
            {"name": name, "size": len(data), "sha256": sha(data)} for name, data in installers.items()
        ]}
        payload = json.dumps(manifest).encode("utf-8")
        if key is None:
            assets["munshi_release_manifest.ps1"] = (
                b"# MUNSHI-RELEASE " + base64.b64encode(payload) + b"\r\n"
            )
        else:
            envelope = {
                "payload": base64.b64encode(payload).decode("ascii"),
                "signature": base64.b64encode(key.sign(SIGNING_CONTEXT + payload)).decode("ascii"),
            }
            assets[MANIFEST_NAME] = json.dumps(envelope).encode("ascii")
        self.release = {"tag_name": tag, "assets": [
            {"name": name, "state": "uploaded", "browser_download_url": prefix + name,
             "size": len(data), "digest": f"sha256:{sha(data)}"} for name, data in assets.items()
        ]}
        self.assets = {prefix + name: data for name, data in assets.items()}

    def opened(self, url):
        self.urls.append(url)
        if "/releases/latest" in url:
            return io.BytesIO(json.dumps(self.release).encode())
        return io.BytesIO(self.assets[url])

    def offer(self, verify=None):
        checked = []
        def signature(path, pin):
            self.assertEqual(path.suffix, ".ps1")
            self.assertEqual(pin, "pin")
            checked.append(path)
        offer = discover_offer("1.0.0", "pin", self.cache, open_url=self.opened,
                               verify=verify or (lambda path, asset, pin: verify_installer(
                                   path, asset, pin, verify_signature=signature)))
        if verify is None:
            self.assertEqual(len(checked), 1)
        return offer

    def stage(self, offer):
        real_stage = stage_pack
        def with_mock(offer, model_id, store, cache, cancelled):
            return real_stage(offer, model_id, store, cache, cancelled, open_url=self.opened)
        with patch("desktop_agent.infrastructure.model_releases.stage_pack", with_mock):
            return stage_offer(offer, self.store, self.cache, lambda: False)

    def next_release(self, version="1.0.1"):
        edited = make_pack("dekho", "2" * 16)
        packs = [entry for entry in self.old_packs if entry[0].model_id not in {"dekho", "ui_tag"}]
        packs.append(edited)
        plan = ModelPlan(version, 1, tuple(pack for pack, _ in packs), ("ui_tag",))
        self.mock_release(plan, packs, model_only=version == "1.0.0")
        return plan, edited[0]

    def test_app_update_fetches_only_changed_model_and_selects_slim(self):
        self.install_old()
        plan, changed = self.next_release()
        installer = self.stage(self.offer())
        self.assertTrue(installer.name.endswith("-slim.exe"))
        self.assertEqual([url for url in self.urls if url.endswith(".zip")],
                         [url for url in self.assets if url.endswith(changed.name)])
        self.assertTrue(self.store.valid(self.old.by_id("dekho")))
        self.assertTrue(self.store.has_model("ui_tag"))
        self.store.retire(plan)
        self.assertFalse(self.store.has_model("ui_tag"))
        self.assertTrue(self.store.valid(changed))

    def test_model_only_update_and_optional_removal(self):
        self.install_old()
        self.store.remove("dekho")
        plan, changed = self.next_release("1.0.0")
        offer = self.offer()
        self.assertIsNone(self.stage(offer))
        self.assertFalse(any(url.endswith(".zip") for url in self.urls))
        stage_pack(offer, "dekho", self.store, self.cache, open_url=self.opened)
        self.store.activate(plan)
        self.assertEqual(self.store.active_plan(self.old), plan)
        self.assertTrue(self.store.valid(changed))
        with self.assertRaises(ValueError):
            self.store.remove("local_intent")

    def test_bad_archive_preserves_current_model_and_retired_files(self):
        self.install_old()
        _, changed = self.next_release()
        offer = self.offer()
        asset = offer.packs["dekho"]
        self.assets[asset.url] = b"!" * asset.size
        with self.assertRaises(ValueError):
            self.stage(offer)
        self.assertTrue(self.store.valid(self.old.by_id("dekho")))
        self.assertTrue(self.store.has_model("ui_tag"))
        self.assertFalse(self.store.has_files(changed))
        self.assertEqual(self.store.active_plan(self.old), self.old)

    def test_wrong_manifest_signer_is_rejected(self):
        self.next_release()
        def reject(*_):
            raise UpdateError("wrong publisher")
        with self.assertRaises(UpdateError):
            self.offer(verify=reject)
        self.assertFalse(any(url.endswith(".zip") for url in self.urls))

    def test_unsigned_installer_auto_downloads_and_launches_from_signed_mock_release(self):
        from PySide6.QtWidgets import QPushButton, QWidget
        from desktop_agent.ui.update_controller import UpdateController
        from test_windows_updates import wait_until

        self.install_old()
        signing_key = Ed25519PrivateKey.generate()
        public_key = signing_key.public_key().public_bytes_raw()
        changed = make_pack("dekho", "3" * 16)
        packs = [entry for entry in self.old_packs if entry[0].model_id != "dekho"] + [changed]
        plan = ModelPlan("1.0.1", 0, tuple(pack for pack, _ in packs))
        self.mock_release(plan, packs, key=signing_key)
        window = QWidget()
        window._title_bar = unittest.mock.Mock(update_button=QPushButton(window))
        window._dark = True
        launch = unittest.mock.Mock()
        quit_app = unittest.mock.Mock()

        def discover(current):
            return discover_offer(current, public_key, self.cache, open_url=self.opened)

        def download(release, cache, pin, *, cancelled):
            return download_installer(release, cache, pin, open_url=self.opened, cancelled=cancelled)

        def mock_stage(offer, store, cache, cancelled, **options):
            with patch("desktop_agent.infrastructure.model_releases.stage_pack",
                       side_effect=lambda offer, model_id, store, cache, cancelled: stage_pack(
                           offer, model_id, store, cache, cancelled, open_url=self.opened)):
                return stage_offer(offer, store, cache, cancelled, **options)

        settings = unittest.mock.Mock(auto_download_updates=True)
        controller = UpdateController(window, self.cache, "1.0.0", public_key, lambda: settings,
                                      lambda: True, lambda: False, quit_app, discover=discover,
                                      download=download, start_installer=launch,
                                      model_store=self.store, model_plan=self.old)
        try:
            with patch("desktop_agent.ui.update_controller.stage_offer", side_effect=mock_stage):
                controller.check()
                wait_until(lambda: controller.path is not None)
            self.assertIsNone(controller.dialog)
            self.assertTrue(controller.path.name.endswith("-slim.exe"))
            self.assertEqual([url for url in self.urls if url.endswith(".zip")],
                             [url for url in self.assets if url.endswith(changed[0].name)])
            self.assertEqual(cached_installer("1.0.0", self.cache, public_key)[1], controller.path)
            controller.open_dialog()
            controller.dialog.content.confirm.click()
            wait_until(lambda: launch.called)
            launch.assert_called_once_with([str(controller.path), "--update-from", "1.0.0"], cwd=self.cache)
            quit_app.assert_called_once()
        finally:
            controller.stop()
            if controller.dialog:
                controller.dialog.close()
            window.close()

    def test_detached_manifest_rejects_wrong_key_and_unsigned_metadata(self):
        signing_key = Ed25519PrivateKey.generate()
        plan = ModelPlan("1.0.1", 0, self.old.packs)
        self.mock_release(plan, self.old_packs, key=signing_key)
        wrong_key = Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        public_key = signing_key.public_key().public_bytes_raw()
        with self.assertRaises(UpdateError):
            discover_offer("1.0.0", wrong_key, self.cache, open_url=self.opened)
        offer = discover_offer("1.0.0", public_key, self.cache, open_url=self.opened)
        forged = replace(offer.slim, sha256=sha(b"untrusted bytes"), size=len(b"untrusted bytes"))
        with self.assertRaises(UpdateError):
            download_installer(forged, self.cache, public_key, open_url=lambda _: io.BytesIO(b"untrusted bytes"))
        self.assertIsNone(cached_installer("1.0.0", self.cache, public_key))
        self.mock_release(plan, self.old_packs)
        with self.assertRaises(UpdateError):
            discover_offer("1.0.0", public_key, self.cache, open_url=self.opened)

    def test_unchanged_models_require_no_download(self):
        self.install_old()
        plan = ModelPlan("1.0.1", 0, self.old.packs)
        self.mock_release(plan, self.old_packs)
        self.assertTrue(self.stage(self.offer()).name.endswith("-slim.exe"))
        self.assertFalse(any(url.endswith(".zip") for url in self.urls))

    def test_installer_requires_pack_before_app_replacement_and_retires_after_success(self):
        from PySide6.QtCore import QProcess
        from scripts.installer import setup_entry

        self.install_old()
        plan, changed = self.next_release()
        bundle = self.root / "bundle"
        bundle.mkdir()
        (bundle / "model_requirements.json").write_text(json.dumps(asdict(plan)), encoding="utf-8")
        destination = self.root / "Installed"
        destination.mkdir()
        (destination / "Munshi.exe").touch()
        install_root = self.root / "application_state"
        install_root.mkdir()
        self.store.root.rename(install_root / "models")
        self.store = ModelStore(install_root / "models")
        process = unittest.mock.Mock()
        process.waitForStarted.return_value = True
        process.waitForFinished.return_value = True
        process.exitStatus.return_value = QProcess.ExitStatus.NormalExit
        process.exitCode.return_value = 0
        process_class = unittest.mock.Mock(return_value=process)
        process_class.ExitStatus = QProcess.ExitStatus
        process_class.ProcessState = QProcess.ProcessState

        def worker():
            return setup_entry._InstallWorker(bundle / "MunshiInstall.exe", "1.0.1",
                                              destination, install_root, check_empty=False,
                                              parent=None, update_from="1.0.0")

        with patch.object(setup_entry, "QProcess", process_class), patch.object(
            setup_entry, "existing_installation", return_value=("1.0.0", destination),
        ):
            rejected = worker()
            rejected.run()
            self.assertIn("Use the full Munshi installer", rejected.error)
            process.start.assert_not_called()

        archive_dir = bundle / "model_packs"
        archive_dir.mkdir()
        archive = archive_dir / changed.name
        archive.write_bytes(next(content for url, content in self.assets.items() if url.endswith(changed.name)))
        with patch.object(setup_entry, "QProcess", process_class), patch.object(
            setup_entry, "existing_installation", return_value=("1.0.0", destination),
        ):
            unverified = worker()
            unverified.run()
            self.assertIn("Could not verify", unverified.error)
            self.assertTrue(self.store.has_model("ui_tag"))
            self.assertTrue(self.store.valid(self.old.by_id("dekho")))
        archive.unlink()

        with patch.object(setup_entry, "QProcess", process_class), patch.object(
            setup_entry, "existing_installation", side_effect=[("1.0.0", destination), ("1.0.1", destination)],
        ):
            verified = worker()
            verified.run()
        self.assertEqual(verified.error, "")
        self.assertFalse(self.store.has_model("ui_tag"))
        self.assertTrue(self.store.valid(changed))

    def test_model_only_update_runs_through_controller_and_requests_restart(self):
        from PySide6.QtWidgets import QPushButton, QWidget
        from desktop_agent.ui.update_controller import UpdateController
        from test_windows_updates import wait_until

        self.install_old()
        plan, changed = self.next_release("1.0.0")
        offer = self.offer()
        window = QWidget()
        window._title_bar = unittest.mock.Mock(update_button=QPushButton(window))
        window._dark = True
        settings = unittest.mock.Mock(auto_download_updates=True)
        restart, launch, quit_app = (unittest.mock.Mock() for _ in range(3))
        busy = unittest.mock.Mock(return_value=True)
        controller = UpdateController(
            window, self.cache, "1.0.0", "pin", lambda: settings,
            lambda: True, busy, quit_app, discover=lambda _: offer,
            start_installer=launch, model_store=self.store, model_plan=self.old,
            restart_app=restart,
        )
        try:
            with patch("desktop_agent.ui.update_controller.stage_offer",
                       side_effect=lambda *_args, **_kwargs: self.stage(offer)):
                controller.check()
                wait_until(lambda: controller._models_ready)
            self.assertTrue(self.store.valid(changed))
            self.assertEqual(self.store.active_plan(self.old), self.old)
            controller.open_dialog()
            controller.dialog.content.confirm.click()
            wait_until(lambda: controller._waiting)
            restart.assert_not_called()
            busy.return_value = False
            wait_until(lambda: restart.called)
            self.assertEqual(self.store.active_plan(self.old), plan)
            launch.assert_not_called()
            quit_app.assert_called_once()
        finally:
            controller.stop()
            if controller.dialog:
                controller.dialog.close()
            window.close()
