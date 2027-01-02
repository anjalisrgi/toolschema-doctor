"""Shared escaping for GitHub Markdown reports."""

import re
from html import escape


def _markdown_cell(value: str) -> str:
    """Escape a schema value as plain text in a GFM table cell."""
    text = escape(" ".join(value.splitlines()), quote=False)
    return re.sub(r"[\\`*_{}\[\]|~]", lambda match: f"&#{ord(match[0])};", text)
