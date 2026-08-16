"""Escaping and URL-safety tests for ``scripts/html_safety.py``.

The vectors guard the single shared module that ``render_report.py`` uses for
every field it prints: ``escape_text`` and ``is_safe_url``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from html_safety import css_int_0_100, css_pct, escape_text, is_safe_url


# ============================================================
# escape_text — XSS vectors
# ============================================================

@pytest.mark.parametrize("xss_input,must_be_safe", [
    ("<script>alert(1)</script>", ["&lt;script&gt;"]),
    ("'><img src=x onerror=alert(1)>", ["&lt;img"]),
    ("<svg onload=alert(1)>", ["&lt;svg"]),
    ("<ScRiPt>", ["&lt;ScRiPt&gt;"]),
    ("&lt;script&gt;", ["&amp;lt;script&amp;gt;"]),  # double-escape входной entity
    ("<style>body{background:red}</style>", ["&lt;style&gt;"]),
    ('" onclick="alert(1)"', ["&quot; onclick="]),
    ("<iframe srcdoc='<script>1</script>'>", ["&lt;iframe"]),
    ("<a href='//evil.com'>x</a>", ["&lt;a href="]),
    ("<base href='//evil.com'>", ["&lt;base"]),
    ('<meta http-equiv="refresh" content="0;url=//evil">', ["&lt;meta"]),
])
def test_escape_text_blocks_xss(xss_input: str, must_be_safe: list[str]) -> None:
    """escape_text превращает активные теги и атрибуты в безопасный текст.

    После html.escape() подстрока 'onerror=' может остаться внутри экранированного
    тела, но активного тега нет, потому что '<' стал '&lt;'. Проверяется отсутствие
    АКТИВНЫХ тегов, а не отсутствие подстроки.
    """
    out = escape_text(xss_input)
    for tag in ("<script", "<svg", "<iframe", "<img", "<style", "<base", "<meta"):
        assert tag not in out.lower()
    for must in must_be_safe:
        assert must in out, f"input={xss_input!r}, out={out!r}, expected={must!r}"


def test_escape_text_strips_bidi_control() -> None:
    """Bidi- и управляющие символы удаляются до экранирования."""
    out = escape_text("‮evil.com")
    assert "‮" not in out


def test_escape_text_strips_zero_width_and_isolate_controls() -> None:
    """Невидимые разделители не должны доезжать до отчёта."""
    out = escape_text("pravo​.gov⁦.ru")
    assert "​" not in out
    assert "⁦" not in out
    assert "" not in out
    assert "pravo.gov.ru" in out


def test_escape_text_handles_none_and_non_string() -> None:
    assert escape_text(None) == ""
    assert escape_text(42) == "42"


def test_escape_text_quotes_attribute_delimiters() -> None:
    """Значение обязано быть безопасным и внутри атрибута, а не только в тексте."""
    assert escape_text('a"b') == "a&quot;b"
    assert escape_text("a'b") == "a&#x27;b"


# ============================================================
# is_safe_url — schemes
# ============================================================

@pytest.mark.parametrize("url,expected", [
    ("https://consultant.ru/x", True),
    ("http://example.org", True),
    ("javascript:alert(1)", False),
    ("data:text/html,<script>", False),
    ("vbscript:x", False),
    ("file:///etc/passwd", False),
    ("//evil.com", False),  # protocol-relative
    ("", False),
    (None, False),
])
def test_is_safe_url(url: object, expected: bool) -> None:
    assert is_safe_url(url) == expected


@pytest.mark.parametrize("url", [
    "JavaScript:alert(1)",
    "  javascript:alert(1)",
    "JAVASCRIPT:alert(1)",
])
def test_is_safe_url_is_case_and_whitespace_insensitive(url: str) -> None:
    """Смена регистра и ведущий пробел не должны открывать активную схему."""
    assert is_safe_url(url) is False


def test_is_safe_url_rejects_non_string_inputs() -> None:
    assert is_safe_url(42) is False
    assert is_safe_url(["https://pravo.gov.ru"]) is False


# ============================================================
# CSS scalars — the only values substituted without escaping
# ============================================================

def test_css_int_clamps_and_rejects_injection() -> None:
    assert css_int_0_100(120) == 100
    assert css_int_0_100(-5) == 0
    assert css_int_0_100("60") == 60
    assert css_int_0_100("60;display:none") == 0
    assert css_int_0_100(None) == 0
    assert css_pct("120") == "100%"
