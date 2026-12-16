"""Request administrator privileges through the standard Windows UAC prompt."""

import ctypes
import os
import subprocess
import sys
from pathlib import Path


def ensure_elevated() -> bool:
    """Return True when running elevated; otherwise start an elevated copy and return False."""
    if os.environ.get("MUNSHI_NO_ELEVATION") == "1":
        return True
    if os.name != "nt":
        return True
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.IsUserAnAdmin.argtypes = ()
    shell.IsUserAnAdmin.restype = ctypes.c_int
    if shell.IsUserAnAdmin():
        return True

    shell.ShellExecuteW.argtypes = (
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    )
    shell.ShellExecuteW.restype = ctypes.c_void_p
    arguments = (
        sys.argv[1:] if getattr(sys, "frozen", False) else ["-m", "desktop_agent", *sys.argv[1:]]
    )
    result = shell.ShellExecuteW(
        None,
        "runas",
        sys.executable,
        subprocess.list2cmdline(arguments),
        str(Path.cwd()),
        1,
    )
    if not result or result <= 32:
        raise OSError(
            ctypes.get_last_error(),
            "Administrator access was not granted or Munshi could not start.",
        )
    return False
