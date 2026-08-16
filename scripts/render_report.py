#!/usr/bin/env python3
"""Render a v2.1 Legal Review report into one self-contained MedScore HTML file."""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterable

sys.path.insert(0, str(Path(__file__).parent))

from derive_views import (
    derive_views,
    parse_iso_date,
    top_critical_actions,
    validate_findings_schema,
)
from html_safety import css_int_0_100, css_pct, escape_text, is_safe_url
from validate_report_data import (
    ReportDataValidationError,
    validate_derived_report_data,
)
from validate_presentation import (
    GENERATED_CSS_END,
    GENERATED_CSS_START,
    validate_medscore_document,
)


SKILL_VERSION = "3.0.0"
SCHEMA_VERSION = "2.1"
SHELL_NAME = "medscore-document-shell.html"
PLACEHOLDER_RE = re.compile(r"\{\{[^{}]+\}\}")
SHELL_MARKERS = {
    "LANG",
    "PAGE_TITLE",
    "PAGE_DESCRIPTION",
    "EYEBROW",
    "DOCUMENT_TITLE",
    "LEAD",
    "META_CHIPS",
    "CONTENT",
    "FOOTNOTE",
}

GRADE_VALUES = {"A": 95, "B": 80, "C": 60, "D": 35, "F": 15}
VERDICT_MAP = {
    "A": (
        "МОЖНО ПОДПИСЫВАТЬ",
        "Документ выглядит безопасным; перед подписанием проверьте реквизиты.",
    ),
    "B": (
        "МОЖНО РАССМАТРИВАТЬ К ПОДПИСАНИЮ",
        "Документ в целом приемлем, но требует финальной проверки реквизитов и приложений.",
    ),
    "C": (
        "ПОДПИСЫВАТЬ ТОЛЬКО ПОСЛЕ ПРАВОК",
        "Есть существенные риски; до подписания внесите указанные изменения.",
    ),
    "D": (
        "НЕ ПОДПИСЫВАТЬ В ТЕКУЩЕМ ВИДЕ",
        "Выявлены серьёзные проблемы; нужна переработка документа или отказ от сделки.",
    ),
    "F": (
        "НЕ ПОДПИСЫВАТЬ В ТЕКУЩЕМ ВИДЕ",
        "Выявлены критические нарушения с высоким риском неблагоприятных последствий.",
    ),
}
GRADE_LEGEND = {
    "A": "документ составлен хорошо, выявленные риски незначительны",
    "B": "есть замечания, но они не меняют существо документа",
    "C": "есть существенные риски: документ работает против пользователя без правок",
    "D": "серьёзные проблемы: в текущем виде подписывать или полагаться на документ нельзя",
    "F": "критические нарушения: документ может быть оспорен или повлечь ответственность",
}
GRADE_METHOD_NOTE = (
    "Оценка выводится из самой тяжёлой категории находок, а не из их количества: одна "
    "критическая находка удерживает оценку на уровне C или ниже, даже если остальных замечаний "
    "нет. Если критичная норма не подтверждена вторым независимым источником, оценка "
    "принудительно опускается до D, а отчёт помечается как требующий ручной проверки. "
    "Оценка описывает документ, а не полноту проверки: полнота показана отдельной шкалой ниже."
)
PRIORITY_ICONS = {"critical": "🔴", "important": "🟡", "optional": "🔵"}
# E-12: одна сортировка — по срочности.  Оценки трудозатрат в часах и минутах
# сняты: они не влияли ни на порядок действий, ни на решение, а конкурировали
# с единственной осмысленной осью «что горит».
PRIORITY_LABELS = {
    "critical": "Срочность: критично",
    "important": "Срочность: важно",
    "optional": "Срочность: можно позже",
}
# Не вторая ось сортировки, а ответ на вопрос контракта «что можно самому,
# а что требует переговоров или отказа».
EFFORT_KIND_LABELS = {"self": "делаете сами", "negotiate": "переговоры", "refuse": "отказ"}
# E-2: три градации уверенности по каждому выводу вместо одного бейджа на отчёт.
CONFIDENCE_LABELS = {
    "high": ("ms-badge--ok", "Уверенность высокая"),
    "medium": ("ms-badge--warn", "Уверенность средняя"),
    "low": ("ms-badge--bad", "Уверенность низкая"),
}
CONFIDENCE_UNSPECIFIED = ("ms-badge--neutral", "Уверенность не указана")
CONFIDENCE_HINTS = {
    "high": "вывод опирается на сверенный текст нормы и на прямую цитату документа",
    "medium": "вывод опирается на общее правило; применимость к вашим фактам не проверялась",
    "low": "вывод предположителен: не хватило нормы, документа или фактов",
    "": "уверенность в этом выводе не заявлена — считайте её непроверенной",
}
# E-1: бейдж верификации подтверждает ТЕКСТ нормы, а не её применимость к делу.
VERIFICATION_SCOPE_NOTE = (
    "Текст нормы сверен по двум независимым источникам; применимость к делу не верифицирована. "
    "Сверка отвечает на вопрос «норма звучит именно так и действует в этой редакции», "
    "а не на вопрос «именно эту норму нужно применять к вашим фактам»."
)
# E-10: всё, что признаёт слабость анализа, помечается как внутреннее.  Отчёт
# может попасть к процессуальному оппоненту, а признание слабости — признание
# против собственного интереса.
INTERNAL_BLOCK_NOTICE = (
    "Внутренний блок: не передавать третьим лицам — процессуальному оппоненту, "
    "проверяющему органу и суду. Это рабочая карта пробелов для вас и вашего юриста."
)
# E-5: штамп актуальности.  Верная цитата на неверную дату — ошибка, которая
# не выглядит ошибкой.
REPORT_SHELF_LIFE_DAYS = 30
REFERENCE_TYPE_LABELS = {
    "law": "Закон",
    "code_article": "Статья кодекса",
    "regulation": "Подзаконный акт",
    "constitution": "Конституционная норма",
    "court_decision": "Судебная практика",
    "clarification": "Разъяснение ведомства",
}
# E-1: формулировки статусов говорят о сверке ТЕКСТА, а не о проверке того,
# что норма применима к делу пользователя.
STATUS_LABELS = {
    "verified": ("ms-badge--ok", "Текст сверен по двум источникам"),
    "partial": ("ms-badge--warn", "Текст сверен частично"),
    "unverified": ("ms-badge--bad", "Текст не сверен"),
    "error": ("ms-badge--bad", "Ошибка сверки текста"),
}


class PresentationContractError(ValueError):
    """Raised when the assembled HTML violates the presentation contract."""


def _section(section_id: str, title: str, body: str) -> str:
    if not body.strip():
        return ""
    return (
        f'<section class="ms-section ms-rise" id="{section_id}">\n'
        f'  <h2>{escape_text(title)}</h2>\n{body}\n</section>'
    )


def _internal_notice() -> str:
    """E-10 marker for every block that admits a weakness of the analysis."""
    return (
        '<div class="ms-note ms-note--info"><div class="ms-note-h">🔒 Внутренний блок</div>'
        f'<p>{escape_text(INTERNAL_BLOCK_NOTICE)}</p></div>'
    )


def _confidence_badge(value: Any) -> str:
    key = str(value or "").casefold()
    css_class, label = CONFIDENCE_LABELS.get(key, CONFIDENCE_UNSPECIFIED)
    return f'<span class="ms-badge {css_class}">{escape_text(label)}</span>'


def _confidence_text(value: Any, reason: Any = "") -> str:
    """Пояснение к бейджу уверенности; сам уровень уже назван бейджем."""
    key = str(value or "").casefold()
    text = CONFIDENCE_HINTS.get(key if key in CONFIDENCE_LABELS else "", CONFIDENCE_HINTS[""])
    if reason:
        text += f". {reason}"
    return text


def _table(headers: Iterable[str], rows: Iterable[Iterable[str]]) -> str:
    head = "".join(f"<th>{escape_text(value)}</th>" for value in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return (
        '<div class="ms-table-wrap"><table class="ms-table">'
        f"<thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"
    )


def _plain_value(value: Any) -> str:
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "" if value is None else str(value)


def _safe_source_links(sources: list[dict[str, Any]]) -> str:
    links: list[str] = []
    for index, source in enumerate(sources, start=1):
        url = source.get("url")
        if not is_safe_url(url):
            continue
        label = source.get("source_type") or f"источник {index}"
        links.append(
            f'<a href="{escape_text(str(url).strip())}" target="_blank" '
            f'rel="noopener noreferrer">{escape_text(label)}</a>'
        )
    return " · ".join(links) or "—"


def _edition_text(reference: dict[str, Any]) -> str:
    edition = reference.get("edition")
    if isinstance(edition, dict):
        values = [edition.get("date"), edition.get("rdk"), edition.get("status")]
        rendered = " · ".join(str(value) for value in values if value not in (None, ""))
        if rendered:
            relevant = reference.get("edition_relevant_date")
            if relevant:
                rendered += f" · применимая дата: {relevant}"
            return rendered
    elif edition:
        return str(edition)
    notes = [
        source.get("edition_note")
        for source in reference.get("sources", [])
        if source.get("edition_note")
    ]
    return " · ".join(dict.fromkeys(str(note) for note in notes)) or "Не указана"


def _reference_title(reference: dict[str, Any]) -> str:
    title = escape_text(reference.get("title") or "Без названия")
    aka_keys = reference.get("aka_keys") or []
    if not isinstance(aka_keys, list) or not aka_keys:
        return title
    aliases = "; ".join(str(item) for item in aka_keys if item)
    if not aliases:
        return title
    return f"{title}<p><small>Ранее: {escape_text(aliases)}</small></p>"


def _availability_text(reference: dict[str, Any]) -> str:
    notes = reference.get("availability_notes") or []
    if not isinstance(notes, list) or not notes:
        return "Без замечаний"
    return "; ".join(str(note) for note in notes)


def _status_badge(status: Any) -> str:
    key = str(status or "unknown").casefold()
    css_class, label = STATUS_LABELS.get(key, ("ms-badge--neutral", "Статус не указан"))
    if key not in STATUS_LABELS and status:
        label = str(status)
    return f'<span class="ms-badge {css_class}">{escape_text(label)}</span>'


def _manual_review_reasons(data: dict[str, Any]) -> list[dict[str, Any]]:
    # Обратная совместимость: старые workspace несут manual_review_notes[].
    reasons = data.get("manual_review_reasons") or data.get("manual_review_notes") or []
    normalized: list[dict[str, Any]] = []
    for reason in reasons:
        if isinstance(reason, str):
            normalized.append({
                "code": "",
                "source_phase": "",
                "user_message": reason,
                "reference_ids": [],
            })
        elif isinstance(reason, dict):
            reference_ids = reason.get("reference_ids") or reason.get("affected_refs") or []
            if isinstance(reference_ids, str):
                reference_ids = [reference_ids]
            normalized.append({
                "code": reason.get("code") or reason.get("id") or "",
                "source_phase": reason.get("source_phase") or reason.get("phase") or "",
                "user_message": (
                    reason.get("user_message")
                    or reason.get("text")
                    or reason.get("reason")
                    or "Причина не указана"
                ),
                "reference_ids": reference_ids,
            })
    if not normalized:
        normalized.append({
            "code": "",
            "source_phase": "",
            "user_message": "Причина не указана; требуется ручная проверка.",
            "reference_ids": [],
        })
    return normalized


def render_decision_section(data: dict[str, Any], css_rules: list[str]) -> str:
    grade = str(data.get("scoring", {}).get("grade", "C")).upper()
    if grade not in GRADE_VALUES:
        grade = "C"
    verdict, default_summary = VERDICT_MAP[grade]
    actions = data.get("actions", [])
    risks = data.get("risks", [])

    if data.get("manual_review_required"):
        items = []
        for reason in _manual_review_reasons(data):
            message = reason.get("user_message") or "Причина не указана"
            code = reason.get("code")
            prefix = f"{escape_text(code)}: " if code else ""
            reference_ids = reason.get("reference_ids") or []
            suffix = (
                f" Связанные нормы: {escape_text(', '.join(map(str, reference_ids)))}."
                if reference_ids else ""
            )
            items.append(f"<li>{prefix}{escape_text(message)}{suffix}</li>")
        summary = (
            '<div class="ms-summary decision-manual-review">'
            '<div class="ms-summary-h">НЕ ПОДПИСЫВАТЬ ДО ПРОВЕРКИ ЖИВЫМ ЮРИСТОМ</div>'
            '<div class="ms-note ms-note--bad"><div class="ms-note-h">⚠ Анализ неполный</div>'
            '<p>Автоматический анализ не позволяет дать обычный вердикт.</p>'
            f'<ul>{"".join(items)}</ul></div></div>'
        )
    else:
        one_liner = data.get("verdict_one_liner") or default_summary
        worst_case = data.get("worst_case_summary") or "Худшее развитие не описано."
        summary = (
            '<div class="ms-summary decision-normal">'
            f'<div class="ms-summary-h">{escape_text(verdict)}</div>'
            f'<p>{escape_text(one_liner)}</p>'
            f'<p><strong>Худший сценарий:</strong> {escape_text(worst_case)}</p>'
            '</div>'
        )

    top, remaining = top_critical_actions(actions, limit=3)
    if not top:
        top = actions[:3]
        remaining = max(0, len(actions) - len(top))
    steps = []
    for number, action in enumerate(top, start=1):
        steps.append(
            '<div class="ms-step">'
            f'<div class="ms-step-n">{number}</div>'
            f'<div class="ms-step-k">{escape_text(action.get("title", "Действие"))}</div>'
            f'<div class="ms-step-s">{escape_text(action.get("clause_ref") or "Документ в целом")}</div>'
            '</div>'
        )
    if remaining:
        steps.append(
            '<div class="ms-step"><div class="ms-step-n">+</div>'
            f'<div class="ms-step-k">Ещё {remaining}</div><div class="ms-step-s">см. карточки ниже</div></div>'
        )
    top_actions = f'<div class="ms-steps">{"".join(steps)}</div>' if steps else ""

    # E-12: витринный ряд счётчиков снят.  Те же три числа стоят в полосах
    # распределения ниже вместе с долей — вторая копия ничего не добавляла,
    # а создавала вид «панели метрик».
    counts = {
        category: sum(1 for risk in risks if risk.get("category") == category)
        for category in ("critical", "substantial", "minor")
    }

    total = sum(counts.values())
    bar_specs = [
        ("critical", "Критические", "bad"),
        ("substantial", "Существенные", "warn"),
        ("minor", "Незначительные", ""),
    ]
    bars: list[str] = []
    for category, label, modifier in bar_specs:
        percentage = round((counts[category] / total) * 100) if total else 0
        bar_id = f"risk-bar-{category}"
        css_rules.append(f"#{bar_id}{{--w:{css_pct(percentage)}}}")
        css_class = f"ms-bar-f {modifier}".strip()
        bars.append(
            '<div><div class="ms-bar-k">'
            f'<span>{label}</span><b>{counts[category]} · {css_pct(percentage)}</b></div>'
            f'<div class="ms-bar-t"><div class="{css_class}" id="{bar_id}"></div></div></div>'
        )
    distribution = f'<div class="ms-bars">{"".join(bars)}</div>'
    return _section("decision", "Решение", summary + top_actions + distribution)


def render_actions_section(actions: list[dict[str, Any]]) -> str:
    if not actions:
        return ""
    cards: list[str] = []
    for action in actions:
        priority = action.get("priority") if action.get("priority") in PRIORITY_ICONS else "optional"
        title = action.get("title") or "Действие без названия"
        rationale = action.get("rationale") or "Обоснование не указано."
        consequences = action.get("consequences") or "Последствия не указаны."
        compare = ""
        current = action.get("current_text")
        proposed = action.get("proposed_text")
        if current and proposed:
            compare = (
                '<div class="ms-compare">'
                '<div class="ms-comp ms-comp--was"><div class="ms-comp-h">Было</div>'
                f'<p>{escape_text(current)}</p></div>'
                '<div class="ms-comp ms-comp--now"><div class="ms-comp-h">Предлагается</div>'
                '<div class="ms-code"><div class="ms-code-h"><span>Текст замены</span>'
                '<button class="ms-copy" type="button">Копировать</button></div>'
                f'<pre><code>{escape_text(proposed)}</code></pre></div></div></div>'
            )
        cards.append(
            '<article class="ms-card">'
            f'<div class="ms-card-ic">{PRIORITY_ICONS[priority]}</div>'
            f'<h3>{escape_text(title)}</h3>'
            f'<div class="ms-card-m">{escape_text(action.get("clause_ref") or "Документ в целом")}</div>'
            f'<p>{_confidence_badge(action.get("confidence"))} '
            f'{escape_text(_confidence_text(action.get("confidence"), action.get("confidence_reason")))}</p>'
            f'<p>{escape_text(action.get("risk_summary") or "Риск сформулирован в обосновании.")}</p>'
            f'<p><strong>Обоснование:</strong> {escape_text(rationale)}</p>'
            f'<p><strong>Последствия:</strong> {escape_text(consequences)}</p>'
            f'{compare}'
            f'<div class="ms-card-f">{escape_text(PRIORITY_LABELS[priority])} · '
            f'{escape_text(EFFORT_KIND_LABELS.get(action.get("effort_kind"), "формат не указан"))}</div>'
            '</article>'
        )
    return _section("actions", "Что делать", f'<div class="ms-cards">{"".join(cards)}</div>')


def render_risks_section(risks: list[dict[str, Any]]) -> str:
    """Every finding with its own confidence (E-2).

    Non-actionable findings had no rendering surface at all before: they were
    counted in the distribution bars and disappeared.  Универсальный контракт
    ответа (workflow.md, пункт 2) требует показать, что грозит, а E-2 требует
    уверенность по каждому выводу — счётчик ни того, ни другого не даёт.
    """
    if not risks:
        return ""
    category_badges = {
        "critical": ("ms-badge--bad", "Критический"),
        "substantial": ("ms-badge--warn", "Существенный"),
        "minor": ("ms-badge--neutral", "Незначительный"),
    }
    rows = []
    for risk in risks:
        css_class, label = category_badges.get(
            risk.get("category"), ("ms-badge--neutral", "Категория не указана")
        )
        rows.append((
            f'<span class="ms-badge {css_class}">{escape_text(label)}</span>',
            escape_text(risk.get("title") or "Без названия"),
            escape_text(risk.get("clause_ref") or "Документ в целом"),
            escape_text(risk.get("consequences") or risk.get("description") or "Последствия не указаны"),
            _confidence_badge(risk.get("confidence"))
            + f'<p><small>{escape_text(_confidence_text(risk.get("confidence"), risk.get("confidence_reason")))}</small></p>',
        ))
    return _section(
        "risks",
        "Что грозит",
        _table(("Категория", "Находка", "Место в документе", "Последствия", "Уверенность вывода"), rows),
    )


def render_next_steps_section(next_steps: list[dict[str, Any]]) -> str:
    """E-8: один и тот же блок для всех классов, содержание — из профиля класса.

    Формат и место блока в отчёте одинаковы всегда; различаются только сами
    предлагаемые действия, которые сборщик берёт из
    ``document_profile.action_specifics`` (``references/document-profiles.md``).
    """
    if not next_steps:
        return ""
    owner_labels = {
        "self": "делаете сами",
        "lawyer": "нужен юрист",
        "counterparty": "через вторую сторону",
        "authority": "через орган или суд",
    }
    steps = []
    for number, step in enumerate(next_steps, start=1):
        owner = owner_labels.get(step.get("owner"))
        detail = step.get("detail") or ""
        suffix = f" ({owner})" if owner else ""
        steps.append(
            '<div class="ms-step">'
            f'<div class="ms-step-n">{number}</div>'
            f'<div class="ms-step-k">{escape_text(step.get("title") or "Шаг без названия")}</div>'
            f'<div class="ms-step-s">{escape_text(detail)}{escape_text(suffix)}</div>'
            '</div>'
        )
    return _section("next-steps", "Что делать дальше", f'<div class="ms-steps">{"".join(steps)}</div>')


def _days_left_text(days_left: Any) -> str:
    if not isinstance(days_left, int) or isinstance(days_left, bool):
        return "остаток не вычислен"
    if days_left > 0:
        return f"осталось {days_left} дн."
    if days_left == 0:
        return "истекает в дату генерации отчёта"
    return f"истёк {abs(days_left)} дн. назад"


def _deadline_timeline(deadlines: list[dict[str, Any]]) -> str:
    """E-6: календарь сроков на готовом компоненте хронологии оболочки.

    Дата и остаток дней приходят из ``derive_deadlines`` — в JSON они не хранятся.
    """
    if not deadlines:
        return (
            '<ol class="ms-timeline"><li>'
            '<div class="ms-tl-t">срок не выявлен</div>'
            '<div class="ms-tl-k">Автоматический анализ не выявил ни одного срока</div>'
            '<div class="ms-tl-s">Это не гарантия того, что сроков нет: процессуальные и '
            'договорные сроки могли не попасть в проверенную правовую базу. '
            'Проверьте их отдельно.</div>'
            '</li></ol>'
        )
    ordered = sorted(
        deadlines,
        key=lambda item: (
            item.get("deadline_date") is None,
            str(item.get("deadline_date") or ""),
            str(item.get("id") or ""),
        ),
    )
    items = []
    for deadline in ordered:
        deadline_date = deadline.get("deadline_date")
        if deadline_date:
            stamp = f"{deadline_date} · {_days_left_text(deadline.get('days_left'))}"
        else:
            stamp = "дата не вычислена"
        items.append(
            '<li>'
            f'<div class="ms-tl-t">{escape_text(stamp)}</div>'
            f'<div class="ms-tl-k">{escape_text(deadline.get("title") or deadline.get("kind") or "Срок")}</div>'
            f'<div class="ms-tl-s">{escape_text(deadline.get("effect_of_expiry") or "Эффект истечения не указан")} '
            f'· уверенность в расчёте: {escape_text(deadline.get("confidence") or "не указана")}</div>'
            '</li>'
        )
    return f'<ol class="ms-timeline">{"".join(items)}</ol>'


def render_deadlines_section(deadlines: list[dict[str, Any]]) -> str:
    timeline = _deadline_timeline(deadlines)
    if not deadlines:
        return _section("deadlines", "Сроки", timeline)
    rows = []
    for deadline in deadlines:
        computed_from = deadline.get("computed_from") or {}
        start_date = computed_from.get("date") or "неизвестна"
        start = (
            f"{computed_from.get('event') or 'событие не указано'}: {start_date}; "
            f"источник — {computed_from.get('source') or 'не указан'}"
        )
        counting = deadline.get("counting") or {}
        rules = ", ".join(map(str, counting.get("rules") or [])) or "без дополнительных правил"
        rule = f"{deadline.get('duration')} {counting.get('unit') or 'unit не указан'}; {rules}"
        deadline_date = deadline.get("deadline_date")
        if deadline_date:
            calculated = f"{deadline_date}; {_days_left_text(deadline.get('days_left'))}"
        else:
            calculation_status = deadline.get("calculation_status")
            if calculation_status == "unsupported_counting_rule":
                unsupported = ", ".join(map(str, deadline.get("unsupported_counting_rules") or []))
                calculated = (
                    "Не вычислен: правило исчисления требует ручного расчёта"
                    + (f" ({unsupported})" if unsupported else "")
                )
            else:
                calculated = "Не вычислен: отсутствует подтверждённая точка отсчёта"
        confidence = f"Уверенность в расчёте: {deadline.get('confidence') or 'не указана'}"
        basis = ", ".join(map(str, deadline.get("basis_reference_ids") or [])) or "—"
        rows.append((
            escape_text(deadline.get("title") or deadline.get("kind") or "Срок"),
            escape_text(start),
            escape_text(rule),
            escape_text(calculated),
            escape_text(deadline.get("effect_of_expiry") or "Эффект не указан"),
            escape_text(confidence),
            escape_text(basis),
        ))
    return _section(
        "deadlines",
        "Сроки",
        timeline
        + _table(
            ("Срок", "Точка отсчёта", "Исчисление", "Дата", "Эффект истечения", "Расчёт", "Основание"),
            rows,
        ),
    )


def render_user_context_section(user_context: dict[str, Any]) -> str:
    if not user_context:
        return ""
    side = user_context.get("user_side") or user_context.get("side") or "Не указана"
    context = user_context.get("user_context") or user_context.get("context") or "Не указан"
    concerns = user_context.get("user_concerns") or user_context.get("concerns") or "Не указаны"
    body = (
        '<div class="ms-cards"><article class="ms-card"><div class="ms-card-ic">👤</div>'
        '<h3>Позиция пользователя</h3>'
        f'<p><strong>Сторона:</strong> {escape_text(side)}</p>'
        f'<p><strong>Контекст:</strong> {escape_text(context)}</p>'
        f'<p><strong>Особые опасения:</strong> {escape_text(concerns)}</p></article></div>'
    )
    return _section("user-context", "Контекст проверки", body)


def _edition_dates(references: list[dict[str, Any]]) -> tuple[list[str], int]:
    dates: list[str] = []
    unknown = 0
    for reference in references:
        edition = reference.get("edition")
        value = edition.get("date") if isinstance(edition, dict) else None
        relevant = reference.get("edition_relevant_date")
        if value:
            dates.append(str(value))
        elif relevant:
            dates.append(str(relevant))
        else:
            unknown += 1
    return sorted(dict.fromkeys(dates)), unknown


def render_actuality_section(data: dict[str, Any]) -> str:
    """E-5: дата проверки, редакции норм и срок годности отчёта.

    Верная цитата на неверную дату — ошибка, которая не выглядит ошибкой,
    поэтому штамп стоит рядом с решением, а не в подвале.
    """
    checked_on = parse_iso_date(data.get("generated_at"))
    references = data.get("legal_references") or []
    dates, unknown = _edition_dates(references if isinstance(references, list) else [])
    if dates:
        editions = f"редакции на {dates[0]}" if len(dates) == 1 else f"редакции с {dates[0]} по {dates[-1]}"
        editions += f"; норм в реестре: {len(references)}"
    else:
        editions = f"даты редакций не зафиксированы; норм в реестре: {len(references)}"
    if unknown:
        editions += f"; без указанной редакции: {unknown}"

    if checked_on:
        checked_text = checked_on.isoformat()
        shelf_life = checked_on + timedelta(days=REPORT_SHELF_LIFE_DAYS)
        validity = (
            f"{shelf_life.isoformat()} — через {REPORT_SHELF_LIFE_DAYS} дн. после проверки "
            "выводы нужно перепроверять: нормы, практика и разъяснения меняются"
        )
        nearest = sorted(
            value for value in (
                parse_iso_date(deadline.get("deadline_date"))
                for deadline in data.get("deadline_views") or []
            ) if value is not None and value >= checked_on
        )
        if nearest and nearest[0] < shelf_life:
            validity += (
                f"; ближайший срок истекает {nearest[0].isoformat()} — "
                "после этой даты выводы о сроках устаревают раньше самого отчёта"
            )
    else:
        checked_text = "не указана"
        validity = "не вычислен: в данных отчёта нет даты проверки"

    body = _table(
        ("Что", "Значение"),
        [
            (escape_text("Дата проверки источников"), escape_text(checked_text)),
            (escape_text("Редакции норм"), escape_text(editions)),
            (escape_text("Срок годности отчёта"), escape_text(validity)),
        ],
    )
    return _section("actuality", "Актуальность отчёта", body)


def _limitation_warnings(data: dict[str, Any]) -> list[str]:
    """E-3(в): оживляет validation.warnings[], extraction_warnings[] и ocr_quality."""
    validation = data.get("validation") or {}
    document = data.get("document") or {}
    extraction = (document.get("extraction") or {}) if isinstance(document, dict) else {}
    warnings: list[str] = []
    for source in (
        validation.get("warnings") if isinstance(validation, dict) else [],
        extraction.get("extraction_warnings") if isinstance(extraction, dict) else [],
    ):
        if isinstance(source, list):
            warnings.extend(str(item) for item in source if item)
    ocr_quality = None
    if isinstance(validation, dict):
        ocr_quality = validation.get("ocr_quality")
    if ocr_quality is None and isinstance(extraction, dict):
        ocr_quality = extraction.get("ocr_quality")
    if ocr_quality == "partial":
        warnings.insert(
            0,
            "OCR quality: partial — документ прочитан визуально без полноценного текстового слоя; "
            "помеченные транскрипции необходимо сверить с оригиналом.",
        )
    elif ocr_quality == "failed":
        warnings.insert(0, "OCR quality: failed — текст документа не удалось надёжно распознать.")
    elif ocr_quality == "ok":
        warnings.insert(0, "OCR quality: ok — использован пригодный текстовый слой документа.")
    return list(dict.fromkeys(warnings))


def _availability_records(references: list[dict[str, Any]]) -> list[tuple[str, str]]:
    """E-3(б): журнал недоступности источников из availability_notes[] реестра."""
    records: list[tuple[str, str]] = []
    for reference in references:
        if not isinstance(reference, dict):
            continue
        notes = reference.get("availability_notes") or []
        if not isinstance(notes, list):
            continue
        for note in notes:
            if note:
                records.append((str(reference.get("title") or reference.get("id") or "Норма"), str(note)))
    return records


def compute_completeness(data: dict[str, Any]) -> dict[str, Any]:
    """E-3: полнота проверки из трёх источников — покрытие, доступность, ограничения."""
    completeness = data.get("analysis_completeness") or {}
    coverage = completeness.get("query_coverage") if isinstance(completeness, dict) else None
    references = data.get("legal_references") or []
    if not isinstance(references, list):
        references = []
    planned = answered = partial = not_found = 0
    score: int | None = None
    if isinstance(coverage, dict):
        planned = int(coverage.get("planned") or 0)
        answered = int(coverage.get("answered") or 0)
        partial = int(coverage.get("partial") or 0)
        not_found = int(coverage.get("not_found") or 0)
        if planned > 0:
            score = css_int_0_100(round((answered + 0.5 * partial) / planned * 100))
    status_counts = {
        status: sum(
            1 for reference in references
            if isinstance(reference, dict) and reference.get("verification_status") == status
        )
        for status in ("verified", "partial", "unverified", "error")
    }
    return {
        "score": score,
        "planned": planned,
        "answered": answered,
        "partial": partial,
        "not_found": not_found,
        "availability": _availability_records(references),
        "limitations": _limitation_warnings(data),
        "unverified_topics": len(data.get("unverified_topics") or []),
        "missing_documents": len(data.get("missing_documents") or []),
        "status_counts": status_counts,
    }


def render_completeness_section(data: dict[str, Any], css_rules: list[str]) -> str:
    """E-3/E-4: вторая шкала рядом с оценкой — полнота самой проверки."""
    facts = compute_completeness(data)
    score = facts["score"]
    css_rules.append(f"#completeness-bar{{--w:{css_pct(score if score is not None else 0)}}}")
    if score is None:
        headline = (
            "Полнота поиска не измерена: сбор источников не вернул покрытие поисковых запросов. "
            "Считайте, что проверено меньше, чем кажется."
        )
        value = "нет данных"
    else:
        headline = (
            f"Закрыто {facts['answered']} из {facts['planned']} запланированных поисковых запросов "
            f"(частично: {facts['partial']}, без ответа: {facts['not_found']}). "
            "Оценка A–F говорит о документе, эта шкала — о том, сколько мы успели проверить."
        )
        value = f"{score}%"
    bar = (
        '<div class="ms-bars"><div><div class="ms-bar-k">'
        f'<span>Полнота проверки</span><b>{escape_text(value)}</b></div>'
        '<div class="ms-bar-t"><div class="ms-bar-f warn" id="completeness-bar"></div></div></div></div>'
    )
    items = [
        f'<li class="mid">Нормы: сверено полностью — {facts["status_counts"]["verified"]}, '
        f'частично — {facts["status_counts"]["partial"]}, '
        f'не сверено — {facts["status_counts"]["unverified"] + facts["status_counts"]["error"]}.</li>',
        f'<li class="mid">Темы, которые не удалось подтвердить: {facts["unverified_topics"]}.</li>',
        f'<li class="mid">Ограничения анализа: {len(facts["limitations"])}.</li>',
        f'<li class="mid">Документов не хватило для полного ответа: {facts["missing_documents"]}.</li>',
    ]
    for title, note in facts["availability"]:
        items.append(
            f'<li class="no">Доступ к источнику ограничен — {escape_text(title)}: {escape_text(note)}</li>'
        )
    if not facts["availability"]:
        items.append('<li class="ok">Журнал недоступности источников пуст: все источники открылись.</li>')
    body = (
        _internal_notice()
        + f'<p>{escape_text(headline)}</p>'
        + bar
        + f'<ul class="ms-check">{"".join(items)}</ul>'
    )
    return _section("completeness", "Полнота проверки", body)


def render_lawyer_handoff_section(data: dict[str, Any]) -> str:
    """E-7: конкретные вопросы, которые машина не закрыла, а не «обратитесь к юристу»."""
    questions: list[tuple[str, str]] = []
    for finding in data.get("findings") or []:
        if not isinstance(finding, dict):
            continue
        title = str(finding.get("title") or "").strip()
        if not title:
            continue
        clause = str(finding.get("clause_ref") or "документ в целом")
        if finding.get("action_type") == "verify":
            questions.append((
                f"Что нужно установить: {title} ({clause})",
                str(finding.get("rationale") or finding.get("risk_summary") or "Основание не указано"),
            ))
        if finding.get("reference_search_failed"):
            questions.append((
                f"Какая норма закрывает вывод: {title} ({clause})",
                "Норма требуется для вывода, но добыть и сверить её не удалось.",
            ))
        if str(finding.get("confidence") or "").casefold() == "low":
            questions.append((
                f"Подтвердить вывод с низкой уверенностью: {title} ({clause})",
                str(finding.get("confidence_reason") or finding.get("rationale") or "Уверенность низкая."),
            ))
    for topic in data.get("unverified_topics") or []:
        if isinstance(topic, dict):
            questions.append((
                f"Подтвердить норму или тему: {topic.get('norm_title') or 'без названия'}",
                str(topic.get("what_is_unconfirmed") or "Осталось неподтверждённым"),
            ))
    for reason in _manual_review_reasons(data) if data.get("manual_review_required") else []:
        questions.append((
            f"Ручная проверка: {reason.get('user_message') or 'причина не указана'}",
            "Причина зафиксирована автоматической проверкой отчёта.",
        ))
    seen: set[str] = set()
    items = []
    for question, context in questions:
        if question in seen:
            continue
        seen.add(question)
        items.append(
            f'<li class="mid"><strong>{escape_text(question)}</strong><br>{escape_text(context)}</li>'
        )
    if not items:
        return ""
    body = (
        _internal_notice()
        + '<p>Эти вопросы автоматический анализ закрыть не смог. Их имеет смысл задать юристу '
        'дословно — так консультация начинается не с нуля.</p>'
        f'<ul class="ms-check">{"".join(items)}</ul>'
    )
    return _section("lawyer-handoff", "Вопросы юристу", body)


def render_missing_documents_section(data: dict[str, Any]) -> str:
    """E-9: preflight — каких документов не хватило для полноценного ответа."""
    documents = data.get("missing_documents") or []
    rows = []
    for document in documents:
        if not isinstance(document, dict):
            continue
        rows.append((
            escape_text(document.get("title") or "Документ без названия"),
            escape_text(document.get("why_needed") or "Назначение не указано"),
            escape_text("да" if document.get("blocking") else "нет"),
        ))
    extraction = (data.get("document") or {}).get("extraction") or {}
    if not rows and isinstance(extraction, dict) and extraction.get("missing_attachments"):
        rows.append((
            escape_text("Приложения, названные в документе"),
            escape_text(
                "Документ ссылается на приложения, которых нет во входных файлах: "
                "объём обязательств и доказательства проверены не полностью"
            ),
            escape_text("да"),
        ))
    if not rows:
        return ""
    body = (
        _internal_notice()
        + '<p>Без этих документов часть выводов остаётся предположениями. Пришлите их — '
        'и отчёт можно пересобрать с более высокой уверенностью.</p>'
        + _table(("Чего не хватило", "Зачем нужен", "Блокирует вывод"), rows)
    )
    return _section("missing-documents", "Чего не хватило для полного ответа", body)


def render_analysis_limitations_section(data: dict[str, Any]) -> str:
    warnings = _limitation_warnings(data)
    if not warnings:
        return ""
    items = "".join(f'<li class="mid">{escape_text(item)}</li>' for item in warnings)
    return _section(
        "analysis-limitations",
        "Ограничения анализа",
        _internal_notice()
        + f'<div class="ms-note ms-note--warn"><ul class="ms-check">{items}</ul></div>',
    )


def render_structure_section(structure: dict[str, Any]) -> str:
    elements = structure.get("elements", []) if isinstance(structure, dict) else []
    if not elements:
        return ""
    rows = [
        (
            escape_text(element.get("name", "")),
            escape_text(element.get("section", "")),
            escape_text(element.get("content", "")),
        )
        for element in elements
        if isinstance(element, dict)
    ]
    return _section("structure", "Структура документа", _table(("Элемент", "Раздел", "Содержание"), rows))


def render_formal_errors_section(errors: list[dict[str, Any]]) -> str:
    if not errors:
        return ""
    severity_badges = {
        "critical": ("ms-badge--bad", "Критическая"),
        "substantial": ("ms-badge--warn", "Существенная"),
        "minor": ("ms-badge--neutral", "Незначительная"),
    }
    rows = []
    for error in errors:
        severity_class, severity_label = severity_badges.get(
            error.get("severity"), ("ms-badge--neutral", "Не указана")
        )
        type_label = "Правовая" if error.get("type") == "legal_error" else "Структурная"
        badge = f'<span class="ms-badge {severity_class}">{severity_label}</span>'
        rows.append((
            escape_text(type_label),
            escape_text(error.get("title", "")),
            escape_text(error.get("description", "")),
            badge,
        ))
    return _section(
        "formal-errors",
        "Формальные ошибки",
        _table(("Тип", "Ошибка", "Описание", "Серьёзность"), rows),
    )


def render_legal_references_section(references: list[dict[str, Any]]) -> str:
    if not references:
        return ""
    scope_note = (
        '<div class="ms-note ms-note--warn"><div class="ms-note-h">Что именно подтверждено</div>'
        f'<p>{escape_text(VERIFICATION_SCOPE_NOTE)}</p></div>'
    )
    rows = []
    quotes: list[str] = []
    for reference in references:
        ref_type = REFERENCE_TYPE_LABELS.get(reference.get("type"), reference.get("type") or "Не указан")
        status = _status_badge(reference.get("verification_status"))
        discrepancies = reference.get("discrepancies") or []
        if discrepancies:
            status += f'<p><small>{escape_text("; ".join(map(str, discrepancies)))}</small></p>'
        rows.append((
            _reference_title(reference),
            escape_text(ref_type),
            escape_text(reference.get("checked_claim") or "Не указано"),
            escape_text(_edition_text(reference)),
            status,
            _safe_source_links(reference.get("sources", [])),
            escape_text(_availability_text(reference)),
        ))
        for source in reference.get("sources", []):
            quote = source.get("quote")
            if not quote:
                continue
            source_label = source.get("source_type") or reference.get("title") or "Источник"
            edition = source.get("edition_note") or _edition_text(reference)
            quotes.append(
                '<figure class="ms-quote">'
                f'<div class="ms-quote-t">{escape_text(quote)}</div>'
                f'<figcaption class="ms-quote-b">{escape_text(source_label)} · {escape_text(edition)}</figcaption>'
                '</figure>'
            )
    table = _table(
        (
            "Норма", "Тип источника", "Что именно проверяли", "Редакция", "Статус",
            "Источники", "Доступность",
        ),
        rows,
    )
    return _section(
        "legal-references",
        "Реестр сверенных норм",
        scope_note + table + "".join(quotes),
    )


def render_unverified_topics_section(topics: list[dict[str, Any]]) -> str:
    if not topics:
        return ""
    cards: list[str] = []
    for topic in topics:
        attempts = []
        for attempt in topic.get("attempts", []):
            attempts.append(
                '<li class="mid">'
                f'<strong>Источник:</strong> {escape_text(attempt.get("source", ""))}<br>'
                f'<strong>Метод:</strong> {escape_text(attempt.get("method", ""))}<br>'
                f'<strong>Результат:</strong> {escape_text(attempt.get("result", ""))}'
                '</li>'
            )
        attempts_html = (
            '<div class="ms-card-f">Испробованные способы проверки</div>'
            f'<ul class="ms-check">{"".join(attempts)}</ul>'
            if attempts else ""
        )
        cards.append(
            '<article class="ms-card">'
            '<div class="ms-card-ic">❓</div>'
            f'<h3>{escape_text(topic.get("norm_title", ""))}</h3>'
            f'<div class="ms-card-m">{escape_text(topic.get("id", ""))}</div>'
            f'<p><strong>Что проверялось:</strong> {escape_text(topic.get("what_was_checked", ""))}</p>'
            '<p><strong>Что осталось неподтверждённым:</strong> '
            f'{escape_text(topic.get("what_is_unconfirmed", ""))}</p>'
            f'{attempts_html}'
            '</article>'
        )
    return _section(
        "unverified-topics",
        "Не удалось подтвердить",
        _internal_notice() + f'<div class="ms-cards">{"".join(cards)}</div>',
    )


def _render_reference_cards(
    references: list[dict[str, Any]],
    *,
    reference_type: str,
    section_id: str,
    title: str,
    icon: str,
) -> str:
    selected = [ref for ref in references if ref.get("type") == reference_type]
    if not selected:
        return ""
    cards = []
    for reference in selected:
        cards.append(
            '<article class="ms-card">'
            f'<div class="ms-card-ic">{icon}</div>'
            f'<h3>{escape_text(reference.get("title") or "Без названия")}</h3>'
            f'<div class="ms-card-m">{_status_badge(reference.get("verification_status"))}</div>'
            f'<p>{escape_text(reference.get("checked_claim") or "Проверяемый тезис не указан")}</p>'
            f'<div class="ms-card-f">{_safe_source_links(reference.get("sources", []))}</div>'
            '</article>'
        )
    scope_note = (
        '<div class="ms-note ms-note--warn"><div class="ms-note-h">Что именно подтверждено</div>'
        f'<p>{escape_text(VERIFICATION_SCOPE_NOTE)}</p></div>'
    )
    return _section(
        section_id,
        title,
        scope_note + f'<div class="ms-cards">{"".join(cards)}</div>',
    )


def render_practice_section(references: list[dict[str, Any]]) -> str:
    return _render_reference_cards(
        references,
        reference_type="court_decision",
        section_id="practice",
        title="Судебная практика",
        icon="⚖️",
    )


def render_clarifications_section(references: list[dict[str, Any]]) -> str:
    return _render_reference_cards(
        references,
        reference_type="clarification",
        section_id="clarifications",
        title="Разъяснения ведомств",
        icon="🏛️",
    )


def render_scenarios_section(scenarios: dict[str, Any]) -> str:
    if not scenarios:
        return ""
    labels = {
        "optimistic": ("🟢", "Оптимистичный"),
        "realistic": ("🟡", "Реалистичный"),
        "pessimistic": ("🔴", "Пессимистичный"),
    }
    cards = []
    for key, (icon, label) in labels.items():
        scenario = scenarios.get(key)
        if not isinstance(scenario, dict) or not scenario:
            continue
        summary = scenario.get("summary") or scenario.get("description") or "Описание не указано"
        probability = scenario.get("probability") or "не указана"
        cards.append(
            '<article class="ms-card">'
            f'<div class="ms-card-ic">{icon}</div><h3>{label}</h3>'
            f'<div class="ms-card-m">Вероятность: {escape_text(probability)}</div>'
            f'<p>{escape_text(summary)}</p></article>'
        )
    if not cards:
        return ""
    return _section("scenarios", "Сценарии развития", f'<div class="ms-cards">{"".join(cards)}</div>')


# C-2 verdict on checklist[]: the slot is removed, not re-owned.
#
# It rendered as a flat list of free-text lines, had no producing phase, and its
# only fixture content repeated, word for word, the actions already derived from
# findings[] (actionable=true) and shown in "Приоритетные действия" — the report's
# canonical answer to "что делать дальше".  Making it a projection of actions[]
# (the alternative the plan allowed) would print the same items twice in the same
# document, while giving them no clause_ref, no reference_ids and no link back to
# a finding, so the free-text legal-reference detector would not scan them either.
# A second, weaker copy of an existing section is worse than no section, hence the
# removal from the renderer, the assembler prompt and examples/sample-data-v2.1.json.
# Questions for a lawyer are a separate carrier and are not written here.
def render_cross_analysis_section(cross: dict[str, Any]) -> str:
    if not cross:
        return ""
    cards = []
    if cross.get("package_type") or cross.get("overall_grade"):
        cards.append(
            '<article class="ms-card"><div class="ms-card-ic">📦</div><h3>Пакет документов</h3>'
            f'<p>{escape_text(cross.get("package_type") or "Тип не указан")}</p>'
            f'<div class="ms-card-f">Общая оценка: {escape_text(cross.get("overall_grade") or "—")}</div></article>'
        )
    if cross.get("connections"):
        cards.append(
            '<article class="ms-card"><div class="ms-card-ic">🔗</div><h3>Связи документов</h3>'
            f'<p>{escape_text(_plain_value(cross.get("connections")))}</p></article>'
        )
    for conflict in cross.get("conflicts") or []:
        if isinstance(conflict, dict):
            title = conflict.get("title") or "Противоречие"
            detail = conflict.get("description") or " · ".join(
                str(conflict.get(key)) for key in ("doc1", "doc2") if conflict.get(key)
            )
        else:
            title, detail = "Противоречие", conflict
        cards.append(
            '<article class="ms-card"><div class="ms-card-ic">⚠️</div>'
            f'<h3>{escape_text(title)}</h3><p>{escape_text(detail or "Описание не указано")}</p></article>'
        )
    if not cards:
        return ""
    return _section("cross-analysis", "Перекрёстный анализ документов", f'<div class="ms-cards">{"".join(cards)}</div>')


def render_scoring_section(data: dict[str, Any], css_rules: list[str]) -> str:
    scoring = data.get("scoring", {})
    grade = str(scoring.get("grade", "C")).upper()
    if grade not in GRADE_VALUES:
        grade = "C"
    gauge_value = css_int_0_100(GRADE_VALUES[grade])
    css_rules.append(f"#score-gauge{{--v:{gauge_value}}}")
    rationale = scoring.get("rationale") or scoring.get("description") or VERDICT_MAP[grade][1]
    legend_items = "".join(
        f'<li class="{"no" if key == grade else "mid"}"><strong>{key}</strong> — {escape_text(text)}'
        + (" ← ваша оценка" if key == grade else "")
        + "</li>"
        for key, text in GRADE_LEGEND.items()
    )
    body = (
        '<div class="ms-score"><div class="ms-gauge" id="score-gauge">'
        '<div class="ms-gauge-in">'
        f'<div class="ms-gauge-v">{grade}</div><div class="ms-gauge-k">оценка</div>'
        '</div></div>'
        f'<div class="ms-score-txt"><p><strong>Оценка {grade}: {escape_text(GRADE_LEGEND[grade])}.</strong> '
        f'{escape_text(rationale)}</p></div></div>'
        f'<ul class="ms-check">{legend_items}</ul>'
        '<details class="ms-faq"><summary>Как считается оценка</summary>'
        f'<div class="ms-faq-b"><p>{escape_text(GRADE_METHOD_NOTE)}</p></div></details>'
    )
    return _section("scoring", "Оценка A–F", body)


def render_capabilities_section(capabilities: dict[str, Any]) -> str:
    if not capabilities:
        return ""
    items = "".join(
        f'<li><strong>{escape_text(key)}:</strong> {escape_text(_plain_value(value))}</li>'
        for key, value in sorted(capabilities.items())
    )
    body = (
        '<details class="ms-faq"><summary>Capability manifest</summary>'
        f'<div class="ms-faq-b"><ul>{items}</ul></div></details>'
    )
    return _section("capabilities", "Техническая полнота анализа", body)


def render_disclaimer_section() -> str:
    body = (
        '<div class="ms-note ms-note--warn"><div class="ms-note-h">⚖️ Важное ограничение</div>'
        '<p>Этот автоматический AI-анализ не является юридической консультацией. '
        'Перед подписанием документа, обращением в суд или принятием финансово значимого решения '
        'проверьте выводы с квалифицированным юристом.</p></div>'
    )
    return _section("disclaimer", "Правовой дисклеймер", body)


def _meta_chips(data: dict[str, Any], grade: str, skill_version: str) -> str:
    document = data.get("document", {})
    values = [
        ("Дата", data.get("generated_at") or "не указана"),
        ("Объект", document.get("type_label") or document.get("canonical_type") or "юридический документ"),
        ("Оценка", grade),
        ("Версия", skill_version),
    ]
    return "".join(
        f'<span>{escape_text(label)}: <b>{escape_text(value)}</b></span>'
        for label, value in values
    )


def _insert_generated_css(shell: str, css_rules: list[str]) -> str:
    if shell.count("</style>") != 1:
        raise ValueError("MedScore shell must contain exactly one closing </style> tag")
    generated = (
        f"\n{GENERATED_CSS_START}\n"
        + "\n".join(css_rules)
        + f"\n{GENERATED_CSS_END}\n"
    )
    return shell.replace("</style>", generated + "</style>", 1)


def _replace_shell_markers(shell: str, values: dict[str, str]) -> str:
    found = PLACEHOLDER_RE.findall(shell)
    marker_names = {marker[2:-2] for marker in found}
    if marker_names != SHELL_MARKERS:
        missing = sorted(SHELL_MARKERS - marker_names)
        extra = sorted(marker_names - SHELL_MARKERS)
        raise ValueError(f"Invalid shell markers; missing={missing}, extra={extra}")
    if any(found.count(f"{{{{{name}}}}}") != 1 for name in SHELL_MARKERS):
        raise ValueError("Every MedScore shell marker must occur exactly once")
    return PLACEHOLDER_RE.sub(lambda match: values[match.group(0)[2:-2]], shell)


def prepare_report_data(
    report_data: dict[str, Any],
    effective_registry: dict[str, Any] | None,
) -> dict[str, Any]:
    data = copy.deepcopy(report_data)
    validate_findings_schema(data)
    derive_views(data)
    result = validate_derived_report_data(data, effective_registry)
    if result.violations:
        raise ReportDataValidationError(result.violations)
    return result.data


def render_report(
    report_data: dict[str, Any],
    shell_path: Path | None = None,
    *,
    effective_registry: dict[str, Any] | None = None,
    validate_contract: bool = True,
) -> str:
    """Validate data, derive views, assemble the shell, and validate presentation."""
    data = prepare_report_data(report_data, effective_registry)
    shell_path = shell_path or Path(__file__).parent.parent / "assets" / SHELL_NAME
    shell = shell_path.read_text(encoding="utf-8")
    css_rules: list[str] = []

    references = data.get("legal_references", [])
    sections = [
        render_decision_section(data, css_rules),
        render_actuality_section(data),
        render_risks_section(data.get("risks", [])),
        render_actions_section(data.get("actions", [])),
        render_next_steps_section(data.get("next_steps", [])),
        render_deadlines_section(data.get("deadline_views", [])),
        render_lawyer_handoff_section(data),
        render_user_context_section(data.get("user_context", {})),
        render_analysis_limitations_section(data),
        render_missing_documents_section(data),
        render_structure_section(data.get("structure", {})),
        render_formal_errors_section(data.get("formal_errors", [])),
        render_legal_references_section(references),
        render_unverified_topics_section(data.get("unverified_topics", [])),
        render_practice_section(references),
        render_clarifications_section(references),
        render_scenarios_section(data.get("scenarios", {})),
        render_cross_analysis_section(data.get("cross_analysis", {})),
        render_scoring_section(data, css_rules),
        # E-4: шкала полноты — обязательный сосед оценки, сразу после неё.
        render_completeness_section(data, css_rules),
        render_capabilities_section(data.get("capabilities", {})),
        render_disclaimer_section(),
    ]
    content = "\n\n".join(section for section in sections if section)
    document = data.get("document", {})
    document_title = document.get("title") or "Юридический анализ документа"
    grade = str(data.get("scoring", {}).get("grade", "C")).upper()
    if grade not in GRADE_VALUES:
        grade = "C"
    lead = (
        data.get("executive_summary")
        or data.get("verdict_one_liner")
        or VERDICT_MAP[grade][1]
    )
    skill_version = str(data.get("skill_version") or SKILL_VERSION)
    schema_version = str(data.get("schema_version") or SCHEMA_VERSION)
    values = {
        "LANG": "ru",
        "PAGE_TITLE": escape_text(f"Юридический анализ — {document_title}"),
        "PAGE_DESCRIPTION": escape_text(lead),
        "EYEBROW": "Юридический анализ",
        "DOCUMENT_TITLE": escape_text(document_title),
        "LEAD": escape_text(lead),
        "META_CHIPS": _meta_chips(data, grade, skill_version),
        "CONTENT": content,
        "FOOTNOTE": (
            f"Legal Review v{escape_text(skill_version)} · schema {escape_text(schema_version)} · "
            f"{escape_text(data.get('generated_at') or 'дата не указана')}. "
            "Документ сформирован автоматически; оформление — фирменный стиль MedScore."
        ),
    }
    rendered = _replace_shell_markers(shell, values)
    rendered = _insert_generated_css(rendered, css_rules)
    leftovers = sorted(set(PLACEHOLDER_RE.findall(rendered)))
    if leftovers:
        raise ValueError("Unsubstituted template markers: " + ", ".join(leftovers))
    if validate_contract:
        result = validate_medscore_document(rendered, "legal-report")
        if not result.ok:
            details = "; ".join(f"{issue.code}: {issue.message}" for issue in result.blocking)
            raise PresentationContractError(details)
    return rendered


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Render a v2.1 legal report into one MedScore HTML file.")
    parser.add_argument("input_json", help="Path to report-data.json (schema 2.1)")
    parser.add_argument("workspace_dir", help="Directory where report.html will be written")
    parser.add_argument(
        "--registry",
        help=(
            "Effective registry path (default: legal_references.effective.json "
            "next to input JSON)"
        ),
    )
    parser.add_argument(
        "--skill-dir",
        default=str(Path(__file__).parent.parent),
        help="Legal Review skill directory (source of assets)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    input_path = Path(args.input_json)
    workspace_dir = Path(args.workspace_dir)
    shell_path = Path(args.skill_dir) / "assets" / SHELL_NAME
    registry_path = (
        Path(args.registry)
        if args.registry
        else input_path.with_name("legal_references.effective.json")
    )
    try:
        data = json.loads(input_path.read_text(encoding="utf-8"))
        effective_registry = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        print(f"Input error: {error}", file=sys.stderr)
        return 2
    try:
        html = render_report(
            data,
            shell_path,
            effective_registry=effective_registry,
        )
    except ReportDataValidationError as error:
        print(f"Report data validation FAILED: {error}", file=sys.stderr)
        return 3
    except PresentationContractError as error:
        print(f"Presentation contract FAILED: {error}", file=sys.stderr)
        return 4
    except (OSError, UnicodeError, ValueError, TypeError) as error:
        print(f"Render FAILED: {error}", file=sys.stderr)
        return 3
    try:
        workspace_dir.mkdir(parents=True, exist_ok=True)
        report_path = workspace_dir / "report.html"
        report_path.write_text(html, encoding="utf-8")
    except (OSError, UnicodeError) as error:
        print(f"Output error: {error}", file=sys.stderr)
        return 5
    print(f"Wrote: {report_path}", file=sys.stderr)
    print("Presentation contract: OK", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
