# Web translations

The menu, phone header, printer cards and layouts, Jobs list and Dashboard use the five catalogs in `frontend/src/i18n`. The non-English translations are machine-generated and await native-speaker review. Other screens still use English.

| English | Deutsch | Español | Italiano | 日本語 |
| --- | --- | --- | --- | --- |
| printer | Drucker | impresora | stampante | プリンター |
| plate | Platte | placa | piatto | プレート |
| spool | Spule | bobina | bobina | スプール |
| slot | Steckplatz | ranura | slot | スロット |
| job | Druckjob | trabajo | lavoro | ジョブ |
| print | Druck | impresión | stampa | 印刷 |
| queue | Warteschlange | cola | coda | 待機列 |

Use neutral instructions in German, informal address in Spanish and Italian, and polite instructions in Japanese. Keep product names, plan names, hardware acronyms and material names unchanged. Use `materialLabel` for material codes. Keep the full force of every warning and describe what the action does.

## Adding a message

1. Append a descriptive key to all five JSON files. Keep the English text exact, including punctuation and spaces. Reuse a key only when it has the same meaning.
2. Get `t` from `useTranslation()`. Call it with a literal key and named values, for example `t('jobs.select', { name: displayName(job) })`. Translate the entire sentence. Keep server text and names intact. Translate status labels separately from stored values.
3. For plurals pass a numeric `count` to the base key, as in `t('nav.queue', { count })`. Add `_one`, `_many` and `_other` to every catalog so their keys match. Spanish and Italian use the many category for some large counts. Japanese uses only other. Keep the same placeholders in all forms.
4. For styled text, split the translated sentence on a single placeholder such as `{link}` and put the React element between the two parts. Render values as plain text. Never insert HTML.
5. Use `formatLocale` for browser-localized dates and numbers. It preserves the browser default for English. Keep server time zones and parsing rules intact.
6. Update the key count in `FEATURES.md` and `RemainingInterfaceClaimAcceptance.test.tsx`. Run `npx vitest run src/i18n` from `frontend` and test the affected components. Check long labels in German and Italian at 360 and 1280 pixels.

The visible-text check allows theme and hardware names, Education, AMS, HMS, the priority prefix P, °C and the close glyph. The exact list and scanned files are in `translations.test.ts`.
