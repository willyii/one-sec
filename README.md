# one-sec

> A personal, subscription-free "1 second everyday" video journal — designed to stay present and own every clip.

**Status:** Pre-v0.1 (Design & RFC Phase) · **Workflow:** RFC-first ([`rfcs/`](./rfcs/README.md), [`AGENTS.md`](./AGENTS.md))

## Vision

Record a 1-second moment every day and stitch them into a continuous visual journal — without subscription lock-in, watermarks, or proprietary cloud silos.

The exact product form (e.g., local CLI/pipeline, Google Drive-driven automation, agent workflow, or lightweight client) will be explored and locked in through our RFC process before implementation begins.

## Development Workflow

This project follows an RFC-driven workflow adapted from `nano-harness`:

1. **Draft an RFC** in `rfcs/` using [`.agents/skills/draft-rfc/SKILL.md`](./.agents/skills/draft-rfc/SKILL.md) and [`rfcs/0000-template.md`](./rfcs/0000-template.md).
2. **Review & Approve** (`Status: Approved`) before writing implementation code.
3. **Implement & Verify** using [`.agents/skills/implement-rfc/SKILL.md`](./.agents/skills/implement-rfc/SKILL.md).

See [`AGENTS.md`](./AGENTS.md) and [`rfcs/README.md`](./rfcs/README.md) for the full workflow and rules.
