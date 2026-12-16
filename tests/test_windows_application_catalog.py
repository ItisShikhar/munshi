"""Check Windows catalog identity, cache retention, and pre-launch validation."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.application.errors import WindowActivationError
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
