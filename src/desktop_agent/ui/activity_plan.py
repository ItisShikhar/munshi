"""Render model-proposed conditional plans without requiring a web engine."""

import json
import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPolygonF, QTextLayout, QTextOption,
)
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

from desktop_agent.ui.design_tokens import PLAN_GRAPH, SPACING, TYPE
from desktop_agent.i18n import translate
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import theme_for


@dataclass(frozen=True)
class PlanEdge:
    source: str
    target: str
    label: str


@dataclass(frozen=True)
class PlanGraph:
    nodes: tuple[tuple[str, str], ...]
    edges: tuple[PlanEdge, ...]

    def mermaid(self) -> str:
        # Identifiers come from positions, not model text, to keep source valid.
        ids = {node_id: f"n{index}" for index, (node_id, _) in enumerate(self.nodes)}
        def escape(value):
            return (str(value).replace("&", "&amp;").replace('"', "&quot;")
                    .replace("|", "&#124;").replace("<", "&lt;").replace(">", "&gt;")
                    .replace("\n", " "))
        lines = ["flowchart TD"]
        for node_id, label in self.nodes:
            lines.append(f'    {ids[node_id]}["{escape(label)}"]')
        for edge in self.edges:
            lines.append(f'    {ids[edge.source]} -->|"{escape(edge.label)}"| {ids[edge.target]}')
        return "\n".join(lines)


def proposed_plan_graph(calls) -> PlanGraph | None:
    """Extract one complete graph from a model response; never invent edges."""
    if not isinstance(calls, list):
        return None
    for call in calls:
        if not isinstance(call, dict) or call.get("name") not in {"submit_task_plan", "local_action_sequence"}:
            continue
        args = call.get("args")
        if not isinstance(args, dict):
            continue
        plan = args.get("local_plan") if call["name"] == "submit_task_plan" else args.get("plan")
        if not isinstance(plan, dict) or not isinstance(plan.get("steps"), list) or not plan["steps"]:
            continue
        steps = plan["steps"]
        if not all(isinstance(s, dict) and isinstance(s.get("step_id"), str) and isinstance(s.get("tool_name"), str) for s in steps):
            continue
        ids = [s["step_id"] for s in steps]
        if len(ids) != len(set(ids)) or any(node_id in {"complete", "visual_fallback", "verify_ocr"} for node_id in ids):
            continue
        nodes = [(s["step_id"], f'{s["step_id"]} · {s["tool_name"].replace("_", " ")}') for s in steps]
        edges = []
        terminals = []
        valid = True
        for step in steps:
            branches = step.get("branches", [])
            if not isinstance(branches, list) or not isinstance(step.get("otherwise"), str):
                valid = False
                break
            outgoing = []
            for branch in branches:
                if not isinstance(branch, dict) or not isinstance(branch.get("condition"), dict) or not isinstance(branch.get("next_step"), str):
                    valid = False
                    break
                condition = branch["condition"]
                if not isinstance(condition.get("path"), str) or not isinstance(condition.get("operator"), str):
                    valid = False
                    break
                label = f'{condition.get("source_step") or step["step_id"]}.{condition["path"]} {condition["operator"]}'
                value = condition.get("value_reference") if condition.get("value_reference") is not None else condition.get("value")
                if value is not None:
                    label += " " + json.dumps(value, ensure_ascii=False)
                outgoing.append((branch["next_step"], label))
            outgoing.append((step["otherwise"], "otherwise" if branches else "next"))
            for target, label in outgoing:
                if target not in ids:
                    if target not in {"complete", "visual_fallback", "verify_ocr"}:
                        valid = False
                        break
                    if target not in terminals:
                        terminals.append(target)
                edges.append(PlanEdge(step["step_id"], target, label))
        if valid:
            nodes.extend((terminal, terminal.replace("_", " ")) for terminal in terminals)
            return PlanGraph(tuple(nodes), tuple(edges))
    return None


class PlanGraphView(QWidget):
    """Render alternating horizontal rows with separate lanes for branches."""

    minimum_size_changed = Signal()

    def __init__(self, graph: PlanGraph, dark: bool, parent=None):
        super().__init__(parent)
        self.graph = graph
        self.dark = dark
        self.setAccessibleName(translate("Proposed plan"))
        self.setAccessibleDescription(graph.mermaid())
        self._layout_graph()

    @staticmethod
    def _wrap(text, font, width):
        layout = QTextLayout(text, font)
        options = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        options.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(options)
        height = 0.0
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(width)
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        return layout, height

    def _layout_graph(self):
        metrics = PLAN_GRAPH
        columns = min(metrics.columns, max(1, len(self.graph.nodes)))
        rows = math.ceil(len(self.graph.nodes) / columns)
        pitch = metrics.node_width + metrics.column_gap
        indices = {node_id: i for i, (node_id, _) in enumerate(self.graph.nodes)}

        node_font = QFont(self.font())
        node_font.setWeight(QFont.Weight(TYPE.semibold))
        node_text = {
            node_id: self._wrap(
                label, node_font, metrics.node_width - 2 * metrics.node_horizontal_padding
            )
            for node_id, label in self.graph.nodes
        }
        label_font = QFont(self.font())
        if label_font.pixelSize() > 0:
            label_font.setPixelSize(max(1, round(label_font.pixelSize() * 0.9)))
        else:
            label_font.setPointSizeF(max(1.0, label_font.pointSizeF() * 0.9))
        font_metrics = QFontMetricsF(label_font)
        labels = {}
        leads = set()
        route_kinds = []
        top_bands = [0.0] * rows
        lower_routes = [[] for _ in range(rows)]
        for i, edge in enumerate(self.graph.edges):
            source, target = indices[edge.source], indices[edge.target]
            row = source // columns
            adjacent = target == source + 1 and (source, target) not in leads
            if adjacent:
                leads.add((source, target))
            horizontal = adjacent and row == target // columns
            route_kinds.append("horizontal" if horizontal else "turn" if adjacent else "branch")
            if edge.label != "next":
                width = min(metrics.label_width, math.ceil(font_metrics.horizontalAdvance(edge.label)) + 2)
                layout, height = self._wrap(edge.label, label_font, width)
                labels[i] = (layout, width, height)
                if horizontal:
                    top_bands[row] = max(top_bands[row], height + SPACING.icon_gap)
            if not horizontal and (not adjacent or i in labels):
                lower_routes[row].append(i)

        self._positions = {}
        self._node_text = node_text
        lane_y = {}
        y = float(metrics.outer_padding)
        for row in range(rows):
            y += top_bands[row]
            nodes = self.graph.nodes[row * columns:(row + 1) * columns]
            height = math.ceil(max(node_text[node_id][1] for node_id, _ in nodes))
            height += 2 * metrics.node_vertical_padding
            for column, (node_id, _) in enumerate(nodes):
                visual_column = column if row % 2 == 0 else columns - 1 - column
                x = metrics.outer_padding + visual_column * pitch
                self._positions[node_id] = QRectF(x, y, metrics.node_width, height)
            bottom = y + height
            y = bottom
            for i in lower_routes[row]:
                label_height = labels[i][2] if i in labels else 0.0
                y += metrics.branch_lane_gap + label_height
                lane_y[i] = y
            y = max(y + SPACING.related, bottom + metrics.row_gap)

        grid_right = metrics.outer_padding + (columns - 1) * pitch + metrics.node_width
        self._routes = []
        self._captions = []
        left, right = 0.0, float(grid_right)
        bottom = max((rect.bottom() for rect in self._positions.values()), default=0.0)
        branch_lanes = [0] * rows
        for i, (edge, route) in enumerate(zip(self.graph.edges, route_kinds, strict=True)):
            source, target = self._positions[edge.source], self._positions[edge.target]
            row = indices[edge.source] // columns
            if route == "horizontal":
                end_x = source.right() if row % 2 == 0 else source.left()
                start_x = target.left() if row % 2 == 0 else target.right()
                points = [QPointF(end_x, source.center().y()), QPointF(start_x, target.center().y())]
                anchor = QPointF((end_x + start_x) / 2, source.top() - SPACING.icon_gap)
            elif route == "turn":
                x = source.center().x()
                points = [QPointF(x, source.bottom()), QPointF(x, target.top())]
                label_x = x - SPACING.icon_gap if row % 2 == 0 else x + SPACING.icon_gap
                if i in labels:
                    label_x += labels[i][1] / 2 * (-1 if row % 2 == 0 else 1)
                anchor = QPointF(label_x, lane_y.get(i, source.bottom()))
            else:
                lane = branch_lanes[row]
                branch_lanes[row] += 1
                gutter = lane_y[i]
                side = grid_right + (lane + 1) * metrics.branch_lane_gap
                target_gutter = target.top() - SPACING.icon_gap
                points = [
                    QPointF(source.center().x(), source.bottom()),
                    QPointF(source.center().x(), gutter),
                    QPointF(side, gutter),
                    QPointF(side, target_gutter),
                    QPointF(target.center().x(), target_gutter),
                    QPointF(target.center().x(), target.top()),
                ]
                anchor = QPointF((source.center().x() + side) / 2, gutter - SPACING.micro)
            self._routes.append(points)
            right = max(right, *(point.x() for point in points))
            bottom = max(bottom, *(point.y() for point in points))
            if i in labels:
                layout, width, height = labels[i]
                rect = QRectF(anchor.x() - width / 2, anchor.y() - height, width, height)
                self._captions.append((layout, rect))
                left = min(left, rect.left())
                right = max(right, rect.right())
                bottom = max(bottom, rect.bottom())

        # A caption over an outer column may extend past the node grid.
        self._offset_x = metrics.outer_padding - left if left < 0 else 0
        minimum = QSize(
            math.ceil(right + self._offset_x + metrics.outer_padding),
            math.ceil(bottom + metrics.outer_padding),
        )
        if minimum != self.minimumSize():
            self.setMinimumSize(minimum)
            self.minimum_size_changed.emit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and hasattr(self, "graph"):
            self._layout_graph()

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = theme_for(self.dark)
        painter.fillRect(self.rect(), QColor(theme.panel))
        painter.translate(self._offset_x, 0)
        muted = QColor(theme.muted)
        for points in self._routes:
            path = QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            painter.setPen(QPen(muted, PLAN_GRAPH.arrow_stroke))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            end, previous = points[-1], points[-2]
            angle = math.atan2(end.y() - previous.y(), end.x() - previous.x())
            size = PLAN_GRAPH.arrow_size
            arrow = QPolygonF([
                end,
                end - QPointF(math.cos(angle - math.pi / 6) * size, math.sin(angle - math.pi / 6) * size),
                end - QPointF(math.cos(angle + math.pi / 6) * size, math.sin(angle + math.pi / 6) * size),
            ])
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(muted)
            painter.drawPolygon(arrow)
        for node_id, rect in self._positions.items():
            painter.setPen(QPen(QColor(theme.panel_border), 1))
            painter.setBrush(QColor(theme.field))
            painter.drawPath(_continuous_rect(rect, PLAN_GRAPH.node_radius))
            painter.setPen(QColor(theme.text))
            layout, height = self._node_text[node_id]
            layout.draw(
                painter,
                QPointF(rect.left() + PLAN_GRAPH.node_horizontal_padding, rect.center().y() - height / 2),
            )
        for layout, rect in self._captions:
            painter.fillRect(rect, QColor(theme.panel))
            painter.setPen(muted)
            layout.draw(painter, rect.topLeft())
        painter.end()


class PlanGraphScroll(QScrollArea):
    """Fit the diagram and its scrollbar into the allotted activity space."""

    def __init__(self, graph: PlanGraph, dark: bool):
        super().__init__()
        self.setObjectName("proposedPlanGraph")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        view = PlanGraphView(graph, dark)
        self.setWidget(view)
        view.minimum_size_changed.connect(self._fit_height)
        self._fit_height()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self):
        view = self.widget()
        if view is None:
            return
        height = view.minimumHeight()
        width = self.width()
        if height > PLAN_GRAPH.max_view_height:
            width -= self.verticalScrollBar().sizeHint().width()
        if view.minimumWidth() > width:
            height += self.horizontalScrollBar().sizeHint().height()
        height = min(height, PLAN_GRAPH.max_view_height)
        if self.minimumHeight() != height:
            self.setFixedHeight(height)
