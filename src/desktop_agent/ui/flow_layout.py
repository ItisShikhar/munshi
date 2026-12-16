"""Wrapping layout for compact, content-sized actions."""

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout

from desktop_agent.ui.design_tokens import SPACING


class WrappingButtonLayout(QLayout):
    def __init__(self, *, center_rows: bool = False) -> None:
        super().__init__()
        self._items = []
        self._center_rows = center_rows
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(SPACING.compact)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        y, row_height, row_width = area.y(), 0, 0
        row = []

        def place_row() -> None:
            if not apply:
                return
            x = area.x() + (max(0, (area.width() - row_width) // 2) if self._center_rows else 0)
            for row_item, row_size in row:
                row_item.setGeometry(QRect(QPoint(x, y), row_size))
                x += row_size.width() + self.spacing()

        for item in self._items:
            size = item.sizeHint()
            added_width = size.width() + (self.spacing() if row else 0)
            if row and row_width + added_width > area.width():
                place_row()
                y += row_height + self.spacing()
                row, row_height, row_width = [], 0, 0
                added_width = size.width()
            row.append((item, size))
            row_width += added_width
            row_height = max(row_height, size.height())
        place_row()
        return y - rect.y() + row_height + margins.bottom()
