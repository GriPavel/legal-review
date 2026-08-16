#!/usr/bin/env python3
"""Shared HTML and CSS-scalar safety helpers for legal-review reports."""
from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlparse


# Kept in sync with the proven legacy renderer.  The extra isolate range covers
# the modern bidi controls with the same invisible-text risk as overrides.
CONTROL_CHARS_PATTERN = re.compile(
    "[\x00-\x1f\x7f-\x9f"
    "​-‏"  # zero-width / RLM/LRM
    "‪-‮"  # bidi embeddings and overrides
    "⁦-⁩"  # bidi isolates
    "]"
)

FORBIDDEN_URL_SCHEMES = {"javascript", "data", "vbscript", "file"}
_INTEGER_PATTERN = re.compile(r"[+-]?\d+")


def escape_text(text: Any) -> str:
    """Strip invisible controls, then HTML-escape text and attributes."""
    if text is None:
        return ""
    if not isinstance(text, str):
        text = str(text)
    cleaned = CONTROL_CHARS_PATTERN.sub("", text)
    return html.escape(cleaned, quote=True)


def is_safe_url(url: Any) -> bool:
    """Allow only absolute http(s) URLs and reject protocol-relative URLs."""
    if not url or not isinstance(url, str):
        return False
    value = url.strip().lower()
    if value.startswith("//"):
        return False
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    if not scheme or scheme in FORBIDDEN_URL_SCHEMES:
        return False
    return scheme in {"http", "https"}


def css_int_0_100(value: Any) -> int:
    """Return an integer clamped to 0..100; malformed input becomes zero."""
    if isinstance(value, bool):
        number = int(value)
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and _INTEGER_PATTERN.fullmatch(value.strip()):
        number = int(value.strip())
    else:
        number = 0
    return max(0, min(100, number))


def css_pct(value: Any) -> str:
    """Return a safe percentage token suitable for a CSS custom property."""
    return f"{css_int_0_100(value)}%"

