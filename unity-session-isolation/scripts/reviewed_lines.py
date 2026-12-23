"""Combine disjoint edits to reviewed UTF-8 sources. No file or project access."""
from __future__ import annotations

from codecs import BOM_UTF8
import re


def _lines(data: bytes) -> list[bytes]:
    if not isinstance(data, bytes):
        raise ValueError("expected UTF-8 source bytes")
    body = data.removeprefix(BOM_UTF8)
    text = body.decode("utf-8")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufeff]", text):
        raise ValueError("binary or unsupported source text")
    return body.splitlines(keepends=True)


def _matches(a, b):
    """Take the earliest possible end in b, then the latest in a, at each step."""
    # Bit-parallel longest common subsequence. In a prefix of a, bit j is set
    # when extending b through line j increases the matched length. Subtraction
    # selects the first eligible match in each gap between previously set bits.
    if len(a) * len(b) > 512_000_000:
        raise ValueError("source too large to establish unique line positions")
    masks = dict.fromkeys(a, 0)
    for j, line in enumerate(b):
        if line in masks:
            masks[line] |= 1 << j
    rows = []
    row = 0
    for line in a:
        choices = row | masks[line]
        row = choices & ~(choices - ((row << 1) | 1))
        rows.append(row)

    result = []
    j = len(b)
    for i in range(len(a) - 1, -1, -1):
        j = (rows[i] & ((1 << j) - 1)).bit_length()
        if not j:
            break
        if a[i] == b[j - 1]:
            j -= 1
            result.append((i, j))
    result.reverse()
    return result


def _edits(base, other):
    # Swapping the inputs chooses the opposite extreme. If the last pair
    # agrees, it is unique (a pair later in both would extend the sequence).
    # This argument repeats for the prefixes preceding every matched pair.
    matches = _matches(base, other)
    if matches != [(i, j) for j, i in _matches(other, base)]:
        raise ValueError("ambiguous line positions")
    start = offset = 0
    for end, limit in matches + [(len(base), len(other))]:
        if start != end or offset != limit:
            yield start, end, tuple(other[offset:limit])
        start, offset = end + 1, limit + 1


def combine(base: bytes, proposed: bytes, live: bytes) -> bytes:
    """Return a candidate for review, or raise ValueError on any uncertainty."""
    sources = base, proposed, live
    original, ours, theirs = map(_lines, sources)
    if len({data.startswith(BOM_UTF8) for data in sources}) != 1:
        raise ValueError("UTF-8 BOM changed")
    if proposed == live or live == base:
        return proposed
    if proposed == base:
        return live

    # If the changes lie on opposite sides of an intact, unique block, keep
    # each edited half verbatim. Repeated braces inside a half do not matter.
    for left, right in ((ours, theirs), (theirs, ours)):
        suffix = 0
        while suffix < min(len(original), len(left)) and original[-suffix-1] == left[-suffix-1]:
            suffix += 1
        prefix = 0
        while prefix < min(len(original), len(right)) and original[prefix] == right[prefix]:
            prefix += 1
        split = len(original) - suffix
        if prefix - split >= 3 and any(
                len(line.strip()) >= 6 and original.count(line) == left.count(line) == right.count(line) == 1
                for line in original[split:prefix]):
            return (BOM_UTF8 if base.startswith(BOM_UTF8) else b"") + b"".join(
                left[:len(left)-suffix] + right[split:])

    # Identical hunks count once. Inserts claim their boundary as well, so
    # neither another insert nor a replacement touching it can change order.
    edits = set(_edits(original, ours)) | set(_edits(original, theirs))
    output = [BOM_UTF8] if base.startswith(BOM_UTF8) else []
    cursor = 0
    previous_start = None
    for start, end, lines in sorted(edits):
        touches_insert = previous_start is not None and (previous_start == cursor or start == end)
        if start < cursor or (start == cursor and touches_insert):
            raise ValueError(f"overlapping edits at line {start + 1}")
        output.extend(original[cursor:start])
        output.extend(lines)
        cursor = end
        previous_start = start
    output.extend(original[cursor:])
    return b"".join(output)
