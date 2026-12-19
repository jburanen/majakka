"""Lay out a panel diagram: columns from left to right, following the arrows."""

from __future__ import annotations

from dataclasses import dataclass

from majakka.core.plugins.panels import Diagram, Node

NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 150, 36, 56, 16, 4


@dataclass(frozen=True)
class Box:
    node: Node
    x: int
    y: int


@dataclass(frozen=True)
class Drawing:
    width: int
    height: int
    boxes: list[Box]
    paths: list[str]


def _columns(diagram: Diagram) -> dict[str, int]:
    """Longest path from a start node; arrows that close a loop don't count."""
    outgoing: dict[str, list[str]] = {n.id: [] for n in diagram.nodes}
    for e in diagram.edges:
        outgoing[e.source].append(e.target)
    order: list[str] = []  # reversed topological order
    state: dict[str, int] = {}  # 1 = being visited, 2 = done
    forward: list[tuple[str, str]] = []

    def visit(node: str) -> None:
        state[node] = 1
        for nxt in outgoing[node]:
            if state.get(nxt) == 1:
                continue  # closes a loop
            forward.append((node, nxt))
            if nxt not in state:
                visit(nxt)
        state[node] = 2
        order.append(node)

    for n in diagram.nodes:
        if n.id not in state:
            visit(n.id)
    column = dict.fromkeys(order, 0)
    following: dict[str, list[str]] = {}
    for a, b in forward:
        following.setdefault(a, []).append(b)
    for node in reversed(order):
        for nxt in following.get(node, []):
            column[nxt] = max(column[nxt], column[node] + 1)
    return column


def layout(diagram: Diagram) -> Drawing:
    column = _columns(diagram)
    by_column: dict[int, list[Node]] = {}
    for n in diagram.nodes:
        by_column.setdefault(column[n.id], []).append(n)
    tallest = max(len(c) for c in by_column.values())
    height = tallest * (NODE_H + GAP_Y) - GAP_Y + 2 * PAD
    boxes = {}
    for col, nodes in by_column.items():
        top = (height - len(nodes) * (NODE_H + GAP_Y) + GAP_Y) // 2
        for i, n in enumerate(nodes):
            boxes[n.id] = Box(n, PAD + col * (NODE_W + GAP_X), top + i * (NODE_H + GAP_Y))
    paths = []
    for e in diagram.edges:
        a, b = boxes[e.source], boxes[e.target]
        x1, y1 = a.x + NODE_W, a.y + NODE_H // 2
        x2, y2 = b.x, b.y + NODE_H // 2
        bend = GAP_X // 2
        paths.append(f"M{x1} {y1}C{x1 + bend} {y1} {x2 - bend} {y2} {x2} {y2}")
    width = (max(by_column) + 1) * (NODE_W + GAP_X) - GAP_X + 2 * PAD
    return Drawing(width, height, list(boxes.values()), paths)
