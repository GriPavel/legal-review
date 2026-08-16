#!/usr/bin/env python3
"""Validate schema-2.1 report data after deriving all presentation views.

The validator is the executable data-integrity gate for Phase 10.  It also
reconciles every retained legal reference with the effective Phase 9.5
registry.  Structural violations are accumulated; source-quorum deficits are
degraded to mandatory manual review instead of becoming structural failures.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).parent))

from derive_views import derive_views, validate_findings_schema


VALID_SOURCE_TYPES = {"official", "legal_database"}
GRADE_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3, "F": 4}
# The split stays binary on purpose: the renderer treats anything that is not
# ``legal_error`` as a structural error, so a third value would quietly drop the
# legal-basis requirement instead of adding a category.
FORMAL_ERROR_TYPES = {"structural_error", "legal_error"}

# Known-domain classification is deliberately fail-closed for ``official``.
# A new or misspelled host cannot acquire official status merely because the
# model labelled it so.  ``gov.ru`` and ``sudrf.ru`` are controlled namespaces;
# the remaining official hosts are enumerated explicitly.
LEGAL_DATABASE_DOMAINS = {"consultant.ru", "garant.ru", "sudact.ru"}
OFFICIAL_DOMAINS = {
    "arbitr.ru",
    "cbr.ru",
    "constitution.ru",
    "ksrf.ru",
    "nalog.gov.ru",
    "pravo.gov.ru",
    "rostrud.gov.ru",
    "vsrf.ru",
}
OFFICIAL_DOMAIN_SUFFIXES = (".gov.ru", ".sudrf.ru")


# This allowlist is intentionally explicit.  It scans only model-authored
# formulations, both in findings[] (including inactive findings) and in the
# derived views.  It deliberately excludes legal_references[].title,
# legal_references[].sources[].quote, findings[].current_text and derived
# current_text copies, plus unverified_topics[].norm_title/what_was_checked/
# what_is_unconfirmed: those are source quotations or structured honest-refusal
# carriers where naming a norm is legitimate.
FREETEXT_COLLECTION_FIELDS: dict[str, tuple[str, ...]] = {
    "findings": (
        "title",
        "rationale",
        "risk_summary",
        "consequences",
        "proposed_text",
    ),
    "risks": ("title", "description", "consequences"),
    "recommendations": ("title", "description"),
    "redline_table": ("rationale", "proposed_text"),
    "actions": (
        "title",
        "rationale",
        "risk_summary",
        "consequences",
        "proposed_text",
    ),
    "formal_errors": ("description",),
    "deadlines": ("title", "effect_of_expiry"),
    # Wave E carriers are model-authored formulations too: the same ban on
    # free-text norm references applies to "что делать дальше" (E-8) and to the
    # preflight list of missing documents (E-9).
    "next_steps": ("title", "detail"),
    "missing_documents": ("title", "why_needed"),
}
FREETEXT_SCALAR_PATHS: tuple[tuple[str, ...], ...] = (
    ("executive_summary",),
    ("scoring", "rationale"),
)


ARTICLE_NUMBER = r"\d+(?:\.\d+)*"
LEGAL_REF_PATTERNS: tuple[re.Pattern[str], ...] = (
    # All required Russian cases: статья, статьи, статью, статьёй/статьей,
    # статей, статьям, plus the conventional abbreviation ст.
    re.compile(
        rf"\b(?:ст\.?|статья|статьи|статью|статьёй|статьей|статей|статьям)"
        rf"\s*{ARTICLE_NUMBER}\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:ч|п|пп|абз)\.\s*{ARTICLE_NUMBER}\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:часть|части|частью|частей|пункт|пункта|пунктом|пункты|"
        rf"абзац|абзаца|абзацем)\s+{ARTICLE_NUMBER}\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b\d+\s*(?:ГК|ГПК|АПК|ТК|НК|КоАП|УК|ЖК|СК)\s*РФ\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:№|N)\s*\d+[-‑]?ФЗ\b", re.IGNORECASE),
    re.compile(r"(?:федеральный\s+закон|ФЗ)\s+(?:№|N|от|\d)", re.IGNORECASE),
    re.compile(
        r"(?:постановление\s+правительства|ПП\s+РФ)\s+(?:№|N|\d)",
        re.IGNORECASE,
    ),
    re.compile(r"постановление\s+пленума", re.IGNORECASE),
    re.compile(
        r"приказ\s+(?:минфина|минтруда|фнс|фас|минюста|минздрава|"
        r"роспотребнадзора|росреестра|роструда)",
        re.IGNORECASE,
    ),
    re.compile(
        r"письмо\s+(?:минфина|фнс|роспотребнадзора|минтруда|минюста|"
        r"росреестра|роструда)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:определение|постановление)\s+"
        r"(?:верховного|конституционного|пленума)\s+суда",
        re.IGNORECASE,
    ),
    re.compile(r"(?:дело|№|N)\s*[АA]\d+[-/]\d+", re.IGNORECASE),
    re.compile(r"(?:№|N)\s*\d+[-‑]КГ\d+", re.IGNORECASE),
)

GENERIC_VERB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"^(?:регулирует|устанавливает|определяет|применяется|описывает|содержит)"
        r"\s+\S+\s*\.?$",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:регулирует|устанавливает|определяет|применяется|описывает|содержит)"
        r"\s+(?:общие\s+)?(?:отношения|правоотношения|вопросы|порядок|правила|"
        r"требования)(?:\s+[^,;:.]+)?\.?$",
        re.IGNORECASE,
    ),
)


@dataclass(frozen=True)
class Violation:
    """One machine-readable report-data invariant violation."""

    path: str
    violation_class: str
    fragment: str

    def to_dict(self) -> dict[str, str]:
        return {
            "path": self.path,
            "class": self.violation_class,
            "fragment": self.fragment,
        }


@dataclass
class ValidationResult:
    """Validated derived data plus structural problems and applied degradations."""

    data: dict[str, Any]
    violations: list[Violation]
    adjustments: list[str]

    @property
    def ok(self) -> bool:
        return not self.violations


class ReportDataValidationError(ValueError):
    """Raised by the renderer when report-data invariants are violated."""

    def __init__(self, violations: Iterable[Violation]):
        self.violations = list(violations)
        details = "; ".join(
            f"[{item.violation_class}] {item.path}: {item.fragment}"
            for item in self.violations
        )
        super().__init__(details or "unknown report-data validation error")


def _short_fragment(value: Any, limit: int = 180) -> str:
    if isinstance(value, str):
        rendered = " ".join(value.split())
    else:
        try:
            rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            rendered = repr(value)
    if len(rendered) <= limit:
        return rendered
    return rendered[: limit - 1] + "…"


def _match_fragment(text: str, match: re.Match[str], radius: int = 55) -> str:
    start = max(0, match.start() - radius)
    end = min(len(text), match.end() + radius)
    return _short_fragment(text[start:end])


def _legal_reference_match(text: Any) -> re.Match[str] | None:
    if not isinstance(text, str) or not text:
        return None
    for pattern in LEGAL_REF_PATTERNS:
        match = pattern.search(text)
        if match:
            return match
    return None


def _collect_freetext_violations(data: dict[str, Any]) -> list[Violation]:
    problems: list[Violation] = []
    for collection_name, fields in FREETEXT_COLLECTION_FIELDS.items():
        collection = data.get(collection_name, [])
        if not isinstance(collection, list):
            continue
        for index, item in enumerate(collection):
            if not isinstance(item, dict):
                continue
            for field in fields:
                value = item.get(field)
                match = _legal_reference_match(value)
                if match:
                    problems.append(Violation(
                        path=f"{collection_name}[{index}].{field}",
                        violation_class="free_text_legal_reference",
                        fragment=_match_fragment(value, match),
                    ))

    for path_parts in FREETEXT_SCALAR_PATHS:
        value: Any = data
        for part in path_parts:
            if not isinstance(value, dict):
                value = None
                break
            value = value.get(part)
        match = _legal_reference_match(value)
        if match:
            problems.append(Violation(
                path=".".join(path_parts),
                violation_class="free_text_legal_reference",
                fragment=_match_fragment(value, match),
            ))
    return problems


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_generic_checked_claim(claim: str) -> bool:
    stripped = claim.strip()
    return any(pattern.fullmatch(stripped) for pattern in GENERIC_VERB_PATTERNS)


def _source_url_parts(url: Any) -> tuple[str, str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return None
    if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
        return None
    return parsed.netloc.casefold().rstrip("."), (parsed.hostname or "").casefold().rstrip(".")


def _domain_matches(hostname: str, domain: str) -> bool:
    return hostname == domain or hostname.endswith("." + domain)


def expected_source_type(hostname: str) -> str | None:
    """Classify a known source host; never infer ``official`` from an unknown host."""
    if any(_domain_matches(hostname, domain) for domain in LEGAL_DATABASE_DOMAINS):
        return "legal_database"
    if any(_domain_matches(hostname, domain) for domain in OFFICIAL_DOMAINS):
        return "official"
    if hostname == "gov.ru" or hostname == "sudrf.ru":
        return "official"
    if hostname.endswith(OFFICIAL_DOMAIN_SUFFIXES):
        return "official"
    return None


def _collect_reference_structure_violations(data: dict[str, Any]) -> list[Violation]:
    problems: list[Violation] = []
    references = data.get("legal_references", [])
    if not isinstance(references, list):
        return [Violation(
            path="legal_references",
            violation_class="invalid_legal_references_shape",
            fragment=_short_fragment(references),
        )]

    canonical_keys: dict[str, int] = {}
    for index, reference in enumerate(references):
        reference_path = f"legal_references[{index}]"
        if not isinstance(reference, dict):
            problems.append(Violation(
                path=reference_path,
                violation_class="invalid_legal_references_shape",
                fragment=_short_fragment(reference),
            ))
            continue

        canonical_key = reference.get("canonical_key")
        if _is_non_empty_string(canonical_key):
            if canonical_key in canonical_keys:
                problems.append(Violation(
                    path=f"{reference_path}.canonical_key",
                    violation_class="duplicate_canonical_key",
                    fragment=(
                        f"{canonical_key!r}; first seen at "
                        f"legal_references[{canonical_keys[canonical_key]}].canonical_key"
                    ),
                ))
            else:
                canonical_keys[canonical_key] = index

        checked_claim = reference.get("checked_claim")
        claim_length = len(checked_claim.strip()) if isinstance(checked_claim, str) else 0
        if claim_length < 50:
            problems.append(Violation(
                path=f"{reference_path}.checked_claim",
                violation_class="checked_claim_too_short",
                fragment=f"length={claim_length}; value={_short_fragment(checked_claim)}",
            ))
        elif _is_generic_checked_claim(checked_claim):
            problems.append(Violation(
                path=f"{reference_path}.checked_claim",
                violation_class="checked_claim_generic",
                fragment=_short_fragment(checked_claim),
            ))

        sources = reference.get("sources", [])
        if not isinstance(sources, list):
            problems.append(Violation(
                path=f"{reference_path}.sources",
                violation_class="source_field_missing",
                fragment="sources must be a list",
            ))
            continue

        for source_index, source in enumerate(sources):
            source_path = f"{reference_path}.sources[{source_index}]"
            if not isinstance(source, dict):
                problems.append(Violation(
                    path=source_path,
                    violation_class="source_field_missing",
                    fragment="source must be an object",
                ))
                continue

            for field in ("quote", "url", "source_type"):
                if not _is_non_empty_string(source.get(field)):
                    problems.append(Violation(
                        path=f"{source_path}.{field}",
                        violation_class="source_field_missing",
                        fragment=f"missing or empty {field}",
                    ))

            url = source.get("url")
            url_parts = _source_url_parts(url)
            if _is_non_empty_string(url) and url_parts is None:
                problems.append(Violation(
                    path=f"{source_path}.url",
                    violation_class="unsafe_source_url",
                    fragment=_short_fragment(url),
                ))

            source_type = source.get("source_type")
            if _is_non_empty_string(source_type) and source_type not in VALID_SOURCE_TYPES:
                problems.append(Violation(
                    path=f"{source_path}.source_type",
                    violation_class="source_field_missing",
                    fragment=(
                        f"expected one of {sorted(VALID_SOURCE_TYPES)}, "
                        f"got {_short_fragment(source_type)}"
                    ),
                ))

            if url_parts is None or source_type not in VALID_SOURCE_TYPES:
                continue
            _, hostname = url_parts
            expected = expected_source_type(hostname)
            if expected is not None and source_type != expected:
                problems.append(Violation(
                    path=f"{source_path}.source_type",
                    violation_class="source_type_domain_mismatch",
                    fragment=(
                        f"host={hostname!r}, expected={expected!r}, actual={source_type!r}"
                    ),
                ))
            elif expected is None and source_type == "official":
                problems.append(Violation(
                    path=f"{source_path}.source_type",
                    violation_class="source_type_domain_mismatch",
                    fragment=f"unknown host {hostname!r} cannot be official",
                ))
    return problems


def _iter_reference_id_fields(value: Any, path: str = "") -> Iterable[tuple[str, Any]]:
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else key
            if key == "reference_ids" or key.endswith("_reference_ids"):
                yield child_path, child
            else:
                yield from _iter_reference_id_fields(child, child_path)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _iter_reference_id_fields(child, f"{path}[{index}]")


def _collect_reference_usage_violations(data: dict[str, Any]) -> list[Violation]:
    problems: list[Violation] = []
    references = data.get("legal_references", [])
    known_ids = {
        reference.get("id")
        for reference in references
        if isinstance(reference, dict) and _is_non_empty_string(reference.get("id"))
    } if isinstance(references, list) else set()
    unverified_ids = {
        reference.get("id")
        for reference in references
        if isinstance(reference, dict)
        and _is_non_empty_string(reference.get("id"))
        and reference.get("verification_status") == "unverified"
    } if isinstance(references, list) else set()

    for path, reference_ids in _iter_reference_id_fields(data):
        if reference_ids is None:
            continue
        if not isinstance(reference_ids, list):
            problems.append(Violation(
                path=path,
                violation_class="invalid_reference_ids_shape",
                fragment=_short_fragment(reference_ids),
            ))
            continue
        for index, reference_id in enumerate(reference_ids):
            item_path = f"{path}[{index}]"
            if not _is_non_empty_string(reference_id) or reference_id not in known_ids:
                problems.append(Violation(
                    path=item_path,
                    violation_class="dangling_reference_id",
                    fragment=_short_fragment(reference_id),
                ))
            elif reference_id in unverified_ids:
                problems.append(Violation(
                    path=item_path,
                    violation_class="unverified_reference_used",
                    fragment=reference_id,
                ))
    return problems


def _collect_deadline_basis_violations(data: dict[str, Any]) -> list[Violation]:
    references = data.get("legal_references", [])
    status_by_id = {
        reference.get("id"): reference.get("verification_status")
        for reference in references
        if isinstance(reference, dict) and _is_non_empty_string(reference.get("id"))
    } if isinstance(references, list) else {}
    problems: list[Violation] = []
    deadlines = data.get("deadlines", [])
    if not isinstance(deadlines, list):
        return problems
    for deadline_index, deadline in enumerate(deadlines):
        if not isinstance(deadline, dict):
            continue
        for reference_index, reference_id in enumerate(deadline.get("basis_reference_ids") or []):
            if reference_id in status_by_id and status_by_id[reference_id] != "verified":
                problems.append(Violation(
                    path=(
                        f"deadlines[{deadline_index}].basis_reference_ids[{reference_index}]"
                    ),
                    violation_class="deadline_basis_not_verified",
                    fragment=(
                        f"{reference_id}: verification_status={status_by_id[reference_id]!r}; "
                        "deadline basis requires 'verified'"
                    ),
                ))
    return problems


def _collect_formal_error_violations(data: dict[str, Any]) -> list[Violation]:
    """Enforce the binary ``formal_errors[].type`` split and its evidence rule.

    Two invariants, both inherited from the retired v2.0 renderer:

    1. ``type`` is binary — ``structural_error`` or ``legal_error``.  A third
       value is not a richer classification: the renderer prints "Правовая, если
       legal_error, иначе Структурная", so anything unknown silently degrades to
       a structural error and the legal claim loses its evidence requirement.
    2. ``legal_error`` is a legal statement, therefore it requires a non-empty
       ``reference_ids[]``.  Existence and verification status of those ids are
       checked by :func:`_collect_reference_usage_violations`; here only the
       presence of a legal basis is enforced.  ``structural_error`` needs no
       reference at all — a missing requisite is a fact about the document.
    """
    problems: list[Violation] = []
    formal_errors = data.get("formal_errors", [])
    if not isinstance(formal_errors, list):
        return [Violation(
            path="formal_errors",
            violation_class="invalid_formal_errors_shape",
            fragment=_short_fragment(formal_errors),
        )]

    for index, error in enumerate(formal_errors):
        path = f"formal_errors[{index}]"
        if not isinstance(error, dict):
            problems.append(Violation(
                path=path,
                violation_class="invalid_formal_errors_shape",
                fragment=_short_fragment(error),
            ))
            continue

        error_type = error.get("type")
        if error_type not in FORMAL_ERROR_TYPES:
            problems.append(Violation(
                path=f"{path}.type",
                violation_class="formal_error_type_invalid",
                fragment=(
                    f"expected one of {sorted(FORMAL_ERROR_TYPES)}, "
                    f"got {_short_fragment(error_type)}"
                ),
            ))
            continue

        if error_type != "legal_error":
            continue
        reference_ids = error.get("reference_ids")
        if not isinstance(reference_ids, list) or not any(
            _is_non_empty_string(item) for item in reference_ids
        ):
            problems.append(Violation(
                path=f"{path}.reference_ids",
                violation_class="legal_error_without_reference",
                fragment=(
                    "type='legal_error' requires a non-empty reference_ids[]; "
                    f"got {_short_fragment(reference_ids)}"
                ),
            ))
    return problems


def _critical_reference_ids(data: dict[str, Any]) -> set[str]:
    critical_ids: set[str] = set()
    for finding in data.get("findings", []):
        if not isinstance(finding, dict) or finding.get("category") != "critical":
            continue
        critical_ids.update(
            item for item in (finding.get("reference_ids") or [])
            if _is_non_empty_string(item)
        )
    scoring = data.get("scoring", {})
    if isinstance(scoring, dict) and scoring.get("grade") in {"D", "F"}:
        critical_ids.update(
            item for item in (scoring.get("key_reference_ids") or [])
            if _is_non_empty_string(item)
        )
    return critical_ids


def _critical_quorum_deficits(data: dict[str, Any]) -> list[str]:
    """Apply the cross-source policy for norms carrying a critical conclusion.

    The rule that survived from the retired specification, unchanged: a critical
    norm needs at least two sources on **distinct hosts**, and at least one of
    them ``official`` or else two ``legal_database`` ones.  Distinctness is
    counted by netloc, not by URL — two addresses inside one domain are one
    source, not two.  ``official`` is fail-closed: a host the classifier does
    not know cannot buy that status by self-declaration.

    A deficit never fails the build.  It degrades the report to mandatory manual
    review and caps the grade at ``D`` (see :func:`_apply_review_degradation`),
    because a missing second source is an incomplete check, not corrupt data.
    """
    references = data.get("legal_references", [])
    if not isinstance(references, list):
        return []
    by_id = {
        reference.get("id"): reference
        for reference in references
        if isinstance(reference, dict) and _is_non_empty_string(reference.get("id"))
    }
    deficits: list[str] = []
    for reference_id in sorted(_critical_reference_ids(data)):
        reference = by_id.get(reference_id)
        if not reference:
            continue
        hosts_by_type = {"official": set(), "legal_database": set()}
        sources = reference.get("sources", [])
        if not isinstance(sources, list):
            deficits.append(reference_id)
            continue
        for source in sources:
            if not isinstance(source, dict):
                continue
            source_type = source.get("source_type")
            url_parts = _source_url_parts(source.get("url"))
            if source_type not in VALID_SOURCE_TYPES or url_parts is None:
                continue
            netloc, hostname = url_parts
            expected = expected_source_type(hostname)
            if expected is not None and expected != source_type:
                continue
            if source_type == "official" and expected != "official":
                continue
            hosts_by_type[source_type].add(netloc)
        distinct_hosts = hosts_by_type["official"] | hosts_by_type["legal_database"]
        type_quorum = bool(hosts_by_type["official"]) or len(hosts_by_type["legal_database"]) >= 2
        if len(distinct_hosts) < 2 or not type_quorum:
            deficits.append(reference_id)
    return deficits


def _apply_review_degradation(data: dict[str, Any]) -> list[str]:
    adjustments: list[str] = []
    search_failed_ids = [
        str(finding.get("id") or f"index-{index}")
        for index, finding in enumerate(data.get("findings", []))
        if isinstance(finding, dict) and finding.get("reference_search_failed") is True
    ]
    quorum_deficits = _critical_quorum_deficits(data)

    if search_failed_ids or quorum_deficits:
        if data.get("manual_review_required") is not True:
            data["manual_review_required"] = True
            reasons = []
            if search_failed_ids:
                reasons.append("reference_search_failed=" + ",".join(search_failed_ids))
            if quorum_deficits:
                reasons.append("critical_quorum=" + ",".join(quorum_deficits))
            adjustments.append("manual_review_required=true (" + "; ".join(reasons) + ")")

    if quorum_deficits:
        scoring = data.get("scoring")
        if isinstance(scoring, dict):
            grade = scoring.get("grade")
            # Cap at D rather than decrementing one step: the operation is
            # deterministic and idempotent across the standalone and renderer
            # passes, and a critical unsupported norm cannot retain A/B/C.
            if grade in GRADE_ORDER and GRADE_ORDER[grade] < GRADE_ORDER["D"]:
                scoring["grade"] = "D"
                adjustments.append(
                    f"scoring.grade={grade}->D (critical source quorum deficit: "
                    + ",".join(quorum_deficits)
                    + ")"
                )
    return adjustments


def _collect_empty_legal_base_violation(data: dict[str, Any]) -> list[Violation]:
    references = data.get("legal_references", [])
    if references != []:
        return []
    validation = data.get("validation", {})
    size_strategy = validation.get("size_strategy") if isinstance(validation, dict) else None
    mode = data.get("mode")
    if mode is None and isinstance(validation, dict):
        mode = validation.get("mode")
    has_critical = any(
        isinstance(finding, dict) and finding.get("category") == "critical"
        for finding in data.get("findings", [])
    )
    if (
        size_strategy != "summary_only"
        and mode != "structural_only"
        and has_critical
        and data.get("manual_review_required") is not True
    ):
        return [Violation(
            path="manual_review_required",
            violation_class="critical_without_legal_references",
            fragment=(
                f"legal_references=[], size_strategy={size_strategy!r}, mode={mode!r}, "
                "critical finding present"
            ),
        )]
    return []


def _value_differences(actual: Any, expected: Any, path: str) -> Iterable[Violation]:
    if type(actual) is not type(expected):
        yield Violation(
            path=path,
            violation_class="registry_field_mismatch",
            fragment=f"report={_short_fragment(actual)}; registry={_short_fragment(expected)}",
        )
        return
    if isinstance(actual, dict):
        for key in sorted(set(actual) | set(expected)):
            child_path = f"{path}.{key}"
            if key not in actual:
                yield Violation(
                    path=child_path,
                    violation_class="registry_field_mismatch",
                    fragment=f"missing in report; registry={_short_fragment(expected[key])}",
                )
            elif key not in expected:
                yield Violation(
                    path=child_path,
                    violation_class="registry_field_mismatch",
                    fragment=f"extra in report={_short_fragment(actual[key])}",
                )
            else:
                yield from _value_differences(actual[key], expected[key], child_path)
        return
    if isinstance(actual, list):
        common = min(len(actual), len(expected))
        for index in range(common):
            yield from _value_differences(actual[index], expected[index], f"{path}[{index}]")
        for index in range(common, len(actual)):
            yield Violation(
                path=f"{path}[{index}]",
                violation_class="registry_field_mismatch",
                fragment=f"extra in report={_short_fragment(actual[index])}",
            )
        for index in range(common, len(expected)):
            yield Violation(
                path=f"{path}[{index}]",
                violation_class="registry_field_mismatch",
                fragment=f"missing in report; registry={_short_fragment(expected[index])}",
            )
        return
    if actual != expected:
        yield Violation(
            path=path,
            violation_class="registry_field_mismatch",
            fragment=f"report={_short_fragment(actual)}; registry={_short_fragment(expected)}",
        )


def reconcile_with_effective_registry(
    data: dict[str, Any], effective_registry: Any
) -> list[Violation]:
    """Require every retained report reference to exactly equal its registry record.

    Registry records omitted from the final report are legitimate Phase-11 deletions.
    A retained record with an unknown id or any changed field is structural failure.
    """
    if not isinstance(effective_registry, dict) or not isinstance(
        effective_registry.get("references"), list
    ):
        return [Violation(
            path="legal_references.effective.json",
            violation_class="invalid_effective_registry",
            fragment="expected a JSON object with references[]",
        )]

    registry_by_id: dict[str, dict[str, Any]] = {}
    for index, reference in enumerate(effective_registry["references"]):
        if not isinstance(reference, dict) or not _is_non_empty_string(reference.get("id")):
            return [Violation(
                path=f"legal_references.effective.json.references[{index}]",
                violation_class="invalid_effective_registry",
                fragment=_short_fragment(reference),
            )]
        registry_by_id[reference["id"]] = reference

    problems: list[Violation] = []
    references = data.get("legal_references", [])
    if not isinstance(references, list):
        return problems
    for index, reference in enumerate(references):
        if not isinstance(reference, dict):
            continue
        reference_id = reference.get("id")
        if reference_id not in registry_by_id:
            problems.append(Violation(
                path=f"legal_references[{index}].id",
                violation_class="registry_reference_missing",
                fragment=_short_fragment(reference_id),
            ))
            continue
        problems.extend(_value_differences(
            reference,
            registry_by_id[reference_id],
            f"legal_references[{index}]",
        ))
    return problems


def validate_derived_report_data(
    data: dict[str, Any], effective_registry: Any
) -> ValidationResult:
    """Run A-1 and A-2 invariants on data whose views have already been derived."""
    adjustments = _apply_review_degradation(data)
    violations: list[Violation] = []
    violations.extend(_collect_freetext_violations(data))
    violations.extend(_collect_reference_structure_violations(data))
    violations.extend(_collect_reference_usage_violations(data))
    violations.extend(_collect_formal_error_violations(data))
    violations.extend(_collect_deadline_basis_violations(data))
    violations.extend(_collect_empty_legal_base_violation(data))
    violations.extend(reconcile_with_effective_registry(data, effective_registry))
    return ValidationResult(data=data, violations=violations, adjustments=adjustments)


def validate_report_data(
    report_data: dict[str, Any], effective_registry: Any
) -> ValidationResult:
    """Schema-check, derive all views, then run the executable A-1/A-2 gate."""
    data = copy.deepcopy(report_data)
    validate_findings_schema(data)
    derive_views(data)
    return validate_derived_report_data(data, effective_registry)


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read {label} {path}: {error}") from error


def _persist_adjustments(
    input_path: Path,
    original: dict[str, Any],
    adjusted: dict[str, Any],
) -> None:
    output = copy.deepcopy(original)
    output["manual_review_required"] = adjusted.get("manual_review_required", False)
    if isinstance(output.get("scoring"), dict) and isinstance(adjusted.get("scoring"), dict):
        output["scoring"]["grade"] = adjusted["scoring"].get("grade")
    input_path.write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and reconcile a schema-2.1 legal report after deriving views."
    )
    parser.add_argument("report", help="report-data.json")
    parser.add_argument(
        "--registry",
        help=(
            "effective registry path (default: legal_references.effective.json "
            "next to report-data.json)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report_path = Path(args.report)
    registry_path = (
        Path(args.registry)
        if args.registry
        else report_path.with_name("legal_references.effective.json")
    )
    try:
        report_data = _read_json(report_path, "report data")
        effective_registry = _read_json(registry_path, "effective registry")
    except ValueError as error:
        print(f"Report data validation FAILED: {error}", file=sys.stderr)
        return 2
    if not isinstance(report_data, dict):
        print("Report data validation FAILED: report must be a JSON object", file=sys.stderr)
        return 1
    try:
        result = validate_report_data(report_data, effective_registry)
    except (ValueError, TypeError) as error:
        print(f"Report data schema validation FAILED: {error}", file=sys.stderr)
        return 1

    if result.adjustments:
        try:
            _persist_adjustments(report_path, report_data, result.data)
        except (OSError, UnicodeError) as error:
            print(f"Report data validation FAILED: cannot persist adjustments: {error}", file=sys.stderr)
            return 2
        for adjustment in result.adjustments:
            print(f"Report data adjustment: {adjustment}", file=sys.stderr)

    if result.violations:
        print(
            f"Report data validation FAILED ({len(result.violations)} violation(s)):",
            file=sys.stderr,
        )
        for violation in result.violations:
            print(
                f"- [{violation.violation_class}] {violation.path}: {violation.fragment}",
                file=sys.stderr,
            )
        print(
            json.dumps(
                [violation.to_dict() for violation in result.violations],
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 1

    print(
        f"Report data validation OK: "
        f"{len(result.data.get('findings', []))} findings, "
        f"{len(result.data.get('legal_references', []))} references"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
