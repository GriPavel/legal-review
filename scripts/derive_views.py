#!/usr/bin/env python3
"""Legal Review v2.1 — derive_views.py

Round-3 finding #5 closure: findings[] = primary output, остальные views derived.
Round-4 finding #11 closure: soft enforcement (если LLM-assembler сгенерил derived views
напрямую — IGNORE их и derive из findings[], log incident, не crash).

Schema:
    findings[] - source of truth (LLM генерирует только это + scoring + worst_case)
    actions[] - derived (filter actionable=true)
    risks[] - derived (project findings → risk shape)
    recommendations[] - derived (filter action_type in negotiate/redline/refuse)
    redline_table[] - derived (filter where current_text + proposed_text present)
    deadline_views[] - derived from model deadlines[] + generated_at
"""
from __future__ import annotations

import calendar
import logging
from datetime import date, datetime, timedelta
from typing import Any

logger = logging.getLogger("legal-review.derive_views")


# ============================================================
# Order helpers (deterministic — round-3 finding #23)
# ============================================================

_CATEGORY_PRIORITY = {"critical": 0, "substantial": 1, "minor": 2}
_PRIORITY_ORDER = {"critical": 0, "important": 1, "optional": 2}


def category_to_priority(category: str) -> str:
    """Map finding.category → action.priority."""
    return {
        "critical": "critical",
        "substantial": "important",
        "minor": "optional",
    }.get(category, "optional")


def _sort_key_finding(f: dict[str, Any]) -> tuple:
    """Stable sort findings by category, then id (round-3 #23)."""
    return (
        _CATEGORY_PRIORITY.get(f.get("category", "minor"), 99),
        f.get("id", ""),
    )


def _sort_key_action(a: dict[str, Any]) -> tuple:
    """Stable sort actions by priority, then id.

    R5 HIGH-6 fix: было `_sort_key_finding` для actions, но у action нет category —
    есть priority (через category_to_priority mapping). Sort всегда получал
    default 'minor' → priority 99 → сортировка только по id (тесты случайно passed
    потому что C1<C2<S1 алфавитно совпало с category order).
    """
    return (
        _PRIORITY_ORDER.get(a.get("priority", "optional"), 99),
        a.get("id", ""),
    )


# ============================================================
# Schema validation (Phase 2.A.1 — conditional requirements + cycle detection)
# R5 HIGH-9 + HIGH-10 fix: enum validation + v2.0 backward compat handling
# ============================================================

SCHEMA_VERSION = "2.1"
ALLOWED_CATEGORIES = {"critical", "substantial", "minor"}
ALLOWED_ACTION_TYPES = {"inform", "verify", "negotiate", "refuse", "redline"}
# E-2: confidence is per finding, not one global badge.  Three gradations only:
# an error of the machine is local, a document-wide badge is not.
FINDING_CONFIDENCE = {"high", "medium", "low"}
# E-8: the "what to do next" block is the same for every document class; only
# its content differs and comes from document_profile.action_specifics.
NEXT_STEP_REQUIRED_FIELDS = {"title", "detail"}
NEXT_STEP_OPTIONAL_FIELDS = {"owner"}
NEXT_STEP_OWNERS = {"self", "lawyer", "counterparty", "authority"}
# E-9: preflight — which documents were missing for a complete answer.
MISSING_DOCUMENT_REQUIRED_FIELDS = {"title", "why_needed"}
MISSING_DOCUMENT_OPTIONAL_FIELDS = {"blocking"}
# E-3: the completeness scale is fed by q-NNN coverage of the collectors.
COVERAGE_FIELDS = {"planned", "answered", "partial", "not_found"}
UNVERIFIED_TOPIC_FIELDS = {
    "id", "norm_title", "what_was_checked", "what_is_unconfirmed", "attempts",
}
UNVERIFIED_ATTEMPT_FIELDS = {"source", "method", "result"}
DEADLINE_FIELDS = {
    "id", "kind", "title", "basis_reference_ids", "computed_from",
    "counting", "duration", "effect_of_expiry", "confidence",
}
COMPUTED_FROM_FIELDS = {"event", "date", "source"}
COUNTING_FIELDS = {"unit", "rules"}
DEADLINE_UNITS = {"calendar_days", "working_days", "months"}
DEADLINE_CONFIDENCE = {"high", "medium", "low"}
SUPPORTED_COUNTING_RULES = {
    "start_next_day",
    "include_start_day",
    "move_to_next_working_day",
}
VISUAL_TRANSCRIPTION_PREFIX = "Визуальная транскрипция (сверить с оригиналом):"


def _check_no_template_placeholder(value: Any, field_name: str, finding_id: str = "") -> None:
    """R6 KRIT-2 fix: запретить `{{...}}` в LLM-полях.

    Render() делает two-pass str.replace() для подстановки placeholder-ов.
    Если LLM пишет verdict_one_liner = "{{DECISION_BLOCK}}", esc() не экранирует
    `{`/`}` (это не HTML-метасимволы), и второй проход подставит туда системное
    значение → integrity breach. Этот guard ловит атаку на schema-уровне.
    """
    if not value:
        return
    s = str(value)
    if "{{" in s or "}}" in s:
        prefix = f"Finding {finding_id} " if finding_id else "Top-level "
        raise ValueError(
            f"{prefix}field {field_name!r}: содержит '{{' или '}}' — это зарезервированный "
            "template-placeholder синтаксис. LLM не должен emit'ить '{{...}}' в текстовых полях."
        )


def _validate_manual_review_and_unverified_topics(data: dict[str, Any]) -> None:
    """Validate the structured carriers used when verification is incomplete."""
    reasons = data.get("manual_review_reasons", [])
    if reasons is not None and not isinstance(reasons, list):
        raise ValueError("manual_review_reasons must be a list")
    for index, reason in enumerate(reasons or []):
        if not isinstance(reason, dict):
            raise ValueError(f"manual_review_reasons[{index}] must be an object")

    topics = data.get("unverified_topics", [])
    if topics is not None and not isinstance(topics, list):
        raise ValueError("unverified_topics must be a list")
    seen_topic_ids: set[str] = set()
    for index, topic in enumerate(topics or []):
        location = f"unverified_topics[{index}]"
        if not isinstance(topic, dict):
            raise ValueError(f"{location} must be an object")
        actual_fields = set(topic)
        if actual_fields != UNVERIFIED_TOPIC_FIELDS:
            missing = sorted(UNVERIFIED_TOPIC_FIELDS - actual_fields)
            extra = sorted(actual_fields - UNVERIFIED_TOPIC_FIELDS)
            raise ValueError(f"{location} fields mismatch; missing={missing}, extra={extra}")
        for field in ("id", "norm_title", "what_was_checked", "what_is_unconfirmed"):
            value = topic.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{location}.{field} must be a non-empty string")
        topic_id = topic["id"]
        if topic_id in seen_topic_ids:
            raise ValueError(f"Duplicate unverified topic ID: {topic_id!r}")
        seen_topic_ids.add(topic_id)
        attempts = topic.get("attempts")
        if not isinstance(attempts, list):
            raise ValueError(f"{location}.attempts must be a list")
        for attempt_index, attempt in enumerate(attempts):
            attempt_location = f"{location}.attempts[{attempt_index}]"
            if not isinstance(attempt, dict):
                raise ValueError(f"{attempt_location} must be an object")
            actual_attempt_fields = set(attempt)
            if actual_attempt_fields != UNVERIFIED_ATTEMPT_FIELDS:
                missing = sorted(UNVERIFIED_ATTEMPT_FIELDS - actual_attempt_fields)
                extra = sorted(actual_attempt_fields - UNVERIFIED_ATTEMPT_FIELDS)
                raise ValueError(
                    f"{attempt_location} fields mismatch; missing={missing}, extra={extra}"
                )
            for field in ("source", "method", "result"):
                value = attempt.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"{attempt_location}.{field} must be a non-empty string")


def _require_non_empty_strings(container: dict[str, Any], fields: list[str], location: str) -> None:
    for field in fields:
        value = container.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{location}.{field} must be a non-empty string")


def _validate_object_list(
    data: dict[str, Any],
    key: str,
    required: set[str],
    optional: set[str],
) -> list[dict[str, Any]]:
    """Validate an additive list-of-objects block with an exact field contract."""
    items = data.get(key, [])
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError(f"{key} must be a list")
    for index, item in enumerate(items):
        location = f"{key}[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{location} must be an object")
        actual = set(item)
        missing = sorted(required - actual)
        extra = sorted(actual - required - optional)
        if missing or extra:
            raise ValueError(f"{location} fields mismatch; missing={missing}, extra={extra}")
        _require_non_empty_strings(item, sorted(required), location)
        for field in sorted(required):
            _check_no_template_placeholder(item.get(field), f"{key}.{field}")
    return items


def _validate_next_steps(data: dict[str, Any]) -> None:
    steps = _validate_object_list(
        data, "next_steps", NEXT_STEP_REQUIRED_FIELDS, NEXT_STEP_OPTIONAL_FIELDS
    )
    for index, step in enumerate(steps):
        owner = step.get("owner")
        if owner is not None and owner not in NEXT_STEP_OWNERS:
            raise ValueError(
                f"next_steps[{index}].owner must be one of {sorted(NEXT_STEP_OWNERS)}"
            )


def _validate_missing_documents(data: dict[str, Any]) -> None:
    documents = _validate_object_list(
        data,
        "missing_documents",
        MISSING_DOCUMENT_REQUIRED_FIELDS,
        MISSING_DOCUMENT_OPTIONAL_FIELDS,
    )
    for index, document in enumerate(documents):
        blocking = document.get("blocking")
        if blocking is not None and not isinstance(blocking, bool):
            raise ValueError(f"missing_documents[{index}].blocking must be boolean")


def _validate_analysis_completeness(data: dict[str, Any]) -> None:
    completeness = data.get("analysis_completeness")
    if completeness is None:
        return
    if not isinstance(completeness, dict):
        raise ValueError("analysis_completeness must be an object")
    extra = sorted(set(completeness) - {"query_coverage"})
    if extra:
        raise ValueError(f"analysis_completeness has unknown fields: {extra}")
    coverage = completeness.get("query_coverage")
    if coverage is None:
        return
    if not isinstance(coverage, dict) or set(coverage) != COVERAGE_FIELDS:
        raise ValueError(
            "analysis_completeness.query_coverage must contain exactly "
            f"{sorted(COVERAGE_FIELDS)}"
        )
    for field in sorted(COVERAGE_FIELDS):
        value = coverage[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(
                f"analysis_completeness.query_coverage.{field} must be a non-negative integer"
            )
    closed = coverage["answered"] + coverage["partial"] + coverage["not_found"]
    if closed > coverage["planned"]:
        raise ValueError(
            "analysis_completeness.query_coverage: answered+partial+not_found "
            f"({closed}) exceeds planned ({coverage['planned']})"
        )


def _duration_number(duration: Any) -> int | None:
    value = duration.get("value") if isinstance(duration, dict) else duration
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _validate_deadlines_schema(data: dict[str, Any]) -> None:
    """Validate model-authored deadline inputs; derived dates are forbidden here."""
    deadlines = data.get("deadlines", [])
    if deadlines is None or not isinstance(deadlines, list):
        raise ValueError("deadlines must be a list")
    seen_ids: set[str] = set()
    for index, deadline in enumerate(deadlines):
        location = f"deadlines[{index}]"
        if not isinstance(deadline, dict):
            raise ValueError(f"{location} must be an object")
        actual_fields = set(deadline)
        if actual_fields != DEADLINE_FIELDS:
            missing = sorted(DEADLINE_FIELDS - actual_fields)
            extra = sorted(actual_fields - DEADLINE_FIELDS)
            raise ValueError(f"{location} fields mismatch; missing={missing}, extra={extra}")
        if "deadline_date" in deadline or "days_left" in deadline:
            raise ValueError(f"{location}: deadline_date and days_left are Python-derived")
        for field in ("id", "kind", "title", "effect_of_expiry"):
            value = deadline.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{location}.{field} must be a non-empty string")
        deadline_id = deadline["id"]
        if deadline_id in seen_ids:
            raise ValueError(f"Duplicate deadline ID: {deadline_id!r}")
        seen_ids.add(deadline_id)

        reference_ids = deadline.get("basis_reference_ids")
        if not isinstance(reference_ids, list) or not reference_ids:
            raise ValueError(f"{location}.basis_reference_ids must be a non-empty list")
        if any(not isinstance(item, str) or not item.strip() for item in reference_ids):
            raise ValueError(f"{location}.basis_reference_ids must contain non-empty strings")

        computed_from = deadline.get("computed_from")
        if not isinstance(computed_from, dict) or set(computed_from) != COMPUTED_FROM_FIELDS:
            raise ValueError(f"{location}.computed_from must contain event, date, source")
        for field in ("event", "source"):
            value = computed_from.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{location}.computed_from.{field} must be a non-empty string")
        start_date = computed_from.get("date")
        if start_date is not None:
            if not isinstance(start_date, str) or not start_date.strip() or _parse_date(start_date) is None:
                raise ValueError(f"{location}.computed_from.date must be ISO date or null")
        if computed_from["source"].casefold().startswith("unknown") and start_date is not None:
            raise ValueError(
                f"{location}.computed_from.date must be null when source is unknown"
            )

        counting = deadline.get("counting")
        if not isinstance(counting, dict) or set(counting) != COUNTING_FIELDS:
            raise ValueError(f"{location}.counting must contain unit and rules")
        if counting.get("unit") not in DEADLINE_UNITS:
            raise ValueError(
                f"{location}.counting.unit must be one of {sorted(DEADLINE_UNITS)}"
            )
        rules = counting.get("rules")
        if not isinstance(rules, list) or any(
            not isinstance(rule, str) or not rule.strip() for rule in rules
        ):
            raise ValueError(f"{location}.counting.rules must be a list of strings")
        duration = deadline.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, int) or duration <= 0:
            raise ValueError(f"{location}.duration must be a positive integer")
        if deadline.get("confidence") not in DEADLINE_CONFIDENCE:
            raise ValueError(
                f"{location}.confidence is confidence in the deadline calculation and must be "
                f"one of {sorted(DEADLINE_CONFIDENCE)}"
            )


def _report_ocr_quality(data: dict[str, Any]) -> str | None:
    validation = data.get("validation")
    validation_quality = validation.get("ocr_quality") if isinstance(validation, dict) else None
    document = data.get("document")
    extraction = document.get("extraction") if isinstance(document, dict) else None
    extraction_quality = extraction.get("ocr_quality") if isinstance(extraction, dict) else None
    allowed = {"ok", "partial", "failed"}
    for location, value in (
        ("validation.ocr_quality", validation_quality),
        ("document.extraction.ocr_quality", extraction_quality),
    ):
        if value is not None and value not in allowed:
            raise ValueError(f"{location} must be one of {sorted(allowed)}")
    if (
        validation_quality is not None
        and extraction_quality is not None
        and validation_quality != extraction_quality
    ):
        raise ValueError(
            "validation.ocr_quality and document.extraction.ocr_quality must match"
        )
    return validation_quality or extraction_quality


def validate_findings_schema(data: dict[str, Any]) -> dict[str, Any]:
    """Validate findings[] schema.

    Rules:
    - schema_version check (v2.0 → fail-fast с понятным сообщением)
    - manual_review_required must be boolean (R6 HIGH-1)
    - Unique IDs
    - category in ALLOWED_CATEGORIES (R5 HIGH-10)
    - action_type in ALLOWED_ACTION_TYPES (R5 HIGH-10)
    - actionable boolean type (R5 HIGH-10)
    - If action_type=redline: proposed_text required
    - If action_type=negotiate: current_text or proposed_text required
    - Critical findings need NON-EMPTY reference_ids, reference_not_applicable=true,
      or reference_search_failed=true
    - No raw HTML in text fields (LLM must not emit < or > — escaping в template)
    - No template-placeholder syntax '{{...}}' in text fields (R6 KRIT-2)
    - linked_findings: no cycles, no self-references, iterative DFS
    """
    # R5 HIGH-9: v2.0 backward compat — fail-fast если schema_version присутствует но не 2.1
    schema_v = data.get("schema_version")
    if schema_v and schema_v not in (SCHEMA_VERSION, "2.1"):
        raise ValueError(
            f"Schema version mismatch: got {schema_v!r}, expected '2.1' (v2.1 renderer). "
            "v2.0 input (with risks[]/recommendations[] LLM-generated) "
            "не поддерживается текущим `scripts/render_report.py`; "
            "мигрируй на findings[]-primary v2.1."
        )

    # R6 HIGH-1: manual_review_required must be boolean (truthy string "false" ломает R5 KRIT-3 mutex)
    mr = data.get("manual_review_required")
    if mr is not None and not isinstance(mr, bool):
        raise ValueError(
            f"manual_review_required must be boolean (true/false), "
            f"got {type(mr).__name__}: {mr!r}. "
            "Строки типа 'true'/'false' truthy в Python и ломают mutex с grade."
        )

    _validate_manual_review_and_unverified_topics(data)
    _validate_deadlines_schema(data)
    _validate_next_steps(data)
    _validate_missing_documents(data)
    _validate_analysis_completeness(data)

    # R5 HIGH-9: v2.1 schema требует findings[] — если их нет, fail-fast (не silent empty)
    if "findings" not in data:
        raise ValueError(
            "v2.1 schema requires 'findings' field. "
            "Для текущего `scripts/render_report.py` assembler должен генерировать "
            "findings[] (см. report-assembler.md)."
        )

    findings = data["findings"]
    if not isinstance(findings, list):
        raise ValueError(f"'findings' must be a list, got {type(findings).__name__}")

    seen_ids: set[str] = set()
    ocr_quality = _report_ocr_quality(data)
    text_fields = [
        "title", "risk_summary", "current_text", "proposed_text",
        "rationale", "consequences", "clause_ref",  # R4 codex finding — clause_ref тоже
        "confidence_reason",  # E-2: почему уверенность именно такая
    ]

    for f in findings:
        if not isinstance(f, dict):
            raise ValueError(f"Finding must be a dict, got {type(f).__name__}")

        fid = f.get("id")
        if not fid:
            raise ValueError("Finding without 'id' field")
        if not isinstance(fid, str):
            raise ValueError(f"Finding id must be str, got {type(fid).__name__}")
        if fid in seen_ids:
            raise ValueError(f"Duplicate finding ID: {fid!r}")
        seen_ids.add(fid)

        # R5 HIGH-10: enum validation для category
        category = f.get("category", "minor")
        if category not in ALLOWED_CATEGORIES:
            raise ValueError(
                f"Finding {fid}: category {category!r} not in {sorted(ALLOWED_CATEGORIES)}. "
                "Возможно typo? ('critcal' вместо 'critical')"
            )

        # R5 HIGH-10: enum validation для action_type (только если задан)
        action_type = f.get("action_type")
        if action_type is not None and action_type not in ALLOWED_ACTION_TYPES:
            raise ValueError(
                f"Finding {fid}: action_type {action_type!r} not in "
                f"{sorted(ALLOWED_ACTION_TYPES)}"
            )

        # E-2: per-finding confidence, three gradations, optional for legacy data.
        confidence = f.get("confidence")
        if confidence is not None and confidence not in FINDING_CONFIDENCE:
            raise ValueError(
                f"Finding {fid}: confidence {confidence!r} not in "
                f"{sorted(FINDING_CONFIDENCE)}. Уверенность в выводе — три градации."
            )

        # R5 HIGH-10: actionable must be boolean
        actionable = f.get("actionable")
        if actionable is not None and not isinstance(actionable, bool):
            raise ValueError(
                f"Finding {fid}: actionable must be boolean (true/false), "
                f"got {type(actionable).__name__}: {actionable!r}"
            )

        # Conditional requirements
        if actionable and action_type == "redline":
            if not f.get("proposed_text"):
                raise ValueError(
                    f"Finding {fid}: action_type='redline' requires 'proposed_text'"
                )
        if actionable and action_type == "negotiate":
            if not (f.get("current_text") or f.get("proposed_text")):
                raise ValueError(
                    f"Finding {fid}: action_type='negotiate' requires "
                    "'current_text' or 'proposed_text'"
                )

        for hatch in ("reference_not_applicable", "reference_search_failed"):
            hatch_value = f.get(hatch)
            if hatch_value is not None and not isinstance(hatch_value, bool):
                raise ValueError(
                    f"Finding {fid}: {hatch} must be boolean (true/false), "
                    f"got {type(hatch_value).__name__}: {hatch_value!r}"
                )
        if f.get("reference_not_applicable") and f.get("reference_search_failed"):
            raise ValueError(
                f"Finding {fid}: reference_not_applicable and reference_search_failed "
                "are mutually exclusive"
            )

        # Critical needs NON-EMPTY references or one honest, mutually-exclusive hatch.
        if category == "critical":
            refs = f.get("reference_ids") or []
            non_empty_refs = [r for r in refs if r]  # filter "", None, etc.
            if not non_empty_refs and not (
                f.get("reference_not_applicable") or f.get("reference_search_failed")
            ):
                raise ValueError(
                    f"Critical finding {fid} missing non-empty 'reference_ids'. "
                    "Use 'reference_not_applicable': true only if a norm is not needed, "
                    "or 'reference_search_failed': true if a required norm was not found."
                )

        # No raw HTML in text fields
        for field in text_fields:
            value = f.get(field)
            if value and ("<" in str(value) or ">" in str(value)):
                raise ValueError(
                    f"Finding {fid} field {field!r}: содержит '<' или '>' — "
                    "escape будет в template, не emit HTML tags в JSON"
                )
            # R6 KRIT-2: template-placeholder guard
            _check_no_template_placeholder(value, field, fid)

        current_text = f.get("current_text")
        if ocr_quality == "partial" and current_text:
            if not str(current_text).casefold().startswith(VISUAL_TRANSCRIPTION_PREFIX.casefold()):
                raise ValueError(
                    f"Finding {fid}: current_text from visual-only scan must start with "
                    f"{VISUAL_TRANSCRIPTION_PREFIX!r}"
                )

        # linked_findings type check (R5 HIGH-10)
        linked = f.get("linked_findings")
        if linked is not None and not isinstance(linked, list):
            raise ValueError(
                f"Finding {fid}: linked_findings must be a list, "
                f"got {type(linked).__name__}"
            )

    # Top-level text fields validation (R4 Opus — worst_case + verdict_one_liner)
    for top_field in ("worst_case_summary", "verdict_one_liner"):
        value = data.get(top_field)
        if value and ("<" in str(value) or ">" in str(value)):
            raise ValueError(
                f"Top-level field {top_field!r}: содержит '<' или '>' — "
                "escape будет в template, не emit HTML tags в JSON"
            )
        # R6 KRIT-2: template-placeholder guard
        _check_no_template_placeholder(value, top_field)

    # Cycle detection in linked_findings (iterative DFS — R5 HIGH-4)
    if any(f.get("linked_findings") for f in findings):
        _detect_cycles_dfs(findings)

    return data


def _detect_cycles_dfs(findings: list[dict[str, Any]]) -> None:
    """Iterative DFS cycle detection in linked_findings graph.

    R5 HIGH-4 fix: было рекурсивно — падало с RecursionError на длинных цепях
    (Python default recursion limit = 1000). Plus path + [node] = O(N²) memory.
    Теперь explicit stack + mutable path с append/pop = O(N+E) time, O(N) memory.

    Round-3 finding #9 / Round-4 confirmation / Round-5 final fix.
    """
    graph: dict[str, list[str]] = {
        f["id"]: list(f.get("linked_findings") or []) for f in findings
    }

    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[str, int] = {fid: WHITE for fid in graph}

    for start_node in graph:
        if color[start_node] != WHITE:
            continue

        # Iterative DFS via explicit stack of (node, iterator, path)
        path: list[str] = [start_node]
        color[start_node] = GRAY
        stack: list[tuple[str, iter]] = [(start_node, iter(graph[start_node]))]

        while stack:
            node, neighbors = stack[-1]
            try:
                neighbor = next(neighbors)
            except StopIteration:
                # Done with this node
                color[node] = BLACK
                stack.pop()
                if path:
                    path.pop()
                continue

            if neighbor == node:
                raise ValueError(
                    f"Self-reference in linked_findings: finding {node!r} "
                    "references itself"
                )
            if neighbor not in graph:
                raise ValueError(
                    f"linked_findings reference {neighbor!r} does not exist "
                    f"(referenced from {node!r})"
                )
            if color[neighbor] == GRAY:
                # Cycle — find actual cycle in path
                try:
                    idx = path.index(neighbor)
                    cycle_path = " → ".join(path[idx:] + [neighbor])
                except ValueError:
                    cycle_path = f"{node} → {neighbor}"
                raise ValueError(f"Cycle detected in linked_findings: {cycle_path}")
            if color[neighbor] == WHITE:
                color[neighbor] = GRAY
                path.append(neighbor)
                stack.append((neighbor, iter(graph[neighbor])))
            # BLACK — already fully processed, skip


# ============================================================
# Derivation functions (Phase 2.A.2 — derived views)
# ============================================================


def derive_actions(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive actions[] from findings where actionable=true.

    Sort by category (critical first), then by id.
    """
    actionable = [
        {
            "id": f"action-{f['id']}",
            "finding_id": f["id"],
            "priority": category_to_priority(f.get("category", "minor")),
            "title": f.get("title", ""),
            "clause_ref": f.get("clause_ref", ""),
            "action_type": f.get("action_type", "inform"),
            # E-12: оценка времени снята из схемы вместе с её показом.
            # Часы и минуты не влияли ни на порядок действий, ни на решение.
            "effort_kind": f.get("effort_kind", "self"),
            "current_text": f.get("current_text", ""),
            "proposed_text": f.get("proposed_text", ""),
            "rationale": f.get("rationale", ""),
            "reference_ids": f.get("reference_ids", []),
            "risk_summary": f.get("risk_summary", ""),
            "consequences": f.get("consequences", ""),
            "confidence": f.get("confidence"),
            "confidence_reason": f.get("confidence_reason", ""),
        }
        for f in findings
        if f.get("actionable")
    ]
    # R5 HIGH-6 fix: sort by action.priority (не finding.category — у action этого поля нет)
    actionable.sort(key=_sort_key_action)
    return actionable


def derive_risks(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive risks[] from findings (all findings, not just actionable)."""
    risks = [
        {
            "id": f.get("id"),
            "category": f.get("category", "minor"),
            "title": f.get("title", ""),
            "description": f.get("risk_summary", ""),
            "consequences": f.get("consequences", ""),
            "reference_ids": f.get("reference_ids", []),
            "clause_ref": f.get("clause_ref", ""),
            "confidence": f.get("confidence"),
            "confidence_reason": f.get("confidence_reason", ""),
        }
        for f in findings
    ]
    risks.sort(key=lambda r: (
        _CATEGORY_PRIORITY.get(r["category"], 99),
        r.get("id", ""),
    ))
    return risks


def derive_recommendations(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive recommendations[] from findings where action_type ∈ {negotiate, redline, refuse}."""
    rec_types = {"negotiate", "redline", "refuse"}
    recs = [
        {
            "id": f"rec-{f['id']}",
            "finding_id": f["id"],
            "priority": category_to_priority(f.get("category", "minor")),
            "title": f.get("title", ""),
            "description": f.get("rationale") or f.get("risk_summary", ""),
            "action_type": f.get("action_type"),
            "reference_ids": f.get("reference_ids", []),
        }
        for f in findings
        if f.get("actionable") and f.get("action_type") in rec_types
    ]
    recs.sort(key=lambda r: (
        _PRIORITY_ORDER.get(r["priority"], 99),
        r.get("id", ""),
    ))
    return recs


def derive_redline_table(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive redline_table[] from findings where current_text + proposed_text present."""
    redlines = [
        {
            "id": f"red-{f['id']}",
            "finding_id": f["id"],
            "clause_ref": f.get("clause_ref", ""),
            "current_text": f.get("current_text", ""),
            "proposed_text": f.get("proposed_text", ""),
            "rationale": f.get("rationale", ""),
            "reference_ids": f.get("reference_ids", []),
        }
        for f in findings
        if f.get("current_text") and f.get("proposed_text")
    ]
    redlines.sort(key=lambda r: r.get("clause_ref", "zzz"))
    return redlines


def _parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(candidate).date()
    except ValueError:
        try:
            return date.fromisoformat(candidate[:10])
        except ValueError:
            return None


def parse_iso_date(value: Any) -> date | None:
    """Public wrapper: parse an ISO date/datetime string into ``date`` or None.

    The renderer needs the same lenient parsing for the actuality stamp (E-5)
    and the deadline calendar (E-6) that deadline derivation already uses.
    """
    return _parse_date(value)


def _is_working_day(value: date) -> bool:
    # The stdlib has no official Russian holiday calendar.  Norm-specific
    # holidays must be reflected upstream in counting.rules and confidence.
    return value.weekday() < 5


def _next_working_day(value: date) -> date:
    while not _is_working_day(value):
        value += timedelta(days=1)
    return value


def _add_working_days(start: date, amount: int, *, include_start: bool) -> date:
    current = start
    remaining = amount
    if include_start and _is_working_day(current):
        remaining -= 1
    while remaining > 0:
        current += timedelta(days=1)
        if _is_working_day(current):
            remaining -= 1
    return current


def _add_months(start: date, amount: int) -> date:
    month_index = start.month - 1 + amount
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def derive_deadlines(
    deadlines: list[dict[str, Any]],
    generated_at: Any = None,
    *,
    as_of_date: date | None = None,
) -> list[dict[str, Any]]:
    """Derive presentation-only dates without polluting the model schema.

    ``confidence`` is preserved as confidence in the calculation (start event
    and norm applicability), not as the verification status of a reference.
    """
    today = as_of_date or _parse_date(generated_at) or date.today()
    result: list[dict[str, Any]] = []
    for deadline in deadlines:
        derived = dict(deadline)
        computed_from = deadline.get("computed_from") or {}
        start = _parse_date(computed_from.get("date"))
        if start is None:
            derived.update({
                "deadline_date": None,
                "days_left": None,
                "calculation_status": "missing_start_date",
            })
            result.append(derived)
            continue
        duration = _duration_number(deadline.get("duration"))
        if duration is None:
            derived.update({
                "deadline_date": None,
                "days_left": None,
                "calculation_status": "invalid_duration",
            })
            result.append(derived)
            continue
        counting = deadline.get("counting") or {}
        unit = counting.get("unit")
        rules = set(counting.get("rules") or [])
        unsupported_rules = sorted(rules - SUPPORTED_COUNTING_RULES)
        if unsupported_rules:
            derived.update({
                "deadline_date": None,
                "days_left": None,
                "calculation_status": "unsupported_counting_rule",
                "unsupported_counting_rules": unsupported_rules,
            })
            result.append(derived)
            continue
        include_start = "include_start_day" in rules
        if unit == "calendar_days":
            offset = max(0, duration - 1) if include_start else duration
            due = start + timedelta(days=offset)
        elif unit == "working_days":
            due = _add_working_days(start, duration, include_start=include_start)
        elif unit == "months":
            due = _add_months(start, duration)
        else:
            derived.update({
                "deadline_date": None,
                "days_left": None,
                "calculation_status": "unsupported_unit",
            })
            result.append(derived)
            continue
        if "move_to_next_working_day" in rules:
            due = _next_working_day(due)
        derived.update({
            "deadline_date": due.isoformat(),
            "days_left": (due - today).days,
            "calculation_status": "calculated",
        })
        result.append(derived)
    return result


def top_critical_actions(actions: list[dict[str, Any]], limit: int = 3) -> tuple[list[dict[str, Any]], int]:
    """Return top-N critical actions + count of remaining critical.

    Refuse_deal action_type ALWAYS first среди critical (если есть).

    R5 HIGH-5 fix: было `effort_kind == "refuse"` — ошибка смешения двух полей.
    `effort_kind` это ресурсозатратность (self/negotiate/refuse), `action_type`
    это рекомендация (inform/verify/negotiate/redline/refuse). "Refuse сделки = первым"
    семантически про action_type, не про effort_kind.
    """
    # Refuse action_type first (это рекомендация отказа, не оценка усилия)
    refuses_first = [a for a in actions if a.get("action_type") == "refuse"]
    others = [a for a in actions if a.get("action_type") != "refuse"]

    ordered = refuses_first + others
    # Filter critical-priority for top
    critical_actions = [a for a in ordered if a.get("priority") == "critical"]
    top = critical_actions[:limit]
    remaining = max(0, len(critical_actions) - limit)
    return top, remaining


# ============================================================
# Soft enforcement (Round-3 fix #5)
# ============================================================


def derive_views(report_data: dict[str, Any]) -> dict[str, Any]:
    """Main entry: derive all views from findings[].

    Round-3 soft enforcement: if assembler-LLM generated risks[]/actions[]/etc.
    напрямую, IGNORE и derive из findings[]. Log incident — не crash.
    """
    findings = report_data.get("findings", [])
    if not isinstance(findings, list):
        raise ValueError("'findings' must be a list (primary output)")

    # Soft enforcement: detect LLM-generated views
    for view_name in ["risks", "actions", "recommendations", "redline_table", "deadline_views"]:
        existing = report_data.get(view_name)
        if existing:
            logger.warning(
                "assembler_generated_derived_view: LLM-assembler сгенерил "
                "%s[] напрямую (count=%d). Игнорируем и derive из findings[]. "
                "Issue в assembler-промпт review.",
                view_name, len(existing) if isinstance(existing, list) else 0
            )

    # Always overwrite (truth is findings[])
    report_data["actions"] = derive_actions(findings)
    report_data["risks"] = derive_risks(findings)
    report_data["recommendations"] = derive_recommendations(findings)
    report_data["redline_table"] = derive_redline_table(findings)
    report_data["deadline_views"] = derive_deadlines(
        report_data.get("deadlines", []), report_data.get("generated_at")
    )

    return report_data


# ============================================================
# CLI entry
# ============================================================


if __name__ == "__main__":
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(
        description=(
            "Derive risks/actions/recommendations/redline_table from findings[] and "
            "deadline_views from deadlines[]"
        )
    )
    parser.add_argument("input_json", help="Path to report-data.json with findings[]")
    parser.add_argument("--output", "-o", help="Output path (default: stdout)")
    parser.add_argument("--validate-only", action="store_true",
                        help="Validate schema without deriving")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    with open(args.input_json, encoding="utf-8") as f:
        data = json.load(f)

    try:
        data = validate_findings_schema(data)
    except ValueError as e:
        print(f"Schema validation FAILED: {e}", file=sys.stderr)
        sys.exit(1)

    if args.validate_only:
        print("Schema validation OK", file=sys.stderr)
        sys.exit(0)

    data = derive_views(data)

    output_json = json.dumps(data, ensure_ascii=False, indent=2)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(output_json)
        print(f"Written to {args.output}", file=sys.stderr)
    else:
        print(output_json)
