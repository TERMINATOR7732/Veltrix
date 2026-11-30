"""Terminal formatting, styling, and visual rendering utilities for Veltrix CLI/TUI.

Implements restrained, technical visual language:
- Clean ASCII/Unicode table borders
- Adaptive terminal width wrapping and truncation
- Automated secret and credential redaction
- NO emoji icons (uses semantic [OK], [WARN], [FAIL], [INFO] markers)
- Graceful non-interactive and NO_COLOR degradation
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from typing import Any

# Color / Style Codes
_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_BLUE = "\033[34m"
_MAGENTA = "\033[35m"
_CYAN = "\033[36m"
_WHITE = "\033[37m"


def supports_color() -> bool:
    """Determine whether standard output supports ANSI color escapes."""
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("TERM") == "dumb":
        return False
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


def colorize(text: str, color_code: str) -> str:
    """Colorize text if stdout supports color, else return bare text."""
    if supports_color():
        return f"{color_code}{text}{_RESET}"
    return text


def bold(text: str) -> str:
    """Bold text if supported."""
    return colorize(text, _BOLD)


def cyan(text: str) -> str:
    """Cyan text if supported."""
    return colorize(text, _CYAN)


def green(text: str) -> str:
    """Green text if supported."""
    return colorize(text, _GREEN)


def yellow(text: str) -> str:
    """Yellow text if supported."""
    return colorize(text, _YELLOW)


def red(text: str) -> str:
    """Red text if supported."""
    return colorize(text, _RED)


def dim(text: str) -> str:
    """Dim text if supported."""
    return colorize(text, _DIM)


def get_terminal_width(default: int = 80) -> int:
    """Return effective terminal width, clamped to a reasonable minimum."""
    try:
        width = shutil.get_terminal_size((default, 24)).columns
        return max(40, width)
    except Exception:
        return default


# --- Sensitive Data Redaction ---

_SENSITIVE_KEYS = {
    "password",
    "secret",
    "jwt_secret",
    "master_key",
    "api_key",
    "apikey",
    "token",
    "access_token",
    "refresh_token",
    "private_key",
    "credential",
    "authorization",
    "auth_token",
}

_BEARER_PATTERN = re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]+", re.IGNORECASE)


def redact_secrets(val: Any) -> Any:
    """Recursively scrub sensitive keys and tokens from dicts, lists, and strings."""
    if isinstance(val, Mapping):
        redacted_dict: dict[str, Any] = {}
        for k, v in val.items():
            k_str = str(k).lower()
            if any(s in k_str for s in _SENSITIVE_KEYS) and not k_str.endswith("_id"):
                redacted_dict[str(k)] = "********"
            else:
                redacted_dict[str(k)] = redact_secrets(v)
        return redacted_dict
    elif isinstance(val, (list, tuple, set)):
        return [redact_secrets(item) for item in val]
    elif isinstance(val, str):
        return _BEARER_PATTERN.sub(r"\1********", val)
    return val


# --- Structural Formatters ---


def format_header(title: str, subtitle: str = "") -> str:
    """Format high-density top header."""
    width = get_terminal_width()
    bar = "=" * width
    lines = [bar, bold(cyan(f" VELTRIX — {title.upper()}"))]
    if subtitle:
        lines.append(dim(f" {subtitle}"))
    lines.append(bar)
    return "\n".join(lines)


def print_header(title: str, subtitle: str = "") -> None:
    """Print top header to stdout."""
    print(format_header(title, subtitle))


def format_status(label: str, ok: bool, details: str = "") -> str:
    """Format single status indicator line without emojis."""
    tag = green("[OK]") if ok else red("[FAIL]")
    if details:
        return f"{tag} {bold(label)}: {details}"
    return f"{tag} {bold(label)}"


def print_status(label: str, ok: bool, details: str = "") -> None:
    """Print status line to stdout."""
    print(format_status(label, ok, details))


def format_key_values(title: str, pairs: Sequence[tuple[str, Any]]) -> str:
    """Format aligned key-value pairs block."""
    if not pairs:
        return f"{bold(title)}:\n  (None)"

    max_key_len = max(len(str(k)) for k, _ in pairs)
    lines = [bold(title) + ":"]
    for k, v in pairs:
        redacted = redact_secrets(v)
        lines.append(f"  {cyan(str(k).ljust(max_key_len))} : {redacted}")
    return "\n".join(lines)


def print_key_values(title: str, pairs: Sequence[tuple[str, Any]]) -> None:
    """Print aligned key-value block to stdout."""
    print(format_key_values(title, pairs))


def format_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    alignments: Sequence[str] | None = None,
) -> str:
    """Format clean ASCII data grid with adaptive column widths and truncation."""
    if not headers:
        return ""
    if not rows:
        col_names = " | ".join(headers)
        return f"{col_names}\n(No records found)"

    term_width = get_terminal_width()
    num_cols = len(headers)

    # Clean row string values
    str_rows: list[list[str]] = []
    for row in rows:
        row_list: list[str] = []
        for i in range(num_cols):
            val = row[i] if i < len(row) else ""
            row_list.append(str(redact_secrets(val)))
        str_rows.append(row_list)

    # Compute natural widths
    col_widths = [len(h) for h in headers]
    for row_list in str_rows:
        for idx, cell in enumerate(row_list):
            if idx < len(col_widths):
                col_widths[idx] = max(col_widths[idx], len(cell))

    # Total width with borders: " | " between cols + " " padding
    total_width = sum(col_widths) + (3 * (num_cols - 1)) + 4
    if total_width > term_width and num_cols > 1:
        # Scale down wider columns
        excess = total_width - term_width
        max_col_idx = col_widths.index(max(col_widths))
        col_widths[max_col_idx] = max(10, col_widths[max_col_idx] - excess)

    # Header row
    hdr_cells: list[str] = []
    for idx, h in enumerate(headers):
        w = col_widths[idx]
        hdr_cells.append(h[:w].ljust(w))
    hdr_str = " | ".join(hdr_cells)
    divider = "-+-".join("-" * w for w in col_widths)

    out_lines = [bold(hdr_str), divider]

    # Data rows
    for row_list in str_rows:
        cells: list[str] = []
        for idx, cell in enumerate(row_list):
            w = col_widths[idx]
            align = alignments[idx] if alignments and idx < len(alignments) else "left"
            txt = cell
            if len(txt) > w:
                txt = txt[: max(0, w - 3)] + "..."
            if align == "right":
                cells.append(txt.rjust(w))
            else:
                cells.append(txt.ljust(w))
        out_lines.append(" | ".join(cells))

    return "\n".join(out_lines)


def print_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    alignments: Sequence[str] | None = None,
) -> None:
    """Print formatted ASCII table to stdout."""
    print(format_table(headers, rows, alignments))


def format_panel(title: str, content_lines: Sequence[str]) -> str:
    """Format single bordered panel."""
    width = min(get_terminal_width(), 90)
    top = f"+-- {title} " + "-" * max(0, width - len(title) - 6) + "+"
    bottom = "+" + "-" * (width - 2) + "+"

    body: list[str] = []
    for line in content_lines:
        usable_w = width - 4
        sublines = [line[i : i + usable_w] for i in range(0, max(1, len(line)), usable_w)]
        for sub in sublines:
            body.append(f"| {sub.ljust(usable_w)} |")

    return "\n".join([cyan(top), *body, cyan(bottom)])


def print_panel(title: str, content_lines: Sequence[str]) -> None:
    """Print bordered panel to stdout."""
    print(format_panel(title, content_lines))
