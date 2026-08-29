from datetime import datetime
from typing import Any, List, Optional, Tuple, Union

from pynvim import Nvim
from pynvim.api import Buffer, Window

from molten import outputbox
from molten.images import Canvas
from molten.outputchunks import ImageOutputChunk, Output, OutputStatus
from molten.options import MoltenOptions
from molten.position import DynamicPosition, Position
from molten.utils import notify_error


class OutputBuffer:
    nvim: Nvim
    canvas: Canvas

    output: Output

    display_buf: Buffer
    display_win: Optional[Window]
    display_virt_lines: Optional[DynamicPosition]
    extmark_namespace: int
    virt_text_id: Optional[int]
    displayed_status: OutputStatus

    options: MoltenOptions
    lua: Any

    def __init__(self, nvim: Nvim, canvas: Canvas, extmark_namespace: int, options: MoltenOptions):
        self.nvim = nvim
        self.canvas = canvas

        self.output = Output(None)

        self.display_buf = self.nvim.buffers[self.nvim.funcs.nvim_create_buf(False, True)]
        self.display_win = None
        self.display_virt_lines = None
        self.extmark_namespace = extmark_namespace
        self.virt_text_id = None
        self.displayed_status = OutputStatus.HOLD

        self.options = options
        self.nvim.exec_lua("_ow = require('output_window')")
        self.lua = self.nvim.lua._ow

    def _buffer_to_window_lineno(self, lineno: int) -> int:
        return self.lua.calculate_window_position(lineno)

    def _get_header_text(self, output: Output) -> str:
        if output.execution_count is None:
            execution_count = "..."
        else:
            execution_count = str(output.execution_count)

        match output.status:
            case OutputStatus.HOLD:
                status = "* On Hold"
            case OutputStatus.DONE:
                if output.success:
                    status = "✓ Done"
                else:
                    status = "✗ Failed"
            case OutputStatus.RUNNING:
                status = "... Running"
            case OutputStatus.NEW:
                status = ""
            case _:
                raise ValueError("bad output.status: %s" % output.status)

        if output.old:
            old = "[OLD] "
        else:
            old = ""

        if not output.old and self.options.output_show_exec_time and output.start_time:
            start = output.start_time
            end = output.end_time if output.end_time is not None else datetime.now()
            diff = end - start

            days = diff.days
            hours = diff.seconds // 3600
            minutes = diff.seconds // 60
            seconds = diff.seconds - hours * 3600 - minutes * 60
            microseconds = diff.microseconds

            time = ""

            # Days
            if days:
                time += f"{days}d "
            if hours:
                time += f"{hours}hr "
            if minutes:
                time += f"{minutes}m "

            # Microseconds is an int, roundabout way to round to 2 digits
            time += f"{seconds}.{int(round(microseconds, -4) / 10000)}s"
        else:
            time = ""

        if output.status == OutputStatus.NEW:
            return f"Out[_]: Never Run"
        else:
            return f"{old}Out[{execution_count}]: {status} {time}".rstrip()

    def enter(self, anchor: Position) -> bool:
        entered = False
        if self.display_win is None:
            if self.options.enter_output_behavior == "open_then_enter":
                self.show_floating_win(anchor)
            elif self.options.enter_output_behavior == "open_and_enter":
                self.show_floating_win(anchor)
                entered = True
                self.nvim.funcs.nvim_set_current_win(self.display_win)
        elif self.options.enter_output_behavior != "no_open":
            entered = True
            self.nvim.funcs.nvim_set_current_win(self.display_win)
        if entered:
            if self.options.output_show_more:
                self.remove_window_footer()
            if self.options.output_win_hide_on_leave:
                return False
        return True

    def clear_float_win(self) -> None:
        if self.display_win is not None:
            if self.display_win.valid:
                self.nvim.funcs.nvim_win_close(self.display_win, True)
            self.display_win = None
            redraw = False
            for chunk in self.output.chunks:
                if isinstance(chunk, ImageOutputChunk) and chunk.img_identifier is not None:
                    self.canvas.remove_image(chunk.img_identifier)
                    redraw = True
            if redraw:
                self.canvas.present()
        if self.display_virt_lines is not None:
            del self.display_virt_lines
            self.display_virt_lines = None

    def clear_virt_output(self, bufnr: int) -> None:
        if self.virt_text_id is not None:
            self.nvim.funcs.nvim_buf_del_extmark(bufnr, self.extmark_namespace, self.virt_text_id)
        # clear the image too
        redraw = False
        for chunk in self.output.chunks:
            if isinstance(chunk, ImageOutputChunk) and chunk.img_identifier is not None:
                self.canvas.remove_image(chunk.img_identifier)
                redraw = True
        if redraw:
            self.canvas.present()

    def set_win_option(self, option: str, value) -> None:
        if self.display_win:
            self.nvim.api.set_option_value(
                option,
                value,
                {"scope": "local", "win": self.display_win.handle},
            )

    def build_output_text(
        self, shape, buf: int, virtual: bool
    ) -> Tuple[List[str], int, List[Tuple[int, int, int]]]:
        """The output's rows, its height, and where each picture among them sits.

        The third return is one `(row, height, width)` per picture, with `row` an index
        into the returned lines. The box drawn round virtual output needs it twice over:
        to leave those rows blank rather than bordering a space, and to tell image.nvim
        which row to paint at. Both are the same number, worked out once.

        shape: the (col, row, width, height) the chunks are placed against.
        buf: the buffer the output belongs to.
        virtual: whether this is the inline output rather than the float's.
        """
        lineno = 1 # we add a status line at the top in the end
        lines_str = ""
        # images are rendered with virtual lines by image.nvim
        virtual_lines = 0
        pictures: List[Tuple[int, int, int]] = []
        if len(self.output.chunks) > 0:
            x = 0
            for chunk in self.output.chunks:
                y = lineno
                if virtual:
                    y = shape[1]
                # Where this chunk's first line lands, counted before it is added and
                # before the header goes in front of everything. Read here rather than
                # after, so a chunk spanning several lines is recorded at its first.
                start = lines_str.count("\n")
                chunktext, virt_lines = chunk.place(
                    buf,
                    self.options,
                    x,
                    y,
                    shape,
                    self.canvas,
                    virtual,
                    winnr=self.nvim.current.window.handle if virtual else None,
                )
                if isinstance(chunk, ImageOutputChunk) and chunk.img_identifier is not None:
                    size = self.canvas.img_size(chunk.img_identifier)
                    pictures.append((start, size["height"], size["width"]))
                lines_str += chunktext
                lineno += chunktext.count("\n")
                virtual_lines += virt_lines
                x = len(lines_str) - lines_str.rfind("\n")

            limit = self.options.limit_output_chars
            if limit and len(lines_str) > limit:
                lines_str = lines_str[:limit]
                lines_str += f"\n...truncated to {limit} chars\n"

            lines = lines_str.split("\n")
            lineno = len(lines) + virtual_lines
        else:
            lines = []

        # Remove trailing empty lines
        while len(lines) > 0 and lines[-1] == "":
            lines.pop()

        lines.insert(0, self._get_header_text(self.output))
        # The header pushed every recorded row down by one. A picture whose rows the
        # character limit above cut away is dropped rather than reported off the end.
        pictures = [(row + 1, height, width) for row, height, width in pictures]
        pictures = [p for p in pictures if p[0] < len(lines)]
        return lines, len(lines) - 1 + virtual_lines, pictures

    def show_virtual_output(self, anchor: Position) -> None:
        if self.displayed_status == OutputStatus.DONE and self.virt_text_id is not None:
            return
        offset = self.calculate_offset(anchor) if self.options.cover_empty_lines else 0
        self.displayed_status = self.output.status

        buf = self.nvim.buffers[anchor.bufno]

        # clear the existing virtual text
        if self.virt_text_id is not None:
            self.nvim.funcs.nvim_buf_del_extmark(
                anchor.bufno, self.extmark_namespace, self.virt_text_id
            )
            self.virt_text_id = None

        win = self.nvim.current.window
        win_info = self.nvim.funcs.getwininfo(win.handle)[0]
        win_col = win_info["wincol"]
        win_row = anchor.lineno + offset
        win_width = win_info["width"] - win_info["textoff"]
        win_height = win_info["height"]
        last = self.nvim.funcs.line("$")

        if self.options.virt_lines_off_by_1 and win_row < last - 1:
            win_row += 1

        if win_row > last:
            win_row = last

        # With the box drawn, the kernel's own lines are wrapped against its inside rather
        # than the window's, or a line as wide as the window wraps into the border at its
        # right. Without it, the window's text area is the whole of what there is.
        boxed = self.options.output_box
        inner_limit = max(1, win_width - outputbox.COLUMNS) if boxed else win_width
        shape = (
            win_col,
            win_row,
            inner_limit,
            win_height,
        )
        lines, _, pictures = self.build_output_text(shape, anchor.bufno, True)
        virt_lines = (
            self._boxed_lines(lines, pictures, inner_limit, anchor)
            if boxed
            else self._plain_lines(lines)
        )

        self.virt_text_id = buf.api.set_extmark(
            self.extmark_namespace,
            win_row,
            0,
            {"virt_lines": virt_lines},
        )
        self.canvas.present()

    def _plain_lines(self, lines: List[str]) -> List[List[Tuple[str, str]]]:
        """Molten's own virtual lines, one chunk each, with no box drawn round them.

        What `g:molten_output_box` being off means, and what every molten before this fork
        did. The first of these lines is the status header, and two of this config's live
        suites read it as their whole contract -- which is why the box is an option and not
        a change of behaviour.

        lines: every row of the output, header first.
        """
        count = len(lines)
        if count > self.options.virt_text_max_lines:
            lines = lines[: self.options.virt_text_max_lines - 1]
            lines.append(f"󰁅 {count - self.options.virt_text_max_lines + 1} More Lines ")
        return [[(line, self.options.hl.virtual_text)] for line in lines]

    def _boxed_lines(
        self,
        lines: List[str],
        pictures: List[Tuple[int, int, int]],
        inner_limit: int,
        anchor: Position,
    ) -> List[List[Tuple[str, str]]]:
        """The output set inside a box, with every picture's rows reserved among them.

        The pictures are told where to paint here rather than left to the editor, and
        before `present`, so that a picture's FIRST paint already lands on the rows the box
        reserved. Left to realignment it would paint at the anchor's own screen row -- over
        the code -- until a cursor move recomputed the offset.

        lines: every row of the output, header first.
        pictures: `(row, height, width)` per picture, as `build_output_text` reports them.
        inner_limit: the most columns the content area may have.
        anchor: where the output is hung, which is the cell's last line.
        """
        lines = self._truncate_output(lines, pictures)
        visible = self._visible_pictures(pictures, len(lines))

        image_rows = set()
        for _, row, height, _ in visible:
            image_rows.update(range(row, row + height))

        rows = outputbox.box(
            lines,
            [self.nvim.funcs.strdisplaywidth(line) for line in lines],
            image_rows,
            [width for _, _, _, width in visible],
            self._cell_ordinal(anchor),
            inner_limit,
            self.options.hl.box,
            self.options.hl.box_ordinal,
            self.options.hl.box_image,
            self.options.hl.virtual_text,
            self._box_hints(),
            self.options.hl.box_hint,
        )
        for chunk, row, _, _ in visible:
            self.canvas.set_offset(chunk.img_identifier, outputbox.image_offset(row))
        return rows

    def _truncate_output(
        self, lines: List[str], pictures: List[Tuple[int, int, int]]
    ) -> List[str]:
        """The output's rows cut to what fits, with a row saying what was cut.

        The arithmetic is `outputbox.kept_rows`, and its docstring has why the frame is
        not charged to the budget and why a picture's rows are never the ones cut. Both
        halves are the same bug: a plot that silently was not there.

        lines: every row of the output, header first.
        pictures: `(row, height, width)` per picture, as `build_output_text` reports them.
        """
        kept = outputbox.kept_rows(
            self.options.virt_text_max_lines, outputbox.image_extent(pictures)
        )
        return outputbox.truncate(lines, kept)

    def _visible_pictures(
        self, pictures: List[Tuple[int, int, int]], kept: int
    ) -> List[Tuple[ImageOutputChunk, int, int, int]]:
        """The pictures whose rows all survived the truncation, paired with their chunks.

        One whose rows were cut is taken off the canvas rather than left to paint over
        whatever the truncation put in their place -- the `More Lines` row, and the box's
        own bottom rule.

        The pairing is by position: `build_output_text` walks the chunks in order and
        records one entry per picture chunk it places, so the two lists agree index for
        index. A picture the character limit cut is already absent from both.

        pictures: `(row, height, width)` per picture, as `build_output_text` reports them.
        kept: how many output rows are actually being drawn.
        """
        chunks = [
            chunk
            for chunk in self.output.chunks
            if isinstance(chunk, ImageOutputChunk) and chunk.img_identifier is not None
        ]
        visible = []
        for chunk, (row, height, width) in zip(chunks, pictures):
            if outputbox.image_rows_visible(row, height, kept):
                visible.append((chunk, row, height, width))
            elif chunk.img_identifier is not None:
                self.canvas.remove_image(chunk.img_identifier)
        return visible

    def _box_hints(self) -> List[Tuple[str, int]]:
        """The keys the bottom rule may teach, as `(text, display width)` in offered order.

        Asked of the editor for the same reason the cell's number is: only it knows what is
        mapped, and a list written here would be a second declaration of keys the editor
        already declares -- which is the one thing a hint must not be, since a hint that
        disagrees with the keymap is worse than none.

        Widths come back measured rather than counted, because `strdisplaywidth` is the
        only thing that can answer how wide a string is on this screen, and the rule is
        sized in columns.

        Empty for any configuration that does not provide `molten_hint`, which is every
        configuration but this one: the rule is then drawn with its number and no keys.
        """
        try:
            entries = self.nvim.exec_lua(
                "local ok, hint = pcall(require, 'molten_hint')\n"
                "if not ok or not hint.entries then return {} end\n"
                "return hint.entries()"
            )
        except Exception:
            return []
        if not isinstance(entries, list):
            return []
        hints = []
        for entry in entries:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                text, width = entry
                # `bytes` and not just `str`: whether msgpack strings arrive decoded is a
                # property of the session the remote-plugin host happened to open, not of
                # this call, and a hint that silently became `b'\\mo output'` would be
                # drawn with the quotes in it.
                if isinstance(text, bytes):
                    text = text.decode("utf-8", "replace")
                if isinstance(text, str) and isinstance(width, int):
                    hints.append((text, width))
        return hints

    def _cell_ordinal(self, anchor: Position) -> Optional[int]:
        """Which cell of the file this output belongs to, counting from one.

        `Out[7]` in the header is the seventh thing the KERNEL ran; this is the seventh
        cell in the FILE, and the two part company the moment anything is re-run. The
        editor is the only one that can answer it, since molten never parses the markers.

        None whenever the editor has no answer -- a line evaluation, a buffer with no
        markers, or a configuration that does not provide `molten_cells` at all, which is
        every configuration but this one. The box is then drawn with no number rather than
        not drawn.

        anchor: where the output is hung, which is the cell's LAST line, not its marker.
        """
        try:
            ordinal = self.nvim.exec_lua(
                "local ok, cells = pcall(require, 'molten_cells')\n"
                "if not ok or not cells.ordinal_at then return nil end\n"
                "local buf, lnum = ...\n"
                "return cells.ordinal_at(buf, lnum)",
                anchor.bufno,
                anchor.lineno + 1,
            )
        except Exception:
            return None
        return ordinal if isinstance(ordinal, int) else None

    def calculate_offset(self, anchor: Position) -> int:
        offset = 0
        lineno = anchor.lineno
        while lineno > 0:
            current_line = self.nvim.funcs.nvim_buf_get_lines(
                anchor.bufno,
                lineno,
                lineno + 1,
                False,
            )[0]
            is_comment = False
            for x in self.options.cover_lines_starting_with:
                if current_line.startswith(x):
                    is_comment = True
                    break
            if current_line != "" and not is_comment:
                return offset
            else:
                lineno -= 1
                offset -= 1
        # Only get here if current_pos.lineno == 0
        return 0

    def show_floating_win(self, anchor: Position) -> None:
        win = self.nvim.current.window
        win_col = 0
        offset = 0
        if self.options.cover_empty_lines:
            offset = self.calculate_offset(anchor)
            win_row = self._buffer_to_window_lineno(anchor.lineno + offset) + 1
        else:
            win_row = self._buffer_to_window_lineno(anchor.lineno + 1)

        if win_row <= 0:  # anchor position is off screen
            return
        win_width = win.width
        win_height = win.height

        border_w, border_h = border_size(self.options.output_win_border)

        win_height -= border_h
        win_width -= border_w

        # Clear buffer:
        self.display_buf.api.set_lines(0, -1, False, [])

        sign_col_width = 0
        text_off = self.nvim.funcs.getwininfo(win.handle)[0]["textoff"]
        if not self.options.output_win_cover_gutter:
            sign_col_width = text_off

        shape = (
            win_col + sign_col_width,
            win_row,
            win_width - sign_col_width,
            win_height,
        )
        # The float has a border of its own and image.nvim reserves the picture's rows
        # inside it, so the third return -- where each picture sits among the box's rows --
        # means nothing here.
        lines, real_height, _ = self.build_output_text(shape, self.display_buf.number, False)

        # You can't append lines normally, there will be a blank line at the top
        self.display_buf[0] = lines[0]
        self.display_buf.append(lines[1:])
        self.nvim.api.set_option_value(
            "filetype", "molten_output", {"buf": self.display_buf.handle}
        )

        # Open output window
        # assert self.display_window is None
        if win_row < win_height:
            border = self.options.output_win_border
            max_height = min(real_height + 1, self.options.output_win_max_height)
            height = min(win_height - win_row, max_height)

            cropped = False
            if (
                height == win_height - win_row and max_height > height
            ):  # It didn't fit on the screen
                if self.options.output_crop_border and type(border) == list:
                    cropped = True
                    # Expand the border, so top and bottom can change independently
                    border = [border[i % len(border)] for i in range(8)]
                    border[5 % len(border)] = ""
                    height += 1

            if self.options.use_border_highlights:
                border = self.set_border_highlight(border)

            win_opts = {
                "relative": "win",
                "row": shape[1],
                "col": shape[0],
                "width": min(shape[2], self.options.output_win_max_width),
                "height": height,
                "border": border,
                "focusable": False,
            }
            if self.options.output_win_style:
                win_opts["style"] = self.options.output_win_style
            if (
                self.options.output_show_more
                and not cropped
                and height == self.options.output_win_max_height
            ):
                # the entire window size is shown, but the buffer still has more lines to render
                hidden_lines = len(self.display_buf) - height
                if self.options.output_win_cover_gutter and type(border) == list:
                    border_pad = border[5 % len(border)][0] * text_off
                    win_opts["footer"] = [
                        (border_pad, border[5 % len(border)][1]),
                        (f" 󰁅 {hidden_lines} More Lines ", self.options.hl.foot),
                    ]
                else:
                    win_opts["footer"] = [(f" 󰁅 {hidden_lines} More Lines ", self.options.hl.foot)]
                win_opts["footer_pos"] = "left"

            if self.display_win is None or not self.display_win.valid:  # open a new window
                self.display_win = self.nvim.api.open_win(
                    self.display_buf.number,
                    False,
                    win_opts,
                )
                hl = self.options.hl
                self.set_win_option("winhighlight", f"Normal:{hl.win},NormalNC:{hl.win_nc}")
                # TODO: Refactor once MoltenOutputWindowOpen autocommand is a thing.
                # note, the above setting will probably stay there, just so users can set highlights
                # with their other highlights
                self.set_win_option("wrap", self.options.wrap_output)
                self.set_win_option("cursorline", False)
                self.canvas.present()
            else:  # move the current window
                self.display_win.api.set_config(win_opts)

            if self.display_virt_lines is not None:
                del self.display_virt_lines
                self.display_virt_lines = None

            if self.options.output_virt_lines or self.options.cover_empty_lines:
                virt_lines_y = anchor.lineno
                if self.options.cover_empty_lines:
                    virt_lines_y += offset
                virt_lines_height = max_height + border_h
                if self.options.virt_lines_off_by_1:
                    virt_lines_y += 1
                    virt_lines_height -= 1
                self.display_virt_lines = DynamicPosition(
                    self.nvim, self.extmark_namespace, anchor.bufno, virt_lines_y, 0
                )
                self.display_virt_lines.set_height(virt_lines_height)

    def set_border_highlight(self, border):
        hl = self.options.hl.border_norm
        if not self.output.success:
            hl = self.options.hl.border_fail
        elif self.output.status == OutputStatus.DONE:
            hl = self.options.hl.border_succ

        if type(border) == str:
            notify_error(
                self.nvim,
                "`use_border_highlights` only works when `output_win_border` is specified as a table",
            )
            return border

        for i in range(len(border)):
            match border[i]:
                case [str(_), *_]:
                    border[i][1] = hl
                case str(_):
                    border[i] = [border[i], hl]

        return border

    def remove_window_footer(self) -> None:
        if self.display_win is not None:
            self.display_win.api.set_config({"footer": ""})


def border_size(border: Union[str, List[str], List[List[str]]]):
    width, height = 0, 0
    match border:
        case list(b):
            height += border_char_size(1, b)
            height += border_char_size(5, b)
            width += border_char_size(7, b)
            width += border_char_size(3, b)
        case "rounded" | "single" | "double" | "solid":
            height += 2
            width += 2
        case "shadow":
            height += 1
            width += 1
    return width, height


def border_char_size(index: int, border: Union[List[str], List[List[str]]]):
    match border[index % len(border)]:
        case str(ch) | [str(ch), _]:
            return len(ch)
        case _:
            return 0
