"""Build Windows Setup wrappers with only their Qt runtime dependencies."""

import os
from pathlib import Path
import re
import sys

from PyInstaller import __main__ as pyinstaller
from PyInstaller.building.api import EXE
from PyInstaller.utils.hooks.qt import QtLibraryInfo


def _append_with_input_cleanup(append_archive, scratch):
    work = Path(scratch).resolve()
    if not re.fullmatch(r"munshi-build-[0-9a-f]{32}", work.name):
        raise ValueError("Expected Munshi's temporary build directory")

    def append_after_cleanup(self, executable, archive):
        archive = Path(archive).resolve()
        if not archive.is_relative_to(work) or archive.suffix != ".pkg":
            raise ValueError("Setup archive was built outside its scratch directory")
        # PyInstaller has completed the CArchive before it copies it into
        # the EXE. The full wrapper is the last consumer of these inputs.
        (work / "MunshiInstall.exe").unlink(missing_ok=True)
        for pack in (work / "model_packs").glob("munshi_model_*.zip"):
            if pack.resolve().parent != work / "model_packs":
                raise ValueError("Unexpected model archive location")
            pack.unlink()
        return append_archive(self, executable, archive)

    return append_after_cleanup


def build():
    collect_qt_binaries = QtLibraryInfo.collect_extra_binaries
    append_archive = EXE._append_data_to_exe

    def collect_setup_qt_binaries(self):
        return [(source, destination) for source, destination in collect_qt_binaries(self)
                if Path(source).name.lower() != "opengl32sw.dll"]

    scratch = os.environ.get("MUNSHI_FULL_SETUP_SCRATCH")
    if scratch:
        EXE._append_data_to_exe = _append_with_input_cleanup(append_archive, scratch)
    QtLibraryInfo.collect_extra_binaries = collect_setup_qt_binaries
    try:
        pyinstaller.run(sys.argv[1:])
    finally:
        QtLibraryInfo.collect_extra_binaries = collect_qt_binaries
        EXE._append_data_to_exe = append_archive


if __name__ == "__main__":
    build()
