"""Qt Markdown parsing and formatted prefixes for animated answers."""

import re

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor, QTextDocument, QTextFormat


def allowed_reply_link(href: str) -> bool:
    url = QUrl(href)
    return url.isValid() and url.scheme().lower() in {"http", "https", "mailto"}


def markdown_document(source: str, font: QFont | None = None, *, link_color: str | None = None) -> QTextDocument:
    document = QTextDocument()
    if font is not None:
        document.setDefaultFont(font)
    features = QTextDocument.MarkdownFeature
    document.setMarkdown(source, features.MarkdownDialectGitHub | features.MarkdownNoHTML)

    changes = []
    bold_base = document.defaultFont().bold()
    block = document.begin()
    while block.isValid():
        fragments = block.begin()
        while not fragments.atEnd():
            part = fragments.fragment()
            style = part.charFormat()
            if style.isImageFormat() or style.isAnchor() or (
                bold_base and style.hasProperty(QTextFormat.Property.FontWeight) and style.fontWeight() == QFont.Weight.Bold
            ):
                changes.append((part.position(), part.length(), style))
            fragments += 1
        block = block.next()

    for position, length, original in reversed(changes):
        cursor = QTextCursor(document)
        cursor.setPosition(position)
        cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
        style = QTextCharFormat(original)
        href = style.anchorHref()
        if original.isImageFormat():
            href = original.toImageFormat().name()
            style = QTextCharFormat()
        if original.isAnchor() or original.isImageFormat():
            allowed = allowed_reply_link(href)
            style.setAnchor(allowed)
            style.setAnchorHref(href if allowed else "")
            style.setFontUnderline(allowed)
            if allowed and link_color:
                style.setForeground(QColor(link_color))
            elif not allowed:
                style.clearForeground()
        if bold_base and style.hasProperty(QTextFormat.Property.FontWeight) and style.fontWeight() == QFont.Weight.Bold:
            style.setFontWeight(QFont.Weight.Black)
        if original.isImageFormat():
            # Keep the caption accessible and open remote images only on a click.
            alt = original.property(QTextFormat.Property.ImageAltText) or href
            cursor.insertText(str(alt), style)
        else:
            cursor.setCharFormat(style)
    return document


def reveal_positions(document: QTextDocument, *, characters: bool = False) -> tuple[int, ...]:
    # Qt's frame markers separate table cells without changing cursor offsets.
    raw = document.toRawText().replace("\ufdd0", "\n").replace("\ufdd1", "\n")
    ends = range(1, len(raw) + 1) if characters else (word.end() for word in re.finditer(r"\S+", raw))
    offsets = []
    previous = position = 0
    for end in ends:
        position += len(raw[previous:end].encode("utf-16-le")) // 2
        offsets.append(position)
        previous = end
    return tuple(offsets)


def document_prefix(source: QTextDocument, end: int, *, ellipsis: bool = False) -> QTextDocument:
    document = source.clone()
    cursor = QTextCursor(document)
    cursor.setPosition(end)
    table = cursor.currentTable()
    if table is None:
        cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()
    else:
        # Qt removes the whole table when a selection crosses a cell boundary.
        # Keep the table's structure and hide its unrevealed text a block at a time.
        after_table = min(table.lastPosition() + 1, document.characterCount() - 1)
        tail = QTextCursor(document)
        tail.setPosition(after_table)
        tail.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
        tail.removeSelectedText()
        hidden = QTextCharFormat()
        hidden.setForeground(QColor(0, 0, 0, 0))
        hidden.setBackground(QColor(0, 0, 0, 0))
        hidden.setAnchor(False)
        hidden.setAnchorHref("")
        block = cursor.block()
        while block.isValid() and block.position() < after_table:
            start = max(end, block.position())
            stop = block.position() + block.length() - 1
            if start < stop:
                cell_text = QTextCursor(document)
                cell_text.setPosition(start)
                cell_text.setPosition(stop, QTextCursor.MoveMode.KeepAnchor)
                cell_text.mergeCharFormat(hidden)
            block = block.next()
    if ellipsis:
        cursor.insertText("…")
    return document
