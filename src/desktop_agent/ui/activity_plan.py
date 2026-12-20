"""Render model-proposed conditional plans without requiring a web engine."""

import json
import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.theme import theme_for
from desktop_agent.ui.design_tokens import PLAN_GRAPH, SPACING
from desktop_agent.ui.settings_controls import _continuous_rect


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
    """Render alternating horizontal rows with explicit branch and loop routes."""

    def __init__(self, graph: PlanGraph, dark: bool, parent=None):
        super().__init__(parent)
        self.graph = graph
        self.dark = dark
        self.setAccessibleName("Proposed plan")
        self.setAccessibleDescription(graph.mermaid())
        metrics = PLAN_GRAPH
        columns = min(metrics.columns, max(1, len(graph.nodes)))
        self._positions = {}
        self._indices = {node_id: index for index, (node_id, _) in enumerate(graph.nodes)}
        self._routes = []
        counts = {}
        for edge in graph.edges:
            source_index = self._indices[edge.source]
            target_index = self._indices[edge.target]
            if target_index != source_index + 1:
                row = source_index // columns
                counts[row] = counts.get(row, 0) + 1
        y = metrics.outer_padding
        rows = math.ceil(len(graph.nodes) / columns)
        for row in range(rows):
            for column in range(columns):
                index = row * columns + column
                if index >= len(graph.nodes):
                    break
                visual_column = column if row % 2 == 0 else columns - 1 - column
                node_id = graph.nodes[index][0]
                x = metrics.outer_padding + visual_column * (metrics.node_width + metrics.column_gap)
                self._positions[node_id] = QRectF(x, y, metrics.node_width, metrics.node_height)
                self._indices[node_id] = index
            y += metrics.node_height + max(metrics.row_gap, (counts.get(row, 0) + 1) * metrics.branch_lane_gap)
        grid_right = metrics.outer_padding + columns * metrics.node_width + (columns - 1) * metrics.column_gap
        lanes = {}
        for edge in graph.edges:
            source = self._positions[edge.source]
            target = self._positions[edge.target]
            source_index = self._indices[edge.source]
            target_index = self._indices[edge.target]
            row = source_index // columns
            # Draw adjacent steps directly, including the vertical turn at each row end.
            if target_index == source_index + 1 and source.top() == target.top():
                points = (
                    [source.topRight() + QPointF(0, source.height() / 2), target.topLeft() + QPointF(0, target.height() / 2)]
                    if row % 2 == 0 else
                    [source.topLeft() + QPointF(0, source.height() / 2), target.topRight() + QPointF(0, target.height() / 2)]
                )
                anchor = QPointF((points[0].x() + points[1].x()) / 2, source.top() - SPACING.related)
            elif target_index == source_index + 1 or (
                target.top() > source.top()
                and target.center().x() == source.center().x()
                and target_index // columns == row + 1
            ):
                points = [QPointF(source.center().x(), source.bottom()), QPointF(target.center().x(), target.top())]
                anchor = QPointF(source.center().x(), (source.bottom() + target.top()) / 2)
            else:
                lane = lanes.get(row, 0)
                lanes[row] = lane + 1
                gutter = source.bottom() + (lane + 1) * metrics.branch_lane_gap
                side = grid_right + metrics.outer_padding + lane * metrics.branch_lane_gap
                target_gutter = target.top() - metrics.branch_lane_gap / 2
                points = [
                    QPointF(source.center().x(), source.bottom()),
                    QPointF(source.center().x(), gutter),
                    QPointF(side, gutter),
                    QPointF(side, target_gutter),
                    QPointF(target.center().x(), target_gutter),
                    QPointF(target.center().x(), target.top()),
                ]
                anchor = QPointF((source.center().x() + side) / 2, gutter)
            self._routes.append((edge, points, anchor))
        right = max([grid_right] + [point.x() for _, points, _ in self._routes for point in points])
        bottom = max([metrics.node_height] + [rect.bottom() for rect in self._positions.values()] +
                     [point.y() for _, points, _ in self._routes for point in points])
        self.setMinimumSize(
            round(right + metrics.label_width / 2 + metrics.outer_padding),
            round(bottom + metrics.outer_padding),
        )

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = theme_for(self.dark)
        painter.fillRect(self.rect(), QColor(theme.panel))
        for edge, points, _ in self._routes:
            path = QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            painter.setPen(QPen(QColor(theme.muted), 1.2))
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
            painter.setBrush(QColor(theme.muted))
            painter.drawPolygon(arrow)
        for edge, _, anchor in self._routes:
            if edge.label == "next":
                continue
            width = min(PLAN_GRAPH.label_width, painter.fontMetrics().horizontalAdvance(edge.label) + 2 * SPACING.related)
            rect = QRectF(anchor.x() - width / 2, anchor.y() - painter.fontMetrics().height(),
                          width, painter.fontMetrics().height())
            painter.fillRect(rect, QColor(theme.panel))
            painter.setPen(QColor(theme.muted))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter,
                             painter.fontMetrics().elidedText(edge.label, Qt.TextElideMode.ElideRight, width))
        for node_id, label in self.graph.nodes:
            rect = self._positions[node_id]
            painter.setPen(QPen(QColor(theme.panel_border), 1))
            painter.setBrush(QColor(theme.field))
            painter.drawPath(_continuous_rect(rect, PLAN_GRAPH.node_radius))
            painter.setPen(QColor(theme.text))
            painter.drawText(rect.adjusted(SPACING.compact, SPACING.related, -SPACING.compact, -SPACING.related),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, label)
        painter.end()
