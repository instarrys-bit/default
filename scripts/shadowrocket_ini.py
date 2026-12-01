"""Comment-aware parser for repeated Shadowrocket INI sections."""
from __future__ import annotations

import re

_HEADER = re.compile(r"^\[([^\]\r\n]+)\]$")


def section_blocks(text: str, name: str) -> list[tuple[int, list[tuple[int, str]]]]:
    """Return every real section block, preserving original 1-based line numbers.

    Lines beginning with # or ; are comments and can never create section
    boundaries, even when they contain text such as "[Rule]".
    """
    if not isinstance(text, str):
        raise TypeError("Shadowrocket config text must be a string")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("section name must be non-empty")
    target = name.strip().strip("[]").strip().casefold()
    blocks: list[tuple[int, list[tuple[int, str]]]] = []
    current_name: str | None = None
    current_start = 0
    current_lines: list[tuple[int, str]] = []

    def finish() -> None:
        if current_name == target:
            blocks.append((current_start, list(current_lines)))

    for line_number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith(("#", ";")):
            if current_name is not None:
                current_lines.append((line_number, raw))
            continue
        match = _HEADER.fullmatch(stripped)
        if match:
            finish()
            current_name = match.group(1).strip().casefold()
            current_start = line_number
            current_lines = []
            continue
        if current_name is not None:
            current_lines.append((line_number, raw))
    finish()
    return blocks


def section_lines(text: str, name: str, *, required: bool = True,
                  unique: bool = False) -> list[tuple[int, str]]:
    """Return the content lines from all matching sections in source order."""
    blocks = section_blocks(text, name)
    if required and not blocks:
        raise ValueError(f"required [{name.strip().strip('[]')}] section is missing")
    if unique and len(blocks) != 1:
        raise ValueError(f"expected one real [{name.strip().strip('[]')}] section; found {len(blocks)}")
    return [line for _, lines in blocks for line in lines]


def section_text(text: str, name: str, *, required: bool = True) -> str:
    """Return all matching section bodies joined in original order."""
    return "\n".join(raw for _, raw in section_lines(text, name, required=required))
