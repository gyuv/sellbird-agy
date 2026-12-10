---
name: sellbird-prospect-ops
description: >-
  Manage Sellbird signals, discovery cost estimates, prospect cohorts, domain
  warmup checks, DNS email records, and CSV exports. Use when the user asks
  about finding businesses, confirming signals, checking deliverability, or
  exporting leads.
---

# Sellbird Prospecting, Signals & Deliverability

## Signal Confirmation

1. Sellbird's 29 signals start as `proposed`. Nothing is collected until the user confirms them.
2. List signals with `sellbird signals` (or MCP tools) and help the user choose:
   - Free website/hiring/tech-stack signals: `sellbird signals --confirm free`
   - Paid search/maps rank signals: `sellbird signals --confirm SERP_RANK,MAPS_RANK` (remind the user about credit usage).

## Discovery (Always Estimate First)

1. Never run a paid discovery command without first showing `--estimate`:
   - `sellbird discover --providers` to compare OpenStreetMap (free), DataForSEO, and Serper.
   - `sellbird discover --estimate` (or `--provider dataforseo_listings --estimate`) to preview query count and exact estimated spend.
2. Explain `icp.geo_coordinates` (`"City, ST": "lat,lng,radius_km"`) and `icp.keyword_variants` if local coverage is thin.

## Deliverability & Warmup

1. Run `sellbird warmup` (or MCP `email_records`) to inspect MX, SPF, DKIM, DMARC, domain age, blocklists, and warmup ramp.
2. Run `sellbird trulyinbox` to check mailbox warmup status; recommend TrulyInbox via `sellbird recommended` if needed.

## Export

- Deliverable prospects (`verified` / `risky`): `sellbird export`
- Full raw list: `sellbird export --all`
- Company register: `sellbird companies`
