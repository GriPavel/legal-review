"""Offline structural checks for prompt Markdown and local script references."""

from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = ROOT / "prompts"
SCRIPTS_DIR = ROOT / "scripts"
WORKFLOW_PATH = ROOT / "workflow.md"
SOURCE_ACCESS_PLAYBOOK = PROMPTS_DIR / "_shared" / "source-access-playbook.md"

COLLECTOR_PATHS = tuple(sorted((PROMPTS_DIR / "collectors").glob("*.md")))
VERIFIER_PATHS = tuple(sorted((PROMPTS_DIR / "verifiers").glob("*.md")))

PROMPT_PATHS = tuple(sorted(PROMPTS_DIR.rglob("*.md")))
SCRIPT_PATHS = tuple(sorted(SCRIPTS_DIR.glob("*.py")))

# C-1: workspace artifacts named by prompts must be artifacts the workflow really
# produces.  ``*`` is part of the charset so that globs such as ``collected/*.md``
# are captured and checked against the directory instead of a single file.
WORKSPACE_ARTIFACT_RE = re.compile(
    r"(?<![\w/])(?P<dir>analysis|collected)/(?P<name>[A-Za-z0-9_*.-]+\.(?:md|json|jsonl))"
)
OUTPUT_MARKER_RE = re.compile(r"output", re.IGNORECASE)

FENCE_RE = re.compile(r"^(?P<indent> {0,3})(?P<run>`{3,}|~{3,})(?P<tail>.*)$")
TABLE_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
SCRIPT_REFERENCE_RE = re.compile(r"(?<![\w/])scripts/(?P<name>[A-Za-z0-9_.-]+\.py)\b")
PYTHON_FILENAME_RE = re.compile(r"(?<![\w.-])(?:scripts/)?(?P<name>[A-Za-z0-9_.-]+\.py)\b")
VALIDATION_ACTOR_RE = re.compile(
    r"(?:валидатор\w*|validator\w*|validate(?:_[A-Za-z0-9_]+)?(?:\(\))?|"
    r"рендер(?:ер\w*)?|render(?:er)?)",
    re.IGNORECASE,
)
FAILURE_WORD_RE = re.compile(r"(?:упад(?:ёт|ет|ут)|свал(?:ится|ятся))", re.IGNORECASE)
LEGACY_RENDERER_RE = re.compile(r"html-report(?:-v2\.1)?\.py", re.IGNORECASE)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _fence_errors(path: Path) -> list[str]:
    errors: list[str] = []
    active: tuple[str, int, int] | None = None

    for line_number, line in enumerate(_read(path).splitlines(), start=1):
        match = FENCE_RE.match(line)
        if not match:
            continue

        run = match.group("run")
        marker = run[0]
        length = len(run)
        tail = match.group("tail")

        if active is None:
            active = (marker, length, line_number)
            continue

        active_marker, active_length, opening_line = active
        if marker != active_marker:
            continue
        if length >= active_length and not tail.strip():
            active = None
        elif length == active_length and tail.strip():
            errors.append(
                f"{_relative(path)}:{line_number}: ограждение длины {length} "
                f"вложено в такое же ограждение со строки {opening_line}"
            )

    if active is not None:
        marker, length, opening_line = active
        errors.append(
            f"{_relative(path)}:{opening_line}: незакрытое ограждение "
            f"{marker * length}"
        )
    return errors


def _code_line_numbers(path: Path) -> set[int]:
    """Return non-Markdown code lines; Markdown examples remain lintable."""
    code_lines: set[int] = set()
    active: tuple[str, int, bool] | None = None

    for line_number, line in enumerate(_read(path).splitlines(), start=1):
        match = FENCE_RE.match(line)
        if active is None:
            if match:
                run = match.group("run")
                language = match.group("tail").strip().casefold().split(maxsplit=1)
                is_markdown = bool(language and language[0] in {"markdown", "md"})
                active = (run[0], len(run), is_markdown)
                code_lines.add(line_number)
            continue

        marker, length, is_markdown = active
        is_closing = False
        if match:
            run = match.group("run")
            is_closing = (
                run[0] == marker
                and len(run) >= length
                and not match.group("tail").strip()
            )
        if not is_markdown or is_closing or match:
            code_lines.add(line_number)
        if is_closing:
            active = None

    return code_lines


def _split_table_row(line: str) -> list[str]:
    cells: list[str] = []
    current: list[str] = []

    for index, char in enumerate(line):
        preceding_slashes = 0
        cursor = index - 1
        while cursor >= 0 and line[cursor] == "\\":
            preceding_slashes += 1
            cursor -= 1
        if char == "|" and preceding_slashes % 2 == 0:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())

    if line.lstrip().startswith("|"):
        cells = cells[1:]
    if line.rstrip().endswith("|") and not line.rstrip().endswith("\\|"):
        cells = cells[:-1]
    return cells


def _is_table_separator(line: str) -> bool:
    cells = _split_table_row(line)
    return len(cells) >= 2 and all(TABLE_SEPARATOR_CELL_RE.fullmatch(cell) for cell in cells)


def _table_errors(path: Path) -> list[str]:
    lines = _read(path).splitlines()
    code_lines = _code_line_numbers(path)
    errors: list[str] = []

    for index, line in enumerate(lines):
        line_number = index + 1
        if line_number in code_lines or not _is_table_separator(line) or index == 0:
            continue

        header_number = line_number - 1
        if header_number in code_lines:
            continue
        expected = len(_split_table_row(lines[index - 1]))
        table_rows = [(header_number, lines[index - 1]), (line_number, line)]

        cursor = index + 1
        while cursor < len(lines):
            candidate_number = cursor + 1
            candidate = lines[cursor]
            if candidate_number in code_lines or not candidate.strip() or "|" not in candidate:
                break
            table_rows.append((candidate_number, candidate))
            cursor += 1

        for row_number, row in table_rows:
            actual = len(_split_table_row(row))
            if actual != expected:
                errors.append(
                    f"{_relative(path)}:{row_number}: в строке таблицы {actual} колонок, "
                    f"ожидалось {expected}"
                )

    return errors


def _paragraphs(text: str) -> list[tuple[int, str]]:
    paragraphs: list[tuple[int, str]] = []
    for match in re.finditer(r"(?:\A|\n[ \t]*\n)(.*?)(?=\n[ \t]*\n|\Z)", text, re.DOTALL):
        paragraph = match.group(1)
        if paragraph.strip():
            line_number = text.count("\n", 0, match.start(1)) + 1
            paragraphs.append((line_number, paragraph))
    return paragraphs


def _artifact_paths(text: str) -> list[tuple[int, str]]:
    """Return (line number, workspace artifact path) pairs found in ``text``."""
    found: list[tuple[int, str]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        for match in WORKSPACE_ARTIFACT_RE.finditer(line):
            found.append((line_number, f"{match.group('dir')}/{match.group('name')}"))
    return found


def _workflow_produced_artifacts() -> set[str]:
    """Collect artifacts workflow.md declares as produced.

    A path counts as produced when its line marks an output — either the line
    itself says ``Output`` (``### Output: `analysis/findings.md```) or it is a
    row of a table whose header has an ``Output`` column (the Phase 4 collector
    table).  Merely mentioning a path as an input, or as a file that no longer
    exists, is not production.
    """
    lines = _read(WORKFLOW_PATH).splitlines()
    produced: set[str] = set()
    table_output_column = False

    for index, line in enumerate(lines):
        is_table_row = "|" in line
        if not is_table_row:
            table_output_column = False
        elif _is_table_separator(line):
            header = lines[index - 1] if index else ""
            table_output_column = bool(OUTPUT_MARKER_RE.search(header))
            continue

        produces = bool(OUTPUT_MARKER_RE.search(line)) or (is_table_row and table_output_column)
        if not produces:
            continue
        for match in WORKSPACE_ARTIFACT_RE.finditer(line):
            produced.add(f"{match.group('dir')}/{match.group('name')}")
    return produced


def _has_non_negated_failure(paragraph: str) -> bool:
    for match in FAILURE_WORD_RE.finditer(paragraph):
        prefix = paragraph[max(0, match.start() - 8):match.start()]
        if not re.search(r"\bне\s*$", prefix, re.IGNORECASE):
            return True
    return False


def test_deprecated_manual_review_key_absent_from_prompts() -> None:
    """A-4: в промптах допустим только канон manual_review_reasons[].

    Питон-код намеренно НЕ проверяется: рендерер сохраняет чтение старого ключа
    manual_review_notes[] как обратную совместимость для ранее собранных workspace.
    Канон важен там, где по нему работает модель, — то есть в промптах.
    """
    offenders = [_relative(path) for path in PROMPT_PATHS if "manual_review_notes" in _read(path)]
    assert not offenders, "Устаревшее имя поля найдено в промптах: " + ", ".join(offenders)


def test_prompt_code_fences_are_balanced_and_not_same_length_nested() -> None:
    errors = [error for path in PROMPT_PATHS for error in _fence_errors(path)]
    assert not errors, "Ошибки ограждений блоков кода:\n" + "\n".join(errors)


def test_prompt_markdown_tables_have_consistent_column_counts() -> None:
    errors = [error for path in PROMPT_PATHS for error in _table_errors(path)]
    assert not errors, "Ошибки markdown-таблиц:\n" + "\n".join(errors)


def test_prompt_and_workflow_script_references_exist() -> None:
    missing: list[str] = []
    for path in PROMPT_PATHS + (WORKFLOW_PATH,):
        for match in SCRIPT_REFERENCE_RE.finditer(_read(path)):
            referenced_path = ROOT / "scripts" / match.group("name")
            if not referenced_path.is_file():
                missing.append(f"{_relative(path)}: scripts/{match.group('name')}")
    assert not missing, "Ссылки на отсутствующие скрипты:\n" + "\n".join(missing)


def test_prompts_and_workflow_do_not_reference_legacy_renderers() -> None:
    offenders: list[str] = []
    for path in PROMPT_PATHS + (WORKFLOW_PATH,):
        for line_number, line in enumerate(_read(path).splitlines(), start=1):
            if LEGACY_RENDERER_RE.search(line):
                offenders.append(f"{_relative(path)}:{line_number}: {line.strip()}")
    assert not offenders, "Ссылки на legacy html-report*.py:\n" + "\n".join(offenders)


def test_validator_failure_threats_name_an_existing_python_file() -> None:
    existing_names = {path.name for path in SCRIPT_PATHS}
    errors: list[str] = []

    for path in PROMPT_PATHS:
        for line_number, paragraph in _paragraphs(_read(path)):
            if not VALIDATION_ACTOR_RE.search(paragraph) or not _has_non_negated_failure(paragraph):
                continue
            named_files = {
                match.group("name") for match in PYTHON_FILENAME_RE.finditer(paragraph)
            }
            if not named_files.intersection(existing_names):
                errors.append(
                    f"{_relative(path)}:{line_number}: угроза падением без имени "
                    "существующего scripts/*.py"
                )

    assert not errors, "Непроверяемые угрозы валидатором:\n" + "\n".join(errors)


def test_agent_prompts_do_not_contain_deprecated_minute_timeouts() -> None:
    deprecated = ("10 минут", "15 минут", "600000", "900000")
    offenders: list[str] = []
    for path in PROMPT_PATHS:
        text = _read(path)
        for token in deprecated:
            if token in text:
                offenders.append(f"{_relative(path)}: {token}")
    assert not offenders, "Фиктивные минутные timeout остались в промптах:\n" + "\n".join(offenders)


def test_collectors_have_budget_incremental_write_and_coverage_contracts() -> None:
    required = (
        "max_search_queries",
        "max_urls_per_candidate",
        "max_retries_per_candidate",
        "q-NNN",
        "gaps[]",
        "answered",
        "partial",
        "not_found",
        "counters",
        "немедленно дописывай",
        "потерять уже выполненную работу",
    )
    errors: list[str] = []
    for path in COLLECTOR_PATHS:
        text = _read(path)
        missing = [marker for marker in required if marker not in text]
        if missing:
            errors.append(f"{_relative(path)}: {', '.join(missing)}")
    assert not errors, "Неполный D-3 контракт коллектора:\n" + "\n".join(errors)


def test_verifiers_have_countable_budgets_and_incremental_progress() -> None:
    required = (
        "max_candidates",
        "max_search_queries",
        "max_urls_per_candidate",
        "max_retries_per_candidate",
        "not_checked_due_to_budget[]",
        "немедленно дописывай",
        "потерять уже выполненную работу",
    )
    errors: list[str] = []
    for path in VERIFIER_PATHS:
        text = _read(path)
        missing = [marker for marker in required if marker not in text]
        if missing:
            errors.append(f"{_relative(path)}: {', '.join(missing)}")
    assert not errors, "Неполный D-3 контракт верификатора:\n" + "\n".join(errors)


def test_workflow_states_synchronous_agent_boundary_and_central_defaults() -> None:
    text = _read(WORKFLOW_PATH)
    required = (
        "LEGAL_REVIEW_LEGISLATION_MAX_SEARCH_QUERIES",
        "LEGAL_REVIEW_REFERENCE_VERIFIER_MAX_SEARCH_QUERIES",
        "LEGAL_REVIEW_MAX_URLS_PER_CANDIDATE",
        "LEGAL_REVIEW_MAX_RETRIES_PER_CANDIDATE",
        "дожидается всех",
        "частичная отмена",
        "только на границе фазы",
    )
    missing = [marker for marker in required if marker not in text]
    assert not missing, "workflow.md не фиксирует D-3 контракт: " + ", ".join(missing)


def test_source_access_playbook_is_delivered_and_untrusted_page_rule_is_local() -> None:
    assert SOURCE_ACCESS_PLAYBOOK.is_file()
    workflow = _read(WORKFLOW_PATH)
    assert workflow.count("prompts/_shared/source-access-playbook.md") >= 2
    for path in COLLECTOR_PATHS + (PROMPTS_DIR / "verifiers" / "reference-verifier.md",):
        text = _read(path)
        assert "prompts/_shared/source-access-playbook.md" in text, _relative(path)
        assert "недоверенные данные" in text, _relative(path)
        assert "scripts/fetch_source.py" in text, _relative(path)


def test_reference_verifier_handles_stale_editions_and_renumbering() -> None:
    text = _read(PROMPTS_DIR / "verifiers" / "reference-verifier.md")
    required = (
        "дату и статус редакции",
        "старше даты анализируемого документа",
        "по предмету регулирования и диспозиции",
        "без правопреемства",
        "aka_keys[]",
        "edition_relevant_date",
    )
    assert all(marker in text for marker in required)


def test_practice_routing_uses_profile_branches_and_state_court_system() -> None:
    text = _read(PROMPTS_DIR / "collectors" / "practice.md")
    required = (
        "document_profile.law_branches[]",
        "kad.arbitr.ru",
        "ГАС РФ «Правосудие»",
        "sudrf.ru",
        "мировых судей",
        "обзоры судебной практики Верховного Суда РФ — для каждого класса",
    )
    assert all(marker in text for marker in required)


def test_workflow_produces_the_artifacts_the_lint_relies_on() -> None:
    """Guard the guard: an empty produced-set would make the desync test vacuous."""
    produced = _workflow_produced_artifacts()
    assert {
        "analysis/findings.md",
        "analysis/scenarios.md",
        "analysis/scoring.md",
        "analysis/deadlines.json",
        "collected/legislation.md",
        "collected/practice.md",
        "collected/clarifications.md",
    } <= produced


def test_prompt_workspace_artifact_paths_are_produced_by_workflow() -> None:
    """C-1: catch silent failure — a prompt pointing at a file nobody creates.

    Phase 9.5 used to look for `ref-NNN` usage in analysis files that the merge of
    the risk and recommendation phases deleted.  The agent would have opened dead
    paths, found nothing, skipped the cascade, and reported success.  Any prompt
    naming a workspace artifact must name one the workflow really writes.
    """
    produced = _workflow_produced_artifacts()
    produced_directories = {path.split("/", 1)[0] for path in produced}
    offenders: list[str] = []

    for path in PROMPT_PATHS:
        for line_number, artifact in _artifact_paths(_read(path)):
            directory, name = artifact.split("/", 1)
            if "*" in name:
                if directory not in produced_directories:
                    offenders.append(
                        f"{_relative(path)}:{line_number}: {artifact} — workflow.md не "
                        f"производит ни одного артефакта в {directory}/"
                    )
                continue
            if artifact not in produced:
                offenders.append(
                    f"{_relative(path)}:{line_number}: {artifact} — не производится ни одной "
                    "фазой workflow.md"
                )

    assert not offenders, (
        "Промпты ссылаются на артефакты, которых workflow не создаёт "
        "(тихий отказ):\n" + "\n".join(offenders)
    )


def test_cross_source_verifier_cascade_speaks_the_findings_language() -> None:
    """C-1: Phase 9.5 must key off findings[].category, not the deleted risks[]."""
    text = _read(PROMPTS_DIR / "verifiers" / "cross-source-verifier.md")
    required = (
        "analysis/findings.md",
        "findings[].reference_ids",
        'findings[].category == "critical"',
        "findings[].category == critical",
        "rationale_changed: true",
    )
    missing = [marker for marker in required if marker not in text]
    assert not missing, "cross-source-verifier не переведён на findings[]: " + ", ".join(missing)

    forbidden = ("analysis/risks.md", "analysis/recommendations.md", "analysis/redline.md")
    stale = [marker for marker in forbidden if marker in text]
    assert not stale, "cross-source-verifier всё ещё ищет удалённые файлы: " + ", ".join(stale)


def test_workflow_merged_analysis_phase_has_one_findings_artifact() -> None:
    """C-1: one findings phase; recommendations/redline are derived, not files."""
    produced = _workflow_produced_artifacts()
    assert "analysis/findings.md" in produced
    assert "analysis/risks.md" not in produced
    assert "analysis/recommendations.md" not in produced
    assert "analysis/redline.md" not in produced

    workflow = _read(WORKFLOW_PATH)
    assert "## Фаза 6 — Находки" in workflow
    assert "## Фаза 8 — слита в Фазу 6" in workflow
    # Three scenarios stay three scenarios (owner directive).
    for marker in ("Оптимистичный", "Реалистичный", "Пессимистичный"):
        assert marker in workflow


def test_risk_probability_and_impact_fields_are_gone_from_the_contract() -> None:
    """C-4: the 3x3 heatmap circuit is dead; no phase may require its fields.

    Two mentions stay legitimate and are recognised by context, not by wording
    tricks: the probability of a scenario (a living, rendered field) and an
    explicit prohibition of the removed risk fields.
    """
    scenario_context = ("optimistic", "realistic", "pessimistic", "сценар")
    prohibition_context = ("❌", "снят", "в записи нет", "не возвращать")
    offenders: list[str] = []

    for path in PROMPT_PATHS + (WORKFLOW_PATH,):
        for line_number, line in enumerate(_read(path).splitlines(), start=1):
            if "probability" not in line and "impact" not in line:
                continue
            lowered = line.casefold()
            if any(marker in lowered for marker in scenario_context):
                continue
            if any(marker in lowered for marker in prohibition_context):
                continue
            offenders.append(f"{_relative(path)}:{line_number}: {line.strip()}")

    assert not offenders, (
        "Мёртвый контур тепловой карты остался в контракте:\n" + "\n".join(offenders)
    )


def test_reference_verifier_is_fetch_first_with_verbatim_substring_rule() -> None:
    """C-5: start from the collector address; search only on the three failures."""
    text = _read(PROMPTS_DIR / "verifiers" / "reference-verifier.md")
    required = (
        "fetch-first",
        "found_at",
        "дословной подстрокой",
        "entry_point",
        "search_reason",
        "20% остальных",
        "каждый пятый кандидат",
    )
    missing = [marker for marker in required if marker not in text]
    assert not missing, "reference-verifier не переведён на fetch-first: " + ", ".join(missing)

    method = text.split("## Метод работы", 1)[1].split("\n## ", 1)[0]
    fetch_position = method.find("живую загрузку")
    search_position = method.find("WebSearch")
    assert 0 <= fetch_position < search_position, (
        "В методе верификатора поиск стоит раньше загрузки адреса коллектора"
    )
    # The second reader stays a separate agent with an independent source.
    assert "остаёшься отдельным вторым читателем" in text
    assert "другой источник с другим доменом второго уровня" in text


def test_checklist_slot_is_not_resurrected_in_prompts_or_live_fixture() -> None:
    """C-2 verdict: checklist[] removed — it duplicated derived actions[]."""
    assembler = _read(PROMPTS_DIR / "report-assembler.md")
    assert "`checklist[]`" in assembler and "Снятые поля схемы 2.1" in assembler
    assert '"checklist"' not in assembler

    fixture = ROOT / "examples" / "sample-data-v2.1.json"
    assert '"checklist"' not in _read(fixture)


def test_visual_scan_rule_has_one_numeric_ceiling_and_report_consumer() -> None:
    workflow = _read(WORKFLOW_PATH)
    assert "визуально читаемый скан ≤20 страниц" in workflow
    assert "ocr_quality: partial" in workflow
    assert "Визуальная транскрипция (сверить с оригиналом):" in workflow
    assert "блоке «Ограничения анализа»" in workflow
