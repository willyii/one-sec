# RFC-0005: Mobile-First Reel Access & Delivery

- **Status**: Draft
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md), [RFC-0004](./0004-frictionless-mobile-ingestion.md)
- **Supersedes / Superseded by**: None

## 1. Summary

*(Placeholder RFC — TODO: align on details before approval.)*

Having to open a laptop to watch the compiled reel breaks the daily feedback loop of "feeling present." This RFC will design automatic, mobile-friendly delivery and access for incrementally updated reels (e.g., rolling "current month" or "latest" compilations) so the user can watch their progress anytime directly on their phone.

## 2. Problem & Goals

- Make the latest incrementally built reel immediately watchable on mobile without manual file transfer.
- Support rolling periodic outputs (e.g., `latest.mp4`, `2026-12.mp4`, `2026.mp4`) as new days are gradually added.
- Keep personal videos private and user-owned (no public video hosting).

## 3. Non-Goals

- Public social sharing feeds or multi-user streaming infrastructure.

## 4. Proposed Design

*(TODO: Evaluate and choose primary delivery target(s):*
- *Option A: Auto-import rendered reel into a dedicated Apple Photos album (e.g., `"one-sec Reels"`) synced via iCloud Photos.*
- *Option B: Write rolling `latest.mp4` directly into an iCloud Drive or Google Drive output folder accessible from phone Files/Drive.*
- *Option C: Push-notify or send rendered preview via a private personal channel/bot.)*

## 5. Open Questions

- [ ] Where is the most natural place to watch the reel on your phone: Apple Photos album, iCloud Drive / Files app, or Google Drive?
- [ ] Should the rolling reel overwrite a single `latest.mp4` or keep monthly snapshots (`YYYY-MM.mp4`) alongside it?
