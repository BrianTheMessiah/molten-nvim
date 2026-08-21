# Debugging cells

Breakpoints in a project module that a cell imports work with any DAP client, because
the module is a real file on disk. Breakpoints *inside a cell* do not, and the reason is
that nothing in the Jupyter `execute_request` protocol carries where a cell came from.
ipykernel therefore invents a name — `/tmp/ipykernel_<pid>/<murmur2 of the source>.py`
(`ipykernel/compiler.py`) — and a breakpoint set on line 14 of the file you are looking
at can never match a frame. It binds, it reports as verified, and it never fires.

`g:molten_debug_cell_source` closes that gap from molten's side. With it set, every cell
molten sends is prefixed with

```python
# molten-source: /abs/path/to/the/buffer.py
```

followed by exactly enough blank lines that the cell's first line lands on its own line
number in the buffer. A kernel-side helper that recognises the comment can then name the
cell after the buffer, and line numbers already agree.

Off by default, and a no-op for any kernel that does not look for the comment: it sees a
comment and some blank lines.

## What the kernel side has to do

Three things, and only the first two are molten's business:

1. **Name the cell after the marker.** In IPython, patch the compiler instance's
   `get_code_name` to return the marked path. Reading `raw_code` is enough; the marker is
   a comment and no input transform removes it.
2. **Stop IPython eating the padding.** `leading_empty_lines` is one of
   `InteractiveShell.input_transformer_manager.cleanup_transforms`, and it strips exactly
   the blank lines that make the alignment work. Remove it while debugging — ipykernel's
   own debugger removes the same transform for the same reason.
3. **Let the debugger step within a cell.** IPython runs each top-level statement in its
   own `run_code` frame, so a plain step-over leaves the cell and lands in
   `interactiveshell.py`. debugpy has `PYDEVD_IPYTHON_COMPATIBLE_DEBUGGING=1` for this. It
   is read when pydevd is imported, and ipykernel imports pydevd at startup, so it has to
   be in the kernelspec's `env` block rather than set from a cell.

## Limits

- A cell that starts on buffer line 1 gets no prologue, because there is no line above it
  to put the comment on.
- A buffer with no file name gets no prologue.
- A `%%cell magic` must be the first line of a cell, so a magic cell cannot be aligned.
  This is why the option is off by default rather than always on.
