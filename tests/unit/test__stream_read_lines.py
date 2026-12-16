"""Characterize incremental line framing across arbitrary byte and text boundaries."""

from __future__ import annotations

import io
import random

from ka_telemetry import _stream_read_lines as _stream_read


# ── Task 2: the logical-line framer ──────────────────────────────────────────

# Every break `str.splitlines()` recognises, one per entry.
_SEPARATORS = ["\n", "\r", "\r\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", " ", " "]


class _ScriptedHandle:
    """A read handle that answers each `read` with the next scripted chunk, whatever size is asked
    for: the only way to put a boundary exactly where a case needs it."""

    def __init__(self, chunks) -> None:
        self._chunks = list(chunks)
        self._empty = type(self._chunks[0])() if self._chunks else b""

    def read(self, size=-1):
        return self._chunks.pop(0) if self._chunks else self._empty


def _framed(data: bytes, chunk_size: int) -> list[str]:
    return list(_stream_read._logical_lines(io.BytesIO(data), chunk_size))


def _framed_in(chunks) -> list[str]:
    return list(_stream_read._logical_lines(_ScriptedHandle(chunks)))


def test_lines_match_splitlines_for_every_recognised_separator():
    for separator in _SEPARATORS:
        for text in (
            f"a{separator}b{separator}c",
            f"a{separator}b{separator}c{separator}",
            f"{separator}a{separator}{separator}b",
        ):
            for chunk_size in range(1, 9):
                assert _framed(text.encode(), chunk_size) == text.splitlines(), (
                    text,
                    chunk_size,
                )


def test_crlf_split_across_a_chunk_boundary_is_one_break():
    assert _framed_in([b"a\r", b"\nb"]) == ["a", "b"]
    assert _framed_in(["a\r", "\nb"]) == ["a", "b"]
    assert _framed_in([b"a\r", b"\r\nb"]) == ["a", "", "b"]
    assert _framed_in([b"a\r", b"b\r", b"\n"]) == ["a", "b"]
    assert _framed_in([b"a\r", b"\xc3", b"\xa9\nb"]) == ["a", "\u00e9", "b"]


def test_multibyte_character_across_a_chunk_boundary_is_decoded_whole():
    text = "café € \U0001f600\néé"
    for chunk_size in range(1, 8):
        assert _framed(text.encode(), chunk_size) == text.splitlines()


def test_invalid_bytes_decode_with_replacement():
    data = b"a\xffb\n\xc3\x28\n\xe2\x82"
    expected = data.decode("utf-8", errors="replace").splitlines()
    for chunk_size in range(1, 8):
        assert _framed(data, chunk_size) == expected


def test_final_line_without_a_terminator_is_kept():
    assert _framed(b"a\nb", 2) == ["a", "b"]
    assert _framed(b"a\nb\n", 2) == ["a", "b"]
    assert _framed(b"a\nb\r", 2) == ["a", "b"]


def test_blank_lines_are_kept_as_empty_lines():
    for text in ("\n\n\na", "a\n\n\nb\n\n", "\r\r\n\n"):
        for chunk_size in (1, 2, 3, 100):
            assert _framed(text.encode(), chunk_size) == text.splitlines()


def test_empty_file_yields_nothing():
    assert _framed(b"", 4) == []
    assert _framed_in([]) == []


def test_line_longer_than_the_chunk_is_one_line():
    line = "x" * 1000
    assert _framed((line + "\n" + line + "\ny").encode(), 7) == [line, line, "y"]
    assert _framed(line.encode(), 7) == [line]


# Pieces a stream file can hold: plain text, every break `str.splitlines()` recognises, whole
# multibyte characters, and bytes that are not UTF-8 or are a character cut short.
_BYTE_PIECES = [
    b"a", b"b", b" ", *(separator.encode() for separator in _SEPARATORS),
    "é".encode(), "€".encode(), "\U0001f600".encode(),
    b"\xff", b"\x80", b"\xc3", b"\xe2\x82", b"\xf0\x9f",
]


def test_random_byte_mixtures_frame_as_splitlines_divides_their_decoded_text():
    generator = random.Random(2028)
    for _ in range(3000):
        data = b"".join(generator.choice(_BYTE_PIECES) for _ in range(generator.randint(0, 24)))
        expected = data.decode("utf-8", errors="replace").splitlines()
        for chunk_size in (1, 2, 3, 5, 64):
            assert _framed(data, chunk_size) == expected, (data, chunk_size)


