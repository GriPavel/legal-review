#!/usr/bin/env python3
"""Blocking contract validator for the self-contained Legal Review shell."""
from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any


REQUIRED_CLASSES = {
    "mcf-document",
    "ms-progress",
    "ms-top",
    "ms-shell",
    "ms-toc",
    "ms-main",
    "ms-foot",
    "ms-section",
    # E-6: календарь сроков живёт на готовом компоненте хронологии оболочки.
    # Секция сроков рендерится всегда — даже когда сроков не выявлено, — поэтому
    # отсутствие класса означает потерю календаря, а не пустые данные.
    "ms-timeline",
}
# Каждая секция обязательна независимо от данных отчёта: решение, штамп
# актуальности (E-5), календарь сроков (E-6), оценка (E-4), полнота проверки
# (E-3) и дисклеймер.
REQUIRED_SECTION_IDS = (
    "decision",
    "actuality",
    "deadlines",
    "scoring",
    "completeness",
    "disclaimer",
)
PLACEHOLDER_RE = re.compile(r"\{\{[^{}]+\}\}")
# D-2 invariant 1: nothing inside the content root may carry an event handler.
# The renderer escapes every model-authored value, so an ``on*`` attribute there
# can only come from a renderer bug or a hand-edited report.
EVENT_HANDLER_RE = re.compile(r"^on[a-z]+$", re.IGNORECASE)
# D-2 invariant 2: model-authored data reaches the page only through
# ``escape_text``.  A raw ``<`` or ``>`` surviving inside the content root means
# some field was substituted without escaping.  The parser resolves character
# references, so the check runs on the raw slice of the document instead.
_CONTENT_ROOT_OPEN_RE = re.compile(
    r"<(?P<tag>[a-zA-Z][\w-]*)(?P<attrs>[^>]*\sdata-mcf-content\s*=[^>]*)>"
)
_TAG_OR_COMMENT_RE = re.compile(r"<!--.*?-->|</?[a-zA-Z][^<>]*/?>", re.DOTALL)
# Tags the renderer actually emits inside the content root.  Everything able to
# execute, load a resource or collect input is absent by construction, so a
# hit here means unescaped markup arrived from the report data.
CONTENT_ALLOWED_TAGS = {
    "a", "abbr", "article", "b", "br", "button", "caption", "code", "dd",
    "details", "div", "dl", "dt", "em", "figcaption", "figure", "h1", "h2",
    "h3", "h4", "header", "hr", "i", "li", "nav", "ol", "p", "pre", "section",
    "small", "span", "strong", "summary", "table", "tbody", "td", "th",
    "thead", "time", "tr", "u", "ul",
}
GENERATED_CSS_START = "/* legal-report-generated-css:start */"
GENERATED_CSS_END = "/* legal-report-generated-css:end */"
_CSS_RULE_RE = re.compile(
    r"#[A-Za-z][A-Za-z0-9_-]*\{--(?P<name>[vw]):(?P<value>\d+)(?P<pct>%?)\}"
)


@dataclass(frozen=True)
class PresentationIssue:
    code: str
    message: str
    line: int | None = None


@dataclass
class PresentationResult:
    blocking: list[PresentationIssue]
    warnings: list[PresentationIssue]

    @property
    def ok(self) -> bool:
        return not self.blocking

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "blocking": [asdict(issue) for issue in self.blocking],
            "warnings": [asdict(issue) for issue in self.warnings],
            "summary": {
                "blocking": len(self.blocking),
                "warnings": len(self.warnings),
            },
        }


@dataclass
class SectionRecord:
    section_id: str
    line: int
    direct_h2_count: int = 0
    direct_h2_parts: list[str] = field(default_factory=list)

    @property
    def heading(self) -> str:
        return "".join(self.direct_h2_parts).strip()


@dataclass
class _Frame:
    tag: str
    classes: set[str]
    attrs: dict[str, str | None]
    section_index: int | None
    content_root: bool = False


class PresentationParser(HTMLParser):
    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.has_doctype = False
        self.html_lang: str | None = None
        self.charset_utf8 = False
        self.viewport = False
        self.title_depth = 0
        self.title_parts: list[str] = []
        self.total_styles = 0
        self.style_markers = 0
        self.style_depth = 0
        self.style_parts: list[str] = []
        self.total_scripts = 0
        self.script_markers = 0
        self.shell_markers = 0
        self.content_kinds: list[str] = []
        self.classes: set[str] = set()
        self.sections: list[SectionRecord] = []
        self.decision_summaries = 0
        self.action_cards = 0
        self.warn_notes = 0
        self.external_resources: list[PresentationIssue] = []
        self.table_wrapper_issues: list[PresentationIssue] = []
        self.inline_content_styles: list[PresentationIssue] = []
        self.event_handlers: list[PresentationIssue] = []
        self.foreign_content_tags: list[PresentationIssue] = []
        self.demo_nodes: list[PresentationIssue] = []
        self.stack: list[_Frame] = []
        self._direct_h2_stack: list[int] = []

    @property
    def title(self) -> str:
        return "".join(self.title_parts).strip()

    @property
    def style(self) -> str:
        return "".join(self.style_parts)

    def _inside_content(self) -> bool:
        return any(frame.content_root for frame in self.stack)

    def _current_section_index(self) -> int | None:
        for frame in reversed(self.stack):
            if frame.section_index is not None:
                return frame.section_index
        return None

    def _current_section_id(self) -> str | None:
        index = self._current_section_index()
        return self.sections[index].section_id if index is not None else None

    def handle_decl(self, decl: str) -> None:
        if decl.strip().casefold() == "doctype html":
            self.has_doctype = True

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        name = tag.casefold()
        normalized = {key.casefold(): value for key, value in attrs}
        class_names = {
            value for value in (normalized.get("class") or "").split() if value
        }
        self.classes.update(class_names)
        line = self.getpos()[0]
        is_content_root = "data-mcf-content" in normalized
        inside_content = self._inside_content() or is_content_root

        if name == "html":
            self.html_lang = normalized.get("lang")
        elif name == "meta":
            if (normalized.get("charset") or "").strip().casefold() == "utf-8":
                self.charset_utf8 = True
            if (normalized.get("name") or "").strip().casefold() == "viewport":
                content = (normalized.get("content") or "").casefold()
                if "width=device-width" in content:
                    self.viewport = True
        elif name == "title":
            self.title_depth += 1
        elif name == "style":
            self.total_styles += 1
            if normalized.get("data-mcf-medscore-style") == "1":
                self.style_markers += 1
                self.style_depth += 1
        elif name == "script":
            self.total_scripts += 1
            if normalized.get("data-mcf-medscore-script") == "1":
                self.script_markers += 1
            if "src" in normalized:
                self.external_resources.append(PresentationIssue(
                    "presentation_external_script",
                    "Самодостаточный документ не должен подключать script[src]",
                    line,
                ))
        elif name == "link":
            rel = {item.casefold() for item in (normalized.get("rel") or "").split()}
            if "stylesheet" in rel:
                self.external_resources.append(PresentationIssue(
                    "presentation_external_stylesheet",
                    "Самодостаточный документ не должен подключать link[rel=stylesheet]",
                    line,
                ))

        if normalized.get("data-mcf-shell") == "medscore":
            self.shell_markers += 1
        if is_content_root:
            self.content_kinds.append((normalized.get("data-mcf-content") or "").strip())
        if "style" in normalized and inside_content:
            self.inline_content_styles.append(PresentationIssue(
                "presentation_inline_content_style",
                "Внутри data-mcf-content запрещены атрибуты style=",
                line,
            ))
        if inside_content:
            for attribute in normalized:
                if EVENT_HANDLER_RE.match(attribute):
                    self.event_handlers.append(PresentationIssue(
                        "presentation_event_handler",
                        f"Внутри data-mcf-content запрещены обработчики событий: {attribute}=",
                        line,
                    ))
            if not is_content_root and name not in CONTENT_ALLOWED_TAGS:
                self.foreign_content_tags.append(PresentationIssue(
                    "presentation_unescaped_markup",
                    f"Внутри data-mcf-content встретился посторонний тег <{name}>: "
                    "значение из данных подставлено без экранирования",
                    line,
                ))
        if "data-demo" in normalized:
            self.demo_nodes.append(PresentationIssue(
                "presentation_demo_content",
                "В итоговой оболочке остался демонстрационный узел data-demo",
                line,
            ))
        if name == "table" and not any("ms-table-wrap" in f.classes for f in self.stack):
            self.table_wrapper_issues.append(PresentationIssue(
                "presentation_table_wrapper",
                "Каждая таблица должна находиться внутри .ms-table-wrap",
                line,
            ))

        section_index = self._current_section_index()
        if name == "section" and "ms-section" in class_names and inside_content:
            section_index = len(self.sections)
            self.sections.append(SectionRecord((normalized.get("id") or "").strip(), line))

        if name == "h2" and self.stack:
            parent = self.stack[-1]
            if parent.tag == "section" and parent.section_index is not None:
                section = self.sections[parent.section_index]
                section.direct_h2_count += 1
                self._direct_h2_stack.append(parent.section_index)

        current_section_id = (
            self.sections[section_index].section_id if section_index is not None else None
        )
        if "ms-summary" in class_names and current_section_id == "decision":
            self.decision_summaries += 1
        if "ms-card" in class_names and current_section_id == "actions":
            self.action_cards += 1
        if "ms-note--warn" in class_names and inside_content:
            self.warn_notes += 1

        if name not in self._VOID_TAGS:
            self.stack.append(_Frame(
                name,
                class_names,
                normalized,
                section_index,
                content_root=is_content_root,
            ))

    def handle_endtag(self, tag: str) -> None:
        name = tag.casefold()
        if name == "title" and self.title_depth:
            self.title_depth -= 1
        if name == "style" and self.style_depth:
            self.style_depth -= 1
        if name == "h2" and self._direct_h2_stack:
            self._direct_h2_stack.pop()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == name:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self.title_depth:
            self.title_parts.append(data)
        if self.style_depth:
            self.style_parts.append(data)
        if self._direct_h2_stack:
            self.sections[self._direct_h2_stack[-1]].direct_h2_parts.append(data)


def _content_root_slice(html: str) -> str | None:
    """Return the raw source between the content-root tags, or ``None``."""
    opening = _CONTENT_ROOT_OPEN_RE.search(html)
    if opening is None:
        return None
    tag = opening.group("tag")
    boundary = re.compile(rf"</?{re.escape(tag)}\b[^>]*>", re.IGNORECASE)
    depth = 1
    position = opening.end()
    while depth:
        match = boundary.search(html, position)
        if match is None:
            return html[opening.end():]
        depth += -1 if match.group(0).startswith("</") else 1
        position = match.end()
    return html[opening.end():match.start()]


def _validate_content_escaping(html: str) -> list[PresentationIssue]:
    """Every model-authored value reaches the page through ``escape_text``.

    A ``<`` or ``>`` that survives in a text node inside the content root means
    some field was substituted raw.  Character references are left alone on
    purpose: ``&lt;`` is exactly what correct escaping produces.
    """
    inner = _content_root_slice(html)
    if inner is None:
        return []
    text = _TAG_OR_COMMENT_RE.sub("", inner)
    if "<" not in text and ">" not in text:
        return []
    position = min(
        index for index in (text.find("<"), text.find(">")) if index != -1
    )
    return [PresentationIssue(
        "presentation_unescaped_markup",
        "Внутри data-mcf-content остался неэкранированный символ разметки: "
        + repr(text[max(0, position - 40):position + 40]),
    )]


def _validate_generated_css(css: str) -> list[PresentationIssue]:
    issues: list[PresentationIssue] = []
    if css.count(GENERATED_CSS_START) != 1 or css.count(GENERATED_CSS_END) != 1:
        return [PresentationIssue(
            "presentation_generated_css",
            "Ожидался ровно один маркированный блок сгенерированных CSS-переменных",
        )]
    start = css.index(GENERATED_CSS_START) + len(GENERATED_CSS_START)
    end = css.index(GENERATED_CSS_END, start)
    block = re.sub(r"\s+", "", css[start:end])
    if not block:
        return [PresentationIssue(
            "presentation_generated_css",
            "Сгенерированный CSS-блок не должен быть пустым",
        )]
    position = 0
    while position < len(block):
        match = _CSS_RULE_RE.match(block, position)
        if not match:
            issues.append(PresentationIssue(
                "presentation_generated_css_rule",
                "В сгенерированном CSS допустимы только #id{--v:целое} и #id{--w:целое%}",
            ))
            break
        name, value, pct = match.group("name", "value", "pct")
        if (name == "v" and pct) or (name == "w" and pct != "%"):
            issues.append(PresentationIssue(
                "presentation_generated_css_unit",
                "Переменная --v должна быть целым без единицы, --w — целым процентом",
            ))
        if not 0 <= int(value) <= 100:
            issues.append(PresentationIssue(
                "presentation_generated_css_range",
                "Значение CSS-переменной должно быть в диапазоне 0..100",
            ))
        position = match.end()
    return issues


def validate_medscore_document(html: str, kind: str = "legal-report") -> PresentationResult:
    blocking: list[PresentationIssue] = []
    warnings: list[PresentationIssue] = []
    if kind != "legal-report":
        return PresentationResult(
            [PresentationIssue("presentation_kind", f"Неизвестный тип документа: {kind!r}")],
            [],
        )

    parser = PresentationParser()
    try:
        parser.feed(html)
        parser.close()
    except (TypeError, ValueError) as error:
        return PresentationResult(
            [PresentationIssue("presentation_parse", f"HTML не удалось разобрать: {error}")],
            [],
        )

    if not parser.has_doctype:
        blocking.append(PresentationIssue("presentation_doctype", "Отсутствует <!doctype html>"))
    if not isinstance(parser.html_lang, str) or not parser.html_lang.strip():
        blocking.append(PresentationIssue("presentation_language", "У <html> отсутствует непустой lang"))
    if not parser.charset_utf8:
        blocking.append(PresentationIssue("presentation_charset", "Отсутствует <meta charset=\"utf-8\">"))
    if not parser.viewport:
        blocking.append(PresentationIssue("presentation_viewport", "Отсутствует viewport width=device-width"))
    if not parser.title:
        blocking.append(PresentationIssue("presentation_title", "У документа отсутствует непустой <title>"))
    if parser.shell_markers != 1:
        blocking.append(PresentationIssue(
            "presentation_shell_root",
            f"Ожидался один data-mcf-shell=\"medscore\", найдено: {parser.shell_markers}",
        ))
    if parser.total_styles != 1 or parser.style_markers != 1:
        blocking.append(PresentationIssue(
            "presentation_style",
            f"Ожидался один маркированный встроенный style, найдено тегов/маркеров: {parser.total_styles}/{parser.style_markers}",
        ))
    if parser.total_scripts != 1 or parser.script_markers != 1:
        blocking.append(PresentationIssue(
            "presentation_script",
            f"Ожидался один маркированный встроенный script, найдено тегов/маркеров: {parser.total_scripts}/{parser.script_markers}",
        ))
    if parser.content_kinds != [kind]:
        blocking.append(PresentationIssue(
            "presentation_content_root",
            f"Ожидался один data-mcf-content=\"{kind}\", найдено: {parser.content_kinds}",
        ))

    missing_classes = sorted(REQUIRED_CLASSES - parser.classes)
    if missing_classes:
        blocking.append(PresentationIssue(
            "presentation_structure",
            "В оболочке отсутствуют обязательные классы: " + ", ".join(missing_classes),
        ))

    css_checks = {
        ".ms-table-wrap": "адаптивные таблицы",
        ".ms-faq": "оформление FAQ",
        ".ms-note--warn": "предупреждающий дисклеймер",
        ".ms-badge": "бейджи верификации",
        ".ms-compare": "сравнение было/предлагается",
        ".ms-gauge": "шкала оценки",
        "@media (max-width:": "адаптивные правила",
        "@media print": "печатные правила",
        # E-11: на явку человек идёт с бумагой.  Печать обязана раскрывать
        # свёрнутое и не обрезать широкие таблицы полосой прокрутки.
        "::details-content": "раскрытие свёрнутых блоков при печати",
        "overflow: visible !important": "печать широких таблиц без обрезки",
        "break-after: avoid": "заголовок не отрывается от своего раздела при печати",
    }
    for token, label in css_checks.items():
        if token not in parser.style:
            blocking.append(PresentationIssue(
                "presentation_css_contract",
                f"Во встроенном CSS отсутствует обязательный компонент: {label}",
            ))
    if re.search(r"url\(\s*['\"]?(?:https?:)?//", parser.style, re.IGNORECASE):
        blocking.append(PresentationIssue(
            "presentation_remote_css_url",
            "Во встроенном CSS запрещены удалённые url()",
        ))
    blocking.extend(_validate_generated_css(parser.style))
    blocking.extend(parser.external_resources)
    blocking.extend(parser.table_wrapper_issues)
    blocking.extend(parser.inline_content_styles)
    blocking.extend(parser.event_handlers)
    blocking.extend(parser.foreign_content_tags)
    blocking.extend(_validate_content_escaping(html))
    blocking.extend(parser.demo_nodes)

    placeholders = sorted(set(PLACEHOLDER_RE.findall(html)))
    if placeholders:
        blocking.append(PresentationIssue(
            "presentation_placeholders",
            "В документе остались шаблонные маркеры: " + ", ".join(placeholders),
        ))
    if "Грищенко Павел" not in html or "MedScore" not in html:
        blocking.append(PresentationIssue(
            "presentation_brand",
            "В оболочке отсутствует подпись Грищенко Павел или упоминание MedScore",
        ))
    if "не является юридической консультацией" not in html.casefold():
        blocking.append(PresentationIssue(
            "presentation_legal_disclaimer",
            "Отсутствует фраза «не является юридической консультацией»",
        ))

    ids = [section.section_id for section in parser.sections]
    duplicate_ids = sorted({value for value in ids if value and ids.count(value) > 1})
    if duplicate_ids:
        blocking.append(PresentationIssue(
            "presentation_section_id_unique",
            "ID секций должны быть уникальны: " + ", ".join(duplicate_ids),
        ))
    for section in parser.sections:
        if not section.section_id:
            blocking.append(PresentationIssue(
                "presentation_section_id",
                "У каждой .ms-section должен быть непустой id",
                section.line,
            ))
        if section.direct_h2_count != 1 or not section.heading:
            blocking.append(PresentationIssue(
                "presentation_section_heading",
                "У каждой .ms-section должен быть ровно один прямой непустой h2",
                section.line,
            ))
    if not any(section.heading for section in parser.sections):
        blocking.append(PresentationIssue(
            "presentation_content_minimum",
            "Отчёт должен содержать хотя бы одну секцию с непустым h2",
        ))
    for section_id in REQUIRED_SECTION_IDS:
        if ids.count(section_id) != 1:
            blocking.append(PresentationIssue(
                "presentation_required_section",
                f"Ожидалась ровно одна секция #{section_id}, найдено: {ids.count(section_id)}",
            ))
    if "scoring" in ids and "completeness" in ids:
        if ids.index("completeness") != ids.index("scoring") + 1:
            blocking.append(PresentationIssue(
                "presentation_completeness_neighbour",
                "Шкала полноты проверки должна идти сразу за секцией оценки",
            ))
    if ids.count("decision") != 1 or parser.decision_summaries != 1:
        blocking.append(PresentationIssue(
            "presentation_decision",
            "Ожидался ровно один .ms-summary внутри единственной section#decision",
        ))
    if parser.action_cards < 1:
        blocking.append(PresentationIssue(
            "presentation_action_card",
            "Отчёт должен содержать хотя бы одну карточку действия в section#actions",
        ))
    if parser.warn_notes < 1:
        blocking.append(PresentationIssue(
            "presentation_disclaimer_class",
            "В контенте отсутствует обязательный .ms-note--warn",
        ))
    if not parser.sections or parser.sections[-1].section_id != "disclaimer":
        blocking.append(PresentationIssue(
            "presentation_disclaimer_order",
            "Дисклеймер должен быть последней смысловой секцией",
        ))
    return PresentationResult(blocking, warnings)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Проверить автономный юридический отчёт MedScore.")
    parser.add_argument("--file", required=True, help="путь к report.html")
    parser.add_argument("--kind", choices=("legal-report",), default="legal-report")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.file)
    try:
        html = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        print(f"Ошибка запуска: не удалось прочитать {path}: {error}", file=sys.stderr)
        return 2
    result = validate_medscore_document(html, args.kind)
    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"{path}: {'пройдена' if result.ok else 'есть блокирующие проблемы'}")
        for issue in result.blocking:
            location = f" (строка {issue.line})" if issue.line else ""
            print(f"- [{issue.code}] {issue.message}{location}")
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

