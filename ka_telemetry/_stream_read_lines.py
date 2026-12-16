"""Frame supplied stream chunks using the logical-line contract of str.splitlines."""

from __future__ import annotations

import codecs
from collections.abc import Iterator
from typing import Any


# The size of one read. A line longer than this is still one line, so the size bounds the work
# done at a time and not the length of anything.
_CHUNK_SIZE = 1 << 20


def _logical_lines(handle: Any, chunk_size: int = _CHUNK_SIZE) -> Iterator[str]:
    """The lines `str.splitlines()` would give for everything `handle` holds, decoded as UTF-8 with
    replacement, read `chunk_size` at a time so only the line still unfinished is carried forward.
    `handle` answers `read(size)` with bytes or text and an empty answer at the end.

    The division is `str.splitlines()`'s own, applied to each chunk, so every break it recognises
    is a break here. Two places need more than that. A chunk can end in a carriage return, which
    ends its line at once and may be the first half of a CRLF: the line feed that opens the next
    chunk is then part of that break and is dropped. A chunk can also end in the middle of a line,
    which is held until the chunk that finishes it."""
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    unfinished: list[str] = []
    drop_line_feed = False
    while True:
        raw = handle.read(chunk_size)
        text = decoder.decode(raw, final=not raw) if isinstance(raw, bytes) else raw
        if text and drop_line_feed:
            text = text.removeprefix("\n")
            drop_line_feed = False
        if text:
            drop_line_feed = text.endswith("\r")
            lines = text.splitlines()
            cut_mid_line = bool(lines[-1]) and text.endswith(lines[-1])
            finished = lines[:-1] if cut_mid_line else lines
            if finished:
                finished[0] = "".join(unfinished) + finished[0]
                unfinished.clear()
                yield from finished
            if cut_mid_line:
                unfinished.append(lines[-1])
        if not raw:
            break
    if unfinished:
        yield "".join(unfinished)


