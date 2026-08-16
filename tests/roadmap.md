# RED-baseline — Roadmap

## v2.0 (текущий состав)

### Positive scenarios (готовы как эталон)
- ✅ `01-rental-contract/` — договор аренды нежилого помещения

### Positive scenarios (placeholder, добавить в v2.0 финал)
- ⏳ `02-civil-claim/` — гражданский иск (взыскание долга)
- ⏳ `03-llc-charter/` — устав ООО

### Negative scenarios (placeholder)
- ⏳ `negative/04-encrypted-pdf/` — encrypted PDF → graceful refusal в Чеке 5
- ⏳ `negative/05-non-legal-invoice/` — счёт-фактура → refusal в Чеке 1
- ⏳ `negative/06-foreign-law/` — NY law contract → structural_only mode
- ⏳ `negative/07-unreadable-scan/` — проверить обе ветви: читаемый image-only до 20 страниц →
  `ocr_quality: partial`; нечитаемый, недоступный визуально или свыше 20 страниц → graceful refusal
- ⏳ `negative/08-package-missing-app/` — договор без приложений → warning + risk
- ⏳ `negative/09-mixed-jurisdiction/` — русское ООО + NY law → mixed_jurisdiction mode

## v2.1+ (после v2.0 release)

Статусы этого legacy-roadmap пересматриваются вместе с поведением; расхождение с актуальным
`workflow.md` считается дефектом приёмочных документов.

### Positive
- `10-power-of-attorney/` — доверенность
- `11-claim-letter/` — претензия
- `12-protocol/` — протокол собрания
- `13-court-decision/` — судебное решение
- `14-multi-doc-package/` — пакет «договор + 3 акта»

### Quality
- Автоматизация A11y чека через axe-core
- Полный bulk_triage_mode scenario с 5-7 документами
- Печать новых полей проверяется глазами: контракт презентации подтверждает наличие правил раскрытия
  свёрнутого и снятия обрезки таблиц, но не факт корректного PDF в конкретном браузере
- Регрессия калибровки: сверить заявленную `confidence` находок с фактическим исходом на
  закрытых делах — пока такой петли нет, шкала уверенности проверяется только на связность

## v2.2+

- Приказы министерств
- Жалобы
- NDA, лицензионные соглашения
- ЕАЭС-документы с РФ-реквизитами (slavic_with_ru_attrs scenario)
- Real-world кейсы от сообщества
