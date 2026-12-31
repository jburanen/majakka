"""Lay out a panel diagram, following the arrows: columns from left to right, or rows from top to
bottom."""

from __future__ import annotations

from dataclasses import dataclass

from majakka.core.plugins.panels import Diagram, Node

NODE_W, NODE_H, GAP_X, GAP_Y, PAD = 150, 36, 56, 16, 4
GAP_DOWN = 24  # between the rows of a vertical one
MAX_W = 440  # a wider label ends in an ellipsis
# Pixels of a label at .85rem, an estimate on the wide side, and around it: padding, border, and
# the mark of a status.
CHAR_W, ROOM, MARK_W = 8, 20, 20


@dataclass(frozen=True)
class Box:
    node: Node
    x: int
    y: int
    w: int = NODE_W


@dataclass(frozen=True)
class Drawing:
    width: int
    height: int
    boxes: list[Box]
    paths: list[str]
    arrows: list[str]  # the heads, at the end of each path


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


def _width(node: Node) -> int:
    """As wide as the label needs, so that it is whole, from NODE_W to MAX_W."""
    need = len(node.label) * CHAR_W + ROOM + (MARK_W if node.status else 0)
    return max(NODE_W, min(MAX_W, need))


def layout(diagram: Diagram) -> Drawing:
    column = _columns(diagram)
    by_column: dict[int, list[Node]] = {}
    for n in diagram.nodes:
        by_column.setdefault(column[n.id], []).append(n)
    if diagram.vertical:
        return _vertical(diagram, by_column)
    tallest = max(len(c) for c in by_column.values())
    height = tallest * (NODE_H + GAP_Y) - GAP_Y + 2 * PAD
    # Every box in a column as wide as the widest of them, so that the arrows line up.
    widths = {c: max(_width(n) for n in nodes) for c, nodes in by_column.items()}
    lefts, x = {}, PAD
    for col in range(max(by_column) + 1):
        lefts[col] = x
        x += widths.get(col, 0) + GAP_X
    boxes = {}
    for col, nodes in by_column.items():
        top = (height - len(nodes) * (NODE_H + GAP_Y) + GAP_Y) // 2
        for i, n in enumerate(nodes):
            boxes[n.id] = Box(n, lefts[col], top + i * (NODE_H + GAP_Y), widths[col])
    paths, arrows = [], []
    for e in diagram.edges:
        a, b = boxes[e.source], boxes[e.target]
        x1, y1 = a.x + a.w, a.y + NODE_H // 2
        x2, y2 = b.x, b.y + NODE_H // 2
        bend = GAP_X // 2
        paths.append(f"M{x1} {y1}C{x1 + bend} {y1} {x2 - bend} {y2} {x2} {y2}")
        arrows.append(f"M{x2} {y2}l-7 -4v8z")
    width = x - GAP_X + PAD
    return Drawing(width, height, list(boxes.values()), paths, arrows)


def _vertical(diagram: Diagram, by_row: dict[int, list[Node]]) -> Drawing:
    """The same from top to bottom, with all boxes as wide as the widest."""
    w = max(map(_width, diagram.nodes))
    width = max(map(len, by_row.values())) * (w + GAP_Y) - GAP_Y + 2 * PAD
    boxes = {}
    for row, nodes in by_row.items():
        left = (width - len(nodes) * (w + GAP_Y) + GAP_Y) // 2
        for i, n in enumerate(nodes):
            boxes[n.id] = Box(n, left + i * (w + GAP_Y), PAD + row * (NODE_H + GAP_DOWN), w)
    paths, arrows = [], []
    for e in diagram.edges:
        a, b = boxes[e.source], boxes[e.target]
        x1, y1 = a.x + w // 2, a.y + NODE_H
        x2, y2 = b.x + w // 2, b.y
        bend = GAP_DOWN // 2
        paths.append(f"M{x1} {y1}C{x1} {y1 + bend} {x2} {y2 - bend} {x2} {y2}")
        arrows.append(f"M{x2} {y2}l-4 -7h8z")
    height = (max(by_row) + 1) * (NODE_H + GAP_DOWN) - GAP_DOWN + 2 * PAD
    return Drawing(width, height, list(boxes.values()), paths, arrows)
