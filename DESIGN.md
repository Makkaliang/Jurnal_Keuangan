# DESIGN.md | Mahika Dashboard Keuangan Pribadi

## 0. Locked Product Decisions

- **Design Read**: Executive personal finance web app, multi-wallet ledger, Telegram receipt logger, and AI bank-statement PDF importer for a solo VPS owner, crafted in a calm, high-contrast **Mahika Signature** (Navy & Amber Gold) solid-surface style with zero gradients and zero retro gimmicks.
- **Core Product Architecture**:
  - **9 Studio Warna Palettes (18 Views)**: `Mahika Signature` (default primary), `Nordic Sage`, `Dusk Slate`, `Mocha Velvet`, `Dusty Lavender`, `Oceanic Mist`, `Matcha & Clay`, `Rosewood Pearl`, and `Midnight Denim`, each calibrated for **Soft Dark** and **Soft Light**.
  - **Payday Cycle**: Default `cycle_start_day = 25` (`1..28` configurable in Settings), driving Overview, Ledger, Budgets, 6-Cycle Cashflow, Daily Safe Quota, CSV Export, and Telegram `/bulan` + `/rekap`.
  - **No-Disk Receipt & PDF Policy**: Receipt photos and bank statement PDFs are processed strictly in memory; no receipt archive gallery or permanent photo files in `data/receipts/`.
  - **Manual-Only User Guide**: Usage guide lives strictly behind a manual button in Settings (`#guideModal`); never show auto-popups or banners inside transaction input forms.

| Decision | Choice | One-Line Reason |
| :--- | :--- | :--- |
| **Color System** | 100% solid surfaces (zero gradients). Signature Soft Dark: Navy `#0F172A`/`#18233C`, Hero `#293568`, Gold `#E8AB47`; Soft Light: Warm Ivory `#F8F4EC`/`#FFFDF9`, Hero `#293568`, Ochre `#C98A2C` | Matches the official Mahika wallet-M logo assets across both modes while maintaining WCAG AA contrast without AI purple-gradient slop. |
| **Typography** | `Plus Jakarta Sans` (UI & headings) + `JetBrains Mono` with `tabular-nums` (IDR balances, dates, quota figures) | Keeps Indonesian UI copy clean and modern while aligning Rupiah numerals vertically. |
| **Hero Card** | **Opsi 09 (Luxury Financial Pass)**: Navy top band + flowing gold 6-cycle sparkline with pulsing emerald dot + ticket-tear notches inheriting `var(--bg)` + expandable 3-column stub + daily quota bar + barcode AI scan button | Anchors total net balance, cycle range, daily safe spend, and quick AI scan in a single signature focal card. |
| **Brand Assets** | Official adaptive dark/light PNGs served publicly at `/assets/*`, `/favicon.ico`, and `/manifest.json` (`logo-master*` on Login PIN, `logo-mark*` on Mobile Header, `logo-horizontal*` on Desktop Sidebar) | Guarantees crisp branding on the Login gate, browser tabs, and mobile Home Screen without auth blocks. |
| **Navigation** | Desktop `264px` fixed sidebar (`Beranda`, `Mutasi`, `Anggaran`, `Dompet`); Mobile 5-slot floating dock with center `+` FAB | Keeps primary flows one tap away on phones and scannable on desktop without crowding. |
| **Icons** | Custom inline SVG icons with uniform stroke/round geometry and `aria-hidden="true"`; zero decorative OS emojis | Eliminates visual noise and cross-platform emoji inconsistency. |
| **Motion** | Purposeful transitions (`transform`, `opacity`, SVG `stroke-dashoffset` sparkline, balance count-up on value change, barcode laser on scan tap); zero page-fade blink on drawer/sparkline toggles; strict `prefers-reduced-motion` fallback | Adds tactile life to key financial moments without distracting from active figures. |

---

## 1. Mahika Signature Color Tokens (100% Solid)

| Token | Soft Dark | Soft Light | Functional Role |
| :--- | :--- | :--- | :--- |
| `--bg` | `#0F172A` | `#F8F4EC` | Page canvas & Hero Card ticket-tear notch cutout |
| `--surface` | `#18233C` | `#FFFDF9` | Cards, Hero stub, modals, sidebar, dock |
| `--elevated` | `#202E4F` | `#F1EAD9` | Recessed inputs, filter chips, drawer panels |
| `--border` | `#28375A` | `#E8DEC8` | Hairlines, ticket perforation divider, outlines |
| `--hero` | `#293568` | `#293568` | Hero Card top band, active nav, primary dark container |
| `--hero-sub` | `#1E2852` | `#1E2852` | Nested pills & sparkline frame inside Hero top band |
| `--accent` | `#E8AB47` | `#C98A2C` | Primary CTA fill, flowing gold sparkline, active focus ring |
| `--accent-text` | `#141B2D` | `#17223B` | High-contrast ink on `--accent` buttons (`>= 4.5:1` WCAG AA) |
| `--highlight` | `#F6E4C3` | `#F6E4C3` | Soft gold highlights & Hero delta pill text |
| `--text` | `#F4F1EA` | `#17223B` | Primary typography on `--surface` |
| `--muted` | `#A7B4CE` | `#5C6784` | Secondary labels & metadata |
| `--income` | `#6EE7B7` | `#2F855A` | Positive cashflow & investment values on cards |
| `--expense` | `#F28B82` | `#C85A53` | Outflows, overbudget alerts, destructive actions |
| `--hero-income` | `#6EE7B7` | `#6EE7B7` | Legible positive indicators inside dark `--hero` in BOTH modes |
| `--hero-expense` | `#F28B82` | `#F28B82` | Legible negative indicators inside dark `--hero` in BOTH modes |

---

## 2. Responsive & QA Contracts

- **Mobile (`<= 767px`)**: Hide `.brand-sub` header subtitle so period selector pill (`Des 2026`), refresh, and settings icons never collide; keep `.main-content` top padding `>= 22px` and `scroll-padding-top: 76px` so tab headings (`Daftar Dompet & Rekening`, `Buku Mutasi`) never clip beneath the sticky header.
- **KPI Grid Adaptation**: When `needs_review_count === 0`, omit the review card completely and switch to `.kpi-grid-3` (3 equal columns on desktop; 2+1 full-span balanced layout on mobile).
- **CSS Invariants**: Always retain `[hidden] { display: none !important; }` and verify positioned modifiers (e.g. `.auth-card .auth-theme-toggle`) win over base icon utility classes.
- **Visual QA Gate**: Render authenticated & unauthenticated states in headless Chromium/Edge across Mobile & Desktop in both Soft Dark and Soft Light before deploying changes.
