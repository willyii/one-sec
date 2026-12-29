# RFCs (Request for Comments)

Design documents for `one-sec`. Every significant architectural decision, new core module, or interface change starts here before code is written.

## Lifecycle

| Status | Meaning |
| :--- | :--- |
| `Draft` | Under discussion and refinement. **Do not implement yet.** |
| `Approved` | Signed off by the repository owner. Ready for implementation. |
| `Implemented` | Shipped in code and verified against acceptance criteria. |
| `Superseded` | Replaced by a newer RFC (link the replacement in the header). |
| `Rejected` | Explicitly decided against; kept for historical context. |

## Conventions

- File naming: `NNNN-short-kebab-title.md` (zero-padded 4-digit sequence starting at `0001`).
- Start from [0000-template.md](./0000-template.md).
- Keep RFCs lightweight and concrete — aim for 1–2 pages focused on interfaces, trade-offs, non-goals, and verifiable acceptance criteria.
- **No number collisions (append-only numbering)**: Always check `rfcs/` immediately before creating a new file. If a number is already occupied (e.g., by another concurrent conversation), never overwrite or collide — append using the next unused sequential number.
- **Splitting large RFCs**: An RFC may be split into multiple smaller, incremental RFCs. Keep the original RFC as the decision/umbrella record with links to the new child RFCs (appended at the end of `rfcs/`), and explicitly note the split for any downstream RFCs that depend on it.
- **Explicit hard dependencies**: Record blocking prerequisite RFCs in the `Depends on` header (and the `Depends On` column below). Do not add a separate `Blocked` status — readiness is derived from whether all hard prerequisites are `Implemented`.

## RFC Index

> **Append-only numbering**: Files remain flat in `rfcs/NNNN-*.md` with sequential IDs, grouped below by milestone/theme for readability. Next unused RFC number: `0006`.

### Template

| RFC | Title | Status | Depends On | Created | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [0000](./0000-template.md) | RFC Template | Template | — | 2026-12-28 | 2026-12-28 |

### v0.1 — Core Local Pipeline

| RFC | Title | Status | Depends On | Created | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [0001](./0001-core-architecture-and-local-pipeline.md) | Core Architecture & Local 1-Second Pipeline | Implemented | — | 2026-12-28 | 2026-12-28 |
| [0002](./0002-token-efficient-selection.md) | Token-Efficient AI Selection (Short-Clip Fast Path & Contact Sheets) | Implemented | 0001 | 2026-12-28 | 2026-12-28 |

### Upcoming / Planned

| RFC | Title | Status | Depends On | Created | Updated |
| :--- | :--- | :--- | :--- | :--- | :--- |
| [0003](./0003-flexible-clip-duration.md) | Flexible Per-Clip Duration (Hybrid Fixed & Adaptive 1s–3s) | Implemented | 0001, 0002 | 2026-12-28 | 2026-12-28 |
| [0004](./0004-frictionless-mobile-ingestion.md) | Frictionless Mobile Video Ingestion (iCloud Drive Backbone & Pluggable Adapters) | Implemented | 0001 | 2026-12-28 | 2026-12-28 |
| [0005](./0005-mobile-reel-access-and-delivery.md) | Monthly & Yearly (YTD) Mobile Reel Delivery (iCloud Drive) | Implemented | 0001, 0004 | 2026-12-28 | 2026-12-28 |
