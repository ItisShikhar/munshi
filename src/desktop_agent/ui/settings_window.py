"""Settings window. Widgets delegate operations to SettingsService."""

import re
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Thread
from time import monotonic

from PySide6.QtCore import (
    QByteArray,
    QEvent,
    QObject,
    QPoint,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyleFactory,
    QVBoxLayout,
    QWidget,
)
from pyside6_shadcn_widgets.components import (
    Input as ShadcnInput,
)
from pyside6_shadcn_widgets.components import (
    Switch as ShadcnSwitch,
)

from desktop_agent.application.audio_input_device_service import AudioInputDeviceService
from desktop_agent.application.errors import AudioDeviceError, SettingsError
from desktop_agent.application.ports import VoiceRequestDiagnostics
from desktop_agent.application.settings_service import ConnectionCheck, SettingsService
from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.providers import DECISION_MODELS, PROVIDERS, TRANSCRIPTION_MODELS, Provider, thinking_levels
from desktop_agent.domain.settings import AppSettings
from desktop_agent.ui.compact_dialog import AppMessageBox as QMessageBox
from desktop_agent.i18n import available_languages, source_key, translate
from desktop_agent.infrastructure.paths import diagnostics_root_path
from desktop_agent.infrastructure.providers.model_catalog import (
    fetch_catalog,
    fetch_speed,
    friendly_model_label,
    local_call_speeds,
    model_capability,
    model_details,
    model_metrics,
)
from desktop_agent.product_metadata import DEKHO_MODEL_URL
from desktop_agent.infrastructure.icon_model_download import DEFAULT_ICON_MODEL_REPO, download_icon_model, icon_model_dir
from desktop_agent.platform.windows.window_backdrop import (
    enable_acrylic_backdrop,
    set_title_bar_appearance,
)
from desktop_agent.ui.icons import lucide_icon, lucide_renderer
from desktop_agent.ui.approval_menu import ApprovalModeComboBox
from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, SETTINGS, SPACING, TYPE
from desktop_agent.ui.flow_layout import WrappingButtonLayout as _WrappingButtonLayout  # noqa: F401
from desktop_agent.ui.microphone_level_meter import MicrophoneLevelMeter
from desktop_agent.ui.settings_controls import (
    MODEL_CAPABILITY_ROLE,
    MODEL_DETAILS_ROLE,
    MODEL_METRICS_ROLE,
    SettingsButton,
    SettingsComboBox,
    SettingsReorderList,
    SettingsTertiaryIconButton,
    SettingsUsageTable,
)
from desktop_agent.ui.surfaces import panel_border_color, workspace_surfaces
from desktop_agent.ui.theme import (
    ACRYLIC_PANEL_RGBA, ACRYLIC_SURFACE_ALPHA, BRAND_BLUE, BRAND_BLUE_HOVER, WHITE, feature_color, render_settings_colors, settings_color,
    settings_palette, theme_for,
)
from desktop_agent.ui.typography import medium_ui_font
from desktop_agent.ui.wordmark import render_sidebar_wordmark

_MODEL_REASONING_EFFORT_ROLE = int(Qt.ItemDataRole.UserRole) + 1
_SETTINGS_ROW_GAP = SPACING.standard
_SETTINGS_SECTION_GAP = SPACING.settings_section


class _WarmupSpinner(QWidget):
    """A small theme-aware activity indicator for local model startup."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(CONTROL_SIZE.warmup_spinner, CONTROL_SIZE.warmup_spinner)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(65)
        self._timer.timeout.connect(self._advance)

    def set_running(self, running):
        self.setVisible(running)
        if running:
            self._timer.start()
        else:
            self._timer.stop()

    def _advance(self):
        self._angle = (self._angle + 30) % 360
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = self.palette().color(QPalette.ColorRole.WindowText)
        color.setAlpha(180)
        pen = QPen(color, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(QRectF(2, 2, 10, 10), self._angle * 16, 245 * 16)


class _SettingsSurface(QWidget):
    """Paint the shell and its inset content panel over the system backdrop."""

    def __init__(self, content: QWidget, parent: QWidget) -> None:
        super().__init__(parent)
        self._content = content
        self._chrome = QColor()
        self._panel = QColor()
        self._border = QColor()

    def set_colors(self, *, chrome: QColor, panel: QColor, border: QColor) -> None:
        self._chrome = chrome
        self._panel = panel
        self._border = border
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = 0 if self.window().isMaximized() or self.window().isFullScreen() else CORNERS.window
        width, height = self.width(), self.height()
        shell = QPainterPath()
        shell.moveTo(0, 0)
        shell.lineTo(width, 0)
        shell.lineTo(width, height - radius)
        shell.quadTo(width, height, width - radius, height)
        shell.lineTo(radius, height)
        shell.quadTo(0, height, 0, height - radius)
        shell.closeSubpath()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._chrome)
        painter.drawPath(shell)
        # Match the chat panel, which is painted over the sidebar surface.
        painter.setBrush(self._panel)
        painter.setPen(QPen(self._border, 1))
        panel = QRectF(self._content.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(panel, CORNERS.squircle, CORNERS.squircle)


class _SettingsSwitch(ShadcnSwitch):
    """A platform independent switch with native checkbox semantics."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.setText(text)
        self.setAccessibleName(text)
        self.setFixedSize(CONTROL_SIZE.switch_width, CONTROL_SIZE.switch_height)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.isEnabled():
            painter.setOpacity(0.42)
        if self.hasFocus():
            focus_pen = QPen(QColor(theme_for(not bool(self.window().property("lightAppearance"))).switch_focus))
            focus_pen.setWidthF(1.25)
            painter.setPen(focus_pen)
            painter.drawRoundedRect(QRectF(1, 2, 38, 22), 11, 11)

        painter.setPen(Qt.PenStyle.NoPen)
        theme = theme_for(not bool(self.window().property("lightAppearance")))
        track = BRAND_BLUE if self.isChecked() else theme.switch_off
        if self.underMouse() and self.isEnabled():
            track = BRAND_BLUE_HOVER if self.isChecked() else theme.switch_off_hover
        painter.setBrush(QColor(track))
        painter.drawRoundedRect(QRectF(4, 5, 32, 16), 8, 8)
        painter.setBrush(QColor(WHITE))
        painter.drawEllipse(QRectF(22 if self.isChecked() else 6, 7, 12, 12))


class _SettingsInput(ShadcnInput):
    """A shadcn input using Munshi's settings theme."""

    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet("")


class _DurationSlider(QWidget):
    """Cursor duration slider with a precise, readable value."""

    valueChanged = Signal(float)

    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setObjectName("settingsDurationSlider")
        self.slider.setRange(20, 300)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(10)
        self.slider.setMinimumHeight(30)
        self.slider.setAccessibleName("Pointer movement duration")
        self.value_label = QLabel()
        self.value_label.setObjectName("settingsSliderValue")
        self.value_label.setMinimumWidth(48)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)
        self.slider.valueChanged.connect(self._on_value_changed)
        self._on_value_changed(self.slider.value())

    def value(self) -> float:
        return self.slider.value() / 100

    def setValue(self, value: float) -> None:
        self.slider.setValue(round(value * 100))

    def _on_value_changed(self, value: int) -> None:
        seconds = value / 100
        label = f"{seconds:.2f} s"
        self.value_label.setText(label)
        self.slider.setAccessibleDescription(f"{seconds:.2f} seconds")
        self.valueChanged.emit(seconds)


class _IconModelControls(QWidget):
    width_changed = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.width_changed.emit()


class _ResponsiveSettingsRow(QWidget):
    """Stack controls at narrow widths and reserve room for wrapped copy."""

    def __init__(self, *, break_width: int = 620) -> None:
        super().__init__()
        self._break_width = break_width
        self._row_layout = QHBoxLayout(self)
        self._control_layout = None
        self._control_field = None
        self._wide_control = None
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        height = self._row_layout.totalHeightForWidth(width)
        field = self._wide_control or self._control_field
        if field is not None:
            height = max(height, field.minimumSizeHint().height(), field.minimumHeight())
        return height

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        stacked = event.size().width() < self._break_width
        direction = (
            QHBoxLayout.Direction.TopToBottom
            if stacked else QHBoxLayout.Direction.LeftToRight
        )
        changed = self._row_layout.direction() != direction
        if changed:
            self._row_layout.setDirection(direction)
        if self._wide_control is not None:
            self._row_layout.setAlignment(
                self._wide_control,
                (Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
                | Qt.AlignmentFlag.AlignTop,
            )
        if self._control_layout is not None:
            spacer = self._control_layout.itemAt(0).spacerItem()
            if spacer is not None:
                spacer.changeSize(
                    0, 0,
                    QSizePolicy.Policy.Fixed if stacked else QSizePolicy.Policy.Expanding,
                    QSizePolicy.Policy.Minimum,
                )
            if self._control_field is not None:
                if isinstance(self._control_field, QLabel) and not self._control_field.property("usageList"):
                    self._control_field.setAlignment(
                        (Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
                        | Qt.AlignmentFlag.AlignVCenter
                    )
                self._control_layout.setAlignment(
                    self._control_field,
                    (Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignRight)
                    | Qt.AlignmentFlag.AlignTop,
                )
            self._control_layout.invalidate()
        self._row_layout.invalidate()
        required = self.heightForWidth(event.size().width())
        if required >= 0 and self.minimumHeight() != required:
            self.setMinimumHeight(required)
            self.updateGeometry()
        elif changed:
            self.updateGeometry()


class _SettingsWheelForwarder(QObject):
    """Scroll the settings page when a wheel event reaches a value control."""

    def __init__(self, scroll_area: QScrollArea) -> None:
        super().__init__(scroll_area)
        self._scroll_area = scroll_area

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            QApplication.sendEvent(self._scroll_area.viewport(), event)
            return True
        return super().eventFilter(watched, event)


class _ConnectionCheckWorker(QThread):
    """Run a provider request off the Qt event loop."""

    completed = Signal(object)

    def __init__(
        self,
        service: SettingsService,
        provider: Provider,
        model_id: str,
        api_key: str | None,
    ) -> None:
        super().__init__()
        self._service = service
        self._provider = provider
        self._model_id = model_id
        self._api_key = api_key

    def run(self) -> None:
        result = self._service.test_connection(
            self._provider,
            self._model_id,
            self._api_key,
        )
        self.completed.emit(result)
        self._api_key = None


class SettingsWindow(QMainWindow):
    """Configure provider access and local interaction preferences."""

    text_request_submitted = Signal(str)
    text_request_cancelled = Signal()
    back_to_app_requested = Signal()
    toast_monitor_mode_saved = Signal(str)
    active_cursor_style_saved = Signal(str)
    cursor_companion_saved = Signal(str)
    cursor_companion_visibility_saved = Signal(str)
    reduce_motion_saved = Signal(str)
    language_saved = Signal(str)
    mouse_trail_saved = Signal(bool)
    local_diagnostics_saved = Signal(bool)
    activation_hotkey_saved = Signal(str)
    auto_download_updates_saved = Signal(bool)
    voice_preferences_saved = Signal()
    approval_mode_saved = Signal(str)
    decision_model_status = Signal(str, str, str)
    model_warmup_status = Signal(str, str)
    model_catalog_loaded = Signal(object, object, object, bool)
    icon_model_downloaded = Signal(bool, str)

    def __init__(
        self,
        service: SettingsService,
        audio_device_service: AudioInputDeviceService,
        diagnostics: VoiceRequestDiagnostics,
        *,
        audio_level_worker_factory: Callable[[AudioInputDevice | None], object] | None = None,
    ) -> None:
        super().__init__()
        self._service = service
        self._audio_device_service = audio_device_service
        self._diagnostics = diagnostics
        self._audio_level_worker_factory = audio_level_worker_factory
        self._settings = service.load()
        self._system_dark_fallback = (
            QApplication.palette().color(QPalette.ColorRole.Window).lightness() < 128
        )
        self._worker: _ConnectionCheckWorker | None = None
        self._close_guard: Callable[[], bool] | None = None
        self._audio_input_devices: dict[int, AudioInputDevice] = {}
        self._decision_availability_checker = None
        self._decision_check_inflight = False
        self._model_catalog = {}
        self._model_speeds = {}
        self._local_model_speeds = {}
        self._model_catalog_inflight = False
        self._model_catalog_checked = 0.0
        self._ui_zoom = 1.0

        self.setWindowTitle(translate("settings.title"))
        self.setMinimumWidth(620)
        self._build_ui()
        self.model_warmup_status.connect(self.set_model_warmup_status)
        self._load_settings()
        self._setup_model_details()
        self._translate_widget_tree(self.centralWidget())
        self._setup_auto_save()
        sidebar = self._settings_sidebar
        margins = sidebar.widget().layout().contentsMargins()
        widest_item = max(
            button.sizeHint().width() for button in self._settings_navigation.buttons()
        )
        scrollbar_width = sidebar.verticalScrollBar().sizeHint().width()
        sidebar_width = max(
            250, widest_item + margins.left() + margins.right() + scrollbar_width + 1
        )
        sidebar.setFixedWidth(sidebar_width)
        self.setMinimumWidth(max(self.minimumWidth(), sidebar_width + 372))

    def set_sidebar_item_height(self, height: int) -> None:
        """Match navigation items to the main sidebar's Settings action."""
        for button in (*self._settings_navigation.buttons(), self.back_to_app_button):
            button.setFixedHeight(height)

    def set_ui_zoom(self, factor: float) -> None:
        """Scale settings text without changing the saved appearance preference."""
        self._ui_zoom = factor
        for widget in (self, *self.findChildren(QWidget)):
            base = getattr(widget, "_munshi_base_font", None)
            if base is None:
                base = QFont(widget.font())
                widget._munshi_base_font = base
            font = QFont(base)
            if base.pixelSize() > 0:
                font.setPixelSize(max(1, round(base.pixelSize() * factor)))
            elif base.pointSizeF() > 0:
                font.setPointSizeF(base.pointSizeF() * factor)
            widget.setFont(font)
        self._apply_appearance()

    @Slot(str, str)
    def set_model_warmup_status(self, state: str, detail: str) -> None:
        loading = state == "loading"
        failed = state == "failed"
        self._model_warmup_spinner.set_running(loading)
        self._model_warmup_label.setProperty("failed", failed)
        self._model_warmup_label.style().unpolish(self._model_warmup_label)
        self._model_warmup_label.style().polish(self._model_warmup_label)
        if loading:
            self._model_warmup_label.setText(
                "Loading local models..." if not detail else f"Loading {detail}..."
            )
        elif failed:
            self._model_warmup_label.setText("Some local models could not load")
        else:
            self._model_warmup_label.clear()
        self._model_warmup_label.setToolTip(detail if failed else "")
        self._model_warmup_label.setVisible(loading or failed)

    @staticmethod
    def _translate_widget_tree(root: QWidget) -> None:
        """Localize every static string exposed by the Settings widget tree."""

        def localized(widget, field, current):
            current = current.replace("&&", "&")
            source_property = f"_translation_{field}_source"
            rendered_property = f"_translation_{field}_rendered"
            source = widget.property(source_property)
            if not source or current != widget.property(rendered_property):
                source = source_key(current)
                widget.setProperty(source_property, source)
            result = translate(source)
            widget.setProperty(rendered_property, result)
            return result

        for widget in (root, *root.findChildren(QWidget)):
            if widget.windowTitle():
                widget.setWindowTitle(localized(widget, "title", widget.windowTitle()))
            if widget.toolTip():
                widget.setToolTip(localized(widget, "tooltip", widget.toolTip()))
            if isinstance(widget, (QLabel, QPushButton, QCheckBox)):
                if widget.text():
                    label = localized(widget, "text", widget.text())
                    if widget.objectName() == "settingsNavItem":
                        # Qt treats single ampersands in button text as keyboard mnemonics.
                        widget.setAccessibleName(label)
                        label = label.replace("&", "&&")
                    widget.setText(label)
                    if isinstance(widget, _SettingsSwitch):
                        widget.setAccessibleName(widget.text())
            if isinstance(widget, QGroupBox) and widget.title():
                widget.setTitle(localized(widget, "group", widget.title()))
            if isinstance(widget, QComboBox):
                with QSignalBlocker(widget):
                    for index in range(widget.count()):
                        if widget.objectName() != "languageSelector":
                            current = widget.itemText(index)
                            source = widget.itemData(index, 1400)
                            last = widget.itemData(index, 1401)
                            if not source or current != last:
                                source = source_key(current)
                            result = translate(source)
                            widget.setItemData(index, source, 1400)
                            widget.setItemData(index, result, 1401)
                            widget.setItemText(index, result)
                if widget.placeholderText():
                    widget.setPlaceholderText(
                        localized(widget, "placeholder", widget.placeholderText())
                    )
            if isinstance(widget, QLineEdit) and widget.placeholderText():
                widget.setPlaceholderText(
                    localized(widget, "placeholder", widget.placeholderText())
                )
            if isinstance(widget, (QSpinBox, QDoubleSpinBox)):
                if widget.specialValueText():
                    widget.setSpecialValueText(
                        localized(widget, "special", widget.specialValueText())
                    )
                if widget.suffix():
                    widget.setSuffix(localized(widget, "suffix", widget.suffix()))
            if isinstance(widget, QListWidget):
                for index in range(widget.count()):
                    item = widget.item(index)
                    item.setText(translate(source_key(item.text())))

    @staticmethod
    def _navigation_icon(
        title: str,
        color: str = settings_color("secondary", True),
        selected_color: str = theme_for(True).text,
    ) -> QIcon:
        names = {
            "Back to app": "arrow-up",
            "Preferences": "settings-2",
            "Voice": "microphone",
            "Pointer": "cursor",
            "Privacy": "shield-check",
            "Models & providers": "stack",
            "Screen understanding": "monitor",
            "Diagnostics": "heartbeat",
            "Advanced": "code",
            "Test actions": "play-circle",
        }
        icon = QIcon()
        for state, icon_color in (
            (QIcon.State.Off, color),
            (QIcon.State.On, selected_color),
        ):
            renderer = lucide_renderer(names[title], icon_color)
            pixmap = QPixmap(36, 36)
            pixmap.setDevicePixelRatio(2)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if title == "Back to app":
                painter.translate(9, 9)
                painter.rotate(-90)
                painter.translate(-9, -9)
            renderer.render(painter, QRectF(0, 0, 18, 18))
            painter.end()
            icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
            icon.addPixmap(pixmap, QIcon.Mode.Selected, state)
        return icon

    def _build_ui(self) -> None:
        provider_form = QFormLayout()

        self.provider_combo = SettingsComboBox()
        for provider in PROVIDERS:
            self.provider_combo.addItem(provider.display_name, provider.value)
        provider_index = self.provider_combo.findData(self._settings.selected_provider.value)
        if provider_index >= 0:
            self.provider_combo.setCurrentIndex(provider_index)
        self.provider_label = QLabel("Provider platform")
        provider_form.addRow(self.provider_label, self.provider_combo)

        self.openai_options = QWidget()
        openai_form = QFormLayout(self.openai_options)
        self.openai_reasoning_combo = SettingsComboBox()
        self.openai_verbosity_combo = SettingsComboBox()
        self.openai_summary_combo = SettingsComboBox()
        self.openai_tier_combo = SettingsComboBox()
        self.openai_websocket_combo = SettingsComboBox()
        self.openai_websocket_combo.addItem(translate("HTTP"), "http")
        self.openai_websocket_combo.addItem(translate("WebSocket"), "websocket")
        self.openai_websocket_combo.setToolTip(
            translate("Reuse one connection for the duration of a desktop request.")
        )
        self.openai_programmatic_checkbox = _SettingsSwitch(
            translate("Enable programmatic observations")
        )
        self.openai_programmatic_checkbox.setToolTip(
            translate("Let an OpenAI program combine supported local observations such as OCR.")
        )
        for combo, values in (
            (self.openai_reasoning_combo, tuple(dict.fromkeys(
                effort
                for _, model_id, _ in PROVIDERS[Provider.OPENAI].visual_models
                for effort in thinking_levels(model_id)
            ))),
            (self.openai_verbosity_combo, ("low", "medium", "high")),
            (self.openai_summary_combo, ("none", "auto", "concise", "detailed")),
            (self.openai_tier_combo, ("default", "auto", "fast", "flex")),
        ):
            for value in values:
                combo.addItem(translate("Extra high" if value == "xhigh" else value.capitalize()), value)
        openai_form.addRow(translate("Reasoning effort"), self.openai_reasoning_combo)
        openai_form.addRow(translate("Verbosity"), self.openai_verbosity_combo)
        openai_form.addRow(translate("Reasoning summary"), self.openai_summary_combo)
        openai_form.addRow(translate("Service tier"), self.openai_tier_combo)
        openai_form.addRow(translate("Transport"), self.openai_websocket_combo)
        openai_form.addRow(self.openai_programmatic_checkbox)
        self.openai_tier_combo.setToolTip(
            translate("Fast and flex tiers may have different pricing and availability.")
        )
        provider_form.addRow(self.openai_options)

        self.model_combo = SettingsComboBox()
        self.model_combo.setPlaceholderText("Choose a planner model or enter a model ID")
        self.model_combo.setToolTip(
            "Select a model and reasoning effort for screenshot planning and grounding. "
            "Custom model IDs use the currently saved reasoning effort."
        )
        self.visual_model_label = QLabel("Vision planner model")
        provider_form.addRow(self.visual_model_label, self.model_combo)

        self.text_model_combo = SettingsComboBox()
        self.text_model_combo.setToolTip(
            "Used for request planning while the conversation contains only text. "
            "If a planning tool returns an image, the vision model handles the following calls."
        )
        self.text_model_label = QLabel("Text planner model")
        provider_form.addRow(self.text_model_label, self.text_model_combo)

        self.verification_model_combo = SettingsComboBox()
        self.verification_model_combo.setToolTip(
            translate(
                "Used when a local plan requests a final check using OCR text. "
                "If the text is inconclusive, Munshi can continue with visual guidance."
            )
        )
        self.verification_model_label = QLabel(translate("Text verification model"))
        provider_form.addRow(self.verification_model_label, self.verification_model_combo)

        self.decision_models_checkbox = _SettingsSwitch(
            translate("settings.decision_models_enabled")
        )
        self.decision_models_checkbox.setToolTip(translate("settings.ocr_decision_help"))
        provider_form.addRow(self.decision_models_checkbox)
        self.decision_model_combo = SettingsComboBox()
        self.tool_filtering_checkbox = _SettingsSwitch(translate("settings.tool_filtering_enabled"))
        for model_id in DECISION_MODELS:
            self.decision_model_combo.addItem(model_id, model_id)
        self.decision_model_combo.setToolTip(translate("settings.decision_model_help"))
        provider_form.addRow(translate("settings.decision_model"), self.decision_model_combo)
        self.tool_filtering_checkbox.setToolTip(translate("settings.tool_filtering_help"))
        provider_form.addRow(self.tool_filtering_checkbox)
        self.decision_availability_label = QLabel("")
        self.decision_availability_label.setWordWrap(True)
        self.decision_availability_label.hide()
        provider_form.addRow("", self.decision_availability_label)
        self._decision_unavailable_generation = {}
        self.decision_model_status.connect(self._decision_model_status_changed)
        self.decision_model_combo.popupOpening.connect(self._refresh_decision_model_availability)
        self.planning_model = QLabel("Uses the vision planner model")
        self.planning_model.setToolTip(
            "When a screenshot is needed, Munshi uses the vision planner model "
            "to interpret it and locate controls."
        )
        provider_form.addRow("Screenshot grounding", self.planning_model)

        self.planner_token_limit = QSpinBox()
        self.planner_token_limit.setRange(128, 32768)
        self.planner_token_limit.setSingleStep(128)
        self.planner_token_limit.setToolTip(
            "Maximum output tokens per planner model call, including reasoning and tool calls. "
            "A task may make several calls. Higher limits can increase cost and latency."
        )
        provider_form.addRow("Max output tokens per planner call", self.planner_token_limit)
        self.llm_retry_count = QSpinBox()
        self.llm_retry_count.setRange(0, 6)
        self.llm_retry_count.setToolTip(
            "Retries after temporary model or provider network failures. Zero disables retries."
        )
        provider_form.addRow("Model call retries", self.llm_retry_count)
        self.llm_retry_delay = QDoubleSpinBox()
        self.llm_retry_delay.setRange(0.1, 10.0)
        self.llm_retry_delay.setSingleStep(0.5)
        self.llm_retry_delay.setSuffix(" seconds")
        self.llm_retry_delay.setToolTip("Wait time between temporary network failure retries.")
        provider_form.addRow("Retry delay", self.llm_retry_delay)
        self.token_usage_label = SettingsUsageTable()
        self.token_usage_label.setToolTip(
            "Provider-reported tokens and cost saved by Munshi from now on. Earlier requests, "
            "connection checks, and cost data not returned by the provider are excluded. "
            "Reasoning tokens are included in output tokens. "
            "Deleting diagnostics removes them from these totals."
        )
        provider_form.addRow("Recorded API usage", self.token_usage_label)

        self.transcription_provider_combo = SettingsComboBox()
        self.transcription_provider_combo.addItem(translate("Same as planner"), "")
        for voice_provider in PROVIDERS:
            self.transcription_provider_combo.addItem(voice_provider.display_name, voice_provider.value)
        selected_voice_provider = self._settings.transcription_provider
        self.transcription_provider_combo.setCurrentIndex(
            self.transcription_provider_combo.findData(selected_voice_provider.value if selected_voice_provider else "")
        )
        provider_form.addRow("Transcription platform", self.transcription_provider_combo)
        self.transcription_model_combo = SettingsComboBox()
        self.transcription_model_input = _SettingsInput()
        self.transcription_model_input.setPlaceholderText("Enter a model ID")
        self.transcription_model_label = QLabel("Transcription model")
        provider_form.addRow(self.transcription_model_label, self.transcription_model_combo)

        self.microphone_combo = SettingsComboBox()
        self.microphone_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.microphone_combo.setMinimumContentsLength(16)
        self.microphone_combo.setMaximumWidth(260)
        self.microphone_combo.currentTextChanged.connect(self.microphone_combo.setToolTip)
        self.microphone_combo.currentIndexChanged.connect(self._update_microphone_status)
        self.refresh_microphones_button = SettingsTertiaryIconButton("arrow-clockwise", translate("Refresh"))
        self.refresh_microphones_button.clicked.connect(self._refresh_microphone_devices)
        microphone_row = QWidget()
        microphone_row.setMaximumWidth(350)
        microphone_layout = QVBoxLayout(microphone_row)
        microphone_layout.setContentsMargins(0, 0, 0, 0)
        microphone_layout.setSpacing(SPACING.related)
        microphone_controls = QHBoxLayout()
        microphone_controls.setSpacing(SETTINGS.microphone_gap)
        microphone_controls.addWidget(self.microphone_combo, 1)
        microphone_controls.addWidget(self.refresh_microphones_button)
        microphone_layout.addLayout(microphone_controls)
        self.microphone_status = QLabel()
        self.microphone_status.setObjectName("microphoneStatus")
        self.microphone_status.setWordWrap(True)
        self.microphone_status.setTextFormat(Qt.TextFormat.PlainText)
        self.microphone_status.hide()
        microphone_layout.addWidget(self.microphone_status)
        provider_form.addRow("Microphone", microphone_row)
        self.microphone_level_meter = MicrophoneLevelMeter(
            self._selected_audio_device_for_test,
            worker_factory=self._audio_level_worker_factory,
            switch_factory=_SettingsSwitch,
        )
        self.microphone_level_meter.running_changed.connect(
            self._on_microphone_test_running_changed
        )
        provider_form.addRow("Input level", self.microphone_level_meter)

        self.api_key_input = _SettingsInput()
        self.api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_input.setPlaceholderText("Enter API key")
        self.api_key_label = QLabel("Provider API key")
        self.delete_key_button = SettingsButton("")
        self.delete_key_button.setFixedSize(CONTROL_SIZE.delete_button, CONTROL_SIZE.delete_button)
        self.delete_key_button.setIconSize(QSize(18, 18))
        self.delete_key_button.setAccessibleName("Delete saved provider key")
        self.delete_key_button.clicked.connect(self._delete_key)
        trash_path = (
            Path(__file__).resolve().parent.parent / "assets" / "icons" / "lucide" / "trash.svg"
        )
        trash = trash_path.read_bytes().replace(b"currentColor", feature_color("delete_key", True).encode("ascii"))
        renderer = QSvgRenderer(QByteArray(trash))
        pixmap = QPixmap(36, 36)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()
        pixmap.setDevicePixelRatio(2)
        self.delete_key_button.setIcon(QIcon(pixmap))
        self.key_input_container = QWidget()
        key_status_layout = QHBoxLayout(self.key_input_container)
        key_status_layout.setContentsMargins(0, 0, 0, 0)
        key_status_layout.setSpacing(SETTINGS.key_action_gap)
        key_status_layout.addWidget(self.api_key_input, 1)
        key_status_layout.addWidget(self.delete_key_button)
        provider_form.addRow(self.api_key_label, self.key_input_container)

        self.decision_provider_combo = SettingsComboBox()
        self.decision_provider_combo.addItem("OpenRouter", Provider.OPENROUTER.value)
        self.decision_api_key_input = _SettingsInput()
        self.decision_api_key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.decision_api_key_input.setPlaceholderText("Enter an OpenRouter key")
        self.decision_delete_key_button = SettingsButton("")
        self.decision_delete_key_button.setFixedSize(CONTROL_SIZE.delete_button, CONTROL_SIZE.delete_button)
        self.decision_delete_key_button.setIconSize(QSize(18, 18))
        self.decision_delete_key_button.setIcon(QIcon(pixmap))
        self.decision_delete_key_button.setAccessibleName("Delete saved OpenRouter key")
        self.decision_delete_key_button.setToolTip(
            "Delete the saved OpenRouter key from Windows Credential Manager."
        )
        self.decision_delete_key_button.clicked.connect(self._delete_decision_key)
        self.decision_key_input_container = QWidget()
        decision_key_layout = QHBoxLayout(self.decision_key_input_container)
        decision_key_layout.setContentsMargins(0, 0, 0, 0)
        decision_key_layout.setSpacing(SETTINGS.key_action_gap)
        decision_key_layout.addWidget(self.decision_api_key_input, 1)
        decision_key_layout.addWidget(self.decision_delete_key_button)

        screen_map_group = QGroupBox("Screen map")
        screen_map_form = QFormLayout(screen_map_group)
        self.screen_map_first_checkbox = _SettingsSwitch("Use screen map first")
        self.screen_map_first_checkbox.setToolTip(
            "Use local text and icon labels before sending a screenshot to the vision planner. "
            "The planner can request a screenshot when it needs one."
        )
        screen_map_form.addRow("Visual grounding", self.screen_map_first_checkbox)
        self.screen_map_text_limit = QSpinBox()
        self.screen_map_text_limit.setRange(1, 1000)
        self.screen_map_text_limit.setToolTip(
            "Maximum number of OCR text entries included in a screen map."
        )
        screen_map_form.addRow("Maximum text entries", self.screen_map_text_limit)
        self.icon_model_combo = SettingsComboBox()
        self.icon_model_combo.addItem("Dekho UI CLIP", "bundled")
        self.icon_model_combo.addItem(translate("Custom Hugging Face model"), "custom")
        self.icon_model_repository = _SettingsInput()
        self.icon_model_repository.setText(self._settings.icon_model_repository or DEFAULT_ICON_MODEL_REPO)
        self.icon_model_repository.setPlaceholderText("owner/model")
        self.icon_model_download_button = SettingsButton(translate("Download model"))
        self.icon_model_download_button.setToolTip(translate("Not installed. Compatible Dekho-format models only."))
        self.icon_model_status = QLabel()
        self.icon_model_status.setObjectName("settingsNote")
        self.icon_model_status.setWordWrap(True)
        self.icon_model_link = QLabel(f'<a href="{DEKHO_MODEL_URL}">Dekho UI CLIP - Hugging Face</a>')
        self.icon_model_link.setOpenExternalLinks(True)
        self.icon_model_link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.icon_model_controls = _IconModelControls()
        icon_model_layout = QVBoxLayout(self.icon_model_controls)
        icon_model_layout.setContentsMargins(0, 0, 0, 0)
        icon_model_layout.setSpacing(SPACING.icon_gap)
        icon_model_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        for widget in (self.icon_model_combo, self.icon_model_repository, self.icon_model_download_button, self.icon_model_status, self.icon_model_link):
            icon_model_layout.addWidget(widget)
        self.icon_model_combo.setCurrentIndex(self.icon_model_combo.findData(self._settings.icon_model_source))
        self.icon_model_combo.currentIndexChanged.connect(self._update_icon_model_ui)
        self.icon_model_controls.width_changed.connect(self._update_icon_model_ui)
        self.icon_model_repository.textChanged.connect(self._update_icon_model_ui)
        self.icon_model_download_button.clicked.connect(self._download_icon_model)
        self.icon_model_downloaded.connect(self._on_icon_model_downloaded)
        self._update_icon_model_ui()
        screen_map_form.addRow("Icon model", self.icon_model_controls)

        readiness_group = QGroupBox(translate("settings.launch_readiness"))
        readiness_form = QFormLayout(readiness_group)
        self.launch_readiness_classifier_combo = SettingsComboBox()
        for name in ("mobilenet-v4-small", "off"):
            self.launch_readiness_classifier_combo.addItem(
                translate(f"settings.launch_readiness_classifier.{name}"),
                name,
            )
        if self._settings.launch_readiness_classifier == "mobilenet-v3-small":
            self.launch_readiness_classifier_combo.addItem(
                "MobileNet-v3 Small (no longer available)",
                "mobilenet-v3-small",
            )
            self.launch_readiness_classifier_combo.model().item(
                self.launch_readiness_classifier_combo.count() - 1
            ).setEnabled(False)
        readiness_form.addRow(
            translate("settings.launch_readiness_classifier"),
            self.launch_readiness_classifier_combo,
        )
        self.launch_readiness_attempts = QSpinBox()
        self.launch_readiness_attempts.setRange(1, 8)
        self.launch_readiness_attempts.setToolTip(
            translate("settings.launch_readiness_attempts_help")
        )
        readiness_form.addRow(
            translate("settings.launch_readiness_attempts"),
            self.launch_readiness_attempts,
        )

        self.launch_readiness_combo = SettingsComboBox()
        for mode in ("image", "text", "off"):
            self.launch_readiness_combo.addItem(
                translate(f"settings.launch_readiness.{mode}"), mode
            )
        self.launch_readiness_combo.setToolTip(translate("settings.launch_readiness_help"))
        readiness_form.addRow(
            translate("settings.launch_readiness_evidence"),
            self.launch_readiness_combo,
        )

        self.launch_readiness_cycles = QSpinBox()
        self.launch_readiness_cycles.setRange(1, 8)
        self.launch_readiness_cycles.setToolTip(translate("settings.launch_readiness_cycles_help"))
        readiness_form.addRow(
            translate("settings.launch_readiness_cycles"), self.launch_readiness_cycles
        )

        text_request_group = QGroupBox("Test desktop actions with text")
        text_request_layout = QVBoxLayout(text_request_group)
        text_request_hint = QLabel(
            "Enter a request and Munshi starts it automatically. Munshi skips the mic and "
            "transcription. Every request is planned as a "
            "Guide or Click action. If no safe action fits, Munshi does nothing."
        )
        text_request_hint.setWordWrap(True)
        text_request_layout.addWidget(text_request_hint)
        self.text_request_status = QLabel("No text request queued.")
        self.text_request_status.setWordWrap(True)
        text_request_layout.addWidget(self.text_request_status)
        text_request_row = QHBoxLayout()
        self.text_request_input = _SettingsInput()
        self.text_request_input.setPlaceholderText("Enter a request for Munshi")
        self.text_request_input.returnPressed.connect(self._submit_text_request)
        self.send_text_request_button = SettingsButton("Queue request")
        self.send_text_request_button.clicked.connect(self._submit_text_request)
        self.cancel_text_request_button = SettingsButton("Cancel queued request")
        self.cancel_text_request_button.setEnabled(False)
        self.cancel_text_request_button.clicked.connect(lambda: self.text_request_cancelled.emit())
        text_request_layout.addWidget(self.text_request_input)
        text_request_row.addWidget(self.send_text_request_button)
        text_request_row.addWidget(self.cancel_text_request_button)
        text_request_row.addStretch(1)
        text_request_layout.addLayout(text_request_row)

        self.hotkey_combo = SettingsComboBox()
        self.hotkey_combo.addItem(translate("Double-tap Left Ctrl"), "double-left-ctrl")
        self.hotkey_combo.addItem(translate("Hold Left Ctrl"), "hold-left-ctrl")
        self.hotkey_combo.addItem(translate("Disabled"), "disabled")
        self.hotkey_combo.setToolTip(translate("settings.activation_gesture_help"))
        self.sounds_enabled_checkbox = _SettingsSwitch("Play sounds")
        self.sound_checkbox = _SettingsSwitch("Play activation sound")
        self.sounds_enabled_checkbox.toggled.connect(self.sound_checkbox.setEnabled)
        self.pointer_checkbox = _SettingsSwitch("Animate pointer movement")
        self.mouse_trail_checkbox = _SettingsSwitch("Show mouse trail")
        self.local_diagnostics_checkbox = _SettingsSwitch("Local diagnostics")
        self.active_cursor_style_combo = SettingsComboBox()
        for label, value in (
            ("Windows default", "default"),
            ("Glowing pointer", "glow"),
        ):
            self.active_cursor_style_combo.addItem(translate(label), value)
        self.cursor_companion_combo = SettingsComboBox()
        for label, value in (
            ("Off", "off"),
            ("When active", "active"),
            ("Always", "always"),
        ):
            self.cursor_companion_combo.addItem(translate(label), value)
        self.target_highlight_checkbox = _SettingsSwitch("Highlight pointed targets")
        self.target_highlight_labels_checkbox = _SettingsSwitch("Show target labels")
        self.cursor_duration = _DurationSlider()
        self.cursor_easing = SettingsComboBox()
        for label, value in (
            ("Linear", "linear"),
            ("Ease in", "ease_in"),
            ("Ease out", "ease_out"),
            ("Ease in and out", "ease_in_out"),
            ("Cubic", "cubic"),
            ("Spring", "spring"),
            ("Elastic", "elastic"),
            ("Ease out spring", "ease_out_spring"),
            ("Ease out elastic", "ease_out_elastic"),
        ):
            self.cursor_easing.addItem(translate(label), value)
        self.native_cursor_checkbox = _SettingsSwitch("Leave the Windows cursor at the target")
        self.native_cursor_checkbox.setToolTip(
            "Munshi moves the Windows pointer during a request. When enabled, the pointer stays at "
            "the last target. When "
            "disabled, it returns to its starting position after each click."
        )
        self.screenshot_foreground_retries = QSpinBox()
        self.screenshot_foreground_retries.setRange(0, 1000)
        self.screenshot_foreground_retries.setToolTip(
            "If a background app cannot render a window-specific screenshot and is obscured on "
            "the captured displays, Munshi tries to bring it forward. This is the number of retries "
            "after the first attempt. Windows can refuse foreground activation. Set to 0 to stop "
            "after one try."
            " Task View is tried after Windows activation, regardless of the order below."
        )
        self.guided_step_limit = QSpinBox()
        self.guided_step_limit.setRange(0, 1000)
        self.guided_step_limit.setSpecialValueText("Unlimited")
        self.guided_step_limit.setToolTip(
            "Maximum navigation actions in one guided request. Unlimited removes the step-count "
            "cap; Munshi still stops on errors, unsafe actions, clarification, or repeated targets."
        )
        self.local_plan_execution_limit = QSpinBox()
        self.local_plan_execution_limit.setRange(1, 1024)
        self.local_plan_execution_limit.setToolTip(translate("settings.local_plan_limit_help"))
        self.local_plan_step_limit = QSpinBox()
        self.local_plan_step_limit.setRange(1, 1024)
        self.local_plan_step_limit.setToolTip(translate("settings.local_plan_step_limit_help"))
        self.post_action_ocr_retries = QSpinBox()
        self.post_action_ocr_retries.setRange(0, 1000)
        self.post_action_ocr_retries.setToolTip(translate("settings.post_action_ocr_retries_help"))
        self.post_action_ocr_settle = QDoubleSpinBox()
        self.post_action_ocr_settle.setRange(0, 60)
        self.post_action_ocr_settle.setSingleStep(0.1)
        self.post_action_ocr_settle.setToolTip(translate("settings.post_action_ocr_settle_help"))
        self.post_action_ocr_interval = QDoubleSpinBox()
        self.post_action_ocr_interval.setRange(0, 60)
        self.post_action_ocr_interval.setSingleStep(0.1)
        self.post_action_ocr_interval.setToolTip(
            translate("settings.post_action_ocr_interval_help")
        )
        self.previous_pointer_context = SettingsComboBox()
        self.previous_pointer_context.addItem("Expanded region and text", "region")
        self.previous_pointer_context.addItem("Previous point and text", "point")
        self.previous_pointer_context.addItem("Previous pointer as text", "text")
        self.previous_pointer_context.addItem("Off", "off")
        self.previous_pointer_context.setToolTip(
            "Include the previous pointer action as context. Point and region markings require "
            "Share previous screenshot in Privacy."
        )
        self.include_previous_visual_state_checkbox = _SettingsSwitch("Share previous screenshot")
        self.include_previous_visual_state_checkbox.setToolTip(
            "Send a previous screenshot with the current view when available. "
            "This increases image usage and may help the model compare action outcomes."
        )
        self.focused_grounding_checkbox = _SettingsSwitch("Use focused click grounding")
        self.focused_grounding_checkbox.setToolTip(
            "Make an extra model call with a close-up image to refine click targets. "
            "This can improve precision, but adds latency and cost."
        )
        self.coordinate_grid_checkbox = _SettingsSwitch("Overlay coordinate grid on screenshots")
        self.coordinate_grid_checkbox.setToolTip("Show normalized coordinate lines to the model.")
        self.debug_checkbox = _SettingsSwitch("Enable debug overlay")
        self.tool_explanations_checkbox = _SettingsSwitch("Explain planner tool choices")
        self.tool_explanations_checkbox.setToolTip(
            "Ask the planner for a brief explanation of each tool choice and save it in "
            "request diagnostics. This can add tokens and latency."
        )
        self.teaching_mode_checkbox = _SettingsSwitch(translate("settings.teaching_mode_enabled"))
        self.teaching_mode_checkbox.setToolTip(translate("settings.teaching_mode_help"))
        self.capture_indicator_checkbox = _SettingsSwitch(
            translate("settings.show_capture_indicators")
        )
        self.capture_indicator_checkbox.setToolTip(translate("settings.capture_indicators_help"))
        self.auto_correct_checkbox = _SettingsSwitch("Auto-correct spelling in requests")
        self.auto_correct_checkbox.setToolTip(
            "Allow the request model to correct likely spelling mistakes before planning. "
            "The original request is retained in diagnostics."
        )
        self.activation_order_list = SettingsReorderList()
        self.activation_order_list.setFixedHeight(CONTROL_SIZE.activation_order_height)
        self.activation_order_list.setMaximumWidth(420)
        self.activation_order_list.setToolTip(
            "Drag a handle to change the order Munshi tries. You can also select an item and use Alt + Up or Down."
        )
        preferences_form = QFormLayout()
        preferences_form.addRow("Activation gesture", self.hotkey_combo)
        preferences_form.addRow("Sounds", self.sounds_enabled_checkbox)
        preferences_form.addRow("Sound", self.sound_checkbox)
        preferences_form.addRow("Pointer", self.pointer_checkbox)
        preferences_form.addRow("Mouse trail", self.mouse_trail_checkbox)
        preferences_form.addRow("Local diagnostics", self.local_diagnostics_checkbox)
        preferences_form.addRow("Target highlight", self.target_highlight_checkbox)
        preferences_form.addRow("Target labels", self.target_highlight_labels_checkbox)
        preferences_form.addRow("Active cursor style", self.active_cursor_style_combo)
        preferences_form.addRow("Cursor companion", self.cursor_companion_combo)
        preferences_form.addRow("Movement duration", self.cursor_duration)
        preferences_form.addRow(translate("Cursor easing"), self.cursor_easing)
        preferences_form.addRow("Cursor", self.native_cursor_checkbox)
        preferences_form.addRow(
            "Foreground retries for screenshots", self.screenshot_foreground_retries
        )
        preferences_form.addRow("Guide navigation step limit", self.guided_step_limit)
        preferences_form.addRow(
            translate("settings.local_plan_limit"), self.local_plan_execution_limit
        )
        preferences_form.addRow(
            translate("settings.local_plan_step_limit"), self.local_plan_step_limit
        )
        preferences_form.addRow(
            translate("settings.post_action_ocr_settle"), self.post_action_ocr_settle
        )
        preferences_form.addRow(
            translate("settings.post_action_ocr_retries"), self.post_action_ocr_retries
        )
        preferences_form.addRow(
            translate("settings.post_action_ocr_interval"), self.post_action_ocr_interval
        )
        preferences_form.addRow("Previous pointer context", self.previous_pointer_context)
        preferences_form.addRow("Previous screenshot", self.include_previous_visual_state_checkbox)
        preferences_form.addRow("Focused click grounding", self.focused_grounding_checkbox)
        preferences_form.addRow("Visual coordinate grid", self.coordinate_grid_checkbox)
        preferences_form.addRow("Diagnostics", self.debug_checkbox)
        preferences_form.addRow("Tool choice diagnostics", self.tool_explanations_checkbox)
        preferences_form.addRow(translate("settings.teaching_mode"), self.teaching_mode_checkbox)
        preferences_form.addRow(
            translate("settings.capture_privacy"), self.capture_indicator_checkbox
        )
        preferences_form.addRow("Request text", self.auto_correct_checkbox)
        preferences_form.addRow("Window focus order (drag to reorder)", self.activation_order_list)

        self.upcoming_features_note = QLabel(
            "The planner can use a screen map or screenshots to plan actions. "
            "Munshi checks targets locally before interacting. "
            "Window focus methods can be reordered above. "
            "Gesture changes apply after restarting Munshi."
        )
        self.upcoming_features_note.setWordWrap(True)

        buttons = QHBoxLayout()
        self.test_button = SettingsButton("Test connection")
        self.test_button.clicked.connect(self._test_connection)
        buttons.addWidget(self.test_button)
        buttons.addStretch(1)

        pages = QStackedWidget()
        page_layouts = {}
        scrolls = []
        sections = (
            (
                "General",
                (
                    "Preferences",
                    "Voice",
                    "Pointer",
                    "Privacy",
                ),
            ),
            (
                "Intelligence",
                (
                    "Models & providers",
                    "Screen understanding",
                ),
            ),
            (
                "Developer",
                (
                    "Diagnostics",
                    "Advanced",
                    "Test actions",
                ),
            ),
        )

        content = QWidget()
        shell = _SettingsSurface(content, self)
        if sys.platform == "win32":
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        shell_layout = QHBoxLayout(shell)
        shell_layout.setContentsMargins(0, 0, 0, 0)
        shell_layout.setSpacing(0)

        sidebar = QScrollArea()
        sidebar.setObjectName("settingsSidebar")
        sidebar.viewport().setObjectName("settingsViewport")
        sidebar.setWidgetResizable(True)
        sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._settings_sidebar = sidebar
        sidebar_body = QWidget()
        sidebar_layout = QVBoxLayout(sidebar_body)
        sidebar_layout.setContentsMargins(SETTINGS.sidebar_horizontal, SETTINGS.sidebar_top, SETTINGS.sidebar_horizontal, SETTINGS.sidebar_bottom)
        sidebar_layout.setSpacing(0)
        sidebar.setWidget(sidebar_body)
        sidebar_body.setAutoFillBackground(False)
        shell_layout.addWidget(sidebar)

        self._brand_label = QLabel()
        self._brand_label.setAccessibleName("Munshi")
        self._brand_label.setFixedSize(CONTROL_SIZE.sidebar_brand_width, CONTROL_SIZE.sidebar_brand_height)
        sidebar_layout.addWidget(self._brand_label)
        self._brand_label.hide()

        self.back_to_app_button = SettingsButton("Back to app", smooth_corners=False)
        self.back_to_app_button.setObjectName("settingsNavItem")
        self.back_to_app_button.setIcon(self._navigation_icon("Back to app"))
        self.back_to_app_button.setIconSize(QSize(18, 18))
        self.back_to_app_button.clicked.connect(self.back_to_app_requested.emit)
        sidebar_layout.addWidget(self.back_to_app_button)
        sidebar_layout.addSpacing(16)

        navigation = QButtonGroup(sidebar)
        for section, entries in sections:
            if section != "General":
                sidebar_layout.addSpacing(16)
            group = QWidget()
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(SETTINGS.group_item_gap)
            if section == "Developer":
                first_developer_index = pages.count()
                developer_toggle = SettingsButton(translate(section), smooth_corners=False)
                developer_toggle.setObjectName("settingsNavGroup")
                developer_toggle.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                developer_toggle.setCheckable(True)
                developer_toggle.enable_disclosure_animation()
                developer_toggle.toggled.connect(group.setVisible)
                sidebar_layout.addWidget(developer_toggle)
                group.hide()
            else:
                label = QLabel(section)
                label.setObjectName("settingsNavLabel")
                sidebar_layout.addWidget(label)
            sidebar_layout.addSpacing(8)
            sidebar_layout.addWidget(group)

            for title in entries:
                page = QWidget()
                page_layout = QVBoxLayout(page)
                page_layout.setContentsMargins(
                    SPACING.settings_page_horizontal, SPACING.settings_page_vertical,
                    SPACING.settings_page_horizontal, SPACING.settings_page_vertical,
                )
                page_layout.setSpacing(0)
                heading = QLabel(title)
                heading.setObjectName(
                    "settingsPointerHeading" if title == "Pointer" else "settingsHeading"
                )
                page_layout.addWidget(heading)
                page_layout.addSpacing(_SETTINGS_ROW_GAP)
                scroll = QScrollArea()
                scroll.setWidgetResizable(True)
                scroll.viewport().setObjectName("settingsViewport")
                scroll.setFrameShape(QFrame.Shape.NoFrame)
                scroll.setWidget(page)
                page.setAutoFillBackground(False)
                index = pages.addWidget(scroll)
                page_layouts[title] = page_layout
                scrolls.append(scroll)

                item = SettingsButton(title, smooth_corners=False)
                item.setObjectName("settingsNavItem")
                item.setProperty("navigationTitle", title)
                item.setIcon(self._navigation_icon(title))
                item.setIconSize(QSize(18, 18))
                item.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                item.setFocusPolicy(Qt.FocusPolicy.TabFocus)
                item.setCheckable(True)
                item.setAutoDefault(False)
                navigation.addButton(item, index)
                group_layout.addWidget(item)
        sidebar_layout.addStretch(1)
        navigation.idClicked.connect(pages.setCurrentIndex)
        self._settings_navigation = navigation
        self._developer_toggle = developer_toggle
        self._settings_pages = pages
        navigation.button(0).setChecked(True)

        # Keep the selected developer page visible in the navigation.
        def collapse_developer(expanded: bool) -> None:
            if not expanded and pages.currentIndex() >= first_developer_index:
                navigation.button(0).click()

        developer_toggle.toggled.connect(collapse_developer)

        def add_form(title: str) -> QFormLayout:
            form = QFormLayout()
            page_layouts[title].addLayout(form)
            return form

        def move_rows(source: QFormLayout, target: QFormLayout, *fields: QWidget) -> None:
            for field in fields:
                row = source.takeRow(field)
                if row.labelItem is None:
                    target.addRow(field)
                else:
                    target.addRow(row.labelItem.widget(), field)

        preferences = add_form("Preferences")
        self.language_combo = SettingsComboBox()
        self.language_combo.setObjectName("languageSelector")
        for value, label in available_languages():
            self.language_combo.addItem(label, value)
        self.language_combo.setCurrentIndex(self.language_combo.findData(self._settings.language))
        self.language_combo.activated.connect(
            lambda _index: self.save_language(self.language_combo.currentData())
        )
        preferences.addRow(translate("Language"), self.language_combo)
        self.appearance_combo = SettingsComboBox()
        for label, value in (("System", "system"), ("Light", "light"), ("Dark", "dark")):
            self.appearance_combo.addItem(translate(label), value)
        self.appearance_combo.setCurrentIndex(
            self.appearance_combo.findData(self._settings.appearance)
        )
        preferences.addRow(translate("Appearance"), self.appearance_combo)
        self.auto_download_updates_checkbox = _SettingsSwitch(translate("Auto-download updates"))
        preferences.addRow(self.auto_download_updates_checkbox)
        self.reduce_motion_combo = SettingsComboBox()
        for label, value in (("System", "system"), ("On", "on"), ("Off", "off")):
            self.reduce_motion_combo.addItem(translate(label), value)
        self.reduce_motion_combo.setCurrentIndex(
            self.reduce_motion_combo.findData(self._settings.reduce_motion)
        )
        preferences.addRow(translate("Reduce motion"), self.reduce_motion_combo)
        self.busy_message_combo = SettingsComboBox()
        self.busy_message_combo.addItem("Queue", "queue")
        self.busy_message_combo.addItem("Steer", "steer")
        self.busy_message_combo.setCurrentIndex(
            self.busy_message_combo.findData(self._settings.busy_message_behavior)
        )
        preferences.addRow("Messages during a task", self.busy_message_combo)
        self.approval_mode_combo = ApprovalModeComboBox()
        self.approval_mode_combo.addItem(translate("Ask for approval"), "ask")
        self.approval_mode_combo.addItem(translate("Auto Approve"), "autonomous")
        self.approval_mode_combo.setCurrentIndex(
            self.approval_mode_combo.findData(self._settings.approval_mode)
        )
        self.approval_mode_combo.mode_selected.connect(self.save_approval_mode)
        preferences.addRow(translate("Action approvals"), self.approval_mode_combo)
        self.toast_monitor_combo = SettingsComboBox()
        for label, value in (
            ("Every monitor", "all"),
            ("Current monitor", "current"),
            ("Off", "off"),
        ):
            self.toast_monitor_combo.addItem(translate(label), value)
        self.toast_monitor_combo.setCurrentIndex(
            self.toast_monitor_combo.findData(self._settings.toast_monitor_mode)
        )
        preferences.addRow(translate("Toast display"), self.toast_monitor_combo)
        move_rows(
            preferences_form,
            preferences,
            self.hotkey_combo,
            self.sounds_enabled_checkbox,
            self.sound_checkbox,
            self.auto_correct_checkbox,
        )
        self.hotkey_combo.setMaximumWidth(240)

        voice = add_form("Voice")
        move_rows(
            provider_form,
            voice,
            microphone_row,
            self.microphone_level_meter,
            self.transcription_provider_combo,
            self.transcription_model_combo,
        )

        page_layouts["Voice"].addSpacing(_SETTINGS_SECTION_GAP)
        voice_heading = QLabel(translate("Voice and pointer"))
        voice_heading.setObjectName("settingsSectionHeading")
        page_layouts["Voice"].addWidget(voice_heading)
        page_layouts["Voice"].addSpacing(_SETTINGS_ROW_GAP)
        voice_preferences = add_form("Voice")
        self.voice_pointer_checkbox = _SettingsSwitch(translate("Use my pointer for questions"))
        self.voice_wake_checkbox = _SettingsSwitch(translate("Wake with Hey Munshi"))
        self.voice_read_checkbox = _SettingsSwitch(translate("Read replies aloud"))
        self.voice_wake_checkbox.setEnabled(sys.platform == "win32")
        for switch in (self.voice_pointer_checkbox, self.voice_wake_checkbox, self.voice_read_checkbox):
            voice_preferences.addRow(switch)
        self.voice_wake_status = QLabel()
        self.voice_wake_status.setWordWrap(True)
        self.voice_wake_status.hide()
        voice_preferences.addRow(self.voice_wake_status)

        def add_pointer_section(title: str, *, first: bool = False) -> QFormLayout:
            if not first:
                page_layouts["Pointer"].addSpacing(_SETTINGS_SECTION_GAP)
            heading = QLabel(title)
            heading.setObjectName("settingsSectionHeading")
            heading.setIndent(0)
            heading.setMargin(0)
            page_layouts["Pointer"].addWidget(heading)
            page_layouts["Pointer"].addSpacing(_SETTINGS_ROW_GAP)
            return add_form("Pointer")

        pointer_cursor = add_pointer_section("Cursor", first=True)
        move_rows(preferences_form, pointer_cursor, self.active_cursor_style_combo)
        pointer_companion = add_pointer_section("Companion")
        move_rows(
            preferences_form,
            pointer_companion,
            self.cursor_companion_combo,
        )
        pointer_movement = add_pointer_section("Movement")
        move_rows(
            preferences_form,
            pointer_movement,
            self.pointer_checkbox,
            self.cursor_duration,
            self.native_cursor_checkbox,
            self.mouse_trail_checkbox,
        )
        pointer_highlight = add_pointer_section("Target highlight")
        move_rows(
            preferences_form,
            pointer_highlight,
            self.target_highlight_checkbox,
            self.target_highlight_labels_checkbox,
        )
        self.cursor_easing.setMaximumWidth(200)

        privacy = add_form("Privacy")
        move_rows(
            preferences_form,
            privacy,
            self.capture_indicator_checkbox,
            self.include_previous_visual_state_checkbox,
            self.local_diagnostics_checkbox,
        )
        for title, description in (
            (
                "Data sent to providers",
                "Voice requests send audio for transcription. "
                "The selected model can receive request text, screen maps, and screenshots.",
            ),
        ):
            page_layouts["Privacy"].addSpacing(_SETTINGS_SECTION_GAP)
            note_layout = QVBoxLayout()
            note_layout.setSpacing(SPACING.related)
            title_label = QLabel(title)
            title_label.setObjectName("settingsRowTitle")
            note = QLabel(description)
            note.setObjectName("settingsNote")
            note.setWordWrap(True)
            note_layout.addWidget(title_label)
            note_layout.addWidget(note)
            page_layouts["Privacy"].addLayout(note_layout)

        diagnostics = add_form("Diagnostics")
        move_rows(
            preferences_form, diagnostics, self.debug_checkbox, self.tool_explanations_checkbox
        )
        advanced_heading = QLabel("Model controls")
        advanced_heading.setObjectName("settingsSectionHeading")
        page_layouts["Advanced"].addWidget(advanced_heading)
        page_layouts["Advanced"].addSpacing(_SETTINGS_ROW_GAP)
        advanced = add_form("Advanced")
        move_rows(
            provider_form,
            advanced,
            self.openai_options,
            self.planner_token_limit,
            self.llm_retry_count,
            self.llm_retry_delay,
        )
        page_layouts["Advanced"].addSpacing(_SETTINGS_SECTION_GAP)
        movement_heading = QLabel("Movement")
        movement_heading.setObjectName("settingsSectionHeading")
        page_layouts["Advanced"].addWidget(movement_heading)
        page_layouts["Advanced"].addSpacing(_SETTINGS_ROW_GAP)
        advanced_movement = add_form("Advanced")
        move_rows(preferences_form, advanced_movement, self.cursor_easing)
        vision_form = QFormLayout()
        move_rows(
            provider_form,
            vision_form,
            self.provider_combo,
            self.model_combo,
            self.text_model_combo,
            self.planning_model,
            self.key_input_container,
        )
        verification_form = QFormLayout()
        move_rows(provider_form, verification_form, self.verification_model_combo)
        decision_form = QFormLayout()
        decision_form.addRow("Provider platform", self.decision_provider_combo)
        decision_form.addRow("OpenRouter API key", self.decision_key_input_container)
        move_rows(provider_form, decision_form, self.decision_model_combo, self.decision_availability_label)
        ocr_decision_form = QFormLayout()
        move_rows(
            provider_form,
            ocr_decision_form,
            self.decision_models_checkbox,
        )
        tool_filter_form = QFormLayout()
        move_rows(provider_form, tool_filter_form, self.tool_filtering_checkbox)
        provider_form.takeRow(self.token_usage_label)
        page_layouts["Advanced"].addSpacing(_SETTINGS_SECTION_GAP)
        automation_heading = QLabel("Automation")
        automation_heading.setObjectName("settingsSectionHeading")
        page_layouts["Advanced"].addWidget(automation_heading)
        page_layouts["Advanced"].addSpacing(_SETTINGS_ROW_GAP)
        page_layouts["Advanced"].addLayout(preferences_form)
        page_layouts["Advanced"].addSpacing(_SETTINGS_SECTION_GAP)
        page_layouts["Advanced"].addWidget(readiness_group)
        page_layouts["Advanced"].addSpacing(_SETTINGS_SECTION_GAP)
        page_layouts["Advanced"].addWidget(self.upcoming_features_note)
        page_layouts["Test actions"].addWidget(text_request_group)
        page_layouts["Screen understanding"].addWidget(screen_map_group)

        def add_models_section(title: str, *, first: bool = False) -> None:
            if not first:
                page_layouts["Models & providers"].addSpacing(_SETTINGS_SECTION_GAP)
            heading = QLabel(title)
            heading.setObjectName("settingsSectionHeading")
            heading.setIndent(0)
            heading.setMargin(0)
            page_layouts["Models & providers"].addWidget(heading)
            page_layouts["Models & providers"].addSpacing(_SETTINGS_ROW_GAP)

        add_models_section("Vision models", first=True)
        page_layouts["Models & providers"].addLayout(vision_form)
        page_layouts["Models & providers"].addSpacing(_SETTINGS_ROW_GAP)
        page_layouts["Models & providers"].addLayout(buttons)
        add_models_section("Text verification")
        page_layouts["Models & providers"].addLayout(verification_form)
        add_models_section("Decision models")
        page_layouts["Models & providers"].addLayout(decision_form)
        add_models_section("OCR ambiguity")
        page_layouts["Models & providers"].addLayout(ocr_decision_form)
        add_models_section("Tool filtering")
        page_layouts["Models & providers"].addLayout(tool_filter_form)
        page_layouts["Models & providers"].addSpacing(_SETTINGS_SECTION_GAP)
        usage_title = QLabel("Recorded API usage")
        usage_title.setObjectName("settingsRowTitle")
        usage_note = QLabel("Since tracking began. Connection checks are excluded.")
        usage_note.setObjectName("settingsNote")
        usage_note.setWordWrap(True)
        usage_list = QVBoxLayout()
        usage_list.setContentsMargins(0, 0, 0, 0)
        usage_list.setSpacing(SPACING.related)
        usage_list.addWidget(usage_title)
        usage_list.addWidget(usage_note)
        usage_list.addWidget(self.token_usage_label)
        page_layouts["Models & providers"].addLayout(usage_list)
        self._model_packs_panel = QWidget()
        self._model_packs_panel.hide()
        page_layouts["Models & providers"].addWidget(self._model_packs_panel)

        self._custom_model_fields = {}
        for form, combo, editor, page_index in (
            (vision_form, self.model_combo, _SettingsInput(), 4),
            (verification_form, self.verification_model_combo, _SettingsInput(), 4),
            (voice, self.transcription_model_combo, self.transcription_model_input, 1),
        ):
            editor.setPlaceholderText(translate("Enter a model ID"))
            row_index, _ = form.getWidgetPosition(combo)
            row = form.takeRow(combo)
            container = QWidget()
            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            container_layout.setSpacing(SPACING.icon_gap)
            container_layout.addWidget(combo)
            container_layout.addWidget(editor)
            error = QLabel(translate("Enter a model ID."))
            error.setObjectName("customModelError")
            error.setWordWrap(True)
            error.hide()
            container_layout.addWidget(error)
            editor.hide()
            editor.textChanged.connect(
                lambda _text, e=editor, label=error: self._clear_custom_model_error(e, label)
            )
            combo.currentIndexChanged.connect(
                lambda _index, c=combo, e=editor, label=error: self._custom_model_selection_changed(
                    c, e, label
                )
            )
            form.insertRow(row_index, row.labelItem.widget(), container)
            self._custom_model_fields[combo] = (editor, error, page_index, container)

        descriptions = {
            self.language_combo: "Choose the language used for the interface.",
            self.appearance_combo: "Choose how Munshi looks on your device.",
            self.reduce_motion_combo: "Reduce decorative animations, or follow your system setting.",
            self.busy_message_combo: "Choose whether new messages wait or guide the active task.",
            self.toast_monitor_combo: "Choose where keyboard, mouse, and startup toasts appear. "
            "Current monitor follows the active window.",
            self.hotkey_combo: "Choose how to activate Munshi. Restart Munshi after changing this.",
            self.sounds_enabled_checkbox: "Play sounds for activation, permission requests, errors and completed tasks.",
            self.sound_checkbox: "Hear a sound when Munshi starts listening.",
            self.auto_correct_checkbox: "Correct likely spelling mistakes before planning.",
            microphone_row: "Choose the input device for voice requests.",
            self.microphone_level_meter: "Check your microphone before starting a voice request.",
            self.transcription_provider_combo: "Choose the service that transcribes your voice.",
            self._custom_model_fields[self.transcription_model_combo][
                3
            ]: "Choose the model that converts speech to text.",
            self.pointer_checkbox: "",
            self.mouse_trail_checkbox: "Show a glowing trail when Munshi moves the pointer.",
            self.target_highlight_checkbox: "Show a temporary outline or ring when Munshi points to an item.",
            self.target_highlight_labels_checkbox: "Show the target name below the pointer companion when available.",
            self.active_cursor_style_combo: "Pointer appearance while Munshi is active.",
            self.cursor_companion_combo: "",
            self.cursor_duration: "Time taken to reach a target.",
            self.cursor_easing: "",
            self.native_cursor_checkbox: "Keep the pointer at its last target after an action.",
            self.local_diagnostics_checkbox: "Save screenshots, request text, model responses and request details for new requests in the local diagnostics folder.",
            self.capture_indicator_checkbox: "Show the Windows capture border when Munshi captures a window. "
            "Windows can require the border even with this switch off.",
            self.debug_checkbox: "Display debug information over the desktop.",
            self.screen_map_first_checkbox: "Use local text and icons first. Use a screenshot when more detail is needed.",
            self.icon_model_controls: "Choose a compatible model for identifying icons. Restart to apply changes.",
            self.provider_combo: "Choose the service Munshi uses for model requests.",
            self.decision_provider_combo: "Decision models currently use OpenRouter.",
            self.key_input_container: "Enter a new key to replace the saved key.",
            self.decision_key_input_container: "Shared with vision when its provider is OpenRouter.",
            self.token_usage_label: "Since tracking began. Connection checks are excluded.",
        }
        for form in (
            preferences,
            voice,
            pointer_cursor,
            pointer_companion,
            pointer_movement,
            pointer_highlight,
            privacy,
            diagnostics,
            advanced,
            advanced_movement,
            preferences_form,
            provider_form,
            vision_form,
            verification_form,
            decision_form,
            ocr_decision_form,
            tool_filter_form,
            openai_form,
            screen_map_form,
            readiness_form,
        ):
            self._format_setting_rows(
                form,
                descriptions,
                wide_controls=(
                    microphone_row,
                    self.microphone_level_meter,
                    self.activation_order_list,
                ),
                compact=form in (pointer_cursor, pointer_companion, pointer_movement, pointer_highlight),
            )

        for page_layout in page_layouts.values():
            page_layout.addStretch(1)

        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(1, 5, 5, 1)
        content_layout.setSpacing(0)
        content_layout.addWidget(pages, 1)
        self.save_status = QLabel()
        self.save_status.setObjectName("settingsSaveError")
        self.save_status.setWordWrap(True)
        self.save_status.setContentsMargins(SPACING.settings_page_horizontal, SPACING.compact, SPACING.settings_page_horizontal, SPACING.medium)
        self.save_status.hide()
        content_layout.addWidget(self.save_status)
        warmup_footer = QWidget()
        warmup_footer.setFixedHeight(CONTROL_SIZE.warmup_footer)
        warmup_layout = QHBoxLayout(warmup_footer)
        warmup_layout.setContentsMargins(SPACING.settings_page_horizontal, 0, SPACING.standard, 0)
        warmup_layout.setSpacing(SPACING.compact)
        self._model_warmup_spinner = _WarmupSpinner(warmup_footer)
        self._model_warmup_spinner.hide()
        self._model_warmup_label = QLabel()
        self._model_warmup_label.setObjectName("modelWarmupStatus")
        self._model_warmup_label.hide()
        warmup_layout.addWidget(self._model_warmup_spinner)
        warmup_layout.addWidget(self._model_warmup_label)
        warmup_layout.addStretch(1)
        content_layout.addWidget(warmup_footer)
        shell_layout.addWidget(content, 1)
        self.setCentralWidget(shell)
        font = QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont)
        font.setPixelSize(TYPE.body)
        if sys.platform == "win32":
            if "Segoe UI Variable" in QFontDatabase.families():
                font.setFamily("Segoe UI Variable")
            font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
            # Grayscale smoothing keeps colored text fringes out of the translucent window.
            font.setStyleStrategy(QFont.StyleStrategy.NoSubpixelAntialias)
        font = medium_ui_font(font)
        self._settings_style = QStyleFactory.create("Fusion")
        if self._settings_style is not None:
            self._settings_style.setParent(self)
            self.setStyle(self._settings_style)
        self.setFont(font)
        # Setting a style on each widget can reset its inherited system font.
        for widget in (shell, *shell.findChildren(QWidget)):
            if self._settings_style is not None:
                widget.setStyle(self._settings_style)
            widget.setFont(font)
        self.resize(1000, 760)
        self._settings_style_template = """
            #settingsNavLabel { color: @nav_text@; font-size: @type_body@px; font-family: Segoe UI; font-weight: @weight_bold@;
                padding-left: 12px; }
            QPushButton#settingsNavGroup, QPushButton#settingsNavItem {
                text-align: left; min-height: 24px; padding: 7px 0;
                border: 1px solid transparent;
                background: transparent; color: @nav_text@; font-size: @type_section@px; font-weight: @weight_medium@; }
            QPushButton#settingsNavItem { min-height: 0; padding: 0; }
            QPushButton#settingsNavGroup { font-size: @type_body@px; font-family: Segoe UI; font-weight: @weight_bold@; color: @nav_text@; }
            QPushButton#settingsNavItem:hover, QPushButton#settingsNavGroup:hover {
                background: @nav_hover@; }
            QPushButton#settingsNavItem:checked { background: @nav_selected_bg@;
                color: @nav_selected@; }
            QPushButton#settingsNavItem:focus, QPushButton#settingsNavGroup:focus {
                border-color: @focus@; }
            QLabel { color: @text@; }
            #settingsHeading { font-size: @type_page@px; font-weight: @weight_medium@; color: @heading@; }
            #settingsPointerHeading { font-size: @type_dialog_heading@px; font-family: Segoe UI; font-weight: @weight_semibold@; color: @heading@;
                padding-bottom: 6px; }
            #settingsSectionHeading { font-size: @type_section@px; font-family: Segoe UI; font-weight: @weight_bold@; color: @muted@;
                padding: 0; }
            #settingsSliderValue { color: @text@; font-size: @type_body@px; }
            QSlider#settingsDurationSlider::groove:horizontal {
                height: @slider_track_height@px; background: @border@; border-radius: @slider_track_radius@px; }
            QSlider#settingsDurationSlider::sub-page:horizontal {
                background: @secondary@; border-radius: @slider_track_radius@px; }
            QSlider#settingsDurationSlider::handle:horizontal {
                background: @heading@; border: 1px solid @slider_outline@;
                width: @slider_thumb_size@px; margin: @slider_thumb_margin@px 0; border-radius: @slider_thumb_radius@px; }
            QSlider#settingsDurationSlider::handle:horizontal:hover { background: @white@; }
            QSlider#settingsDurationSlider::handle:horizontal:focus {
                border: 2px solid @slider_outline@; width: @slider_focused_thumb_size@px; }
            #settingsRowTitle { color: @heading@; font-weight: @weight_medium@; }
            #settingsNote { color: @muted@; font-size: @type_body@px; font-weight: @weight_medium@; }
            QLabel#settingsNote[pointerRow="true"] { font-size: @type_supporting@px; }
            #settingsUsageTable { background: @field@; border: 1px solid @divider@;
                border-radius: @radius_usage_table@px; }
            QLabel#settingsUsageName { color: @secondary@; background: transparent; border: 0; }
            QLabel#settingsUsageValue { color: @text@; background: transparent; border: 0; }
            #customModelError { color: @error@; font-size: @type_supporting@px; }
            #settingsSaveError { color: @error@; font-size: @type_supporting@px; }
            #modelWarmupStatus { color: @muted@; font-size: @type_supporting@px; }
            #modelWarmupStatus[failed="true"] { color: @error@; }
            QLineEdit[invalidModel="true"] { border: 1px solid @error@; }
            #microphoneStatus { color: @secondary@; font-size: @type_supporting@px; font-weight: @weight_medium@; }
            #microphoneStatus[unavailable="true"] { color: @error@; font-weight: @weight_medium@; }
            QComboBox::drop-down { border: 0; width: 22px; }
            QComboBox::down-arrow { width: 0; height: 0; }
            QComboBox QLineEdit { background: transparent; border: 0; padding: 0; }
            QComboBox QAbstractItemView { background: @popup@; color: @text@;
                border: 1px solid @border@; padding: @dropdown_popup_padding@px; outline: 0;
                selection-background-color: @popup_selected@; selection-color: @selection_text@; }
            QComboBox QAbstractItemView::item { padding: @dropdown_item_vertical@px @dropdown_item_horizontal@px; border-radius: @radius_dropdown_item@px; }
            QComboBox QAbstractItemView::item:hover { background: @hover@; }
            QComboBox QAbstractItemView::item:selected { background: @popup_selected@; }
            QLineEdit:focus { border-color: @muted@; }
            QLineEdit:disabled { color: @disabled_text@; background: @popup@; }
            QScrollArea, #settingsViewport { background: transparent; border: 0; }
            QGroupBox { border: 0; margin-top: 21px;
                padding: 12px 0 0; font-family: Segoe UI; font-weight: @weight_bold@; color: @muted@; }
            QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; }
            QLineEdit {
                background: @field@; border: 1px solid @field_border@; border-radius: @radius_input@px;
                padding: @input_vertical@px @input_horizontal@px; color: @text@; }
            QAbstractSpinBox {
                background: @spin_field@; border: 1px solid @border@; border-radius: @radius_spinbox@px;
                padding: 0; color: @text@; }
            QAbstractSpinBox:hover:enabled { border-color: @hover_border@; }
            QAbstractSpinBox:focus:enabled { border-color: @muted@; }
            QAbstractSpinBox:disabled { border-color: @disabled_border@; color: @disabled_text@; }
            /* NoButtons collapses the editor when Qt lays out a styled spin box. */
            QAbstractSpinBox::up-button, QAbstractSpinBox::down-button,
            QAbstractSpinBox::up-arrow, QAbstractSpinBox::down-arrow {
                width: 0; height: 0; border: 0; }
            QAbstractSpinBox QLineEdit,
            QAbstractSpinBox QLineEdit:focus,
            QAbstractSpinBox QLineEdit:disabled {
                background: transparent; border: 0; padding: 0; }
            QComboBox, QComboBox:disabled {
                background: transparent; border: 1px solid transparent;
                padding: @dropdown_vertical@px @dropdown_right@px @dropdown_vertical@px @dropdown_left@px; min-height: @dropdown_height@px; color: @text@; }
            QComboBox:disabled { color: @disabled_text@; }
            QPushButton {
                background: @field@; color: @text@; border: 1px solid @border@;
                border-radius: @radius_settings_button@px; padding: @button_vertical@px @button_horizontal@px; min-height: 19px; font-weight: @weight_medium@; }
            QPushButton:hover:enabled { background: @hover@; border-color: @hover_border@; }
            QPushButton:pressed:enabled { background: @pressed@; }
            QPushButton:focus { border-color: @muted@; }
            QPushButton:disabled { color: @disabled@; border-color: @disabled_border@; }
            QPushButton[smoothCorners="true"], QPushButton[smoothCorners="true"]:hover,
            QPushButton[smoothCorners="true"]:pressed, QPushButton[smoothCorners="true"]:focus,
            QPushButton[smoothCorners="true"]:disabled {
                background: transparent; border-color: transparent; border-radius: 0; }
        """
        self.appearance_combo.currentIndexChanged.connect(self._apply_appearance)
        QApplication.styleHints().colorSchemeChanged.connect(self._apply_appearance)
        self._apply_appearance()
        self._wheel_forwarders = []
        for scroll in scrolls:
            forwarder = _SettingsWheelForwarder(scroll)
            self._wheel_forwarders.append(forwarder)
            for control_type in (QComboBox, QAbstractSpinBox, QAbstractSlider):
                for widget in scroll.widget().findChildren(control_type):
                    widget.installEventFilter(forwarder)
                    if isinstance(widget, (QComboBox, QAbstractSpinBox)):
                        editor = widget.lineEdit()
                        if editor is not None:
                            editor.installEventFilter(forwarder)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.transcription_provider_combo.activated.connect(self._on_transcription_provider_changed)
        self._populate_provider_models(self._selected_provider())
        self._refresh_key_status()
        self.refresh_token_usage()

    @staticmethod
    def _clear_custom_model_error(editor: QLineEdit, error: QLabel) -> None:
        editor.setProperty("invalidModel", False)
        editor.style().unpolish(editor)
        editor.style().polish(editor)
        error.hide()

    def _custom_model_selection_changed(
        self,
        combo: QComboBox,
        editor: QLineEdit,
        error: QLabel,
    ) -> None:
        custom = combo.currentData() == "__custom__"
        if custom and not editor.text().strip():
            provider = self._selected_transcription_provider() if combo is self.transcription_model_combo else self._selected_provider()
            defaults = AppSettings.from_persisted_payload({})
            if combo is self.model_combo:
                model_id = defaults.model_for(provider)
            elif combo is self.verification_model_combo:
                model_id = defaults.default_verification_model_for(provider)
            else:
                model_id = defaults.transcription_model_for(provider)
            editor.setText(model_id)
        editor.setVisible(custom)
        self._clear_custom_model_error(editor, error)

    def _set_custom_model(self, combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setCurrentIndex(combo.findData("__custom__"))
            if value:
                self._custom_model_fields[combo][0].setText(value)

    def _custom_model_value(self, combo: QComboBox) -> str:
        if combo.currentData() == "__custom__":
            return self._custom_model_fields[combo][0].text().strip()
        return combo.currentData() or ""

    def _validate_custom_models(self) -> bool:
        first_invalid = None
        for combo, (editor, error, page_index, _container) in self._custom_model_fields.items():
            value = editor.text().strip()
            custom = combo.currentData() == "__custom__"
            custom_provider = self._selected_transcription_provider() if combo is self.transcription_model_combo else self._selected_provider()
            invalid = custom and not PROVIDERS[custom_provider].accepts_model_id(value)
            if invalid:
                error.setText(
                    translate(
                        "Enter a model ID in the provider's format."
                        if value
                        else "Enter a model ID."
                    )
                )
            editor.setProperty("invalidModel", invalid)
            editor.style().unpolish(editor)
            editor.style().polish(editor)
            error.setVisible(invalid)
            if invalid and first_invalid is None:
                first_invalid = (editor, page_index)
        return first_invalid is None

    @staticmethod
    def _format_setting_rows(
        form: QFormLayout,
        descriptions: dict[QWidget, str],
        *,
        wide_controls: tuple[QWidget, ...],
        compact: bool = False,
    ) -> None:
        rows = []
        while form.rowCount():
            row = form.takeRow(0)
            field = row.fieldItem.widget()
            title = row.labelItem.widget() if row.labelItem else None
            rows.append((title, field))

        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(_SETTINGS_ROW_GAP)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for title, field in rows:
            if isinstance(field, _SettingsSwitch):
                if title is None:
                    title = QLabel()
                title.setText(field.text())
                title.setBuddy(field)
            if title is None:
                form.addRow(field)
                continue

            title.setObjectName("settingsRowTitle")
            if compact:
                title.setIndent(0)
                title.setMargin(0)
            title.setWordWrap(True)
            title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            wide = field in wide_controls
            row_widget = _ResponsiveSettingsRow(break_width=620 if wide else 480)
            row_layout = row_widget.layout()
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(SETTINGS.row_control_gap)

            copy_widget = QWidget()
            copy = QVBoxLayout(copy_widget)
            copy.setContentsMargins(0, 0, 0, 0)
            copy.setSpacing(SPACING.related)
            copy.addWidget(title)
            description = descriptions.get(field, field.toolTip())
            if description:
                note = QLabel(description)
                note.setObjectName("settingsNote")
                if compact:
                    note.setProperty("pointerRow", True)
                note.setTextFormat(Qt.TextFormat.PlainText)
                note.setWordWrap(True)
                copy.addWidget(note)
            row_layout.addWidget(
                copy_widget, 1 if wide else 3 if compact else 2, Qt.AlignmentFlag.AlignTop
            )
            if wide:
                field.setMaximumWidth(480)
                row_layout.addWidget(
                    field, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop
                )
                row_widget._wide_control = field
                form.addRow(row_widget)
                continue
            if isinstance(field, QComboBox):
                field.setSizeAdjustPolicy(
                    QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
                )
                field.setMinimumContentsLength(9)
                field.setMinimumWidth(225)
            if isinstance(field, QAbstractSpinBox):
                field.lineEdit().setTextMargins(11, 0, 11, 0)
                field.setMinimumHeight(36)
                field.setMaximumWidth(168)
            if isinstance(field, QLabel):
                field.setWordWrap(bool(field.property("usageList")))
                field.setAlignment(
                    (
                        Qt.AlignmentFlag.AlignLeft
                        if field.property("usageList")
                        else Qt.AlignmentFlag.AlignRight
                    )
                    | Qt.AlignmentFlag.AlignVCenter
                )
            if not isinstance(field, _SettingsSwitch):
                field.setMaximumWidth(min(field.maximumWidth(), 285))
                alignment = Qt.AlignmentFlag.AlignTop
            else:
                alignment = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop

            control = QHBoxLayout()
            control.setContentsMargins(0, 0, 0, 0)
            control.addStretch(1)
            control.addWidget(field, 5, alignment)
            row_widget._control_layout = control
            row_widget._control_field = field
            row_layout.addLayout(control, 2)
            form.addRow(row_widget)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._update_icon_model_ui)
        if sys.platform == "win32" and self.isWindow():
            acrylic = enable_acrylic_backdrop(int(self.winId()))
            self.centralWidget().setProperty("acrylicBackdrop", acrylic)
        self._apply_appearance()
        self._refresh_decision_model_availability()

    def set_decision_model_availability_checker(self, checker) -> None:
        self._decision_availability_checker = checker

    def _refresh_decision_model_availability(self) -> None:
        if self._decision_availability_checker is None or self._decision_check_inflight:
            return
        self._decision_check_inflight = True
        self.decision_availability_label.setText("Checking decision model availability...")
        self.decision_availability_label.show()
        selected = (self.decision_model_combo.currentData(),)
        checker = self._decision_availability_checker

        def run():
            try:
                checker(selected)
            except Exception:
                self.decision_model_status.emit("check_failed", "", "")
            finally:
                self.decision_model_status.emit("check_complete", "", "")

        Thread(target=run, name="decision-model-availability", daemon=True).start()

    @Slot(str, str, str)
    def _decision_model_status_changed(self, event: str, model: str, replacement: str) -> None:
        if event == "unavailable":
            generation = self._decision_unavailable_generation.get(model, 0) + 1
            self._decision_unavailable_generation[model] = generation
            self._set_decision_model_available(model, False)
            self.decision_availability_label.setText(
                f"{model} has no available provider. It will be checked again later."
            )
            self.decision_availability_label.show()
            QTimer.singleShot(300_000, lambda: self._restore_decision_model(model, generation))
        elif event == "available":
            self._decision_unavailable_generation[model] = (
                self._decision_unavailable_generation.get(model, 0) + 1
            )
            self._set_decision_model_available(model, True)
        elif event == "fallback":
            combo = self.decision_model_combo
            index = combo.findData(replacement)
            changed = combo.currentData() == model and index >= 0
            if changed:
                combo.setCurrentIndex(index)
            self.decision_availability_label.setText(
                f"{model} has no available provider. Switched to {replacement}."
            )
            self.decision_availability_label.show()
            if changed:
                self._schedule_auto_save()
        elif event == "exhausted":
            self.decision_availability_label.setText(
                "No decision model provider is currently available."
            )
            self.decision_availability_label.show()
        elif event == "check_failed":
            self.decision_availability_label.setText(
                "Could not check all decision models. Check your OpenRouter key and connection."
            )
            self.decision_availability_label.show()
        elif event == "check_complete":
            self._decision_check_inflight = False
            if self.decision_availability_label.text() == "Checking decision model availability...":
                self.decision_availability_label.hide()

    def _set_decision_model_available(self, model: str, available: bool) -> None:
        combo = self.decision_model_combo
        index = combo.findData(model)
        if index < 0:
            return
        item = combo.model().item(index)
        if item is not None:
            item.setEnabled(available)
        combo.setItemText(index, model if available else f"{model} (unavailable)")
        combo.setItemData(
            index,
            "" if available else "No available OpenRouter endpoint",
            Qt.ItemDataRole.ToolTipRole,
        )

    def _restore_decision_model(self, model: str, generation: int) -> None:
        if self._decision_unavailable_generation.get(model) == generation:
            # Keep the option disabled until a fresh provider listing confirms it.
            self._refresh_decision_model_availability()

    def _apply_appearance(self, *_args) -> None:
        choice = self.appearance_combo.currentData()
        scheme = QApplication.styleHints().colorScheme()
        dark = choice == "dark" or (choice == "system" and scheme == Qt.ColorScheme.Dark)
        if choice == "system" and scheme == Qt.ColorScheme.Unknown:
            dark = self._system_dark_fallback
        chrome_color, panel_color, _ = workspace_surfaces(dark)
        chrome = QColor(chrome_color)
        border = QColor(panel_border_color(dark))
        shell = self.centralWidget()
        panel = QColor(panel_color)
        if shell.property("acrylicBackdrop") and self.isWindow():
            # Preserve the contrast between surfaces over a bright backdrop.
            panel = QColor(*ACRYLIC_PANEL_RGBA["dark" if dark else "light"])
        elif shell.property("acrylicBackdrop"):
            chrome.setAlpha(ACRYLIC_SURFACE_ALPHA)
            panel.setAlpha(ACRYLIC_SURFACE_ALPHA)
        shell.set_colors(chrome=chrome, panel=panel, border=border)
        style = render_settings_colors(
            self._settings_style_template
            .replace("@type_body@", str(TYPE.body))
            .replace("@type_supporting@", str(TYPE.supporting))
            .replace("@radius_usage_table@", str(CORNERS.squircle))
            .replace("@type_section@", str(TYPE.section_heading))
            .replace("@type_page@", str(TYPE.page_heading))
            .replace("@type_dialog_heading@", str(TYPE.dialog_heading))
            .replace("@weight_medium@", str(TYPE.medium))
            .replace("@weight_semibold@", str(TYPE.semibold))
            .replace("@weight_bold@", str(TYPE.bold))
            .replace("@radius_dropdown_item@", str(CORNERS.dropdown_item))
            .replace("@dropdown_item_vertical@", str(SETTINGS.dropdown_item_vertical))
            .replace("@dropdown_item_horizontal@", str(SETTINGS.dropdown_item_horizontal))
            .replace("@dropdown_vertical@", str(SETTINGS.dropdown_vertical))
            .replace("@dropdown_right@", str(SETTINGS.dropdown_right))
            .replace("@dropdown_left@", str(SETTINGS.dropdown_left))
            .replace("@dropdown_height@", str(SETTINGS.dropdown_height))
            .replace("@slider_track_height@", str(SETTINGS.slider_track_height))
            .replace("@slider_track_radius@", str(SETTINGS.slider_track_radius))
            .replace("@slider_thumb_size@", str(SETTINGS.slider_thumb_size))
            .replace("@slider_focused_thumb_size@", str(SETTINGS.slider_focused_thumb_size))
            .replace("@slider_thumb_radius@", str(SETTINGS.slider_thumb_radius))
            .replace("@slider_thumb_margin@", str(SETTINGS.slider_thumb_margin))
            .replace("@dropdown_popup_padding@", str(SETTINGS.dropdown_popup_padding))
            .replace("@radius_input@", str(CORNERS.input))
            .replace("@radius_spinbox@", str(CORNERS.spinbox))
            .replace("@radius_settings_button@", str(CORNERS.settings_button))
            .replace("@input_vertical@", str(SPACING.input_vertical))
            .replace("@input_horizontal@", str(SPACING.input_horizontal))
            .replace("@button_vertical@", str(SPACING.settings_button_vertical))
            .replace("@button_horizontal@", str(SPACING.settings_button_horizontal)),
            dark,
        )
        style = re.sub(
            r"(font-size:\s*)(\d+)px",
            lambda match: f"{match.group(1)}{round(int(match.group(2)) * self._ui_zoom)}px",
            style,
        )
        font_family = self.font().family()
        if font_family.startswith("Noto Sans"):
            style = style.replace("font-family: Segoe UI", f"font-family: '{font_family}'")
        self.setProperty("lightAppearance", not dark)
        if not self.isWindow():
            self.window().setProperty("lightAppearance", not dark)
        self.setStyleSheet(style)
        self.refresh_microphones_button.setFixedSize(
            round(CONTROL_SIZE.composer_button * self._ui_zoom),
            round(CONTROL_SIZE.composer_button * self._ui_zoom),
        )
        self.microphone_level_meter.play_button.setFixedSize(
            round(CONTROL_SIZE.composer_button * self._ui_zoom),
            round(CONTROL_SIZE.composer_button * self._ui_zoom),
        )
        self.refresh_microphones_button.update()
        self.toast_monitor_combo.setItemIcon(
            self.toast_monitor_combo.findData("all"),
            lucide_icon("panels-right-bottom", theme_for(dark).text),
        )
        self.toast_monitor_combo.setItemIcon(
            self.toast_monitor_combo.findData("current"),
            lucide_icon("rectangle-horizontal", theme_for(dark).text),
        )
        for mode, icon in (("queue", "list-plus"), ("steer", "arrow-elbow-down-right")):
            self.busy_message_combo.setItemIcon(
                self.busy_message_combo.findData(mode), lucide_icon(icon, theme_for(dark).text)
            )
        icon_size = round(CONTROL_SIZE.settings_dropdown_icon * self._ui_zoom)
        for combo in (self.toast_monitor_combo, self.busy_message_combo, self.approval_mode_combo):
            combo.setIconSize(QSize(icon_size, icon_size))
        self.approval_mode_combo._update_icon_colors()
        # Qt reapplies stylesheet minimum heights on theme changes, so restore
        # the shared row height after the stylesheet has been installed.
        reference = getattr(self.window(), "settings_button", None)
        if reference is not None:
            self.set_sidebar_item_height(reference.sizeHint().height())
        theme = theme_for(dark)
        for button in self._settings_navigation.buttons():
            button.setIcon(
                self._navigation_icon(
                    button.property("navigationTitle"),
                    theme.sidebar_text,
                    theme.sidebar_selected,
                )
            )
        self.back_to_app_button.setIcon(
            self._navigation_icon(
                "Back to app",
                theme.sidebar_text,
                theme.sidebar_selected,
            )
        )
        self._brand_label.setPixmap(
            render_sidebar_wordmark(
                self._brand_label.size(),
                self.devicePixelRatioF(),
                QColor(theme.sidebar_text),
            )
        )
        if sys.platform == "win32" and self.isVisible() and self.isWindow():
            set_title_bar_appearance(int(self.winId()), dark=dark, caption_color=chrome.name())
        palette = QApplication.style().standardPalette()
        for role_name, color in settings_palette(dark).items():
            palette.setColor(getattr(QPalette.ColorRole, role_name), QColor(color))
        QApplication.setPalette(palette)
        for switch in self.findChildren(_SettingsSwitch):
            switch.setProperty("lightAppearance", not dark)
            switch.update()

    def _load_settings(self) -> None:
        self.launch_readiness_combo.setCurrentIndex(
            self.launch_readiness_combo.findData(self._settings.launch_readiness_mode)
        )
        self.launch_readiness_classifier_combo.setCurrentIndex(
            self.launch_readiness_classifier_combo.findData(
                self._settings.launch_readiness_classifier
            )
        )
        self.launch_readiness_attempts.setValue(self._settings.launch_readiness_attempts)
        self.launch_readiness_cycles.setValue(self._settings.launch_readiness_cycles)
        self.decision_models_checkbox.setChecked(self._settings.decision_models_enabled)
        self.decision_model_combo.setCurrentIndex(
            self.decision_model_combo.findData(self._settings.decision_model)
        )
        self.tool_filtering_checkbox.setChecked(self._settings.tool_filtering_enabled)
        for combo, value in (
            (self.openai_reasoning_combo, self._settings.openai_reasoning_effort),
            (self.openai_verbosity_combo, self._settings.openai_verbosity),
            (self.openai_summary_combo, self._settings.openai_reasoning_summary),
            (self.openai_tier_combo, self._settings.openai_service_tier),
            (self.openai_websocket_combo, self._settings.openai_transport),
        ):
            combo.setCurrentIndex(combo.findData(value))
        self.openai_programmatic_checkbox.setChecked(self._settings.openai_programmatic_tools)
        provider_index = self.provider_combo.findData(self._settings.selected_provider.value)
        if provider_index >= 0:
            self.provider_combo.setCurrentIndex(provider_index)
        model_id = self._settings.model_for()
        model_index = next(
            (
                index
                for index in range(self.model_combo.count())
                if self.model_combo.itemData(index) == model_id
                and self.model_combo.itemData(index, _MODEL_REASONING_EFFORT_ROLE)
                == self._settings.planner_reasoning_effort
            ),
            -1,
        )
        if model_index >= 0:
            self.model_combo.setCurrentIndex(model_index)
        else:
            self._set_custom_model(self.model_combo, model_id)
        text_index = next(
            (
                index
                for index in range(self.text_model_combo.count())
                if self.text_model_combo.itemData(index)
                == self._settings.text_model_for(self._settings.selected_provider)
                and (
                    not self._settings.text_model_for(self._settings.selected_provider)
                    or self.text_model_combo.itemData(index, _MODEL_REASONING_EFFORT_ROLE)
                    == self._settings.text_planner_reasoning_effort
                )
            ),
            -1,
        )
        if text_index >= 0:
            self.text_model_combo.setCurrentIndex(text_index)

        self.planner_token_limit.setValue(self._settings.planner_max_output_tokens)
        self.llm_retry_count.setValue(self._settings.llm_retry_count)
        self.llm_retry_delay.setValue(self._settings.llm_retry_delay_seconds)
        hotkey_index = self.hotkey_combo.findData(self._settings.activation_hotkey)
        if hotkey_index >= 0:
            self.hotkey_combo.setCurrentIndex(hotkey_index)
        self.auto_download_updates_checkbox.setChecked(self._settings.auto_download_updates)
        self.voice_pointer_checkbox.setChecked(self._settings.voice_pointer_questions)
        self.voice_wake_checkbox.setChecked(self._settings.voice_wake_enabled)
        self.voice_read_checkbox.setChecked(self._settings.voice_read_replies)
        self.sounds_enabled_checkbox.setChecked(self._settings.sounds_enabled)
        self.sound_checkbox.setChecked(self._settings.activation_sound_enabled)
        self.sound_checkbox.setEnabled(self._settings.sounds_enabled)
        self.auto_correct_checkbox.setChecked(self._settings.auto_correct_spelling)
        activation_labels = {
            "native": "Windows activation",
            "title_bar": "Click exposed title bar",
            "task_view": "Select from Task View",
        }
        self.activation_order_list.clear()
        for method in self._settings.foreground_activation_order:
            item = QListWidgetItem(activation_labels[method])
            item.setData(Qt.ItemDataRole.UserRole, method)
            self.activation_order_list.addItem(item)
        self.pointer_checkbox.setChecked(self._settings.pointer_animation_enabled)
        self.mouse_trail_checkbox.setChecked(self._settings.mouse_trail_enabled)
        self.local_diagnostics_checkbox.setChecked(self._settings.local_diagnostics_enabled)
        self.target_highlight_checkbox.setChecked(self._settings.target_highlight_enabled)
        self.target_highlight_labels_checkbox.setChecked(self._settings.target_highlight_labels)
        self.active_cursor_style_combo.setCurrentIndex(
            self.active_cursor_style_combo.findData(self._settings.active_cursor_style)
        )
        companion_mode = (
            "off" if self._settings.cursor_companion == "off"
            else self._settings.cursor_companion_visibility
        )
        self.cursor_companion_combo.setCurrentIndex(
            self.cursor_companion_combo.findData(companion_mode)
        )
        self.cursor_duration.setValue(self._settings.cursor_movement_seconds)
        easing_index = self.cursor_easing.findData(self._settings.cursor_easing)
        if easing_index >= 0:
            self.cursor_easing.setCurrentIndex(easing_index)
        self.native_cursor_checkbox.setChecked(self._settings.use_native_cursor)
        self.screenshot_foreground_retries.setValue(
            self._settings.automation_limits.foreground_activation_retries
        )
        self.guided_step_limit.setValue(self._settings.guided_step_limit)
        self.post_action_ocr_settle.setValue(
            self._settings.automation_limits.post_action_ocr_settle_seconds
        )
        self.post_action_ocr_retries.setValue(
            self._settings.automation_limits.post_action_ocr_retries
        )
        self.post_action_ocr_interval.setValue(
            self._settings.automation_limits.post_action_ocr_interval_seconds
        )
        self.local_plan_execution_limit.setValue(self._settings.local_plan_execution_limit)
        self.local_plan_step_limit.setValue(self._settings.local_plan_step_limit)
        context_index = self.previous_pointer_context.findData(
            self._settings.previous_pointer_context
        )
        if context_index >= 0:
            self.previous_pointer_context.setCurrentIndex(context_index)
        self.focused_grounding_checkbox.setChecked(self._settings.focused_click_grounding_enabled)
        self.screen_map_first_checkbox.setChecked(self._settings.screen_text_first_enabled)
        self.screen_map_text_limit.setValue(self._settings.screen_map_text_limit)
        self.coordinate_grid_checkbox.setChecked(self._settings.coordinate_grid_enabled)
        self.include_previous_visual_state_checkbox.setChecked(
            self._settings.include_previous_visual_state
        )
        self.debug_checkbox.setChecked(self._settings.debug_mode_enabled)
        self.teaching_mode_checkbox.setChecked(self._settings.teaching_mode_enabled)
        self.tool_explanations_checkbox.setChecked(self._settings.tool_choice_explanations_enabled)
        self.capture_indicator_checkbox.setChecked(self._settings.show_capture_privacy_indicators)
        self._refresh_microphone_devices()
        self._refresh_key_status()

    def _saved_microphone_device(self) -> AudioInputDevice | None:
        """Build the saved microphone identity, if the user selected one."""
        if (
            self._settings.microphone_device_index is None
            or not self._settings.microphone_device_name
            or not self._settings.microphone_host_api
        ):
            return None
        return AudioInputDevice(
            index=self._settings.microphone_device_index,
            name=self._settings.microphone_device_name,
            host_api=self._settings.microphone_host_api,
        )

    def _microphone_preference_before_refresh(self) -> AudioInputDevice | None:
        """Preserve a current selection when refreshing the device inventory."""
        if self.microphone_combo.count() == 0:
            return self._saved_microphone_device()

        current_data = self.microphone_combo.currentData()
        if current_data is None:
            return None
        if isinstance(current_data, int):
            return self._audio_input_devices.get(current_data)
        return self._saved_microphone_device()

    @staticmethod
    def _display_microphone_devices(
        devices: tuple[AudioInputDevice, ...],
        preferred: AudioInputDevice | None,
    ) -> list[AudioInputDevice]:
        """Collapse matching names across APIs without merging ambiguous same-API devices."""
        aliases = {"microsoft sound mapper - input", "primary sound capture driver"}
        candidates = [
            device
            for device in devices
            if device.name.casefold().strip() not in aliases
            or (
                preferred is not None
                and device.name == preferred.name
                and device.host_api == preferred.host_api
            )
        ]
        priority = {"Windows WASAPI": 0, "Windows DirectSound": 1, "MME": 2}
        ordered = sorted(candidates, key=lambda item: (priority.get(item.host_api, 3), item.index))
        groups: list[list[AudioInputDevice]] = []
        for device in ordered:
            name = device.name.casefold().strip()
            possible = []
            for group in groups:
                if any(item.host_api == device.host_api for item in group):
                    continue
                group_name = group[0].name.casefold().strip()
                exact = name == group_name
                # PortAudio's MME backend can truncate the name to 31 characters.
                truncated = (
                    device.host_api == "MME" and len(name) == 31 and group_name.startswith(name)
                ) or (
                    group[0].host_api == "MME"
                    and len(group_name) == 31
                    and name.startswith(group_name)
                )
                if exact or truncated:
                    possible.append(group)
            if len(possible) == 1:
                possible[0].append(device)
            else:
                groups.append([device])

        result = []
        for group in groups:
            selected = next(
                (
                    item
                    for item in group
                    if preferred is not None
                    and item.name == preferred.name
                    and item.host_api == preferred.host_api
                    and item.index == preferred.index
                ),
                None,
            )
            if selected is None and preferred is not None:
                matches = [
                    item
                    for item in group
                    if item.name == preferred.name and item.host_api == preferred.host_api
                ]
                selected = matches[0] if len(matches) == 1 else None
            result.append(selected or group[0])
        return result

    def _refresh_microphone_devices(self) -> None:
        """Refresh available inputs and retain the saved identity when possible."""
        preferred_device = self._microphone_preference_before_refresh()
        self.microphone_combo.clear()
        self.microphone_combo.addItem("Use Windows default microphone", None)
        self._audio_input_devices = {}

        try:
            devices = self._audio_device_service.list_available()
        except AudioDeviceError as exc:
            self._add_unavailable_microphone(preferred_device)
            self._set_microphone_feedback(translate(str(exc)), unavailable=True)
            return

        visible_devices = self._display_microphone_devices(devices, preferred_device)
        self._audio_input_devices = {device.index: device for device in visible_devices}
        for device in visible_devices:
            duplicate_name = (
                sum(other.name.casefold() == device.name.casefold() for other in visible_devices)
                > 1
            )
            label = device.display_name if duplicate_name else device.name
            self.microphone_combo.addItem(label, device.index)

        if preferred_device is None:
            self.microphone_combo.setCurrentIndex(0)
            if devices:
                self._update_microphone_status()
            else:
                self._set_microphone_feedback(
                    translate("No microphone inputs were found."),
                    unavailable=True,
                )
            return

        matching_devices = [
            device
            for device in devices
            if device.name == preferred_device.name and device.host_api == preferred_device.host_api
        ]
        selected_device = next(
            (device for device in matching_devices if device.index == preferred_device.index),
            matching_devices[0] if len(matching_devices) == 1 else None,
        )
        if selected_device is None:
            self._add_unavailable_microphone(preferred_device)
            self._set_microphone_feedback(
                translate("Unavailable. Choose another microphone or the Windows default."),
                unavailable=True,
            )
            return

        selected_index = self.microphone_combo.findData(selected_device.index)
        self.microphone_combo.setCurrentIndex(selected_index)
        self._update_microphone_status()

    def _add_unavailable_microphone(self, device: AudioInputDevice | None) -> None:
        """Keep an unavailable saved choice visible instead of silently changing devices."""
        if device is None:
            return
        self.microphone_combo.addItem(
            translate(
                "Saved microphone unavailable: {device} - {host_api}",
                device=device.name,
                host_api=device.host_api,
            ),
            "saved-device-unavailable",
        )
        self.microphone_combo.setCurrentIndex(self.microphone_combo.count() - 1)

    def _selected_audio_device_for_test(self) -> AudioInputDevice | None:
        """Resolve the current Settings choice for the local microphone meter."""
        if self._close_guard is not None and self._close_guard():
            raise ValueError("Finish the active Munshi request before testing the microphone.")
        selected_index = self.microphone_combo.currentData()
        if selected_index is None:
            return None
        if isinstance(selected_index, int):
            device = self._audio_input_devices.get(selected_index)
            if device is not None:
                return device
        raise ValueError("Choose an available microphone before starting the level test.")

    def microphone_test_is_running(self) -> bool:
        """Expose whether the settings meter currently owns an input stream."""
        return self.microphone_level_meter.is_running()

    def _on_microphone_test_running_changed(self, running: bool) -> None:
        """Prevent changing the selected device while its input stream is open."""
        self.microphone_combo.setEnabled(not running)
        self.refresh_microphones_button.setEnabled(not running)

    def _set_microphone_feedback(self, message: str, *, unavailable: bool = False) -> None:
        """Show feedback next to the microphone control when it needs attention."""
        if not hasattr(self, "microphone_status"):
            return
        self.microphone_status.setText(message)
        self.microphone_status.setProperty("unavailable", unavailable)
        self.microphone_status.style().unpolish(self.microphone_status)
        self.microphone_status.style().polish(self.microphone_status)
        self.microphone_status.setVisible(bool(message))

    def _update_microphone_status(self) -> None:
        """Show whether the selected microphone has been saved."""
        selected = self.microphone_combo.currentData()
        if selected == "saved-device-unavailable":
            self._set_microphone_feedback(
                translate("Unavailable. Choose another microphone or the Windows default."),
                unavailable=True,
            )
            return
        self._set_microphone_feedback("")

    def _selected_provider(self) -> Provider:
        return Provider(self.provider_combo.currentData())

    def _selected_transcription_provider(self) -> Provider:
        value = self.transcription_provider_combo.currentData()
        return Provider(value) if value else self._selected_provider()

    def _on_transcription_provider_changed(self) -> None:
        self._populate_transcription_models(self._selected_transcription_provider())

    def _populate_transcription_models(self, provider: Provider) -> None:
        self.transcription_model_label.setText(
            translate("{provider} transcription model", provider=provider.display_name)
        )
        with QSignalBlocker(self.transcription_model_combo):
            self.transcription_model_combo.clear()
            for label, model_id in TRANSCRIPTION_MODELS.get(provider, ()):
                self.transcription_model_combo.addItem(translate(label), model_id)
            self.transcription_model_combo.addItem(translate("Custom"), "__custom__")
            self._set_custom_model(self.transcription_model_combo, self._settings.transcription_model_for(provider))

    def _on_provider_changed(self) -> None:
        provider = self._selected_provider()
        if hasattr(self, "_auto_save_timer") and self._auto_save_timer.isActive():
            self._auto_save_timer.stop()
            with QSignalBlocker(self.provider_combo):
                self.provider_combo.setCurrentIndex(
                    self.provider_combo.findData(self._settings.selected_provider.value)
                )
                saved = self._save_settings()
                if not saved:
                    return
                self.provider_combo.setCurrentIndex(self.provider_combo.findData(provider.value))
        if hasattr(self, "_api_key_provider"):
            self._commit_api_key()
            if not self.api_key_input.text():
                self._api_key_provider = provider
        self._populate_provider_models(provider)
        self._refresh_key_status()

    def _populate_provider_models(self, provider: Provider) -> None:
        """Show model IDs and transcription choices supported by the selected platform."""
        if getattr(self, "_custom_model_provider", None) != provider:
            for editor, _error, _page, _container in self._custom_model_fields.values():
                editor.clear()
            self._custom_model_provider = provider
        self.openai_options.setVisible(provider == Provider.OPENAI)
        config = PROVIDERS[provider]
        self.api_key_label.setText(translate("{provider} API key", provider=provider.display_name))
        self.visual_model_label.setText(
            translate("Vision planner model ({provider})", provider=provider.display_name)
        )
        self.text_model_label.setText(
            translate("Text planner model ({provider})", provider=provider.display_name)
        )
        self.verification_model_label.setText(
            translate("Text verification model ({provider})", provider=provider.display_name)
        )
        self.verification_model_combo.clear()
        default_verifier = self._settings.default_verification_model_for(provider)
        self.verification_model_combo.addItem(
            translate(friendly_model_label(config.verification_model_label)), default_verifier
        )
        selected_verifier = self._settings.verification_model_for(provider)
        self.verification_model_combo.addItem(translate("Custom"), "__custom__")
        self._set_custom_model(self.verification_model_combo, selected_verifier)
        self._populate_transcription_models(self._selected_transcription_provider())

        visual_model_id = self._settings.model_for(provider)
        text_model_id = self._settings.text_model_for(provider)
        self.model_combo.clear()
        for label, model_id, effort in config.visual_models:
            self.model_combo.addItem(translate(friendly_model_label(label)), model_id)
            index = self.model_combo.count() - 1
            self.model_combo.setItemData(index, effort, _MODEL_REASONING_EFFORT_ROLE)
            self.model_combo.setItemData(
                index,
                f"{provider.display_name} model ID: {model_id}",
                Qt.ItemDataRole.ToolTipRole,
            )
        self.model_combo.addItem(translate("Custom"), "__custom__")
        visual_index = next(
            (
                index
                for index in range(self.model_combo.count())
                if self.model_combo.itemData(index) == visual_model_id
            ),
            -1,
        )
        if visual_index >= 0:
            self.model_combo.setCurrentIndex(visual_index)
        else:
            self._set_custom_model(self.model_combo, visual_model_id)

        self.text_model_combo.clear()
        for label, model_id, effort in config.text_models:
            self.text_model_combo.addItem(translate(friendly_model_label(label)), model_id)
            self.text_model_combo.setItemData(
                self.text_model_combo.count() - 1, effort, _MODEL_REASONING_EFFORT_ROLE
            )
        text_index = next(
            (
                index
                for index in range(self.text_model_combo.count())
                if self.text_model_combo.itemData(index) == text_model_id
            ),
            -1,
        )
        if text_index >= 0:
            self.text_model_combo.setCurrentIndex(text_index)
        if hasattr(self, "_custom_model_fields") and hasattr(self, "_model_catalog"):
            self._model_catalog_checked = 0.0
            self._update_model_details()

    def _model_selectors(self):
        return (
            self.transcription_model_combo,
            self.model_combo,
            self.text_model_combo,
            self.verification_model_combo,
            self.decision_model_combo,
        )

    def _setup_model_details(self):
        self.model_catalog_loaded.connect(self._apply_model_catalog)
        for combo in self._model_selectors():
            combo.enable_model_details()
            combo.popupOpening.connect(self._update_model_details)
            combo.popupOpening.connect(self._refresh_model_catalog)
        self._update_model_details()

    def _update_model_details(self):
        provider = self._selected_provider().value
        for combo in self._model_selectors():
            source = (
                "openrouter"
                if combo is self.decision_model_combo
                else provider
            )
            for index in range(combo.count()):
                model_id = combo.itemData(index)
                if combo is self.text_model_combo and model_id == "":
                    model_id = self._custom_model_value(self.model_combo)
                elif model_id == "__custom__" and combo in self._custom_model_fields:
                    model_id = self._custom_model_fields[combo][0].text().strip()
                details = model_details(
                    source,
                    model_id,
                    self._model_catalog,
                    self._model_speeds,
                    self._local_model_speeds,
                )
                capability = model_capability(model_id)
                combo.setItemData(index, details, MODEL_DETAILS_ROLE)
                combo.setItemData(index, capability, MODEL_CAPABILITY_ROLE)
                combo.setItemData(
                    index, model_metrics(details) if details else [], MODEL_METRICS_ROLE
                )
                if details:
                    label = {1: "Basic", 2: "Balanced", 3: "Strongest"}.get(capability)
                    capability_note = (
                        f"Capability: {label} ({capability} lightning {'bolt' if capability == 1 else 'bolts'}). "
                        "A rough guide for this kind of task, not a benchmark. Speed is shown separately.\n"
                        if label
                        else "Capability has not been rated.\n"
                    )
                    note = (
                        "OpenAI reference prices may be outdated; tiers may differ. "
                        if source == "openai"
                        else "OpenRouter list prices may differ from the final provider's charge. "
                    )
                    explanation = (
                        "Input is what you send; output is what the model returns. "
                        "1M means one million tokens, which are pieces of text. The clock "
                        "shows response speed. Past-call times vary with the task and connection. "
                        "Fast and Standard describe routing; Quick, Balanced and Deep describe thinking time."
                    )
                    tooltip = capability_note + details + "\n" + note + explanation
                    combo.setItemData(index, tooltip, Qt.ItemDataRole.ToolTipRole)
                    combo.setItemData(index, tooltip, Qt.ItemDataRole.AccessibleDescriptionRole)
                else:
                    combo.setItemData(index, "", Qt.ItemDataRole.ToolTipRole)
                    combo.setItemData(index, "", Qt.ItemDataRole.AccessibleDescriptionRole)
            combo.view().viewport().update()

    def _refresh_model_catalog(self):
        if self._model_catalog_inflight:
            return
        ids = set()
        for combo in self._model_selectors():
            if (
                combo is not self.decision_model_combo
                and self._selected_provider() != Provider.OPENROUTER
            ):
                continue
            for index in range(combo.count()):
                model_id = combo.itemData(index)
                if model_id == "__custom__" and combo in self._custom_model_fields:
                    model_id = self._custom_model_fields[combo][0].text().strip()
                if isinstance(model_id, str) and "/" in model_id:
                    ids.add(model_id.split(":", 1)[0])
        if monotonic() - self._model_catalog_checked < 600 and ids.issubset(self._model_speeds):
            return
        self._model_catalog_inflight = True

        def run():
            try:
                root = getattr(self._diagnostics, "_root", None)
                local_speeds = local_call_speeds(
                    root if isinstance(root, Path) else diagnostics_root_path()
                )
                self.model_catalog_loaded.emit({}, {}, local_speeds, False)
                catalog = fetch_catalog()
                self.model_catalog_loaded.emit(catalog, {}, local_speeds, False)
                model_ids = sorted(ids)
                with ThreadPoolExecutor(max_workers=6) as pool:
                    speeds = dict(zip(model_ids, pool.map(fetch_speed, model_ids), strict=False))
            except Exception:
                catalog, speeds = {}, {}
                local_speeds = locals().get("local_speeds", {})
            try:
                self.model_catalog_loaded.emit(catalog, speeds, local_speeds, True)
            except RuntimeError:
                pass  # The window was closed while the read was in flight.

        Thread(target=run, name="settings-model-catalog", daemon=True).start()

    @Slot(object, object, object, bool)
    def _apply_model_catalog(self, catalog, speeds, local_speeds, complete):
        self._model_catalog_inflight = not complete
        if complete:
            self._model_catalog_checked = monotonic() if catalog else 0.0
        self._model_catalog = catalog if isinstance(catalog, dict) else {}
        self._model_speeds = speeds if isinstance(speeds, dict) else {}
        self._local_model_speeds = local_speeds if isinstance(local_speeds, dict) else {}
        self._update_model_details()

    def set_close_guard(self, guard: Callable[[], bool]) -> None:
        """Prevent shutdown while an app-level worker is using the microphone or API."""
        self._close_guard = guard

    def set_text_request_enabled(self, enabled: bool) -> None:
        """Enable direct text input only while the request controller is idle."""
        self.text_request_input.setEnabled(enabled)
        self.send_text_request_button.setEnabled(enabled)

    def set_text_request_queued(self, queued: bool, text: str | None = None) -> None:
        """Show whether a request will replace the next microphone activation."""
        self.cancel_text_request_button.setEnabled(queued)
        self.text_request_status.setText(
            translate("Queued: {text}", text=text)
            if queued and text
            else translate("No text request queued.")
        )

    @Slot()
    def _submit_text_request(self) -> None:
        """Emit a typed instruction for the same agent graph used by voice requests."""
        text = self.text_request_input.text().strip()
        if not text:
            QMessageBox.information(
                self,
                translate("Enter a request"),
                translate("Type a request for Munshi first."),
            )
            return
        self._queue_text_request(text)

    def _queue_text_request(self, text: str) -> None:
        """Queue typed text from the settings input field."""
        self.text_request_submitted.emit(text)
        self.text_request_input.clear()

    def _refresh_key_status(self) -> None:
        provider = self._selected_provider()
        self.delete_key_button.setToolTip(
            f"Delete the saved {provider.display_name} key from Windows Credential Manager."
        )
        self.delete_key_button.setAccessibleName(f"Delete saved {provider.display_name} key")
        try:
            prefix = self._service.api_key_prefix(provider)
            saved = self._service.has_api_key(provider)
        except SettingsError:
            self.api_key_input.setPlaceholderText(translate("Secure storage unavailable"))
            self.delete_key_button.hide()
        else:
            self.api_key_input.setPlaceholderText(
                f"{prefix}\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"
                if prefix
                else translate("Enter API key")
            )
            self.delete_key_button.setVisible(saved)
            self.api_key_input.setToolTip(
                translate("Using a key from the development .env file") if prefix and not saved else ""
            )
        try:
            decision_prefix = self._service.api_key_prefix(Provider.OPENROUTER)
            decision_saved = self._service.has_api_key(Provider.OPENROUTER)
        except SettingsError:
            self.decision_api_key_input.setPlaceholderText(translate("Secure storage unavailable"))
            self.decision_delete_key_button.hide()
        else:
            self.decision_api_key_input.setPlaceholderText(
                f"{decision_prefix}\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022"
                if decision_prefix
                else translate("Enter API key")
            )
            self.decision_delete_key_button.setVisible(decision_saved)
            self.decision_api_key_input.setToolTip(
                translate("Using a key from the development .env file")
                if decision_prefix and not decision_saved else ""
            )

    def _update_icon_model_ui(self, *_args) -> None:
        custom = self.icon_model_combo.currentData() == "custom"
        self.icon_model_repository.setVisible(custom)
        self.icon_model_download_button.setVisible(custom)
        if custom:
            try:
                folder = icon_model_dir(self.icon_model_repository.text().strip())
                installed = (folder / "vision.onnx").is_file() and (folder / "labels.npz").is_file()
                text = "Installed. Restart Munshi to use this model." if installed else "Not installed. Template matching will be used."
            except ValueError:
                text = "Enter a Hugging Face ID in the form owner/model."
        else:
            from desktop_agent.application.mobileclip2_icon_classifier import MobileClip2IconClassifier
            text = "Installed" if MobileClip2IconClassifier.available() else "Not installed. Template matching will be used."
        self.icon_model_status.setText(translate(text))
        controls_layout = self.icon_model_controls.layout()
        controls_layout.invalidate()
        visible_controls = [
            widget for widget in (
                self.icon_model_combo, self.icon_model_repository,
                self.icon_model_download_button, self.icon_model_status, self.icon_model_link,
            ) if not widget.isHidden()
        ]
        width = max(1, self.icon_model_controls.width())
        controls_height = sum(
            max(
                widget.minimumSizeHint().height(),
                widget.heightForWidth(width) if widget.hasHeightForWidth() else widget.sizeHint().height(),
            )
            for widget in visible_controls
        ) + max(0, len(visible_controls) - 1) * controls_layout.spacing()
        self.icon_model_controls.setFixedHeight(controls_height)
        self.icon_model_controls.updateGeometry()
        parent = self.icon_model_controls.parentWidget()
        while parent is not None and not isinstance(parent, _ResponsiveSettingsRow):
            parent = parent.parentWidget()
        if parent is not None:
            parent.setMinimumHeight(0)
            parent.layout().invalidate()
            parent.setMinimumHeight(parent.heightForWidth(max(1, parent.width())))
            parent.updateGeometry()

    def _download_icon_model(self) -> None:
        repo = self.icon_model_repository.text().strip()
        try:
            icon_model_dir(repo)
        except ValueError:
            self.icon_model_status.setText(translate("Enter a Hugging Face ID in the form owner/model."))
            return
        self.icon_model_download_button.setEnabled(False)
        self.icon_model_status.setText(translate("Downloading model..."))
        def run():
            try:
                download_icon_model(repo)
            except Exception:
                try:
                    self.icon_model_downloaded.emit(False, repo)
                except RuntimeError:
                    pass
            else:
                try:
                    self.icon_model_downloaded.emit(True, repo)
                except RuntimeError:
                    pass
        Thread(target=run, name="icon-model-download", daemon=True).start()

    @Slot(bool, str)
    def set_model_pack_controls(self, updater):
        from desktop_agent.infrastructure.model_packs import REQUIRED

        if updater.model_plan is None:
            return
        panel = self._model_packs_panel
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, _SETTINGS_SECTION_GAP, 0, 0)
        layout.setSpacing(_SETTINGS_ROW_GAP)
        heading = QLabel(translate("Local model packs"))
        heading.setObjectName("settingsRowTitle")
        layout.addWidget(heading)
        rows = {}
        for model_id, name in (
            ("local_intent", translate("Local intent")),
            ("dekho", "Dekho"),
            ("ui_tag", "UI-TAG"),
            ("mobilenet", "MobileNet"),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(name))
            status = QLabel()
            status.setObjectName("settingsNote")
            row.addWidget(status)
            row.addStretch()
            download = SettingsButton(translate("Download"))
            download.clicked.connect(lambda _, item=model_id: updater.download_model(item))
            row.addWidget(download)
            remove = SettingsButton(translate("Remove"))
            remove.clicked.connect(lambda _, item=model_id: updater.remove_model(item))
            row.addWidget(remove)
            rows[model_id] = status, download, remove
            layout.addLayout(row)
        footer = QHBoxLayout()
        message = QLabel()
        message.setObjectName("settingsNote")
        message.setWordWrap(True)
        footer.addWidget(message, 1)
        check = SettingsButton(translate("Check for updates"))
        check.clicked.connect(updater.check)
        footer.addWidget(check)
        layout.addLayout(footer)

        def refresh():
            busy = updater.model_controls_busy
            for model_id, (status, download, remove) in rows.items():
                present, available = updater.model_state(model_id)
                if model_id in updater.model_plan.retired:
                    label = "Retired"
                elif present:
                    label = "Update available" if available else "Installed"
                else:
                    label = "Not installed"
                status.setText(translate(label))
                download.setText(translate("Update" if present else "Download"))
                download.setVisible(available)
                download.setEnabled(not busy)
                remove.setVisible(present and model_id not in REQUIRED)
                remove.setEnabled(not busy)
            check.setEnabled(not busy)
            if updater.model_error:
                message.setText(translate("Could not update local models. Try again."))
            elif updater.model_restart_needed:
                message.setText(translate("Restart Munshi to apply model changes."))
            else:
                message.clear()

        updater.models_changed.connect(refresh)
        refresh()
        panel.show()

    def _on_icon_model_downloaded(self, success: bool, repo: str) -> None:
        self.icon_model_download_button.setEnabled(True)
        if self.icon_model_repository.text().strip() != repo:
            self._update_icon_model_ui()
        elif success:
            self._update_icon_model_ui()
        else:
            self.icon_model_status.setText(translate("Download failed. Check the ID, connection, and model format."))

    def _setup_auto_save(self) -> None:
        self._api_key_provider = self._selected_provider()
        self._settings_pending = False
        self._save_errors: dict[str, str] = {}
        self._auto_save_timer = QTimer(self)
        self._auto_save_timer.setSingleShot(True)
        self._auto_save_timer.setInterval(500)
        self._auto_save_timer.timeout.connect(self._save_settings)
        for combo in self.centralWidget().findChildren(QComboBox):
            if combo is not self.language_combo:
                combo.activated.connect(self._schedule_auto_save)
        for checkbox in self.centralWidget().findChildren(QCheckBox):
            checkbox.clicked.connect(self._schedule_auto_save)
        for spin_type in (QSpinBox, QDoubleSpinBox):
            for spin in self.centralWidget().findChildren(spin_type):
                spin.valueChanged.connect(self._schedule_auto_save)
        self.cursor_duration.valueChanged.connect(self._schedule_auto_save)
        for editor, _error, _page, _container in self._custom_model_fields.values():
            editor.textEdited.connect(self._schedule_auto_save)
        self.activation_order_list.orderChanged.connect(self._schedule_auto_save)
        self.icon_model_repository.editingFinished.connect(self._schedule_auto_save)
        self.api_key_input.editingFinished.connect(self._commit_api_key)
        self.decision_api_key_input.editingFinished.connect(self._commit_decision_api_key)

    def _schedule_auto_save(self, *_args) -> None:
        self._settings_pending = True
        self._auto_save_timer.start()

    def _set_save_error(self, kind: str, message: str = "") -> None:
        if message:
            self._save_errors[kind] = message
        else:
            self._save_errors.pop(kind, None)
        self.save_status.setText("\n".join(self._save_errors.values()))
        self.save_status.setVisible(bool(self._save_errors))

    def _commit_api_key(self) -> bool:
        key = self.api_key_input.text().strip()
        if not key:
            return True
        try:
            self._service.save_api_key(self._api_key_provider, key)
        except SettingsError as exc:
            self._set_save_error(
                "key", translate("Could not save API key: {error}", error=str(exc))
            )
            return False
        self.api_key_input.clear()
        self._api_key_provider = self._selected_provider()
        self._refresh_key_status()
        self._set_save_error("key")
        return True

    def _commit_decision_api_key(self) -> bool:
        key = self.decision_api_key_input.text().strip()
        if not key:
            return True
        try:
            self._service.save_api_key(Provider.OPENROUTER, key)
        except SettingsError as exc:
            self._set_save_error(
                "decision_key", translate("Could not save API key: {error}", error=str(exc))
            )
            return False
        self.decision_api_key_input.clear()
        self._refresh_key_status()
        self._set_save_error("decision_key")
        self._refresh_decision_model_availability()
        return True

    def save_approval_mode(self, mode: str) -> bool:
        """Persist the composer selection without saving unrelated form edits."""
        if mode not in {"ask", "autonomous"}:
            return False
        try:
            persisted = self._service.load()
            updated = type(persisted).model_validate(
                {**persisted.model_dump(), "approval_mode": mode}
            )
            self._service.save(updated)
        except (SettingsError, ValueError) as exc:
            self._set_save_error(
                "settings", translate("Could not save settings: {error}", error=str(exc))
            )
            return False
        self._settings = self._settings.model_copy(update={"approval_mode": mode})
        self.approval_mode_combo.setCurrentIndex(self.approval_mode_combo.findData(mode))
        self._set_save_error("settings")
        self.approval_mode_saved.emit(mode)
        return True

    def save_language(self, language: str) -> bool:
        if language not in dict(available_languages()):
            return False
        try:
            persisted = self._service.load()
            updated = type(persisted).model_validate(
                {**persisted.model_dump(), "language": language}
            )
            self._service.save(updated)
        except (SettingsError, ValueError) as exc:
            with QSignalBlocker(self.language_combo):
                self.language_combo.setCurrentIndex(
                    self.language_combo.findData(self._settings.language)
                )
            self._set_save_error(
                "settings", translate("Could not save settings: {error}", error=str(exc))
            )
            return False
        self._settings = self._settings.model_copy(update={"language": language})
        with QSignalBlocker(self.language_combo):
            self.language_combo.setCurrentIndex(self.language_combo.findData(language))
        self._set_save_error("settings")
        self.language_saved.emit(language)
        return True

    def refresh_language_choices(self) -> None:
        with QSignalBlocker(self.language_combo):
            self.language_combo.clear()
            for value, label in available_languages():
                self.language_combo.addItem(translate(label) if value == "system" else label, value)
            index = self.language_combo.findData(self._settings.language)
            self.language_combo.setCurrentIndex(index if index >= 0 else 0)

    def _save_settings(self) -> bool:
        self._validate_custom_models()
        provider = self._selected_provider()
        try:
            model = self._selected_model_id()
            if not PROVIDERS[provider].accepts_model_id(model):
                model = self._settings.model_for(provider)
            updated = self._settings.with_provider_model(provider, model)
            text_planner_models = dict(updated.text_planner_models)
            for existing_provider in PROVIDERS:
                if not text_planner_models.get(existing_provider.value):
                    text_planner_models[existing_provider.value] = self._settings.text_model_for(
                        existing_provider
                    )
            text_planner_models[provider.value] = self.text_model_combo.currentData() or ""
            verification_model = self._custom_model_value(self.verification_model_combo)
            if not PROVIDERS[provider].accepts_model_id(verification_model):
                verification_model = self._settings.verification_model_for(provider)
            voice_provider = self._selected_transcription_provider()
            transcription_model = self._custom_model_value(self.transcription_model_combo)
            if not PROVIDERS[voice_provider].accepts_model_id(transcription_model):
                transcription_model = self._settings.transcription_model_for(voice_provider)
            transcription_updates = {PROVIDERS[voice_provider].transcription_setting: transcription_model}
            updated = type(updated).model_validate(
                {
                    **updated.model_dump(),
                    **transcription_updates,
                    "transcription_provider": self.transcription_provider_combo.currentData() or None,
                    "appearance": self.appearance_combo.currentData(),
                    "reduce_motion": self.reduce_motion_combo.currentData(),
                    "busy_message_behavior": self.busy_message_combo.currentData(),
                    "toast_monitor_mode": self.toast_monitor_combo.currentData(),
                    "planner_max_output_tokens": self.planner_token_limit.value(),
                    "planner_reasoning_effort": self._selected_reasoning_effort(),
                    "openai_reasoning_effort": self.openai_reasoning_combo.currentData(),
                    "openai_verbosity": self.openai_verbosity_combo.currentData(),
                    "openai_reasoning_summary": self.openai_summary_combo.currentData(),
                    "openai_service_tier": self.openai_tier_combo.currentData(),
                    "openai_transport": self.openai_websocket_combo.currentData(),
                    "openai_programmatic_tools": self.openai_programmatic_checkbox.isChecked(),
                    "decision_models_enabled": self.decision_models_checkbox.isChecked(),
                    "decision_model": self.decision_model_combo.currentData(),
                    "tool_filtering_enabled": self.tool_filtering_checkbox.isChecked(),
                    "launch_readiness_mode": self.launch_readiness_combo.currentData(),
                    "launch_readiness_classifier": self.launch_readiness_classifier_combo.currentData(),
                    "launch_readiness_attempts": self.launch_readiness_attempts.value(),
                    "launch_readiness_cycles": self.launch_readiness_cycles.value(),
                    "text_planner_model": "",
                    "text_planner_models": text_planner_models,
                    "text_verification_models": {
                        **updated.text_verification_models,
                        provider.value: verification_model
                        or updated.default_verification_model_for(provider),
                    },
                    "text_planner_reasoning_effort": (
                        self.text_model_combo.currentData(_MODEL_REASONING_EFFORT_ROLE)
                        or self._settings.text_planner_reasoning_effort
                    ),
                    "llm_retry_count": self.llm_retry_count.value(),
                    "llm_retry_delay_seconds": self.llm_retry_delay.value(),
                    "activation_hotkey": self.hotkey_combo.currentData(),
                    "auto_download_updates": self.auto_download_updates_checkbox.isChecked(),
                    "voice_pointer_questions": self.voice_pointer_checkbox.isChecked(),
                    "voice_wake_enabled": self.voice_wake_checkbox.isChecked(),
                    "voice_read_replies": self.voice_read_checkbox.isChecked(),
                    "sounds_enabled": self.sounds_enabled_checkbox.isChecked(),
                    "activation_sound_enabled": self.sound_checkbox.isChecked(),
                    "auto_correct_spelling": self.auto_correct_checkbox.isChecked(),
                    "foreground_activation_order": tuple(
                        self.activation_order_list.item(index).data(Qt.ItemDataRole.UserRole)
                        for index in range(self.activation_order_list.count())
                    ),
                    "pointer_animation_enabled": self.pointer_checkbox.isChecked(),
                    "approval_mode": self.approval_mode_combo.currentData(),
                    "mouse_trail_enabled": self.mouse_trail_checkbox.isChecked(),
                    "local_diagnostics_enabled": self.local_diagnostics_checkbox.isChecked(),
                    "target_highlight_enabled": self.target_highlight_checkbox.isChecked(),
                    "target_highlight_labels": self.target_highlight_labels_checkbox.isChecked(),
                    "active_cursor_style": self.active_cursor_style_combo.currentData(),
                    "cursor_companion": (
                        "off" if self.cursor_companion_combo.currentData() == "off" else "mascot"
                    ),
                    "cursor_companion_visibility": (
                        self.cursor_companion_combo.currentData()
                        if self.cursor_companion_combo.currentData() != "off"
                        else self._settings.cursor_companion_visibility
                    ),
                    "cursor_movement_seconds": self.cursor_duration.value(),
                    "cursor_easing": self.cursor_easing.currentData(),
                    "use_native_cursor": self.native_cursor_checkbox.isChecked(),
                    "automation_limits": {
                        **updated.automation_limits.model_dump(),
                        "foreground_activation_retries": (
                            self.screenshot_foreground_retries.value()
                        ),
                        "post_action_ocr_retries": self.post_action_ocr_retries.value(),
                        "post_action_ocr_settle_seconds": self.post_action_ocr_settle.value(),
                        "post_action_ocr_interval_seconds": self.post_action_ocr_interval.value(),
                    },
                    "guided_step_limit": self.guided_step_limit.value(),
                    "local_plan_execution_limit": self.local_plan_execution_limit.value(),
                    "local_plan_step_limit": self.local_plan_step_limit.value(),
                    "previous_pointer_context": self.previous_pointer_context.currentData(),
                    "include_previous_visual_state": self.include_previous_visual_state_checkbox.isChecked(),
                    "coordinate_grid_enabled": self.coordinate_grid_checkbox.isChecked(),
                    "icon_model_source": self.icon_model_combo.currentData(),
                    "icon_model_repository": self.icon_model_repository.text().strip() or DEFAULT_ICON_MODEL_REPO,
                    "screen_text_first_enabled": self.screen_map_first_checkbox.isChecked(),
                    "screen_map_text_limit": self.screen_map_text_limit.value(),
                    "focused_click_grounding_enabled": self.focused_grounding_checkbox.isChecked(),
                    "debug_mode_enabled": self.debug_checkbox.isChecked(),
                    "teaching_mode_enabled": self.teaching_mode_checkbox.isChecked(),
                    "tool_choice_explanations_enabled": self.tool_explanations_checkbox.isChecked(),
                    "show_capture_privacy_indicators": self.capture_indicator_checkbox.isChecked(),
                    **self._selected_microphone_settings(),
                }
            )
            self._service.save(updated)
        except (SettingsError, ValueError) as exc:
            self._set_save_error(
                "settings", translate("Could not save settings: {error}", error=str(exc))
            )
            return False

        self._settings = updated
        self._settings_pending = False
        self.toast_monitor_mode_saved.emit(updated.toast_monitor_mode)
        self.active_cursor_style_saved.emit(updated.active_cursor_style)
        self.cursor_companion_saved.emit(updated.cursor_companion)
        self.cursor_companion_visibility_saved.emit(updated.cursor_companion_visibility)
        self.reduce_motion_saved.emit(updated.reduce_motion)
        self.mouse_trail_saved.emit(updated.mouse_trail_enabled)
        self.local_diagnostics_saved.emit(updated.local_diagnostics_enabled)
        self.activation_hotkey_saved.emit(updated.activation_hotkey)
        self.auto_download_updates_saved.emit(updated.auto_download_updates)
        self.voice_preferences_saved.emit()
        self.approval_mode_saved.emit(updated.approval_mode)
        self._update_microphone_status()
        self._set_save_error("settings")
        return True

    def set_wake_status(self, active: bool, unavailable: bool) -> None:
        message = ""
        if unavailable:
            message = translate("Wake word needs a Windows speech recognizer and microphone.")
        elif active:
            message = translate("Listening locally for Hey Munshi.")
        self.voice_wake_status.setText(message)
        self.voice_wake_status.setVisible(bool(message))

    @Slot()
    def refresh_token_usage(self) -> None:
        """Display the sum of provider-reported usage in local diagnostics."""
        try:
            totals = self._diagnostics.usage_totals()
        except OSError:
            self.token_usage_label.set_rows([
                (translate("Usage unavailable. Check diagnostics folder access."), "")
            ])
            return
        rows = [
            (translate("Total tokens"), f'{totals["total_tokens"]:,}'),
            (translate("Input tokens"), f'{totals["input_tokens"]:,}'),
            (translate("Output tokens"), f'{totals["output_tokens"]:,}'),
            (translate("Reasoning tokens"), f'{totals["reasoning_tokens"]:,}'),
            (translate("Reported cost"), f'${totals["cost_usd"]:.6f}'),
            (translate("API calls"), f'{totals["calls"]:,}'),
        ]
        if totals["calls_without_total"]:
            rows.append((translate("Calls missing token totals"), f'{totals["calls_without_total"]:,}'))
        if totals["calls_without_cost"]:
            rows.append((translate("Calls missing cost"), f'{totals["calls_without_cost"]:,}'))
        self.token_usage_label.set_rows(rows)

    def _selected_microphone_settings(self) -> dict[str, int | str | None]:
        """Return persisted microphone identity fields for the selected combo item."""
        selected_index = self.microphone_combo.currentData()
        if selected_index is None:
            return {
                "microphone_device_index": None,
                "microphone_device_name": None,
                "microphone_host_api": None,
            }
        if isinstance(selected_index, int):
            device = self._audio_input_devices[selected_index]
            return {
                "microphone_device_index": device.index,
                "microphone_device_name": device.name,
                "microphone_host_api": device.host_api,
            }
        return {
            "microphone_device_index": self._settings.microphone_device_index,
            "microphone_device_name": self._settings.microphone_device_name,
            "microphone_host_api": self._settings.microphone_host_api,
        }

    def _test_connection(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.test_button.setEnabled(False)
        self.test_button.setText(translate("Checking..."))
        self._worker = _ConnectionCheckWorker(
            self._service,
            self._selected_provider(),
            self._selected_model_id(),
            self.api_key_input.text() or None,
        )
        self._worker.completed.connect(self._on_connection_check_completed)
        self._worker.finished.connect(self._on_connection_check_worker_finished)
        self._worker.start()

    def _selected_model_id(self) -> str:
        """Return the model ID behind a named option or the user's custom value."""
        return self._custom_model_value(self.model_combo)

    def _selected_reasoning_effort(self) -> str:
        """Return the effort attached to a preset or keep the saved custom-model effort."""
        index = self.model_combo.currentIndex()
        effort = self.model_combo.itemData(index, _MODEL_REASONING_EFFORT_ROLE)
        if effort in {"low", "medium"}:
            return effort
        return self._settings.planner_reasoning_effort

    def _on_connection_check_completed(self, result: ConnectionCheck) -> None:
        title = translate("Connection succeeded" if result.succeeded else "Connection failed")
        message = QMessageBox.information if result.succeeded else QMessageBox.warning
        message(self, title, translate(result.message))

    def _on_connection_check_worker_finished(self) -> None:
        self.test_button.setEnabled(True)
        self.test_button.setText(translate("Test connection"))
        self._worker = None

    def closeEvent(self, event: QCloseEvent) -> None:
        """Keep the window alive until a bounded provider request has stopped."""
        if not self.microphone_level_meter.stop_and_wait(1_500):
            QMessageBox.information(
                self,
                translate("Microphone test is stopping"),
                translate("Wait for the microphone test to stop, then close Munshi again."),
            )
            event.ignore()
            return
        provider_check_running = self._worker is not None and self._worker.isRunning()
        request_running = self._close_guard is not None and self._close_guard()
        if provider_check_running or request_running:
            QMessageBox.information(
                self,
                translate("Munshi is busy"),
                translate(
                    "Wait for the active request to finish, or cancel a queued text request before closing Munshi."
                ),
            )
            event.ignore()
            return
        if self._settings_pending:
            self._auto_save_timer.stop()
            if not self._save_settings():
                event.ignore()
                return
        if not self._commit_api_key() or not self._commit_decision_api_key():
            event.ignore()
            return
        self.appearance_combo.setCurrentIndex(
            self.appearance_combo.findData(self._settings.appearance)
        )
        self.toast_monitor_combo.setCurrentIndex(
            self.toast_monitor_combo.findData(self._settings.toast_monitor_mode)
        )
        event.accept()

    def _delete_key(self) -> None:
        self._delete_provider_key(self._selected_provider())

    def _delete_decision_key(self) -> None:
        self._delete_provider_key(Provider.OPENROUTER)

    def _delete_provider_key(self, provider: Provider) -> None:
        try:
            self._service.delete_api_key(provider)
        except SettingsError as exc:
            QMessageBox.critical(self, translate("Could not delete key"), translate(str(exc)))
            return
        if provider == self._selected_provider():
            self.api_key_input.clear()
        if provider == Provider.OPENROUTER:
            self.decision_api_key_input.clear()
        self._refresh_key_status()
        QMessageBox.information(
            self,
            translate("Key deleted"),
            translate("The saved {provider} key was deleted.", provider=provider.display_name),
        )
