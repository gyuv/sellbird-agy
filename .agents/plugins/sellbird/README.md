# Sellbird Plugin for Antigravity

Bundle of Antigravity skills, subagents, and operational guardrails for running [Sellbird](https://github.com/gyuv/sellbird-agy) inside Antigravity CLI (`agy`), Antigravity IDE, and the Antigravity App.

## Prerequisites

1. Install Sellbird in a Python 3.11+ virtual environment:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate && pip install -e .
   ```
2. Connect Sellbird's local MCP server to Antigravity CLI:
   ```bash
   sellbird connect agy
   ```
3. Start the dashboard in another terminal when using interactive MCP tools:
   ```bash
   sellbird dashboard
   ```

## What's Included

- **Skills**
  - `/sellbird-setup` — Guided setup, dependency checks, training, and `agy` brain verification.
  - `/sellbird-outbox-review` — Verify draft email claims against prospect websites before human approval.
  - `/sellbird-offer-workshop` — Craft the first-email free offer with `offer_suggest`, `offer_preview`, and `offer_propose`.
  - `/sellbird-prospect-ops` — Confirm signals, estimate discovery spend, inspect cohorts, and check warmup/DNS readiness.
  - `/sellbird-social-and-mentions` — Triage brand mentions and draft social posts without auto-posting.
- **Agents**
  - `sellbird-outbox-reviewer` — Verifies site-fact claims in pending Outbox drafts.
  - `sellbird-scout-analyst` — Analyzes signals, cohorts, and pipeline conversion bottlenecks.
- **Rules**
  - `rules/AGENTS.md` — Enforces approval boundaries, token secrecy, untrusted-input isolation, and privacy rules.
