"""Windows UI Automation adapter for active-app and bounded system controls."""

import ctypes
import os
import re
import time
import unicodedata
from contextlib import contextmanager
from hashlib import sha256

from desktop_agent.application.usage_context import check_request_cancelled, request_id_context
from desktop_agent.domain.desktop_action import ControlTarget, DesktopObservation, WindowObservation
from desktop_agent.domain.sensitive_text import redact_secrets


class UIAutomationObservationError(RuntimeError):
    """Preserve the failing UIA stage and underlying exception for diagnostics."""

    def __init__(self, stage: str, cause: Exception) -> None:
        super().__init__(str(cause))
        self.stage = stage
        self.original_exception = cause


@contextmanager
def _observation_stage(stage: str):
    try:
        yield
    except UIAutomationObservationError:
        raise
    except Exception as exc:
        raise UIAutomationObservationError(stage, exc) from exc


def _foreground_descendants(window):
    with _observation_stage("foreground_descendants"):
        yield from window.iter_descendants()


def focused_uia_control():
    """Return the actual focused UIA element wrapped by pywinauto."""
    from pywinauto.controls.uiawrapper import UIAWrapper
    from pywinauto.uia_defines import IUIA
    from pywinauto.uia_element_info import UIAElementInfo

    element = IUIA().iuia.GetFocusedElement()
    if element is None:
        raise RuntimeError("No focused UI Automation element is available.")
    return UIAWrapper(UIAElementInfo(element))


def _control_label(value: str) -> tuple[str, ...]:
    """Normalize UIA display labels and identifiers without fuzzy substring matches."""
    text = unicodedata.normalize("NFKC", value)
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    words = re.findall(r"[^\W_]+", text.casefold())
    if len(words) > 1 and words[-1] in {"button", "control"}:
        words.pop()
    aliases = {"expand": "open", "collapse": "close"}
    return tuple(aliases.get(word, word) for word in words)


def _opening_control_label(words: tuple[str, ...]) -> tuple[str, ...]:
    if words[:1] == ("open",):
        words = words[1:]
    if len(words) > 1 and words[-1] in {"menu", "pane", "panel"}:
        words = words[:-1]
    return words


def _control_label_rank(label: tuple[str, ...], name: str, automation_id: str) -> int:
    actual = _control_label(name)
    if actual == label:
        return 3
    if (label[:1] == ("open",) or actual[:1] == ("open",)) and actual:
        destination = _opening_control_label(label)
        if destination and _opening_control_label(actual) == destination:
            return 2
    if not ({"close", "hide", "disable", "remove", "delete"} & set(actual)):
        if _control_label(automation_id) == label:
            return 1
    return 0


class WindowsUIAutomation:
    """Read bounded UIA descendants and invoke a freshly validated control."""

    _MAX_CONTROLS = 300
    _MAX_NODES_TO_INSPECT = 1_800
    _MAX_LABEL_LENGTH = 160
    _SCI_GET_LENGTH = 2006
    _SCI_GET_READ_ONLY = 2140
    _SCI_GET_DOCUMENT = 2357
    _FOCUS_ROLES = frozenset({"Edit", "ComboBox"})
    _ACTIONABLE_ROLES = frozenset(
        {"Button", "MenuItem", "TabItem", "CheckBox", "RadioButton", "ListItem", "Hyperlink"}
    )

    def document_snapshot(self, identity: tuple[int, int], limit: int) -> tuple[tuple[int, ...], str]:
        """Read one unambiguous accessible document without activating its window."""
        if self.foreground_identity() == identity:
            return self.focused_document_snapshot(identity, limit)
        from pywinauto import Desktop

        target = Desktop(backend="uia").window(handle=identity[0]).wrapper_object()
        if int(target.element_info.process_id or 0) != identity[1]:
            raise ValueError("document_window_changed")
        candidates = []
        for index, control in enumerate(target.iter_descendants()):
            if index >= self._MAX_NODES_TO_INSPECT:
                raise ValueError("document_search_limit_exceeded")
            try:
                info = control.element_info
                if (str(info.control_type or "") not in {"Edit", "Document", "Pane"}
                        or int(info.process_id or 0) != identity[1]
                        or not control.is_visible() or not control.is_enabled()
                        or bool(info.element.CurrentIsPassword)):
                    continue
                text_range = control.iface_text.DocumentRange
                candidates.append((control, text_range))
            except Exception:
                continue
            if len(candidates) > 1:
                raise ValueError("document_target_ambiguous")
        if not candidates:
            raise ValueError("document_accessibility_unavailable")
        control, text_range = candidates[0]
        runtime_id = tuple(control.element_info.element.GetRuntimeId())
        text = text_range.GetText(limit + 1)
        if not isinstance(text, str) or len(text) > limit:
            raise ValueError("document_too_large")
        if (int(target.element_info.process_id or 0) != identity[1]
                or tuple(control.element_info.element.GetRuntimeId()) != runtime_id):
            raise ValueError("document_window_changed")
        return runtime_id, text

    def focused_document_snapshot(self, identity: tuple[int, int], limit: int) -> tuple[tuple[int, ...], str]:
        """Read a bounded accessibility document only from the focused target window."""
        if self.foreground_identity() != identity:
            raise ValueError("document_window_not_foreground")
        control = focused_uia_control()
        info = control.element_info
        if str(info.control_type or "") not in {"Edit", "Document", "Pane"} or int(info.process_id or 0) != identity[1] or not control.is_enabled():
            raise ValueError("document_focus_unconfirmed")
        element = info.element
        if bool(element.CurrentIsPassword):
            raise ValueError("document_password_field")
        runtime_id = tuple(element.GetRuntimeId())
        text = control.iface_text.DocumentRange.GetText(limit + 1)
        if not isinstance(text, str) or len(text) > limit:
            raise ValueError("document_too_large")
        if self.foreground_identity() != identity or tuple(focused_uia_control().element_info.element.GetRuntimeId()) != runtime_id:
            raise ValueError("document_focus_changed")
        return runtime_id, text

    def select_verified_document_text(self, identity, runtime_id, snapshot_text, original):
        """Select one exact, unchanged span and verify the provider's selection."""
        from desktop_agent.domain.text_limits import MAX_DOCUMENT_CHARACTERS

        actual_id, current = self.focused_document_snapshot(identity, MAX_DOCUMENT_CHARACTERS)
        first = current.find(original)
        if actual_id != runtime_id or current != snapshot_text or first < 0 or current.find(original, first + 1) >= 0:
            raise ValueError("document_changed_or_target_ambiguous")
        control = focused_uia_control()
        match = control.iface_text.DocumentRange.FindText(original, False, False)
        if match is None or match.GetText(-1) != original:
            raise ValueError("document_target_unavailable")
        match.Select()
        selected = control.iface_text.GetSelection()
        if selected.Length != 1 or selected.GetElement(0).GetText(-1) != original:
            raise ValueError("document_selection_unverified")
        if self.foreground_identity() != identity or tuple(focused_uia_control().element_info.element.GetRuntimeId()) != runtime_id:
            raise ValueError("document_focus_changed")

    def select_verified_document_end(self, identity, runtime_id, snapshot_text):
        """Place the caret at the end of an unchanged accessible document."""
        from desktop_agent.domain.text_limits import MAX_DOCUMENT_CHARACTERS

        actual_id, current = self.focused_document_snapshot(identity, MAX_DOCUMENT_CHARACTERS)
        if actual_id != runtime_id or current != snapshot_text:
            raise ValueError("document_changed")
        control = focused_uia_control()
        document = control.iface_text.DocumentRange
        caret = document.Clone()
        caret.MoveEndpointByRange(0, document, 1)
        caret.Select()
        selected = control.iface_text.GetSelection()
        if selected.Length != 1:
            raise ValueError("document_caret_unverified")
        selected_range = selected.GetElement(0)
        if selected_range.CompareEndpoints(0, document, 1) != 0 or selected_range.CompareEndpoints(1, document, 1) != 0:
            raise ValueError("document_caret_unverified")
        if self.foreground_identity() != identity or tuple(focused_uia_control().element_info.element.GetRuntimeId()) != runtime_id:
            raise ValueError("document_focus_changed")

    def __init__(self, diagnostics=None) -> None:
        self._current_controls: dict[str, tuple[object, ControlTarget, tuple[int, int]]] = {}
        self._diagnostics = diagnostics

    def set_action_approval(self, callback) -> None:
        self._action_approval = callback

    def _timed(self, stage, operation, **details):
        started = time.perf_counter()
        try:
            return operation()
        finally:
            request_id = request_id_context.get()
            if request_id and self._diagnostics:
                try:
                    self._diagnostics.record_event(
                        request_id,
                        "uia_call_timing",
                        stage=stage,
                        duration_ms=round((time.perf_counter() - started) * 1000, 2),
                        **details,
                    )
                except Exception:
                    pass

    def foreground_identity(self) -> tuple[int, int]:
        """Return the foreground HWND and owning process ID without reading UIA."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_foreground_window = user32.GetForegroundWindow
        get_foreground_window.argtypes = ()
        get_foreground_window.restype = wintypes.HWND
        handle = int(get_foreground_window() or 0)
        if not handle:
            raise RuntimeError("No foreground window is available.")
        process_id = wintypes.DWORD()
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD
        if not get_window_thread_process_id(handle, ctypes.byref(process_id)):
            raise RuntimeError("Could not identify the foreground process.")
        return handle, int(process_id.value)

    def window_bounds(
        self,
        expected_identity: tuple[int, int],
    ) -> tuple[int, int, int, int]:
        """Read the active window rectangle while confirming its identity is stable."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        from ctypes import wintypes

        if self.foreground_identity() != expected_identity:
            raise RuntimeError("The foreground window changed before its bounds were read.")
        rectangle = wintypes.RECT()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_window_rect = user32.GetWindowRect
        get_window_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        get_window_rect.restype = wintypes.BOOL
        if not get_window_rect(wintypes.HWND(expected_identity[0]), ctypes.byref(rectangle)):
            raise RuntimeError("Could not read the foreground window bounds.")
        bounds = (rectangle.left, rectangle.top, rectangle.right, rectangle.bottom)
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise RuntimeError("The foreground window has invalid bounds.")
        if self.foreground_identity() != expected_identity:
            raise RuntimeError("The foreground window changed while its bounds were read.")
        return bounds

    def window_bounds_for_identity(
        self,
        identity: tuple[int, int],
    ) -> tuple[int, int, int, int]:
        """Read a visible window rectangle without requiring it to be foreground."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        from ctypes import wintypes

        handle, expected_process_id = identity
        if handle <= 0 or expected_process_id <= 0:
            raise RuntimeError("The target window identity is invalid.")
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        window_handle = wintypes.HWND(handle)
        is_window = user32.IsWindow
        is_window.argtypes = (wintypes.HWND,)
        is_window.restype = wintypes.BOOL
        is_window_visible = user32.IsWindowVisible
        is_window_visible.argtypes = (wintypes.HWND,)
        is_window_visible.restype = wintypes.BOOL
        is_iconic = user32.IsIconic
        is_iconic.argtypes = (wintypes.HWND,)
        is_iconic.restype = wintypes.BOOL
        if not is_window(window_handle) or not is_window_visible(window_handle):
            raise RuntimeError("The target window is not visible.")
        if is_iconic(window_handle):
            raise RuntimeError("The target window is minimized.")

        process_id = wintypes.DWORD()
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD
        if (
            not get_window_thread_process_id(window_handle, ctypes.byref(process_id))
            or int(process_id.value) != expected_process_id
        ):
            raise RuntimeError("The target window process changed.")

        rectangle = wintypes.RECT()
        get_window_rect = user32.GetWindowRect
        get_window_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        get_window_rect.restype = wintypes.BOOL
        if not get_window_rect(window_handle, ctypes.byref(rectangle)):
            raise RuntimeError("Could not read the target window bounds.")
        bounds = (rectangle.left, rectangle.top, rectangle.right, rectangle.bottom)
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise RuntimeError("The target window has invalid bounds.")
        return bounds

    def window_identities_at_screen_point(
        self,
        point: tuple[int, int],
    ) -> tuple[tuple[int, int], ...]:
        """Return the hit window, its root, and root owner at a desktop coordinate."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        window_from_point = user32.WindowFromPoint
        window_from_point.argtypes = (wintypes.POINT,)
        window_from_point.restype = wintypes.HWND
        get_ancestor = user32.GetAncestor
        get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
        get_ancestor.restype = wintypes.HWND
        get_parent = user32.GetParent
        get_parent.argtypes = (wintypes.HWND,)
        get_parent.restype = wintypes.HWND
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD

        hit_handle = int(window_from_point(wintypes.POINT(*point)) or 0)
        if not hit_handle:
            return ()
        handles: list[int] = []
        current_handle = hit_handle
        for _depth in range(16):
            if not current_handle or current_handle in handles:
                break
            handles.append(current_handle)
            current_handle = int(get_parent(wintypes.HWND(current_handle)) or 0)
        handles.extend(
            (
                int(get_ancestor(wintypes.HWND(hit_handle), 2) or 0),
                int(get_ancestor(wintypes.HWND(hit_handle), 3) or 0),
            )
        )
        identities: list[tuple[int, int]] = []
        for handle in dict.fromkeys(handles):
            if not handle:
                continue
            process_id = wintypes.DWORD()
            if get_window_thread_process_id(
                wintypes.HWND(handle),
                ctypes.byref(process_id),
            ):
                identities.append((handle, int(process_id.value)))
        return tuple(identities)

    def _visible_surface_identity(self, handle: int) -> tuple[int, int] | None:
        import win32gui

        from desktop_agent.platform.windows.window_state import cloaked_status

        if not handle or cloaked_status(handle) is not False:
            return None
        if not win32gui.IsWindowVisible(handle) or win32gui.IsIconic(handle):
            return None
        return handle, self._process_id_for_window(handle)

    def visible_surface_identities(
        self,
        anchor: tuple[int, int] | None = None,
    ) -> tuple[tuple[int, int], ...]:
        """Take a native inventory including untitled surfaces and popups."""
        import pywintypes
        import win32api
        import win32gui

        monitor = win32api.MonitorFromPoint(anchor, 0) if anchor is not None else None
        surfaces = []

        def collect(handle, _context):
            try:
                if monitor and win32api.MonitorFromWindow(handle, 0) != monitor:
                    return
                identity = self._visible_surface_identity(handle)
                if identity is not None:
                    surfaces.append(identity)
            except (OSError, RuntimeError, pywintypes.error):
                pass  # Windows may remove a window during enumeration.

        win32gui.EnumWindows(collect, None)
        return tuple(surfaces)

    def surface_owns_point(
        self,
        identity: tuple[int, int],
        point: tuple[int, int],
    ) -> bool:
        """Check the hit window's root without accepting an unrelated owned popup."""
        import win32gui

        hit = win32gui.WindowFromPoint(point)
        return bool(
            hit and self._visible_surface_identity(win32gui.GetAncestor(hit, 2)) == identity
        )

    def surface_is_tooltip(self, identity: tuple[int, int]) -> bool:
        """Identify explicit tooltip windows without excluding general popups or menus."""
        import win32gui

        if self._visible_surface_identity(identity[0]) != identity:
            return False
        if win32gui.GetClassName(identity[0]).casefold() == "tooltips_class32":
            return True
        try:
            from pywinauto import Desktop

            return (
                Desktop(backend="uia").window(handle=identity[0]).element_info.control_type
                == "ToolTip"
            )
        except Exception:
            return False

    def surface_owner_identity(self, identity: tuple[int, int]) -> tuple[int, int] | None:
        """Return the native owner of a visible popup."""
        import win32con
        import win32gui

        if self._visible_surface_identity(identity[0]) != identity:
            return None
        return self._visible_surface_identity(win32gui.GetWindow(identity[0], win32con.GW_OWNER))

    @staticmethod
    def _native_keyboard_focus_handle() -> int | None:
        from ctypes import wintypes

        class GuiThreadInfo(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("active", wintypes.HWND),
                ("focus", wintypes.HWND),
                ("capture", wintypes.HWND),
                ("menu_owner", wintypes.HWND),
                ("move_size", wintypes.HWND),
                ("caret", wintypes.HWND),
                ("caret_rect", wintypes.RECT),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        query = user32.GetGUIThreadInfo
        query.argtypes = (wintypes.DWORD, ctypes.POINTER(GuiThreadInfo))
        query.restype = wintypes.BOOL
        info = GuiThreadInfo(size=ctypes.sizeof(GuiThreadInfo))
        if not query(0, ctypes.byref(info)) or not info.focus:
            return None
        return int(info.focus)

    def keyboard_surface_identity(self) -> tuple[int, int] | None:
        """Read the native focus window from the foreground input queue."""
        import win32gui

        handle = self._native_keyboard_focus_handle()
        return self._visible_surface_identity(win32gui.GetAncestor(handle, 2)) if handle else None

    def _focused_scintilla(self, identity, point=None) -> dict[str, object] | None:
        """Prove keyboard focus using the Scintilla HWND and scalar editor state."""
        import pywintypes
        import win32gui

        try:
            handle = self._native_keyboard_focus_handle()
            if (
                not handle
                or win32gui.GetClassName(handle).casefold() != "scintilla"
                or win32gui.GetAncestor(handle, 2) != identity[0]
                or self.foreground_identity() != identity
                or self._process_id_for_window(handle) != identity[1]
                or not win32gui.IsWindowVisible(handle)
                or not win32gui.IsWindowEnabled(handle)
            ):
                return None
            bounds = win32gui.GetWindowRect(handle)
            if point is not None and (
                not (bounds[0] <= point[0] < bounds[2] and bounds[1] <= point[1] < bounds[3])
                or win32gui.WindowFromPoint(point) != handle
            ):
                return None
            # SCI_GETREADONLY and SCI_GETLENGTH take no pointers and read no document text.
            delivered, read_only = win32gui.SendMessageTimeout(handle, self._SCI_GET_READ_ONLY, 0, 0, 2, 150)
            if not delivered or read_only:
                return None
            delivered, length = win32gui.SendMessageTimeout(handle, self._SCI_GET_LENGTH, 0, 0, 2, 150)
            if not delivered or length < 0:
                return None
            # SCI_GETDOCPOINTER is used only as an opaque local tab identity.
            delivered, document = win32gui.SendMessageTimeout(handle, self._SCI_GET_DOCUMENT, 0, 0, 2, 150)
            if (
                not delivered or not document
                or self._native_keyboard_focus_handle() != handle
                or self.foreground_identity() != identity
            ):
                return None
            return {
                "native_handle": handle,
                "native_document": document,
                "document_length": length,
                "value": "" if length == 0 else None,
                "rectangle": bounds,
                "process_id": identity[1],
                "role": "Edit",
            }
        except (pywintypes.error, OSError):
            return None

    def focused_surface_edit(self, identity: tuple[int, int]) -> dict[str, object] | None:
        """Verify that the native focus and the UIA edit both belong to the surface."""
        native = self._focused_scintilla(identity)
        if native is not None:
            return native
        if self.keyboard_surface_identity() != identity:
            return None
        control = focused_uia_control()
        info = control.element_info
        if (
            info.control_type not in {"Edit", "ComboBox"}
            or not control.is_enabled()
            or not control.has_keyboard_focus()
            or info.element.CurrentIsPassword
        ):
            return None
        element = info
        for _ in range(64):
            if element is None:
                return None
            if int(element.handle or 0) == identity[0]:
                break
            element = element.parent
        else:
            return None
        try:
            value = control.iface_value.CurrentValue
        except Exception:
            value = None
        if self.keyboard_surface_identity() != identity or not control.has_keyboard_focus():
            return None
        return {
            "name": str(info.name or "")[: self._MAX_LABEL_LENGTH],
            "role": str(info.control_type or ""),
            "automation_id": str(info.automation_id or "")[: self._MAX_LABEL_LENGTH],
            "rectangle": self._rectangle(control.rectangle()),
            "process_id": int(info.process_id or 0),
            "value": value,
        }

    def window_title_for_identity(self, identity: tuple[int, int]) -> str:
        """Read a window caption using Win32 without traversing its UIA tree."""
        if os.name != "nt":
            raise RuntimeError("Window details are available only on Windows.")
        from ctypes import wintypes

        handle, expected_process_id = identity
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        window_handle = wintypes.HWND(handle)
        process_id = wintypes.DWORD()
        get_process_id = user32.GetWindowThreadProcessId
        get_process_id.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        get_process_id.restype = wintypes.DWORD
        if (
            not handle
            or not get_process_id(window_handle, ctypes.byref(process_id))
            or int(process_id.value) != expected_process_id
        ):
            return ""
        get_window_text_length = user32.GetWindowTextLengthW
        get_window_text_length.argtypes = (wintypes.HWND,)
        get_window_text_length.restype = ctypes.c_int
        length = min(512, max(0, get_window_text_length(window_handle)))
        if not length:
            return ""
        buffer = ctypes.create_unicode_buffer(length + 1)
        get_window_text = user32.GetWindowTextW
        get_window_text.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        get_window_text.restype = ctypes.c_int
        copied = get_window_text(window_handle, buffer, len(buffer))
        return buffer.value[:copied]

    def caption_point_is_safe(
        self,
        identity: tuple[int, int],
        point: tuple[int, int],
    ) -> bool:
        """Confirm an exposed target title-bar point using Windows non-client hit testing."""
        if os.name != "nt" or any(not -32768 <= value <= 32767 for value in point):
            return False
        from ctypes import wintypes

        try:
            left, top, right, bottom = self.window_bounds_for_identity(identity)
            if not (left <= point[0] < right and top <= point[1] < bottom):
                return False
            hit_windows = self.window_identities_at_screen_point(point)
            if not hit_windows or hit_windows[0] != identity:
                return False
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            send_message = user32.SendMessageTimeoutW
            send_message.argtypes = (
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.POINTER(ctypes.c_size_t),
            )
            send_message.restype = ctypes.c_size_t
            packed_point = (point[0] & 0xFFFF) | ((point[1] & 0xFFFF) << 16)
            result = ctypes.c_size_t()
            success = send_message(
                wintypes.HWND(identity[0]),
                0x0084,
                0,
                packed_point,
                0x0002,
                150,
                ctypes.byref(result),
            )
            return bool(success and result.value == 2)  # HTCAPTION
        except Exception:
            return False

    def _window_control_processes(self, identity: tuple[int, int]) -> set[int]:
        """Include processes hosting native child windows inside the verified frame."""
        import win32gui
        import win32process

        handle, pid = identity
        processes = {pid}

        def add_child(child, _):
            try:
                _, child_pid = win32process.GetWindowThreadProcessId(child)
                if child_pid:
                    processes.add(child_pid)
            except OSError:
                pass
            return True

        try:
            win32gui.EnumChildWindows(handle, add_child, None)
        except Exception:
            # The window might have closed or have no enumerable native children.
            pass
        return processes

    def find_named_control(
        self, identity: tuple[int, int], label: str, *, editable: bool = False,
    ) -> ControlTarget | None:
        """Resolve a unique visible control within the verified UIA window."""
        from pywinauto.controls.uiawrapper import UIAWrapper
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        handle, pid = identity
        label_key = _control_label(label)
        if not label_key or self._process_id_for_window(handle) != pid:
            return None
        check_request_cancelled()
        uia = IUIA()
        root = UIAElementInfo(handle)
        condition = uia.iuia.CreatePropertyConditionEx(uia.UIA_dll.UIA_NamePropertyId, label, 1)
        processes = self._window_control_processes(identity)
        allowed_roles = self._FOCUS_ROLES if editable else self._ACTIONABLE_ROLES | self._FOCUS_ROLES

        def candidates(elements, *, exact=False):
            for element in elements:
                check_request_cancelled()
                if element.process_id not in processes or element.control_type not in allowed_roles:
                    continue
                name = str(element.name or "").strip()[: self._MAX_LABEL_LENGTH]
                automation_id = str(element.automation_id or "")[: self._MAX_LABEL_LENGTH]
                rank = 4 if exact else _control_label_rank(label_key, name, automation_id)
                if rank == 0:
                    continue
                wrapper = UIAWrapper(element)
                if not wrapper.is_visible():
                    continue
                bounds = self._rectangle(wrapper.rectangle())
                if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                    continue
                role = str(element.control_type)
                yield rank, wrapper, ControlTarget(
                    self._target_id(handle, pid, name, role, automation_id, bounds),
                    name, role, automation_id, wrapper.is_enabled(), bounds, process_id=element.process_id,
                )

        def exact_candidates():
            matches = root.element.FindAll(uia.tree_scope["descendants"], condition)
            if matches.Length > 32:
                return None
            return list(candidates(
                (UIAElementInfo(matches.GetElement(i)) for i in range(matches.Length)), exact=True,
            ))

        def lookup_candidates():
            matches = exact_candidates()
            if matches is None or matches:
                return matches
            process_filter = {"process": pid} if processes == {pid} else {}
            elements = root.descendants(cache_enable=True, **process_filter)
            if len(elements) > self._MAX_NODES_TO_INSPECT:
                return None
            return list(candidates(elements))

        matches = lookup_candidates()
        if matches == []:
            def control_tree_ready():
                nonlocal matches
                if self._process_id_for_window(handle) != pid:
                    matches = None
                else:
                    processes.update(self._window_control_processes(identity))
                    matches = lookup_candidates()
                return matches != []

            self._wait_for_accessibility_change(
                identity, control_tree_ready, timeout=0.4, check=check_request_cancelled,
            )
        if not matches or self._process_id_for_window(handle) != pid:
            return None
        best_rank = max(rank for rank, _, _ in matches)
        best = [(wrapper, target) for rank, wrapper, target in matches if rank == best_rank]
        if len(best) != 1 or not best[0][1].enabled:
            return None
        wrapper, target = best[0]
        self._current_controls[target.target_id] = (wrapper, target, identity)
        return target

    def invoke_named_control(self, identity: tuple[int, int], label: str) -> bool:
        """Return False before dispatch when there is no safe native Invoke target."""
        if self.foreground_identity() != identity:
            return False
        try:
            target = self.find_named_control(identity, label)
            if target is None:
                return False
            action = "focus" if target.control_type in self._FOCUS_ROLES else "invoke"
            if self.prepare_tree_action(target.target_id, identity, action):
                prepared = (target.target_id, action)
            else:
                prepared = None
            wrapper = self._current_controls[target.target_id][0]
            if prepared is None and wrapper.iface_invoke is None:
                return False
            left, top, right, bottom = target.rectangle
            point = ((left + right) // 2, (top + bottom) // 2)
            if prepared is None and (
                not self.surface_owns_point(identity, point) or not self.target_at_point(target.target_id, point)
            ):
                return False
        except Exception:
            # Native observation can be unavailable even for a usable visual target.
            return False

        if prepared is not None:
            from desktop_agent.application.errors import ActionTargetChanged

            try:
                self.perform_tree_action(prepared[0], identity, prepared[1])
            except ActionTargetChanged:
                if prepared[1] == "focus":
                    return False
                raise
            return True

        def revalidate():
            latest = self.find_named_control(identity, label)
            if (
                latest is None or latest.target_id != target.target_id
                or not self.surface_owns_point(identity, point)
                or not self.target_at_point(target.target_id, point)
            ):
                raise RuntimeError("accessible_control_changed_after_approval")

        self.invoke_target(target.target_id, identity, validate_after_approval=revalidate)
        return True

    def wait_for_control(self, identity, name, *, present, timeout, check):
        """Wake on Windows accessibility events and confirm the predicate with UIA."""
        wanted = " ".join(name.casefold().split())

        def matches_expected_state():
            observation = self.observe_foreground(identity)
            if (observation.handle, observation.process_id) != identity:
                raise RuntimeError("control_wait_window_changed")
            matches = any(
                (control.enabled or not present)
                and " ".join(control.name.casefold().split()) == wanted
                for control in observation.controls
            )
            return matches == present

        return self._wait_for_accessibility_change(
            identity, matches_expected_state, timeout=timeout, check=check,
        )

    def _wait_for_accessibility_change(self, identity, probe, *, timeout, check):
        """Wake the local probe on relevant events, with a poll for silent providers."""
        from ctypes import wintypes
        import win32gui

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        callback_type = ctypes.WINFUNCTYPE(
            None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
            wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
        )
        install = user32.SetWinEventHook
        install.argtypes = (
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, callback_type,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        )
        install.restype = wintypes.HANDLE
        remove = user32.UnhookWinEvent
        remove.argtypes = (wintypes.HANDLE,)
        remove.restype = wintypes.BOOL
        dirty = True

        @callback_type
        def changed(_hook, _event, handle, _object, _child, _thread, _timestamp):
            nonlocal dirty
            if handle and (handle == identity[0] or win32gui.GetAncestor(handle, 2) == identity[0]):
                dirty = True

        # Object creation, show/hide, state, name, and value accessibility events.
        hooks = [
            install(0x8000, 0x800E, None, changed, pid, 0, 0)
            for pid in self._window_control_processes(identity)
        ]
        deadline = time.monotonic() + timeout
        next_poll = 0.0
        try:
            while True:
                check()
                win32gui.PumpWaitingMessages()
                now = time.monotonic()
                if dirty or now >= next_poll or now >= deadline:
                    dirty = False
                    if probe():
                        return True
                    next_poll = time.monotonic() + 0.4
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.025, remaining))
        finally:
            for hook in hooks:
                if hook:
                    remove(hook)

    def observe_control_tree(self, identity: tuple[int, int], label: str):
        """Return a bounded projection of visible, actionable controls in this window."""
        observation = self.observe_foreground(identity, control_tree_only=True)
        wanted = set(_control_label(label))

        def relevance(control):
            words = set(_control_label(control.name)) | set(_control_label(control.automation_id))
            return len(words & wanted)

        enabled = [
            control for control in observation.controls
            if control.enabled and (control.name or control.automation_id)
        ]
        ordered = sorted(enabled, key=relevance, reverse=True)[:64]
        result = []
        for control in ordered:
            check_request_cancelled()
            group = ""
            try:
                parent = self._current_controls[control.target_id][0].element_info.parent
                for _ in range(4):
                    if parent is None or parent.process_id != control.process_id:
                        break
                    if parent.control_type in {"Group", "Pane", "ToolBar", "Menu", "List"}:
                        group = parent.control_type
                        break
                    parent = parent.parent
            except Exception:
                pass
            result.append((control, group))
        return result

    @staticmethod
    def _exports_uia_label(info, *, include_text=False) -> bool:
        """Keep control labels out of document, editor, and container metadata."""
        try:
            role = info.control_type
            if role not in {"Button", "MenuItem", "TabItem", "CheckBox", "RadioButton",
                            "ListItem", "Hyperlink", "ComboBox", "Edit", "Text"}:
                return False
            if role == "Text" and not include_text:
                return False
            current = info
            for _ in range(64):
                if current is None:
                    return True
                class_name = str(current.class_name or "").casefold()
                if class_name == "scintilla" or current.control_type == "Document":
                    return False
                if role == "TabItem" and class_name == "notepad++":
                    return False
                if current is not info and current.control_type == "Edit":
                    return False
                current = current.parent
        except Exception:
            pass
        return False

    def _diagnostic_uia_labels(self, info) -> tuple[str, str]:
        if not self._exports_uia_label(info, include_text=True):
            return "", ""
        return (
            redact_secrets(str(info.name or "").strip())[: self._MAX_LABEL_LENGTH],
            redact_secrets(str(info.automation_id or ""))[: self._MAX_LABEL_LENGTH],
        )

    def observe_foreground(
        self, identity: tuple[int, int] | None = None, *, control_tree_only: bool = False,
    ) -> WindowObservation:
        """Return a fresh snapshot of the foreground window and its named controls."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")

        from ctypes import wintypes

        from pywinauto import Desktop

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_foreground_window = user32.GetForegroundWindow
        get_foreground_window.argtypes = ()
        get_foreground_window.restype = wintypes.HWND
        handle = identity[0] if identity is not None else int(get_foreground_window() or 0)
        if not handle:
            raise RuntimeError("No foreground window is available.")
        process_id = wintypes.DWORD()
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD
        if not get_window_thread_process_id(handle, ctypes.byref(process_id)):
            raise RuntimeError("Could not identify the foreground process.")
        if identity is not None and process_id.value != identity[1]:
            raise RuntimeError("The target window process changed during observation.")

        with _observation_stage("foreground_wrapper"):
            window = self._timed(
                "foreground_wrapper",
                lambda: Desktop(backend="uia").window(handle=handle).wrapper_object(),
            )
        with _observation_stage("foreground_bounds"):
            rectangle = self._rectangle(self._timed("window_rectangle", window.rectangle))
        controls: list[ControlTarget] = []
        descendants = iter(_foreground_descendants(window))
        processes = self._window_control_processes((handle, int(process_id.value))) if control_tree_only else None
        for index in range(self._MAX_NODES_TO_INSPECT):
            if control_tree_only:
                check_request_cancelled()
            try:
                control = self._timed(
                    "next_descendant", lambda: next(descendants), node_index=index
                )
            except StopIteration:
                break
            if index >= self._MAX_NODES_TO_INSPECT or len(controls) >= self._MAX_CONTROLS:
                break
            try:
                element = control.element_info
                if processes is not None and (
                    element.process_id not in processes
                    or element.control_type not in self._ACTIONABLE_ROLES | self._FOCUS_ROLES
                    or not self._exports_uia_label(element)
                ):
                    continue
                name = str(
                    self._timed("element_name", lambda element=element: element.name, node_index=index) or ""
                ).strip()
                control_type = str(
                    self._timed(
                        "element_control_type", lambda element=element: element.control_type, node_index=index
                    )
                    or ""
                ).strip()
                if (
                    (not name and not control_tree_only)
                    or not control_type
                    or not self._timed("is_visible", control.is_visible, node_index=index)
                ):
                    continue
                bounds = self._rectangle(
                    self._timed("control_rectangle", control.rectangle, node_index=index)
                )
                if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                    continue
                automation_id = str(
                    self._timed("automation_id", lambda element=element: element.automation_id, node_index=index)
                    or ""
                )
                enabled = bool(self._timed("is_enabled", control.is_enabled, node_index=index))
                try:
                    focused = bool(
                        self._timed(
                            "has_keyboard_focus", control.has_keyboard_focus, node_index=index
                        )
                    )
                except Exception:
                    focused = False
                current_value = None
                if not control_tree_only and focused and control_type in {"Edit", "ComboBox"}:
                    try:
                        if element.element.CurrentIsPassword:
                            continue
                        value = self._timed(
                            "current_value",
                            lambda control=control: control.iface_value.CurrentValue,
                            node_index=index,
                        )
                        current_value = str(value)[:1_000] if value is not None else None
                    except Exception:
                        # Some text controls do not expose UIA's Value pattern.
                        pass
                target_id = self._target_id(
                    handle,
                    process_id.value,
                    name[: self._MAX_LABEL_LENGTH],
                    control_type,
                    automation_id[: self._MAX_LABEL_LENGTH],
                    bounds,
                )
                controls.append(
                    ControlTarget(
                        target_id=target_id,
                        name=(redact_secrets(name) if control_tree_only else name)[: self._MAX_LABEL_LENGTH],
                        control_type=control_type,
                        automation_id=(
                            redact_secrets(automation_id) if control_tree_only else automation_id
                        )[: self._MAX_LABEL_LENGTH],
                        enabled=enabled,
                        rectangle=bounds,
                        focused=focused,
                        current_value=current_value,
                        process_id=element.process_id if control_tree_only else None,
                    )
                )
                self._current_controls[target_id] = (
                    control,
                    controls[-1],
                    (handle, int(process_id.value)),
                )
            except Exception:
                # A control can disappear while Windows is building the snapshot.
                continue

        with _observation_stage("foreground_title"):
            title = str(self._timed("window_title", window.window_text) or "")[
                : self._MAX_LABEL_LENGTH
            ]
        if identity is None and self.foreground_identity() != (handle, int(process_id.value)):
            raise RuntimeError("The foreground window changed during observation.")
        if self._process_id_for_window(handle) != int(process_id.value):
            raise RuntimeError("The target window process changed during observation.")
        return WindowObservation(
            handle=handle,
            process_id=int(process_id.value),
            title=title,
            rectangle=rectangle,
            controls=tuple(controls),
        )

    def observe_system_controls(self) -> WindowObservation:
        """Read supported interactive controls exposed by the primary taskbar."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")

        from pywinauto import Desktop

        taskbar = Desktop(backend="uia").window(class_name="Shell_TrayWnd").wrapper_object()
        handle = int(taskbar.handle)
        process_id = self._process_id_for_window(handle)
        rectangle = self._rectangle(taskbar.rectangle())
        controls: list[ControlTarget] = []
        for index, control in enumerate(taskbar.iter_descendants()):
            if index >= self._MAX_NODES_TO_INSPECT or len(controls) >= self._MAX_CONTROLS:
                break
            try:
                element = control.element_info
                name = str(element.name or "").strip()[: self._MAX_LABEL_LENGTH]
                control_type = str(element.control_type or "").strip()
                automation_id = str(element.automation_id or "")[: self._MAX_LABEL_LENGTH]
                if (
                    control_type not in {"Button", "MenuItem", "TabItem", "CheckBox"}
                    or not name
                    or not control.is_visible()
                ):
                    continue
                bounds = self._rectangle(control.rectangle())
                if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                    continue
                target_id = self._target_id(
                    handle,
                    process_id,
                    name,
                    control_type,
                    automation_id,
                    bounds,
                )
                control_target = ControlTarget(
                    target_id=target_id,
                    name=name,
                    control_type=control_type,
                    automation_id=automation_id,
                    enabled=bool(control.is_enabled()),
                    rectangle=bounds,
                    process_id=int(element.process_id or 0) or None,
                )
                controls.append(control_target)
                self._current_controls[target_id] = (
                    control,
                    control_target,
                    (handle, process_id),
                )
            except Exception:
                # Windows can replace taskbar elements while the snapshot is read.
                continue

        if self._process_id_for_window(handle) != process_id:
            raise RuntimeError("The taskbar changed during observation.")
        return WindowObservation(
            handle=handle,
            process_id=process_id,
            title="Windows taskbar",
            rectangle=rectangle,
            controls=tuple(controls),
            scope="system",
        )

    def observe_start_menu(
        self, identity: tuple[int, int] | None = None
    ) -> WindowObservation | None:
        """Read a bounded Windows Start menu UIA tree when the shell exposes it."""
        if os.name != "nt":
            return None
        try:
            from pywinauto import Desktop

            desktop = Desktop(backend="uia")
            window = (
                desktop.window(handle=identity[0])
                if identity is not None
                else desktop.window(class_name="XamlExplorerHostIslandWindow")
            ).wrapper_object()
            if not window.is_visible():
                return None
            handle = int(window.handle)
            process_id = self._process_id_for_window(handle)
            if identity is not None and (handle, process_id) != identity:
                return None
            rectangle = self._rectangle(window.rectangle())
            controls: list[ControlTarget] = []
            for index, control in enumerate(window.iter_descendants()):
                if index >= self._MAX_NODES_TO_INSPECT or len(controls) >= 120:
                    break
                try:
                    element = control.element_info
                    name = str(element.name or "").strip()[: self._MAX_LABEL_LENGTH]
                    control_type = str(element.control_type or "").strip()
                    if (
                        control_type not in {"Button", "MenuItem", "ListItem", "Edit", "ComboBox"}
                        or not name
                        or not control.is_visible()
                    ):
                        continue
                    bounds = self._rectangle(control.rectangle())
                    if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
                        continue
                    automation_id = str(element.automation_id or "")[: self._MAX_LABEL_LENGTH]
                    target_id = self._target_id(
                        handle,
                        process_id,
                        name,
                        control_type,
                        automation_id,
                        bounds,
                    )
                    target = ControlTarget(
                        target_id=target_id,
                        name=name,
                        control_type=control_type,
                        automation_id=automation_id,
                        enabled=bool(control.is_enabled()),
                        rectangle=bounds,
                        process_id=int(element.process_id or 0) or None,
                    )
                    controls.append(target)
                    self._current_controls[target_id] = (
                        control,
                        target,
                        (handle, process_id),
                    )
                except Exception:
                    continue
            return WindowObservation(
                handle=handle,
                process_id=process_id,
                title="Windows Start menu",
                rectangle=rectangle,
                controls=tuple(controls),
                scope="system",
            )
        except Exception:
            return None

    def observe_action_context(
        self,
        target_identity: tuple[int, int] | None = None,
    ) -> DesktopObservation:
        """Collect the active app and bounded taskbar controls for agent grounding."""
        self._current_controls.clear()
        with _observation_stage("initial_foreground_identity"):
            foreground_identity = target_identity or self.foreground_identity()
        with _observation_stage("foreground_observation"):
            foreground = self.observe_foreground(target_identity)
        if (foreground.handle, foreground.process_id) != foreground_identity:
            with _observation_stage("foreground_identity_mismatch"):
                raise RuntimeError("The foreground app changed during action observation.")

        windows = [foreground]
        start_menu = (
            self._timed("start_menu_observation", self.observe_start_menu)
            if target_identity is None
            else None
        )
        if start_menu is not None and start_menu.controls:
            windows.append(start_menu)
        try:
            taskbar = (
                self._timed("taskbar_observation", self.observe_system_controls)
                if target_identity is None
                else None
            )
        except Exception:
            # App-local actions remain available if this Windows build exposes no taskbar UIA.
            taskbar = None
        if (
            taskbar is not None
            and taskbar.controls
            and all(
                (item.handle, item.process_id) != (taskbar.handle, taskbar.process_id)
                for item in windows
            )
        ):
            windows.append(taskbar)
        with _observation_stage("final_foreground_identity"):
            if target_identity is None and self.foreground_identity() != foreground_identity:
                raise RuntimeError("The foreground app changed during action observation.")
        return DesktopObservation(
            foreground_identity=foreground_identity,
            windows=tuple(windows),
        )

    def invoke_target(
        self,
        target_id: str,
        expected_foreground_identity: tuple[int, int],
        *,
        validate_after_approval=None,
    ) -> None:
        """Invoke one control from the latest snapshot without moving the mouse."""
        callback = getattr(self, "_action_approval", None)
        if callback is not None:
            entry = self._current_controls.get(target_id)
            target = entry[1] if entry is not None else None
            callback("Invoke control", target.name if target else target_id)
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        control_entry = self._current_controls.get(target_id)
        if control_entry is None:
            raise RuntimeError("The UI Automation target is no longer available.")
        control, observed_target, target_window_identity = control_entry
        if self.foreground_identity() != expected_foreground_identity:
            raise RuntimeError("The foreground app changed before invoking the control.")
        if target_window_identity != expected_foreground_identity and (
            self._process_id_for_window(target_window_identity[0]) != target_window_identity[1]
        ):
            raise RuntimeError("The system control is no longer available.")
        if not observed_target.enabled or not control.is_enabled() or not control.is_visible():
            raise RuntimeError("The UI Automation target is no longer enabled and visible.")
        current_bounds = self._rectangle(control.rectangle())
        current_id = self._target_id(
            target_window_identity[0],
            target_window_identity[1],
            str(control.element_info.name or "").strip()[: self._MAX_LABEL_LENGTH],
            str(control.element_info.control_type or "").strip(),
            str(control.element_info.automation_id or "")[: self._MAX_LABEL_LENGTH],
            current_bounds,
        )
        if current_id != target_id:
            raise RuntimeError("The UI Automation target changed before invocation.")
        if validate_after_approval is not None:
            from desktop_agent.application.request_steering import check_for_steering
            from desktop_agent.application.usage_context import check_request_cancelled

            check_request_cancelled()
            check_for_steering()
            validate_after_approval()
            if self.foreground_identity() != expected_foreground_identity:
                raise RuntimeError("The foreground app changed before invoking the control.")
            control = self._current_controls[target_id][0]
        control.invoke()

    def target_at_point(self, target_id: str, point: tuple[int, int]) -> bool:
        """Check that the topmost UIA element is the target or its descendant."""
        entry = self._current_controls.get(target_id)
        if entry is None:
            return False
        from pywinauto import Desktop

        target_info = entry[0].element_info
        hit_info = Desktop(backend="uia").from_point(*point).element_info
        for _ in range(32):
            if hit_info is None:
                return False
            if hit_info == target_info:
                return True
            hit_info = hit_info.parent
        return False

    def hit_test_at_point(self, point: tuple[int, int]) -> tuple[dict[str, object], ...]:
        """Describe the topmost UIA element and ancestors at a physical screen point."""
        from pywinauto import Desktop

        try:
            control = Desktop(backend="uia").from_point(*point)
        except Exception:
            return ()
        result: list[dict[str, object]] = []
        for _ in range(12):
            try:
                info = control.element_info
                rect = self._rectangle(control.rectangle())
                name, automation_id = self._diagnostic_uia_labels(info)
                result.append(
                    {
                        "name": name,
                        "role": str(info.control_type or "")[:64],
                        "automation_id": automation_id,
                        "rectangle": rect,
                        "process_id": int(getattr(info, "process_id", 0) or 0),
                        "enabled": bool(control.is_enabled()),
                    }
                )
                control = control.parent()
                if control is None:
                    break
            except Exception:
                break
        return tuple(result)

    def uia_element_belongs_to_window_at_point(
        self,
        point: tuple[int, int],
        identity: tuple[int, int],
        element_process_id: int,
    ) -> bool:
        """Verify both the native hit root and UIA ancestry for a hosted control."""
        if os.name != "nt" or not element_process_id:
            return False
        from ctypes import wintypes

        from pywinauto import Desktop

        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            window_from_point = user32.WindowFromPoint
            window_from_point.argtypes = (wintypes.POINT,)
            window_from_point.restype = wintypes.HWND
            get_ancestor = user32.GetAncestor
            get_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
            get_ancestor.restype = wintypes.HWND
            hit_handle = window_from_point(wintypes.POINT(*point))
            if (
                not hit_handle
                or int(get_ancestor(hit_handle, 2) or 0) != identity[0]
                or self._process_id_for_window(identity[0]) != identity[1]
            ):
                return False
            desktop = Desktop(backend="uia")
            element = desktop.from_point(*point).element_info
            if int(element.process_id or 0) != element_process_id:
                return False
            try:
                frame_element = desktop.window(handle=identity[0]).element_info
            except Exception:
                frame_element = None
            for _ in range(64):
                if element is None:
                    return False
                if int(element.handle or 0) == identity[0] or (
                    frame_element is not None and element == frame_element
                ):
                    return True
                element = element.parent
        except Exception:
            return False
        return False

    def focused_text_control_at_point(
        self, point: tuple[int, int], identity: tuple[int, int]
    ) -> dict[str, object] | None:
        """Read the focused editable control only when it contains the clicked point."""
        native = self._focused_scintilla(identity, point)
        if native is not None:
            return native
        if self.foreground_identity() != identity:
            return None
        control = focused_uia_control()
        info = control.element_info
        rect = self._rectangle(control.rectangle())
        process_id = int(info.process_id or 0)
        if (
            str(info.control_type or "") not in {"Edit", "ComboBox"}
            or (
                process_id != identity[1]
                and not self.uia_element_belongs_to_window_at_point(
                    point,
                    identity,
                    process_id,
                )
            )
            or not control.is_enabled()
            or info.element.CurrentIsPassword
            or not (rect[0] <= point[0] < rect[2] and rect[1] <= point[1] < rect[3])
        ):
            return None
        try:
            value = control.get_value()
        except Exception:
            value = None
        return {"value": value}

    def focused_text_control(self, identity: tuple[int, int]) -> dict[str, object] | None:
        """Read only the focused editable control belonging to the foreground target."""
        native = self._focused_scintilla(identity)
        if native is not None:
            return native
        if self.foreground_identity() != identity:
            return None
        control = focused_uia_control()
        info = control.element_info
        process_id = int(info.process_id or 0)
        if str(info.control_type or "") not in {"Edit", "ComboBox"} or info.element.CurrentIsPassword:
            return None
        if process_id != identity[1]:
            return None
        if not control.is_enabled():
            return None
        try:
            value = control.get_value()
        except Exception:
            value = None
        return {"value": value}

    def element_at_point(self, point: tuple[int, int]) -> dict[str, object]:
        """Return one UIA element and its bounds at a physical desktop point."""
        if os.name != "nt":
            raise RuntimeError("Desktop actions are supported only on Windows.")
        from pywinauto import Desktop

        control = Desktop(backend="uia").from_point(*point)
        info = control.element_info
        bounds = self._rectangle(control.rectangle())
        name, automation_id = self._diagnostic_uia_labels(info)
        try:
            help_text = (
                redact_secrets(str(info.element.CurrentHelpText or ""))[: self._MAX_LABEL_LENGTH]
                if name and info.control_type not in {"Edit", "ComboBox", "Text"} else ""
            )
        except Exception:
            help_text = ""
        return {
            "help_text": help_text,
            "name": name,
            "role": str(info.control_type or "")[:64],
            "automation_id": automation_id,
            "rectangle": bounds,
            "process_id": int(getattr(info, "process_id", 0) or 0),
            "enabled": bool(control.is_enabled()),
        }

    def _validate_native_tree_target(self, target_id, identity) -> str | None:
        reason = self.validate_cached_target(target_id, identity, verify_point=False)
        if reason is not None:
            return reason
        from pywinauto.uia_element_info import UIAElementInfo

        element = self._current_controls[target_id][0].element_info
        root = UIAElementInfo(identity[0])
        if element.process_id not in self._window_control_processes(identity):
            return "target_window_changed"
        for _ in range(64):
            if element is None:
                break
            if element == root:
                return None
            element = element.parent
        return "target_outside_window"

    def prepare_tree_action(self, target_id, identity, action) -> bool:
        """Validate a native action without relying on the element's center point."""
        try:
            if self._validate_native_tree_target(target_id, identity) is not None:
                return False
            wrapper, target, _ = self._current_controls[target_id]
            if action == "focus":
                return target.control_type in self._FOCUS_ROLES and bool(
                    wrapper.element_info.element.CurrentIsKeyboardFocusable
                )
            return target.control_type in self._ACTIONABLE_ROLES and wrapper.iface_invoke is not None
        except Exception:
            return False

    def perform_tree_action(self, target_id, identity, action) -> None:
        """Execute a previously prepared action and bind keyboard focus to the selected Edit."""
        from desktop_agent.application.errors import ActionTargetChanged
        from desktop_agent.application.request_steering import check_for_steering

        def revalidate():
            check_request_cancelled()
            check_for_steering()
            if not self.prepare_tree_action(target_id, identity, action):
                raise ActionTargetChanged("accessible_target_changed_after_approval")

        if action == "invoke":
            self.invoke_target(target_id, identity, validate_after_approval=revalidate)
            return
        callback = getattr(self, "_action_approval", None)
        if callback:
            callback("Focus control", self._current_controls[target_id][1].name)
        revalidate()
        control = self._current_controls[target_id][0]
        control.element_info.element.SetFocus()
        if not self._wait_for_accessibility_change(
            identity, lambda: self.tree_target_has_focus(target_id, identity),
            timeout=0.35, check=check_request_cancelled,
        ):
            raise ActionTargetChanged("accessible_focus_unconfirmed")

    def tree_target_has_focus(self, target_id, identity) -> bool:
        """Verify the focused element independently of bounds that change on focus."""
        try:
            wrapper, target, target_window = self._current_controls[target_id]
            if (
                identity != target_window
                or self.foreground_identity() != identity
                or target.control_type not in self._FOCUS_ROLES
                or not wrapper.is_visible() or not wrapper.is_enabled()
            ):
                return False
            expected = wrapper.element_info
            focused = focused_uia_control().element_info
            if focused == expected:
                return self.foreground_identity() == identity
            if target.control_type != "ComboBox" or focused.control_type != "Edit":
                return False
            for _ in range(12):
                focused = focused.parent
                if focused is None or focused.process_id != expected.process_id:
                    return False
                if focused == expected:
                    return self.foreground_identity() == identity
        except Exception:
            return False
        return False

    def validate_cached_target(
        self,
        target_id: str,
        expected_foreground_identity: tuple[int, int],
        *,
        verify_point: bool = True,
    ) -> str | None:
        """Recheck one retained element and its current hit point without a tree scan."""
        entry = self._current_controls.get(target_id)
        if entry is None:
            return "target_not_cached"
        control, target, window_identity = entry
        try:
            if self.foreground_identity() != expected_foreground_identity:
                return "foreground_changed"
            if self._process_id_for_window(window_identity[0]) != window_identity[1]:
                return "target_window_changed"
            if not control.is_enabled() or not control.is_visible():
                return "target_unavailable"
            bounds = self._rectangle(control.rectangle())
            element = control.element_info
            current_id = self._target_id(
                window_identity[0],
                window_identity[1],
                str(element.name or "").strip()[: self._MAX_LABEL_LENGTH],
                str(element.control_type or "").strip(),
                str(element.automation_id or "")[: self._MAX_LABEL_LENGTH],
                bounds,
            )
            if current_id != target_id or bounds != target.rectangle:
                return "target_changed"
            left, top, right, bottom = bounds
            window_left, window_top, window_right, window_bottom = self.window_bounds_for_identity(
                window_identity
            )
            if not (
                window_left <= left < right <= window_right
                and window_top <= top < bottom <= window_bottom
            ):
                return "target_outside_window"
            point = ((left + right) // 2, (top + bottom) // 2)
            if verify_point and not self.target_at_point(target_id, point):
                return "target_obscured_at_click_point"
            if target.process_id is not None and (
                target.process_id != element.process_id
                or (
                    verify_point and target.process_id != window_identity[1]
                    and not self.uia_element_belongs_to_window_at_point(point, window_identity, target.process_id)
                )
            ):
                return "target_window_changed"
            if self.foreground_identity() != expected_foreground_identity:
                return "foreground_changed"
            return None
        except Exception:
            return "target_validation_unavailable"

    @staticmethod
    def _rectangle(rectangle: object) -> tuple[int, int, int, int]:
        return (
            int(rectangle.left),
            int(rectangle.top),
            int(rectangle.right),
            int(rectangle.bottom),
        )

    @staticmethod
    def _process_id_for_window(handle: int) -> int:
        """Read the owning process for one observed Windows window handle."""
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        process_id = wintypes.DWORD()
        get_window_thread_process_id = user32.GetWindowThreadProcessId
        get_window_thread_process_id.argtypes = (
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        )
        get_window_thread_process_id.restype = wintypes.DWORD
        if not get_window_thread_process_id(handle, ctypes.byref(process_id)):
            raise RuntimeError("Could not identify the taskbar process.")
        return int(process_id.value)

    @staticmethod
    def _target_id(
        window_handle: int,
        process_id: int,
        name: str,
        control_type: str,
        automation_id: str,
        bounds: tuple[int, int, int, int],
    ) -> str:
        identity = "\0".join(
            (
                str(window_handle),
                str(process_id),
                name.casefold(),
                control_type,
                automation_id,
                ",".join(map(str, bounds)),
            )
        )
        return sha256(identity.encode("utf-8")).hexdigest()[:16]
