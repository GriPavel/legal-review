"""Offline structural acceptance checks for the seven-class routing corpus."""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests" / "fixtures" / "routing-corpus"
PROFILES = ROOT / "references" / "document-profiles.md"
EXPECTED_CLASSES = {
    "contract",
    "corporate",
    "hr",
    "claim",
    "litigation",
    "regulatory",
    "other",
}
REQUIRED_FILES = {"input.md", "user-context.md", "expected-routing.md"}
REQUIRED_PROFILE_FIELDS = (
    "extract[]",
    "law_branches[]",
    "law_levels[]",
    "deadline_kinds[]",
    "action_specifics",
    "clarification_sources[]",
)

# Terms are deliberately stored in this corpus test, not in production routing logic. Each term
# must be present both in the fixture's relevant section and in the corresponding class profile.
ROUTING_EXPECTATIONS = {
    "contract": {
        "branches": ("гражданское право", "публично-имущественное регулирование", "полномочи"),
        "levels": ("федеральн", "региональн", "муниципальн"),
    },
    "corporate": {
        "branches": ("корпоративное и гражданское право", "регистрационное регулирование", "полномочи"),
        "levels": ("федеральн", "локальн"),
    },
    "hr": {
        "branches": ("трудовое право", "персональных данных", "полномочи"),
        "levels": ("федеральн", "локальн"),
    },
    "claim": {
        "branches": ("гражданское право", "арбитражн", "досудебн", "полномочи"),
        "levels": ("федеральн",),
    },
    "litigation": {
        "branches": ("арбитражн", "материальн", "полномочи"),
        "levels": ("федеральн", "локальн"),
    },
    "regulatory": {
        "branches": ("административн", "контрольно-надзорн", "земельн", "компетенц"),
        "levels": ("федеральн", "региональн", "муниципальн"),
    },
    "other": {
        "branches": ("информационн", "персональных данных", "потребител", "полномочи"),
        "levels": ("федеральн", "локальн"),
    },
}


def _section(text: str, heading: str, next_level: int) -> str:
    marker = "#" * next_level
    match = re.search(
        rf"(?ms)^{re.escape(marker)} {re.escape(heading)}\s*$\n"
        rf"(?P<body>.*?)(?=^{re.escape(marker)} |\Z)",
        text,
    )
    assert match is not None, heading
    return match.group("body")


def _profile_section(profiles_text: str, document_class: str) -> str:
    return _section(profiles_text, f"`{document_class}`", next_level=2)


def _profile_field(profile_section: str, field: str) -> str:
    return _section(profile_section, f"`{field}`", next_level=3)


def test_routing_corpus_has_exactly_one_directory_per_document_class() -> None:
    actual = {path.name for path in CORPUS.iterdir() if path.is_dir()}
    assert actual == EXPECTED_CLASSES


def test_each_routing_fixture_has_the_same_required_file_set() -> None:
    for document_class in EXPECTED_CLASSES:
        directory = CORPUS / document_class
        actual = {path.name for path in directory.iterdir() if path.is_file()}
        assert actual == REQUIRED_FILES, document_class


def test_expected_routing_covers_class_branches_levels_collectors_and_deadlines() -> None:
    required_headings = (
        "## Классификация",
        "## Ветви права",
        "## Уровни права и коллекторы",
        "## Обязательные сроки",
    )
    for document_class in EXPECTED_CLASSES:
        text = (CORPUS / document_class / "expected-routing.md").read_text(encoding="utf-8")
        assert f"`document_class`: `{document_class}`" in text
        assert all(heading in text for heading in required_headings)
        assert "Федеральный уровень" in text
        assert "Коллектор практики" in text
        assert "Коллектор разъяснений" in text


def test_corpus_contains_no_realistic_personal_or_case_identifiers() -> None:
    forbidden_patterns = {
        "email": re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b"),
        "long_numeric_identifier": re.compile(r"(?<![\w-])\d{8,}(?![\w-])"),
        "case_number": re.compile(r"(?:дел[аоуе]?\s*(?:№|N)|case\s*(?:№|N))", re.I),
        "tax_identifier": re.compile(r"\b(?:ИНН|ОГРН|КПП|СНИЛС)\b", re.I),
    }
    for path in sorted(CORPUS.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        for label, pattern in forbidden_patterns.items():
            assert pattern.search(text) is None, f"{path}: {label}"


def test_document_profiles_cover_each_class_with_all_six_fields() -> None:
    profiles_text = PROFILES.read_text(encoding="utf-8")
    for document_class in EXPECTED_CLASSES:
        profile = _profile_section(profiles_text, document_class)
        for field in REQUIRED_PROFILE_FIELDS:
            assert _profile_field(profile, field).strip(), f"{document_class}: {field}"


def test_document_profiles_contain_fixture_branches_and_relevant_law_levels() -> None:
    profiles_text = PROFILES.read_text(encoding="utf-8")

    for document_class, expected_terms in ROUTING_EXPECTATIONS.items():
        fixture_text = (CORPUS / document_class / "expected-routing.md").read_text(
            encoding="utf-8"
        )
        fixture_branches = _section(fixture_text, "Ветви права", next_level=2).casefold()
        fixture_levels = _section(
            fixture_text, "Уровни права и коллекторы", next_level=2
        ).casefold()

        profile = _profile_section(profiles_text, document_class)
        profile_branches = _profile_field(profile, "law_branches[]").casefold()
        profile_levels = _profile_field(profile, "law_levels[]").casefold()

        for term in expected_terms["branches"]:
            assert term in fixture_branches, f"{document_class}: fixture branch {term}"
            assert term in profile_branches, f"{document_class}: profile branch {term}"
        for term in expected_terms["levels"]:
            assert term in fixture_levels, f"{document_class}: fixture level {term}"
            assert term in profile_levels, f"{document_class}: profile level {term}"
