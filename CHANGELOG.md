# История Legal Review

Этот файл сохраняет исторические сведения, ранее находившиеся в `SKILL.md`. Они не являются
инструкцией запуска; актуальный процесс всегда описан в `workflow.md`.

## Legal Review v3.0.0 — универсальность вместо одного маршрута

**Версия скилла — 3.0.0. Версия схемы данных — по-прежнему 2.1, и она НЕ поднимается.**
Это два разных счётчика. Все новые поля 3.0 аддитивны: рендерер игнорирует незнакомые ключи,
а `derive_views.py` и `render_report.py` делают fail-fast на любом значении `schema_version`, кроме
`"2.1"`. Менять `schema_version` без одновременной правки констант `SCHEMA_VERSION` в обоих скриптах
запрещено — прецедент уже был, из-за расхождения 2.0/2.1 рендер падал всегда.

### Волна A′ — собственные правила стали исполняемыми

- `scripts/validate_report_data.py` — исполняемый гейт данных отчёта: детектор свободно-текстовых
  ссылок на нормы, `checked_claim` ≥50 символов и не generic, обязательные поля источника,
  соответствие типа источника домену (`official` — fail-closed), существование всех
  `reference_ids`, запрет `unverified` в ссылках, кворум источников для критичных норм по хосту,
  а не по URL.
- Сверка финального JSON с effective-реестром вместо третьего полного сетевого обхода.
- `scripts/build_registry.py`, `validate_registry.py`, `attach_registry.py`,
  `render_registry_markdown.py` — машинный реестр норм: модель перестала переписывать цитаты руками.
- `unverified_topics[]` и `manual_review_reasons[].reference_ids` — носитель честного отказа:
  непроверенную норму теперь есть чем назвать.
- Счётные бюджеты вместо фиктивных таймаутов «10 минут»; инкрементальная дозапись артефактов;
  учёт покрытия по `q-NNN` и обязательные `gaps[]`.
- `scripts/test_prompts_lint.py` — офлайн-линтер промптов: ссылки на несуществующие скрипты,
  чётность ограждений, парность таблиц, угрозы несуществующим валидатором.

### Волна B — маршрутизация по классу документа

- Классификатор Фазы 1: закрытый перечень `contract`, `corporate`, `hr`, `claim`, `litigation`,
  `regulatory`, `other`; класс фиксируется в контексте всех последующих фаз и субагентов.
- `references/document-profiles.md` — шестиполевой профиль каждого класса: `extract[]`,
  `law_branches[]`, `law_levels[]`, `deadline_kinds[]`, `action_specifics`,
  `clarification_sources[]`. Умолчание «всё в ГК РФ» снято.
- Сроки как универсальная сущность (Фаза 8.5): `deadlines[]` с обязательной ссылкой на
  верифицированную норму.
- Редакции норм (`edition`, `aka_keys[]`), поиск по предмету, а не по номеру, лестница эскалации
  транспорта с белым списком схем и доменов.
- `cited_in_document[]` — нормы, названные самим документом, отдельным входом коллектора.
- Полномочия автора и подписанта — универсальная строка чек-листа Фазы 3.
- Скан без текстового слоя больше не отклоняется автоматически.

### Волна C — контракт данных

- Фазы анализа переписаны на `findings[]`: риск, рекомендация и правка формулировки — одна запись.
- Промпт сборщика вычищен от массивов, которые он же запрещает генерировать; `checklist[]` снят.
- Верификатор работает fetch-first.

### Волна E — отчёт и доверие

- Бейдж проверки честно говорит: сверен ТЕКСТ нормы, а не её применимость к делу.
- Уверенность по каждому выводу вместо одного глобального бейджа.
- Шкала полноты проверки рядом с оценкой; легенда и методика оценки A–F.
- Штамп актуальности, календарь сроков, лист передачи юристу, preflight недостающих документов.
- Блоки, признающие слабости анализа, помечены как внутренние.
- Витринные счётчики и оценка трудозатрат в часах сняты.

### Волна D — чистка

**Удалено:**

- второй (v2.0) рендерер и его тесты — 104 теста охраняли код, который workflow не вызывал ни разу;
- рендерер `-v2.1` в пользу единственного `scripts/render_report.py`;
- отдельный контроль качества HTML и его тесты — заменён на `scripts/validate_presentation.py`;
- каталог `templates/` целиком: оба шаблона и внешний CSS; внешний JS отчёта. Отчёт стал одним
  самодостаточным файлом, который можно переслать письмом;
- `examples/sample-data.json` (фикстура схемы 2.0, несовместимая с рабочим рендерером) и
  `examples/sample-report.html`;
- файл-блокировка `.lock` и вся её обработка, пакетный кэш коллекторов, таблица инвалидации resume
  на девять строк — 77 строк прозы без единой строки поддерживающего кода, в живом прогоне
  не исполнялись ни разу;
- одиннадцать мёртвых ссылок на спеку, которой в поставке никогда не было: пережившие инварианты
  перенесены в `references/document-profiles.md`, `workflow.md` и докстринги валидаторов, а
  `canonical_type` наконец получил определённый перечень.

**Добавлено взамен:**

- маркер завершения артефакта `<!-- phase-complete: … -->` — resume отличает оборванный коллектор
  от завершённого, чего «непустой файл» не умел;
- формула уровня сбора `express` / `standard` / `deep` от класса документа, числа страниц и числа
  правовых вопросов; для короткого документа уровень предлагается пользователю, а не выбирается
  молча;
- два инварианта в контракте презентации: запрет обработчиков событий `on*` внутри контентного
  корня и запрет неэкранированной разметки из данных;
- перенесённые тесты: `scripts/test_html_safety.py` (экранирование и безопасность URL) и правила
  `formal_errors[]` в `scripts/test_validate_report_data.py`.

### Несовместимо со старым workspace

Workspace, созданный версией 2.x, версией 3.0.0 **не продолжается**: MAJOR не совпал, папка
переименовывается в `workspace.bak`, запуск начинается с Фазы 0. Причины: реестр норм без `edition`,
причины ручной проверки в старом формате, артефакты фаз без маркера завершения, отсутствие
`document_class` и профиля класса в `input.md`.

`report-data.json` схемы 2.1 из версии 2.0.5 читается и рендерится: новые поля опциональны.
JSON схемы 2.0 не читается — это было верно и до 3.0.0.

## Legal Review v2.0.5 — UX rebuild + XSS hardening (историческая запись)

> **Всё ниже — история.** Файлы, перечисленные в этом и последующих разделах, в версии 3.0.0
> удалены; их состав приведён только для понимания, откуда взялась текущая структура.

**Состояние на момент прежней записи (v2.0.5 — после Phase 2 dev work, не deployed):**

### ✅ Реализовано (v2.0 stable)

- `workflow.md` (707 строк) — оркестратор 17 фаз
- `prompts/collectors/*.md` — 3 коллектора
- `prompts/verifiers/*.md` — reference-verifier + cross-source-verifier
- `prompts/report-assembler.md` — сборщик финального JSON
- `scripts/html-report.py` (v2.0 renderer, 999 строк)
- `scripts/test_html_report.py` (110 unit tests — историческая оценка)
- `scripts/qa_html.py` + tests
- `templates/report.html` (v2.0 template)
- `tests/scenarios/` (RED baseline scenarios)

### 🆕 v2.0.5 — Phase 2 deliverable (XSS + UX rebuild)

После трёх раундов audit-6:

- ✅ `templates/report.css` (external CSS — closes XSS via CSP `style-src 'self'`)
- ✅ `scripts/report.js` (external JS — closes XSS via CSP `script-src 'self'`)
- ✅ `templates/report-v2.1.html` (new template с full CSP без `'unsafe-inline'`)
- ✅ `scripts/derive_views.py` (findings[] primary + conditional schema + DFS cycle detection + soft enforcement)
- ✅ `scripts/html-report-v2.1.py` (new renderer для v2.1 schema)
- ✅ `prompts/report-assembler.md` updated с v2.1 schema
- ✅ `_research/preflight-spike-2026-05-26.md` (B-2 spike output)
- ✅ Backup v2.0: прежняя запись указывала `~/.claude/legal-review-archive-v2.0`; этот путь в поставке отсутствовал

### ⏳ Pending (Phase 3-4; исторический список)

- ⏳ Phase 4: defense-in-depth (preflight extractor + SQLite cache + cross-model)
- ⏳ Phase 3: overengineering trim (после regression suite)
- ⏳ Tests для `derive_views.py` + `html-report-v2.1.py`
- ⏳ Headless browser XSS test suite (playwright)
- ⏳ Real workspace re-render через v2.1

### Backup / rollback

Актуальная резервная копия находится в `<путь к вашей резервной копии>`.
Перед откатом отдельно убедиться, что каталог существует, сохранить текущую директорию под новым
именем и только затем восстановить копию. Пример безопасной последовательности:

```bash
test -d <путь к вашей резервной копии>
mv <каталог скилла> <каталог скилла>.broken
cp -a <путь к вашей резервной копии> <каталог скилла>
```

Исторически здесь также были ссылки на `PLAN-v2.1-improvements.md` и `~/.audits/` для audit reports.
С версии 3.0.0 материалы разработки в поставку не входят.

## Зависимости (историческая запись)

- Claude Code (host)
- Python 3.10+ (stdlib only, без pip-зависимостей кроме pytest)
- WebSearch + WebFetch — нативные tools Claude
- Agent tool — для запуска субагентов

## Изменения в v2.0.0

### Архитектура

- Тонкий `skill.md` (этот файл в прежней формулировке) + толстый `workflow.md` оркестратор
- Промпты субагентов в `prompts/` (collectors × 3, verifiers × 2, report-assembler)
- HTML генерируется Python-скриптом из `report-data.json` (vs v1: модель руками — XSS-риск)
- Один источник правды `templates/report.html` (vs v1: встроенный + файл-сирота)
- 9 RED-baseline scenarios (3 positive + 6 negative) — `tests/scenarios/` (историческое утверждение)

### Безопасность (`scripts/html-report.py`)

- HTML XSS-safe: `escape_text` (html.escape + control/bidi strip), `is_safe_url` (запрет javascript:/data:/vbscript:/file:/protocol-relative)
- Whitelist HTML sanitizer для rich content (ALLOWED_TAGS включая `<a>`, ALLOWED_ATTRS per-tag, ALLOWED_CLASSES whitelist)
- ~15 XSS-векторов в тестах + ~30 регулярных паттернов для запрета свободно-текстовых ссылок на нормы

### Тройная верификация ссылок

- **Фаза 5** (после коллекторов) — ранняя верификация: ❌ удаляет нормы из collected
- **Фаза 9.5** (после анализа) — cross-source для critical + grade D/F: каскадная инвалидация
- **Фаза 11** (после JSON) — финальная верификация, при 3+ правок повторный прогон → `manual_review_required`
- Schema invariants: каждая ссылка через `reference_ids` → `legal_references[]` с `quote + url + checked_claim + canonical_key`
- Для критичных: `≥2 источника разных URL + ≥1 official ИЛИ ≥2 legal_database`
- `unverified` запрещён в `reference_ids[]` (выносится в `manual_review_reasons[]`)

### Edge cases (9 чеков в Фазе 0.5)

1. Не юр.документ → graceful refusal
2. Иностранное право → `structural_only` режим
3. Нечитаемый скан → инструкция прислать DOCX/лучше
4. >100 страниц → AskUserQuestion стратегия
5. Encrypted PDF → инструкция снять защиту
6. КЭП/печати → warning visual-only
7. Missing attachments → warning + risk
8. Mixed jurisdiction → `mixed_jurisdiction` режим
9. Славянские/ЕАЭС языки с РФ-реквизитами → `slavic_with_ru_attrs` режим

### Усиление отчёта

- Risk-heatmap (A11y, не color-only, aria-label + текстовые метки)
- Redline-таблица «было/предлагается» (print-safe для 30+ строк)
- Verification badge с ✅⚠️ счётчиками + sources_used
- Print CSS для PDF через браузер
- Footer с `skill_version + schema_version + дата`

### Resume + lock-file + bulk_triage

- `input.md` с hash inputs + skill_version + user_context_hash → resume invalidation
- `.lock` файл для concurrent runs protection
- `bulk_triage_mode` для множества однотипных документов

### Privacy / Redaction

- WebSearch запросы НЕ содержат: имена сторон, ИНН/ОГРН/КПП, точные суммы, номера договоров, адреса
- WebFetch на публичный URL — redaction не нужен

## Прежняя инструкция запуска и проектные ссылки

В старом `SKILL.md` было ошибочно указано, что `workflow.md` ещё не готов, и предлагалось следовать
файлу `docs/superpowers/specs/2026-05-20-legal-review-v2-design.md` (v0.3.1). Также были ссылки:

- **Spec:** `docs/superpowers/specs/2026-05-20-legal-review-v2-design.md` (v0.3.1, Approved после 3 раундов Codex audit, 68 findings закрыто)
- **Implementation Plan:** `docs/superpowers/plans/2026-05-20-legal-review-v2.md` (v0.3, Approved после ensemble: Codex + Opus 4.7 + Sonnet 4.6, 17 findings закрыто)

Оба файла отсутствуют в поставке. Запись сохранена только как история; актуальная точка входа —
`SKILL.md`, а исполняемый процесс — `workflow.md`.
