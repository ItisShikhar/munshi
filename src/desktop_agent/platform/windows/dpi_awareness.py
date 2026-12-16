"""Set Windows coordinate handling before Qt and desktop adapters initialize."""

import ctypes
import os


def enable_per_monitor_dpi_awareness() -> bool:
    """Use physical desktop coordinates on mixed-scaling Windows displays."""
    if os.name != "nt":
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    try:
        configure = user32.SetProcessDpiAwarenessContext
    except AttributeError:
        return False
    configure.argtypes = (ctypes.c_void_p,)
    configure.restype = wintypes.BOOL
    return bool(configure(ctypes.c_void_p(-4)))
