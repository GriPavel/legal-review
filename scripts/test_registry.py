#!/usr/bin/env python3
"""Tests for the registry/1 build, validation, and attachment path."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).parent))

from attach_registry import attach_registry
from build_registry import apply_registry_patch
from validate_registry import validate_registry


SCRIPTS_DIR = Path(__file__).parent


def _source(domain: str, quote: str = "Дословная цитата проверенного текста нормы.") -> dict:
    return {
        "url": f"https://{domain}/document/1",
        "quote": quote,
        "accessed_at": "2026-08-07",
        "source_type": "official" if domain == "pravo.gov.ru" else "legal_database",
        "edition_note": "Действующая редакция на дату проверки",
    }


def _reference(reference_id: str = "ref-001", canonical_key: str = "law:test:1") -> dict:
    return {
        "id": reference_id,
        "canonical_key": canonical_key,
        "type": "code_article",
        "title": "Проверяемая норма",
        "checked_claim": (
            "Проверено конкретное правовое последствие при наступлении "
            "указанных в норме условий и соблюдении установленного порядка."
        ),
        "verification_status": "verified",
        "sources": [_source("pravo.gov.ru"), _source("consultant.ru")],
        "edition": {"date": "2026-08-07", "status": "active"},
        "edition_relevant_date": "2026-08-07",
        "aka_keys": [],
        "discrepancies": [],
        "verified_in_phase": ["5"],
        "availability_notes": [],
    }


def _registry(*references: dict) -> dict:
    return {
        "schema": "registry/1",
        "generated_at": "2026-08-07T12:00:00Z",
        "references": list(references or (_reference(),)),
    }


def test_apply_patch_sets_status_and_appends_sources_and_discrepancies() -> None:
    registry = _registry()
    patch = {
        "schema": "registry-patch/1",
        "patches": [{
            "id": "ref-001",
            "set": {
                "verification_status": "partial",
                "verified_in_phase": ["5", "9.5"],
                "availability_notes": ["Один резервный источник вернул 429"],
            },
            "append": {
                "sources": [_source("garant.ru", "Цитата расходится в части срока.")],
                "discrepancies": ["Во втором источнике иначе указан срок"],
            },
        }],
    }

    effective = apply_registry_patch(registry, patch)

    reference = effective["references"][0]
    assert reference["verification_status"] == "partial"
    assert reference["verified_in_phase"] == ["5", "9.5"]
    assert len(reference["sources"]) == 3
    assert reference["discrepancies"] == ["Во втором источнике иначе указан срок"]
    assert registry["references"][0]["verification_status"] == "verified"
    assert len(registry["references"][0]["sources"]) == 2
    assert validate_registry(effective) == []


def test_patch_for_unknown_id_returns_nonzero(tmp_path: Path) -> None:
    registry_path = tmp_path / "legal_references.json"
    patch_path = tmp_path / "registry-patch.json"
    output_path = tmp_path / "legal_references.effective.json"
    registry_path.write_text(json.dumps(_registry()), encoding="utf-8")
    patch_path.write_text(json.dumps({
        "schema": "registry-patch/1",
        "patches": [{"id": "ref-999", "set": {}, "append": {}}],
    }), encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "build_registry.py"),
            str(registry_path),
            str(patch_path),
            "--output",
            str(output_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode != 0
    assert "unknown registry id" in completed.stderr
    assert not output_path.exists()


def test_duplicate_ids_are_reported() -> None:
    problems = validate_registry(_registry(
        _reference("ref-001", "law:test:1"),
        _reference("ref-001", "law:test:2"),
    ))
    assert any("duplicate id" in problem for problem in problems)


def test_duplicate_canonical_keys_are_reported() -> None:
    problems = validate_registry(_registry(
        _reference("ref-001", "law:test:1"),
        _reference("ref-002", "law:test:1"),
    ))
    assert any("duplicate canonical_key" in problem for problem in problems)


def test_short_checked_claim_is_reported() -> None:
    reference = _reference()
    reference["checked_claim"] = "Слишком коротко"
    problems = validate_registry(_registry(reference))
    assert any("checked_claim" in problem and "50" in problem for problem in problems)


def test_source_without_quote_is_reported() -> None:
    reference = _reference()
    del reference["sources"][0]["quote"]
    problems = validate_registry(_registry(reference))
    assert any("sources[0].quote" in problem for problem in problems)


def test_two_sources_on_same_second_level_domain_do_not_form_quorum() -> None:
    reference = _reference()
    reference["sources"] = [
        _source("docs.example.org"),
        _source("law.example.org"),
    ]
    problems = validate_registry(_registry(reference))
    assert any("different second-level domains" in problem for problem in problems)


def test_valid_registry_has_no_problems() -> None:
    assert validate_registry(_registry()) == []


def test_edition_and_aka_keys_are_separate_validated_fields() -> None:
    reference = _reference()
    reference["aka_keys"] = ["jurisdiction:RU|source_law:GK|article:old"]
    assert validate_registry(_registry(reference)) == []


def test_edition_or_aka_component_inside_canonical_key_is_rejected() -> None:
    reference = _reference(canonical_key="law:test:1|edition:2020-01-01")
    problems = validate_registry(_registry(reference))
    assert any("must not embed edition or aka_keys" in problem for problem in problems)


def test_attach_registry_replaces_model_value_without_rewriting_records() -> None:
    registry = _registry()
    draft = {"schema_version": "2.1", "legal_references": [{"model": "value"}]}
    attached = attach_registry(draft, registry)
    assert attached["legal_references"] == registry["references"]
    assert attached["legal_references"] is not registry["references"]
    assert draft["legal_references"] == [{"model": "value"}]
