"""Munshi's interactive setup. Inno Setup owns installed files and removal."""

import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import urlsplit

from PySide6.QtCore import QByteArray, QEvent, QLockFile, QPoint, QProcess, QRectF, QSize, QThread, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QCursor, QDesktopServices, QFontMetricsF, QLinearGradient, QPainter, QPen, QPixmap, QTextCharFormat, QTextCursor
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit,
    QProgressBar, QTextBrowser,
    QToolButton, QToolTip, QVBoxLayout, QWidget,
)

from desktop_agent.i18n import install_translation, translate
from desktop_agent.infrastructure.model_packs import REQUIRED, ModelStore, read_plan
from desktop_agent.infrastructure.paths import settings_file_path
from desktop_agent.infrastructure.windows_installation import existing_installation
from desktop_agent.product_metadata import AUTHOR_NAME, GITHUB_PROFILE_URL, LINKEDIN_URL, repository_links
from desktop_agent.ui.compact_dialog import CompactTrayDialog
from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon, simple_icon
from desktop_agent.ui.installer_artwork import INSTALLER_ASSETS, SetupArtwork
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import feature_color, theme_for
from desktop_agent.ui.typography import medium_ui_font
from desktop_agent.ui.welcome_tour import WelcomeTour
from desktop_agent.ui.wordmark import application_icon


def version_key(version):
    parts = version.split(".")
    if not all(part.isdecimal() for part in parts):
        raise ValueError("Expected a numeric Windows release version.")
    return tuple(int(part) for part in parts) + (0,) * (4 - len(parts))


class _InvalidInstallDestination(ValueError):
    pass


class _InstallWorker(QThread):
    """Keep filesystem checks and installer startup off the UI thread."""

    def __init__(self, payload, version, destination, data_dir, *, check_empty, parent, update_from=None):
        super().__init__(parent)
        self.payload = payload
        self.version = version
        self.destination = destination
        self.data_dir = data_dir
        self.check_empty = check_empty
        self.update_from = update_from
        self.error = ""
        self.invalid_destination = False
        self.backend_started = False

    def run(self):
        try:
            if self.check_empty:
                self._check_destination()
            self.data_dir.mkdir(parents=True, exist_ok=True)
            lock = QLockFile(str(self.data_dir / "instance.lock"))
            lock.setStaleLockTime(0)
            if not lock.tryLock(45000 if self.update_from else 0):
                self.error = translate("Exit Munshi from its tray menu or close the other installer, then retry.")
                return
            try:
                self._install()
            finally:
                lock.unlock()
        except _InvalidInstallDestination as error:
            self.invalid_destination = True
            self.error = str(error)
        except (OSError, ValueError, RuntimeError) as error:
            self.error = str(error)

    def _check_destination(self):
        try:
            path = self.destination.resolve()
            occupied = path.exists() and (not path.is_dir() or any(path.iterdir()))
            protected = path == Path(path.anchor) or path.is_relative_to(self.data_dir.resolve())
        except (OSError, ValueError, RuntimeError):
            occupied = True
            protected = False
        if occupied or protected:
            raise _InvalidInstallDestination(translate("Choose a new or empty folder for Munshi."))
        self.destination = path

    def _install(self):
        previous, previous_dir = existing_installation()
        if self.update_from is not None and (
            previous != self.update_from or previous_dir is None
            or previous_dir.resolve() != self.destination.resolve()
            or version_key(self.version) <= version_key(previous)
        ):
            self.error = translate("The installed version changed. Open Munshi and check for updates again.")
            return
        if previous and version_key(previous) > version_key(self.version):
            self.error = translate(
                "Munshi {version} is already installed. Use that version or a newer installer.", version=previous,
            )
            return
        if previous_dir and previous_dir != self.destination:
            self.error = translate("Munshi was installed in another folder. Reopen Setup to update it there.")
            return
        requirements = self.payload.with_name("model_requirements.json")
        plan = read_plan(requirements) if requirements.is_file() else None
        store = ModelStore(self.data_dir / "models")
        if plan is not None:
            if plan.app_version != self.version:
                raise ValueError("Model requirements do not match Setup.")
            for pack in plan.packs:
                archive = requirements.parent / "model_packs" / pack.name
                if archive.is_file():
                    store.stage(archive, pack)
                elif (pack.model_id in REQUIRED or store.has_model(pack.model_id)) and not store.valid(pack):
                    raise ValueError(translate("A required model is missing. Use the full Munshi installer."))
        logs = self.data_dir / "setup"
        logs.mkdir(exist_ok=True)
        log = logs / f"install-{self.version}.log"
        process = QProcess()
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        process.start(str(self.payload), [
            "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
            f"/DIR={self.destination}", f"/LOG={log}",
        ])
        self.backend_started = process.waitForStarted()
        finished = self.backend_started and process.waitForFinished(-1)
        # A short-lived process can finish before waitForFinished begins.
        code = process.exitCode() if self.backend_started else -1
        if (not finished and process.state() != QProcess.ProcessState.NotRunning) or (
            not self.backend_started or process.exitStatus() != QProcess.ExitStatus.NormalExit
            or code != 0 or not (self.destination / "Munshi.exe").is_file()
        ):
            self.error = translate("Installer exit code: {code}.\nSetup log: {log}", code=code, log=log)
        elif plan is not None or self.update_from is not None:
            installed, directory = existing_installation()
            if installed != self.version or directory is None or directory.resolve() != self.destination.resolve():
                self.error = translate("Could not verify the installed update. Setup log: {log}", log=log)
            elif plan is not None:
                legacy_root = self.destination / "_internal" / "desktop_agent" / "assets" / "models"
                store.retire(store.active_plan(plan), legacy_root=legacy_root)


class TermsBrowser(QTextBrowser):
    def __init__(self, surface, dark):
        super().__init__(surface)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        theme = theme_for(dark)
        self._fill = QColor(theme.field)
        self.setStyleSheet(f"""
            QTextBrowser {{ background: transparent; border: 0;
                color: {feature_color("dialog_text", dark)}; }}
            QScrollBar:vertical {{
                background: transparent; border: 0; width: {SPACING.icon_gap}px;
                margin: {SPACING.compact}px 0;
            }}
            QScrollBar::handle:vertical {{
                background: {theme.diagnostics}; border-radius: {SPACING.icon_gap // 2}px;
                min-height: {CONTROL_SIZE.action_button}px; margin-right: 1px;
            }}
            QScrollBar::handle:vertical:hover {{ background: {theme.text}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; border: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        """)
        scrollbar = self.verticalScrollBar()
        scrollbar.valueChanged.connect(self.viewport().update)
        scrollbar.rangeChanged.connect(lambda *_: self.viewport().update())

    def paintEvent(self, event):
        super().paintEvent(event)
        viewport = self.viewport()
        bounds = QRectF(viewport.rect())
        fade = min(SPACING.standard, bounds.height() / 2)
        scrollbar = self.verticalScrollBar()
        transparent = QColor(self._fill)
        transparent.setAlpha(0)
        surface = self.parentWidget()
        offset = viewport.mapTo(surface, QPoint())
        surface_bounds = QRectF(surface.rect()).adjusted(1, 1, -1, -1)
        with QPainter(viewport) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setClipPath(_continuous_rect(surface_bounds, CORNERS.settings_button).translated(-offset.x(), -offset.y()))
            if scrollbar.value() > scrollbar.minimum():
                gradient = QLinearGradient(0, 0, 0, fade)
                gradient.setColorAt(0, self._fill)
                gradient.setColorAt(1, transparent)
                painter.fillRect(QRectF(0, 0, bounds.width(), fade), gradient)
            if scrollbar.value() < scrollbar.maximum():
                start = bounds.height() - fade
                gradient = QLinearGradient(0, start, 0, bounds.height())
                gradient.setColorAt(0, transparent)
                gradient.setColorAt(1, self._fill)
                painter.fillRect(QRectF(0, start, bounds.width(), fade), gradient)


class TermsReaderSurface(QWidget):
    """Paint the reader's frame independently of its transparent viewport."""

    def __init__(self, dark):
        super().__init__()
        self._theme = theme_for(dark)
        self._link_color = QColor(feature_color("dialog_document_link", dark))
        self.reader = TermsBrowser(self, dark)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.reader)

    def set_markdown(self, markdown):
        self.reader.setMarkdown(markdown)
        document = self.reader.document()
        frame = document.rootFrame()
        margins = frame.frameFormat()
        margins.setLeftMargin(SPACING.medium)
        margins.setRightMargin(SPACING.medium)
        margins.setTopMargin(SPACING.compact)
        margins.setBottomMargin(SPACING.compact)
        frame.setFrameFormat(margins)
        self.reader.verticalScrollBar().setValue(0)
        anchors = []
        block = document.begin()
        while block.isValid():
            fragments = block.begin()
            while not fragments.atEnd():
                fragment = fragments.fragment()
                if fragment.charFormat().isAnchor():
                    anchors.append((fragment.position(), fragment.length()))
                fragments += 1
            block = block.next()

        link_style = QTextCharFormat()
        link_style.setForeground(self._link_color)
        link_style.setFontUnderline(True)
        cursor = QTextCursor(document)
        for start, length in anchors:
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(link_style)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(self._theme.field))
            painter.setPen(QPen(QColor(self._theme.panel_border), DIALOG.compact_border))
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.drawPath(_continuous_rect(bounds, CORNERS.settings_button))


class SetupLinkButton(QToolButton):
    def __init__(self, icon_name, url, accessible_name, *, dark):
        super().__init__()
        self.setAccessibleName(accessible_name)
        parts = urlsplit(url)
        self.setToolTip(f"{parts.hostname}{parts.path.rstrip('/')}")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        extent = DIALOG.compact_close_icon
        self.setIconSize(QSize(extent, extent))
        self.setFixedSize(extent + SPACING.compact, extent + SPACING.compact)
        dpr = self.devicePixelRatioF()
        self.setIcon(simple_icon(icon_name, feature_color("dialog_muted", dark), size=extent, device_pixel_ratio=dpr))
        self._highlight_icon = simple_icon(
            icon_name, feature_color("link_icon_hover_foreground", dark), size=extent, device_pixel_ratio=dpr,
        )
        self._highlight_background = QColor(feature_color("link_icon_hover_background", dark))
        self._tooltip_timer = QTimer(self)
        self._tooltip_timer.setSingleShot(True)
        self._tooltip_timer.setInterval(250)
        self._tooltip_timer.timeout.connect(self._show_tooltip)
        self.pressed.connect(self._dismiss_tooltip)
        self.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))

    def enterEvent(self, event):
        super().enterEvent(event)
        if self.isEnabled():
            self._tooltip_timer.start()

    def leaveEvent(self, event):
        self._dismiss_tooltip()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._dismiss_tooltip()
        super().hideEvent(event)

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip:
            # Qt's native wake-up delay is longer on the first hover.
            return True
        return super().event(event)

    def _show_tooltip(self):
        if self.isVisible() and self.isEnabled() and self.underMouse():
            anchor = self.mapToGlobal(QPoint(self.width() // 2, self.height()))
            QToolTip.showText(anchor, self.toolTip(), self, self.rect())

    def _dismiss_tooltip(self):
        self._tooltip_timer.stop()
        if QToolTip.text() == self.toolTip():
            QToolTip.hideText()

    def paintEvent(self, event):
        highlighted = self.isEnabled() and (self.underMouse() or self.hasFocus())
        center = QRectF(self.rect()).center()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if highlighted:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(self._highlight_background)
                radius = min(self.width(), self.height()) / 2 - 1
                painter.drawEllipse(center, radius, radius)
            icon_rect = QRectF(0, 0, self.iconSize().width(), self.iconSize().height())
            icon_rect.moveCenter(center)
            icon = self._highlight_icon if highlighted else self.icon()
            icon.paint(painter, icon_rect.toRect())


class SetupTour(WelcomeTour):
    preferred_width = 520
    preferred_body_height = 330

    def __init__(self, size, version, payload, *, dark):
        self._version = version
        self._payload = payload
        self._previous_version, previous_dir = existing_installation()
        self._install_dir = previous_dir or Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Munshi"
        self._installed = False
        self._running = False
        self._data_dir = settings_file_path().parent
        self._worker = None
        self._installation_started = False
        super().__init__(size, "", "ask", dark=dark)
        self.close_button.setToolTip(translate("Close setup"))

    def _make_welcome_art(self, height):
        return SetupArtwork(height)

    def _set_icon(self, label, name):
        extent = 24
        dpr = label.devicePixelRatioF()
        icon = lucide_icon(name, feature_color("dialog_text", self.dark), size=extent, device_pixel_ratio=dpr)
        label.setPixmap(icon.pixmap(label.size(), dpr))

    def _icon_label(self, name):
        label = QLabel()
        label.setFixedSize(24, 24)
        self._set_icon(label, name)
        return label

    @staticmethod
    def _center_link_row(row, label, last_link):
        label.ensurePolished()
        left_inset = QFontMetricsF(label.font()).tightBoundingRect(label.text()).left()
        right_inset = (last_link.width() - last_link.iconSize().width()) / 2
        correction = round(right_inset - left_inset)
        row.setContentsMargins(max(0, correction), 0, max(0, -correction), 0)

    def _welcome_page(self, foreground):
        page, layout = self._page()
        layout.setSpacing(0)
        layout.addStretch()
        row = QHBoxLayout()
        row.setSpacing(SPACING.icon_gap)
        row.addStretch()
        wave = QLabel()
        wave.setObjectName("setupWelcomeWave")
        wave.setFixedSize(24, 24)
        dpr = wave.devicePixelRatioF()
        pixels = round(wave.width() * dpr)
        pixmap = QPixmap(pixels, pixels)
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.GlobalColor.transparent)
        svg = (INSTALLER_ASSETS / "hand_wave.svg").read_bytes()
        renderer = QSvgRenderer(QByteArray(svg.replace(b"currentColor", foreground.encode("ascii"))))
        with QPainter(pixmap) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter, QRectF(wave.rect()))
        wave.setPixmap(pixmap)
        row.addWidget(wave, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self._label("Install Munshi", heading=True, centered=True))
        row.addStretch()
        layout.addLayout(row)
        layout.addSpacing(SPACING.compact)
        version_row = QHBoxLayout()
        version_row.setSpacing(SPACING.related)
        version_row.addStretch()
        version_label = self._label("", supporting=True)
        version_label.setText(translate("Version {version} for Windows", version=self._version))
        version_label.setObjectName("setupVersionLabel")
        version_label.setStyleSheet(
            f"color: {feature_color('dialog_footnote', self.dark)}; "
            f"font-size: {TYPE.supporting}px; font-weight: {TYPE.medium};"
        )
        version_label.setWordWrap(False)
        version_row.addWidget(version_label)
        repo_url, _ = repository_links()
        if repo_url:
            repo = SetupLinkButton("github_logo", repo_url, translate("Open Munshi on GitHub"), dark=self.dark)
            repo.setObjectName("setupRepositoryLink")
            version_row.addWidget(repo)
            self._center_link_row(version_row, version_label, repo)
        version_row.addStretch()
        layout.addLayout(version_row)
        layout.addSpacing(SPACING.standard)

        credit_row = QHBoxLayout()
        credit_row.setSpacing(SPACING.icon_gap)
        credit_row.addStretch()
        credit = self._label("", supporting=True)
        credit.setObjectName("setupMakerCredit")
        credit.setWordWrap(False)
        credit.setTextFormat(Qt.TextFormat.PlainText)
        credit.setText(translate("Made by {author}", author=AUTHOR_NAME))
        credit_row.addWidget(credit)
        links = QHBoxLayout()
        links.setSpacing(SPACING.related)
        links.addWidget(SetupLinkButton(
            "linkedin_logo", LINKEDIN_URL, translate("{author} on LinkedIn", author=AUTHOR_NAME), dark=self.dark,
        ))
        github_profile = SetupLinkButton(
            "github_logo", GITHUB_PROFILE_URL, translate("{author} on GitHub", author=AUTHOR_NAME), dark=self.dark,
        )
        links.addWidget(github_profile)
        credit_row.addLayout(links)
        self._center_link_row(credit_row, credit, github_profile)
        credit_row.addStretch()
        layout.addLayout(credit_row)
        layout.addStretch()
        return page

    def _access_page(self, foreground, approval_mode):
        page, layout = self._page()
        layout.addWidget(self._label("Terms of Service", heading=True))
        terms = TermsReaderSurface(self.dark)
        terms.reader.setAccessibleName(translate("Terms of Service"))
        terms.reader.setOpenExternalLinks(True)
        terms.setMinimumHeight(132)
        terms.set_markdown((INSTALLER_ASSETS / "terms_of_service.md").read_text(encoding="utf-8"))
        layout.addWidget(terms, 1)
        return page

    def _tour_pages(self, foreground, approval_mode, gesture):
        return (
            self._welcome_page(foreground),
            self._access_page(foreground, approval_mode),
            self._destination_page(),
            self._shortcut_page(gesture),
        )

    def _destination_page(self):
        page, layout = self._page()
        upgrading = self._previous_version is not None
        layout.addWidget(self._label("Install location", heading=True))
        layout.addWidget(self._label(
            "Setup will use your existing Munshi folder." if upgrading
            else "Use the default folder, enter a path, or browse for a location.",
            supporting=True,
        ))
        row = QHBoxLayout()
        row.setSpacing(SPACING.compact)
        self._destination = QLineEdit(str(self._install_dir))
        self._destination.setAccessibleName(translate("Install folder"))
        self._destination.setReadOnly(upgrading)
        self._destination.setCursorPosition(0)
        theme = theme_for(self.dark)
        self._destination.setStyleSheet(f'''
            QLineEdit {{
                background: {theme.field}; color: {feature_color("dialog_text", self.dark)};
                border: 1px solid {theme.panel_border};
                border-radius: {CORNERS.settings_button}px; padding: {SPACING.compact}px;
                font-size: {TYPE.body}px;
            }}
        ''')
        row.addWidget(self._destination, 1)
        if not upgrading:
            browse = self._make_action_button(translate("Browse…"))
            browse.set_action_icon("folder-open")
            browse.clicked.connect(self._browse_destination)
            row.addWidget(browse)
        layout.addLayout(row)
        self._destination_error = self._label("", supporting=True)
        self._destination.textEdited.connect(self._destination_error.clear)
        layout.addWidget(self._destination_error)
        layout.addStretch()
        return page

    def _browse_destination(self):
        typed = self._destination_path()
        initial_dir = self._install_dir.parent
        if typed.is_absolute():
            try:
                if typed.is_dir():
                    initial_dir = typed
                elif typed.parent.is_dir():
                    initial_dir = typed.parent
            except OSError:
                pass
        chosen = QFileDialog.getExistingDirectory(
            self, translate("Choose where to install Munshi"), str(initial_dir),
        )
        if chosen:
            folder = Path(chosen)
            destination = folder if folder.name.casefold() == "munshi" else folder / "Munshi"
            self._destination.setText(str(destination))
            self._destination.setCursorPosition(0)
            self._destination_error.clear()

    def _make_shortcut_art(self, gesture):
        return None

    def _shortcut_page(self, gesture):
        page, layout = self._page()
        layout.addStretch()
        self._status_icon = self._icon_label("package-plus")
        layout.addWidget(self._status_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self._status = self._label("Installing Munshi", heading=True, centered=True)
        self._detail = self._label("This may take a moment.", supporting=True, centered=True)
        self._progress = QProgressBar()
        self._progress.setAccessibleName(translate("Installation progress"))
        self._progress.setRange(0, 0)
        self._progress.setTextVisible(False)
        layout.addWidget(self._status)
        layout.addWidget(self._detail)
        layout.addWidget(self._progress)
        layout.addStretch()
        return page

    def _show_page(self, index):
        super()._show_page(index)
        if index == 1:
            self.confirm.setText(translate("Agree and continue"))
        elif index == 2:
            self.confirm.setText(translate("Install"))
            self.confirm.set_action_icon("package-plus", gap=SPACING.icon_gap + SPACING.micro)
        elif index == 3:
            self.confirm.set_action_icon(None)
            self.cancel.hide()

    def _advance(self):
        page = self._pages.currentIndex()
        if page < 2:
            self._show_page(page + 1)
        elif self._installed:
            try:
                subprocess.Popen([str(self._install_dir / "Munshi.exe")], cwd=self._install_dir)
            except OSError:
                self._detail.setText(translate("Munshi was installed. Open it from the Start menu."))
            else:
                self.finished.emit(True)
        elif not self._running:
            if page == 2 and self._previous_version is None and not self._select_destination():
                return
            self._start_install()

    def _destination_path(self):
        text = self._destination.text().strip().strip('"')
        return Path(os.path.expandvars(os.path.expanduser(text)))

    def _select_destination(self):
        path = self._destination_path()
        if not path.is_absolute() or '"' in str(path):
            self._destination_error.setText(translate(
                "Enter a full folder path, such as {path}.", path=r"C:\Apps\Munshi",
            ))
            self._destination.setFocus()
            return False
        self._install_dir = path
        self._installation_started = False
        self._destination_error.clear()
        return True

    def _start_install(self):
        worker = _InstallWorker(
            self._payload, self._version, self._install_dir, self._data_dir,
            check_empty=self._previous_version is None and not self._installation_started,
            parent=self,
        )
        self._worker = worker
        worker.finished.connect(self._install_finished)
        worker.finished.connect(worker.deleteLater)
        self._show_page(3)
        self._show_install_progress()
        QTimer.singleShot(0, worker.start)

    def _show_install_progress(self):
        self._running = True
        self.confirm.setEnabled(False)
        self.confirm.setText(translate("Installing…"))
        self.close_button.setEnabled(False)
        self._set_icon(self._status_icon, "package-plus")
        self._status.setText(translate("Installing Munshi"))
        self._detail.setText(translate("This may take a moment."))
        self._progress.show()

    def _failed(self, message):
        self._set_icon(self._status_icon, "triangle-alert")
        self._status.setText(translate("Setup couldn’t finish"))
        self._detail.setText(message)
        self._progress.hide()
        self.close_button.setEnabled(True)
        self.cancel.setVisible(self._previous_version is None)
        self.confirm.setText(translate("Retry"))
        self.confirm.set_action_icon("arrow-clockwise", trailing=True)
        self.confirm.setEnabled(True)

    def _install_finished(self):
        worker = self._worker
        self._worker = None
        self._running = False
        self._install_dir = worker.destination
        self._installation_started = self._installation_started or worker.backend_started
        self.close_button.setEnabled(True)
        self.confirm.setEnabled(True)
        self._progress.hide()
        if worker.invalid_destination:
            self._show_page(2)
            self._destination_error.setText(worker.error)
            self._destination.setFocus()
        elif worker.error:
            self._failed(worker.error)
        else:
            self._show_installed()

    def _show_installed(self):
        self._installed = True
        self._set_icon(self._status_icon, "check")
        self._status.setText(translate("Munshi is installed"))
        self._detail.setText(translate("Open Munshi to get started. You can also find it in the Start menu."))
        self.confirm.setText(translate("Open Munshi"))
        self.confirm.set_action_icon(None)


class SetupDialog(CompactTrayDialog):
    def reject(self):
        if not self.content._running:
            super().reject()


def run_update(bundle, version, previous, *, dark, launch=subprocess.Popen):
    from desktop_agent.ui.update_dialog import UpdateCard, UpdateDialog

    card = UpdateCard(dark=dark)
    card.heading.setText(translate("Updating Munshi"))
    card.set_version(version)
    card.action_row.hide()
    dialog = UpdateDialog(card, centered=True, movable=True)
    dialog.setWindowIcon(application_icon())
    worker = None
    installed = False
    log_button = card._make_action_button(translate("Open setup log"))
    log_button.hide()
    card.body_layout.insertWidget(card.body_layout.count() - 1, log_button)

    def open_log():
        log = settings_file_path().parent / "setup" / f"install-{version}.log"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log)))

    log_button.clicked.connect(open_log)

    def reopen():
        try:
            launch([str(destination / "Munshi.exe")], cwd=destination)
        except OSError:
            card.detail.setText(translate("The update is installed. Open Munshi from the Start menu."))
            card.confirm.setText(translate("Open Munshi"))
            card.action_row.show()
            return
        dialog.accept()

    def finish():
        nonlocal worker, installed
        error = worker.error
        worker.deleteLater()
        worker = None
        dialog.busy = False
        card.close_button.setEnabled(True)
        card.progress.hide()
        if error:
            card.action_row.show()
            card.heading.setText(translate("Could not install the update"))
            card.detail.setText(error)
            card.confirm.setText(translate("Retry"))
            log_button.setVisible((settings_file_path().parent / "setup" / f"install-{version}.log").is_file())
            return
        installed = True
        reopen()

    registered, destination = existing_installation()
    def start():
        nonlocal worker
        if installed:
            reopen()
            return
        if registered != previous or destination is None or version_key(version) <= version_key(previous):
            card.heading.setText(translate("Could not install the update"))
            card.detail.setText(translate("The installed version changed. Open Munshi and check for updates again."))
            card.confirm.setEnabled(False)
            card.action_row.show()
            return
        dialog.busy = True
        log_button.hide()
        card.action_row.hide()
        card.close_button.setEnabled(False)
        card.heading.setText(translate("Updating Munshi"))
        card.detail.setText(translate("This may take a moment.\nMunshi will reopen when the update completes."))
        card.progress.show()
        worker = _InstallWorker(
            bundle / "MunshiInstall.exe", version, destination, settings_file_path().parent,
            check_empty=False, update_from=previous, parent=dialog,
        )
        worker.finished.connect(finish)
        worker.start()

    card.confirm.clicked.connect(start)
    QTimer.singleShot(0, start)
    dialog.exec()
    return 0 if installed else 1


def main():
    application = QApplication(sys.argv[:1])
    install_translation(application)
    application.setApplicationName(translate("Munshi Setup"))
    application.setWindowIcon(application_icon())
    application.setFont(medium_ui_font(application.font()))
    screen = application.screenAt(QCursor.pos()) or application.primaryScreen()
    scheme = application.styleHints().colorScheme()
    dark = scheme == Qt.ColorScheme.Dark or (
        scheme == Qt.ColorScheme.Unknown and application.palette().window().color().lightness() < 128
    )
    bundle = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    version = (bundle / "setup-version.txt").read_text().strip()
    if len(sys.argv) == 3 and sys.argv[1] == "--update-from":
        try:
            version_key(sys.argv[2])
        except ValueError:
            return 2
        return run_update(bundle, version, sys.argv[2], dark=dark)
    setup = SetupTour(screen.availableGeometry().size(), version,
                      bundle / "MunshiInstall.exe", dark=dark)
    dialog = SetupDialog(setup, initial_focus=setup.confirm, centered=True, movable=True)
    dialog.layout().setSizeConstraint(QLayout.SizeConstraint.SetFixedSize)
    dialog.exec()
    return 0 if setup._installed else 1


if __name__ == "__main__":
    raise SystemExit(main())
