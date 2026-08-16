#!/usr/bin/env python3
"""Apply a Phase 9.5 patch to the Phase 5 legal-reference registry."""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any


REGISTRY_SCHEMA = "registry/1"
PATCH_SCHEMA = "registry-patch/1"
SET_FIELDS = {"verification_status", "verified_in_phase", "availability_notes"}
APPEND_FIELDS = {"sources", "discrepancies"}


class RegistryPatchError(ValueError):
    """Raised when a registry patch violates the phase-ownership contract."""


def _require_object(value: Any, location: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RegistryPatchError(f"{location} must be a JSON object")
    return value


def apply_registry_patch(
    registry: dict[str, Any], patch_document: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Return a deep-copied registry with all patches applied in order."""
    registry = copy.deepcopy(_require_object(registry, "registry"))
    if registry.get("schema") != REGISTRY_SCHEMA:
        raise RegistryPatchError(
            f"registry.schema must be {REGISTRY_SCHEMA!r}, got {registry.get('schema')!r}"
        )

    references = registry.get("references")
    if not isinstance(references, list):
        raise RegistryPatchError("registry.references must be a JSON array")

    reference_by_id: dict[str, dict[str, Any]] = {}
    for index, reference in enumerate(references):
        reference = _require_object(reference, f"registry.references[{index}]")
        reference_id = reference.get("id")
        if not isinstance(reference_id, str) or not reference_id:
            raise RegistryPatchError(
                f"registry.references[{index}].id must be a non-empty string"
            )
        if reference_id in reference_by_id:
            raise RegistryPatchError(f"duplicate registry reference id: {reference_id}")
        reference_by_id[reference_id] = reference

    if patch_document is None:
        return registry

    patch_document = _require_object(patch_document, "patch document")
    if patch_document.get("schema") != PATCH_SCHEMA:
        raise RegistryPatchError(
            f"patch.schema must be {PATCH_SCHEMA!r}, got {patch_document.get('schema')!r}"
        )
    patches = patch_document.get("patches")
    if not isinstance(patches, list):
        raise RegistryPatchError("patch.patches must be a JSON array")

    for index, raw_patch in enumerate(patches):
        patch = _require_object(raw_patch, f"patch.patches[{index}]")
        reference_id = patch.get("id")
        if not isinstance(reference_id, str) or not reference_id:
            raise RegistryPatchError(f"patch.patches[{index}].id must be a non-empty string")
        if reference_id not in reference_by_id:
            raise RegistryPatchError(
                f"patch.patches[{index}] references unknown registry id {reference_id!r}"
            )

        set_values = patch.get("set", {})
        append_values = patch.get("append", {})
        if not isinstance(set_values, dict):
            raise RegistryPatchError(f"patch.patches[{index}].set must be a JSON object")
        if not isinstance(append_values, dict):
            raise RegistryPatchError(f"patch.patches[{index}].append must be a JSON object")

        unsupported_set = sorted(set(set_values) - SET_FIELDS)
        unsupported_append = sorted(set(append_values) - APPEND_FIELDS)
        if unsupported_set:
            raise RegistryPatchError(
                f"patch.patches[{index}].set contains phase-owned fields: "
                + ", ".join(unsupported_set)
            )
        if unsupported_append:
            raise RegistryPatchError(
                f"patch.patches[{index}].append contains unsupported fields: "
                + ", ".join(unsupported_append)
            )

        reference = reference_by_id[reference_id]
        for field, value in set_values.items():
            reference[field] = copy.deepcopy(value)
        for field, value in append_values.items():
            if not isinstance(value, list):
                raise RegistryPatchError(
                    f"patch.patches[{index}].append.{field} must be a JSON array"
                )
            current = reference.get(field)
            if not isinstance(current, list):
                raise RegistryPatchError(
                    f"registry reference {reference_id!r} field {field!r} must be a JSON array"
                )
            current.extend(copy.deepcopy(value))

    return registry


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RegistryPatchError(f"cannot read {label} {path}: {error}") from error
    return _require_object(value, label)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Apply registry-patch.json and write legal_references.effective.json"
    )
    parser.add_argument(
        "registry",
        nargs="?",
        default="legal_references.json",
        help="Phase 5 registry (default: legal_references.json)",
    )
    parser.add_argument(
        "patch",
        nargs="?",
        help="optional Phase 9.5 patch; auto-detected next to the registry when omitted",
    )
    parser.add_argument(
        "--output",
        "-o",
        help="output path (default: legal_references.effective.json next to the registry)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    registry_path = Path(args.registry)
    output_path = (
        Path(args.output)
        if args.output
        else registry_path.with_name("legal_references.effective.json")
    )
    patch_path = Path(args.patch) if args.patch else registry_path.with_name("registry-patch.json")
    patch_was_explicit = args.patch is not None

    try:
        registry = _read_json(registry_path, "registry")
        if patch_path.exists():
            patch_document = _read_json(patch_path, "patch")
        elif patch_was_explicit:
            raise RegistryPatchError(f"cannot read patch {patch_path}: file does not exist")
        else:
            patch_document = None
        effective = apply_registry_patch(registry, patch_document)
        output_path.write_text(
            json.dumps(effective, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (RegistryPatchError, OSError, UnicodeError) as error:
        print(f"Registry build FAILED: {error}", file=sys.stderr)
        return 1

    patch_label = str(patch_path) if patch_document is not None else "none"
    print(f"Registry build OK: {len(effective['references'])} references; patch={patch_label}")
    print(f"Wrote: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
