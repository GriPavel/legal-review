#!/usr/bin/env python3
"""Unit tests для derive_views.py.

Run: python3 scripts/test_derive_views.py
Or:  pytest scripts/test_derive_views.py
"""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from derive_views import (
    validate_findings_schema,
    derive_actions,
    derive_risks,
    derive_recommendations,
    derive_redline_table,
    derive_deadlines,
    derive_views,
    top_critical_actions,
)


def make_finding(**kwargs):
    """Build a minimal valid finding dict."""
    base = {
        "id": "F1",
        "category": "minor",
        "title": "Test finding",
        "reference_not_applicable": True,
    }
    base.update(kwargs)
    return base


class TestValidation(unittest.TestCase):
    """Schema validation tests (Phase 2.A.1 conditional requirements)."""

    def test_minimal_valid_finding(self):
        data = {"findings": [make_finding()]}
        result = validate_findings_schema(data)
        self.assertEqual(result["findings"][0]["id"], "F1")

    def test_duplicate_ids_rejected(self):
        data = {"findings": [
            make_finding(id="A"),
            make_finding(id="A"),
        ]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("Duplicate", str(ctx.exception))

    def test_redline_requires_proposed_text(self):
        data = {"findings": [make_finding(
            actionable=True,
            action_type="redline",
            current_text="bad text",
            # no proposed_text
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("proposed_text", str(ctx.exception))

    def test_redline_with_proposed_text_ok(self):
        data = {"findings": [make_finding(
            actionable=True,
            action_type="redline",
            current_text="bad text",
            proposed_text="good text",
        )]}
        # No exception
        validate_findings_schema(data)

    def test_negotiate_requires_current_or_proposed(self):
        data = {"findings": [make_finding(
            actionable=True,
            action_type="negotiate",
            # neither current_text nor proposed_text
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("current_text", str(ctx.exception))

    def test_critical_needs_reference_ids(self):
        data = {"findings": [make_finding(
            id="X",
            category="critical",
            reference_not_applicable=False,
            # no reference_ids
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("reference_ids", str(ctx.exception))

    def test_critical_with_not_applicable_ok(self):
        data = {"findings": [make_finding(
            id="X",
            category="critical",
            reference_not_applicable=True,
        )]}
        validate_findings_schema(data)

    def test_critical_with_reference_search_failed_ok(self):
        data = {"findings": [make_finding(
            id="X",
            category="critical",
            reference_not_applicable=False,
            reference_search_failed=True,
        )]}
        validate_findings_schema(data)

    def test_reference_hatches_are_mutually_exclusive(self):
        data = {"findings": [make_finding(
            id="X",
            category="critical",
            reference_not_applicable=True,
            reference_search_failed=True,
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("mutually exclusive", str(ctx.exception))

    def test_critical_with_refs_ok(self):
        data = {"findings": [make_finding(
            id="X",
            category="critical",
            reference_ids=["ref-001"],
            reference_not_applicable=False,
        )]}
        validate_findings_schema(data)

    def test_html_tags_rejected(self):
        data = {"findings": [make_finding(
            title="<script>alert(1)</script>"
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("<", str(ctx.exception))

    def test_cycle_detection(self):
        data = {"findings": [
            make_finding(id="A", linked_findings=["B"]),
            make_finding(id="B", linked_findings=["C"]),
            make_finding(id="C", linked_findings=["A"]),  # cycle
        ]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("Cycle", str(ctx.exception))

    def test_self_reference_rejected(self):
        data = {"findings": [
            make_finding(id="A", linked_findings=["A"]),
        ]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("Self-reference", str(ctx.exception))

    def test_missing_link_target_rejected(self):
        data = {"findings": [
            make_finding(id="A", linked_findings=["B"]),  # B doesn't exist
        ]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("does not exist", str(ctx.exception))

    def test_valid_dag_ok(self):
        # A → B, A → C, B → C (DAG, no cycle)
        data = {"findings": [
            make_finding(id="A", linked_findings=["B", "C"]),
            make_finding(id="B", linked_findings=["C"]),
            make_finding(id="C"),
        ]}
        validate_findings_schema(data)


class TestDerivation(unittest.TestCase):
    """Derivation correctness tests."""

    def setUp(self):
        self.findings = [
            make_finding(id="C1", category="critical", actionable=True,
                          action_type="redline",
                          current_text="bad", proposed_text="good",
                          reference_ids=["r1"],
                          effort_kind="negotiate"),
            make_finding(id="C2", category="critical", actionable=True,
                          action_type="refuse",
                          current_text="x", proposed_text="y",
                          reference_ids=["r2"],
                          effort_kind="refuse"),
            make_finding(id="S1", category="substantial", actionable=True,
                          action_type="negotiate",
                          current_text="z",
                          reference_ids=["r3"]),
            make_finding(id="M1", category="minor", actionable=False,
                          action_type="inform",
                          reference_not_applicable=True),
        ]

    def test_derive_actions_only_actionable(self):
        actions = derive_actions(self.findings)
        # 3 actionable (C1, C2, S1), 1 non-actionable (M1)
        self.assertEqual(len(actions), 3)
        action_ids = {a["finding_id"] for a in actions}
        self.assertEqual(action_ids, {"C1", "C2", "S1"})

    def test_derive_actions_sorted_by_priority(self):
        actions = derive_actions(self.findings)
        # Critical first, then substantial, then minor
        priorities = [a["priority"] for a in actions]
        self.assertEqual(priorities[0], "critical")
        self.assertEqual(priorities[1], "critical")
        self.assertEqual(priorities[2], "important")  # substantial → important

    def test_derive_risks_all_findings(self):
        risks = derive_risks(self.findings)
        self.assertEqual(len(risks), 4)  # all 4

    def test_derive_recommendations_filter(self):
        recs = derive_recommendations(self.findings)
        # negotiate/redline/refuse → C1 (redline), C2 (refuse), S1 (negotiate)
        # M1 (inform) excluded
        self.assertEqual(len(recs), 3)
        finding_ids = {r["finding_id"] for r in recs}
        self.assertEqual(finding_ids, {"C1", "C2", "S1"})

    def test_derive_redline_table_filter(self):
        redlines = derive_redline_table(self.findings)
        # C1 and C2 have both current_text + proposed_text
        # S1 has only current_text (no proposed)
        # M1 has neither
        self.assertEqual(len(redlines), 2)
        finding_ids = {r["finding_id"] for r in redlines}
        self.assertEqual(finding_ids, {"C1", "C2"})


class TestDeadlineDerivation(unittest.TestCase):
    """B-4: deadline dates are derived, never model-authored."""

    @staticmethod
    def deadline(**overrides):
        value = {
            "id": "deadline-001",
            "kind": "appeal",
            "title": "Подать жалобу",
            "basis_reference_ids": ["ref-001"],
            "computed_from": {
                "event": "вручение акта",
                "date": "2026-08-07",
                "source": "document: отметка о вручении",
            },
            "counting": {"unit": "calendar_days", "rules": ["start_next_day"]},
            "duration": 10,
            "effect_of_expiry": "Истечение работает против пользователя: жалобу могут вернуть.",
            "confidence": "high",
        }
        value.update(overrides)
        return value

    def test_calendar_days_are_derived_from_start_date(self):
        result = derive_deadlines(
            [self.deadline()], as_of_date=date(2026, 8, 8)
        )[0]
        self.assertEqual(result["deadline_date"], "2026-08-17")
        self.assertEqual(result["days_left"], 9)

    def test_working_days_skip_weekend(self):
        result = derive_deadlines([
            self.deadline(
                duration=3,
                counting={"unit": "working_days", "rules": ["start_next_day"]},
            )
        ], as_of_date=date(2026, 8, 7))[0]
        self.assertEqual(result["deadline_date"], "2026-08-12")

    def test_nonworking_deadline_moves_to_next_working_day(self):
        result = derive_deadlines([
            self.deadline(
                duration=1,
                counting={
                    "unit": "calendar_days",
                    "rules": ["start_next_day", "move_to_next_working_day"],
                },
            )
        ], as_of_date=date(2026, 8, 7))[0]
        self.assertEqual(result["deadline_date"], "2026-08-10")

    def test_months_clamp_to_last_calendar_day(self):
        result = derive_deadlines([
            self.deadline(
                duration=1,
                computed_from={
                    "event": "заключение договора",
                    "date": "2027-01-31",
                    "source": "document: дата договора",
                },
                counting={"unit": "months", "rules": ["start_next_day"]},
            )
        ], as_of_date=date(2027, 1, 31))[0]
        self.assertEqual(result["deadline_date"], "2027-02-28")

    def test_missing_start_date_is_honest_and_not_computed(self):
        result = derive_deadlines([
            self.deadline(computed_from={
                "event": "получение решения",
                "date": None,
                "source": "unknown: нужна дата фактического вручения",
            })
        ], as_of_date=date(2026, 8, 7))[0]
        self.assertIsNone(result["deadline_date"])
        self.assertIsNone(result["days_left"])
        self.assertEqual(result["calculation_status"], "missing_start_date")

    def test_unsupported_exclusion_rule_never_produces_plausible_date(self):
        result = derive_deadlines([
            self.deadline(counting={
                "unit": "calendar_days",
                "rules": ["exclude_employee_absence_period"],
            })
        ], as_of_date=date(2026, 8, 7))[0]
        self.assertIsNone(result["deadline_date"])
        self.assertIsNone(result["days_left"])
        self.assertEqual(result["calculation_status"], "unsupported_counting_rule")

    def test_expiry_effect_in_users_favour_is_preserved(self):
        effect = "Истечение давности работает в пользу пользователя: привлечение недопустимо."
        result = derive_deadlines([
            self.deadline(kind="authority_limitation", effect_of_expiry=effect)
        ], as_of_date=date(2026, 8, 7))[0]
        self.assertEqual(result["effect_of_expiry"], effect)

    def test_model_authored_derived_fields_are_rejected(self):
        deadline = self.deadline()
        deadline["deadline_date"] = "2026-08-17"
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema({"findings": [], "deadlines": [deadline]})
        self.assertIn("deadline_date", str(ctx.exception))

    def test_unknown_start_date_requires_null_not_empty_string(self):
        deadline = self.deadline(computed_from={
            "event": "вручение акта",
            "date": "",
            "source": "unknown: нужна дата вручения",
        })
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema({"findings": [], "deadlines": [deadline]})
        self.assertIn("ISO date or null", str(ctx.exception))

    def test_visual_scan_current_text_requires_explicit_marker(self):
        data = {
            "validation": {"ocr_quality": "partial"},
            "findings": [make_finding(current_text="Непомеченная дословная цитата")],
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("Визуальная транскрипция", str(ctx.exception))


class TestTopCriticalActions(unittest.TestCase):
    """Test top-3 selection with refuse_first logic (R5 HIGH-5 fix)."""

    def test_refuse_action_always_first(self):
        """R5 HIGH-5: refuse_first определяется по action_type, не effort_kind."""
        # 3 critical actions: 1 с action_type=refuse + 2 negotiate
        actions = [
            {"id": "A1", "priority": "critical", "action_type": "negotiate", "effort_kind": "negotiate"},
            {"id": "A2", "priority": "critical", "action_type": "negotiate", "effort_kind": "negotiate"},
            {"id": "A3", "priority": "critical", "action_type": "refuse", "effort_kind": "refuse"},
        ]
        top, remaining = top_critical_actions(actions, limit=3)
        # Refuse action (A3) must be first
        self.assertEqual(top[0]["id"], "A3")
        self.assertEqual(remaining, 0)

    def test_refuse_action_type_with_negotiate_effort(self):
        """R5 HIGH-5 regression test: action_type=refuse + effort_kind=negotiate
        (юзер по факту переговаривается об отказе) → всё равно первым."""
        actions = [
            {"id": "A1", "priority": "critical", "action_type": "negotiate", "effort_kind": "negotiate"},
            {"id": "A2", "priority": "critical", "action_type": "refuse", "effort_kind": "negotiate"},
        ]
        top, remaining = top_critical_actions(actions, limit=3)
        # A2 с action_type=refuse → первый (даже без effort_kind=refuse)
        self.assertEqual(top[0]["id"], "A2")

    def test_redline_with_refuse_effort_not_first(self):
        """R5 HIGH-5: action_type=redline + effort_kind=refuse → НЕ первый
        (effort_kind не определяет priority)."""
        actions = [
            {"id": "A1", "priority": "critical", "action_type": "redline", "effort_kind": "refuse"},
            {"id": "A2", "priority": "critical", "action_type": "negotiate", "effort_kind": "negotiate"},
        ]
        top, _ = top_critical_actions(actions, limit=3)
        # A1 (redline) НЕ first (это redline, не refuse)
        # Порядок: redline и negotiate с одинаковым priority → по id
        self.assertEqual(top[0]["id"], "A1")  # alphabetical
        # Но если бы был refuse — он бы был первым (тестируется выше)

    def test_more_than_three_critical(self):
        actions = [
            {"id": f"A{i}", "priority": "critical", "action_type": "negotiate"}
            for i in range(5)
        ]
        top, remaining = top_critical_actions(actions, limit=3)
        self.assertEqual(len(top), 3)
        self.assertEqual(remaining, 2)

    def test_non_critical_excluded_from_top(self):
        actions = [
            {"id": "A1", "priority": "critical", "action_type": "negotiate"},
            {"id": "A2", "priority": "important", "action_type": "negotiate"},
            {"id": "A3", "priority": "optional", "action_type": "negotiate"},
        ]
        top, remaining = top_critical_actions(actions, limit=3)
        # Only critical (A1)
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["id"], "A1")
        self.assertEqual(remaining, 0)


class TestR5Fixes(unittest.TestCase):
    """Round-5 audit fixes: enum validation, DFS iterative, backward compat, etc."""

    def test_unknown_category_rejected(self):
        """R5 HIGH-10: category 'critcal' typo не должен silently → minor."""
        data = {"findings": [make_finding(category="critcal")]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("category", str(ctx.exception))

    def test_unknown_action_type_rejected(self):
        """R5 HIGH-10: action_type must be в allowlist."""
        data = {"findings": [make_finding(actionable=True, action_type="ignore")]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("action_type", str(ctx.exception))

    def test_actionable_string_yes_rejected(self):
        """R5 HIGH-10: actionable должен быть bool, не string 'yes'/'true'."""
        data = {"findings": [make_finding(actionable="yes")]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("actionable", str(ctx.exception))
        self.assertIn("boolean", str(ctx.exception))

    def test_critical_with_empty_string_refs_rejected(self):
        """R5: critical с reference_ids=[""] (пустые строки) — не валидно."""
        data = {"findings": [make_finding(
            id="X", category="critical", reference_ids=[""], reference_not_applicable=False
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("reference_ids", str(ctx.exception))

    def test_critical_with_none_in_refs_rejected(self):
        """R5: critical с reference_ids=[None] — не валидно."""
        data = {"findings": [make_finding(
            id="X", category="critical", reference_ids=[None], reference_not_applicable=False
        )]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("reference_ids", str(ctx.exception))

    def test_v2_0_schema_rejected(self):
        """R5 HIGH-9: v2.0 input → fail-fast, не silent empty derive."""
        data = {"schema_version": "2.0", "findings": []}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("2.0", str(ctx.exception))

    def test_missing_findings_field_rejected(self):
        """R5 HIGH-9: data без 'findings' field — fail-fast."""
        data = {"scoring": {"grade": "C"}}  # без findings
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("findings", str(ctx.exception))

    def test_top_level_worst_case_html_rejected(self):
        """R5: worst_case_summary с HTML tags → fail-fast (расширили text_fields)."""
        data = {
            "findings": [make_finding()],
            "worst_case_summary": "<script>alert(1)</script>",
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("worst_case_summary", str(ctx.exception))

    def test_clause_ref_html_rejected(self):
        """R5 codex finding: clause_ref в text_fields для defense-in-depth."""
        data = {"findings": [make_finding(clause_ref="<img src=x>")]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("clause_ref", str(ctx.exception))

    def test_iterative_dfs_long_chain(self):
        """R5 HIGH-4: iterative DFS не падает с RecursionError на длинной цепи.
        500 findings в линейной цепочке A0 → A1 → ... → A499."""
        N = 500
        findings = []
        for i in range(N):
            f = make_finding(id=f"A{i}")
            if i < N - 1:
                f["linked_findings"] = [f"A{i+1}"]
            findings.append(f)
        # Не должно быть RecursionError
        validate_findings_schema({"findings": findings})

    def test_iterative_dfs_cycle_in_long_chain(self):
        """R5 HIGH-4: cycle в длинной цепи всё ещё детектится iterative DFS."""
        N = 100
        findings = []
        for i in range(N):
            f = make_finding(id=f"A{i}")
            if i < N - 1:
                f["linked_findings"] = [f"A{i+1}"]
            else:
                f["linked_findings"] = ["A0"]  # последний → первый = cycle
            findings.append(f)
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema({"findings": findings})
        self.assertIn("Cycle", str(ctx.exception))

    def test_non_list_finding_rejected(self):
        """R5: findings element должен быть dict, не другой тип."""
        data = {"findings": ["not a dict", make_finding()]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("dict", str(ctx.exception))

    def test_linked_findings_not_list_rejected(self):
        """R5 HIGH-10: linked_findings должен быть list."""
        data = {"findings": [make_finding(linked_findings="A,B,C")]}
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("linked_findings", str(ctx.exception))


class TestR6Fixes(unittest.TestCase):
    """R6 audit fixes: template-injection guard + manual_review_required bool."""

    def test_template_placeholder_in_top_field_rejected(self):
        """R6 KRIT-2: `{{DECISION_BLOCK}}` в verdict_one_liner ловится валидатором."""
        data = {
            "findings": [make_finding(id="F1")],
            "verdict_one_liner": "All good {{DECISION_BLOCK}}",
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("{{", str(ctx.exception))
        self.assertIn("verdict_one_liner", str(ctx.exception))

    def test_template_placeholder_closing_braces_only(self):
        """R6 KRIT-2: одиночные `}}` тоже ловятся (defense-in-depth)."""
        data = {
            "findings": [make_finding(id="F1")],
            "worst_case_summary": "Score: 100}} something",
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("}}", str(ctx.exception))

    def test_template_placeholder_in_finding_field_rejected(self):
        """R6 KRIT-2: `{{...}}` в finding.title (или любом text-поле) ловится."""
        data = {
            "findings": [make_finding(id="F1", title="Risk {{COUNT_CRITICAL}}")]
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("F1", str(ctx.exception))
        self.assertIn("title", str(ctx.exception))

    def test_manual_review_required_must_be_bool(self):
        """R6 HIGH-1: строка 'false' (truthy в Python) отвергается."""
        data = {
            "findings": [make_finding(id="F1")],
            "manual_review_required": "false",
        }
        with self.assertRaises(ValueError) as ctx:
            validate_findings_schema(data)
        self.assertIn("manual_review_required", str(ctx.exception))
        self.assertIn("boolean", str(ctx.exception))

    def test_manual_review_required_bool_ok(self):
        """R6 HIGH-1: явный bool проходит без ошибки."""
        for value in (True, False):
            data = {
                "findings": [make_finding(id="F1")],
                "manual_review_required": value,
            }
            result = validate_findings_schema(data)
            self.assertEqual(result["manual_review_required"], value)

    def test_manual_review_required_missing_ok(self):
        """R6 HIGH-1: отсутствие поля — норма (default False в render)."""
        data = {"findings": [make_finding(id="F1")]}
        result = validate_findings_schema(data)
        self.assertNotIn("manual_review_required", result)


class TestWaveECarriers(unittest.TestCase):
    """E-2/E-3/E-8/E-9: новые носители данных отчёта и их контракт."""

    def test_finding_confidence_enum(self):
        for level in ("high", "medium", "low"):
            data = {"findings": [make_finding(id="F1", confidence=level)]}
            self.assertEqual(validate_findings_schema(data)["findings"][0]["confidence"], level)
        with self.assertRaises(ValueError):
            validate_findings_schema({"findings": [make_finding(id="F1", confidence="very-high")]})

    def test_confidence_reaches_derived_actions_and_risks(self):
        finding = make_finding(
            id="F1",
            actionable=True,
            action_type="inform",
            confidence="low",
            confidence_reason="Не хватило фактов.",
        )
        self.assertEqual(derive_actions([finding])[0]["confidence"], "low")
        self.assertEqual(derive_risks([finding])[0]["confidence_reason"], "Не хватило фактов.")

    def test_next_steps_contract(self):
        data = {
            "findings": [],
            "next_steps": [{"title": "Шаг", "detail": "Что сделать", "owner": "lawyer"}],
        }
        validate_findings_schema(data)
        for broken in (
            [{"title": "Шаг"}],
            [{"title": "Шаг", "detail": "", "owner": "self"}],
            [{"title": "Шаг", "detail": "Что сделать", "owner": "нотариус"}],
            [{"title": "Шаг", "detail": "Что сделать", "extra": "поле"}],
        ):
            with self.assertRaises(ValueError):
                validate_findings_schema({"findings": [], "next_steps": broken})

    def test_missing_documents_contract(self):
        validate_findings_schema({
            "findings": [],
            "missing_documents": [
                {"title": "Приложение", "why_needed": "Определяет объём", "blocking": True}
            ],
        })
        for broken in (
            [{"title": "Приложение"}],
            [{"title": "Приложение", "why_needed": "Нужно", "blocking": "yes"}],
        ):
            with self.assertRaises(ValueError):
                validate_findings_schema({"findings": [], "missing_documents": broken})

    def test_query_coverage_contract(self):
        validate_findings_schema({
            "findings": [],
            "analysis_completeness": {
                "query_coverage": {"planned": 5, "answered": 3, "partial": 1, "not_found": 1}
            },
        })
        for broken in (
            {"query_coverage": {"planned": 2, "answered": 3, "partial": 0, "not_found": 0}},
            {"query_coverage": {"planned": -1, "answered": 0, "partial": 0, "not_found": 0}},
            {"query_coverage": {"planned": 2, "answered": 1}},
            {"unknown": 1},
        ):
            with self.assertRaises(ValueError):
                validate_findings_schema({"findings": [], "analysis_completeness": broken})


class TestSoftEnforcement(unittest.TestCase):
    """Test soft enforcement of LLM-generated derived views."""

    def test_llm_generated_risks_ignored(self):
        data = {
            "findings": [make_finding(id="F1")],
            "risks": [{"id": "leaked-from-llm", "title": "should not appear"}],
        }
        result = derive_views(data)
        # risks[] overwritten with derived (one finding F1)
        self.assertEqual(len(result["risks"]), 1)
        self.assertEqual(result["risks"][0]["id"], "F1")
        # Leaked LLM content discarded
        ids = {r["id"] for r in result["risks"]}
        self.assertNotIn("leaked-from-llm", ids)

    def test_empty_findings_derive_empty_views(self):
        data = {"findings": []}
        result = derive_views(data)
        self.assertEqual(result["risks"], [])
        self.assertEqual(result["actions"], [])
        self.assertEqual(result["recommendations"], [])
        self.assertEqual(result["redline_table"], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
