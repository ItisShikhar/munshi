"""Render model-proposed conditional plans without requiring a web engine."""

import json
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QWidget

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
    """Native scrollable graph with labelled branches, including loops."""

    def __init__(self, graph: PlanGraph, dark: bool, parent=None):
        super().__init__(parent)
        self.graph = graph
        self.dark = dark
        self.setAccessibleName("Proposed plan")
        self.setAccessibleDescription(graph.mermaid())
        self.setMinimumSize(720, max(100, 32 + len(graph.nodes) * 76))

    def paintEvent(self, event):
        del event
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = theme_for(self.dark)
        p.fillRect(self.rect(), QColor(theme.panel))
        positions = {node_id: 16 + index * 76 for index, (node_id, _) in enumerate(self.graph.nodes)}
        outgoing = {}
        for edge in self.graph.edges:
            index = outgoing.get(edge.source, 0)
            outgoing[edge.source] = index + 1
            source_y, target_y = positions[edge.source] + 22, positions[edge.target] + 22
            lane = 260 + index * 22
            path = QPainterPath(QPointF(236, source_y))
            path.lineTo(lane, source_y)
            if edge.source == edge.target:
                path.lineTo(lane, source_y - 30)
                path.lineTo(246, source_y - 30)
                path.lineTo(246, target_y)
            path.lineTo(lane, target_y)
            path.lineTo(236, target_y)
            p.setPen(QPen(QColor(theme.muted), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setBrush(QColor(theme.muted))
            p.drawPolygon(QPolygonF([QPointF(236, target_y), QPointF(242, target_y - 4), QPointF(242, target_y + 4)]))
            p.setPen(QColor(theme.muted))
            label = p.fontMetrics().elidedText(edge.label, Qt.TextElideMode.ElideRight, 380)
            label_rect = QRectF(lane + 4, source_y - 9 + index * 15, 380, 18)
            p.fillRect(label_rect, QColor(theme.panel))
            p.drawText(label_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        for node_id, label in self.graph.nodes:
            rect = QRectF(16, positions[node_id], 220, 44)
            p.setPen(QPen(QColor(theme.panel_border), 1))
            p.setBrush(QColor(theme.field))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(QColor(theme.text))
            p.drawText(rect.adjusted(10, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       p.fontMetrics().elidedText(label, Qt.TextElideMode.ElideRight, 200))
        p.end()
