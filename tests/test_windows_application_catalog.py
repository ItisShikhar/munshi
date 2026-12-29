"""Check Windows catalog identity, cache retention, and pre-launch validation."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.application.desktop_action_service import DesktopActionService
from desktop_agent.application.errors import WindowActivationError
from desktop_agent.application.local_intent import IntentPrediction
from desktop_agent.domain.voice_request import explicit_local_command
from desktop_agent.platform.windows.application_catalog import (
    ApplicationLaunchTarget,
    WindowsApplicationCatalog,
)
from desktop_agent.platform.windows.window_manager import WindowsWindowManager


class WindowsApplicationCatalogTests(unittest.TestCase):


    def test_same_display_names_for_distinct_targets_require_disambiguation(self):
        catalog = WindowsApplicationCatalog(discover=False)
        catalog._build_index(
            [
                ApplicationLaunchTarget(
                    "Editor", "shortcut", r"C:\Start\Editor.lnk", r"C:\Apps\Editor.exe", "--safe"
                ),
                ApplicationLaunchTarget(
                    "Editor",
                    "shortcut",
                    r"C:\Shared\Editor.lnk",
                    r"C:\Apps\Editor.exe",
                    "--private",
                ),
            ]
        )

        self.assertIsNone(catalog.resolve("Editor"))
        self.assertTrue(catalog.has_ambiguous_name("Editor"))
        self.assertEqual(len(catalog.application_names), 2)
        self.assertEqual(
            {catalog.resolve(name).targets[0].arguments for name in catalog.application_names},
            {"--safe", "--private"},
        )



    def test_phrase_fallback_accepts_app_first_launch_commands(self):
        resolves_app = {"paint", "vs code"}.__contains__
        for request, expected in (
            ("paint open", "paint"),
            ("vs code launch please", "vs code"),
            ("paint start.", "paint"),
            ("open paint", "paint"),
        ):
            with self.subTest(request=request):
                command = explicit_local_command(request, resolves_app=resolves_app)
                self.assertIsNotNone(command)
                self.assertEqual((command.action, command.application_reference), ("open_app", expected))
        for request in ("unknown open", "paint open mat karo", "paint open and draw"):
            with self.subTest(request=request):
                self.assertIsNone(explicit_local_command(request, resolves_app=resolves_app))

    def test_semantic_launch_extracts_one_trusted_app_and_abstains_on_other_requests(self):
        catalog = WindowsApplicationCatalog(discover=False)
        catalog._build_index([
            ApplicationLaunchTarget("Paint", "shortcut", r"C:\Start\Paint.lnk", r"C:\Apps\mspaint.exe"),
            ApplicationLaunchTarget("Paint 3D", "shortcut", r"C:\Start\Paint 3D.lnk", r"C:\Apps\paint3d.exe"),
        ])
        manager = WindowsWindowManager.__new__(WindowsWindowManager)
        manager._catalog_lock = threading.RLock()
        manager._application_catalog = catalog
        service = DesktopActionService.__new__(DesktopActionService)
        service._window_manager = manager
        confident = IntentPrediction("open_app", 0.98, 0.95)

        for request, expected in (
            ("Fire up MS Paint", "ms paint"),
            ("Paintを立ち上げて", "paint"),
            ("Launch Paint 3D", "paint 3d"),
            ("Paint khol de yaar", "paint"),
        ):
            with self.subTest(request=request):
                self.assertEqual(service.resolve_predicted_launch(request, confident).application_reference, expected)

        for request in (
            "Paint", "Open Paint and Paint 3D", "Open Paint and draw", "Paint mat kholna",
            "Open paint settings", "Open Paint 2", "Open repaint", r"Open C:\Work\Paint.exe",
        ):
            with self.subTest(request=request):
                self.assertIsNone(service.resolve_predicted_launch(request, confident))
        self.assertIsNone(
            service.resolve_predicted_launch("Fire up Paint", IntentPrediction("open_app", 0.84, 0.75))
        )

    @unittest.skipUnless(os.name == "nt", "Windows shortcut API")
    def test_changed_shortcut_is_rejected_before_dispatch(self):
        import pythoncom
        from win32com.client import Dispatch

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Editor.lnk"
            destination = Path(directory) / "Editor.exe"
            destination.touch()
            pythoncom.CoInitialize()
            try:
                shortcut = Dispatch("WScript.Shell").CreateShortcut(str(path))
                shortcut.TargetPath = str(destination)
                shortcut.Arguments = "--private"
                shortcut.Save()
                del shortcut
            finally:
                pythoncom.CoUninitialize()

            entry = ApplicationLaunchTarget(
                "Editor", "shortcut", str(path), str(destination), "--private"
            )
            self.assertEqual(WindowsApplicationCatalog.revalidate(entry), "resolved")
            catalog = WindowsApplicationCatalog(discover=False)
            catalog._build_index([entry])
            with patch.object(WindowsApplicationCatalog, "load_snapshot", return_value=WindowsApplicationCatalog(discover=False)):
                manager = WindowsWindowManager()
            manager.replace_application_catalog(catalog)
            destination.unlink()

            with patch.object(manager, "_open_start_menu_shortcut") as dispatch:
                with self.assertRaises(WindowActivationError) as error:
                    manager.launch_application("Editor")
                self.assertEqual(error.exception.failure_code, "catalog_launch_target_stale")
                dispatch.assert_not_called()
