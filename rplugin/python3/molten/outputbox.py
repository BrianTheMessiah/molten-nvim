"""The box drawn around a cell's virtual output, and the arithmetic that sizes it.

Pure: nothing here touches Neovim, a canvas or an Output. `outputbuffer.py` measures the
display widths (which only Neovim can answer for, since a `─` is three bytes to one column
and a tab is one byte to eight) and hands them in, so every decision about how wide the box
is and what its rules say is assertable without a screen.

WHY THE BOX IS BUILT HERE, and not beside the rules `lua/molten_markers.lua` draws over the
`# @@` markers. Molten hangs a cell's whole output -- the `Out[N]:` header included -- on
ONE extmark's `virt_lines`. A border row would have to be a SECOND extmark's, and two
extmarks with virt_lines on one buffer line draw in the order they were WRITTEN: measured
on a real screen, an extmark set second draws below one set first whatever their ids and
whatever their namespaces, and deleting one and setting it again moves it to the bottom. So
a border added from outside would sit on whichever side of the output was written last, and
would change sides the first time either party rewrote its mark.

That same measurement is why the picture's rows are reserved here too. image.nvim can
reserve them itself through `with_virtual_padding`, but it does so on a second extmark in
its own namespace -- and it rewrites that mark whenever the reserved height changes, which
a cursor move is enough to do. Measured in kitty at 171x60: molten's `Out[2]:` header drew
BELOW the picture, and one `20G` moved the picture down a row. Reserving the rows here puts
header, text, picture and border on one extmark in one order, which is what lets a box
enclose a picture and keep it there.
"""

from typing import List, Optional, Sequence, Set, Tuple

#: The frame. Rounded corners, matching the box `lua/molten_markers.lua` draws around a
#: cell's code. Every one is a BMP box-drawing character: three bytes, one display column.
CORNER_TOP_LEFT = "╭"
CORNER_TOP_RIGHT = "╮"
CORNER_BOTTOM_LEFT = "╰"
CORNER_BOTTOM_RIGHT = "╯"
SIDE = "│"
RULE = "─"

#: What the box's left side costs: the `│` and the space after it. `body_row` sets text past
#: it, and a picture has to be sent to the same column or it paints over the side itself.
INDENT = 2

#: What a body row costs in all: `│ ` on the left and ` │` on the right. Output has to be
#: wrapped to this many columns fewer than the window's text area, or the kernel's own lines
#: wrap into the box's right edge.
COLUMNS = INDENT * 2

#: How the cell's number is written, on the box's TOP rule.
#:
#: Asked for: "move the output name to the top and label it cell output number". It used to
#: sit on the bottom rule, where the keys still are.
#:
#: THE WORDING HAS TO CLEAR TWO THINGS, and each of them is a number a few rows away.
#:
#:  * `lua/molten_markers.lua`'s own top rule, over the cell's `# @@`, says `Cell 11`. Two
#:    top rules a few rows apart both reading `Cell 11` is worse than the bottom rule was,
#:    so this one has to say which of the two boxes it opens. `output` is the word that
#:    does it, and one word is the whole of the difference -- a reader matching the two
#:    boxes up the screen still sees the same `Cell 11` token in both.
#:  * `Out[7]` sits INSIDE this box, one row down, and its 7 is the seventh thing the
#:    KERNEL RAN where this 11 is the eleventh cell in the FILE. They disagree the instant
#:    anything is re-run.
#:
#: So the number stays welded to the word `Cell`, exactly as it is in the code box's rule,
#: and `output` follows as a noun. It cannot be read as a third count, because there is no
#: digit after it. `Output of cell 11` was the alternative and is worse: it ends in a
#: number, one row above an `Out[7]:` that also ends in a number, which is the collision
#: this spelling exists to avoid.
#:
#: Lower case on `output` deliberately -- `Cell 11 Output` reads as two labels.
ORDINAL_TEXT = "Cell %d output"

#: What the top rule puts either side of the label: two glyphs and a space before, one
#: space after -- a fold's summary shape.
#:
#: Every character of both is one display column, which is the invariant the whole module's
#: arithmetic rests on: Python's `len` counts code points, so `len` is a column count here
#: only while nothing wider than one column gets in. `─` is three bytes to one column and
#: passes; a private-use Nerd Font glyph would not.
LABEL_LEAD = RULE * 2 + " "
LABEL_TRAIL = " "

#: What the bottom rule puts either side of the keys it teaches. LABEL_LEAD and
#: LABEL_TRAIL mirrored, read from the right corner inwards, so a label set into a rule
#: sits the same way whichever end of whichever rule it is at: a space against the rule,
#: then the words, then a space and two glyphs against the corner. Measured on a real
#: screen with only `RULE * 2` as the trail, and `\mV VisiData──╯` reads as a word running
#: into the border.
HINT_LEAD = " "
HINT_TRAIL = " " + RULE * 2

#: What separates two keys on the rule. Two spaces, as `switchboard/hintbar.lua` separates
#: its own -- one space and `\mo output \me execute` reads as one phrase.
HINT_SEPARATOR = "  "

#: The fewest rule glyphs that must be left between the number and the keys. Below this the
#: two run together and stop reading as two labels set into a border.
HINT_GAP = 3

#: What a piece of the bottom rule is, which is how `box` knows what to paint it in. Three
#: and not two because the keys are neither the frame nor the cell's number: they are a
#: teaching aid, and the reader's eye should pass over them on the way to the output.
ROLE_FRAME = "frame"
ROLE_ORDINAL = "ordinal"
ROLE_HINT = "hint"

#: What the last row of a cut output says. The count includes this row itself, since it
#: takes the place of a row rather than being added after them.
MORE_LINES_TEXT = "󰁅 %d More Lines "


def image_extent(pictures: Sequence[Tuple[int, int, int]]) -> int:
    """One row past the last row any picture in the output occupies.

    Zero when the output has no pictures, which is what makes it harmless as a floor.

    pictures: `(row, height, width)` per picture, as the output buffer reports them, with
        `row` an index into the output's own rows.
    """
    return max([row + height for row, height, _ in pictures] + [0])


def kept_rows(max_lines: int, extent: int) -> int:
    """How many of the output's own rows the box is allowed to draw.

    THE FRAME IS NOT CHARGED TO THE READER. `virt_text_max_lines` counts the OUTPUT's
    rows -- that is what it counts with the box turned off, and what every molten before
    this fork meant by it. Taking the two rules out of that budget made turning the box on
    silently cost two rows of every output, which is half of why a plot could vanish.

    THE OTHER HALF IS THE FLOOR, AND IT IS THE PICTURE. A row of a picture that the
    truncation cuts is not a row of text lost: `image_rows_visible` takes the whole
    picture off the canvas rather than let it paint over the `More Lines` row, so the
    reader gets an empty frame where the plot was, and a plot is the thing they ran the
    cell to see. So a picture's rows are never among the ones cut.

    Reported, and measured: a 21-row plot in a 22-row output with `virt_text_max_lines`
    at 20 kept 18 rows, and 1 + 21 > 18 took the plot off the canvas. Note that no
    accounting of the two frame rows alone could have saved it -- image.nvim's own
    `max_height` is 24 rows in this configuration against a `virt_text_max_lines` of 20,
    so a full-height figure does not fit in the budget however the frame is counted.

    The floor is bounded, because that `max_height` bounds a picture. `extent + 1` and not
    `extent` because the `More Lines` row REPLACES a row rather than following the kept
    ones, so it has to land past the picture's last row or the plot paints over the very
    marker that says the plot was cut.

    Text after a picture is still cut, and still says how much.

    max_lines: `g:molten_virt_text_max_lines`.
    extent: one past the last row any picture occupies, from `image_extent`.
    """
    return max(1, max_lines, extent + 1)


def truncate(lines: Sequence[str], kept: int) -> List[str]:
    """The output's rows cut to `kept`, the last of them saying how many stand behind it.

    lines: every row of the output, header first.
    kept: how many rows may be drawn, from `kept_rows`.
    """
    if len(lines) <= kept:
        return list(lines)
    return list(lines[: kept - 1]) + [MORE_LINES_TEXT % (len(lines) - kept + 1)]


def label_text(ordinal: Optional[int]) -> str:
    """One cell's number as the top rule writes it.

    ordinal: the cell's 1-indexed position in the file, or None when the output belongs to
        no cell -- a `\\ml` line evaluation, or a cell whose marker has been deleted.
    """
    return "" if ordinal is None else ORDINAL_TEXT % ordinal


def inner_width(
    widths: Sequence[int],
    image_widths: Sequence[int],
    label: str,
    limit: int,
) -> int:
    """How many columns the box's content area gets.

    The widest thing that has to fit inside it, and never wider than the window leaves room
    for. Three things compete: the output's own rows, the pictures among them -- which are
    painted over their rows rather than being text in them, so no row's width mentions one
    -- and the number in the top rule, which needs `len(label) + 3` columns of the rule
    it is set into.

    widths: display columns of each output row, in order.
    image_widths: display columns of each picture in the output.
    label: the top rule's label, from `label_text`; empty for no number.
    limit: the most columns the content area may have, which is the window's text area less
        `COLUMNS`.
    """
    wanted = max(list(widths) + list(image_widths) + [0])
    if label:
        wanted = max(wanted, len(label) + 3)
    return max(1, min(wanted, limit))


def label_rule(inner: int, label: str, left: str, right: str) -> List[Tuple[str, str]]:
    """A rule with one label set into its LEFT end, in the pieces it is painted in.

    A LABEL TOO WIDE FOR ITS RULE IS DROPPED, NOT SQUEEZED, and that is the measured part.
    `inner_width` normally reserves the columns a label needs, but it is also bound by what
    the window leaves, so a narrow enough window clamps the box below them. Writing the
    label out in full then pushes the right corner off the end -- and a box missing a
    corner reads as broken, where a box with no label reads as a box.

    inner: the content area's width in columns, from `inner_width`.
    label: the words to set into the rule; empty for a rule with none.
    left: the corner the rule opens with.
    right: the corner it closes with.
    """
    span = inner + 2
    pieces: List[Tuple[str, str]] = [(left, ROLE_FRAME)]
    used = 0

    if len(LABEL_LEAD) + len(label) + len(LABEL_TRAIL) > span:
        label = ""

    if label:
        pieces.append((LABEL_LEAD, ROLE_FRAME))
        pieces.append((label, ROLE_ORDINAL))
        pieces.append((LABEL_TRAIL, ROLE_FRAME))
        used = len(LABEL_LEAD) + len(label) + len(LABEL_TRAIL)

    pieces.append((RULE * max(0, span - used), ROLE_FRAME))
    pieces.append((right, ROLE_FRAME))
    return pieces


def top_rule(inner: int, label: str = "") -> List[Tuple[str, str]]:
    """The box's top edge, carrying the cell's number, in the pieces it is painted in.

    THE NUMBER IS HERE AND NOT ON THE BOTTOM RULE, which is where it used to be: "move the
    output name to the top and label it cell output number". It is still written over
    dashes that were going to be drawn anyway, so it still costs no row of screen and still
    does not widen the box; only which end of the box it is written at has changed.

    What it gains by moving: the first thing drawn for an output is now the thing that says
    whose output it is. An output taller than the window pushed its own label off the
    bottom of the screen, so a reader scrolling down through one met the `Out[N]:` header
    -- a different number about the same cell -- before anything said which cell they were
    looking at.

    Pieces rather than a string because the label is painted a step out of the rule it sits
    in, and there is no composing two highlight groups inside one chunk.

    inner: the content area's width in columns, from `inner_width`.
    label: the cell's number as `label_text` writes it; empty for no number.
    """
    return label_rule(inner, label, CORNER_TOP_LEFT, CORNER_TOP_RIGHT)


def body_row(line: str, width: int, inner: int) -> Tuple[str, str, str]:
    """One row of output, set inside the box's two sides, in three pieces.

    Three and not one because the frame and the kernel's own words have to be told apart
    AFTERWARDS. The editor reads molten's virt_lines back for two things -- the run state a
    cell's gutter button shows, and the traceback `\\mt` opens -- and both of them take a
    whole virtual line as its text. Given one chunk they read `│ Out[3]: ✓ Done 0.0s │`,
    frame and all. The middle piece carries the output's own highlight and every other
    piece the box's, so a reader can keep one and drop the rest by group, whether or not a
    box was drawn at all.

    The padding goes with the RIGHT side rather than with the text, so the middle piece is
    the row exactly as the kernel wrote it, trailing spaces and all -- or none.

    A row wider than the content area is not cut: it is the kernel's own output and the box
    is decoration, so the box's right side is pushed out rather than the text losing its
    tail.

    line: the row's text.
    width: that text's width in display columns, which is not its length in bytes.
    inner: the content area's width in columns.
    """
    return SIDE + " ", line, " " * max(0, inner - width) + " " + SIDE


def image_row(inner: int) -> Tuple[str, str, str]:
    """One row a picture occupies, in the three pieces it is painted in.

    Three rather than one because the middle piece is what the config counts: it carries a
    highlight of its own, and `molten_images.output_offset` finds the picture by looking for
    that group. Counting a row of spaces instead would also count the blank row of any
    output that happened to have one.

    inner: the content area's width in columns.
    """
    return SIDE + " ", " " * inner, " " + SIDE


def hint_fit(entries: Sequence[Tuple[str, int]], room: int) -> Tuple[str, int]:
    """As many of the hint's keys as `room` columns will hold, and what they measure.

    Taken from the FRONT and dropped from the right, never from the middle: the editor
    sends them in the order a reader wants them, so a box too narrow for all four teaches
    the first two rather than a scattering of whichever happened to be short.

    The widths are given rather than counted. A `─` is three bytes to one column and only
    Neovim can answer that question, which is the same reason every other width in this
    module is handed in.

    entries: `(text, display width)` per key, in the order they are offered.
    room: how many columns the hint may occupy, and nothing else.
    """
    taken: List[str] = []
    width = 0
    for text, columns in entries:
        wanted = width + columns + (len(HINT_SEPARATOR) if taken else 0)
        if wanted > room:
            break
        taken.append(text)
        width = wanted
    return HINT_SEPARATOR.join(taken), width


def bottom_rule(inner: int, hints: Sequence[Tuple[str, int]] = ()) -> List[Tuple[str, str]]:
    """The box's bottom edge, teaching the keys this output answers to.

    The keys go here and not on a row of their own, so they cost no line of screen: they
    are written OVER dashes that were going to be drawn anyway, they never widen the box,
    and a box too narrow for one simply has none.

    THE NUMBER USED TO SHARE THIS RULE and now opens the box instead -- see `top_rule`.
    The keys keep the right-hand end they always had, and gain the room the number was
    using: at the box's own reported width of 54 columns that is three keys before the
    move and all four after it. `HINT_GAP` still holds a run of rule against the left
    corner, so the keys stay a label set into a border rather than a rule that begins with
    words.

    Pieces rather than a string because the keys are painted a step out of the rule they
    sit in, and there is no composing two highlight groups inside one chunk. Every piece
    carries the role it is painted in, which `box` turns into a group.

    inner: the content area's width in columns, from `inner_width`.
    hints: `(text, display width)` per key the rule may teach, in order; empty for none.
    """
    span = inner + 2
    pieces: List[Tuple[str, str]] = [(CORNER_BOTTOM_LEFT, ROLE_FRAME)]
    used = 0

    room = span - len(HINT_LEAD) - len(HINT_TRAIL) - HINT_GAP
    hint, hint_width = hint_fit(hints, max(0, room))

    tail: List[Tuple[str, str]] = []
    if hint:
        tail = [(HINT_LEAD, ROLE_FRAME), (hint, ROLE_HINT), (HINT_TRAIL, ROLE_FRAME)]
        used += len(HINT_LEAD) + hint_width + len(HINT_TRAIL)

    pieces.append((RULE * max(0, span - used), ROLE_FRAME))
    pieces.extend(tail)
    pieces.append((CORNER_BOTTOM_RIGHT, ROLE_FRAME))
    return pieces


def box(
    lines: Sequence[str],
    widths: Sequence[int],
    image_rows: Set[int],
    image_widths: Sequence[int],
    ordinal: Optional[int],
    limit: int,
    hl: str,
    ordinal_hl: str,
    image_hl: str,
    text_hl: str,
    hints: Sequence[Tuple[str, int]] = (),
    hint_hl: str = "",
) -> List[List[Tuple[str, str]]]:
    """Every row of the boxed output, as Neovim's `virt_lines` wants them.

    One list of `(text, highlight)` chunks per screen row: the top rule carrying the cell's
    number, every output row between the two sides, then the bottom rule teaching the keys
    this output answers to.

    lines: the output's rows, header first.
    widths: each row's width in display columns, in the same order.
    image_rows: which of those rows a picture is painted over, as 0-based indices.
    image_widths: display columns of each picture in the output.
    ordinal: the cell's 1-indexed position in the file, or None.
    limit: the most columns the content area may have.
    hl: the highlight group the frame is drawn in.
    ordinal_hl: the group the number is drawn in, a step out of the frame's.
    image_hl: the group a picture's reserved rows are drawn in, which is how the config
        finds them.
    text_hl: the group the kernel's own words are drawn in. Every OTHER group here begins
        `MoltenOutputBox`, which is how a reader tells the output from its frame.
    hints: `(text, display width)` per key the bottom rule may teach, in the order the
        editor offers them; empty for a rule that teaches none.
    hint_hl: the group those keys are drawn in. It has to begin `MoltenOutputBox` like the
        rest of the frame's, or `molten_output.is_frame_row` stops calling the bottom rule
        a frame row and the keys leak into the traceback `\\mt` reads back.
    """
    label = label_text(ordinal)
    inner = inner_width(widths, image_widths, label, limit)
    groups = {ROLE_FRAME: hl, ROLE_ORDINAL: ordinal_hl, ROLE_HINT: hint_hl or hl}
    rows: List[List[Tuple[str, str]]] = [
        [(text, groups[role]) for text, role in top_rule(inner, label)]
    ]
    for index, line in enumerate(lines):
        if index in image_rows:
            left, middle, right = image_row(inner)
            rows.append([(left, hl), (middle, image_hl), (right, hl)])
        else:
            left, text, right = body_row(line, widths[index], inner)
            rows.append([(left, hl), (text, text_hl), (right, hl)])
    rows.append([(text, groups[role]) for text, role in bottom_rule(inner, hints)])
    return rows


def image_offset(row: int) -> int:
    """What image.nvim's `render_offset_top` has to be for a picture on a given box row.

    Three steps, and the last of them is the one that is not guessable:

     1. A picture on the box's virtual line `k`, counting from 1, wants the screen row `k`
        below the anchor LINE's, since an anchor's virt_lines are drawn one screen row per
        index below it.
     2. `row` counts the output's own rows from 0, where 0 is the `Out[N]:` header. The top
        rule pushes those down one and virt_lines count from 1, so `k` is `row + 2`.
     3. image.nvim's renderer works out `absolute_y = screenpos(anchor).row +
        render_offset_top`, and its kitty backend then places at `absolute_y + 1` -- read in
        `backends/kitty/init.lua`, `write_graphics_at(payload, x + 1, y + 1)`, and measured
        as a picture sitting a row low with the offset that step 2 alone gives. So the
        offset asked for is one LESS than the row wanted.

    Which leaves `row + 1`. This is the only place that arithmetic is done. The rows the box
    reserves for a picture and the offset the picture is drawn at are the same accounting,
    and doing it twice is how the picture ends up somewhere the box is not.

    row: the picture's first row, 0-indexed among the output's own rows.
    """
    return row + 1


def image_column(virtual: bool) -> int:
    """Which column of the anchor's window a picture's left edge is sent to.

    The row a picture goes at is `image_offset`; this is the other half of the same
    question, and it was wrong in a way nothing on the screen could show. Molten sent every
    picture to column 0 of the window's text area -- which is where the box's own `│` is --
    so the plot painted over its left side on every row it occupied, and left the last two
    columns of the content area bare on the right. Measured on a real screen at 45x120: the
    box's side sat at column 14 and the picture's first column was written at 14 as well.
    Terminal graphics are painted OVER the grid rather than into it, so the border was still
    in the screen's cells and only the picture was visible there.

    The float keeps 0: it has a border of its own and image.nvim pads inside it.

    virtual: whether this is the inline output, which is the only one drawn in a box.
    """
    return INDENT if virtual else 0


def image_rows_visible(row: int, height: int, kept: int) -> bool:
    """Whether a picture's rows all survived the `virt_text_max_lines` truncation.

    A picture whose rows were cut is a picture painted over whatever the truncation put in
    their place, which is the `󰁅 N More Lines` marker and the box's own bottom rule.

    row: the picture's first row, 0-indexed among the output's own rows.
    height: how many rows the picture occupies.
    kept: how many output rows are actually being drawn.
    """
    return row + height <= kept


def image_placeholder(height: int) -> str:
    """The rows a picture occupies, as text molten hangs on its own extmark.

    One line per row of the picture rather than one line for the whole of it, because these
    are the rows the box has to leave room for; this module's own docstring has why they
    cannot be left to image.nvim.

    A space rather than an empty line: `build_output_text` strips empty trailing lines,
    which would silently give a picture at the end of an output no rows at all.

    height: how many rows the picture occupies.
    """
    return " \n" * height
