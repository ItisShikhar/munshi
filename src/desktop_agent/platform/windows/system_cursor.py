"""Temporarily apply Munshi's glowing cursor to Windows system cursor slots."""

import atexit
import ctypes
import os
import struct
import tempfile
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRadialGradient


class WindowsSystemCursor:
    """Install a glowing pointer in the system cursor slots used by Munshi."""

    _IMAGE_CURSOR = 2
    _LR_LOADFROMFILE = 0x0010
    _SPI_SETCURSORS = 0x0057
    _CURSOR_IDS = (32512, 32649)  # OCR_NORMAL, OCR_HAND
    _CURSOR_SIZE = 64
    _HOTSPOT = (18, 18)
    _IMAGE_HOTSPOT = (3, 3)
    _GLOW_CENTER = (27, 27)
    _POINTER_IMAGE = (
        Path(__file__).resolve().parents[2] / "assets" / "cursors" / "glowing_pointer.png"
    )

    def __init__(self) -> None:
        self._installed = False
        self._user32 = None
        atexit.register(self.restore)
        if os.name == "nt":
            self._user32 = ctypes.WinDLL("user32", use_last_error=True)
            self._load_image = self._user32.LoadImageW
            self._load_image.argtypes = (
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_uint,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            )
            self._load_image.restype = ctypes.c_void_p
            self._set_system_cursor = self._user32.SetSystemCursor
            self._set_system_cursor.argtypes = (ctypes.c_void_p, ctypes.c_uint)
            self._set_system_cursor.restype = ctypes.c_int
            self._destroy_cursor = self._user32.DestroyCursor
            self._destroy_cursor.argtypes = (ctypes.c_void_p,)
            self._destroy_cursor.restype = ctypes.c_int
            self._system_parameters_info = self._user32.SystemParametersInfoW
            self._system_parameters_info.argtypes = (
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.c_uint,
            )
            self._system_parameters_info.restype = ctypes.c_int

    def install(self) -> bool:
        """Apply the glowing pointer to the normal and hand system cursors."""
        if self._installed:
            return True
        if self._user32 is None:
            return False

        cursor_file = None
        try:
            cursor_bytes = self._build_cursor_file()
            with tempfile.NamedTemporaryFile(suffix=".cur", delete=False) as stream:
                cursor_file = stream.name
                stream.write(cursor_bytes)

            for cursor_id in self._CURSOR_IDS:
                handle = self._load_image(
                    None,
                    cursor_file,
                    self._IMAGE_CURSOR,
                    0,
                    0,
                    self._LR_LOADFROMFILE,
                )
                if not handle:
                    raise OSError(ctypes.get_last_error(), "LoadImageW failed")
                ctypes.set_last_error(0)
                if not self._set_system_cursor(handle, cursor_id):
                    self._destroy_cursor(handle)
                    raise OSError(ctypes.get_last_error(), "SetSystemCursor failed")
                self._installed = True
            return True
        except (OSError, RuntimeError, ValueError):
            self.restore()
            return False
        finally:
            if cursor_file is not None:
                try:
                    os.unlink(cursor_file)
                except OSError:
                    pass

    def restore(self) -> bool:
        """Reload the user's saved system cursor scheme after Munshi's action."""
        if self._user32 is None or not self._installed:
            return True
        ctypes.set_last_error(0)
        restored = bool(self._system_parameters_info(self._SPI_SETCURSORS, 0, None, 0))
        if restored:
            self._installed = False
        return restored

    @classmethod
    def _build_cursor_file(cls) -> bytes:
        """Draw the glow and pointer into a 32-bit Windows CUR resource."""
        pointer = QImage(str(cls._POINTER_IMAGE))
        if pointer.isNull():
            raise ValueError("Glowing pointer image is missing or invalid")
        size = cls._CURSOR_SIZE
        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        glow = QRadialGradient(QPointF(*cls._GLOW_CENTER), 25)
        glow.setColorAt(0, QColor(79, 124, 255, 100))
        glow.setColorAt(0.5, QColor(79, 124, 255, 45))
        glow.setColorAt(1, QColor(79, 124, 255, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QRectF(2, 2, 50, 50))
        painter.drawImage(
            QPoint(
                cls._HOTSPOT[0] - cls._IMAGE_HOTSPOT[0],
                cls._HOTSPOT[1] - cls._IMAGE_HOTSPOT[1],
            ),
            pointer,
        )
        painter.end()

        xor_bitmap = bytearray()
        and_stride = ((size + 31) // 32) * 4
        and_bitmap = bytearray(and_stride * size)
        for y in range(size - 1, -1, -1):
            for x in range(size):
                argb = image.pixel(x, y)
                alpha = (argb >> 24) & 0xFF
                red = (argb >> 16) & 0xFF
                green = (argb >> 8) & 0xFF
                blue = argb & 0xFF
                xor_bitmap.extend((blue, green, red, alpha))
                if alpha == 0:
                    mask_y = size - 1 - y
                    and_bitmap[mask_y * and_stride + (x // 8)] |= 1 << (7 - x % 8)

        hotspot_x, hotspot_y = cls._HOTSPOT
        bitmap_info = struct.pack(
            "<IIIHHIIIIII",
            40,
            size,
            size * 2,
            1,
            32,
            0,
            len(xor_bitmap) + len(and_bitmap),
            0,
            0,
            0,
            0,
        )
        image_data = bitmap_info + xor_bitmap + and_bitmap
        directory = struct.pack("<HHH", 0, 2, 1)
        entry = struct.pack(
            "<BBBBHHII",
            size,
            size,
            0,
            0,
            hotspot_x,
            hotspot_y,
            len(image_data),
            22,
        )
        return directory + entry + image_data
