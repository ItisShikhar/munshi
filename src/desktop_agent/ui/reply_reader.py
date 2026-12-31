"""A persistent, paged reader for a full desktop reply."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTextBrowser

from desktop_agent.i18n import translate
from desktop_agent.ui.compact_dialog import CompactDialogContent, CompactTrayDialog
from desktop_agent.ui.design_tokens import CORNERS, SPACING, TYPE
from desktop_agent.ui.reply_text import markdown_document
from desktop_agent.ui.theme import feature_color


def reply_pages(markdown: str, target: int = 540) -> list[str]:
    sections = []
    lines = []
    fence = ""
    for line in markdown.splitlines():
        stripped = line.lstrip()
        marker = stripped[:3]
        if marker in ("```", "~~~"):
            if not fence:
                fence = marker
            elif fence == marker:
                fence = ""
        if not stripped and not fence and lines:
            sections.append("\n".join(lines))
            lines.clear()
        elif stripped or fence:
            lines.append(line)
    if lines:
        sections.append("\n".join(lines))

    pages = []
    page = ""
    for section in sections:
        if page and len(page) + len(section) > target:
            pages.append(page)
            page = ""
        page = f"{page}\n\n{section}" if page else section
    return pages + ([page] if page else [""])


class ReplyReader(CompactTrayDialog):
    def __init__(self, markdown: str, *, dark: bool, anchor) -> None:
        card = CompactDialogContent(
            translate("Reply"), "", dark=dark, confirm_text=translate("Hide"), icon=None,
        )
        card.setFixedWidth(460)
        self._pages = reply_pages(markdown)
        self._page = 0
        self._browser = QTextBrowser()
        self._browser.setOpenExternalLinks(True)
        self._browser.setMinimumHeight(240)
        self._browser.setStyleSheet(
            f"background: {feature_color('dialog_button', dark)};"
            f"color: {feature_color('dialog_text', dark)}; border: none; "
            f"border-radius: {CORNERS.squircle}px; font-size: {TYPE.body}px;"
        )
        layout = card.layout()
        layout.itemAt(1).widget().hide()
        layout.insertWidget(2, self._browser)
        actions = layout.itemAt(layout.count() - 1).layout()
        self._previous = card._make_action_button(translate("Previous"))
        self._next = card._make_action_button(translate("Next"))
        self._page_label = QLabel()
        self._page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        actions.insertWidget(0, self._previous)
        actions.insertWidget(1, self._page_label)
        actions.insertWidget(2, self._next)
        self._previous.clicked.connect(lambda: self._show_page(self._page - 1))
        self._next.clicked.connect(lambda: self._show_page(self._page + 1))
        super().__init__(card, anchor=anchor, movable=True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._show_page(0)

    def _show_page(self, page: int) -> None:
        self._page = page
        document = markdown_document(self._pages[page], link_color=feature_color("link", self.content.dark))
        self._browser.setHtml(document.toHtml())
        self._browser.document().setDocumentMargin(SPACING.medium)
        self._browser.verticalScrollBar().setValue(0)
        self._page_label.setText(f"{page + 1} / {len(self._pages)}")
        self._previous.setEnabled(page > 0)
        self._next.setEnabled(page + 1 < len(self._pages))
