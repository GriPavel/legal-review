#!/usr/bin/env python3
"""Executable A-1/A-2 report-data invariant tests."""
from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from validate_report_data import expected_source_type, validate_report_data


SKILL_DIR = Path(__file__).parent.parent
SAMPLE_PATH = SKILL_DIR / "examples" / "sample-data-v2.1.json"
REGISTRY_PATH = SKILL_DIR / "examples" / "legal_references.effective.json"
VALIDATOR_PATH = SKILL_DIR / "scripts" / "validate_report_data.py"


def sample_data() -> dict:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


def sample_registry() -> dict:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def registry_for(data: dict) -> dict:
    return {
        "schema": "registry/1",
        "generated_at": "2026-08-07T12:00:00Z",
        "references": copy.deepcopy(data.get("legal_references", [])),
    }


def classes(result) -> set[str]:
    return {violation.violation_class for violation in result.violations}


def one_critical_without_references(*, search_failed: bool = False) -> dict:
    data = sample_data()
    data["findings"] = [{
        "id": "F-EMPTY",
        "category": "critical",
        "title": "Критический вывод без базы",
        "actionable": False,
        "action_type": "inform",
        "rationale": "Вывод требует отдельного обоснования.",
        "risk_summary": "Возможны значительные неблагоприятные последствия.",
        "consequences": "Решение нельзя принимать без дополнительной проверки.",
        "reference_ids": [],
        "reference_not_applicable": not search_failed,
        "reference_search_failed": search_failed,
        "linked_findings": [],
    }]
    data["legal_references"] = []
    data["deadlines"] = []
    data["scoring"]["key_reference_ids"] = []
    data["manual_review_required"] = False
    data["manual_review_reasons"] = []
    return data


def test_valid_sample_passes_all_invariants() -> None:
    result = validate_report_data(sample_data(), sample_registry())
    assert result.ok
    assert result.violations == []


@pytest.mark.parametrize(
    "citation",
    [
        "статья 5",
        "статьи 5",
        "статью 3.5",
        "статьёй 8",
        "статьей 8",
        "статей 10",
        "статьям 11",
        "ст. 12",
        "ч. 2",
        "п. 3.1",
        "пп. 4",
        "абз. 5",
    ],
)
def test_free_text_detector_covers_required_cases_on_inactive_finding(citation: str) -> None:
    data = sample_data()
    data["findings"].append({
        "id": "F-INACTIVE",
        "category": "minor",
        "title": "Неактивная находка",
        "actionable": False,
        "action_type": "inform",
        "rationale": f"Вывод сформулирован со ссылкой: {citation}.",
        "risk_summary": "Отдельное наблюдение.",
        "consequences": "Нет немедленного действия.",
        "reference_ids": [],
        "reference_not_applicable": True,
        "linked_findings": [],
    })
    result = validate_report_data(data, sample_registry())
    matches = [
        violation for violation in result.violations
        if violation.violation_class == "free_text_legal_reference"
    ]
    assert any(item.path == "findings[3].rationale" for item in matches)


def test_document_quoting_its_own_norm_in_current_text_passes() -> None:
    data = sample_data()
    data["findings"][0]["current_text"] = (
        "Ответственность наступает на основании ч. 1 ст. 28.2 КоАП РФ."
    )
    result = validate_report_data(data, sample_registry())
    assert result.ok


def test_reference_titles_quotes_and_honest_refusal_fields_are_not_scanned() -> None:
    data = sample_data()
    data["legal_references"][0]["title"] = "статью 3.5 следует проверить"
    data["legal_references"][0]["sources"][0]["quote"] = "Содержание ст. 8 источника"
    data["unverified_topics"][0]["norm_title"] = "статья 9"
    data["unverified_topics"][0]["what_was_checked"] = "Проверялась ч. 2"
    data["unverified_topics"][0]["what_is_unconfirmed"] = "Не подтверждён п. 3"
    result = validate_report_data(data, registry_for(data))
    assert result.ok


def test_short_checked_claim_is_structural_violation() -> None:
    data = sample_data()
    data["legal_references"][0]["checked_claim"] = "Слишком кратко"
    result = validate_report_data(data, registry_for(data))
    assert "checked_claim_too_short" in classes(result)


@pytest.mark.parametrize("claim", [
    "Регулирует общие правоотношения между участниками гражданского оборота.",
    "Регулирует " + "правоотношения" * 5,
])
def test_generic_checked_claim_is_structural_violation(claim: str) -> None:
    data = sample_data()
    data["legal_references"][0]["checked_claim"] = claim
    result = validate_report_data(data, registry_for(data))
    assert "checked_claim_generic" in classes(result)


def test_duplicate_canonical_key_is_structural_violation() -> None:
    data = sample_data()
    data["legal_references"][1]["canonical_key"] = data["legal_references"][0]["canonical_key"]
    result = validate_report_data(data, registry_for(data))
    assert "duplicate_canonical_key" in classes(result)


@pytest.mark.parametrize("field", ["quote", "url", "source_type"])
def test_each_required_source_field_is_enforced(field: str) -> None:
    data = sample_data()
    data["legal_references"][0]["sources"][0].pop(field)
    result = validate_report_data(data, registry_for(data))
    assert any(
        violation.violation_class == "source_field_missing"
        and violation.path.endswith("." + field)
        for violation in result.violations
    )


def test_non_list_sources_is_source_field_violation() -> None:
    data = sample_data()
    data["legal_references"][0]["sources"] = "not-a-list"
    result = validate_report_data(data, registry_for(data))
    assert "source_field_missing" in classes(result)


@pytest.mark.parametrize("url", ["javascript:alert(1)", "file:///tmp/law", "ftp://example.org/law"])
def test_only_http_and_https_source_urls_are_allowed(url: str) -> None:
    data = sample_data()
    data["legal_references"][0]["sources"][0]["url"] = url
    result = validate_report_data(data, registry_for(data))
    assert "unsafe_source_url" in classes(result)


@pytest.mark.parametrize(
    ("url", "source_type"),
    [
        ("https://consultant.ru/document/1", "official"),
        ("https://unknown.example/law", "official"),
        ("https://pravo.gov.ru/law", "legal_database"),
    ],
)
def test_source_type_must_match_a_known_domain(url: str, source_type: str) -> None:
    data = sample_data()
    source = data["legal_references"][0]["sources"][0]
    source["url"] = url
    source["source_type"] = source_type
    result = validate_report_data(data, registry_for(data))
    assert "source_type_domain_mismatch" in classes(result)


def test_dangling_reference_id_is_structural_violation() -> None:
    data = sample_data()
    data["findings"][0]["reference_ids"] = ["ref-999"]
    result = validate_report_data(data, sample_registry())
    assert "dangling_reference_id" in classes(result)


def test_deadline_basis_must_reference_verified_registry_record() -> None:
    data = sample_data()
    data["deadlines"][0]["basis_reference_ids"] = ["ref-999"]
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.violation_class == "dangling_reference_id"
        and violation.path == "deadlines[0].basis_reference_ids[0]"
        for violation in result.violations
    )


def test_partial_reference_cannot_be_deadline_basis() -> None:
    data = sample_data()
    data["deadlines"][0]["basis_reference_ids"] = ["ref-002"]
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.violation_class == "deadline_basis_not_verified"
        and violation.path == "deadlines[0].basis_reference_ids[0]"
        for violation in result.violations
    )


def test_manual_review_reason_reference_ids_use_the_same_existence_check() -> None:
    data = sample_data()
    data["manual_review_reasons"][0]["reference_ids"] = ["ref-999"]
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.violation_class == "dangling_reference_id"
        and violation.path == "manual_review_reasons[0].reference_ids[0]"
        for violation in result.violations
    )


def test_non_list_reference_ids_is_structural_violation() -> None:
    data = sample_data()
    data["findings"][1]["reference_ids"] = "ref-002"
    result = validate_report_data(data, sample_registry())
    assert "invalid_reference_ids_shape" in classes(result)


def test_unverified_reference_cannot_be_used() -> None:
    data = sample_data()
    data["legal_references"][0]["verification_status"] = "unverified"
    result = validate_report_data(data, registry_for(data))
    assert "unverified_reference_used" in classes(result)


def test_same_host_urls_do_not_form_critical_quorum_and_degrade_without_failure() -> None:
    data = sample_data()
    reference = data["legal_references"][0]
    reference["sources"] = [
        {
            "url": "https://pravo.gov.ru/law/one",
            "quote": "Первая подтверждающая цитата.",
            "source_type": "official",
        },
        {
            "url": "https://pravo.gov.ru/law/two",
            "quote": "Вторая подтверждающая цитата с того же хоста.",
            "source_type": "official",
        },
    ]
    data["manual_review_required"] = False
    data["scoring"]["grade"] = "A"
    result = validate_report_data(data, registry_for(data))
    assert result.ok
    assert result.data["manual_review_required"] is True
    assert result.data["scoring"]["grade"] == "D"
    assert any("critical_quorum=ref-001" in item for item in result.adjustments)


def test_phase_9_5_downgrade_of_a_critical_norm_moves_finding_and_grade() -> None:
    """C-1 cascade stub: the carrier of `critical` is findings[], not a risks[] array.

    Phase 9.5 downgrades a norm to `partial` and leaves it with one source.  The
    executable gate must notice through `findings[].category == critical`, force
    manual review and cap the grade; the same data with the finding downgraded to
    `substantial` (what the cascade is required to write) stops triggering it.
    """
    data = sample_data()
    reference = data["legal_references"][0]
    reference["verification_status"] = "partial"
    reference["sources"] = [reference["sources"][0]]
    data["deadlines"] = []
    data["manual_review_required"] = False
    data["scoring"]["grade"] = "B"
    critical = next(
        finding for finding in data["findings"]
        if reference["id"] in (finding.get("reference_ids") or [])
    )
    critical["category"] = "critical"

    result = validate_report_data(data, registry_for(data))
    assert result.ok
    assert result.data["manual_review_required"] is True
    assert result.data["scoring"]["grade"] == "D"
    assert any(f"critical_quorum={reference['id']}" in item for item in result.adjustments)

    cascaded = copy.deepcopy(data)
    cascaded_finding = next(
        finding for finding in cascaded["findings"] if finding["id"] == critical["id"]
    )
    cascaded_finding["category"] = "substantial"
    cascaded["scoring"]["key_reference_ids"] = []
    cascaded_result = validate_report_data(cascaded, registry_for(cascaded))
    assert cascaded_result.ok
    assert cascaded_result.data["manual_review_required"] is False
    assert cascaded_result.data["scoring"]["grade"] == "B"


def test_two_legal_databases_on_distinct_hosts_form_critical_quorum() -> None:
    data = sample_data()
    data["legal_references"][0]["sources"] = [
        {
            "url": "https://consultant.ru/document/one",
            "quote": "Первая подтверждающая цитата.",
            "source_type": "legal_database",
        },
        {
            "url": "https://garant.ru/document/two",
            "quote": "Вторая подтверждающая цитата.",
            "source_type": "legal_database",
        },
    ]
    data["manual_review_required"] = False
    data["scoring"]["grade"] = "C"
    result = validate_report_data(data, registry_for(data))
    assert result.ok
    assert result.data["manual_review_required"] is False
    assert result.data["scoring"]["grade"] == "C"


def test_empty_legal_base_with_confident_critical_verdict_fails() -> None:
    data = one_critical_without_references()
    result = validate_report_data(data, registry_for(data))
    assert "critical_without_legal_references" in classes(result)


def test_empty_legal_base_is_allowed_in_summary_only_mode() -> None:
    data = one_critical_without_references()
    data["validation"]["size_strategy"] = "summary_only"
    result = validate_report_data(data, registry_for(data))
    assert result.ok


def test_reference_search_failed_automatically_requires_manual_review() -> None:
    data = one_critical_without_references(search_failed=True)
    result = validate_report_data(data, registry_for(data))
    assert result.ok
    assert result.data["manual_review_required"] is True
    assert any("reference_search_failed=F-EMPTY" in item for item in result.adjustments)


def test_invalid_legal_references_shape_is_reported() -> None:
    data = sample_data()
    data["legal_references"] = {"not": "a list"}
    result = validate_report_data(data, {"references": []})
    assert "invalid_legal_references_shape" in classes(result)


def test_registry_may_contain_records_deleted_from_final_report() -> None:
    data = sample_data()
    data["findings"] = [data["findings"][0]]
    data["deadlines"] = []
    data["legal_references"] = [data["legal_references"][0]]
    data["scoring"]["key_reference_ids"] = ["ref-001"]
    data["manual_review_reasons"] = []
    result = validate_report_data(data, sample_registry())
    assert result.ok


def test_report_reference_absent_from_effective_registry_is_forbidden() -> None:
    data = sample_data()
    registry = sample_registry()
    registry["references"] = registry["references"][1:]
    result = validate_report_data(data, registry)
    assert "registry_reference_missing" in classes(result)


def test_registry_record_field_mismatch_names_exact_field_path() -> None:
    data = sample_data()
    data["legal_references"][0]["sources"][0]["quote"] = "Искажённая цитата"
    result = validate_report_data(data, sample_registry())
    mismatches = [
        violation for violation in result.violations
        if violation.violation_class == "registry_field_mismatch"
    ]
    assert any(item.path == "legal_references[0].sources[0].quote" for item in mismatches)


def test_invalid_effective_registry_shape_is_reported() -> None:
    result = validate_report_data(sample_data(), {"schema": "registry/1"})
    assert "invalid_effective_registry" in classes(result)


def test_cli_missing_effective_registry_is_hard_read_failure(tmp_path: Path) -> None:
    report_path = tmp_path / "report-data.json"
    report_path.write_text(json.dumps(sample_data(), ensure_ascii=False), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(VALIDATOR_PATH), str(report_path)],
        cwd=SKILL_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "effective registry" in completed.stderr


def test_cli_persists_non_failing_quorum_degradation(tmp_path: Path) -> None:
    data = sample_data()
    data["legal_references"][0]["sources"] = [
        {
            "url": "https://pravo.gov.ru/law/one",
            "quote": "Первая подтверждающая цитата.",
            "source_type": "official",
        },
        {
            "url": "https://pravo.gov.ru/law/two",
            "quote": "Вторая подтверждающая цитата.",
            "source_type": "official",
        },
    ]
    data["manual_review_required"] = False
    data["scoring"]["grade"] = "A"
    report_path = tmp_path / "report-data.json"
    registry_path = tmp_path / "legal_references.effective.json"
    report_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    registry_path.write_text(json.dumps(registry_for(data), ensure_ascii=False), encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(VALIDATOR_PATH), str(report_path)],
        cwd=SKILL_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert completed.returncode == 0, completed.stderr
    assert persisted["manual_review_required"] is True
    assert persisted["scoring"]["grade"] == "D"


def test_cli_accumulates_all_structural_violations_and_emits_json(tmp_path: Path) -> None:
    data = sample_data()
    data["findings"][0]["rationale"] = "Прямая ссылка на статью 3.5 запрещена."
    data["findings"][1]["reference_ids"] = ["ref-999"]
    data["legal_references"][0]["checked_claim"] = "Кратко"
    data["legal_references"][0]["sources"][0].pop("quote")
    data["legal_references"][0]["sources"][1]["url"] = "file:///tmp/source"
    report_path = tmp_path / "report-data.json"
    registry_path = tmp_path / "legal_references.effective.json"
    report_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    registry_path.write_text(json.dumps(registry_for(data), ensure_ascii=False), encoding="utf-8")

    completed = subprocess.run(
        [sys.executable, str(VALIDATOR_PATH), str(report_path)],
        cwd=SKILL_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 1
    payload = json.loads(completed.stdout)
    emitted_classes = {item["class"] for item in payload}
    assert {
        "free_text_legal_reference",
        "dangling_reference_id",
        "checked_claim_too_short",
        "source_field_missing",
        "unsafe_source_url",
    }.issubset(emitted_classes)
    assert "Report data validation FAILED" in completed.stderr
    assert "findings[0].rationale" in completed.stderr


# ============================================================
# Волна E — новые модельные носители проходят те же инварианты
# ============================================================


WAVE_E_PATH = SKILL_DIR / "examples" / "sample-data-v3.json"


def wave_e_data() -> dict:
    return json.loads(WAVE_E_PATH.read_text(encoding="utf-8"))


def test_wave_e_fixture_passes_the_executable_gate() -> None:
    data = wave_e_data()
    result = validate_report_data(data, sample_registry())
    assert result.ok, [violation.to_dict() for violation in result.violations]


def test_free_text_legal_reference_is_banned_in_next_steps() -> None:
    data = wave_e_data()
    data["next_steps"][0]["detail"] = "Сослаться на ст. 401 ГК РФ при ответе исполнителю."
    result = validate_report_data(data, sample_registry())
    assert "free_text_legal_reference" in classes(result)
    assert any(
        violation.path == "next_steps[0].detail" for violation in result.violations
    )


def test_free_text_legal_reference_is_banned_in_missing_documents() -> None:
    data = wave_e_data()
    data["missing_documents"][0]["why_needed"] = "Нужно по ч. 2 ст. 720 для приёмки."
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.path == "missing_documents[0].why_needed"
        and violation.violation_class == "free_text_legal_reference"
        for violation in result.violations
    )


# ============================================================
# formal_errors[] — инварианты, которые стережёт валидатор
# ============================================================


def test_structural_error_needs_no_reference_ids() -> None:
    """Структурный дефект — факт о документе, правовая база ему не нужна."""
    data = sample_data()
    data["formal_errors"] = [{
        "type": "structural_error",
        "title": "Не указан размер платы",
        "description": "Существенный реквизит отсутствует в тексте.",
        "severity": "substantial",
    }]
    result = validate_report_data(data, sample_registry())
    assert result.ok, [violation.to_dict() for violation in result.violations]


def test_legal_error_without_reference_ids_is_structural_violation() -> None:
    data = sample_data()
    data["formal_errors"] = [{
        "type": "legal_error",
        "title": "Условие противоречит общему правилу",
        "description": "Без свободно-текстовых ссылок на нормы.",
        "severity": "substantial",
    }]
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.violation_class == "legal_error_without_reference"
        and violation.path == "formal_errors[0].reference_ids"
        for violation in result.violations
    )


def test_legal_error_with_empty_reference_ids_is_structural_violation() -> None:
    data = sample_data()
    data["formal_errors"] = [{
        "type": "legal_error",
        "title": "Условие противоречит общему правилу",
        "description": "Без свободно-текстовых ссылок на нормы.",
        "severity": "substantial",
        "reference_ids": [],
    }]
    result = validate_report_data(data, sample_registry())
    assert "legal_error_without_reference" in classes(result)


def test_legal_error_with_existing_reference_passes() -> None:
    data = sample_data()
    data["formal_errors"] = [{
        "type": "legal_error",
        "title": "Условие противоречит общему правилу",
        "description": "Без свободно-текстовых ссылок на нормы.",
        "severity": "substantial",
        "reference_ids": ["ref-001"],
    }]
    result = validate_report_data(data, sample_registry())
    assert result.ok, [violation.to_dict() for violation in result.violations]


def test_legal_error_reference_must_exist_in_registry() -> None:
    """Непустой reference_ids не спасает: существование проверяется тем же гейтом."""
    data = sample_data()
    data["formal_errors"] = [{
        "type": "legal_error",
        "title": "Условие противоречит общему правилу",
        "description": "Без свободно-текстовых ссылок на нормы.",
        "severity": "substantial",
        "reference_ids": ["ref-999"],
    }]
    result = validate_report_data(data, sample_registry())
    assert "dangling_reference_id" in classes(result)


@pytest.mark.parametrize("error_type", ["minor_typo", "authority_error", "", None])
def test_formal_error_type_is_binary(error_type: object) -> None:
    """Третьего значения нет: рендерер напечатал бы его как структурную ошибку."""
    data = sample_data()
    data["formal_errors"] = [{
        "type": error_type,
        "title": "Проблема",
        "description": "Описание без ссылок на нормы.",
        "severity": "minor",
    }]
    result = validate_report_data(data, sample_registry())
    assert any(
        violation.violation_class == "formal_error_type_invalid"
        and violation.path == "formal_errors[0].type"
        for violation in result.violations
    )


def test_non_list_formal_errors_is_structural_violation() -> None:
    data = sample_data()
    data["formal_errors"] = "not-a-list"
    result = validate_report_data(data, sample_registry())
    assert "invalid_formal_errors_shape" in classes(result)


def test_formal_error_entry_must_be_an_object() -> None:
    data = sample_data()
    data["formal_errors"] = ["Не указан размер платы"]
    result = validate_report_data(data, sample_registry())
    assert "invalid_formal_errors_shape" in classes(result)


# ============================================================
# Классификация источника по домену — перенесено оттуда же
# ============================================================


def test_aggregator_of_court_decisions_is_not_an_official_source() -> None:
    """sudact.ru публикует решения судов, но первичным источником не является."""
    assert expected_source_type("sudact.ru") == "legal_database"
    assert expected_source_type("www.sudact.ru") == "legal_database"


def test_known_official_hosts_keep_their_status() -> None:
    assert expected_source_type("pravo.gov.ru") == "official"
    assert expected_source_type("vsrf.ru") == "official"
    assert expected_source_type("kad.arbitr.ru") == "official"


def test_unknown_host_is_not_classified_at_all() -> None:
    """Fail-closed: неизвестный домен не получает статус, а не получает official."""
    assert expected_source_type("unknown.example") is None
