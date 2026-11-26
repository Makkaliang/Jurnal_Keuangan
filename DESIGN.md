# DESIGN.md | KAS RETRO

## 0. Locked Product Decisions (R-31 & Terminal Taste Dials)

- **Design Read**: Reading this as: Personal finance ledger and Telegram receipt archive web app for a solo VPS owner, in a 1980s Indonesian Paper Accounting Ledger + Retro Amber CRT dark mode style, dial ENERGY 2 / RHYTHM 2 / MOTION 1.
- **Terminal Taste Dials**:
  - **Density**: `8 / 10` (Cockpit Dense with 4px/8px seams; unified 3-column summary strip and 5-column ledger table maximize scannable rows above the fold while holding `>= 44px` touch targets on mobile/coarse pointers).
  - **Variance**: `5 / 10` (Columnar Bookkeeping Desk: single cohesive "Pita Neraca Bulanan" summary strip, single-row toolbar with progressive `<details>` filters, and 5-column ledger table, rather than oversized hero blocks or 4 identical stat cards).
  - **Motion**: `1 / 10` (Functional hover/active press and focus outline only; zero perpetual shimmer, pulse, or float loops; full fallback under `prefers-reduced-motion: reduce`).

| Decision | Choice | One-Line Reason (R-31) |
| :--- | :--- | :--- |
| **Color System** | Warm 1980s paper ledger (`#F3EDE0`/`#FAF7F0`) + Vermilion stamp (`#A8321A`) in Light; Amber CRT (`#14120F`/`#1D1A15`) + P3 Amber (`#F0A030`) in Dark | Physical accounting books reduce daytime glare while phosphor amber CRT matches solo night-time VPS monitoring with zero generic blue-purple AI gradients. |
| **Typography** | `IBM Plex Serif` (headings/mastheads), `IBM Plex Sans` (UI controls/labels), `IBM Plex Mono` with `tabular-nums` (IDR amounts, timestamps, receipt slips) | Serif ledger titles anchor the 1980s bookkeeping identity, sans-serif keeps form controls legible, and tabular monospace aligns Rupiah columns vertically. |
| **Layout** | Compact `54px` masthead with underline nav + 3-column "Pita Neraca Bulanan" summary strip + slim toolbar with `<details>` secondary filters + 5-column ledger | Puts the real transaction rows immediately above the fold on desktop and collapses cleanly into 3-band voucher slips on mobile (`content-first-noise-reduction`). |
| **Spacing & Shape** | `2px` architectural radius on cards/buttons/inputs, `0px` table cells, `4px` modals; `3px solid var(--accent)` top ledger binding and 10-segment budget register bar | Sharp rectilinear geometry echoes ruled accounting books and mechanical calculators while avoiding uniform AI pill shapes (`R-11`). |
| **Elevation** | Flat bordered surfaces with hard mechanical offset shadow (`3px 3px 0`) strictly on primary `+ Catat` CTA, receipt cards, and open modals | Crisp zero-blur mechanical shadows reserve elevation for primary actions and overlays so `+ Catat` remains the single clear accent (`R-12`, Part 3). |
| **Icons** | Custom sharp inline SVG glyphs (`stroke-width="1.8"`, `stroke-linecap="square"`, `stroke-linejoin="miter"`, `aria-hidden="true"`) | Matches the crisp mechanical ink aesthetic and eliminates OS emoji clutter and generic thin-stroke rounded icon tells (`R-04`). |
| **Cards & Feeds** | Real SQLite-backed monthly strip, category proportions, receipt archive cards, and ledger rows only; zero fabricated metrics | Empty first-run state shows `Rp 0` and concrete Telegram/manual onboarding instructions so numbers are always verifiable (`R-17`, `R-38`). |

---

## 1. Visual Theme & Atmosphere

**KAS RETRO** feels like an Indonesian 1980s bookkeeping desk paired with a monochrome-amber phosphor terminal at night:
- **Light Mode (Buku Kas 1980)**: Warm aged ledger paper (`#F3EDE0`), crisp cream voucher sheets (`#FAF7F0`), carbon-ink typography (`#1F1B16`), and vermilion rubber-stamp accents (`#A8321A`).
- **Dark Mode (Retro Amber CRT)**: Deep warm charcoal phosphor casing (`#14120F`), recessed monitor glass (`#1D1A15`), warm amber-cream text (`#F5E6C8`), and glowing-free P3 amber highlights (`#F0A030`).

---

## 2. Color Palette & Functional Roles (WCAG AA Verified)

All color pairings below were computed with the WCAG 2.x relative luminance formula (`0` failures across all 38 surface/text/border pairs). Implemented via CSS `light-dark()` controlled by `<meta name="color-scheme" content="light dark">`.

| Token | Light Mode | Dark Mode | Functional Role | Verified Contrast Highlights |
| :--- | :--- | :--- | :--- | :--- |
| `--bg-canvas` | `#F3EDE0` | `#14120F` | Page desk background | Base canvas |
| `--bg-surface` | `#FAF7F0` | `#1D1A15` | Ledger panels, table, modals | Elevated voucher sheet |
| `--bg-elevated` | `#EFE7D6` | `#28231C` | Table headers, filter bars, recessed slips | Secondary container |
| `--text-primary` | `#1F1B16` | `#F5E6C8` | Headings, IDR amounts, primary copy | Light: `16.00:1` / Dark: `14.07:1` on surface |
| `--text-muted` | `#595146` | `#B9A88D` | Timestamps, hints, secondary labels | Light: `7.30:1` / Dark: `7.47:1` on surface |
| `--border-strong` | `#3A332A` | `#D8B884` | Ledger rules, mechanical shadows, active frames | Light: `11.64:1` / Dark: `9.17:1` on surface |
| `--border-subtle` | `#8C8273` | `#7A6C57` | Grid rules, input borders, dashed dividers | Light: `3.53:1` / Dark: `3.39:1` on surface |
| `--accent` | `#A8321A` | `#F0A030` | Primary `+ Catat` CTA, active underline, focus rings | Light: `6.26:1` / Dark: `8.07:1` on surface |
| `--accent-ink` | `#FAF7F0` | `#14120F` | Text inside `--accent` buttons | Light: `6.26:1` / Dark: `8.70:1` |
| `--pos` / `--pos-bg` | `#1B5E3A` / `#E1EFE6` | `#6EE09B` / `#172E21` | Confirmed status, under-budget health | Light: `6.53:1` / Dark: `8.83:1` on badge bg |
| `--neg` / `--neg-bg` | `#A82419` / `#F7E2DF` | `#FF7E6B` / `#341A17` | Validation errors, over-budget, delete | Light: `5.76:1` / Dark: `6.47:1` on badge bg |
| `--warn` / `--warn-bg` | `#7A4F00` / `#F5E9CC` | `#F5C451` / `#312611` | Needs review OCR stamp, near-limit budget | Light: `5.91:1` / Dark: `9.11:1` on badge bg |

---

## 3. Typography, Elevation & Interaction States

- **Display / Headings**: `'IBM Plex Serif', Georgia, 'Times New Roman', serif`, bold (`700`), crisp tight measure (`-0.01em`).
- **UI Body & Controls**: `'IBM Plex Sans', system-ui, -apple-system, 'Segoe UI', sans-serif`, base `15px`–`16px`, line-height `1.45`.
- **Telemetry & Monetary Values**: `'IBM Plex Mono', Consolas, 'Courier New', monospace`, mandatory `font-variant-numeric: tabular-nums`.
- **Radii & Shadows**: `2px` on cards/buttons/inputs, `0px` on table cells, `4px` on `<dialog>` modals. Hard mechanical shadow (`3px 3px 0 var(--border-strong)`) reserved strictly for primary CTAs, receipt cards, and open modals.
- **Cursor, Focus & Validation**: Base-layer `cursor: pointer` (`R-39`); `2px solid var(--accent)` `:focus-visible`; format hints above inputs; deferred `:user-invalid` + `aria-invalid` + polite live region announcements; explicit Loading, Error, First-Run Empty, and Filtered-Empty states (`R-27`).
- **Modals**: Native `<dialog closedby="any">` via `showModal()` with Safari click-outside fallback and `overscroll-behavior: contain` on both `dialog:modal` and `dialog::backdrop`.

---

## 4. Layout & Responsive Breakpoints

1. **Mobile (`< 640px`, tested at `360x800` and `390x844`)**:
   - Non-sticky 2-row masthead (`<= 108px`); fixed `54px` Bottom Dock (`< 7%` of viewport) reserving `env(safe-area-inset-bottom)`.
   - Summary strip stacks into 3 tight horizontal bands; ledger table transforms via `@container (width < 680px)` into compact 3-band voucher slips (`~140px` tall).
   - All buttons, selects, and inputs `>= 44px` height/width with `>= 8px` gaps; `touch-action: manipulation`.
2. **Tablet (`640px` to `1023px`, tested at `768x1024`)**:
   - Single-row top nav (`54px`) + 2-column summary strip (Total + Budget on top, Pos Terbesar spanning full width below).
3. **Desktop (`>= 1024px`, tested at `1280x800`)**:
   - Single `54px` masthead, `<= 165px` 3-column summary strip, single-row toolbar with `<details>` secondary filters, and 5-column sticky-header ledger table immediately visible above the fold.

---

## 5. Explicit Anti-Patterns (Forbidden)

- Zero em dashes (U+2014) anywhere in UI copy, documentation, or code (`R-02`).
- Zero OS emojis in headings, buttons, badges, or code comments (`R-04`).
- Zero purple-blue gradients, radial orbs, glassmorphism stacks, or perpetual pulse/bounce animations (`R-01`, `R-10`, `R-19`).
- Zero fabricated numbers, dummy transactions, or unverified claims (`R-17`, `R-36`, `R-38`).
- Zero horizontal page overflow (`scrollWidth <= innerWidth`) at `360px`, `390px`, `768px`, `1280px`, and 200% zoom (`R-03`).
