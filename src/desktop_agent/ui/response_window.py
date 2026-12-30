"""Non-modal response and diagnostic-artifact window for a voice request."""

import ctypes
import json
import re
import sys
from collections import deque
from ctypes import wintypes
from datetime import datetime
from difflib import SequenceMatcher
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from time import monotonic

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QCursor,
    QDesktopServices,
    QGuiApplication,
    QHelpEvent,
    QIcon,
    QImage,
    QKeySequence,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPalette,
    QPixmap,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMenuBar,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionButton,
    QStyleOptionMenuItem,
    QStyleOptionViewItem,
    QStylePainter,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)
from shiboken6 import isValid
from pyside6_shadcn_widgets.components import Switch as ShadcnSwitch

from desktop_agent.application.conversation_store import HistoryStorageError
from desktop_agent.domain.text_limits import MAX_REQUEST_CHARACTERS
from desktop_agent.domain.voice_request import VoiceAnswer
from desktop_agent.infrastructure.paths import diagnostics_root_path
from desktop_agent.product_metadata import (
    DEKHO_MODEL_URL, READINESS_MODEL_URL, SOCIAL_LINKS, UI_TAG_MODEL_URL, repository_links,
)
from desktop_agent.ui.compact_dialog import (
    AppMessageBox as QMessageBox, CompactDialogContent, edit_dialog_text, present_dialog,
)
from desktop_agent.i18n import PRODUCT_NAME, available_languages, translate
from desktop_agent.ui.activity_screenshot import ActivityScreenshotStack
from desktop_agent.ui.activity_plan import PlanGraphScroll, proposed_plan_graph
from desktop_agent.ui.recorded_waveform import RecordedWaveform, waveform_peaks
from desktop_agent.ui.approval_menu import ApprovalMenu
from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, DIALOG, SPACING, TOOLTIP, TYPE, WINDOW
from desktop_agent.ui.design_tokens import POPOVER
from desktop_agent.ui.flow_layout import WrappingButtonLayout
from desktop_agent.ui.icons import lucide_icon, model_icon_name, simple_icon
from desktop_agent.ui.in_app_toast import InAppToast
from desktop_agent.ui.motion import CHEVRON_DURATION_MS, PANE_TRANSITION_MS, reduce_motion
from desktop_agent.ui.pane_transition import paint_pane_frames
from desktop_agent.ui.settings_controls import (
    SettingsButton,
    _continuous_rect,
    _paint_control_surface,
    _paint_lucide,
)
from desktop_agent.ui.sidebar_mascot import SidebarBrand
from desktop_agent.ui.sidebar_metrics import sidebar_item_height
from desktop_agent.ui.surfaces import panel_border_color, workspace_surfaces
from desktop_agent.ui.keycap import keycap_style
from desktop_agent.ui.theme import ACRYLIC_SURFACE_ALPHA, ACRYLIC_TINT_ALPHA, BRAND_BLUE, WHITE, feature_color, theme_for
from desktop_agent.ui.wordmark import application_icon, render_sidebar_wordmark, render_wordmark

_EXAMPLE_ACTIONS = (
    ("Open the Start menu", "Open the Start menu", "monitor"),
    (
        "Excel mein total ka formula kaise lagayein?",
        "Excel mein total ka formula kaise lagayein?",
        "stack",
    ),
    ("Where did my downloaded file go?", "Where did my downloaded file go?", "folder-open"),
    ("Why isn’t my sound working?", "Why isn’t my sound working?", "play-circle"),
    ("How do I change my wallpaper?", "How do I change my wallpaper?", "sliders-horizontal"),
    (
        "Where is the color palette in Paint?",
        "Where is the color palette in Paint?",
        "pencil-simple",
    ),
    ("Play Umbrella by Rihanna", "Play Umbrella by Rihanna", "play-circle"),
    ("How much RAM does my PC have?", "How much RAM does my PC have?", "stack"),
    ("How do I find my CPU count?", "How do I find my CPU count?", "stack"),
    ("Where is Scientific Calculator?", "Where is Scientific Calculator?", "monitor"),
)


class _SelectableLabel(QLabel):
    """Read-only conversation text with mouse, keyboard and context-menu copy."""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self.setCursor(Qt.CursorShape.IBeamCursor)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.SelectAll):
            self.setSelection(0, len(self.text().encode("utf-16-le")) // 2)
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        copy = menu.addAction(translate("Copy"))
        copy.setEnabled(self.hasSelectedText())
        select_all = menu.addAction(translate("Select all"))
        action = menu.exec(event.globalPos())
        if action is copy:
            QApplication.clipboard().setText(self.selectedText())
        elif action is select_all:
            self.setSelection(0, len(self.text().encode("utf-16-le")) // 2)


class _MessageBubble(_SelectableLabel):
    """Paint the message background with the same smooth corners as controls."""

    def __init__(self, text, background):
        super().__init__(text)
        self._bubble_background = QColor(background)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(_continuous_rect(QRectF(self.rect()), CORNERS.user_message), self._bubble_background)
        painter.end()
        super().paintEvent(event)


class _VoiceMessageBubble(QWidget):
    """Show a recorded waveform and its transcript without audio playback."""

    def __init__(self, text, peaks, background, foreground):
        super().__init__()
        self._background = QColor(background)
        self.setObjectName("voiceMessageBubble")
        self.setMinimumWidth(220)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(WINDOW.user_message_horizontal, WINDOW.user_message_vertical,
                                  WINDOW.user_message_horizontal, WINDOW.user_message_vertical)
        layout.setSpacing(SPACING.related)
        layout.addWidget(RecordedWaveform(peaks, foreground))
        label = _SelectableLabel(text if text else translate("Transcribing..."))
        label.setObjectName("userMessage")
        label.setWordWrap(True)
        label.setStyleSheet(f"background: transparent; color: {foreground}; padding: 0;")
        layout.addWidget(label)

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(_continuous_rect(QRectF(self.rect()), CORNERS.user_message), self._background)
        painter.end()


class _MessageActionButton(QPushButton):
    """Icon action with the same hover surface as the Activity disclosure."""

    def __init__(self, owner, icon: str, tooltip: str, callback) -> None:
        super().__init__()
        self._owner = owner
        self._icon_name = icon
        self.setObjectName("messageAction")
        self.setFixedSize(CONTROL_SIZE.action_button, CONTROL_SIZE.action_button)
        dark = getattr(owner, "_dark", True)
        self.setIcon(lucide_icon(icon, feature_color("metadata", dark)))
        self.setIconSize(QSize(16, 16))
        self.setToolTip(translate(tooltip))
        self.setAccessibleName(translate(tooltip))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet("QPushButton { background: transparent; border: none; padding: 0; }")
        self.clicked.connect(callback)

    def enterEvent(self, event) -> None:
        self.setIcon(self._owner._lucide_icon(self._icon_name, muted=False))
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.setIcon(self._owner._lucide_icon(self._icon_name, muted=True))
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse() or self.isDown():
            dark = getattr(self.window(), "_dark", True)
            painter.fillPath(
                _continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14),
                QColor(theme_for(dark).hover),
            )
        painter.end()
        super().paintEvent(event)


class _InlineDiagnosticsSwitch(ShadcnSwitch):
    def __init__(self, text: str) -> None:
        super().__init__()
        self.setText(text)
        self.setAccessibleName(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)


class _UserMessage(QWidget):
    """A message with unobtrusive actions that appear on hover or focus."""

    def __init__(self, owner, bubble, content, timestamp):
        super().__init__()
        self.setObjectName("userMessageContainer")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._bubble = bubble
        self._content = content
        self.setMaximumWidth(round(CONTROL_SIZE.user_message_max_width * owner._ui_zoom))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING.micro)
        layout.addWidget(bubble)
        actions = QWidget(self)
        actions.setFixedHeight(CONTROL_SIZE.action_button)
        actions_layout = QHBoxLayout(actions)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(SPACING.related)
        actions_layout.addStretch(1)
        self._controls = []
        if timestamp:
            try:
                local = datetime.fromisoformat(timestamp).astimezone()
                text = local.strftime("%I:%M %p").lstrip("0")
            except (TypeError, ValueError, OSError):
                text = ""
            if text:
                time_label = QLabel(text)
                time_label.setStyleSheet(
                    f"color: {feature_color('metadata', owner._dark)}; background: transparent; font-size: {TYPE.metadata}px; font-weight: {TYPE.medium};"
                )
                actions_layout.addWidget(time_label)
                self._controls.append(time_label)
        for icon, tooltip, callback in (
            ("copy", "Copy message", lambda: QApplication.clipboard().setText(content)),
            ("pencil-simple", "Edit", lambda: owner._edit_user_message(content)),
        ):
            button = _MessageActionButton(owner, icon, tooltip, callback)
            actions_layout.addWidget(button)
            self._controls.append(button)
        layout.addWidget(actions)
        self._set_actions_visible(False)
        if not content.strip():
            actions.hide()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        longest_line = max(
            (self._bubble.fontMetrics().horizontalAdvance(line) for line in self._content.splitlines()),
            default=0,
        )
        width = min(
            self.maximumWidth(),
            max(self._bubble.minimumWidth(), longest_line + 2 * WINDOW.user_message_horizontal + WINDOW.user_message_wrap_allowance),
        )
        # QLabel's styled text layout can need more width than its font metrics
        # report. Preserve the line count it has at the maximum bubble width.
        target_height = self._bubble.heightForWidth(self.maximumWidth())
        if target_height >= 0 and self._bubble.heightForWidth(width) > target_height:
            low, high = width, self.maximumWidth()
            while low < high:
                middle = (low + high) // 2
                if self._bubble.heightForWidth(middle) > target_height:
                    low = middle + 1
                else:
                    high = middle
            width = low
        return QSize(width, hint.height())

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def _set_actions_visible(self, visible):
        for control in self._controls:
            control.setVisible(visible)

    def enterEvent(self, event):
        self._set_actions_visible(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        if not self.isAncestorOf(QApplication.focusWidget()):
            self._set_actions_visible(False)
        super().leaveEvent(event)

    def focusInEvent(self, event):
        self._set_actions_visible(True)
        super().focusInEvent(event)


class _AssistantMessage(QWidget):
    """Show response details alongside its diagnostics menu."""

    def __init__(self, label, dark, timestamp=None):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING.micro)
        layout.addWidget(label)
        self.metadata_layout = QHBoxLayout()
        self.metadata_layout.setContentsMargins(0, 0, 0, 0)
        self.metadata_layout.setSpacing(SPACING.compact)
        layout.addLayout(self.metadata_layout)
        self.time_label = QLabel()
        self.time_label.setStyleSheet(
            f"color: {feature_color('metadata', dark)}; background: transparent; font-size: {TYPE.metadata}px; font-weight: {TYPE.medium};"
        )
        if timestamp:
            try:
                local = datetime.fromisoformat(timestamp).astimezone()
                self.time_label.setText(local.strftime("%I:%M %p").lstrip("0"))
            except (TypeError, ValueError, OSError):
                pass
        self.time_label.setVisible(bool(self.time_label.text()))
        self.metadata_layout.addWidget(self.time_label)
        self.usage_label = QLabel()
        self.usage_label.setObjectName("responseTokenUsage")
        self.usage_label.setStyleSheet(
            f"color: {feature_color('metadata', dark)}; background: transparent; font-size: {TYPE.metadata}px; font-weight: {TYPE.medium};"
        )
        self.usage_label.hide()
        self.metadata_layout.addWidget(self.usage_label)
        self.metadata_layout.addStretch(1)
        self._usage = ""
        self._diagnostics_widget = None

    def set_diagnostics_widget(self, widget):
        if self._diagnostics_widget is not None:
            self.metadata_layout.removeWidget(self._diagnostics_widget)
        self._diagnostics_widget = widget
        self.metadata_layout.insertWidget(0, widget)
        widget.show()

    def set_usage(self, usage):
        parts = []
        for key, source in (("input_tokens", "Input tokens: {count:,}"),
                            ("output_tokens", "Output tokens: {count:,}")):
            if key in usage:
                parts.append(translate(source, count=usage[key]))
        self._usage = " · ".join(parts)
        if usage.get("incomplete") and self._usage:
            self._usage = translate("Reported usage (partial): {usage}", usage=self._usage)
        self.usage_label.setText(self._usage)
        self.usage_label.setVisible(bool(self._usage))

    def enterEvent(self, event):
        super().enterEvent(event)

    def leaveEvent(self, event):
        super().leaveEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)


class _ActivationHint(QWidget):
    """Show the active voice gesture with a separately styled keycap."""

    def __init__(self):
        super().__init__()
        self.setObjectName("emptyActivationHint")
        self.setMaximumWidth(820)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(WINDOW.activation_hint_gap)
        self.before = QLabel()
        self.before.setObjectName("emptyActivationText")
        self.before.setWordWrap(False)
        self.before.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.key = QLabel()
        self.key.setObjectName("emptyActivationKey")
        self.key.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.after = QLabel()
        self.after.setObjectName("emptyActivationText")
        self.after.setWordWrap(True)
        self.after.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        layout.addWidget(self.before)
        layout.addWidget(self.key)
        layout.addWidget(self.after)

    def sizeHint(self) -> QSize:
        labels = [label for label in (self.before, self.key, self.after) if not label.isHidden()]
        width = sum(
            label.sizeHint().width() if label is self.key else label.fontMetrics().horizontalAdvance(label.text())
            for label in labels
        ) + max(0, len(labels) - 1) * WINDOW.activation_hint_gap
        height = max((label.sizeHint().height() for label in labels), default=self.fontMetrics().height())
        return QSize(min(self.maximumWidth(), width + SPACING.compact), height)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return max(self.sizeHint().height(), self.layout().totalHeightForWidth(width))

    def set_gesture(self, gesture: str, microphone_available: bool) -> None:
        marker = "__MUNSHI_ACTIVATION_KEY__"
        source = {
            "double-left-ctrl": "Double-tap {key} to talk to Munshi from anywhere.",
            "hold-left-ctrl": "Hold {key} to talk to Munshi from anywhere.",
        }.get(gesture)
        if microphone_available and source:
            text = translate(source, key=marker)
            before, _, after = text.partition(marker)
            self.before.setText(before.rstrip())
            self.before.setVisible(bool(before.strip()))
            self.key.setText(translate("Left Ctrl"))
            self.key.show()
            self.after.setText(after.lstrip())
            self.after.setVisible(bool(after.strip()))
            self.setAccessibleName(text.replace(marker, translate("Left Ctrl")))
        else:
            source = (
                "Voice shortcut unavailable. Check Settings."
                if microphone_available else "Voice input is unavailable on this device."
            )
            text = translate(source)
            self.before.setText(text)
            self.before.show()
            self.key.hide()
            self.after.hide()
            self.setAccessibleName(text)
        self.layout().invalidate()
        self.updateGeometry()


class _ActivityResponseSurface(QWidget):
    def __init__(self, dark):
        super().__init__()
        self._background = QColor(feature_color("approval_card", dark))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(_continuous_rect(QRectF(self.rect()), 14), self._background)
        painter.end()
        super().paintEvent(event)


class _TitleMenu(QMenu):
    """Draw shortcut hints separately while retaining native QAction behavior."""

    def sizeHint(self):
        size = super().sizeHint()
        separators = max(
            (max(0, action.shortcut().toString(QKeySequence.SequenceFormat.NativeText).count("+")
                 - int(action.shortcut().toString(QKeySequence.SequenceFormat.NativeText).endswith("+")))
             for action in self.actions()), default=0,
        )
        size.setWidth(size.width() + separators * 2 * WINDOW.shortcut_separator_gap)
        return size

    def paintEvent(self, event):
        painter = QStylePainter(self)
        painter.setClipRegion(event.region())
        panel = QStyleOptionMenuItem()
        panel.initFrom(self)
        panel.rect = self.rect()
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_PanelMenu, panel)
        owner = self.parentWidget()
        while owner is not None and not hasattr(owner, "_dark"):
            owner = owner.parentWidget()
        dark = getattr(owner, "_dark", True)
        for action in self.actions():
            if not action.isVisible():
                continue
            option = QStyleOptionMenuItem()
            self.initStyleOption(option, action)
            option.rect = self.actionGeometry(action)
            if action.isSeparator():
                painter.drawControl(QStyle.ControlElement.CE_MenuItem, option)
                continue
            option.text = ""
            if action.isCheckable():
                # Draw our own icon instead of Qt's crowded native checkmark.
                option.checkType = QStyleOptionMenuItem.CheckType.NotCheckable
                option.checked = False
            painter.drawControl(QStyle.ControlElement.CE_MenuItem, option)
            text_rect = option.rect.adjusted(12, 0, -38 if action.isCheckable() else -12, 0)
            text_color = QColor(theme_for(dark).text)
            hint_color = QColor(feature_color("shortcut", dark))
            if not action.isEnabled():
                text_color = hint_color
                hint_color.setAlpha(150)
            painter.save()
            if action.isCheckable() and action.isChecked():
                icon_size = 16
                icon_rect = QRectF(
                    option.rect.right() - 12 - icon_size,
                    option.rect.center().y() - icon_size / 2,
                    icon_size,
                    icon_size,
                )
                _paint_lucide(painter, "check", text_color, icon_rect)
            painter.setPen(text_color)
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                action.text().replace("&", ""),
            )
            if not action.shortcut().isEmpty():
                font = painter.font()
                if font.pixelSize() > 0:
                    font.setPixelSize(max(9, round(font.pixelSize() * 0.82)))
                else:
                    font.setPointSizeF(max(7.0, font.pointSizeF() * 0.82))
                painter.setFont(font)
                hint = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
                segments = []
                start = 0
                for index, char in enumerate(hint):
                    if char == "+" and index < len(hint) - 1:
                        if index > start:
                            segments.append((hint[start:index], False))
                        segments.append(("+", True))
                        start = index + 1
                if start < len(hint):
                    segments.append((hint[start:], False))
                metrics = painter.fontMetrics()
                gap = WINDOW.shortcut_separator_gap
                total = sum(metrics.horizontalAdvance(part) + (2 * gap if separator else 0)
                            for part, separator in segments)
                x = text_rect.right() - total + 1
                separator_color = QColor(feature_color("shortcut_separator", dark))
                if not action.isEnabled():
                    separator_color.setAlpha(150)
                for part, separator in segments:
                    if separator:
                        x += gap
                    width = metrics.horizontalAdvance(part)
                    painter.setPen(separator_color if separator else hint_color)
                    painter.drawText(QRectF(x, text_rect.top(), width, text_rect.height()),
                                     Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, part)
                    x += width + (gap if separator else 0)
            painter.restore()
        painter.end()


class _ComposerInput(QPlainTextEdit):
    submitted = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.document().setDocumentMargin(0)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._transcribing = False
        self._dictation_range: tuple[int, int] | None = None
        self._last_transcript = ""
        self._edited_transcript = ""
        self._dictation_edited = False
        self._updating_dictation = False
        self.document().contentsChange.connect(self._track_dictation_edit)

    def set_transcribing(self, transcribing: bool) -> None:
        self._transcribing = transcribing
        self._refresh_placeholder(focused=self.hasFocus())

    def _refresh_placeholder(self, *, focused: bool) -> None:
        if self._transcribing:
            # The native placeholder shares the caret's text origin.
            text = "" if focused else translate("Transcribing…")
        else:
            text = translate("Ask Munshi to help with a task...")
        self.setPlaceholderText(text)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._refresh_placeholder(focused=True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._refresh_placeholder(focused=False)

    def begin_dictation(self) -> None:
        end = self.document().characterCount() - 1
        self._dictation_range = (end, end)
        self._last_transcript = ""
        self._edited_transcript = ""
        self._dictation_edited = False

    def _track_dictation_edit(self, position: int, removed: int, added: int) -> None:
        if self._dictation_range is None or self._updating_dictation:
            return
        start, end = self._dictation_range
        if position + removed <= start:
            delta = added - removed
            self._dictation_range = (start + delta, end + delta)
        elif position < end:
            self._dictation_edited = True
            if position >= start and position + removed <= end:
                self._dictation_range = (start, end + added - removed)
            else:
                # An edit straddled the draft and the dictation. Keep it intact
                # and append subsequent speech in a new range.
                self._edited_transcript = self._last_transcript
                end = self.document().characterCount() - 1
                self._dictation_range = (end, end)

    def update_dictation(self, text: str) -> None:
        if self._dictation_range is None or text == self._last_transcript:
            return
        previous = self._last_transcript
        self._last_transcript = text
        if self._edited_transcript:
            original = self._edited_transcript.split()
            words = text.split()
            # Only append speech beyond the edited words. Provider corrections
            # to the earlier text must not overwrite what the user typed.
            operation, _, _, start, end = SequenceMatcher(
                None, original, words, autojunk=False,
            ).get_opcodes()[-1]
            text = " ".join(words[start:end]) if operation == "insert" else ""
        elif self._dictation_edited:
            start, end = self._dictation_range
            cursor = QTextCursor(self.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            current = cursor.selectedText().replace("\u2029", "\n")
            text = self._merge_dictation_revision(previous, current, text)
        self._replace_dictation(text)

    @staticmethod
    def _merge_dictation_revision(previous: str, current: str, revised: str) -> str:
        def tokens(text):
            return re.findall(r"\w+|[^\w\s]+|\s+", text)

        base = tokens(previous.lstrip())

        def changes(text):
            updated = tokens(text.lstrip())
            return [
                (start, end, updated[new_start:new_end])
                for kind, start, end, new_start, new_end in
                SequenceMatcher(None, base, updated, autojunk=False).get_opcodes()
                if kind != "equal"
            ]

        manual = changes(current)
        accepted = [
            (start, end, replacement)
            for start, end, replacement in changes(revised)
            if not any(
                (start < manual_end and manual_start < end)
                or (start == manual_start and (start == end or manual_start == manual_end))
                for manual_start, manual_end, _ in manual
            )
        ]
        for start, end, replacement in sorted(manual + accepted, key=lambda change: change[:2], reverse=True):
            base[start:end] = replacement
        return "".join(base)

    def end_dictation(self, *, keep: bool) -> None:
        if not keep and not self._dictation_edited:
            self._replace_dictation("")
        self._dictation_range = None

    def _replace_dictation(self, text: str) -> None:
        if self._dictation_range is None:
            return
        start, end = self._dictation_range
        cursor = QTextCursor(self.document())
        cursor.setPosition(start)
        if text and start:
            cursor.movePosition(QTextCursor.MoveOperation.PreviousCharacter, QTextCursor.MoveMode.KeepAnchor)
            if not cursor.selectedText().isspace():
                text = " " + text
            cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        current = cursor.selectedText().replace("\u2029", "\n")
        if current == text:
            return

        # Edit only the changed span. In Qt, cursor offsets count UTF-16 units.
        prefix = 0
        for old_char, new_char in zip(current, text):
            if old_char != new_char:
                break
            prefix += 1
        suffix = 0
        for old_char, new_char in zip(reversed(current[prefix:]), reversed(text[prefix:])):
            if old_char != new_char:
                break
            suffix += 1
        change_start = start + len(current[:prefix].encode("utf-16-le")) // 2
        change_end = end - len(current[len(current) - suffix:].encode("utf-16-le")) // 2
        replacement = text[prefix:len(text) - suffix]

        user_cursor = self.textCursor()
        position, anchor = user_cursor.position(), user_cursor.anchor()
        cursor.setPosition(change_start)
        cursor.setPosition(change_end, QTextCursor.MoveMode.KeepAnchor)
        self._updating_dictation = True
        try:
            if replacement:
                cursor.insertText(replacement)
            else:
                cursor.removeSelectedText()
            new_end = cursor.position()
            delta = new_end - change_end
            self._dictation_range = (start, end + delta)

            def remap(offset: int) -> int:
                if offset < change_start:
                    return offset
                if offset >= change_end:
                    return offset + delta
                return new_end

            # Restore a real caret, not a tracked Qt cursor whose anchor can
            # move independently during insertion.
            selection_overlaps = min(position, anchor) < change_end and max(position, anchor) > change_start
            caret = QTextCursor(self.document())
            caret.setPosition(remap(position) if selection_overlaps else remap(anchor))
            caret.setPosition(remap(position), QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(caret)
        finally:
            self._updating_dictation = False

    def configure_text_viewport(self) -> None:
        self.setViewportMargins(8, 4, 8, 2)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.configure_text_viewport()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class _VoiceWaveform(QWidget):
    """Show recent microphone levels without retaining or recording audio."""

    def __init__(self) -> None:
        super().__init__()
        self._levels = deque([0.0] * 120, maxlen=120)
        self._dark = True
        self.setMinimumWidth(80)
        self.setFixedHeight(CONTROL_SIZE.composer_waveform_height)
        self.setAccessibleName(translate("Microphone input waveform"))

    def set_level(self, level: float) -> None:
        self._levels.append(max(0.0, min(1.0, level)))
        self.update()

    def reset(self) -> None:
        self._levels.clear()
        self._levels.extend([0.0] * 120)
        self.update()

    def paintEvent(self, event) -> None:
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(feature_color("waveform", self._dark)))
        count = min(len(self._levels), max(1, self.width() // 5))
        samples = list(self._levels)[-count:]
        step = self.width() / count
        for index, level in enumerate(samples):
            height = 3 + level**0.5 * (self.height() - 6)
            painter.drawRoundedRect(
                QRectF(index * step, (self.height() - height) / 2, 2.5, height), 1.25, 1.25
            )


class _ComposerSurface(QWidget):
    """Focus the editor when its surrounding surface is clicked."""

    def __init__(self) -> None:
        super().__init__()
        self.editor: _ComposerInput | None = None

    def paintEvent(self, event) -> None:
        del event
        dark = getattr(self.window(), "_dark", True)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = theme_for(dark)
        painter.setBrush(QColor(theme.composer))
        painter.setPen(QColor(theme.composer_border))
        painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 28))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.editor is not None:
            self.editor.setFocus(Qt.FocusReason.MouseFocusReason)
            self.editor.moveCursor(QTextCursor.MoveOperation.End)
            event.accept()
            return
        super().mousePressEvent(event)


class _QueueSurface(QWidget):
    def paintEvent(self, event) -> None:
        del event
        dark = getattr(self.window(), "_dark", True)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(feature_color("queue_surface", dark)))
        painter.setPen(QColor(theme_for(dark).composer_border))
        painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 18))


class _ExampleActions(QWidget):
    """Reserve enough height for every row when the window is resized."""

    def sizeHint(self) -> QSize:
        width = 820
        return QSize(width, self.layout().heightForWidth(width) if self.layout() else 0)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.layout() is not None:
            self.setMinimumHeight(self.layout().heightForWidth(event.size().width()))


class _ExampleButton(SettingsButton):
    """Draw a compact suggestion with deliberate icon-to-label spacing."""

    def sizeHint(self) -> QSize:
        width = self.fontMetrics().horizontalAdvance(self.text()) + self.iconSize().width() + 34
        return QSize(width, max(34, self.fontMetrics().height() + 14))

    def paintEvent(self, event) -> None:
        del event
        painter = QStylePainter(self)
        _paint_control_surface(painter, self, pressed=self.isDown())
        size = self.iconSize()
        self.icon().paint(
            painter, 12, (self.height() - size.height()) // 2, size.width(), size.height()
        )
        light = bool(self.window().property("lightAppearance"))
        painter.setPen(QColor(theme_for(not light).text))
        rect = self.rect().adjusted(12 + size.width() + 10, 0, -12, 0)
        painter.drawText(
            rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text()
        )


class _SidebarButton(QPushButton):
    """Paint a continuous-corner hover surface while retaining Qt button behavior."""

    def paintEvent(self, event) -> None:
        del event
        painter = QStylePainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.underMouse() or self.isDown():
            dark = getattr(self.window(), "_dark", True)
            radius = 7 if self.objectName() == "sidebarToggle" else 14
            painter.fillPath(
                _continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius),
                QColor(theme_for(dark).hover),
            )
        option = QStyleOptionButton()
        self.initStyleOption(option)
        if self.objectName() == "conversationNavButton":
            option.rect.adjust(12, 0, -12, 0)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, option)


def _activity_row_height(widget: QWidget) -> int:
    return max(
        WINDOW.activity_row_min_height,
        max(widget.fontMetrics().height(), widget.fontMetrics().lineSpacing())
        + 2 * SPACING.activity_text_vertical,
    )


class _ActivityLabel(_SelectableLabel):
    """Match disclosure rows while allowing longer activity text to wrap."""

    def __init__(self, text=""):
        super().__init__(text)
        self.setContentsMargins(0, SPACING.activity_text_vertical, 0, SPACING.activity_text_vertical)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        size.setHeight(max(size.height(), _activity_row_height(self)))
        return size

    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        size.setHeight(max(size.height(), _activity_row_height(self)))
        return size


def _format_activity_output(value, depth=0) -> str:
    indent = "  " * depth
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            label = str(key).replace("_", " ")
            if isinstance(item, (dict, list)):
                lines.append(f"{indent}{label}")
                lines.append(_format_activity_output(item, depth + 1))
            else:
                text = f"{item:.1%}" if isinstance(item, float) and 0 <= item <= 1 else str(item)
                lines.append(f"{indent}{label}: {text}")
        return "\n".join(lines)
    if isinstance(value, list):
        return "\n".join(_format_activity_output(item, depth) for item in value)
    return indent + str(value)


class _ActivityModelDetail(QPlainTextEdit):
    """Fit short model replies and scroll within the height limit for longer ones."""

    def __init__(self, text: str):
        super().__init__()
        self.setReadOnly(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("QPlainTextEdit { background: transparent; border: none; padding: 0; }")
        self.document().setDocumentMargin(0)
        self.setPlainText(text)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(self.fontMetrics().lineSpacing())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        max_height = WINDOW.activity_detail_max_height
        height = 0.0
        block = self.document().firstBlock()
        while block.isValid() and height < max_height:
            height += self.blockBoundingRect(block).height()
            block = block.next()
        target = min(max_height, max(self.fontMetrics().lineSpacing(), round(height + 0.5)))
        if target != self.height():
            self.setFixedHeight(target)


class _ActivityToggle(QPushButton):
    """A compact activity label with a separately positioned animated chevron."""

    def __init__(self, text: str, expanded: bool, *, leading_icon: str | None = None):
        super().__init__(text)
        self._leading_icon = leading_icon
        self.setObjectName("activityDisclosure")
        self.setCheckable(True)
        self.setChecked(expanded)
        self.setAccessibleName(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._chevron_angle = 90.0 if expanded else 0.0
        self._chevron_animation = QVariantAnimation(self)
        self._chevron_animation.setDuration(CHEVRON_DURATION_MS)
        self._chevron_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._chevron_animation.valueChanged.connect(self._set_chevron_angle)
        self.toggled.connect(self._animate_chevron)

    def sizeHint(self) -> QSize:
        conversation = self.objectName() == "conversationSection"
        icon_size = WINDOW.conversation_chevron_size if conversation else 16
        gap = WINDOW.conversation_chevron_gap if conversation else WINDOW.activity_chevron_gap
        inset = 8 if conversation else WINDOW.message_text_horizontal
        leading_width = icon_size + SPACING.icon_gap if self._leading_icon else 0
        return QSize(
            inset + leading_width + self.fontMetrics().horizontalAdvance(self.text())
            + gap + icon_size + inset,
            max(28, self.fontMetrics().height() + 8) if conversation else _activity_row_height(self),
        )

    def _set_chevron_angle(self, angle):
        self._chevron_angle = float(angle)
        self.update()

    def _animate_chevron(self, expanded):
        self._chevron_animation.stop()
        if reduce_motion():
            self._set_chevron_angle(90.0 if expanded else 0.0)
            return
        self._chevron_animation.setStartValue(self._chevron_angle)
        self._chevron_animation.setEndValue(90.0 if expanded else 0.0)
        self._chevron_animation.start()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = getattr(self.window(), "_dark", True)
        active = self.underMouse() or self.isDown()
        theme = theme_for(dark)
        color = QColor(theme.text if active else theme.diagnostics)
        painter.setPen(color)
        text_width = self.fontMetrics().horizontalAdvance(self.text())
        conversation = self.objectName() == "conversationSection"
        inset = 8 if conversation else WINDOW.message_text_horizontal
        icon_size = WINDOW.conversation_chevron_size if conversation else 16
        if self._leading_icon:
            _paint_lucide(
                painter, self._leading_icon, color,
                QRectF(inset, (self.height() - icon_size) / 2, icon_size, icon_size),
            )
            inset += icon_size + SPACING.icon_gap
        painter.drawText(
            QRectF(inset, 0, text_width, self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )
        gap = WINDOW.conversation_chevron_gap if conversation else WINDOW.activity_chevron_gap
        painter.translate(inset + text_width + gap + icon_size / 2, self.height() / 2)
        painter.rotate(self._chevron_angle)
        icon = "caret-right-bold" if conversation else "caret-right"
        _paint_lucide(painter, icon, color, QRectF(-icon_size / 2, -icon_size / 2, icon_size, icon_size))
        painter.end()


class _TertiaryButton(QPushButton):
    """Keep the icon in sync with the tertiary text hover state."""

    def set_tertiary_icons(self, muted, bright):
        self._muted_icon = muted
        self._bright_icon = bright
        self.setIcon(bright if self.underMouse() else muted)

    def enterEvent(self, event):
        super().enterEvent(event)
        if hasattr(self, "_bright_icon"):
            self.setIcon(self._bright_icon)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if hasattr(self, "_muted_icon"):
            self.setIcon(self._muted_icon)


class _WindowResizeGrip(QWidget):
    """Resize a frameless window even when its edge is covered by child widgets."""

    def __init__(self, window, edges, cursor):
        super().__init__(window)
        self._edges = edges
        self._origin = None
        self._initial_geometry = None
        self.setCursor(cursor)
        self.setObjectName("windowResizeGrip")

    def _start_native_resize(self):
        handle = self.window().windowHandle()
        return bool(handle and handle.startSystemResize(self._edges))

    def mousePressEvent(self, event):
        window = self.window()
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not window.isMaximized()
            and not window.isFullScreen()
        ):
            self._origin = event.globalPosition().toPoint()
            self._initial_geometry = window.geometry()
            if self._start_native_resize():
                self._origin = None
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._origin is None:
            return super().mouseMoveEvent(event)
        delta = event.globalPosition().toPoint() - self._origin
        geometry = QRect(self._initial_geometry)
        minimum = self.window().minimumSize()
        if self._edges & Qt.Edge.LeftEdge:
            geometry.setLeft(
                min(geometry.right() - minimum.width() + 1, geometry.left() + delta.x())
            )
        if self._edges & Qt.Edge.RightEdge:
            geometry.setRight(
                max(geometry.left() + minimum.width() - 1, geometry.right() + delta.x())
            )
        if self._edges & Qt.Edge.TopEdge:
            geometry.setTop(
                min(geometry.bottom() - minimum.height() + 1, geometry.top() + delta.y())
            )
        if self._edges & Qt.Edge.BottomEdge:
            geometry.setBottom(
                max(geometry.top() + minimum.height() - 1, geometry.bottom() + delta.y())
            )
        self.window().setGeometry(geometry)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = None
        super().mouseReleaseEvent(event)


class _SidebarResizeHandle(QWidget):
    """Resize the conversation sidebar from its right edge."""

    def __init__(self, sidebar):
        super().__init__(sidebar)
        self.setObjectName("conversationSidebarResizeHandle")
        self.setAccessibleName(translate("Resize conversation sidebar"))
        self.setCursor(Qt.CursorShape.SplitHCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._drag_origin = None
        self._initial_width = 0

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition().x()
            self._initial_width = self.parentWidget().width()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_origin is not None:
            self.parentWidget().set_sidebar_width(
                self._initial_width + round(event.globalPosition().x() - self._drag_origin)
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_origin is not None:
            self._drag_origin = None
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            delta = -10 if event.key() == Qt.Key.Key_Left else 10
            self.parentWidget().set_sidebar_width(self.parentWidget().width() + delta)
            event.accept()
            return
        super().keyPressEvent(event)


class _ResizableConversationSidebar(QWidget):
    MIN_WIDTH = 190
    MAX_WIDTH = 460

    def __init__(self):
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedWidth(CONTROL_SIZE.sidebar_default_width)
        self.resize_handle = _SidebarResizeHandle(self)

    def set_sidebar_width(self, width):
        available = max(self.MIN_WIDTH, self.parentWidget().width() - 340)
        self.setFixedWidth(max(self.MIN_WIDTH, min(int(width), self.MAX_WIDTH, available)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resize_handle.setGeometry(max(0, self.width() - 8), 0, 8, self.height())
        self.resize_handle.raise_()



class _ConversationList(QListWidget):
    """Fade overflowing conversations into the sidebar above Settings."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fade = QGraphicsOpacityEffect(self.viewport())
        self._fade.setOpacity(1.0)
        self.viewport().setGraphicsEffect(self._fade)
        self.verticalScrollBar().valueChanged.connect(self._update_fade)
        self.verticalScrollBar().rangeChanged.connect(self._update_fade)
        self._update_fade()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_fade()

    def _update_fade(self, *_args):
        bar = self.verticalScrollBar()
        enabled = bar.maximum() > 0 and bar.value() < bar.maximum()
        self._fade.setEnabled(enabled)
        if not enabled:
            return
        height = max(1, self.viewport().height())
        gradient = QLinearGradient(0, 0, 0, height)
        gradient.setColorAt(0, QColor(0, 0, 0, 255))
        gradient.setColorAt(max(0.0, 1.0 - 32.0 / height), QColor(0, 0, 0, 255))
        gradient.setColorAt(1, QColor(0, 0, 0, 0))
        self._fade.setOpacityMask(QBrush(gradient))


class _ConversationItemDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        window = self.parent().window()
        reference = getattr(window, "settings_button", None)
        height = reference.sizeHint().height() if reference is not None else sidebar_item_height(
            option.fontMetrics, getattr(window, "_ui_zoom", 1.0)
        )
        size.setHeight(height)
        return size

    def paint(self, painter, option, index) -> None:
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        inset_left = SPACING.sidebar_horizontal + WINDOW.conversation_indent
        inset_right = SPACING.sidebar_horizontal
        item_rect = option.rect.adjusted(inset_left, 0, -inset_right, 0)
        if selected or hovered:
            dark = getattr(self.parent().window(), "_dark", True)
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(
                _continuous_rect(QRectF(item_rect).adjusted(0.5, 0.5, -0.5, -0.5), 14),
                QColor(theme_for(dark).hover),
            )
            painter.restore()
        clean = QStyleOptionViewItem(option)
        clean.rect = item_rect
        dark = getattr(self.parent().window(), "_dark", True)
        theme = theme_for(dark)
        color = theme.sidebar_selected if selected else theme.sidebar_text
        clean.palette.setColor(QPalette.ColorRole.Text, QColor(color))
        clean.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver)
        super().paint(painter, clean, index)


class _DiagnosticsMenu(QMenu):
    """A compact popup painted with the shared squircle shape."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = getattr(self.parentWidget(), "_dark", True)
        painter.setBrush(QColor(theme_for(dark).field))
        painter.setPen(QColor(feature_color("approval_menu_border", dark)))
        painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), POPOVER.radius))
        painter.end()


class _MicrophoneListSurface(QWidget):
    """Paint a rounded background behind the scrollable microphone options."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        dark = getattr(self.window().parentWidget(), "_dark", True)
        painter.fillPath(_continuous_rect(QRectF(self.rect()), CORNERS.squircle), QColor(theme_for(dark).panel))
        painter.end()


class _TooltipController(QObject):
    """Display compact tooltips with an optional keyboard shortcut."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self._owner = parent
        self._target = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._show_tooltip)
        application = QApplication.instance()
        if application is not None:
            application.installEventFilter(self)
        self.popup = QWidget(
            None,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.popup.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.popup.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        popup_layout = QHBoxLayout(self.popup)
        popup_layout.setContentsMargins(0, 0, 0, 0)
        panel = QWidget()
        panel.setObjectName("tooltipPanel")
        popup_layout.addWidget(panel)
        content = QVBoxLayout(panel)
        content.setContentsMargins(WINDOW.tooltip_left, WINDOW.tooltip_vertical, WINDOW.tooltip_right, WINDOW.tooltip_vertical)
        content.setSpacing(SPACING.related)
        self.summary = QWidget()
        row = QHBoxLayout(self.summary)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(WINDOW.tooltip_gap)
        content.addWidget(self.summary)
        self.voice_shortcuts = QWidget()
        shortcuts = QGridLayout(self.voice_shortcuts)
        shortcuts.setContentsMargins(0, 0, 0, 0)
        shortcuts.setHorizontalSpacing(WINDOW.tooltip_gap)
        shortcuts.setVerticalSpacing(SPACING.related)
        self.voice_shortcut_rows = []
        for index in range(3):
            action = QLabel(objectName="tooltipText")
            hint = QWidget()
            hint_layout = QHBoxLayout(hint)
            hint_layout.setContentsMargins(0, 0, 0, 0)
            hint_layout.setSpacing(WINDOW.tooltip_gap)
            before = QLabel(objectName="tooltipText")
            key = QLabel(objectName="tooltipShortcut")
            after = QLabel(objectName="tooltipText")
            for part in (before, key, after):
                hint_layout.addWidget(part)
            hint_layout.addStretch()
            shortcuts.addWidget(action, index, 0)
            shortcuts.addWidget(hint, index, 1)
            self.voice_shortcut_rows.append((action, before, key, after))
        content.addWidget(self.voice_shortcuts)
        self.label = QLabel()
        self.label.setObjectName("tooltipText")
        self.shortcut = QLabel()
        self.shortcut.setObjectName("tooltipShortcut")
        row.addWidget(self.label)
        row.addWidget(self.shortcut)

    def register(self, widget: QWidget, label: str, shortcut: str = "") -> None:
        widget.setProperty("munshiTooltip", label)
        widget.setProperty("munshiTooltipShortcut", shortcut)
        widget.setAccessibleDescription(f"{label}. {shortcut}" if shortcut else label)
        widget.setToolTip("")
        widget.installEventFilter(self)

    def update_tooltip(self, widget: QWidget, label: str, shortcut: str = "") -> None:
        widget.setProperty("munshiTooltip", label)
        widget.setProperty("munshiTooltipShortcut", shortcut)
        widget.setAccessibleDescription(f"{label}. {shortcut}" if shortcut else label)
        if self._target is widget and self.popup.isVisible():
            self._show_tooltip()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Enter:
            if isinstance(watched, QWidget) and self._tooltip_text(watched):
                self._target = watched
                self._timer.start()
            return False
        elif event.type() == QEvent.Type.ToolTip:
            if isinstance(watched, QWidget) and self._tooltip_text(watched, event):
                self._target = watched
                self._timer.stop()
                self._show_tooltip()
                return True
            return False
        elif event.type() in (QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.Destroy):
            if self._target is watched:
                self._target = None
                self._timer.stop()
                if isValid(self.popup):
                    self.popup.hide()
        return False

    @staticmethod
    def _tooltip_text(widget, event=None) -> str:
        text = str(widget.property("munshiTooltip") or widget.toolTip() or "")
        if text:
            return text
        if isinstance(event, QHelpEvent) and hasattr(widget, "indexAt"):
            index = widget.indexAt(event.pos())
            if index.isValid():
                return str(index.data(Qt.ItemDataRole.ToolTipRole) or "")
        if isinstance(event, QHelpEvent) and isinstance(widget, QMenu):
            action = widget.actionAt(event.pos())
            if action is not None:
                return str(action.toolTip() or "")
        return ""

    def _show_tooltip(self) -> None:
        target = self._target
        if target is None or not isValid(target) or not target.isVisible():
            return
        self.label.setText(self._tooltip_text(target))
        shortcut = str(target.property("munshiTooltipShortcut") or "")
        show_voice_shortcuts = target is self._owner.microphone_button and self._owner._microphone_available and (
            self._owner._recording or not (self._owner._task_active or self._owner._stopping)
        ) and not self._owner._finishing_recording
        self.summary.setVisible(not show_voice_shortcuts)
        self.voice_shortcuts.setVisible(show_voice_shortcuts)
        if show_voice_shortcuts:
            marker = "__MUNSHI_KEY__"
            descriptions = self._owner._microphone_shortcut_rows(marker)
            for widgets, (action, hint, key) in zip(self.voice_shortcut_rows, descriptions, strict=True):
                action_label, before_label, key_label, after_label = widgets
                before, _, after = hint.partition(marker)
                action_label.setText(action)
                for label, text in ((before_label, before.strip()), (key_label, key), (after_label, after.strip())):
                    label.setText(text)
                    label.setVisible(bool(text))
        self.shortcut.setText(shortcut)
        self.shortcut.setVisible(bool(shortcut))
        target_window = target.window()
        dark = getattr(
            target_window,
            "_dark",
            not bool(target_window.property("lightAppearance")),
        )
        background, border, text = (
            feature_color(name, dark)
            for name in ("tooltip_background", "tooltip_border", "tooltip_text")
        )
        self.popup.setStyleSheet(f"""
            QWidget#tooltipPanel {{ background: {background}; border: 1px solid {border};
                border-radius: {CORNERS.squircle}px; }}
            QLabel#tooltipText {{ background: transparent; color: {text}; border: none;
                font-size: {TYPE.body}px; }}
            {keycap_style("QLabel#tooltipShortcut", dark=dark)}
        """)
        self.popup.adjustSize()
        anchor = target.mapToGlobal(QPoint(target.width() // 2, 0))
        screen = QGuiApplication.screenAt(anchor) or target.screen()
        bounds = screen.availableGeometry()
        x = max(
            bounds.left(),
            min(anchor.x() - self.popup.width() // 2, bounds.right() - self.popup.width() + 1),
        )
        y = anchor.y() - self.popup.height() - 7
        if y < bounds.top():
            y = anchor.y() + target.height() + 7
        self.popup.move(x, y)
        self.popup.show()
        self.popup.raise_()


class _ComposerStack(QWidget):
    """Place queued messages behind the top edge of the composer."""

    _OVERLAP = 16
    _INSET = 16
    _MAX_WIDTH = 590

    def __init__(self, queue: QWidget, composer: QWidget) -> None:
        super().__init__()
        self.queue = queue
        self.composer = composer
        self.queue.setParent(self)
        self.composer.setParent(self)
        self._queue_height = 0
        self._count = 0
        self._scale = 1.0
        self._recording = False
        self._normal_composer_height = 0
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.update_stack(0)

    def sizeHint(self) -> QSize:
        return QSize(self._MAX_WIDTH, self.height())

    def update_stack(self, count: int) -> None:
        self._count = count
        self._queue_height = (
            min(round(180 * self._scale), round((count * 38 + 18) * self._scale)) if count else 0
        )
        self.queue.setVisible(count > 0)
        self._place_children()

    def set_scale(self, scale: float) -> None:
        self._scale = scale
        if self._recording:
            layout = self.composer.layout()
            margins = layout.contentsMargins()
            self._normal_composer_height = (
                margins.top() + margins.bottom() + layout.spacing()
                + round((CONTROL_SIZE.composer_input_height + CONTROL_SIZE.composer_button) * scale)
            )
        self.update_stack(self._count)

    def set_recording(self, recording: bool) -> None:
        if recording and not self._recording:
            self._normal_composer_height = self.composer.sizeHint().height()
        self._recording = recording

    def _place_children(self) -> None:
        composer_height = self.composer.sizeHint().height()
        if not self._recording:
            self._normal_composer_height = composer_height
        reserved_height = max(composer_height, self._normal_composer_height) if self._recording else composer_height
        bottom_offset = reserved_height - composer_height
        offset = max(0, self._queue_height - round(self._OVERLAP * self._scale))
        inset = round(self._INSET * self._scale)
        self.setFixedHeight(offset + reserved_height)
        self.queue.setGeometry(inset, bottom_offset, max(0, self.width() - 2 * inset), self._queue_height)
        self.composer.setGeometry(0, offset + bottom_offset, self.width(), composer_height)
        self.composer.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_children()


class _ElidedLabel(QLabel):
    def __init__(self, text: str) -> None:
        super().__init__()
        self._full_text = text
        self.setToolTip(text)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.setText(
            self.fontMetrics().elidedText(
                self._full_text, Qt.TextElideMode.ElideRight, self.width()
            )
        )


class _PaneTransition(QWidget):
    """Animate snapshots while the real pages remain in their layouts."""

    def __init__(self, parent, main: QPixmap, settings: QPixmap, *, opening: bool, color: str):
        super().__init__(parent)
        self.main = main
        self.settings = settings
        self.opening = opening
        self.progress = 0.0
        self.background = QColor(color)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_progress(self, value: float) -> None:
        self.progress = value
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        radius = 0 if self.window().isMaximized() or self.window().isFullScreen() else 9
        background = QPainterPath()
        background.addRoundedRect(
            QRectF(0, -radius, self.width(), self.height() + radius), radius, radius
        )
        painter.fillPath(background, self.background)
        target = QRectF(self.rect())
        paint_pane_frames(painter, self.main, self.settings, target, target, self.progress, opening=self.opening)


class _ModelSelectorButton(QPushButton):
    """Center the visible text inside the composer hover pill."""

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        label = option.text
        option.text = ""
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        theme = theme_for(getattr(self.window(), "_dark", True))
        painter.setPen(QColor(theme.text if self.underMouse() else theme.muted))
        ink = painter.fontMetrics().tightBoundingRect(label)
        baseline = QRectF(self.rect()).center() - QRectF(ink).center()
        painter.drawText(QPointF(baseline), label)
        painter.end()


class _SendButton(QPushButton):
    """Paint the hoverable send button or the standard stop control."""

    def __init__(self):
        super().__init__()
        self._hovered = False
        self._arrow_icons = {}
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMouseTracking(True)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._hovered = False
        super().hideEvent(event)

    def paintEvent(self, event):
        if self.objectName() == "stopRequestButton":
            super().paintEvent(event)
            return
        if self.isEnabled():
            color = WHITE if self._hovered else BRAND_BLUE
            fill = BRAND_BLUE if self._hovered else WHITE
        else:
            dark = getattr(self.window(), "_dark", True)
            color = feature_color("brand_button_disabled_text", dark)
            fill = feature_color("brand_button_disabled_background", dark)
        if color not in self._arrow_icons:
            self._arrow_icons[color] = self.window()._lucide_icon("arrow-up", color_override=color)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(fill))
        painter.drawEllipse(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        size = self.iconSize()
        self._arrow_icons[color].paint(
            painter, (self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
            size.width(), size.height(),
        )
        painter.end()


class _TitleCloseButton(QPushButton):
    """Keep the close glyph white against its red hover background."""

    def enterEvent(self, event):
        super().enterEvent(event)
        self.setIcon(self.window()._lucide_icon("x", color_override=WHITE))

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.setIcon(self.window()._lucide_icon("x"))


class _TitleBar(QWidget):
    """Draggable menu bar with standard window controls."""

    def __init__(self, window) -> None:
        super().__init__(window)
        self.setObjectName("titleBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFixedHeight(CONTROL_SIZE.title_bar_height)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(WINDOW.title_bar_left_padding, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar_button = _SidebarButton(self)
        self.sidebar_button.setObjectName("sidebarToggle")
        self.sidebar_button.setAccessibleName(translate("Toggle sidebar"))
        self.sidebar_button.setToolTip(translate("Toggle sidebar"))
        self.sidebar_button.clicked.connect(window._toggle_sidebar)
        layout.addWidget(self.sidebar_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.menu_bar = QMenuBar(self)
        self.menu_bar.setNativeMenuBar(False)
        layout.addWidget(self.menu_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)
        self.update_button = QPushButton(self)
        self.update_button.setObjectName("titleControl")
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.hide()
        layout.addWidget(self.update_button)
        self.controls = []
        for name, icon, callback in (
            ("Minimize", "minus", window.showMinimized),
            ("Maximize or restore", "square", window._toggle_maximize),
            ("Close", "x", window.close),
        ):
            button = _TitleCloseButton(self) if name == "Close" else QPushButton(self)
            button.setObjectName("titleClose" if name == "Close" else "titleControl")
            button.setAccessibleName(translate(name))
            button.setToolTip(translate(name))
            self.controls.append((button, icon))
            button.clicked.connect(callback)
            layout.addWidget(button)

    def set_scale(self, scale: float) -> None:
        # Keep native-style window chrome readable and clickable at all content zoom levels.
        del scale
        height = 32
        self.setFixedHeight(height)
        self.menu_bar.setFixedHeight(max(1, height - CONTROL_SIZE.title_bar_button_inset))
        self.refresh_menu_width()
        self.sidebar_button.setFixedSize(CONTROL_SIZE.title_bar_sidebar_width, height - CONTROL_SIZE.title_bar_button_inset)
        self.update_button.setFixedSize(height, height)
        for button, _ in self.controls:
            button.setFixedSize(CONTROL_SIZE.title_bar_button_width, height)

    def refresh_menu_width(self) -> None:
        # Leave room for Qt's submenu indicator when glyph metrics change.
        metrics = self.menu_bar.fontMetrics()
        # CJK fonts can make a menu item taller than the default 24 px bar.
        self.menu_bar.setFixedHeight(min(self.height(), max(24, metrics.height() + 6)))
        width = sum(metrics.horizontalAdvance(action.text()) + 24 for action in self.menu_bar.actions())
        self.menu_bar.setMinimumWidth(width + 32)
        self.menu_bar.updateGeometry()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.window().windowHandle():
            self.window().windowHandle().startSystemMove()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.window()._toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ResponseWindow(QDialog):
    """Display what Munshi heard and the answer it generated."""

    text_request_submitted = Signal(str)
    immediate_text_submitted = Signal(str)
    settings_requested = Signal()
    workspace_presented = Signal()
    steer_text_submitted = Signal(str)
    queued_request_deleted = Signal(str)
    queued_request_steered = Signal(str)
    queued_request_edited = Signal(str, str)
    stop_requested = Signal()
    microphone_requested = Signal()
    screen_area_requested = Signal()
    finish_recording_requested = Signal()
    approval_mode_selected = Signal(str)
    language_selected = Signal(str)
    language_catalog_reload_requested = Signal()
    local_diagnostics_toggle_requested = Signal(bool)

    def __init__(self, conversation_history=None, appearance_provider=None) -> None:
        super().__init__()
        self._conversation_history = conversation_history
        self._appearance_provider = appearance_provider
        self._busy_guard = lambda: False
        self._close_guard = lambda: True
        self._tray_available = None
        self._exit_requested = False
        self._hidden_to_tray = False
        self._busy_behavior_provider = lambda: "queue"
        self._task_active = False
        self._stopping = False
        self._recording = False
        self._voice_window_previous = None
        self._finishing_recording = False
        self._microphone_available = True
        self._pending_requests = []
        self._approval_mode = "ask"
        self._session_approval = False
        self._activity_records = {}
        self._request_usage_provider = None
        self._activation_gesture_provider = lambda: "double-left-ctrl"
        self._empty_activation_hint = None
        self._activity_panels = {}
        self._latest_assistant_message = None
        self._approval_card = None
        self._ui_zoom = 1.0
        self._acrylic_enabled = False
        self._acrylic_hwnd = None
        self._system_moving = False
        self.setObjectName("munshiWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, sys.platform != "win32")
        self.setWindowTitle(PRODUCT_NAME)
        self.setWindowIcon(application_icon())
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setMinimumSize(720, 480)
        self.resize(1080, 720)
        self._diagnostics_directory: str | None = None
        self._local_diagnostics_enabled = True
        self._native_snap_enabled = False
        self._native_snap_hwnd = None

        self._page_stack = QStackedWidget(self)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self._title_bar = _TitleBar(self)
        self._tooltip_controller = _TooltipController(self)
        self._in_app_toast = InAppToast(self)
        self._tooltip_controller.register(
            self._title_bar.sidebar_button, translate("Collapse sidebar"), "Ctrl+B"
        )
        root.addWidget(self._title_bar)
        self._build_menus()
        root.addWidget(self._page_stack)
        self._workspace_page = QWidget()
        self._workspace_page.setObjectName("workspacePage")
        self._page_stack.addWidget(self._workspace_page)
        self._settings_page = None
        self._page_transition = None
        self._transition_overlay = None
        self._transition_target = None
        self._page_snapshot_cache = {}
        outer = QHBoxLayout(self._workspace_page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        sidebar = _ResizableConversationSidebar()
        self._workspace_sidebar = sidebar
        sidebar.setObjectName("conversationSidebar")
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(
            0, SPACING.sidebar_top, 0, SPACING.sidebar_bottom,
        )
        sidebar_layout.setSpacing(SPACING.related)

        def add_inset_sidebar_widget(widget: QWidget, *, align_left: bool = False) -> None:
            row = QHBoxLayout()
            row.setContentsMargins(SPACING.sidebar_horizontal, 0, SPACING.sidebar_horizontal, 0)
            row.setSpacing(0)
            row.addWidget(widget)
            if align_left:
                row.addStretch(1)
            sidebar_layout.addLayout(row)
        self.brand_container = SidebarBrand(sidebar)
        brand_layout = QHBoxLayout(self.brand_container)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(WINDOW.brand_gap)
        brand_layout.addWidget(self.brand_container.mascot)
        self.brand_label = QLabel("Munshi")
        self.brand_label.setObjectName("conversationBrand")
        self.brand_label.setAccessibleName("Munshi")
        self.brand_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.brand_label.setFixedSize(CONTROL_SIZE.response_brand_width, CONTROL_SIZE.response_brand_height)
        brand_layout.addWidget(self.brand_label)
        brand_layout.addStretch(1)
        add_inset_sidebar_widget(self.brand_container)
        sidebar_layout.addSpacing(14)
        self.new_chat_button = _SidebarButton(translate("New chat"))
        self.new_chat_button.setObjectName("conversationNavButton")
        self.new_chat_button.clicked.connect(self._new_conversation)
        add_inset_sidebar_widget(self.new_chat_button)
        sidebar_layout.addSpacing(SPACING.sidebar_horizontal)
        self.conversations_toggle = _ActivityToggle(translate("Conversations"), expanded=True)
        self.conversations_toggle.setObjectName("conversationSection")
        add_inset_sidebar_widget(self.conversations_toggle, align_left=True)
        self.conversations_group = QWidget()
        conversations_layout = QVBoxLayout(self.conversations_group)
        conversations_layout.setContentsMargins(0, 0, 0, 0)
        conversations_layout.setSpacing(0)
        self.empty_conversations_label = QLabel(translate("Your conversations will appear here."))
        self.empty_conversations_label.setObjectName("emptyConversations")
        self.empty_conversations_label.setWordWrap(True)
        self.empty_conversations_label.setContentsMargins(SPACING.sidebar_horizontal + WINDOW.conversation_indent, 0, SPACING.sidebar_horizontal, 0)
        conversations_layout.addWidget(self.empty_conversations_label)
        self.conversation_list = _ConversationList()
        self.conversation_list.setItemDelegate(_ConversationItemDelegate(self.conversation_list))
        self.conversation_list.setMouseTracking(True)
        self.conversation_list.setObjectName("conversationList")
        self.conversation_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.conversation_list.currentItemChanged.connect(self._select_conversation)
        conversations_layout.addWidget(self.conversation_list, 1)
        sidebar_layout.addWidget(self.conversations_group, 1)
        # Keep the settings action anchored when the expanding list is hidden.
        sidebar_layout.addStretch(0)
        self.conversations_toggle.toggled.connect(self.conversations_group.setVisible)
        self.conversations_toggle.toggled.connect(
            lambda expanded: self._refresh_conversations() if expanded else None
        )
        self.delete_button = QPushButton(translate("Delete conversation"))
        self.delete_button.setObjectName("deleteConversation")
        self.delete_button.clicked.connect(self._delete_conversation)
        self.settings_button = _SidebarButton(translate("Settings"))
        self.settings_button.setObjectName("conversationNavButton")
        self.settings_button.clicked.connect(self.settings_requested.emit)
        add_inset_sidebar_widget(self.settings_button)
        sidebar.setVisible(conversation_history is not None)
        outer.addWidget(sidebar)
        content = QWidget()
        content.setObjectName("conversationPanel")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(WINDOW.content_horizontal, WINDOW.content_vertical, WINDOW.content_horizontal, WINDOW.content_vertical)
        layout.setSpacing(12)
        outer.addWidget(content, 1)
        self.transcript_label = QLabel()
        self.transcript_label.setObjectName("conversationTitle")
        self.transcript_label.setWordWrap(True)
        header = QHBoxLayout()
        header.addWidget(self.transcript_label, 1)
        header.addWidget(self.delete_button)
        layout.addLayout(header)

        self.answer_text = QPlainTextEdit()
        self.answer_text.setReadOnly(True)
        self.answer_text.hide()
        self.message_scroll = QScrollArea()
        self._follow_latest = True
        self.message_scroll.setWidgetResizable(True)
        self.message_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.message_body = QWidget()
        self.message_body.setObjectName("conversationMessages")
        self.message_layout = QVBoxLayout(self.message_body)
        self.message_layout.setContentsMargins(
            SPACING.message_horizontal, SPACING.message_vertical,
            SPACING.message_horizontal, SPACING.message_vertical,
        )
        # Message gaps are inserted explicitly so Activity can sit close to its response.
        self.message_layout.setSpacing(0)
        self.message_scroll.setWidget(self.message_body)
        self.message_scroll.verticalScrollBar().actionTriggered.connect(self._on_message_scroll_action)
        self.message_scroll.verticalScrollBar().sliderMoved.connect(self._on_message_scroll_position)
        self.message_scroll.verticalScrollBar().rangeChanged.connect(self._on_message_scroll_range)
        layout.addWidget(self.message_scroll, 1)

        self.queue_container = _QueueSurface()
        self.queue_container.setObjectName("queueContainer")
        self.queue_layout = QVBoxLayout(self.queue_container)
        self.queue_layout.setContentsMargins(WINDOW.queue_horizontal, WINDOW.queue_top, WINDOW.queue_horizontal, WINDOW.queue_bottom)
        self.queue_layout.setSpacing(0)
        self.queue_scroll = QScrollArea()
        self.queue_scroll.setWidgetResizable(True)
        self.queue_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.queue_scroll.setMaximumHeight(180)
        self.queue_scroll.setSizeAdjustPolicy(QScrollArea.SizeAdjustPolicy.AdjustToContents)
        self.queue_scroll.setWidget(self.queue_container)
        self.queue_scroll.hide()

        composer = _ComposerSurface()
        composer.setObjectName("conversationComposer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(
            SPACING.composer_horizontal, SPACING.composer_top,
            SPACING.composer_horizontal, SPACING.composer_bottom,
        )
        composer_layout.setSpacing(SPACING.micro)
        self.approval_mode_button = QPushButton()
        self.approval_mode_button.setObjectName("approvalModeButton")
        self.approval_mode_button.setAccessibleName(translate("Change permissions"))
        self._tooltip_controller.register(
            self.approval_mode_button, translate("Change permissions")
        )
        self.approval_menu = ApprovalMenu(self.approval_mode_button)
        self.approval_menu.mode_selected.connect(self.approval_mode_selected.emit)
        self.approval_mode_button.clicked.connect(self._show_approval_menu)
        self.request_input = _ComposerInput()
        composer.editor = self.request_input
        self.request_input.set_transcribing(self._finishing_recording)
        self.request_input.setFixedHeight(CONTROL_SIZE.composer_input_height)
        self.request_input.setTabChangesFocus(True)
        composer_layout.addWidget(self.request_input)
        self.voice_waveform = _VoiceWaveform()
        self.voice_waveform.hide()
        request_row = QHBoxLayout()
        request_row.setContentsMargins(0, 0, 0, 0)
        request_row.setSpacing(WINDOW.queue_action_gap)
        self._composer_action_row = request_row
        request_row.addWidget(self.approval_mode_button, 0, Qt.AlignmentFlag.AlignVCenter)
        request_row.addWidget(self.voice_waveform, 0, Qt.AlignmentFlag.AlignVCenter)
        request_row.addStretch(1)
        from desktop_agent.ui.composer_model_menu import ComposerModelMenu
        self.model_selector_button = _ModelSelectorButton(translate("Auto"))
        self.model_selector_button.setObjectName("modelSelectorButton")
        self.model_selector_button.setAccessibleName(translate("Models"))
        self.model_selector_menu = ComposerModelMenu(lambda: self._settings_page._service.load(), self)
        self.model_selector_button.clicked.connect(lambda: self.model_selector_menu.open_at(self.model_selector_button))
        self.model_selector_menu.selection_changed.connect(self._update_model_selector)
        request_row.addWidget(self.model_selector_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.screen_area_button = _TertiaryButton()
        self.screen_area_button.setObjectName("screenAreaButton")
        self.screen_area_button.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        self.screen_area_button.setIconSize(QSize(18, 18))
        self.screen_area_button.setAccessibleName(translate("Select screen area"))
        self.screen_area_button.clicked.connect(self.screen_area_requested.emit)
        self._tooltip_controller.register(self.screen_area_button, translate("Select screen area"))
        request_row.addWidget(self.screen_area_button)
        self.microphone_button = QPushButton()
        self._transcription_spinner_angle = 0
        self._transcription_spinner_timer = QTimer(self)
        self._transcription_spinner_timer.setInterval(80)
        self._transcription_spinner_timer.timeout.connect(self._advance_transcription_spinner)
        self.microphone_button.setObjectName("microphoneButton")
        self.microphone_button.setAccessibleName(translate("Start voice request"))
        self.microphone_button.setToolTip(translate("Start voice request"))
        self.microphone_button.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        self.microphone_button.clicked.connect(self._on_microphone_button_clicked)
        self._tooltip_controller.register(
            self.microphone_button, translate("Start voice request")
        )
        request_row.addWidget(self.microphone_button)
        self.queue_button = _SendButton()
        self.queue_button.setObjectName("sendRequestButton")
        self.queue_button.setAccessibleName(translate("Send message"))
        self._tooltip_controller.register(self.queue_button, translate("Send message"))
        self.queue_button.setFixedSize(CONTROL_SIZE.composer_button, CONTROL_SIZE.composer_button)
        self.queue_button.clicked.connect(self._on_send_button_clicked)
        self.request_input.submitted.connect(self._queue_request)
        self.request_input.textChanged.connect(self._refresh_send_button)
        request_row.addWidget(self.queue_button)
        composer_layout.addLayout(request_row)
        request_row.setAlignment(Qt.AlignmentFlag.AlignBottom)
        self.composer_stack = _ComposerStack(self.queue_scroll, composer)
        self.composer_stack.setMaximumWidth(_ComposerStack._MAX_WIDTH)
        layout.addWidget(self.composer_stack, 0, Qt.AlignmentFlag.AlignHCenter)

        self.diagnostics_container = QWidget(self.message_body)
        self.diagnostics_container.setObjectName("responseDiagnostics")
        self.diagnostics_container.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        diagnostics_row = QHBoxLayout(self.diagnostics_container)
        diagnostics_row.setContentsMargins(0, 0, 0, 0)
        self.diagnostics_menu_button = _MessageActionButton(
            self, "dots-three", "More options", lambda: None
        )
        diagnostics_row.addWidget(self.diagnostics_menu_button)
        self.diagnostics_menu = _DiagnosticsMenu(self)
        self.diagnostics_menu.setObjectName("responseDiagnosticsMenu")
        self.diagnostics_menu_button.clicked.connect(
            lambda: self.diagnostics_menu.popup(
                self.diagnostics_menu_button.mapToGlobal(
                    QPoint(0, self.diagnostics_menu_button.height())
                )
            )
        )
        menu_content = QWidget()
        menu_layout = QVBoxLayout(menu_content)
        menu_layout.setContentsMargins(POPOVER.content_padding, POPOVER.content_padding, POPOVER.content_padding, POPOVER.content_padding)
        menu_layout.setSpacing(POPOVER.item_gap)
        menu_action = QWidgetAction(self.diagnostics_menu)
        menu_action.setDefaultWidget(menu_content)
        self.diagnostics_menu.addAction(menu_action)
        self.diagnostics_unavailable_label = QLabel(translate("Diagnostics unavailable for this response"))
        self.diagnostics_unavailable_label.setObjectName("diagnosticsUnavailable")
        self.diagnostics_unavailable_label.setWordWrap(False)
        menu_layout.addWidget(self.diagnostics_unavailable_label)
        self.open_diagnostics_button = _TertiaryButton(translate("answer.open_diagnostics"))
        self.open_diagnostics_button.clicked.connect(self._open_diagnostics_folder)
        self.open_diagnostics_button.clicked.connect(self.diagnostics_menu.close)
        self.open_diagnostics_button.setEnabled(False)
        menu_layout.addWidget(self.open_diagnostics_button)
        self.open_timeline_button = _TertiaryButton(translate("answer.open_timeline"))
        self.open_timeline_button.clicked.connect(self._open_timeline)
        self.open_timeline_button.clicked.connect(self.diagnostics_menu.close)
        self.open_timeline_button.setEnabled(False)
        menu_layout.addWidget(self.open_timeline_button)
        self.copy_diagnostics_path_button = _TertiaryButton(translate("answer.copy_path"))
        self.copy_diagnostics_path_button.clicked.connect(self._copy_diagnostics_path)
        self.copy_diagnostics_path_button.clicked.connect(self.diagnostics_menu.close)
        self.copy_diagnostics_path_button.setEnabled(False)
        menu_layout.addWidget(self.copy_diagnostics_path_button)
        self.enable_diagnostics_switch = _InlineDiagnosticsSwitch(
            translate("Enable Local Diagnostics")
        )
        self.enable_diagnostics_switch.setObjectName("inlineDiagnosticsSwitch")
        self.enable_diagnostics_switch.setVisible(False)
        self.enable_diagnostics_switch.toggled.connect(
            self.local_diagnostics_toggle_requested.emit
        )
        menu_layout.addWidget(self.enable_diagnostics_switch)
        for button in (
            self.open_diagnostics_button,
            self.open_timeline_button,
            self.copy_diagnostics_path_button,
        ):
            button.setObjectName("diagnosticsMenuAction")
        diagnostics_row.addStretch(1)
        self.diagnostics_container.hide()

        self._page_stack.currentChanged.connect(self._update_sidebar_control)
        self._update_sidebar_control()
        self._apply_appearance()
        edge = Qt.Edge
        self._resize_grips = {
            "left": _WindowResizeGrip(self, edge.LeftEdge, Qt.CursorShape.SizeHorCursor),
            "right": _WindowResizeGrip(self, edge.RightEdge, Qt.CursorShape.SizeHorCursor),
            "top": _WindowResizeGrip(self, edge.TopEdge, Qt.CursorShape.SizeVerCursor),
            "bottom": _WindowResizeGrip(self, edge.BottomEdge, Qt.CursorShape.SizeVerCursor),
            "top_left": _WindowResizeGrip(
                self, edge.TopEdge | edge.LeftEdge, Qt.CursorShape.SizeFDiagCursor
            ),
            "top_right": _WindowResizeGrip(
                self, edge.TopEdge | edge.RightEdge, Qt.CursorShape.SizeBDiagCursor
            ),
            "bottom_left": _WindowResizeGrip(
                self, edge.BottomEdge | edge.LeftEdge, Qt.CursorShape.SizeBDiagCursor
            ),
            "bottom_right": _WindowResizeGrip(
                self, edge.BottomEdge | edge.RightEdge, Qt.CursorShape.SizeFDiagCursor
            ),
        }
        self._place_resize_grips()

    def _place_resize_grips(self) -> None:
        if not hasattr(self, "_resize_grips"):
            return
        size = 8
        w, h = self.width(), self.height()
        positions = {
            "left": (0, size, size, max(0, h - 2 * size)),
            "right": (w - size, size, size, max(0, h - 2 * size)),
            "top": (size, 0, max(0, w - 2 * size), size),
            "bottom": (size, h - size, max(0, w - 2 * size), size),
            "top_left": (0, 0, size, size),
            "top_right": (w - size, 0, size, size),
            "bottom_left": (0, h - size, size, size),
            "bottom_right": (w - size, h - size, size, size),
        }
        visible = not self.isMaximized() and not self.isFullScreen()
        for name, grip in self._resize_grips.items():
            grip.setGeometry(*positions[name])
            grip.setVisible(visible)
            grip.raise_()

    def _apply_appearance(self) -> None:
        appearance = self._appearance_provider() if self._appearance_provider else "system"
        scheme = QApplication.styleHints().colorScheme()
        dark = appearance == "dark" or (
            appearance == "system"
            and (
                scheme == Qt.ColorScheme.Dark
                or (
                    scheme == Qt.ColorScheme.Unknown
                    and QApplication.palette()
                    .color(QApplication.palette().ColorRole.Window)
                    .lightness()
                    < 128
                )
            )
        )
        background, panel, border = workspace_surfaces(dark)
        def surface_color(value: str, alpha: int) -> str:
            color = QColor(value)
            return f"rgba({color.red()}, {color.green()}, {color.blue()}, {alpha})"

        acrylic = self._acrylic_enabled
        chrome_background = surface_color(background, ACRYLIC_SURFACE_ALPHA) if acrylic else background
        panel_background = surface_color(panel, ACRYLIC_SURFACE_ALPHA) if acrylic else panel
        page_background = chrome_background
        sidebar_background = "transparent" if acrylic else background
        pane_corner = CORNERS.panel if not self._workspace_sidebar.isHidden() else 0
        panel_border = panel_border_color(dark)
        theme = theme_for(dark)
        field, text, muted, hover = theme.field, theme.text, theme.muted, theme.hover
        sidebar_text, sidebar_selected = theme.sidebar_text, theme.sidebar_selected
        composer_control_hover, diagnostics_color = theme.microphone_hover, theme.diagnostics
        window_corner = 0 if self.isMaximized() or self.isFullScreen() else CORNERS.window
        button_radius = round(CORNERS.circular_button * self._ui_zoom)
        icon_padding = round(CONTROL_SIZE.compact_icon_padding * self._ui_zoom)
        style = f"""
            QDialog, QWidget {{ color: {text}; font-size: {TYPE.body}px; }}
            QDialog#munshiWindow {{ background: transparent; }}
            QWidget#workspacePage {{ background: {page_background};
                border-bottom-left-radius: {window_corner}px;
                border-bottom-right-radius: {window_corner}px; }}
            QWidget#conversationSidebar {{ background: {sidebar_background};
                border-bottom-left-radius: {window_corner}px; }}
            QWidget#conversationPanel {{ background: {panel_background}; border: 1px solid {panel_border};
                border-top-left-radius: {pane_corner}px; border-bottom-left-radius: {window_corner}px;
                border-bottom-right-radius: {window_corner}px; }}
            QWidget#conversationPanel QLabel, QWidget#conversationMessages,
            QWidget#messageRow, QScrollArea {{ background: transparent; border: none; }}
            QLabel#conversationBrand {{ font-size: {TYPE.title}px; font-family: Segoe UI; font-weight: {TYPE.bold}; padding: 0; }}
            QPushButton#conversationSection {{ color: {sidebar_text}; font-family: Segoe UI; font-weight: 600;
                background: transparent; border: none; }}
            QLabel#emptyConversations {{ color: {diagnostics_color}; padding: {WINDOW.empty_hint_vertical}px {WINDOW.empty_hint_horizontal}px; font-size: {TYPE.supporting}px; }}
            QLabel#conversationTitle {{ font-family: Segoe UI; font-weight: {TYPE.semibold}; font-size: {TYPE.conversation_heading}px; }}
            QListWidget#conversationList {{ background: transparent; color: {sidebar_text}; border: none;
                outline: none; }}
            QListWidget#conversationList::item {{ padding: {WINDOW.conversation_item_vertical}px {WINDOW.conversation_item_horizontal}px; }}
            QListWidget#conversationList::item:selected {{
                background: transparent; color: {sidebar_selected}; }}
            QListWidget#conversationList::item:hover {{ background: transparent; }}
            QPushButton#conversationNavButton {{ background: transparent; border: none; color: {sidebar_text};
                text-align: left; padding: {WINDOW.nav_item_top}px 0 {WINDOW.nav_item_bottom}px; }}
            QPushButton#conversationNavButton:hover {{ background: transparent; }}
            QPushButton#deleteConversation {{ background: transparent; border: none;
                color: {muted}; }}
            QPushButton#deleteConversation:hover {{ color: {feature_color("danger", dark)}; background: {hover}; }}
            QWidget#conversationComposer {{ background: transparent; border: none; }}
            QWidget#queueContainer {{ background: transparent; border: none; }}
            QWidget#queueRow {{ background: transparent; }}
            QLabel#queueText {{ background: transparent; color: {text}; }}
            QPushButton#queueAction {{ background: transparent; border: none; padding: {WINDOW.queue_action_padding}px; }}
            QPushButton#queueAction:hover {{ background: {composer_control_hover}; }}
            QPushButton#queueAction::menu-indicator {{ image: none; width: 0; }}
            QPushButton#sendRequestButton {{ background: {WHITE}; border: none;
                border-radius: {button_radius}px; padding: {icon_padding}px; }}
            QPushButton#sendRequestButton:hover:enabled {{ background: {BRAND_BLUE}; }}
            QPushButton#stopRequestButton {{ background: {text}; border: none;
                border-radius: {button_radius}px; padding: 0; }}
            QPushButton#microphoneButton {{ background: transparent; border: none;
                border-radius: {button_radius}px; padding: {icon_padding}px; }}
            QPushButton#microphoneButton:hover {{ background: {composer_control_hover}; }}
            QPushButton#screenAreaButton {{ background: transparent; border: none; color: {muted}; padding: 0; border-radius: {button_radius}px; }}
            QPushButton#screenAreaButton:hover {{ background: {composer_control_hover}; color: {text}; }}
            QPushButton#modelSelectorButton, QPushButton#approvalModeButton {{ background: transparent; border: none;
                color: {muted}; padding: {WINDOW.approval_row_vertical}px {WINDOW.approval_row_horizontal}px; border-radius: {CORNERS.squircle}px; }}
            QPushButton#modelSelectorButton:hover, QPushButton#approvalModeButton:hover {{ background: {composer_control_hover}; color: {text}; }}
            QPushButton#approvalModeButton::menu-indicator {{ image: none; width: 0; }}
            QWidget#conversationComposer QPlainTextEdit {{ background: transparent; color: {text};
                border: none; padding: 0; font-size: {TYPE.body}px; }}
            QLabel#assistantMessage {{ color: {text}; padding: {WINDOW.message_text_vertical}px {WINDOW.message_text_horizontal}px; }}
            QWidget#responseDiagnostics QLabel {{ color: {muted}; }}
            QPushButton#diagnosticsAction {{ background: transparent; border: none;
                color: {diagnostics_color}; border-radius: {WINDOW.diagnostics_radius}px; padding: {WINDOW.diagnostics_vertical}px {WINDOW.diagnostics_horizontal}px; }}
            QPushButton#diagnosticsAction:hover {{ background: transparent; color: {text}; }}
            QPushButton#diagnosticsMenuAction {{ text-align: left; background: transparent;
                color: {text}; border: none; border-radius: {POPOVER.item_radius}px;
                padding: {POPOVER.item_vertical}px {POPOVER.item_horizontal}px; }}
            QPushButton#diagnosticsMenuAction:hover {{ background: {hover}; }}
            QPushButton#diagnosticsMenuAction:disabled {{ color: {muted}; }}
            QPushButton#microphonePickerOption {{ background: transparent; border: none; padding: 0;
                border-radius: {CORNERS.menu_item}px; }}
            QPushButton#microphonePickerOption:hover {{ background: {hover}; }}
            QLabel#diagnosticsUnavailable {{ color: {muted}; padding: {SPACING.related}px {SPACING.compact}px; }}
            QMenu#responseDiagnosticsMenu {{ background: transparent; border: none; padding: {POPOVER.outer_padding}px; }}
            QMenu#responseDiagnosticsMenu::item {{ padding: 0; }}
            QLabel#inlineApprovalDetail {{ color: {muted}; }}
            QPushButton#allowApproval {{ background: {feature_color("approval_button", dark)}; color: {WHITE};
                border: none; border-radius: {CORNERS.button}px; padding: {WINDOW.menu_item_vertical}px {WINDOW.menu_item_left}px; }}
            QPushButton#allowApproval:hover {{ background: {feature_color("approval_button_hover", dark)}; }}
            QLabel#emptyTitle {{ color: {text}; font-size: {TYPE.title}px; font-family: Segoe UI; font-weight: {TYPE.semibold}; }}
            QLabel#emptyDescription, QLabel#emptyActivationText, QLabel#messageRole {{ color: {muted}; }}
            {keycap_style("QWidget#conversationPanel QLabel#emptyActivationKey", dark=dark)}
            QPushButton {{ background: {field}; color: {text}; border: 1px solid {border};
                border-radius: {CORNERS.button}px; padding: {SPACING.control_vertical}px {SPACING.control_horizontal}px; }}
            QPushButton:hover {{ background: {hover}; }}
            QPushButton:disabled {{ color: {muted}; }}
            QWidget#titleBar {{ background: {chrome_background};
                border-top-left-radius: {window_corner}px;
                border-top-right-radius: {window_corner}px; }}
            QMenuBar {{ background: transparent; color: {muted}; }}
            QMenuBar::item {{ background: transparent; padding: {WINDOW.menu_bar_vertical}px {WINDOW.menu_bar_horizontal}px; }}
            QMenuBar::item:selected {{ background: {hover}; color: {text}; border-radius: {CORNERS.menu_item}px; }}
            QPushButton#sidebarToggle {{ background: transparent; border: none;
                border-radius: {CORNERS.menu_item}px; padding: 0; }}
            QPushButton#sidebarToggle:hover {{ background: transparent; }}
            QMenu {{ background: {field}; color: {text}; border: 1px solid {border};
                padding: {WINDOW.menu_outer_padding}px; border-radius: {CORNERS.menu}px; }}
            QMenu::item {{ padding: {WINDOW.menu_item_vertical}px {WINDOW.menu_item_right}px {WINDOW.menu_item_vertical}px {WINDOW.menu_item_left}px; border-radius: {CORNERS.menu_item}px; }}
            QMenu::item:selected {{ background: {hover}; }}
            QMenu::item:disabled {{ color: {muted}; }}
            QMenu::separator {{ height: 1px; background: {border}; margin: {WINDOW.menu_separator_vertical}px {WINDOW.menu_separator_horizontal}px; }}
            QPushButton#titleControl, QPushButton#titleClose {{ background: transparent;
                border: none; border-radius: 0; padding: 0; }}
            QPushButton#titleControl:hover, QPushButton#titleControl[nativeHover="true"]
                {{ background: {hover}; }}
            QPushButton#titleClose:hover {{ background: {feature_color("close_hover", dark)};
                border-top-right-radius: {window_corner}px; }}
        """
        font_family = QApplication.font().family()
        if font_family.startswith("Noto Sans"):
            style = style.replace("font-family: Segoe UI", f"font-family: '{font_family}'")
        self.setStyleSheet(
            self._scale_font_sizes(style) + f"\nQMenuBar, QMenuBar::item {{ font-size: {TYPE.body}px; }}"
        )
        theme_changed = getattr(self, "_dark", dark) != dark
        self._dark = dark
        if theme_changed and self._acrylic_enabled and self.isVisible():
            QTimer.singleShot(0, self._refresh_acrylic_backdrop)
        self.set_approval_mode(self._approval_mode)
        for button in self.findChildren(QPushButton, "exampleAction"):
            button.setIcon(self._lucide_icon(button.property("exampleIcon"), muted=True))
            button.setIconSize(QSize(round(16 * self._ui_zoom), round(16 * self._ui_zoom)))
        for button, icon in (
            (self.open_diagnostics_button, "folder-open"),
            (self.open_timeline_button, "clock"),
            (self.copy_diagnostics_path_button, "copy"),
        ):
            size = round(16 * self._ui_zoom)
            spacing = round(6 * self._ui_zoom)
            ratio = self.devicePixelRatioF()
            icons = []
            for color in (diagnostics_color, text):
                padded = QPixmap(round((size + spacing) * ratio), round(size * ratio))
                padded.setDevicePixelRatio(ratio)
                padded.fill(Qt.GlobalColor.transparent)
                painter = QPainter(padded)
                self._lucide_icon(icon, color_override=color).paint(painter, 0, 0, size, size)
                painter.end()
                icons.append(QIcon(padded))
            button.set_tertiary_icons(*icons)
            button.setIconSize(QSize(size + spacing, size))
        self._title_bar.set_scale(self._ui_zoom)
        self.request_input.setFixedHeight(round(CONTROL_SIZE.composer_input_height * self._ui_zoom))
        self.voice_waveform.setFixedHeight(round(CONTROL_SIZE.composer_waveform_height * self._ui_zoom))
        self.request_input.configure_text_viewport()
        for button in (self.microphone_button, self.queue_button):
            button.setFixedSize(
                round(CONTROL_SIZE.composer_button * self._ui_zoom),
                round(CONTROL_SIZE.composer_button * self._ui_zoom),
            )
        self.queue_scroll.setMaximumHeight(round(180 * self._ui_zoom))
        for button, icon_name in self._title_bar.controls:
            icon_size = (CONTROL_SIZE.title_bar_maximize_icon_size
                         if icon_name == "square" else CONTROL_SIZE.title_bar_icon_size)
            if icon_name == "square" and self.isMaximized():
                icon_name = "copy"
            icon_color = WHITE if button.objectName() == "titleClose" and button.underMouse() else None
            button.setIcon(self._lucide_icon(icon_name, color_override=icon_color))
            button.setIconSize(QSize(icon_size, icon_size))
        self._title_bar.update_button.setIcon(self._lucide_icon("download", muted=True))
        self._title_bar.sidebar_button.setIcon(self._lucide_icon("sidebar-simple", muted=True))
        self._title_bar.sidebar_button.setIconSize(QSize(16, 16))
        self.setProperty("lightAppearance", not dark)
        if sys.platform == "win32" and self.isVisible():
            from desktop_agent.platform.windows.window_backdrop import set_title_bar_appearance
            set_title_bar_appearance(int(self.winId()), dark=dark, caption_color=background)
        self._refresh_wordmark()
        for button, icon_name in (
            (self.settings_button, "settings-2"),
            (self.new_chat_button, "chat-circle-dots"),
        ):
            button.setIcon(lucide_icon(icon_name, sidebar_text))
            icon_size = round(18 * self._ui_zoom)
            button.setIconSize(QSize(icon_size, icon_size))
        self.conversation_list.doItemsLayout()
        if self._settings_page is not None:
            self._settings_page.set_sidebar_item_height(self.settings_button.sizeHint().height())
        self._refresh_composer_buttons()
        self._refresh_screen_area_button()
        self.composer_stack.composer.layout().invalidate()
        self.composer_stack.set_scale(self._ui_zoom)
        self.set_pending_requests(self._pending_requests)

    def _scale_font_sizes(self, style: str) -> str:
        return re.sub(
            r"(font-size:\s*)(\d+)px",
            lambda match: f"{match.group(1)}{round(int(match.group(2)) * self._ui_zoom)}px",
            style,
        )

    def _build_menus(self) -> None:
        bar = self._title_bar.menu_bar

        def add(menu, title, callback, shortcut=None):
            action = QAction(translate(title), self)
            action.setProperty("languageSource", title)
            if shortcut:
                action.setShortcut(QKeySequence(shortcut))
                action.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            action.triggered.connect(callback)
            menu.addAction(action)
            self.addAction(action)
            return action

        file_menu = _TitleMenu(translate("File"), bar)
        file_menu.menuAction().setProperty("languageSource", "File")
        bar.addMenu(file_menu)
        add(file_menu, "New chat", self._new_conversation, "Ctrl+N")
        add(file_menu, "Settings", self.settings_requested.emit, "Ctrl+,")
        self._language_menu = _TitleMenu(translate("Language"), file_menu)
        self._language_menu.menuAction().setProperty("languageSource", "Language")
        file_menu.addMenu(self._language_menu)
        self._language_actions = {}
        self._language_group = QActionGroup(self)
        self._language_group.setExclusive(True)
        self.refresh_language_choices()
        self._language_menu.addSeparator()
        reload_action = QAction(translate("Reload translations"), self)
        reload_action.setProperty("languageSource", "Reload translations")
        reload_action.triggered.connect(self.language_catalog_reload_requested.emit)
        self._language_menu.addAction(reload_action)
        file_menu.addSeparator()
        add(file_menu, "Minimize to Tray", self.close, "Ctrl+W")
        edit_menu = _TitleMenu(translate("Edit"), bar)
        edit_menu.menuAction().setProperty("languageSource", "Edit")
        bar.addMenu(edit_menu)
        for label, method, shortcut in (
            ("Undo", "undo", "Ctrl+Z"),
            ("Redo", "redo", "Ctrl+Shift+Z"),
            ("Cut", "cut", "Ctrl+X"),
            ("Copy", "copy", "Ctrl+C"),
            ("Paste", "paste", "Ctrl+V"),
            ("Select all", "selectAll", "Ctrl+A"),
        ):
            if label in {"Cut", "Select all"}:
                edit_menu.addSeparator()
            add(
                edit_menu,
                label,
                lambda _checked=False, name=method: self._edit_focused(name),
                shortcut,
            )
        view_menu = _TitleMenu(translate("View"), bar)
        view_menu.menuAction().setProperty("languageSource", "View")
        bar.addMenu(view_menu)
        self._sidebar_toggle_action = add(
            view_menu, "Toggle sidebar", self._toggle_sidebar, "Ctrl+B"
        )
        view_menu.addSeparator()
        appearance_menu = _TitleMenu(translate("Appearance"), view_menu)
        appearance_menu.menuAction().setProperty("languageSource", "Appearance")
        view_menu.addMenu(appearance_menu)
        self._appearance_actions = {}
        self._appearance_group = QActionGroup(self)
        self._appearance_group.setExclusive(True)
        for label, value in (("System", "system"), ("Light", "light"), ("Dark", "dark")):
            action = QAction(translate(label), self._appearance_group)
            action.setProperty("languageSource", label)
            action.setCheckable(True)
            action.triggered.connect(lambda _checked=False, choice=value: self._select_appearance(choice))
            self._appearance_group.addAction(action)
            appearance_menu.addAction(action)
            self._appearance_actions[value] = action
        self._appearance_actions["system"].setChecked(True)
        view_menu.addSeparator()
        zoom_in = add(view_menu, "Zoom in", lambda: self._change_zoom(0.1), "Ctrl++")
        zoom_in.setShortcuts([QKeySequence("Ctrl++"), QKeySequence("Ctrl+=")])
        add(view_menu, "Zoom out", lambda: self._change_zoom(-0.1), "Ctrl+-")
        add(view_menu, "Reset zoom", lambda: self._set_zoom(1.0), "Ctrl+0")
        help_menu = _TitleMenu(translate("Help"), bar)
        help_menu.menuAction().setProperty("languageSource", "Help")
        bar.addMenu(help_menu)
        help_menu.setToolTipsVisible(True)
        source_url, issues_url = repository_links()
        for title, url in (
            ("View source code", source_url),
            ("Report an issue", issues_url),
            ("Request a feature", issues_url),
        ):
            action = add(
                help_menu, title,
                lambda _checked=False, destination=url: QDesktopServices.openUrl(QUrl(destination)),
            )
            action.setEnabled(bool(url))
            if not url:
                tip = "Available when the repository URL is configured."
                action.setProperty("languageTooltipSource", tip)
                action.setToolTip(translate(tip))
        help_menu.addSeparator()
        add(help_menu, "About Munshi", self._show_about)

    def _select_appearance(self, choice: str) -> None:
        settings = self._settings_page
        if settings is None:
            return
        combo = settings.appearance_combo
        index = combo.findData(choice)
        if index >= 0 and index != combo.currentIndex():
            combo.setCurrentIndex(index)
            settings._schedule_auto_save()

    def _sync_appearance_choice(self, *_args) -> None:
        settings = self._settings_page
        if settings is None:
            return
        action = self._appearance_actions.get(settings.appearance_combo.currentData())
        if action is not None:
            action.setChecked(True)

    def set_language_choice(self, language: str) -> None:
        action = self._language_actions.get(language)
        if action is not None:
            action.setChecked(True)

    def refresh_language_choices(self) -> None:
        languages = dict(available_languages())
        for code in tuple(self._language_actions):
            if code not in languages:
                action = self._language_actions.pop(code)
                self._language_group.removeAction(action)
                self._language_menu.removeAction(action)
                action.deleteLater()
        for code, label in languages.items():
            action = self._language_actions.get(code)
            if action is None:
                action = QAction(self)
                action.setCheckable(True)
                action.setData(code)
                if code == "system":
                    action.setProperty("languageSource", "System")
                action.triggered.connect(
                    lambda checked=False, value=code: self.language_selected.emit(value)
                )
                self._language_group.addAction(action)
                actions = self._language_menu.actions()
                before = next((item for item in actions if item.isSeparator()), None)
                self._language_menu.insertAction(
                    before, action
                ) if before else self._language_menu.addAction(action)
                self._language_actions[code] = action
            action.setText(translate(label) if code == "system" else label)

    def retranslate_interface(self) -> None:
        for action in self.findChildren(QAction):
            source = action.property("languageSource")
            if source:
                action.setText(translate(source))
            tooltip_source = action.property("languageTooltipSource")
            if tooltip_source:
                action.setToolTip(translate(tooltip_source))
        self.new_chat_button.setText(translate("New chat"))
        self.settings_button.setText(translate("Settings"))
        self.conversations_toggle.setText(translate("Conversations"))
        self.conversations_toggle.setAccessibleName(translate("Conversations"))
        self.empty_conversations_label.setText(translate("Your conversations will appear here."))
        self.request_input.set_transcribing(self._finishing_recording)
        self.delete_button.setText(translate("Delete conversation"))
        for name, source in (
            ("emptyTitle", "What can I help you do?"),
        ):
            label = self.findChild(QLabel, name)
            if label is not None:
                label.setText(translate(source))
        self.refresh_activation_gesture()
        examples = self.findChild(_ExampleActions, "exampleActions")
        if examples is not None:
            for button in examples.findChildren(QPushButton, "exampleAction"):
                source = button.property("languageSource")
                if source:
                    button.setText(translate(source))
            examples.layout().invalidate()
            examples.updateGeometry()

    def _edit_focused(self, method: str) -> None:
        widget = QApplication.focusWidget()
        if isinstance(widget, (QPlainTextEdit, QLineEdit)):
            operation = getattr(widget, method, None)
            if callable(operation):
                operation()

    def _change_zoom(self, delta: float) -> None:
        self._set_zoom(self._ui_zoom + delta)

    def _set_zoom(self, factor: float) -> None:
        self._ui_zoom = round(max(0.7, min(2.0, factor)), 1)
        self._apply_appearance()
        if self._settings_page is not None:
            self._settings_page.set_ui_zoom(self._ui_zoom)

    def _show_about(self) -> None:
        dialog = self._create_about_dialog()
        present_dialog(self, dialog)

    def _create_about_dialog(self) -> QWidget:
        try:
            app_version = version("desktop-agent")
        except PackageNotFoundError:
            app_version = "0.1.0"
        dialog = CompactDialogContent(
            translate("About Munshi"), "", dark=self._dark,
            confirm_text=translate("Close"), icon="info",
        )
        dialog.findChild(QLabel, "compactDetail").hide()
        dialog.setObjectName("aboutDialog")
        dialog.setFixedWidth(520)
        theme = theme_for(self._dark)
        muted = feature_color("dialog_muted", self._dark)
        dialog.setStyleSheet(dialog.styleSheet() + f"""
            QLabel#aboutMuted {{ color: {muted}; }}
            QLabel#aboutSection {{ color: {muted}; font-size: {round(TYPE.body * self._ui_zoom)}px;
                font-weight: {TYPE.semibold}; }}
        """)
        layout = QVBoxLayout()
        dialog.layout().insertLayout(2, layout)
        layout.setSpacing(0)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        logo = QLabel()
        logo.setPixmap(
            render_wordmark(
                QSize(180, 34),
                dialog.devicePixelRatioF(),
                QColor(theme_for(self._dark).text),
            )
        )
        logo.setAccessibleName("Munshi")
        layout.addWidget(logo)
        layout.addSpacing(5)
        version_label = QLabel(translate("Version {version}", version=app_version))
        version_label.setObjectName("aboutMuted")
        layout.addWidget(version_label)
        layout.addSpacing(16)
        description = QLabel(translate("A desktop assistant for everyday tasks."))
        description.setWordWrap(True)
        layout.addWidget(description)
        layout.addSpacing(24)
        creator = QLabel(translate("Made by <b>Shikhar Srivastava</b>"))
        layout.addWidget(creator)
        layout.addSpacing(8)

        def links(markup: str) -> QLabel:
            label = QLabel(markup)
            label.setWordWrap(True)
            label.setOpenExternalLinks(True)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.LinksAccessibleByMouse
                | Qt.TextInteractionFlag.LinksAccessibleByKeyboard
            )
            return label

        link_color = feature_color("link", self._dark)

        def link(url: str, label: str) -> str:
            return f'<a style="color:{link_color}" href="{url}">{label}</a>'

        social_row = QHBoxLayout()
        social_row.setContentsMargins(0, 0, 0, 0)
        social_row.setSpacing(SPACING.standard)
        for title, url, icon_name, family in SOCIAL_LINKS:
            item = QWidget()
            item_layout = QHBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(WINDOW.about_item_gap)
            icon_label = QLabel()
            icon_label.setObjectName("aboutLinkIcon")
            icon_label.setFixedSize(CONTROL_SIZE.about_icon, CONTROL_SIZE.about_icon)
            if family == "lucide":
                icon = self._lucide_icon(icon_name, color_override=link_color)
            else:
                icon = simple_icon(icon_name, link_color, size=CONTROL_SIZE.about_icon, device_pixel_ratio=self.devicePixelRatioF())
            icon_label.setPixmap(icon.pixmap(16, 16))
            item_layout.addWidget(icon_label)
            label = links(link(url, translate(title)))
            label.setWordWrap(False)
            item_layout.addWidget(label)
            social_row.addWidget(item)
        social_row.addStretch(1)
        layout.addLayout(social_row)
        dialog.setFixedWidth(max(520, social_row.sizeHint().width() + 2 * (DIALOG.compact_padding + DIALOG.compact_border)))
        heading = QLabel(translate("Local models and licenses"))
        heading.setObjectName("aboutSection")
        heading.setFont(self.conversations_toggle.font())
        layout.addSpacing(32)
        layout.addWidget(heading)
        layout.addSpacing(12)
        layout.addWidget(
            links(
                translate(
                    "{model} - Apple AMLR, non-commercial research (when installed).",
                    model=link(
                        DEKHO_MODEL_URL, "Dekho UI CLIP"
                    ),
                )
            )
        )
        layout.addSpacing(8)
        layout.addWidget(
            links(
                translate(
                    "{model} - Apache 2.0 (startup readiness).",
                    model=link(
                        READINESS_MODEL_URL,
                        "MobileNet V4 Small",
                    ),
                )
            )
        )
        layout.addSpacing(8)
        layout.addWidget(
            links(
                translate(
                    "{model} - AGPL-3.0 (UI element detection).",
                    model=link(
                        UI_TAG_MODEL_URL, "UI-TAG"
                    ),
                )
            )
        )
        layout.addSpacing(16)
        note = QLabel(
            translate(
                "Model availability depends on your installed files and settings. "
                "See the model pages and notices for full terms."
            )
        )
        note.setObjectName("aboutMuted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addSpacing(24)
        footer = QHBoxLayout()
        notices = QPushButton(translate("Third-party notices"))
        notices.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(
                    str(Path(__file__).resolve().parent.parent / "THIRD_PARTY_NOTICES.md")
                )
            )
        )
        footer.addWidget(notices)
        footer.addStretch(1)
        layout.addLayout(footer)
        for label in dialog.findChildren(QLabel):
            label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        return dialog

    def _toggle_maximize(self) -> None:
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def _toggle_sidebar(self) -> None:
        if self._page_stack.currentWidget() is not self._workspace_page:
            return
        sidebar = self._workspace_sidebar
        sidebar.setVisible(sidebar.isHidden())
        self._apply_appearance()
        self._refresh_sidebar_tooltip()

    def _refresh_sidebar_tooltip(self) -> None:
        label = translate(
            "Expand sidebar" if self._workspace_sidebar.isHidden() else "Collapse sidebar"
        )
        self._title_bar.sidebar_button.setAccessibleName(label)
        self._tooltip_controller.update_tooltip(self._title_bar.sidebar_button, label, "Ctrl+B")

    def _update_sidebar_control(self, _index=None) -> None:
        in_settings = (
            self._settings_page is not None
            and self._page_stack.currentWidget() is self._settings_page
        )
        self._title_bar.sidebar_button.setVisible(not in_settings)
        self._sidebar_toggle_action.setEnabled(not in_settings)
        self._refresh_sidebar_tooltip()
        if in_settings:
            self._settings_page._settings_sidebar.show()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._place_resize_grips()
            if hasattr(self, "_dark"):
                self._apply_appearance()
            if sys.platform == "win32" and getattr(self, "_acrylic_hwnd", None):
                QTimer.singleShot(0, self._refresh_acrylic_backdrop)

    @staticmethod
    def _resize_hit_test(x: int, y: int, width: int, height: int, border: int) -> int:
        """Return the Windows resize hit-test value for a point on the frame."""
        if not (0 <= x < width and 0 <= y < height):
            return 0
        left, right = 0 <= x < border, width - border <= x < width
        top, bottom = 0 <= y < border, height - border <= y < height
        if top:
            return 13 if left else 14 if right else 12
        if bottom:
            return 16 if left else 17 if right else 15
        return 10 if left else 11 if right else 0

    def _snap_title_hit_test(self, local: QPoint) -> int:
        """Identify only the native maximize button and unused title-bar area."""
        maximize = self._title_bar.controls[1][0]
        if maximize.isVisible() and maximize.rect().contains(maximize.mapFrom(self, local)):
            return 9  # HTMAXBUTTON
        title_point = self._title_bar.mapFrom(self, local)
        if (
            self._title_bar.rect().contains(title_point)
            and self._title_bar.childAt(title_point) is None
        ):
            return 2  # HTCAPTION
        return 0

    def _set_maximize_native_hover(self, hovered: bool) -> None:
        button = self._title_bar.controls[1][0]
        if bool(button.property("nativeHover")) == hovered:
            return
        button.setProperty("nativeHover", hovered)
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()

    def _handle_native_maximize_mouse(self, message: int, hit: int) -> bool:
        """Handle caption clicks while leaving Windows Snap hover intact."""
        from desktop_agent.platform.windows.window_chrome import (
            capture_caption_pointer, release_caption_pointer,
        )

        button = self._title_bar.controls[1][0]
        if message == 0x00A1 and hit == 9:  # WM_NCLBUTTONDOWN, HTMAXBUTTON
            if not capture_caption_pointer(int(self.winId())):
                return False
            button.setDown(True)
            return True
        if message in (0x00A2, 0x0202) and button.isDown():
            # Capture can turn the release into a client-area WM_LBUTTONUP.
            inside = button.rect().contains(button.mapFromGlobal(QCursor.pos()))
            button.setDown(False)
            release_caption_pointer()
            if inside:
                self._toggle_maximize()
            return True
        if message in (0x001F, 0x0215) and button.isDown():  # cancel or capture lost
            button.setDown(False)
        return False

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32":
            try:
                msg = ctypes.cast(int(message), ctypes.POINTER(wintypes.MSG)).contents
                if msg.message == 0x0231:  # WM_ENTERSIZEMOVE
                    self._system_moving = True
                    self.repaint()
                elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                    self._system_moving = False
                    QTimer.singleShot(0, self._refresh_acrylic_backdrop)
                elif msg.message in (0x001A, 0x031E):  # Settings or DWM composition changed.
                    QTimer.singleShot(0, self._refresh_acrylic_backdrop)
                if self._native_snap_enabled and msg.message == 0x0083:  # WM_NCCALCSIZE
                    return True, 0
                if self._native_snap_enabled and msg.message in (0x00A0, 0x02A2):
                    # The maximize button receives non-client mouse messages so
                    # Windows can show Snap Layouts; maintain Qt hover styling.
                    hovered = msg.message == 0x00A0 and msg.wParam == 9
                    self._set_maximize_native_hover(hovered)
                    if hovered:
                        from desktop_agent.platform.windows.window_chrome import (
                            track_nonclient_mouse_leave,
                        )

                        track_nonclient_mouse_leave(int(self.winId()))
                if (
                    self._native_snap_enabled
                    and msg.message in (0x00A1, 0x00A2, 0x0202, 0x001F, 0x0215)
                    and self._handle_native_maximize_mouse(msg.message, msg.wParam)
                ):
                    return True, 0
                if msg.message == 0x0084:  # WM_NCHITTEST
                    rect = wintypes.RECT()
                    if ctypes.windll.user32.GetWindowRect(
                        wintypes.HWND(int(self.winId())), ctypes.byref(rect)
                    ):
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value - rect.left
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value - rect.top
                        width, height = rect.right - rect.left, rect.bottom - rect.top
                        hit = (
                            self._resize_hit_test(
                                x,
                                y,
                                width,
                                height,
                                max(5, round(5 * self.devicePixelRatioF())),
                            )
                            if not self.isMaximized() and not self.isFullScreen()
                            else 0
                        )
                        if hit:
                            return True, hit
                        if self._native_snap_enabled and width > 0 and height > 0:
                            local = QPoint(
                                round(x * self.width() / width), round(y * self.height() / height)
                            )
                            hit = self._snap_title_hit_test(local)
                            if hit:
                                return True, hit
            except (AttributeError, OSError, TypeError, ValueError):
                pass
        return super().nativeEvent(event_type, message)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.isMaximized():
            pos = event.position()
            edges = Qt.Edge(0)
            if pos.x() < 6:
                edges |= Qt.Edge.LeftEdge
            elif pos.x() >= self.width() - 6:
                edges |= Qt.Edge.RightEdge
            if pos.y() < 6:
                edges |= Qt.Edge.TopEdge
            elif pos.y() >= self.height() - 6:
                edges |= Qt.Edge.BottomEdge
            if edges and self.windowHandle():
                self.windowHandle().startSystemResize(edges)
                event.accept()
                return
        super().mousePressEvent(event)

    def set_busy_behavior_provider(self, provider) -> None:
        self._busy_behavior_provider = provider

    def _show_approval_menu(self) -> None:
        if self.approval_menu.isVisible():
            self.approval_menu.close()
        else:
            self.approval_menu.open_at(self.approval_mode_button, above=True)

    def set_approval_mode(self, mode: str) -> None:
        if mode not in {"ask", "autonomous"}:
            return
        self._approval_mode = mode
        full_access = mode == "autonomous" or self._session_approval
        self.approval_mode_button.setStyleSheet(
            f"QPushButton#approvalModeButton {{ color: {feature_color('warning', self._dark)}; }}" if full_access else ""
        )
        self.approval_mode_button.setText(translate(
            "Full access for this session" if self._session_approval and mode == "ask"
            else "Ask for approval" if mode == "ask" else "Full access"
        ))
        icon_size = round(16 * self._ui_zoom)
        icon_gap = round(4 * self._ui_zoom)
        ratio = self.devicePixelRatioF()
        padded_icon = QPixmap(round((icon_size + icon_gap) * ratio), round(icon_size * ratio))
        padded_icon.setDevicePixelRatio(ratio)
        padded_icon.fill(Qt.GlobalColor.transparent)
        painter = QPainter(padded_icon)
        self._lucide_icon(
            "shield-check" if full_access else "hand-palm",
            muted=not full_access,
            color_override=feature_color("warning", self._dark) if full_access else None,
        ).paint(painter, 0, 0, icon_size, icon_size)
        painter.end()
        self.approval_mode_button.setIcon(QIcon(padded_icon))
        self.approval_mode_button.setIconSize(QSize(icon_size + icon_gap, icon_size))
        self.approval_menu.configure(mode, self._dark, zoom=self._ui_zoom)

    def set_microphone_available(self, available: bool) -> None:
        self._microphone_available = available
        self.refresh_activation_gesture()

    def show_microphone_error(self, message, devices, selected, on_select) -> None:
        """Show a microphone error and input choices next to the composer."""
        if self._hidden_to_tray or not self.isVisible():
            return
        if self._settings_page is not None and self._page_stack.currentWidget() is self._settings_page:
            self._in_app_toast.show_message(translate("Microphone unavailable"), dark=self._dark)
            return
        menu = _DiagnosticsMenu(self)
        menu.setObjectName("responseDiagnosticsMenu")
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.setStyleSheet(self.styleSheet())
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(SPACING.compact, SPACING.compact, SPACING.compact, SPACING.compact)
        layout.setSpacing(SPACING.related)
        title = QLabel(translate("Microphone unavailable"))
        title.setStyleSheet(f"color: {feature_color('danger', self._dark)}; background: transparent; font-weight: {TYPE.semibold}; padding: 0;")
        layout.addWidget(title)
        detail = QLabel(translate("Couldn’t open microphone. Choose another input."))
        detail.setWordWrap(True)
        detail.setStyleSheet(f"color: {theme_for(self._dark).muted}; background: transparent; padding: 0;")
        layout.addWidget(detail)
        list_surface = _MicrophoneListSurface()
        list_layout = QVBoxLayout(list_surface)
        list_layout.setContentsMargins(SPACING.related, SPACING.related, SPACING.related, SPACING.related)
        list_layout.setSpacing(0)
        scroll = QScrollArea()
        scroll.setObjectName("microphonePickerScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMaximumHeight(round(CONTROL_SIZE.microphone_picker_list_height * self._ui_zoom))
        scroll.setStyleSheet("QScrollArea#microphonePickerScroll, QScrollArea#microphonePickerScroll > QWidget { background: transparent; border: none; }")
        scroll_body = QWidget()
        scroll_body.setObjectName("microphonePickerListBody")
        scroll_body.setStyleSheet("QWidget#microphonePickerListBody { background: transparent; }")
        scroll_layout = QVBoxLayout(scroll_body)
        scroll_layout.setContentsMargins(0, 0, 0, 0)
        scroll_layout.setSpacing(SPACING.micro)
        theme = theme_for(self._dark)
        content_width = min(round(360 * self._ui_zoom), max(200, self.composer_stack.width()))
        text_width = max(100, content_width - 2 * SPACING.compact - 2 * SPACING.related - 50)
        for label, device_index in devices:
            button = QPushButton()
            button.setObjectName("microphonePickerOption")
            text_height = button.fontMetrics().boundingRect(
                QRect(0, 0, text_width, 1000), Qt.TextFlag.TextWordWrap, label
            ).height()
            button.setFixedHeight(max(
                round(CONTROL_SIZE.microphone_picker_row_height * self._ui_zoom),
                text_height + 2 * SPACING.related + 6,
            ))
            button.setAccessibleName(label)
            button.setToolTip(label)
            button_layout = QHBoxLayout(button)
            button_layout.setContentsMargins(SPACING.compact, SPACING.related, SPACING.compact, SPACING.related)
            button_layout.setSpacing(SPACING.compact)
            name = QLabel(label)
            name.setWordWrap(True)
            name.setStyleSheet(f"background: transparent; color: {theme.text if device_index == selected else theme.muted};")
            button_layout.addWidget(name, 1)
            if device_index == selected:
                tick = QLabel()
                tick.setPixmap(self._lucide_icon("check").pixmap(16, 16))
                button_layout.addWidget(tick)
            button.clicked.connect(lambda _checked=False, value=device_index: (on_select(value), menu.close()))
            scroll_layout.addWidget(button)
        scroll_layout.addStretch(1)
        scroll.setWidget(scroll_body)
        list_layout.addWidget(scroll)
        layout.addWidget(list_surface)
        content.setFixedWidth(content_width)
        action = QWidgetAction(menu)
        action.setDefaultWidget(content)
        menu.addAction(action)
        menu.adjustSize()
        anchor = self.microphone_button.mapToGlobal(QPoint(0, 0))
        screen = QGuiApplication.screenAt(anchor) or self.screen()
        bounds = screen.availableGeometry()
        composer_right = self.composer_stack.mapToGlobal(QPoint(self.composer_stack.width(), 0)).x()
        x = max(bounds.left(), min(composer_right - menu.sizeHint().width(), bounds.right() - menu.sizeHint().width() + 1))
        y = max(bounds.top(), anchor.y() - menu.sizeHint().height() - 6)
        menu.popup(QPoint(x, y))

    def show_voice_capture(self) -> bool:
        """Show the composer unless the user has hidden Munshi in the tray."""
        self.voice_waveform.reset()
        if self._hidden_to_tray:
            self._voice_window_previous = None
            return False
        self._voice_window_previous = (self.isVisible(), self.isMinimized(), self.isActiveWindow())
        self.show_workspace()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        return True

    def dismiss_voice_capture(self) -> None:
        previous, self._voice_window_previous = self._voice_window_previous, None
        if previous is None:
            return
        was_visible, was_minimized, was_active = previous
        if not was_visible:
            self.hide()
        elif was_minimized:
            self.showMinimized()
        elif not was_active:
            self.lower()

    def set_voice_level(self, level: float) -> None:
        if self._recording and not self._finishing_recording:
            self.voice_waveform.set_level(level)

    def set_voice_transcript(self, text: str) -> None:
        """Update only the dictation text that the user has left untouched."""
        if self._recording or self._finishing_recording:
            self.request_input.update_dictation(text)

    def finish_voice_transcript(self, text: str) -> None:
        self.request_input.update_dictation(text)
        self.request_input.end_dictation(keep=True)

    def _on_microphone_button_clicked(self) -> None:
        if self._recording:
            self.finish_recording_requested.emit()
        elif not (self._task_active or self._stopping or self._finishing_recording):
            self.microphone_requested.emit()

    def _send_button_stops_task(self) -> bool:
        return self._stopping or (
            self._task_active and not self.request_input.toPlainText().strip()
        )

    def _on_send_button_clicked(self) -> None:
        if self._stopping:
            return
        if self._send_button_stops_task():
            self.stop_requested.emit()
        else:
            self._queue_request()

    def _advance_transcription_spinner(self) -> None:
        self._transcription_spinner_angle = (self._transcription_spinner_angle + 30) % 360
        self._paint_composer_spinner()

    def _paint_composer_spinner(self) -> None:
        size = round(18 * self._ui_zoom)
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(theme_for(self._dark).muted))
        pen.setWidthF(max(1.5, 2 * self._ui_zoom))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        inset = max(2.0, 3 * self._ui_zoom)
        painter.drawArc(QRectF(inset, inset, size - 2 * inset, size - 2 * inset),
                        -self._transcription_spinner_angle * 16, 250 * 16)
        painter.end()
        button = self.queue_button if self._stopping else self.microphone_button
        button.setIcon(QIcon(pixmap))
        button.setIconSize(QSize(size, size))

    def _refresh_microphone_button(self) -> None:
        recording = self._recording and not self._finishing_recording
        can_start = self._microphone_available and not (self._task_active or self._stopping)
        self.microphone_button.setObjectName("stopRequestButton" if recording else "microphoneButton")
        if self._finishing_recording:
            description = "Finishing recording"
        elif recording:
            description = "Stop recording and process"
        else:
            description = (
                "Start voice request"
                if self._microphone_available
                else "Microphone capture is unavailable"
            )
        description = translate(description)
        self.microphone_button.setAccessibleName(description)
        self._tooltip_controller.update_tooltip(
            self.microphone_button,
            description,
            self._activation_gesture_label() if can_start and not recording else "",
        )
        self.microphone_button.setEnabled(
            not self._finishing_recording and not self._stopping and (recording or can_start)
        )
        if self._microphone_available and not self._finishing_recording and (recording or can_start):
            marker = "__MUNSHI_KEY__"
            self.microphone_button.setAccessibleDescription(". ".join(
                f"{action}: {hint.replace(marker, key)}"
                for action, hint, key in self._microphone_shortcut_rows(marker)
            ))
        theme = theme_for(self._dark)
        self.microphone_button.setIcon(
            self._lucide_icon("stop-fill" if recording else "microphone", color_override=theme.panel if recording else None)
        )
        icon_size = round((12 if recording else 18) * self._ui_zoom)
        self.microphone_button.setIconSize(QSize(icon_size, icon_size))
        self.microphone_button.style().unpolish(self.microphone_button)
        self.microphone_button.style().polish(self.microphone_button)

    def _refresh_send_button(self) -> None:
        button = self.queue_button
        stop_mode = self._send_button_stops_task()
        object_name = "stopRequestButton" if stop_mode else "sendRequestButton"
        if button.objectName() != object_name:
            button.setObjectName(object_name)
            button.style().unpolish(button)
            button.style().polish(button)
        description = translate(
            "Stopping current task" if self._stopping else "Stop current task" if stop_mode else "Send message"
        )
        if button.accessibleName() != description:
            button.setAccessibleName(description)
            self._tooltip_controller.update_tooltip(button, description)
        button.setEnabled(not (self._stopping or self._finishing_recording))
        if not self._stopping:
            icon_size = round((12 if stop_mode else 18) * self._ui_zoom)
            button.setIconSize(QSize(icon_size, icon_size))
            if stop_mode:
                button.setIcon(self._lucide_icon("stop-fill", color_override=theme_for(self._dark).panel))
        button.update()

    def _refresh_composer_buttons(self) -> None:
        self._refresh_microphone_button()
        self._refresh_send_button()
        spinning = self._finishing_recording or self._stopping
        if spinning:
            self._paint_composer_spinner()
        if spinning and not reduce_motion():
            if not self._transcription_spinner_timer.isActive():
                self._transcription_spinner_timer.start()
        else:
            self._transcription_spinner_timer.stop()

    def set_activation_gesture_provider(self, provider) -> None:
        self._activation_gesture_provider = provider
        self.refresh_activation_gesture()

    def refresh_activation_gesture(self, *_args) -> None:
        self._refresh_composer_buttons()
        hint = self._empty_activation_hint
        if hint is not None and isValid(hint):
            hint.set_gesture(self._activation_gesture_provider(), self._microphone_available)

    def _microphone_shortcut_rows(self, marker: str) -> tuple[tuple[str, str, str], ...]:
        gesture = self._activation_gesture_provider()
        template = {"double-left-ctrl": "Double-tap {key}", "hold-left-ctrl": "Hold {key}"}.get(gesture)
        if template:
            hint = translate(template, key=marker)
            key = translate("Left Ctrl")
            return tuple(
                (translate(action), hint, key)
                for action in ("mic.start", "mic.stop", "mic.send")
            )
        return (
            (translate("mic.start"), translate("mic.click_start"), ""),
            (translate("mic.stop"), translate("mic.click_stop"), ""),
            (translate("mic.send"), marker, translate("mic.enter")),
        )

    def _activation_gesture_label(self) -> str:
        gesture = self._activation_gesture_provider()
        source = {"double-left-ctrl": "Double-tap Left Ctrl", "hold-left-ctrl": "Hold Left Ctrl"}.get(gesture)
        return translate(source) if source else ""

    def set_request_usage_provider(self, provider) -> None:
        self._request_usage_provider = provider

    def set_task_active(
        self,
        active: bool,
        stopping: bool = False,
        *,
        recording: bool = False,
        finishing_recording: bool = False,
    ) -> None:
        if recording and not self._recording:
            self.request_input.begin_dictation()
        elif not recording and not finishing_recording:
            if self._recording or self._finishing_recording:
                self.request_input.end_dictation(keep=self._finishing_recording)
        self._task_active = active and not stopping
        self._stopping = stopping
        self._recording = recording
        self._finishing_recording = finishing_recording
        self.request_input.set_transcribing(finishing_recording)
        self.voice_waveform._dark = self._dark
        showing_waveform = recording and not finishing_recording
        self.composer_stack.set_recording(showing_waveform)
        self.voice_waveform.setVisible(showing_waveform)
        self.approval_mode_button.setVisible(not showing_waveform)
        self.model_selector_button.setVisible(not showing_waveform)
        self.screen_area_button.setVisible(not showing_waveform)
        self.request_input.setVisible(True)
        self.queue_button.setVisible(not recording)
        self._composer_action_row.setStretch(1, 1 if showing_waveform else 0)
        self._composer_action_row.setStretch(2, 0 if showing_waveform else 1)
        self.composer_stack.composer.layout().invalidate()
        self._refresh_composer_buttons()
        self.set_pending_requests(self._pending_requests)

    def set_screen_area_selected(self, selected: bool) -> None:
        self._screen_area_selected = selected
        self._refresh_screen_area_button()

    def _refresh_screen_area_button(self) -> None:
        selected = getattr(self, "_screen_area_selected", False)
        label = translate("Remove selected area") if selected else translate("Select screen area")
        self.screen_area_button.setAccessibleName(label)
        self._tooltip_controller.update_tooltip(self.screen_area_button, label)
        icon = "check" if selected else "scan"
        self.screen_area_button.set_tertiary_icons(
            self._lucide_icon(icon, muted=not selected), self._lucide_icon(icon)
        )
        size = round(CONTROL_SIZE.composer_button * self._ui_zoom)
        self.screen_area_button.setFixedSize(size, size)
        self.screen_area_button.setIconSize(QSize(round(18 * self._ui_zoom), round(18 * self._ui_zoom)))

    def show_screen_area_error(self) -> None:
        self._in_app_toast.show_message(
            translate("Could not capture that area. Select an area inside one app window."),
            dark=self._dark,
        )

    def show_selected_area_queue_notice(self) -> None:
        self._in_app_toast.show_message(
            translate("Messages with a selected area stay in the queue."), dark=self._dark
        )

    def set_pending_requests(self, requests) -> None:
        self._pending_requests = list(requests)
        while self.queue_layout.count():
            widget = self.queue_layout.takeAt(0).widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        for request_id, text in self._pending_requests:
            row = QWidget()
            row.setObjectName("queueRow")
            row.setFixedHeight(round(WINDOW.queue_row_height * self._ui_zoom))
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            queue_icon = QLabel()
            queue_icon.setPixmap(
                self._lucide_icon("list-plus", muted=True).pixmap(
                    round(16 * self._ui_zoom), round(16 * self._ui_zoom)
                )
            )
            row_layout.addWidget(queue_icon)
            label = _ElidedLabel(text.replace("\n", " "))
            label.setObjectName("queueText")
            row_layout.addWidget(label, 1)
            for icon, tip, callback, enabled in (
                (
                    "arrow-elbow-down-right",
                    "Steer current task",
                    lambda _checked=False, ident=request_id: self.queued_request_steered.emit(
                        ident
                    ),
                    self._task_active,
                ),
                (
                    "trash",
                    "Delete queued message",
                    lambda _checked=False, ident=request_id: self.queued_request_deleted.emit(
                        ident
                    ),
                    True,
                ),
            ):
                button = QPushButton(translate("Steer") if icon == "arrow-elbow-down-right" else "")
                button.setObjectName("queueAction")
                button.setAccessibleName(translate(tip))
                if icon == "arrow-elbow-down-right":
                    self._tooltip_controller.register(button, translate("Steer"))
                else:
                    button.setToolTip(translate(tip))
                button.setEnabled(enabled)
                button.setFixedSize(
                    round((76 if icon == "arrow-elbow-down-right" else 30) * self._ui_zoom),
                    round(30 * self._ui_zoom),
                )
                button.setIcon(self._lucide_icon(icon, muted=True))
                button.setIconSize(QSize(round(18 * self._ui_zoom), round(18 * self._ui_zoom)))
                button.clicked.connect(callback)
                row_layout.addWidget(button)
            more = QPushButton()
            more.setObjectName("queueAction")
            more.setAccessibleName(translate("More queued message options"))
            more.setToolTip(translate("More options"))
            more.setFixedSize(round(CONTROL_SIZE.overflow_button * self._ui_zoom), round(CONTROL_SIZE.overflow_button * self._ui_zoom))
            more.setIconSize(QSize(round(18 * self._ui_zoom), round(18 * self._ui_zoom)))
            more.setIcon(self._lucide_icon("dots-three", muted=True))
            menu = QMenu(more)
            edit = menu.addAction(
                self._lucide_icon("pencil-simple"), translate("Edit message")
            )
            edit.triggered.connect(
                lambda _checked=False, ident=request_id, value=text: self._edit_queued(ident, value)
            )
            more.setMenu(menu)
            row_layout.addWidget(more)
            self.queue_layout.addWidget(row)
        self.composer_stack.update_stack(len(self._pending_requests))

    def _lucide_icon(
        self,
        name: str,
        *,
        muted: bool = False,
        color_override: str | None = None,
    ) -> QIcon:
        color = color_override or (
            feature_color("metadata", self._dark) if muted else theme_for(self._dark).text
        )
        return lucide_icon(name, color)

    def _edit_queued(self, request_id: str, text: str) -> None:
        updated, accepted = edit_dialog_text(
            self, translate("Edit queued message"), translate("Message"), text
        )
        if accepted and updated.strip() and len(updated) <= MAX_REQUEST_CHARACTERS:
            self.queued_request_edited.emit(request_id, updated)

    def _refresh_wordmark(self) -> None:
        theme = theme_for(self._dark)
        color = QColor(theme.sidebar_text)
        self.brand_container.mascot.set_body_color(QColor(theme.sidebar_text if self._dark else WHITE))
        self.brand_label.setPixmap(
            render_sidebar_wordmark(
                QSize(150, 32),
                self.devicePixelRatioF(),
                color,
            )
        )

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange and hasattr(self, "_dark"):
            self._refresh_wordmark()
        return result

    def show_answer(self, result: VoiceAnswer) -> None:
        """Update the response window and show it without blocking the app loop."""
        self._apply_appearance()
        settings_open = self._settings_page is not None and self._page_stack.currentWidget() is self._settings_page
        self.setWindowTitle(PRODUCT_NAME)
        request_label = (
            translate("answer.request_text")
            if result.input_mode == "text"
            else translate("answer.heard")
        )
        self.transcript_label.setText(f"{request_label}: {result.transcript}")
        self.transcript_label.show()
        self.answer_text.setPlainText(translate(result.answer))
        if self._conversation_history is not None:
            if self._refresh_conversations() and not result.history_error:
                self._display_current_conversation()
        if result.history_error:
            self._render_messages(
                (
                    ("user", result.transcript),
                    ("assistant", result.answer),
                    ("assistant", result.history_error),
                )
            )
        elif self._conversation_history is None:
            self._render_messages((("user", result.transcript), ("assistant", result.answer)))
        if self._latest_assistant_message is not None:
            self._latest_assistant_message._diagnostics_record["diagnostics_directory"] = result.diagnostics_directory
            if result.needs_clarification and result.clarification_options:
                self._add_clarification_options(self._latest_assistant_message, result.clarification_options)
        self._set_diagnostics_directory(result.diagnostics_directory)
        if settings_open:
            return
        if self._hidden_to_tray:
            return
        self.show()
        self.workspace_presented.emit()
        self.raise_()
        self.activateWindow()

    def _add_clarification_options(self, response, options) -> None:
        choices = QWidget(response)
        layout = WrappingButtonLayout()
        layout.setContentsMargins(0, SPACING.related, 0, 0)
        choices.setLayout(layout)
        for option in options:
            button = SettingsButton(option)
            button.clicked.connect(lambda _checked=False, text=option: self._submit_clarification(text))
            layout.addWidget(button)
        response.layout().addWidget(choices)

    def _submit_clarification(self, text: str) -> None:
        self.request_input.setPlainText(text)
        self._queue_request()

    def show_conversations(self) -> None:
        self._hidden_to_tray = False
        self._apply_appearance()
        self.show_workspace()
        if self._refresh_conversations():
            self._display_current_conversation()
        self.show()
        self.workspace_presented.emit()
        self.raise_()
        self.activateWindow()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if sys.platform == "win32":
            hwnd = int(self.winId())
            if not self._native_snap_enabled or self._native_snap_hwnd != hwnd:
                from desktop_agent.platform.windows.window_chrome import enable_snap_frame

                self._native_snap_enabled = True
                self._native_snap_enabled = enable_snap_frame(hwnd)
                self._native_snap_hwnd = hwnd if self._native_snap_enabled else None
            from desktop_agent.platform.windows.window_backdrop import (
                prefer_rounded_corners, set_title_bar_appearance,
            )

            prefer_rounded_corners(hwnd)

            set_title_bar_appearance(
                int(self.winId()),
                dark=self._dark,
                caption_color=theme_for(self._dark).sidebar,
            )
            if self._acrylic_hwnd != hwnd:
                self._acrylic_hwnd = hwnd
            self._refresh_acrylic_backdrop()

    def _refresh_acrylic_backdrop(self) -> None:
        if self._system_moving:
            return
        if sys.platform != "win32" or not self.isVisible() or self.isMinimized():
            return
        from desktop_agent.platform.windows.window_backdrop import (
            desktop_transparency_enabled, disable_accent_backdrop, enable_acrylic_backdrop,
        )

        hwnd = int(self.winId())
        enabled = desktop_transparency_enabled() and enable_acrylic_backdrop(
            hwnd, tint_color=theme_for(self._dark).sidebar, tint_alpha=ACRYLIC_TINT_ALPHA,
            allow_system_fallback=False,
        )
        if not enabled:
            disable_accent_backdrop(hwnd)
        if enabled != self._acrylic_enabled:
            self._acrylic_enabled = enabled
            self._apply_appearance()
            self._sync_settings_backdrop()
        self.update()

    def hideEvent(self, event) -> None:
        self._system_moving = False
        super().hideEvent(event)

    def _sync_settings_backdrop(self) -> None:
        if self._settings_page is None:
            return
        self._settings_page.centralWidget().setProperty("acrylicBackdrop", self._acrylic_enabled)
        self._settings_page._apply_appearance()

    def model_overrides(self) -> dict[str, str]:
        return self.model_selector_menu.overrides()

    def restore_model_overrides(self, overrides: object) -> None:
        self.model_selector_menu.restore_overrides(overrides)
        self._update_model_selector()

    def _update_model_selector(self) -> None:
        self.model_selector_button.setText(translate("Models") if self.model_overrides() else translate("Auto"))

    def set_settings_view(self, settings: QWidget) -> None:
        """Keep Settings in this window so switching views preserves its geometry."""
        settings.setParent(self._page_stack)
        settings.setWindowFlags(Qt.WindowType.Widget)
        self._settings_page = settings
        self._page_stack.addWidget(settings)
        self._sync_settings_backdrop()
        settings.set_ui_zoom(self._ui_zoom)
        settings.set_sidebar_item_height(self.settings_button.sizeHint().height())
        settings.appearance_combo.currentIndexChanged.connect(self._sync_appearance_choice)
        settings.appearance_combo.currentIndexChanged.connect(self._apply_appearance)
        self._sync_appearance_choice()

    def show_settings(self) -> None:
        if self._settings_page is not None:
            self._switch_page(self._settings_page)

    def show_workspace(self) -> None:
        if self._page_stack.currentWidget() is not self._workspace_page:
            self._switch_page(self._workspace_page)

    def _snapshot_key(self, page: QWidget) -> tuple:
        size = self._page_stack.size()
        return (page, size.width(), size.height(), self.devicePixelRatioF(),
                self._dark, self._ui_zoom, self._acrylic_enabled)

    def _switch_page(self, page: QWidget) -> None:
        if self._page_transition is not None:
            if self._transition_target is page:
                return
            self._page_transition.stop()
            self._finish_page_transition(self._page_transition, self._transition_overlay)
        if self._page_stack.currentWidget() is page:
            return
        previous = self._page_stack.currentWidget()
        if not self.isVisible() or previous is None or reduce_motion():
            self._page_stack.setCurrentWidget(page)
            return

        previous_key = self._snapshot_key(previous)
        outgoing = previous.grab()
        # Keep one image per page and discard stale sizes and themes.
        self._page_snapshot_cache = {
            key: value for key, value in self._page_snapshot_cache.items()
            if key[0] is not previous
        }
        self._page_snapshot_cache[previous_key] = outgoing
        incoming = self._page_snapshot_cache.get(self._snapshot_key(page))
        if incoming is None or incoming.isNull():
            page.resize(self._page_stack.size())
            incoming = page.grab()

        opening = page is self._settings_page
        main, settings = (outgoing, incoming) if opening else (incoming, outgoing)
        overlay = _PaneTransition(
            self._page_stack, main, settings,
            opening=opening, color=workspace_surfaces(self._dark)[0],
        )
        overlay.setGeometry(self._page_stack.rect())
        self._transition_overlay = overlay
        self._transition_target = page
        overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        overlay.show()
        overlay.raise_()
        animation = QVariantAnimation(self)
        animation.setDuration(PANE_TRANSITION_MS)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(overlay.set_progress)
        animation.finished.connect(lambda: self._finish_page_transition(animation, overlay))
        self._page_transition = animation
        animation.start()

    def _finish_page_transition(self, animation: QVariantAnimation, overlay: QWidget) -> None:
        if self._page_transition is not animation:
            return
        self._page_transition = None
        self._transition_overlay = None
        target, self._transition_target = self._transition_target, None
        if target is not None:
            self._page_stack.setCurrentWidget(target)
        if overlay is not None:
            overlay.hide()
            overlay.deleteLater()
        animation.deleteLater()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_resize_grips()
        if getattr(self, "_transition_overlay", None) is not None:
            self._transition_overlay.setGeometry(self._page_stack.rect())

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        background = QColor(workspace_surfaces(getattr(self, "_dark", True))[0])
        if self._acrylic_enabled and not self._system_moving:
            background.setAlpha(0)
        painter.setBrush(background)
        radius = 0 if self.isMaximized() or self.isFullScreen() else CORNERS.window
        painter.drawPath(_continuous_rect(QRectF(self.rect()), radius))

    def set_busy_guard(self, guard) -> None:
        self._busy_guard = guard

    def set_close_guard(self, guard) -> None:
        self._close_guard = guard

    def enable_system_tray(self, available) -> None:
        """Route ordinary window closes through the tray while the app is running."""
        self._tray_available = available

    def restore_from_tray(self) -> None:
        self._hidden_to_tray = False
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def close_for_exit(self) -> bool:
        """Run the existing shutdown guards for an explicit tray Exit."""
        self._exit_requested = True
        if self.close():
            return True
        self._exit_requested = False
        return False

    def closeEvent(self, event) -> None:
        if self._tray_available is not None and not self._exit_requested:
            if not self._tray_available():
                QMessageBox.warning(
                    self,
                    translate("System tray unavailable"),
                    translate(
                        "Munshi could not find a system tray. Keep the window open or "
                        "restore the Windows notification area before minimizing."
                    ),
                )
            else:
                self._hidden_to_tray = True
                self.hide()
            event.ignore()
            return
        if self._busy_guard():
            from desktop_agent.ui.busy_dialog import show_busy_dialog

            show_busy_dialog(self)
            event.ignore()
            return
        if not self._close_guard():
            event.ignore()
            return
        super().closeEvent(event)

    def _refresh_conversations(self) -> bool:
        if self._conversation_history is None:
            return True
        try:
            conversations = self._conversation_history.list_conversations()
            current = self._conversation_history.current_id()
            with QSignalBlocker(self.conversation_list):
                self.conversation_list.clear()
                for conversation_id, title, _ in conversations:
                    item = QListWidgetItem(title)
                    item.setData(Qt.ItemDataRole.UserRole, conversation_id)
                    self.conversation_list.addItem(item)
                    if conversation_id == current:
                        self.conversation_list.setCurrentItem(item)
                self.empty_conversations_label.setVisible(not conversations)
            return True
        except HistoryStorageError:
            self.empty_conversations_label.hide()
            self.show_notice("Conversation history", "Could not load conversations. Collapse and expand Conversations to retry.")
            return False

    def _display_current_conversation(self) -> None:
        if self._conversation_history is None:
            return
        try:
            messages = self._conversation_history.messages_with_timestamps(
                self._conversation_history.current_id()
            )
            self.delete_button.setVisible(bool(messages))
            item = self.conversation_list.currentItem()
            title = item.text() if messages and item else ""
            self.transcript_label.setText(title)
            self.transcript_label.setVisible(bool(title))
            self.answer_text.setPlainText(
                "\n\n".join(
                    f"{translate('You') if role == 'user' else PRODUCT_NAME}: {content}"
                    for role, content, _timestamp in messages
                )
            )
            self._render_messages(messages)
            self._set_diagnostics_directory(None)
        except HistoryStorageError:
            self.show_notice("Conversation history", "Could not load this conversation.")

    def _activity_conversation(self):
        if self._conversation_history is None:
            return "temporary"
        return self._conversation_history.current_id()

    def begin_activity(self, request_id: str, request_text: str | None = None, *, audio_wav: bytes | None = None) -> None:
        """Start a live request trace without changing the conversation database."""
        for conversation, records in self._activity_records.items():
            record = next((item for item in records if item["request_id"] == request_id), None)
            if record is not None:
                if audio_wav is not None:
                    record["voice_waveform"] = waveform_peaks(audio_wav)
                    self._refresh_live_voice(conversation)
                return
        messages = []
        try:
            if self._conversation_history is not None:
                conversation = self._conversation_history.ensure_current()
                messages = list(self._conversation_history.messages_with_timestamps(conversation))
            else:
                conversation = "temporary"
        except HistoryStorageError:
            conversation = "temporary"
        record = {
            "request_id": request_id,
            "position": len(messages),
            "events": [],
            "expanded": True,
            "completed": False,
            "started_at": monotonic(),
            "request_text": request_text,
            "voice_waveform": waveform_peaks(audio_wav) if audio_wav is not None else None,
        }
        self._activity_records.setdefault(conversation, []).append(record)
        if request_text:
            messages.append(("user", request_text, datetime.now().astimezone().isoformat()))
        self._render_messages(messages, activity_conversation=conversation)

    def _refresh_live_voice(self, conversation) -> None:
        if conversation != self._activity_conversation():
            return
        try:
            messages = list(self._conversation_history.messages_with_timestamps(conversation)) if self._conversation_history is not None else []
        except HistoryStorageError:
            messages = []
        self._render_messages(messages, activity_conversation=conversation)

    def update_live_voice_transcript(self, request_id: str, transcript: str) -> None:
        if not transcript.strip():
            return
        for conversation, records in self._activity_records.items():
            record = next((item for item in records if item["request_id"] == request_id), None)
            if record is not None:
                if record.get("request_text") != transcript:
                    record["request_text"] = transcript
                    self._refresh_live_voice(conversation)
                return
        self.begin_activity(request_id, audio_wav=b"")
        self.update_live_voice_transcript(request_id, transcript)

    def discard_live_voice(self, request_id: str) -> None:
        for conversation, records in list(self._activity_records.items()):
            remaining = [record for record in records if record["request_id"] != request_id]
            if len(remaining) != len(records):
                if remaining:
                    self._activity_records[conversation] = remaining
                else:
                    del self._activity_records[conversation]
                self._refresh_live_voice(conversation)
                return

    def append_activity(self, request_id: str, payload: object) -> None:
        """Receive a completed model response or capture on the UI thread."""
        if not isinstance(payload, dict):
            return
        for conversation, records in self._activity_records.items():
            record = next((item for item in records if item["request_id"] == request_id), None)
            if record is not None:
                if payload.get("type") == "transcript":
                    transcript = payload.get("text")
                    if not isinstance(transcript, str) or not transcript.strip() or (record.get("request_text") and record.get("voice_waveform") is None):
                        return
                    record["request_text"] = transcript
                    if conversation == self._activity_conversation():
                        try:
                            messages = list(self._conversation_history.messages_with_timestamps(conversation)) if self._conversation_history is not None else []
                        except HistoryStorageError:
                            messages = []
                        self._render_messages(messages, activity_conversation=conversation)
                    return
                record["events"].append(payload)
                panel = self._activity_panels.get(request_id)
                if panel is not None and isValid(panel):
                    self._append_activity_row(panel._activity_content_layout, payload)
                    self._schedule_latest_scroll()
                return

    def show_approval_card(self, title: str, detail: str, decide) -> None:
        """Ask for one action inside the current conversation."""
        self.clear_approval_card()
        card = _ActivityResponseSurface(self._dark)
        card.setObjectName("inlineApprovalCard")
        card.setMaximumWidth(CONTROL_SIZE.approval_card_max_width)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(WINDOW.approval_card_horizontal, WINDOW.approval_card_vertical, WINDOW.approval_card_horizontal, WINDOW.approval_card_vertical)
        layout.setSpacing(WINDOW.approval_card_gap)
        heading = QLabel(translate("Approval needed"))
        heading.setObjectName("inlineApprovalHeading")
        heading.setStyleSheet(f"font-weight: {TYPE.semibold};")
        layout.addWidget(heading)
        action = QLabel(translate(title))
        action.setTextFormat(Qt.TextFormat.PlainText)
        action.setWordWrap(True)
        action.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        action.setStyleSheet(f"font-weight: {TYPE.semibold};")
        layout.addWidget(action)
        description = _SelectableLabel(detail)
        description.setTextFormat(Qt.TextFormat.PlainText)
        description.setWordWrap(True)
        description.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        description.setObjectName("inlineApprovalDetail")
        layout.addWidget(description)
        buttons = QHBoxLayout()
        buttons.setSpacing(SPACING.compact)
        deny = QPushButton(translate("Deny"))
        deny.setObjectName("denyApproval")
        allow = QPushButton(translate("Allow once"))
        allow.setObjectName("allowApproval")
        allow_session = QPushButton(translate("Allow all this session"))
        allow_session.setObjectName("allowApproval")
        deny.clicked.connect(lambda: decide(False))
        allow.clicked.connect(lambda: decide(True))
        allow_session.clicked.connect(lambda: decide("session"))
        buttons.addWidget(deny)
        buttons.addWidget(allow)
        buttons.addWidget(allow_session)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._approval_card = card
        self.message_layout.insertWidget(max(0, self.message_layout.count() - 1), card)
        card.show()
        self._schedule_latest_scroll()

    def clear_approval_card(self) -> None:
        card, self._approval_card = self._approval_card, None
        if card is not None and isValid(card):
            self.message_layout.removeWidget(card)
            card.hide()
            card.deleteLater()

    def _activity_panel(self, record) -> QWidget:
        panel = QWidget()
        panel.setObjectName("activityStream")
        layout = QVBoxLayout(panel)
        panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        layout.setContentsMargins(0, 0, WINDOW.message_text_horizontal, WINDOW.activity_bottom)
        layout.setSpacing(SPACING.activity_row_gap)
        heading = _ActivityToggle(self._activity_heading(record), record.get("expanded", True))
        layout.addWidget(heading, 0, Qt.AlignmentFlag.AlignLeft)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(WINDOW.activity_indent, 0, 0, 0)
        content_layout.setSpacing(SPACING.activity_row_gap)
        content.setVisible(heading.isChecked())
        layout.addWidget(content)

        def set_expanded(expanded):
            record["expanded"] = expanded
            content.setVisible(expanded)

        heading.toggled.connect(set_expanded)
        panel._activity_toggle = heading
        panel._activity_content_layout = content_layout
        for event in record["events"]:
            self._append_activity_row(content_layout, event, animate=False)
        self._activity_panels[record["request_id"]] = panel
        return panel

    @staticmethod
    def _activity_heading(record) -> str:
        if not record.get("completed") or "elapsed_seconds" not in record:
            return translate("Activity")
        seconds = max(0, int(record["elapsed_seconds"]))
        minutes, seconds = divmod(seconds, 60)
        duration = f"{minutes}m {seconds}s" if minutes else f"{seconds}s"
        return translate("Worked for {duration}", duration=duration)

    def finish_activity(self, request_id: str | None) -> None:
        """Keep proposed plans visible when their Activity stream completes."""
        if not request_id:
            return
        for records in self._activity_records.values():
            record = next((item for item in records if item["request_id"] == request_id), None)
            if record is not None:
                if record.get("completed"):
                    return
                record["completed"] = True
                record["elapsed_seconds"] = max(0, monotonic() - record.get("started_at", monotonic()))
                if self._request_usage_provider is not None:
                    try:
                        usage = self._request_usage_provider(request_id)
                    except (OSError, ValueError):
                        usage = None
                    if usage:
                        record["usage"] = usage
                        widget = record.get("_usage_widget")
                        if widget is not None and isValid(widget):
                            widget.set_usage(usage)
                has_plan = any(
                    event.get("type") == "model_response"
                    and proposed_plan_graph(event.get("tool_calls")) is not None
                    for event in record["events"]
                )
                if not has_plan:
                    record["expanded"] = False
                panel = self._activity_panels.get(request_id)
                if panel is not None and isValid(panel):
                    panel._activity_toggle.setText(self._activity_heading(record))
                    panel._activity_toggle.setAccessibleName(panel._activity_toggle.text())
                    panel._activity_toggle.updateGeometry()
                    if not has_plan:
                        panel._activity_toggle.setChecked(False)
                return

    def _append_activity_row(self, layout, payload: dict, *, animate=True) -> None:
        kind = payload.get("type")
        if kind == "companion_message":
            text = str(payload.get("text", "")).strip()
            if not text:
                return
            layout._last_screenshot_stack = None
            label = _ActivityLabel(text)
            label.setObjectName("messageRole")
            label.setIndent(WINDOW.message_text_horizontal)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            layout.addWidget(label)
        elif kind == "screenshot":
            path = payload.get("image_bytes") or payload.get("path")
            if not path:
                return
            filename = str(payload.get("filename", ""))
            match = re.search(r"display-(\d+)", filename, re.IGNORECASE)
            label = str(
                payload.get("label")
                or (
                    translate("Monitor {number}", number=int(match.group(1)))
                    if match
                    else translate("App")
                )
            )
            is_monitor = bool(match or re.fullmatch(r"Monitor\s+\d+", label, re.IGNORECASE))
            capture_options = {"monitor": is_monitor, "process_id": payload.get("process_id")}
            stack = getattr(layout, "_last_screenshot_stack", None)
            if stack is None:
                stack = ActivityScreenshotStack(self._lucide_icon, self._dark)
                if not stack.add_capture(path, label, animate=False, **capture_options):
                    stack.deleteLater()
                    return
                group = QWidget()
                group_layout = QVBoxLayout(group)
                group_layout.setContentsMargins(0, 0, 0, 0)
                group_layout.setSpacing(SPACING.activity_row_gap)
                heading_row = QHBoxLayout()
                heading_row.setContentsMargins(WINDOW.message_text_horizontal, 0, 0, 0)
                heading_row.setSpacing(SPACING.icon_gap)
                icon = QLabel()
                icon.setPixmap(self._lucide_icon("images", muted=True).pixmap(16, 16))
                heading_row.addWidget(icon)
                toggle = _ActivityToggle(translate("Viewed an image"), True)
                heading_row.addWidget(toggle)
                heading_row.addStretch(1)
                group_layout.addLayout(heading_row)
                branch = QWidget()
                branch.setObjectName("activityImageBranch")
                branch.setStyleSheet(f"QWidget#activityImageBranch {{ border-left: 1px solid {theme_for(self._dark).panel_border}; }}")
                branch_layout = QHBoxLayout(branch)
                branch_layout.setContentsMargins(
                    WINDOW.activity_indent + WINDOW.message_text_horizontal, 0, 0, 0
                )
                branch_layout.addWidget(stack, 0, Qt.AlignmentFlag.AlignLeft)
                branch_layout.addStretch(1)
                group_layout.addWidget(branch)
                toggle.toggled.connect(branch.setVisible)
                layout.addWidget(group)
                layout._last_screenshot_stack = stack
                layout._last_screenshot_toggle = toggle
                layout._screenshot_count = 1
            else:
                added = stack.add_capture(
                    path, label, animate=animate and not reduce_motion(), **capture_options
                )
                if added:
                    layout._screenshot_count += 1
                    layout._last_screenshot_toggle.setText(translate("Viewed {count} images", count=layout._screenshot_count))
        elif kind in {"model_response", "decision_response"}:
            raw_stage = re.sub(r"_[0-9a-f]{8,}(?:-\d+)?$", "", str(payload.get("stage", "model")))
            stage = translate("activity.stage." + raw_stage) if raw_stage in {"request_route", "planner_tool_filter", "request_planning", "conversation"} else raw_stage.replace("_", " ")
            if kind == "model_response":
                output = {
                    key: payload[key] for key in ("content", "tool_calls") if payload.get(key)
                }
                calls = payload.get("tool_calls")
                if isinstance(calls, list):
                    names = [
                        str(call.get("name", "")).replace("_", " ")
                        for call in calls
                        if isinstance(call, dict) and call.get("name")
                    ]
                    if names:
                        stage += " - " + ", ".join(names[:3])
            else:
                response = payload.get("response")
                if isinstance(response, dict):
                    output = {
                        key: response[key]
                        for key in ("answers", "results", "output")
                        if key in response
                    }
                    choices = response.get("choices")
                    if isinstance(choices, list):
                        output["choices"] = [
                            {
                                key: message[key]
                                for key in ("content", "tool_calls")
                                if key in message
                            }
                            for choice in choices
                            if isinstance(choice, dict)
                            if isinstance((message := choice.get("message")), dict)
                        ]
                else:
                    output = response
            if not output:
                return
            layout._last_screenshot_stack = None
            graph = proposed_plan_graph(payload.get("tool_calls")) if kind == "model_response" else None
            if graph is not None:
                plan_toggle = _ActivityToggle(translate("Proposed plan"), True)
                plan_content = QWidget()
                plan_layout = QVBoxLayout(plan_content)
                plan_layout.setContentsMargins(
                    WINDOW.activity_indent + WINDOW.message_text_horizontal,
                    SPACING.micro, 0, SPACING.related,
                )
                plan_layout.setSpacing(SPACING.activity_row_gap)
                note = _ActivityLabel(translate("Proposed paths may change; they are not proof of execution."))
                note.setObjectName("messageRole")
                note.setWordWrap(True)
                plan_layout.addWidget(note)
                plan_layout.addWidget(PlanGraphScroll(graph, self._dark))
                copy_plan = QPushButton(translate("activity.mermaid_diagram"))
                copy_plan.setIcon(self._lucide_icon("copy", muted=True))
                copy_plan.setObjectName("diagnosticsAction")
                def copy_mermaid(_checked=False, source=graph.mermaid()):
                    QApplication.clipboard().setText(source)
                    self._in_app_toast.show_message(translate("answer.copied"), dark=self._dark)
                copy_plan.clicked.connect(copy_mermaid)
                plan_layout.addWidget(copy_plan, 0, Qt.AlignmentFlag.AlignLeft)
                plan_toggle.toggled.connect(plan_content.setVisible)
                layout.addWidget(plan_toggle, 0, Qt.AlignmentFlag.AlignLeft)
                layout.addWidget(plan_content)
            text = (
                str(output["content"]) if isinstance(output, dict) and set(output) == {"content"}
                else _format_activity_output(output)
            )
            if kind == "decision_response" and isinstance(response, dict):
                answers = response.get("answers", {})
                lines = [str(response.get("model", ""))]
                if isinstance(answers, dict):
                    for question, answer in answers.items():
                        if not isinstance(answer, dict):
                            continue
                        choice = str(answer.get("choice", ""))
                        lines.append(translate("activity.decision_choice", question=question.replace("_", " "), choice=choice))
                        probabilities = answer.get("probabilities", {})
                        if isinstance(probabilities, dict):
                            for name, score in probabilities.items():
                                if type(score) in (int, float):
                                    lines.append(f"  {str(name).replace('_', ' ')}  {score:.1%}")
                text = "\n".join(lines)
            toggle = _ActivityToggle(
                translate("Model response - {stage}", stage=stage),
                False,
                leading_icon="git-branch" if kind == "decision_response" else None,
            )
            branch = QWidget()
            branch_layout = QVBoxLayout(branch)
            branch_layout.setContentsMargins(
                WINDOW.activity_indent + WINDOW.message_text_horizontal, 0, 0, 0
            )
            branch_layout.addWidget(_ActivityModelDetail(text))
            branch.hide()
            toggle.toggled.connect(branch.setVisible)
            layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(branch)
        elif kind == "event":
            event = payload.get("event")
            if event == "approval_requested":
                layout._last_screenshot_stack = None
                row = QWidget()
                row.setObjectName("activityPermission")
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(WINDOW.message_text_horizontal, 0, 0, 0)
                row_layout.setSpacing(SPACING.compact)
                icon = QLabel()
                size = round(16 * self._ui_zoom)
                icon.setPixmap(self._lucide_icon("hand-palm", muted=True).pixmap(size, size))
                label = _ActivityLabel(translate("Requested permission"))
                label.setObjectName("messageRole")
                row_layout.addWidget(icon)
                row_layout.addWidget(label)
                layout.addWidget(row, 0, Qt.AlignmentFlag.AlignLeft)
                return
            if event in {"request_planner_tool_completed", "visual_ocr_observation_completed"}:
                if payload.get("tool") not in {"recognize_window_text", "recognize_snapshot_text", "recognize_snapshots_text"} or payload.get("success") is False or payload.get("status") == "error":
                    return
                layout._last_screenshot_stack = None
                row = QWidget()
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(WINDOW.message_text_horizontal, 0, 0, 0)
                row_layout.setSpacing(SPACING.compact)
                icon = QLabel()
                icon.setPixmap(self._lucide_icon("scan-text", muted=True).pixmap(16, 16))
                label = _ActivityLabel(translate("Ran OCR on image"))
                label.setObjectName("messageRole")
                row_layout.addWidget(icon)
                row_layout.addWidget(label)
                row_layout.addStretch(1)
                layout.addWidget(row)
                return
            if event == "pointer_resumed":
                text = translate("activity.resumed")
            elif event == "planner_tool_choice_explained":
                text = str(payload.get("explanation", ""))
            elif event == "llm_call_started":
                text = translate("activity.using_model", model=payload.get("model_id", "the model"))
            elif event == "decision_call_started":
                text = translate("activity.using_decision_model", model=payload.get("model", ""))
            elif event == "llm_retry_scheduled":
                text = translate("Retrying the model request...")
            elif event == "llm_call_failed":
                text = translate("The model request failed.")
            else:
                return
            layout._last_screenshot_stack = None
            label = _ActivityLabel(text)
            label.setObjectName("messageRole")
            label.setIndent(WINDOW.message_text_horizontal)
            label.setWordWrap(True)
            icon_name = {
                "pointer_resumed": "play",
                "decision_call_started": "git-branch",
                "llm_retry_scheduled": "arrow-clockwise",
                "llm_call_failed": "x",
                "planner_tool_choice_explained": "arrow-elbow-down-right",
            }.get(event)
            if event == "llm_call_started":
                icon_name = model_icon_name(
                    payload.get("model_id") or "", payload.get("provider") or ""
                )
            if icon_name:
                row = QWidget()
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(WINDOW.message_text_horizontal, 0, 0, 0)
                row_layout.setSpacing(SPACING.icon_gap)
                icon = QLabel()
                icon.setPixmap(self._lucide_icon(icon_name, muted=True).pixmap(16, 16))
                row_layout.addWidget(icon)
                row_layout.addWidget(label, 1)
                layout.addWidget(row)
            else:
                layout.addWidget(label)

    def _render_messages(self, messages, *, activity_conversation=None) -> None:
        previous_scroll = self.message_scroll.verticalScrollBar().value()
        conversation = activity_conversation or self._activity_conversation()
        records = self._activity_records.get(conversation, [])
        messages = list(messages)
        for record in records:
            text = record.get("request_text")
            position = record["position"]
            if (text or record.get("voice_waveform") is not None) and (position >= len(messages) or tuple(messages[position][:2]) != ("user", text or "")):
                messages.insert(min(position, len(messages)), ("user", text or "", None))
        self._activity_panels.clear()
        self._latest_assistant_message = None
        self._empty_activation_hint = None
        while self.message_layout.count():
            item = self.message_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                if (
                    item.widget() is not self.diagnostics_container
                    and item.widget() is not self._approval_card
                ):
                    item.widget().deleteLater()
        if not messages and not records:
            self.message_layout.addStretch(1)
            heading = QLabel(translate("What can I help you do?"))
            heading.setObjectName("emptyTitle")
            heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.message_layout.addWidget(heading)
            self.message_layout.addSpacing(SPACING.compact)
            hint = _ActivationHint()
            hint.set_gesture(self._activation_gesture_provider(), self._microphone_available)
            self._empty_activation_hint = hint
            self.message_layout.addWidget(hint, 0, Qt.AlignmentFlag.AlignHCenter)
            self.message_layout.addSpacing(SPACING.standard)
            examples = _ExampleActions()
            examples.setObjectName("exampleActions")
            examples.setMaximumWidth(820)
            example_layout = WrappingButtonLayout(center_rows=True)
            examples.setLayout(example_layout)
            for title, request, icon in _EXAMPLE_ACTIONS:
                button = _ExampleButton(translate(title))
                button.setObjectName("exampleAction")
                button.setProperty("languageSource", title)
                button.setProperty("exampleIcon", icon)
                button.setIcon(self._lucide_icon(icon, muted=True))
                button.setIconSize(QSize(round(16 * self._ui_zoom), round(16 * self._ui_zoom)))
                button.clicked.connect(
                    lambda _checked=False, text=request: self._queue_example(text)
                )
                example_layout.addWidget(button)
            self.message_layout.addWidget(examples, 0, Qt.AlignmentFlag.AlignHCenter)
            if self._approval_card is not None and isValid(self._approval_card):
                self.message_layout.addWidget(self._approval_card)
                self._approval_card.show()
            self.message_layout.addStretch(1)
            return
        inserted = set()
        for index, message in enumerate(messages):
            matched_record = None
            role, content = message[:2]
            timestamp = message[2] if len(message) > 2 else None
            for record in records:
                if role == "assistant" and index == record["position"] + 1:
                    matched_record = record
                    self.message_layout.addWidget(self._activity_panel(record))
                    inserted.add(record["request_id"])
            row = QWidget()
            row.setObjectName("messageRow")
            row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            if role == "user":
                row_layout.addStretch(1)
            background = feature_color("user_message", self._dark)
            voice_record = next((record for record in records if role == "user" and record["position"] == index and record.get("voice_waveform") is not None and (record.get("request_text") or "") == content), None)
            foreground = feature_color("user_message_text", self._dark)
            if voice_record is not None:
                label = _VoiceMessageBubble(content, voice_record["voice_waveform"], background, foreground)
            else:
                label = _MessageBubble(content, background) if role == "user" else _SelectableLabel(content)
                label.setObjectName("userMessage" if role == "user" else "assistantMessage")
            if role == "user" and voice_record is None:
                label.setStyleSheet(
                    f"background: transparent; color: {foreground}; padding: {WINDOW.user_message_vertical}px {WINDOW.user_message_horizontal}px;"
                )
            if isinstance(label, QLabel):
                label.setTextFormat(Qt.TextFormat.PlainText)
                label.setWordWrap(True)
            if role != "user":
                label.setMaximumWidth(
                    min(680, max(150, self.fontMetrics().horizontalAdvance(content) + 40))
                )
            if role == "user":
                row_layout.addWidget(_UserMessage(self, label, content, timestamp))
            else:
                response = _AssistantMessage(label, self._dark, timestamp)
                self._latest_assistant_message = response
                response._diagnostics_record = matched_record if matched_record is not None else {}
                if timestamp and index > 0 and messages[index - 1][0] == "user":
                    response._diagnostics_record.setdefault("lookup", (messages[index - 1][1], content, timestamp))
                menu_button = _MessageActionButton(self, "dots-three", "More options", lambda: None)
                menu_button.clicked.connect(
                    lambda _checked=False, button=menu_button, record=response._diagnostics_record: self._open_response_diagnostics(button, record)
                )
                response.set_diagnostics_widget(menu_button)
                if matched_record is not None:
                    matched_record["_usage_widget"] = response
                    if matched_record.get("usage"):
                        response.set_usage(matched_record["usage"])
                row_layout.addWidget(response, 3)
            if role != "user":
                row_layout.addStretch(1)
            self.message_layout.addWidget(row)
            self.message_layout.addSpacing(SPACING.message_gap)
        for record in records:
            if record["request_id"] not in inserted:
                self.message_layout.addWidget(self._activity_panel(record))
        if self._approval_card is not None and isValid(self._approval_card):
            self.message_layout.addWidget(self._approval_card)
            self._approval_card.show()
        self.message_layout.addStretch(1)
        if self._follow_latest:
            self._schedule_latest_scroll()
        else:
            QTimer.singleShot(0, lambda: self._restore_message_scroll(previous_scroll))

    def _on_message_scroll_action(self, _action) -> None:
        self._on_message_scroll_position(self.message_scroll.verticalScrollBar().sliderPosition())

    def _on_message_scroll_position(self, position: int) -> None:
        bar = self.message_scroll.verticalScrollBar()
        self._follow_latest = position >= bar.maximum() - 2

    def _on_message_scroll_range(self, _minimum: int, _maximum: int) -> None:
        self._schedule_latest_scroll()

    def _schedule_latest_scroll(self) -> None:
        if self._follow_latest:
            QTimer.singleShot(0, self._scroll_to_latest)

    def _scroll_to_latest(self) -> None:
        if self._follow_latest:
            bar = self.message_scroll.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _restore_message_scroll(self, position: int) -> None:
        if not self._follow_latest:
            bar = self.message_scroll.verticalScrollBar()
            bar.setValue(min(position, bar.maximum()))

    def _select_conversation(self, current, _previous) -> None:
        if current is not None and self._conversation_history is not None:
            if self._busy_guard():
                self.show_notice(
                    "Request in progress",
                    "Wait for the current request to finish before switching conversations.",
                )
                self._refresh_conversations()
                return
            try:
                if self._conversation_history.select(current.data(Qt.ItemDataRole.UserRole)):
                    self._display_current_conversation()
            except HistoryStorageError:
                self.show_notice("Conversation history", "Could not open this conversation.")

    def _new_conversation(self) -> None:
        if self._conversation_history is not None:
            if self._busy_guard():
                self.show_notice(
                    "Request in progress",
                    "Wait for the current request to finish before starting a conversation.",
                )
                return
            self._conversation_history.new_conversation()
            self.conversation_list.clearSelection()
            self._display_current_conversation()
            self.request_input.setFocus()

    def _delete_conversation(self) -> None:
        if self._conversation_history is None or self._busy_guard():
            return
        conversation_id = self._conversation_history.current_id()
        if conversation_id is None or self.conversation_list.currentItem() is None:
            return
        if (
            QMessageBox.question(
                self,
                translate("Delete conversation"),
                translate(
                    "Delete this conversation from this device? Request diagnostics "
                    "are kept separately."
                ),
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self._conversation_history.delete(conversation_id)
        except HistoryStorageError:
            self.show_notice("Conversation history", "Could not delete this conversation.")
            return
        self._refresh_conversations()
        self._display_current_conversation()

    def _queue_example(self, text: str) -> None:
        self.text_request_submitted.emit(translate(text))

    def _edit_user_message(self, text: str) -> None:
        self.request_input.setPlainText(text)
        self.request_input.setFocus()
        self.request_input.moveCursor(QTextCursor.MoveOperation.End)

    def _queue_request(self) -> None:
        if self._recording or self._finishing_recording:
            return
        text = self.request_input.toPlainText()
        if text.strip():
            if len(text) > MAX_REQUEST_CHARACTERS:
                self.show_notice("Message too long", translate("Enter {count:,} characters or fewer.", count=MAX_REQUEST_CHARACTERS))
                return
            if self._task_active and self._busy_behavior_provider() == "steer" and not getattr(self, "_screen_area_selected", False):
                self.steer_text_submitted.emit(text)
            elif not self._task_active and not self._stopping and not self._pending_requests:
                self.immediate_text_submitted.emit(text)
            else:
                self.text_request_submitted.emit(text)
            self.request_input.clear()

    def show_notice(
        self,
        title: str,
        detail: str,
        diagnostics_directory: str | None = None,
    ) -> None:
        """Keep request failures and recording outcomes visible until the user closes them."""
        settings_open = self._settings_page is not None and self._page_stack.currentWidget() is self._settings_page
        localized_title = translate(title)
        self.setWindowTitle(f"{PRODUCT_NAME} - {localized_title}")
        self.transcript_label.setText(localized_title)
        self.transcript_label.show()
        self.answer_text.setPlainText(translate(detail))
        self._render_messages((("assistant", translate(detail)),))
        if self._latest_assistant_message is not None:
            self._latest_assistant_message._diagnostics_record["diagnostics_directory"] = diagnostics_directory
        self._set_diagnostics_directory(diagnostics_directory)
        if settings_open:
            self._in_app_toast.show_message(localized_title, dark=self._dark)
            return
        if self._hidden_to_tray:
            return
        self.show()
        self.workspace_presented.emit()
        self.raise_()
        self.activateWindow()

    def _set_diagnostics_directory(self, directory: str | None) -> None:
        self._diagnostics_directory = directory
        self.diagnostics_unavailable_label.setVisible(directory is None)
        for button in (self.open_diagnostics_button, self.open_timeline_button, self.copy_diagnostics_path_button):
            button.setVisible(directory is not None)
        self.copy_diagnostics_path_button.setText(translate("answer.copy_path"))
        self.copy_diagnostics_path_button.setToolTip(
            translate("Local diagnostics disabled")
            if not self._local_diagnostics_enabled
            else translate("answer.copy_path_action_tooltip")
        )
        with QSignalBlocker(self.enable_diagnostics_switch):
            self.enable_diagnostics_switch.setChecked(self._local_diagnostics_enabled)
        self.enable_diagnostics_switch.setVisible(not self._local_diagnostics_enabled)
        self.copy_diagnostics_path_button.setEnabled(
            self._local_diagnostics_enabled and directory is not None
        )
        if directory is None:
            self.open_diagnostics_button.setEnabled(False)
            self.open_timeline_button.setEnabled(False)
            self.copy_diagnostics_path_button.setEnabled(False)
            return
        self.open_diagnostics_button.setToolTip(directory)
        self.open_diagnostics_button.setEnabled(True)
        self.open_timeline_button.setEnabled((Path(directory) / "timeline.md").is_file())
        self.copy_diagnostics_path_button.setEnabled(self._local_diagnostics_enabled)

    def _open_response_diagnostics(self, button, record) -> None:
        directory = record.get("diagnostics_directory") if record else None
        if directory is None and record and record.get("lookup"):
            directory = self._find_response_diagnostics(*record["lookup"])
            if directory:
                record["diagnostics_directory"] = directory
        self._set_diagnostics_directory(directory)
        self.diagnostics_menu.popup(button.mapToGlobal(QPoint(0, button.height())))

    @staticmethod
    def _find_response_diagnostics(request: str, answer: str, timestamp: str) -> str | None:
        """Reconnect only a unique matching saved request and response near its timestamp."""
        try:
            message_time = datetime.fromisoformat(timestamp).timestamp()
            root = diagnostics_root_path()
            matches = []
            for folder in root.iterdir():
                if not folder.is_dir():
                    continue
                try:
                    started = datetime.strptime(folder.name[:15], "%Y%m%dT%H%M%S").timestamp()
                    if not 0 <= message_time - started <= 600:
                        continue
                    if (folder / "transcript.txt").read_text(encoding="utf-8").strip() != request.strip():
                        continue
                    if (folder / "answer.txt").read_text(encoding="utf-8").strip() != answer.strip():
                        continue
                    matches.append(str(folder))
                except (OSError, UnicodeError, ValueError):
                    continue
            return matches[0] if len(matches) == 1 else None
        except (OSError, TypeError, ValueError, OverflowError):
            return None

    def set_local_diagnostics_enabled(self, enabled: bool) -> None:
        self._local_diagnostics_enabled = bool(enabled)
        self._set_diagnostics_directory(self._diagnostics_directory)

    def _open_diagnostics_folder(self) -> None:
        if self._diagnostics_directory is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._diagnostics_directory))

    def _open_timeline(self) -> None:
        if self._diagnostics_directory is None:
            return
        timeline_path = Path(self._diagnostics_directory) / "timeline.md"
        if timeline_path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(timeline_path)))

    def _copy_diagnostics_path(self) -> None:
        if self._diagnostics_directory is None:
            return
        QApplication.clipboard().setText(self._diagnostics_directory)
        self.copy_diagnostics_path_button.setText(translate("answer.copied"))
        self.copy_diagnostics_path_button.setToolTip(translate("answer.copy_path_tooltip"))
        self._in_app_toast.show_message(translate("answer.copied"), dark=self._dark)
