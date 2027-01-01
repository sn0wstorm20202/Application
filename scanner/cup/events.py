"""activity.jsonl: one event a line, each stored once, only ever added to."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

KEYS = ("of", "id", "symbol", "line", "at", "kind", "price", "text", "mark", "saved")
ID = re.compile(rb'"id": ?"((?:[^"\\]|\\.)*)"')  # the id of a line, as it is written


def make(of: str, symbol: str, line: float, at: int, kind: str, price: float | None, text: str,
         mark: str, saved: str) -> dict:
    return dict(zip(KEYS, (of, f"{of}|{kind}|{at}", symbol, line, at, kind, price, text, mark,
                           saved)))


def _stored(path: Path, ids: set[str]) -> tuple[set[str], bool]:
    """(which of `ids` are stored anywhere in the file, whether its last line is whole).

    The whole file is read, but only a line with one of these ids is parsed. A cut line with
    such an id does not count.
    """
    wanted = {json.dumps(i, ensure_ascii=False)[1:-1].encode("utf-8") for i in ids}
    present, line = set(), b""
    try:
        with open(path, "rb") as file:
            for line in file:
                found = ID.search(line)
                if found and found[1] in wanted:
                    try:
                        present.add(json.loads(line)["id"])
                    except (ValueError, KeyError, TypeError):
                        continue  # cut off, or not readable
    except FileNotFoundError:
        pass
    return present, not line or line.endswith(b"\n")


def add(path: Path, events: list[dict]) -> int:
    """Append what is not there yet, in one write. Returns how many were added."""
    if not events:
        return 0
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    present, whole = _stored(path, {event["id"] for event in events})
    lines = []
    for event in events:
        if event["id"] not in present:
            present.add(event["id"])
            lines.append(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
    if lines:
        with open(path, "ab") as file:
            file.write((("" if whole else "\n") + "".join(lines)).encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
    return len(lines)
