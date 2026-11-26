# DESIGN.md | KAS RETRO

## 0. Locked Product Decisions (R-31 & Terminal Taste Dials)

- **Design Read**: Reading this as: Personal finance ledger and Telegram receipt archive web app for a solo VPS owner, in a 1980s Indonesian Paper Accounting Ledger + Retro Amber CRT dark mode style, dial ENERGY 2 / RHYTHM 2 / MOTION 1.
- **Terminal Taste Dials**:
  - **Density**: `7 / 10` (Ledger Dense with 4px/8px structural seams; scannable tabular rows and monthly slip without crowding touch targets below `44px`).
  - **Variance**: `5 / 10` (Offset Asymmetric Desk: primary Monthly Ledger Slip + Top Category Breakdown hero band, followed by Filter Strip and semantic Ledger Table, rather than 4 identical stat cards).
  - **Motion**: `1 / 10` (Functional hover/active press and focus outline only; zero perpetual shimmer, pulse, or float loops; full fallback under `prefers-reduced-motion: reduce`).

| Decision | Choice | One-Line Reason (R-31) |
| :--- | :--- | :--- |
| **Color System** | Warm 1980s paper ledger (`#F3EDE0`/`#FAF7F0`) + Vermilion stamp (`#A8321A`) in Light; Amber CRT (`#14120F`/`#1D1A15`) + P3 Amber (`#F0A030`) in Dark | Physical accounting books reduce daytime glare while phosphor amber CRT matches solo night-time VPS monitoring with zero generic blue-purple AI gradients. |
| **Typography** | `IBM Plex Serif` (headings/mastheads), `IBM Plex Sans` (UI controls/labels), `IBM Plex Mono` with `tabular-nums` (IDR amounts, timestamps, receipt lines) | Serif ledger titles anchor the 1980s bookkeeping identity, sans-serif keeps form controls legible at 14px+, and tabular monospace aligns Rupiah columns vertically. |
| **Layout** | Asymmetric `1.45fr 1fr` Spotlight Hero + Filter Strip + Container-Queried Table on Desktop; 2-col transitional Tablet; single-column + Bottom Dock on Mobile | Separates the primary monthly spending decision (budget health vs top leaks) from the chronological receipt ledger instead of using a generic 4-card template. |
| **Spacing & Shape** | `2px` architectural radius on cards/buttons/inputs, `0px` table cells, `4px` modals; double-rule headers (`3px double`) and dashed thermal-slip dividers | Sharp rectilinear geometry echoes ruled paper ledgers and dot-matrix receipts while avoiding uniform AI pill shapes (`R-11`). |
| **Elevation** | Flat bordered surfaces with hard mechanical offset shadow (`3px 3px 0`) strictly on primary CTAs, elevated receipt cards, and open modals | Crisp zero-blur mechanical shadows distinguish interactive stamps and active overlays without making the whole page float (`R-12`). |
| **Icons** | Custom sharp inline SVG glyphs (`stroke-width="1.8"`, `stroke-linecap="square"`, `stroke-linejoin="miter"`, `aria-hidden="true"`) | Matches the crisp mechanical ink aesthetic and removes OS emoji clutter and generic thin-stroke rounded icon tells (`R-04`). |
| **Cards & Feeds** | Real SQLite-backed monthly slip, category progress bars, receipt archive cards, and ledger rows only; zero fabricated metrics | Empty first-run state shows `Rp 0` and concrete Telegram/manual onboarding instructions so numbers are always verifiable (`R-17`, `R-38`). |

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
| `--border-strong` | `#3A332A` | `#D8B884` | Double rules, mechanical shadows, active frames | Light: `11.64:1` / Dark: `9.17:1` on surface |
| `--border-subtle` | `#8C8273` | `#7A6C57` | Grid rules, input borders, dashed dividers | Light: `3.53:1` / Dark: `3.39:1` on surface |
| `--accent` | `#A8321A` | `#F0A030` | Primary CTAs, active nav, focus rings | Light: `6.26:1` / Dark: `8.07:1` on surface |
| `--accent-ink` | `#FAF7F0` | `#14120F` | Text inside `--accent` buttons | Light: `6.26:1` / Dark: `8.70:1` |
| `--pos` / `--pos-bg` | `#1B5E3A` / `#E1EFE6` | `#6EE09B` / `#172E21` | Confirmed status, under-budget health | Light: `6.53:1` / Dark: `8.83:1` on badge bg |
| `--neg` / `--neg-bg` | `#A82419` / `#F7E2DF` | `#FF7E6B` / `#341A17` | Validation errors, over-budget, delete | Light: `5.76:1` / Dark: `6.47:1` on badge bg |
| `--warn` / `--warn-bg` | `#7A4F00` / `#F5E9CC` | `#F5C451` / `#312611` | Needs review OCR stamp, near-limit budget | Light: `5.91:1` / Dark: `9.11:1` on badge bg |

---

## 3. Typography Rules

- **Display / Section Headings**: `'IBM Plex Serif', Georgia, 'Times New Roman', serif`, bold (`700`), crisp tight measure (`-0.01em`), never excessive uppercase wide-tracking.
- **UI Body & Labels**: `'IBM Plex Sans', system-ui, -apple-system, 'Segoe UI', sans-serif`, base `15px`–`16px`, line-height `1.5`.
- **Telemetry & Monetary Values**: `'IBM Plex Mono', Consolas, 'Courier New', monospace`, mandatory `font-variant-numeric: tabular-nums` on every Rupiah amount, receipt index, date/time stamp, and budget percentage.
- **Zero Render-Blocking Head Scripts**: Fonts load via standard `<link rel="stylesheet">` with `display=swap`.

---

## 4. Elevation, Depth & Shapes

- **Border Radii**: `2px` for panels, inputs, buttons, and status stamps; `0px` for ledger table cells; `4px` for `<dialog>` modals. Zero pill-shaped buttons or tags (`R-11`).
- **Hard Mechanical Shadow**: `3px 3px 0 var(--border-strong)` reserved strictly for primary action buttons, receipt archive cards, and modal dialogs (`R-12`). Hover translates `(-1px, -1px)` with `4px 4px 0`; active press depresses `(2px, 2px)` with `1px 1px 0`.
- **Zero Blur / Glow**: No glassmorphism (`backdrop-filter: blur`) and no neon glow halos (`R-10`, `R-13`).

---

## 5. Components & Interaction States

Every interactive control satisfies `R-32`, `R-39`, and `validate-input-after-interaction`:
- **Cursor**: `cursor: pointer` set once in the base CSS layer for native interactive controls; `cursor: not-allowed` on `:disabled` / `[aria-disabled="true"]`.
- **Focus Indicator**: `2px solid var(--accent)` with `outline-offset: 2px` via `:focus-visible` across both themes.
- **Form Validation**: Format hints live ABOVE inputs. Errors stay hidden until user interaction (`:user-invalid` or `.user-invalid-fallback` synced with `aria-invalid` and `aria-describedby` + polite live region).
- **Data States (`R-27`)**:
  - **Loading**: Explicit status message (`Memuat catatan buku kas...`) + sized skeletal placeholder rows matching table height.
  - **Empty (First Run vs Filtered)**: Distinct copy explaining why it is empty plus concrete action (`+ Upload Foto Struk` / `+ Catat Manual` or `Reset Filter`).
  - **Error**: Explains failure cause plus `Coba Lagi` button.
- **Modals (`light-dismiss-a-dialog` + `prevent-page-scroll-under-modal-dialog`)**: Native `<dialog closedby="any">` opened with `showModal()`, visible close button, Safari click-outside fallback, `overscroll-behavior: contain` on both `dialog:modal` and `dialog::backdrop` (`overflow: hidden`).

---

## 6. Layout & Responsive Breakpoints

1. **Mobile (`< 640px`, tested at `390x844`)**:
   - Single-column reflow; top masthead compresses to brand, month switcher, and quick theme/logout controls.
   - Fixed compact Bottom Dock (`4` items: `Buku Kas`, `Struk`, `Tren`, `Atur`), minimum `48px` height, `env(safe-area-inset-bottom)` reserved via main `padding-bottom`.
   - All buttons and inputs `>= 44px` min height with `>= 8px` separation; `touch-action: manipulation`.
   - Table transforms inside `.table-wrapper` via `@container (width < 680px)` into stacked ledger voucher cards with CSS-injected `::before` labels (`responsive-table`).
2. **Tablet (`640px` to `1023px`, tested at `768x1024`)**:
   - Top horizontal navigation tabs appear; bottom dock hidden.
   - Asymmetric spotlight hero adapts cleanly without cramping; filter controls wrap into a balanced 2x3 grid.
3. **Desktop (`>= 1024px`, tested at `1280x800`)**:
   - Full `1.45fr 1fr` Spotlight Hero Band above the fold (`minmax(0, 1fr)` prevents grid blowout), horizontal filter toolbar, and sticky-header semantic ledger table.

---

## 7. Explicit Anti-Patterns (Forbidden)

- Zero em dashes (U+2014) anywhere in UI copy, documentation, or code (`R-02`).
- Zero OS emojis (`📊`, `💰`, `🚀`, `✅`) in headings, buttons, badges, or code comments (`R-04`).
- Zero purple-blue gradients, radial orbs, glassmorphism stacks, or perpetual pulse/bounce animations (`R-01`, `R-10`, `R-19`).
- Zero fabricated numbers, dummy transactions, or unverified claims (`R-17`, `R-36`, `R-38`).
- Zero horizontal scroll (`scrollWidth <= innerWidth`) at `390px`, `768px`, `1280px`, and 200% zoom (`R-03`).
