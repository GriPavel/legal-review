#!/usr/bin/env python3
"""Render a deterministic human-readable echo of a registry/1 JSON document."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from validate_registry import validate_registry


STATUS_LABELS = {
    "verified": "✅ VERIFIED",
    "partial": "⚠️ PARTIAL",
    "error": "❌ ERROR",
    "unverified": "❓ UNVERIFIED",
}


def render_registry_markdown(registry: dict[str, Any]) -> str:
    problems = validate_registry(registry)
    if problems:
        raise ValueError("registry is invalid: " + "; ".join(problems))
    lines = [
        "# Верификация норм",
        "",
        f"Сформировано: {registry['generated_at']}",
        "",
    ]
    for reference in registry["references"]:
        lines.extend([
            f"## {reference['id']} — {reference['title']}",
            "",
            STATUS_LABELS[reference["verification_status"]],
            "",
            f"**Что проверялось:** {reference['checked_claim']}",
            "",
            (
                "**Редакция:** "
                f"{reference['edition']['date']} · {reference['edition']['status']} · "
                f"применимая дата: {reference.get('edition_relevant_date') or 'не установлена'}"
            ),
            (
                "**Прежние ключи:** "
                + (", ".join(reference.get("aka_keys") or []) or "нет")
            ),
            "",
        ])
        for index, source in enumerate(reference["sources"], start=1):
            lines.extend([
                f"### Источник {index}",
                "",
                f"- URL: {source['url']}",
                f"- Тип: {source['source_type']}",
                f"- Дата доступа: {source.get('accessed_at') or 'не указана'}",
                f"- Редакция: {source.get('edition_note') or 'не указана'}",
                f"- Цитата: {source['quote']}",
                "",
            ])
        if reference["discrepancies"]:
            lines.append("**Расхождения:**")
            lines.extend(f"- {item}" for item in reference["discrepancies"])
            lines.append("")
        if reference["availability_notes"]:
            lines.append("**Недоступность источников:**")
            lines.extend(f"- {item}" for item in reference["availability_notes"])
            lines.append("")
        lines.append(f"Проверено в фазах: {', '.join(reference['verified_in_phase'])}")
        lines.extend(["", "---", ""])
    return "\n".join(lines).rstrip() + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render verification.md from a registry JSON")
    parser.add_argument("registry", help="legal_references.json or effective registry")
    parser.add_argument("output", nargs="?", default="verification.md")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    source = Path(args.registry)
    output = Path(args.output)
    try:
        registry = json.loads(source.read_text(encoding="utf-8"))
        rendered = render_registry_markdown(registry)
        output.write_text(rendered, encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError, KeyError) as error:
        print(f"Registry markdown render FAILED: {error}", file=sys.stderr)
        return 1
    print(f"Wrote: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
