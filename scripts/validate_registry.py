#!/usr/bin/env python3
"""Validate the machine-readable legal-reference registry."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


REGISTRY_SCHEMA = "registry/1"
ALLOWED_VERIFICATION_STATUSES = {"verified", "partial", "error", "unverified"}
TWO_SOURCE_STATUSES = {"verified"}
REQUIRED_REFERENCE_FIELDS = {
    "id",
    "canonical_key",
    "type",
    "title",
    "checked_claim",
    "verification_status",
    "sources",
    "edition",
    "edition_relevant_date",
    "aka_keys",
    "discrepancies",
    "verified_in_phase",
    "availability_notes",
}
REFERENCE_ID_RE = re.compile(r"ref-\d{3,}")
CANONICAL_EDITION_COMPONENT_RE = re.compile(
    r"(?:^|\|)(?:edition|edition_date|edition_status|aka|aka_keys?):",
    re.IGNORECASE,
)


def _is_non_empty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def second_level_domain(url: str) -> str:
    """Return the last two DNS labels used for independent-source quorum."""
    try:
        hostname = (urlsplit(url).hostname or "").rstrip(".").casefold()
    except ValueError:
        return ""
    labels = [label for label in hostname.split(".") if label]
    if len(labels) < 2:
        return hostname
    return ".".join(labels[-2:])


def validate_registry(registry: Any) -> list[str]:
    """Return all registry-contract violations in deterministic order."""
    problems: list[str] = []
    if not isinstance(registry, dict):
        return ["registry must be a JSON object"]
    if registry.get("schema") != REGISTRY_SCHEMA:
        problems.append(
            f"schema must be {REGISTRY_SCHEMA!r}, got {registry.get('schema')!r}"
        )
    if not _is_non_empty_string(registry.get("generated_at")):
        problems.append("generated_at must be a non-empty string")

    references = registry.get("references")
    if not isinstance(references, list):
        problems.append("references must be a JSON array")
        return problems

    seen_ids: dict[str, int] = {}
    seen_keys: dict[str, int] = {}
    for index, reference in enumerate(references):
        location = f"references[{index}]"
        if not isinstance(reference, dict):
            problems.append(f"{location} must be a JSON object")
            continue

        missing = sorted(REQUIRED_REFERENCE_FIELDS - set(reference))
        if missing:
            problems.append(f"{location} missing fields: {', '.join(missing)}")

        reference_id = reference.get("id")
        if not _is_non_empty_string(reference_id):
            problems.append(f"{location}.id must be a non-empty string")
        else:
            if reference_id in seen_ids:
                problems.append(
                    f"duplicate id {reference_id!r} at {location}; "
                    f"first seen at references[{seen_ids[reference_id]}]"
                )
            else:
                seen_ids[reference_id] = index
            if REFERENCE_ID_RE.fullmatch(reference_id) is None:
                problems.append(f"{location}.id must match ref-NNN: {reference_id!r}")

        canonical_key = reference.get("canonical_key")
        if not _is_non_empty_string(canonical_key):
            problems.append(f"{location}.canonical_key must be a non-empty string")
        else:
            if canonical_key in seen_keys:
                problems.append(
                    f"duplicate canonical_key {canonical_key!r} at {location}; "
                    f"first seen at references[{seen_keys[canonical_key]}]"
                )
            else:
                seen_keys[canonical_key] = index
            if CANONICAL_EDITION_COMPONENT_RE.search(canonical_key):
                problems.append(
                    f"{location}.canonical_key must not embed edition or aka_keys: "
                    f"{canonical_key!r}"
                )

        if not _is_non_empty_string(reference.get("type")):
            problems.append(f"{location}.type must be a non-empty string")
        if not _is_non_empty_string(reference.get("title")):
            problems.append(f"{location}.title must be a non-empty string")
        checked_claim = reference.get("checked_claim")
        if not _is_non_empty_string(checked_claim) or len(checked_claim.strip()) < 50:
            length = len(checked_claim.strip()) if isinstance(checked_claim, str) else 0
            problems.append(
                f"{location}.checked_claim must contain at least 50 characters; got {length}"
            )

        status = reference.get("verification_status")
        if status not in ALLOWED_VERIFICATION_STATUSES:
            problems.append(
                f"{location}.verification_status {status!r} is not one of "
                f"{', '.join(sorted(ALLOWED_VERIFICATION_STATUSES))}"
            )

        edition = reference.get("edition")
        if not isinstance(edition, dict) or set(edition) != {"date", "status"}:
            problems.append(f"{location}.edition must contain exactly date and status")
        else:
            if not _is_non_empty_string(edition.get("date")):
                problems.append(f"{location}.edition.date must be a non-empty string")
            if not _is_non_empty_string(edition.get("status")):
                problems.append(f"{location}.edition.status must be a non-empty string")
        relevant_date = reference.get("edition_relevant_date")
        if relevant_date is not None and not _is_non_empty_string(relevant_date):
            problems.append(
                f"{location}.edition_relevant_date must be a non-empty string or null"
            )
        aka_keys = reference.get("aka_keys")
        if not isinstance(aka_keys, list):
            problems.append(f"{location}.aka_keys must be a JSON array")
        else:
            seen_aka: set[str] = set()
            for aka_index, aka_key in enumerate(aka_keys):
                if not _is_non_empty_string(aka_key):
                    problems.append(
                        f"{location}.aka_keys[{aka_index}] must be a non-empty string"
                    )
                elif aka_key == canonical_key:
                    problems.append(
                        f"{location}.aka_keys[{aka_index}] duplicates canonical_key"
                    )
                elif aka_key in seen_aka:
                    problems.append(f"{location}.aka_keys[{aka_index}] is duplicated")
                else:
                    seen_aka.add(aka_key)

        for field in ("discrepancies", "verified_in_phase", "availability_notes"):
            value = reference.get(field)
            if not isinstance(value, list):
                problems.append(f"{location}.{field} must be a JSON array")
        availability_notes = reference.get("availability_notes")
        if isinstance(availability_notes, list):
            for note_index, note in enumerate(availability_notes):
                if not _is_non_empty_string(note):
                    problems.append(
                        f"{location}.availability_notes[{note_index}] must be a non-empty string"
                    )

        sources = reference.get("sources")
        if not isinstance(sources, list):
            problems.append(f"{location}.sources must be a JSON array")
            continue

        source_domains: set[str] = set()
        for source_index, source in enumerate(sources):
            source_location = f"{location}.sources[{source_index}]"
            if not isinstance(source, dict):
                problems.append(f"{source_location} must be a JSON object")
                continue
            for field in ("url", "quote", "source_type"):
                if not _is_non_empty_string(source.get(field)):
                    problems.append(f"{source_location}.{field} must be a non-empty string")
            url = source.get("url")
            if _is_non_empty_string(url):
                domain = second_level_domain(url)
                if domain:
                    source_domains.add(domain)

        if status in TWO_SOURCE_STATUSES and len(source_domains) < 2:
            shown_domains = ", ".join(sorted(source_domains)) or "none"
            problems.append(
                f"{location} with status {status!r} requires at least two sources "
                f"from different second-level domains; got {shown_domains}"
            )

    return problems


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate legal_references registry/1 JSON")
    parser.add_argument(
        "registry",
        nargs="?",
        default="legal_references.json",
        help="registry path (default: legal_references.json)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.registry)
    try:
        registry = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        print(f"Registry validation FAILED: cannot read {path}: {error}", file=sys.stderr)
        return 2

    problems = validate_registry(registry)
    if problems:
        print(f"Registry validation FAILED ({len(problems)} problem(s)):", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1

    print(f"Registry validation OK: {len(registry['references'])} references")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
