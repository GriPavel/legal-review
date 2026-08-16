#!/usr/bin/env python3
"""Focused regression tests for the legal-report presentation contract."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import render_report as renderer
from validate_presentation import validate_medscore_document


SKILL_DIR = Path(__file__).parent.parent
SAMPLE_PATH = SKILL_DIR / "examples" / "sample-data-v3.json"
LEGACY_SAMPLE_PATH = SKILL_DIR / "examples" / "sample-data-v2.1.json"
REGISTRY_PATH = SKILL_DIR / "examples" / "legal_references.effective.json"
SHELL_PATH = SKILL_DIR / "assets" / "medscore-document-shell.html"


def valid_html(path: Path = SAMPLE_PATH) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
    return renderer.render_report(
        data,
        SHELL_PATH,
        effective_registry=registry,
    )


def issue_codes(html: str) -> set[str]:
    return {
        issue.code
        for issue in validate_medscore_document(html, "legal-report").blocking
    }


def test_contract_rejects_inline_style_inside_content() -> None:
    html = valid_html().replace(
        '<article class="ms-card">',
        '<article class="ms-card" style="display:none">',
        1,
    )
    assert "presentation_inline_content_style" in issue_codes(html)


def test_contract_rejects_missing_section_id() -> None:
    html = valid_html().replace('id="actions"', 'id=""', 1)
    assert "presentation_section_id" in issue_codes(html)


def test_contract_rejects_external_script() -> None:
    html = valid_html().replace("</body>", '<script src="https://evil.example/x.js"></script></body>', 1)
    codes = issue_codes(html)
    assert "presentation_external_script" in codes
    assert "presentation_script" in codes


def test_contract_rejects_generated_css_injection() -> None:
    html = valid_html().replace(
        "#score-gauge{--v:60}",
        "#score-gauge{--v:60;display:none}",
        1,
    )
    assert "presentation_generated_css_rule" in issue_codes(html)


def test_contract_accepts_legacy_fixture_without_wave_e_fields() -> None:
    assert not issue_codes(valid_html(LEGACY_SAMPLE_PATH))


def test_contract_rejects_report_without_deadline_timeline() -> None:
    html = valid_html().replace('<ol class="ms-timeline">', "<ol>")
    codes = issue_codes(html)
    assert "presentation_structure" in codes


def test_contract_rejects_missing_required_section() -> None:
    for section_id in ("actuality", "deadlines", "completeness", "scoring"):
        html = valid_html().replace(f'id="{section_id}"', 'id="renamed-section"', 1)
        assert "presentation_required_section" in issue_codes(html), section_id


def test_contract_requires_completeness_right_after_scoring() -> None:
    html = valid_html()
    completeness = '<section class="ms-section ms-rise" id="completeness">'
    start = html.index(completeness)
    end = html.index("</section>", start) + len("</section>")
    block = html[start:end]
    moved = html[:start] + html[end:]
    moved = moved.replace(
        '<section class="ms-section ms-rise" id="disclaimer">',
        block + '\n\n<section class="ms-section ms-rise" id="disclaimer">',
        1,
    )
    assert "presentation_completeness_neighbour" in issue_codes(moved)


def test_contract_rejects_shell_without_print_expansion_rules() -> None:
    html = valid_html().replace("::details-content", "::details-hidden")
    assert "presentation_css_contract" in issue_codes(html)


def test_contract_rejects_unwrapped_table() -> None:
    html = valid_html().replace(
        '<section class="ms-section ms-rise" id="disclaimer">',
        '<table><tr><td>bad</td></tr></table><section class="ms-section ms-rise" id="disclaimer">',
        1,
    )
    assert "presentation_table_wrapper" in issue_codes(html)


# ============================================================
# D-2: инварианты экранирования в контракте презентации
# ============================================================


def test_contract_rejects_event_handler_inside_content() -> None:
    """`<img src=x onerror=...>` раньше проходил контракт целиком."""
    html = valid_html().replace(
        '<article class="ms-card">',
        '<article class="ms-card" onclick="alert(1)">',
        1,
    )
    assert "presentation_event_handler" in issue_codes(html)


def test_contract_rejects_event_handler_on_any_nested_tag() -> None:
    html = valid_html().replace("<td>", '<td onmouseover="alert(1)">', 1)
    assert "presentation_event_handler" in issue_codes(html)


def test_contract_allows_event_handlers_in_the_shell_outside_content() -> None:
    """Оболочка — не данные: её собственный интерактив контракт не ломает."""
    assert not issue_codes(valid_html())


def test_contract_rejects_raw_markup_character_in_content_text() -> None:
    """Неэкранированный '<' в тексте означает подстановку поля мимо escape_text."""
    html = valid_html().replace(
        "</main>",
        "<p>цена < 100 000 руб.</p></main>",
        1,
    )
    assert "presentation_unescaped_markup" in issue_codes(html)


def test_contract_accepts_escaped_markup_character_in_content_text() -> None:
    html = valid_html().replace(
        "</main>",
        "<p>цена &lt; 100 000 руб.</p></main>",
        1,
    )
    assert "presentation_unescaped_markup" not in issue_codes(html)


def test_contract_rejects_foreign_tag_injected_from_data() -> None:
    for injected in ('<img src="x">', "<iframe></iframe>", "<form></form>"):
        html = valid_html().replace("</main>", injected + "</main>", 1)
        assert "presentation_unescaped_markup" in issue_codes(html), injected
