#!/usr/bin/env python3
"""Attach an effective registry to a schema-2.1 report draft without model rewriting."""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

from validate_registry import validate_registry


def attach_registry(report_data: Any, registry: Any) -> dict[str, Any]:
    if not isinstance(report_data, dict):
        raise ValueError("report draft must be a JSON object")
    problems = validate_registry(registry)
    if problems:
        raise ValueError("effective registry is invalid: " + "; ".join(problems))
    result = copy.deepcopy(report_data)
    result["legal_references"] = copy.deepcopy(registry["references"])
    return result


def _read_json(path: Path, label: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read {label} {path}: {error}") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Attach effective legal references to report data")
    parser.add_argument("registry", help="legal_references.effective.json")
    parser.add_argument("draft", help="report-data.draft.json")
    parser.add_argument("output", help="final report-data.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    registry_path = Path(args.registry)
    draft_path = Path(args.draft)
    output_path = Path(args.output)
    try:
        result = attach_registry(
            _read_json(draft_path, "report draft"),
            _read_json(registry_path, "effective registry"),
        )
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (ValueError, OSError, UnicodeError) as error:
        print(f"Registry attach FAILED: {error}", file=sys.stderr)
        return 1
    print(f"Registry attach OK: {len(result['legal_references'])} references")
    print(f"Wrote: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
