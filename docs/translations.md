# Web translations

The menu, phone header, printer cards and layouts, printer details, Jobs (including the timeline, reservations and traceability), Orders, Products, Calculator, Upload, Dashboard, Alerts, Spools (including tags, filament library, demand, Spoolman and labels), sign-in and password reset use the five catalogs in `frontend/src/i18n`. The non-English translations are machine-generated and await native-speaker review. Other screens still use English.

| English | Deutsch | Español | Italiano | 日本語 |
| --- | --- | --- | --- | --- |
| printer | Drucker | impresora | stampante | プリンター |
| plate or bed to clear | Druckplatte / Platte | placa | piatto | プレート |
| spool | Spule | bobina | bobina | スプール |
| filament | Filament | filamento | filamento | フィラメント |
| remaining | Verbleibend | Restante | Rimanente | 残り |
| weight | Gewicht | peso | peso | 重量 |
| tare / empty spool weight | Leergewicht der Spule | peso de la bobina vacía | peso della bobina vuota | 空スプール重量 |
| low stock | Niedriger Bestand | pocas existencias | scorte basse | 在庫少 |
| batch / lot | Charge | lote | lotto | ロット |
| tag on a spool | Tag | tag | tag | タグ |
| printer group tag | Tag | etiqueta | tag | タグ |
| set aside (a Spoolman delivery: it is never sent) | vom Senden ausgenommen | excluido del envío | escluso dall’invio | 送信対象外 |
| slot | Steckplatz | ranura | slot | スロット |
| order | Auftrag | pedido | ordine | 注文 |
| line item | Position | línea | voce | 明細 |
| product | Produkt | producto | prodotto | 商品 |
| customer | Kunde | cliente | cliente | 顧客 |
| quote | Angebot | presupuesto | preventivo | 見積書 |
| invoice | Rechnung | factura | fattura | 請求書 |
| shipment | Sendung | envío | spedizione | 発送 |
| due date | Fälligkeitsdatum | fecha de vencimiento | scadenza | 期限 |
| priority | Priorität | prioridad | priorità | 優先度 |
| reprint | Nachdruck | reimpresión | ristampa | 再印刷 |
| approve | genehmigen | aprobar | approvare | 承認 |
| reject | ablehnen | rechazar | rifiutare | 却下 |
| hold a job | Job zurückhalten | retener un trabajo | mettere un lavoro in sospeso | ジョブを保留 |
| job | Job | trabajo | lavoro | ジョブ |
| print | Druck | impresión | stampa | 印刷 |
| queue | Warteschlange | cola | coda | 待機列 |
| idle printer | Im Leerlauf | En espera | Inattiva | 待機中 |
| maintenance hold | Wartungssperre | Bloqueada por mantenimiento | Bloccata per manutenzione | メンテナンスのため保留中 |
| job on hold | Zurückgehalten | Retenido | In sospeso | 保留 |
| paused print | Pausiert | En pausa | In pausa | 一時停止中 |
| fleet | Druckerflotte | flota de impresoras | parco stampanti | プリンター一覧 |
| dispatch | Senden | Enviar | Invia | 送信 |
| alerts | Meldungen | Alertas | Avvisi | アラート |
| offline | Offline | Sin conexión | Offline | オフライン |

Keep the panel name **Dispatch Recovery** in English. A maintenance hold blocks the printer. It does not say that someone is servicing it. Use the same surface name in all clearance instructions. Temperature labels can use the usual word for the heated bed. Reserve Japanese 待機中 for an idle printer. For AMS sync, use German *Abgleich / abgleichen* and make it clear that ODIN reads the filament state from the printer.

Use neutral instructions in German, informal address in Spanish and Italian, and polite instructions in Japanese. Keep product names, plan names, hardware acronyms and material names unchanged. Use `materialLabel` for material codes. Keep the full force of every warning and describe what the action does.

## Adding a message

1. Append a descriptive key to all five JSON files. Keep the English text exact, including punctuation and spaces. Reuse a key only when it has the same meaning.
2. Get `t` from `useTranslation()`. Call it with a literal key and named values, for example `t('jobs.select', { name: displayName(job) })`. Translate the entire sentence. Keep server text and names intact. Translate status labels separately from stored values.
3. For plurals pass a numeric `count` to the base key, as in `t('nav.queue', { count })`. Add `_one`, `_many` and `_other` to every catalog so their keys match. Spanish and Italian use the many category for some large counts. Japanese uses only other. Keep the same placeholders in all forms.
4. For styled text, split the translated sentence on a single placeholder such as `{link}` and put the React element between the two parts. Render values as plain text. Never insert HTML.
5. Use `formatLocale` for browser-localized dates and numbers. It preserves the browser default for English. Keep server time zones and parsing rules intact. A time can include a weekday or date. Use a label that works with either form. For lists of names outside English, use `Intl.ListFormat(t.locale)`.
6. Update the key count in `FEATURES.md` and `RemainingInterfaceClaimAcceptance.test.tsx`. Run `npx vitest run src/i18n` from `frontend` and test the affected components. Check long labels in German and Italian at 360 and 1280 pixels.

The visible-text check allows theme and hardware names, Education, AMS, HMS, the priority prefix P, units (g, mm, °C and C), ID, the AMS range, version and count prefixes (v and x) and the close glyph. For Spools it also allows brand and material examples, code formats, units, paper sizes and file formats. For Jobs and Orders it allows carrier names, Square, SKU, SHA-256 and examples of order numbers, SKUs and store domains. Keep invoice PDFs, order tags, traceability documents, serial labels, email content and store payloads in their original form. Keep printed label content, export columns, user-defined fields and data values unchanged. The exact list and scanned files are in `translations.test.ts`.
