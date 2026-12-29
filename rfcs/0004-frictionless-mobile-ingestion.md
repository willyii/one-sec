# RFC-0004: Frictionless Mobile Video Ingestion

- **Status**: Draft
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md)
- **Supersedes / Superseded by**: None

## 1. Summary

*(Placeholder RFC — TODO: align on details before approval.)*

Daily videos are captured on a phone, so manually exporting and copying files to a laptop creates high habit friction. This RFC will design a pluggable, low-friction mobile ingestion workflow so newly recorded clips flow automatically into `one-sec` with minimal or zero manual file management.

## 2. Problem & Goals

- Eliminate manual phone-to-laptop file transfer for daily habit sustainability.
- Preserve original capture timestamps (avoiding export-time metadata loss) and optional user captions/notes.
- Support gradual, incremental daily additions without re-downloading or re-processing existing clips.

## 3. Non-Goals

- Building a native iOS/Android camera app from scratch.

## 4. Proposed Design

*(TODO: Evaluate and choose primary ingestion adapter(s):*
- *Option A: Apple Photos dedicated album sync (e.g., `osxphotos` reading a `"one-sec"` album + caption -> `note`).*
- *Option B: iCloud Drive synced folder + 1-tap iOS Shortcut.*
- *Option C: Google Drive `inbox/` folder sync (cross-platform / cloud-runnable).*
- *Option D: Lightweight scheduled daemon / cron automation.)*

## 5. Open Questions

- [ ] Which primary phone-to-pipeline source should be implemented first: Apple Photos album (`osxphotos`), iCloud Drive folder, or Google Drive?
- [ ] Should ingestion run on-demand via `one-sec sync`, on a local macOS schedule (`launchd`), or in the cloud?
