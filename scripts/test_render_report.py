#!/usr/bin/env python3
"""Tests for the additive v2.1 MedScore rendering path."""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import render_report as renderer
from html_safety import css_int_0_100, css_pct, escape_text, is_safe_url
from validate_presentation import validate_medscore_document


SKILL_DIR = Path(__file__).parent.parent
SAMPLE_PATH = SKILL_DIR / "examples" / "sample-data-v2.1.json"
WAVE_E_PATH = SKILL_DIR / "examples" / "sample-data-v3.json"
HOSTILE_PATH = SKILL_DIR / "tests" / "fixtures" / "hostile" / "sample-data-v3.hostile.json"
REGISTRY_PATH = SKILL_DIR / "examples" / "legal_references.effective.json"
SHELL_PATH = SKILL_DIR / "assets" / "medscore-document-shell.html"


def sample_data() -> dict:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def wave_e_data() -> dict:
    return json.loads(WAVE_E_PATH.read_text(encoding="utf-8"))


def hostile_data() -> dict:
    return json.loads(HOSTILE_PATH.read_text(encoding="utf-8"))


def section_html(html: str, section_id: str) -> str:
    marker = f'<section class="ms-section ms-rise" id="{section_id}">'
    assert marker in html, f"секция #{section_id} отсутствует"
    return html.split(marker, 1)[1].split("</section>", 1)[0]


def content_html(html: str) -> str:
    return html.split('data-mcf-content="legal-report"', 1)[1].split("</main>", 1)[0]


def sample_registry() -> dict:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def render(data: dict) -> str:
    return renderer.render_report(
        data,
        SHELL_PATH,
        effective_registry=sample_registry(),
    )


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs) -> None:
        if tag.casefold() != "a":
            return
        values = dict(attrs)
        if values.get("href") is not None:
            self.hrefs.append(values["href"])


def test_sample_fixture_renders_without_markers_and_with_all_ported_sections() -> None:
    html = render(sample_data())
    assert not re.search(r"\{\{[^{}]+\}\}", html)
    for section_id in (
        "structure",
        "formal-errors",
        "deadlines",
        "analysis-limitations",
        "practice",
        "clarifications",
        "cross-analysis",
    ):
        assert f'id="{section_id}"' in html
    assert "data-demo" not in re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)


def test_programmatic_render_requires_effective_registry() -> None:
    with pytest.raises(renderer.ReportDataValidationError, match="invalid_effective_registry"):
        renderer.render_report(sample_data(), SHELL_PATH)


def test_xss_title_is_escaped() -> None:
    data = sample_data()
    data["document"]["title"] = '<script>alert("xss")</script>'
    html = render(data)
    assert '<script>alert("xss")</script>' not in html
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html


def test_unsafe_source_urls_are_rejected_before_rendering() -> None:
    data = sample_data()
    data["legal_references"][0]["sources"].extend([
        {"url": "javascript:alert(1)", "quote": "bad", "source_type": "official"},
        {"url": "data:text/html,<script>alert(1)</script>", "quote": "bad", "source_type": "official"},
        {"url": "//evil.example/path", "quote": "bad", "source_type": "official"},
    ])
    with pytest.raises(renderer.ReportDataValidationError, match="unsafe_source_url"):
        render(data)


def test_finding_without_current_and_proposed_text_has_no_compare_block() -> None:
    data = sample_data()
    data["findings"] = [{
        "id": "F-VERIFY",
        "category": "substantial",
        "title": "Проверить полномочия",
        "clause_ref": "подпись",
        "actionable": True,
        "action_type": "verify",
        "rationale": "Нужно запросить доверенность.",
        "risk_summary": "Полномочия не подтверждены.",
        "consequences": "Возможен спор о подписании.",
        "reference_ids": ["ref-002"],
        "reference_not_applicable": False,
        "effort_time": "<5min",
        "effort_kind": "self",
        "linked_findings": [],
    }]
    html = render(data)
    assert "ms-compare" not in html.split('<section class="ms-section ms-rise" id="actions">', 1)[1].split("</section>", 1)[0]


@pytest.mark.parametrize(
    ("grade", "expected"),
    [("A", 95), ("B", 80), ("C", 60), ("D", 35), ("F", 15)],
)
def test_grade_uses_hardcoded_integer_gauge_value(grade: str, expected: int) -> None:
    data = sample_data()
    data["scoring"]["grade"] = grade
    data["scoring"]["value"] = "100;display:none"
    html = render(data)
    assert f"#score-gauge{{--v:{expected}}}" in html
    assert "100;display:none" not in html


def test_manual_review_renders_bad_callout_and_suppresses_normal_verdict() -> None:
    data = sample_data()
    data["manual_review_required"] = True
    data["manual_review_reasons"] = [{
        "code": "source_unavailable",
        "source_phase": "11",
        "user_message": "Не удалось независимо подтвердить редакцию источника.",
        "reference_ids": ["ref-002"],
    }]
    html = render(data)
    assert "decision-manual-review" in html
    assert "ms-note ms-note--bad" in html
    assert "decision-normal" not in html
    assert "МОЖНО РАССМАТРИВАТЬ К ПОДПИСАНИЮ" not in html


def test_manual_review_legacy_shape_normalizes_to_canonical_fields() -> None:
    normalized = renderer._manual_review_reasons({
        "manual_review_notes": [{
            "id": "legacy-source-error",
            "phase": "5",
            "text": "Источник не удалось открыть.",
            "reference_ids": "ref-009",
        }],
    })
    assert normalized == [{
        "code": "legacy-source-error",
        "source_phase": "5",
        "user_message": "Источник не удалось открыть.",
        "reference_ids": ["ref-009"],
    }]


def test_checklist_is_not_rendered_and_actions_remain_the_single_todo_list() -> None:
    """C-2 verdict: checklist[] was a second, weaker copy of derived actions[].

    Even if a stale workspace still carries the key, the renderer must not print
    it: the report answers "что делать дальше" once, through actions[] derived
    from findings[] (actionable=true).
    """
    data = sample_data()
    assert "checklist" not in data
    data["checklist"] = [{"text": "Мёртвый слот из старого workspace", "status": "mid"}]
    html = render(data)
    assert 'id="checklist"' not in html
    assert "Чек-лист действий" not in html
    assert "Мёртвый слот из старого workspace" not in html
    assert 'id="actions"' in html


def test_unverified_topics_section_appears_when_topics_are_present() -> None:
    data = sample_data()
    html = render(data)
    assert 'id="unverified-topics"' in html
    assert "Не удалось подтвердить" in html


def test_unverified_topics_section_is_absent_when_topics_are_empty() -> None:
    data = sample_data()
    data["unverified_topics"] = []
    html = render(data)
    assert 'id="unverified-topics"' not in html
    assert "Не удалось подтвердить" not in html


def test_unverified_topic_fields_are_escaped() -> None:
    data = sample_data()
    topic = data["unverified_topics"][0]
    topic["norm_title"] = '<script>alert("title")</script>'
    topic["what_was_checked"] = '<img src=x onerror="checked">'
    topic["what_is_unconfirmed"] = '<svg onload="unconfirmed">'
    topic["attempts"][0] = {
        "source": '<a href="bad">source</a>',
        "method": '<script>alert("method")</script>',
        "result": '<iframe src="bad"></iframe>',
    }
    html = render(data)
    for raw_value in (
        topic["norm_title"],
        topic["what_was_checked"],
        topic["what_is_unconfirmed"],
        *topic["attempts"][0].values(),
    ):
        assert raw_value not in html
        assert escape_text(raw_value) in html


def test_unverified_topic_attempts_are_rendered() -> None:
    data = sample_data()
    attempt = data["unverified_topics"][0]["attempts"][0]
    html = render(data)
    assert "Испробованные способы проверки" in html
    assert "<ul class=\"ms-check\">" in html
    assert escape_text(attempt["source"]) in html
    assert escape_text(attempt["method"]) in html
    assert escape_text(attempt["result"]) in html


def test_checked_claim_is_present_in_legal_reference_table() -> None:
    data = sample_data()
    checked_claim = data["legal_references"][0]["checked_claim"]
    html = render(data)
    assert escape_text(checked_claim) in html
    assert "Что именно проверяли" in html


def test_deadline_date_and_days_left_are_computed_by_python() -> None:
    data = sample_data()
    assert "deadline_date" not in data["deadlines"][0]
    assert "days_left" not in data["deadlines"][0]
    html = render(data)
    assert 'id="deadlines"' in html
    assert "2026-08-17" in html
    assert "осталось 10 дн." in html
    assert "Уверенность в расчёте: medium" in html


def test_missing_deadline_start_is_rendered_without_fake_date() -> None:
    data = sample_data()
    data["deadlines"][0]["computed_from"] = {
        "event": "вручение акта",
        "date": None,
        "source": "unknown: нужна дата вручения",
    }
    html = render(data)
    assert "Не вычислен: отсутствует подтверждённая точка отсчёта" in html
    assert "unknown: нужна дата вручения" in html


def test_unsupported_deadline_rule_is_rendered_as_manual_calculation() -> None:
    data = sample_data()
    data["deadlines"][0]["counting"]["rules"] = ["exclude_employee_absence_period"]
    html = render(data)
    assert "Не вычислен: правило исчисления требует ручного расчёта" in html
    assert "exclude_employee_absence_period" in html


def test_partial_ocr_quality_and_warnings_have_report_consumer() -> None:
    data = sample_data()
    data["validation"]["ocr_quality"] = "partial"
    data["document"]["extraction"]["ocr_quality"] = "partial"
    data["validation"]["warnings"] = ["Нет текстового слоя: прочитано визуально"]
    for finding in data["findings"]:
        if finding.get("current_text"):
            finding["current_text"] = (
                "Визуальная транскрипция (сверить с оригиналом): " + finding["current_text"]
            )
    html = render(data)
    assert 'id="analysis-limitations"' in html
    assert "OCR quality: partial" in html
    assert "Нет текстового слоя: прочитано визуально" in html


def test_reference_aliases_and_availability_notes_are_rendered() -> None:
    data = sample_data()
    registry = sample_registry()
    alias = "jurisdiction:RU|source_law:GK|article:old-number"
    note = "Получено через scripts/fetch_source.py; HTTP 200; cp1251"
    data["legal_references"][0]["aka_keys"] = [alias]
    data["legal_references"][0]["availability_notes"] = [note]
    registry["references"][0]["aka_keys"] = [alias]
    registry["references"][0]["availability_notes"] = [note]
    html = renderer.render_report(data, SHELL_PATH, effective_registry=registry)
    assert "Ранее:" in html
    assert alias in html
    assert note in html


def test_rendered_result_passes_presentation_contract() -> None:
    html = render(sample_data())
    result = validate_medscore_document(html, "legal-report")
    assert result.ok, result.to_dict()


def test_unsubstituted_marker_in_output_is_blocking() -> None:
    data = sample_data()
    data["document"]["title"] = "Договор {{UNRESOLVED_MARKER}}"
    with pytest.raises(ValueError, match="Unsubstituted template markers"):
        render(data)


def test_cli_writes_only_report_html(tmp_path: Path) -> None:
    output_dir = tmp_path / "rendered"
    completed = subprocess.run(
        [sys.executable, str(SKILL_DIR / "scripts" / "render_report.py"), str(SAMPLE_PATH), str(output_dir)],
        cwd=SKILL_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert [path.name for path in output_dir.iterdir()] == ["report.html"]
    html = (output_dir / "report.html").read_text(encoding="utf-8")
    assert "<script src" not in html.casefold()
    assert not re.search(r"<link\b[^>]*\brel=[\"']?stylesheet", html, re.IGNORECASE)


# ============================================================
# Волна E — отчёт и доверие (E-1..E-13)
#
# Точное сравнение строк применяется только там, где текст является
# обязательством (дисклеймер) либо калибровочным утверждением о том, что именно
# подтверждено (E-1) — и даже там сравнение идёт с константой модуля, а не с
# литералом, продублированным в тесте.  Для редакционных пунктов проверяется,
# что секция присутствует и непуста.
# ============================================================


def test_wave_e_fixture_renders_all_new_sections() -> None:
    html = render(wave_e_data())
    for section_id in (
        "actuality",
        "risks",
        "next-steps",
        "deadlines",
        "lawyer-handoff",
        "analysis-limitations",
        "missing-documents",
        "completeness",
        "scoring",
    ):
        assert section_html(html, section_id).strip()


def test_e1_verification_badge_states_text_is_checked_not_applicability() -> None:
    html = render(wave_e_data())
    assert escape_text(renderer.VERIFICATION_SCOPE_NOTE) in html
    references = section_html(html, "legal-references")
    assert "применимость к делу не верифицирована" in references.casefold()
    # Голое «Проверено» читалось как «применимость проверена».
    assert ">Проверено<" not in html
    assert renderer.STATUS_LABELS["verified"][1] in references


def test_e1_scope_note_repeats_wherever_verification_badges_appear() -> None:
    html = render(wave_e_data())
    escaped = escape_text(renderer.VERIFICATION_SCOPE_NOTE)
    for section_id in ("legal-references", "practice", "clarifications"):
        assert escaped in section_html(html, section_id)


def test_e2_every_finding_carries_its_own_confidence() -> None:
    data = wave_e_data()
    html = render(data)
    risks = section_html(html, "risks")
    for finding in data["findings"]:
        assert escape_text(finding["title"]) in risks
        _, label = renderer.CONFIDENCE_LABELS[finding["confidence"]]
        assert escape_text(label) in risks
        assert escape_text(finding["confidence_reason"]) in risks
    actions = section_html(html, "actions")
    assert escape_text(renderer.CONFIDENCE_LABELS["high"][1]) in actions


def test_e2_missing_confidence_renders_as_unspecified_not_as_confident() -> None:
    html = render(sample_data())
    risks = section_html(html, "risks")
    assert escape_text(renderer.CONFIDENCE_UNSPECIFIED[1]) in risks
    for level in renderer.CONFIDENCE_LABELS:
        assert escape_text(renderer.CONFIDENCE_LABELS[level][1]) not in risks


def test_e2_confidence_enum_is_enforced() -> None:
    data = wave_e_data()
    data["findings"][0]["confidence"] = "очень высокая"
    with pytest.raises(ValueError, match="confidence"):
        render(data)


def test_e3_completeness_scale_uses_query_coverage_availability_and_limitations() -> None:
    data = wave_e_data()
    html = render(data)
    completeness = section_html(html, "completeness")
    coverage = data["analysis_completeness"]["query_coverage"]
    assert str(coverage["planned"]) in completeness
    assert str(coverage["answered"]) in completeness
    # (answered + partial/2) / planned = (9 + 1.5) / 14 = 75%
    assert "#completeness-bar{--w:75%}" in html
    assert escape_text(data["legal_references"][1]["availability_notes"][0]) in completeness
    assert "Ограничения анализа: 4" in completeness


def test_e3_completeness_is_honest_when_coverage_is_absent() -> None:
    data = wave_e_data()
    del data["analysis_completeness"]
    html = render(data)
    completeness = section_html(html, "completeness")
    assert "не измерена" in completeness
    assert "#completeness-bar{--w:0%}" in html


def test_e3_limitations_block_consumes_validation_and_extraction_warnings() -> None:
    data = wave_e_data()
    html = render(data)
    limitations = section_html(html, "analysis-limitations")
    for warning in data["validation"]["warnings"]:
        assert escape_text(warning) in limitations
    for warning in data["document"]["extraction"]["extraction_warnings"]:
        assert escape_text(warning) in limitations


def test_e4_grade_has_legend_and_method_and_completeness_neighbour() -> None:
    html = render(wave_e_data())
    scoring = section_html(html, "scoring")
    for grade, meaning in renderer.GRADE_LEGEND.items():
        assert escape_text(meaning) in scoring
        assert f"<strong>{grade}</strong>" in scoring
    assert "<details class=\"ms-faq\"><summary>Как считается оценка</summary>" in scoring
    assert escape_text(renderer.GRADE_METHOD_NOTE) in scoring
    assert html.index('id="completeness"') > html.index('id="scoring"')


def test_e5_actuality_stamp_carries_date_editions_and_shelf_life() -> None:
    html = render(wave_e_data())
    actuality = section_html(html, "actuality")
    assert "2026-08-07" in actuality
    assert "редакции на 2026-08-07" in actuality
    # 2026-08-07 + 30 дней
    assert "2026-09-06" in actuality
    # Ближайший срок истекает раньше срока годности отчёта.
    assert "2026-08-17" in actuality


def test_e5_actuality_stamp_is_honest_without_generation_date() -> None:
    data = wave_e_data()
    data["generated_at"] = ""
    html = render(data)
    actuality = section_html(html, "actuality")
    assert "не указана" in actuality
    assert "не вычислен" in actuality


def test_e6_deadline_calendar_uses_shell_timeline_with_computed_dates() -> None:
    data = wave_e_data()
    html = render(data)
    deadlines = section_html(html, "deadlines")
    assert '<ol class="ms-timeline">' in deadlines
    assert "2026-08-17 · осталось 10 дн." in deadlines
    assert "дата не вычислена" in deadlines
    assert "deadline_date" not in json.dumps(data["deadlines"])


def test_e6_deadline_section_stays_present_and_honest_without_deadlines() -> None:
    data = wave_e_data()
    data["deadlines"] = []
    html = render(data)
    deadlines = section_html(html, "deadlines")
    assert '<ol class="ms-timeline">' in deadlines
    assert "не выявил ни одного срока" in deadlines
    assert "Это не гарантия" in deadlines


def test_e7_lawyer_handoff_asks_concrete_questions() -> None:
    data = wave_e_data()
    html = render(data)
    handoff = section_html(html, "lawyer-handoff")
    verify_finding = next(f for f in data["findings"] if f["action_type"] == "verify")
    assert escape_text(verify_finding["title"]) in handoff
    assert escape_text(data["unverified_topics"][0]["norm_title"]) in handoff
    low_confidence = next(f for f in data["findings"] if f["confidence"] == "low")
    assert escape_text(low_confidence["title"]) in handoff
    assert "проконсультируйтесь" not in handoff.casefold()


def test_e7_lawyer_handoff_is_absent_when_machine_closed_everything() -> None:
    data = wave_e_data()
    data["unverified_topics"] = []
    data["manual_review_required"] = False
    for finding in data["findings"]:
        finding["confidence"] = "high"
        if finding["action_type"] == "verify":
            finding["action_type"] = "inform"
            finding["actionable"] = False
    html = render(data)
    assert 'id="lawyer-handoff"' not in html


def test_e8_next_steps_block_is_the_same_shape_for_any_class() -> None:
    data = wave_e_data()
    html = render(data)
    next_steps = section_html(html, "next-steps")
    assert '<div class="ms-steps">' in next_steps
    for step in data["next_steps"]:
        assert escape_text(step["title"]) in next_steps
        assert escape_text(step["detail"]) in next_steps
    assert "нужен юрист" in next_steps
    # Класс документа меняет только содержание блока, не его формат.
    data["document"]["document_class"] = "regulatory"
    data["document"]["canonical_type"] = "other"
    assert '<div class="ms-steps">' in section_html(render(data), "next-steps")


def test_e8_next_steps_section_is_absent_without_data() -> None:
    data = wave_e_data()
    data["next_steps"] = []
    assert 'id="next-steps"' not in render(data)


def test_e9_preflight_lists_missing_documents() -> None:
    data = wave_e_data()
    html = render(data)
    missing = section_html(html, "missing-documents")
    for document in data["missing_documents"]:
        assert escape_text(document["title"]) in missing
        assert escape_text(document["why_needed"]) in missing


def test_e9_preflight_falls_back_to_missing_attachments_flag() -> None:
    data = wave_e_data()
    data["missing_documents"] = []
    html = render(data)
    missing = section_html(html, "missing-documents")
    assert "Приложения, названные в документе" in missing


def test_e10_every_weakness_block_is_marked_internal() -> None:
    html = render(wave_e_data())
    notice = escape_text(renderer.INTERNAL_BLOCK_NOTICE)
    for section_id in (
        "completeness",
        "unverified-topics",
        "lawyer-handoff",
        "analysis-limitations",
        "missing-documents",
    ):
        assert notice in section_html(html, section_id)
    # Секции, которые уходят вовне, пометкой не засоряются.
    for section_id in ("decision", "actions", "legal-references"):
        assert notice not in section_html(html, section_id)


def test_e11_print_rules_expand_collapsed_blocks_and_unclip_tables() -> None:
    shell = SHELL_PATH.read_text(encoding="utf-8")
    print_block = shell.split("@media print", 1)[1]
    assert "details > *:not(summary) { display: block !important; }" in print_block
    assert "::details-content" in shell
    assert "overflow: visible !important" in print_block
    assert "break-after: avoid" in print_block
    assert "button, .ms-btn { display: none !important; }" in print_block
    assert "white-space: pre-wrap !important" in print_block


def test_e12_no_effort_hours_and_a_single_urgency_order() -> None:
    data = wave_e_data()
    html = render(data)
    actions = section_html(html, "actions")
    for vanity in ("до 5 мин", "до 30 мин", "час+"):
        assert vanity not in actions
    assert not hasattr(renderer, "EFFORT_TIME_LABELS")
    assert "effort_time" not in json.dumps(
        renderer.prepare_report_data(data, sample_registry())["actions"]
    )
    # «Что можно самому» остаётся: это ответ контракта, а не вторая сортировка.
    assert escape_text(renderer.EFFORT_KIND_LABELS["negotiate"]) in actions
    # Единственная ось сортировки — срочность, и она подписана в карточке.
    positions = [
        actions.index(escape_text(label))
        for label in ("Срочность: критично", "Срочность: важно", "Срочность: можно позже")
        if escape_text(label) in actions
    ]
    assert positions == sorted(positions)
    decision = section_html(html, "decision")
    assert "ms-kpi" not in decision
    assert "ms-bars" in decision


def test_e13_wave_e_fixture_passes_data_validation_and_presentation_contract() -> None:
    html = render(wave_e_data())
    result = validate_medscore_document(html, "legal-report")
    assert result.ok, result.to_dict()


def test_e13_hostile_fixture_escapes_new_fields() -> None:
    data = hostile_data()
    html = render(data)
    content = content_html(html)
    for tag in ("<script", "<img", "<svg", "<iframe", "<object", "<embed"):
        assert tag not in content
    for scheme in ("javascript:", "data:", "vbscript:", "file:"):
        assert f'href="{scheme}' not in content
    for step in data["next_steps"]:
        assert escape_text(step["title"]) in content
        assert escape_text(step["detail"]) in content
        assert step["title"] not in content
    for document in data["missing_documents"]:
        assert escape_text(document["title"]) in content
        assert escape_text(document["why_needed"]) in content
        assert document["title"] not in content
    for control in ("‮", "​", "⁦"):
        assert control not in html


def test_e13_hostile_fixture_still_satisfies_the_presentation_contract() -> None:
    html = render(hostile_data())
    result = validate_medscore_document(html, "legal-report")
    assert result.ok, result.to_dict()


def test_e13_wave_e_fixture_renders_through_cli(tmp_path: Path) -> None:
    output_dir = tmp_path / "wave-e"
    completed = subprocess.run(
        [
            sys.executable,
            str(SKILL_DIR / "scripts" / "render_report.py"),
            str(WAVE_E_PATH),
            str(output_dir),
        ],
        cwd=SKILL_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert (output_dir / "report.html").exists()


def test_shared_safety_helpers_preserve_legacy_guards_and_clamp_css() -> None:
    assert escape_text('\u202e<script x="1">') == "&lt;script x=&quot;1&quot;&gt;"
    assert not is_safe_url("javascript:alert(1)")
    assert not is_safe_url("data:text/html,bad")
    assert not is_safe_url("//evil.example")
    assert not is_safe_url("file:///tmp/report")
    assert is_safe_url("https://example.org/law")
    assert css_int_0_100("120") == 100
    assert css_int_0_100("0;display:none") == 0
    assert css_pct(-5) == "0%"
