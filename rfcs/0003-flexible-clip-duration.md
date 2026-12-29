# RFC-0003: Flexible Per-Clip Duration (1s–3s)

- **Status**: Draft
- **Author**: WillYii / Agent
- **Created**: 2026-12-28
- **Updated**: 2026-12-28
- **Depends on**: [RFC-0001](./0001-core-architecture-and-local-pipeline.md)
- **Supersedes / Superseded by**: None

## 1. Summary

*(Placeholder RFC — TODO: align on details before approval.)*

A strict `1.0s` cut can sometimes feel too abrupt to register what is happening in a scene. This RFC will design flexible clip durations (e.g., `1.0s`–`3.0s`), allowing either a configurable global default, manual per-day overrides, or AI-adaptive duration selection so each moment has enough breathing room to convey context.

## 2. Problem & Goals

- Allow clips longer than `1.0s` (e.g., `2.0s` or `3.0s`) when a moment needs slightly more time to register.
- Keep pacing cohesive across the reel without turning a monthly recap into an overly long video.
- Preserve backwards compatibility with existing `manifest.json` `duration_sec` fields and segment caching.

## 3. Non-Goals

- Full multi-clip montage editing or complex transitions.

## 4. Proposed Design

*(TODO: Define CLI flags such as `--clip-duration` / `--min-duration` / `--max-duration`, AI prompt schema updates if AI picks duration dynamically, and audio fade/pacing adjustments.)*

## 5. Open Questions

- [ ] Should clip duration be a fixed user setting (e.g., `--clip-duration 2.0`), AI-chosen within a range (e.g., `1.0s–3.0s` based on scene content), or both?
- [ ] How should `RFC-0002`'s `--short-threshold` interact with longer target clip durations?
