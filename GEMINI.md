# Mahika (kas-retro) Project Rules

## Product & Visual Locks
- Brand identity is **Mahika** (modern executive personal finance), NOT 1980s retro.
- Primary theme is **Mahika Signature** (Navy `#293568` & Amber Gold `#E8AB47`, 100% solid surfaces with zero gradients) alongside 8 additional soft palettes (9 total, Dark & Light).
- Overview uses **Hero Card Opsi 09** (Luxury Financial Pass with ticket-tear notches inheriting `var(--bg)`, flowing gold sparkline, expandable cycle drawer, daily quota bar, and barcode scan trigger).
- Never re-introduce "Arsip Foto Struk", "+ Scan Struk" on Tab Dompet, or automatic pop-ups on transaction forms. Keep the usage guide manual-only inside Settings.

## Backend, Data & AI Invariants
- Payday Cycle defaults to `cycle_start_day = 25` (`1..28` configurable in `settings`) and filters all summaries, transactions, budgets, 6-cycle cashflow, daily quota, CSV export, and Telegram `/bulan` + `/rekap` by `substr(occurred_at, 1, 10)`.
- Receipt photos (Telegram bot & `/api/scan-receipt`) and bank statement PDFs (`/api/import/parse-statement`) MUST be processed strictly in memory with zero permanent disk writes in `data/receipts/`. Keep the `receipt_path` DB column intact (empty `""` for new rows) for non-breaking compatibility.
- Public static routes (`/assets/*`, `/favicon.ico`, `/manifest.json`) must stay accessible without authentication with strict path-traversal protection.
- Gemini OCR & PDF parser must use staged auto-retry (`2s, 4s, 6s`) + `GEMINI_FALLBACK_MODEL` (`gemini-2.5-flash`) on `503`/`429`/timeout.
- In encrypted PDF tests, generate a real encrypted PDF via `pypdf.PdfWriter.encrypt()` whenever `pypdf` is installed (synthetic truncated PDF bytes fail `startxref` under `pypdf 7.x`).
