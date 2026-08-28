"""The box drawn around a cell's virtual output, and the arithmetic that sizes it.

Pure: nothing here touches Neovim, a canvas or an Output. `outputbuffer.py` measures
the display widths (which only Neovim can answer for, since a `─` is three bytes to one
column and a tab is one byte to eight) and hands them in, so every decision about how
wide the box is and what its rules say is assertable without a screen.

Why the box lives in the plugin at all, rather than beside the rules the config draws
over the `# @@` markers: molten hangs a cell's whole output -- the `Out[N]:` header
included -- on ONE extmark's `virt_lines`. A border row would have to be a SECOND
extmark's, and Neovim orders virt_lines on a row by extmark id, so which side of the
output the border landed on would change the first time a cell was re-run. The rows are
built here, so the box is built here too.
"""

from typing import Dict, List, Optional, Tuple

#: The frame. Rounded corners, matching the box the config draws around a cell's code.
#: Every one is a BMP box-drawing character: three bytes, one display column.
CORNER_TOP_LEFT = "╭"
CORNER_TOP_RIGHT = "╮"
CORNER_BOTTOM_LEFT = "╰"
CORNER_BOTTOM_RIGHT = "╯"
SIDE = "│"
RULE = "─"

#: What a body row costs: `│ ` on the left and ` │` on the right. Output has to be
#: wrapped to this many columns fewer than the window, or it wraps into its own border.
COLUMNS = 4

#: How the cell's number is written, and the word is the whole point. `Out[7]` a row
#: above is the seventh thing this KERNEL RAN; this 3 is the third cell in the FILE, and
#: the two disagree the instant anything is re-run. The config spells it the same way in
#: `molten_markers.ORDINAL_TEXT`, over the cell's own top rule; the two are pinned
#: against each other by the suite rather than shared, since neither side can import the
#: other.
ORDINAL_TEXT = "Cell %d"

#: What the bottom rule puts either side of the number: two glyphs and a space before,
#: one space after -- a fold's summary shape, and the config's `rule_parts` shape.
LABEL_LEAD = RULE * 2 + " "
LABEL_TRAIL = " "


def label_text(ordinal: Optional[int]) -> str:
    """One cell's number as the bottom rule writes it.

    ordinal: the cell's 1-indexed position in the file, or None when the output belongs
        to no cell -- a `\\ml` line evaluation, or a cell whose marker has been deleted.
    """
    return "" if ordinal is None else ORDINAL_TEXT % ordinal


def inner_width(
    widths: List[int],
    image_widths: List[int],
    label: str,
    limit: int,
) -> int:
    """How many columns the box's content area gets.

    The widest thing that has to fit inside it, and never wider than the window leaves
    room for. Three things compete: the output's own rows, the pictures among them --
    which are painted over the row rather than being text in it, so no row's width
    mentions them -- and the number in the bottom rule, which needs `len(label) + 3`
    columns of the rule it is set into.

    widths: display columns of each output row, in order.
    image_widths: display columns of each picture in the output.
    label: the bottom rule's label, from `label_text`; empty for no number.
    limit: the most columns the content area may have, which is the window's text area
        less `COLUMNS`.
    """
    wanted = max(widths + image_widths + [0])
    if label:
        wanted = max(wanted, len(label) + 3)
    return max(1, min(wanted, limit))


def top_rule(inner: int) -> str:
    """The box's top edge, as one string.

    inner: the content area's width in columns, from `inner_width`.
    """
    return CORNER_TOP_LEFT + RULE * (inner + 2) + CORNER_TOP_RIGHT


def body_row(line: str, width: int, inner: int) -> str:
    """One row of output, set inside the box's two sides.

    A row wider than the content area is not cut: it is the kernel's own output and the
    box is decoration, so its right side is pushed out rather than the text losing its
    tail.

    line: the row's text.
    width: that text's width in display columns, which is not its length in bytes.
    inner: the content area's width in columns.
    """
    return SIDE + " " + line + " " * max(0, inner - width) + " " + SIDE


def bottom_rule(inner: int, label: str) -> List[Tuple[str, bool]]:
    """The box's bottom edge, in the pieces it is painted in.

    The number goes HERE and not on a row of its own, so it costs no line of screen --
    the same trick `switchboard.render`'s badge plays with `└─d─┘`. Pieces rather than a
    string because the number is painted a step out of the rule it sits in, and there is
    no composing two highlight groups inside one chunk. Each piece carries whether it is
    the number.

    inner: the content area's width in columns.
    label: the bottom rule's label, from `label_text`; empty for no number.
    """
    span = inner + 2
    if not label:
        return [(CORNER_BOTTOM_LEFT + RULE * span + CORNER_BOTTOM_RIGHT, False)]
    trail = span - len(LABEL_LEAD) - len(label) - len(LABEL_TRAIL)
    return [
        (CORNER_BOTTOM_LEFT + LABEL_LEAD, False),
        (label, True),
        (LABEL_TRAIL + RULE * max(0, trail) + CORNER_BOTTOM_RIGHT, False),
    ]


def box(
    lines: List[str],
    widths: List[int],
    image_widths: List[int],
    ordinal: Optional[int],
    limit: int,
    hl: str,
    ordinal_hl: str,
) -> List[List[Tuple[str, str]]]:
    """Every row of the boxed output, as Neovim's `virt_lines` wants them.

    One list of `(text, highlight)` chunks per screen row: the top rule, every output
    row between the two sides, then the bottom rule carrying the cell's number.

    lines: the output's rows, header first.
    widths: each row's width in display columns, in the same order.
    image_widths: display columns of each picture in the output.
    ordinal: the cell's 1-indexed position in the file, or None.
    limit: the most columns the content area may have.
    hl: the highlight group the frame is drawn in.
    ordinal_hl: the group the number is drawn in, a step out of the frame's.
    """
    label = label_text(ordinal)
    inner = inner_width(widths, image_widths, label, limit)
    rows: List[List[Tuple[str, str]]] = [[(top_rule(inner), hl)]]
    for index, line in enumerate(lines):
        rows.append([(body_row(line, widths[index], inner), hl)])
    rows.append([(text, ordinal_hl if is_label else hl) for text, is_label in bottom_rule(inner, label)])
    return rows


def image_offset(row: int) -> int:
    """How many screen rows sit above a picture's first row, counted from its anchor.

    What image.nvim's `render_offset_top` has to be: it adds this to the screen row of
    the anchor LINE, so row 1 is the box's top rule. `row` counts from the header, which
    the top rule pushes down by one, and `render_offset_top` is 1-based where `row` is
    0-based -- hence the two.

    This is the only place that arithmetic is done. The rows the box reserves for a
    picture and the offset the picture is drawn at are the same accounting, and doing it
    twice is how the picture ends up somewhere the box is not.

    row: the picture's first row, 0-indexed among the output's own rows.
    """
    return row + 2


def image_rows_visible(row: int, height: int, kept: int) -> bool:
    """Whether a picture's rows all survived the `virt_text_max_lines` truncation.

    row: the picture's first row, 0-indexed among the output's own rows.
    height: how many rows the picture occupies.
    kept: how many output rows are actually being drawn.
    """
    return row + height <= kept


def image_placeholder(height: int) -> str:
    """The rows a picture occupies, as text molten hangs on its own extmark.

    One space per row rather than one row for the whole picture, and that is the hinge of
    the whole arrangement. image.nvim can reserve the rows itself through
    `with_virtual_padding`, but it does so on a SECOND extmark whose id is the image's own
    small internal id -- and Neovim orders virt_lines on a row by extmark id, so those
    rows always drew ABOVE molten's freshly allocated one. The picture therefore appeared
    above its own `Out[N]:` header, painted over the code. Measured under a pty at 45x120.

    Reserving them here puts every row of the output -- header, text, picture and border
    -- on one extmark, in one order, which is what lets a box enclose the picture.

    height: how many rows the picture occupies.
    """
    return " \n" * height
