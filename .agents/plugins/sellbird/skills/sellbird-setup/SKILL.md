---
name: sellbird-setup
description: >-
  Guide the user through installing, configuring, and verifying Sellbird for
  Antigravity CLI (agy). Use when the user asks to set up Sellbird, fix a
  broken setup, verify brain connectivity, or check what configuration steps
  remain.
---

# Sellbird Setup (Antigravity CLI)

Walk the user through setting up Sellbird step by step, asking one thing at a time.

## 1. Silent Health Check

Inspect the workspace state first without dumping a wall of text:

1. Virtual environment: check `.venv/` exists and `sellbird` is importable (`.venv/bin/python -c "import sellbird"`).
2. Antigravity CLI: verify `agy` is on `PATH` and run `sellbird status --check` to confirm isolation flags pass.
3. Credentials: check `.env` exists and has a configured email provider (`GMAIL_CLIENT_ID`, `SMTP_HOST`, `M365_CLIENT_ID`, or `INSTANTLY_API_KEY`) and preferably an email verifier (`REOON_API_KEY`, `ZEROBOUNCE_API_KEY`, or `HUNTER_API_KEY`).
4. Product config: check `sellbird.local.yaml` (or `sellbird.yaml`) has real product/ICP values (not `"Your Company"`).
5. Database & MCP: check `data/sellbird.db` exists and whether `sellbird` is registered in `~/.gemini/config/mcp_config.json` (`sellbird connect agy`).

## 2. Guided Setup Steps

Only guide the user through the steps that are incomplete:

1. **Dependencies** (if missing):
   ```bash
   python3 -m venv .venv && source .venv/bin/activate && pip install -e .
   python -m playwright install chromium
   ```
2. **Environment keys** (if `.env` missing or empty):
   Copy `.env.example` to `.env` and ask the user to edit `.env` directly (never ask them to paste secrets in chat). Recommend Gmail/Workspace (`sellbird gmail auth`) or SMTP, plus Reoon (`REOON_API_KEY`) for address verification.
3. **Warmup**:
   Run `sellbird trulyinbox`. If not connected and not marked `other`, explain warmup (2–4 weeks) and recommend TrulyInbox via `sellbird recommended`.
4. **Product training**:
   Run `sellbird train https://their-company.com` (writes `sellbird.local.yaml`, `skills/product_knowledge.md`, `skills/competitive_intel.md`). Then run `/sellbird-offer-workshop` to craft the first-email offer.
5. **Confirm signals**:
   Direct them to `sellbird dashboard` → Set up → Signals, or `sellbird signals --confirm free`.
6. **Connect Antigravity CLI MCP**:
   Ask the user to run `sellbird connect agy` (shows a diff and backs up `~/.gemini/config/mcp_config.json` before modifying it).
7. **Start**:
   Run `sellbird dashboard` and `sellbird run`.
