"""What R's parser reads as the same code, and what it keeps apart.

R's syntax tree is the rule. `1 -> x` is `x <- 1`, a name may be written in
backticks or, where a function or an argument is named, as a string, and a
comment is nowhere in it. `x[i, ]` and `x[, i]` are different calls, and so are
`x$a` and `x@a`, and `a::b` and `a:::b`. Each helper here takes tree-sitter-r
nodes, or pairs of a node and its normalized value, and is used for R alone.
"""

from __future__ import annotations

import re

from dryer.shape import K
from dryer.treesitter import descendants

# The operators other languages use for something else, with their spelling in
# the normalized tree. `<-` and `=` both assign, and `**` is `^`. The arrows
# that point right are turned around by `arrange`.
OPERATORS = {
    "<-": "=",
    "->": "=",
    "->>": "<<-",
    "<<-": "<<-",
    "**": "^",
    "|>": "|>",
    ":": ":",
}

_SEPARATE_KINDS = {"@": "slot_operator", ":::": "internal_operator"}
_COVERS_TWO = {"extract_operator", "namespace_operator"}
_EMPTY = K("empty")
_RIGHT_ARROWS = {"->", "->>"}
_RAW_STRING = re.compile(r"""[rR](["'])(-*)[(\[{](.*)[)\]}]\2\1""", re.DOTALL)
_ESCAPED = re.compile(r"\\([\\\"'`])")


def plain_name(text: str) -> str:
    """A name without the backticks or quotes R allows around it."""

    raw = _RAW_STRING.fullmatch(text)
    if raw:
        return raw[3]
    if text[:1] in {"`", '"', "'"}:
        return _ESCAPED.sub(r"\1", text[1:-1])
    return text


def kind(node) -> str:
    """The node type, except where one type covers two R operators."""

    if node.type not in _COVERS_TWO:
        return node.type
    spelled = [child.type for child in node.children if child.type in _SEPARATE_KINDS]
    return _SEPARATE_KINDS[spelled[0]] if spelled else node.type


def is_dots(node, text: str) -> bool:
    """`...` in backticks is still `...`."""

    return node.type == "identifier" and plain_name(text) == "..."


def without_comments(nodes) -> list:
    return [node for node in nodes if node.type != "comment"]


def syntax_problem(root, data: bytes) -> str | None:
    """Where the file stops being R, as "LINE: message", or None.

    tree-sitter-r reads past two expressions on one line with nothing between
    them, which R does not. It also lets through forms R's parser refuses for
    other reasons, such as `a < b < c`: this finds broken syntax and does not
    validate R.
    """

    lines = _error_lines(root) if root.has_error else []
    lines += _run_on_lines(root, data)
    return f"{min(lines)}: R cannot read this line" if lines else None


def _error_lines(root) -> list[int]:
    return [node.start_point[0] + 1 for node in descendants(root) if node.type == "ERROR" or node.is_missing]


def _run_on_lines(root, data: bytes) -> list[int]:
    lines = []
    for block in descendants(root):
        if block.type not in {"program", "braced_expression"}:
            continue
        written = without_comments(block.named_children)
        for before, after in zip(written, written[1:]):
            between = data[before.end_byte : after.start_byte]
            if b";" not in between and b"\n" not in between:
                lines.append(after.start_point[0] + 1)
    return lines


def arrange(node, pairs: list) -> list:
    """The normalized children of `node` in the order and number R gives them."""

    if node.type == "arguments":
        return _fill_empty_slots(pairs)
    if node.type == "argument":
        return _name_argument(pairs)
    if any(child.type in _RIGHT_ARROWS for child, _ in pairs):
        pairs = pairs[::-1]
    return [norm for _, norm in pairs if norm is not None]


def _name_argument(pairs: list) -> list:
    values = [norm for _, norm in pairs if norm is not None]
    if any(child.type == "=" for child, _ in pairs):
        values[0] = K("symbol")
    return values


def _fill_empty_slots(pairs: list) -> list:
    """`x[i, ]` has two slots and the second is empty. `x[]` has none."""

    slots: list = [_EMPTY]
    for child, norm in pairs:
        if child.type == "comma":
            slots.append(_EMPTY)
        elif norm is not None:
            slots[-1] = norm
    return [] if slots == [_EMPTY] else slots
