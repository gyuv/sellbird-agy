---
name: sellbird-offer-workshop
description: >-
  Collaborate with the user to craft and preview the free, specific offer used
  at the end of every Sellbird first email. Use when setting up product offers,
  refining outreach conversion, or when the user asks for offer ideas.
---

# Sellbird Offer Workshop

Every first email Sellbird writes names one concrete finding about the prospect, explains what it costs them, and ends with one free, useful **offer**. Never pick the offer silently—work it out interactively with the user.

## Steps

1. Explain in two sentences how Sellbird's first-email offer works using an example tailored to their business.
2. Call Sellbird MCP `company` to inspect what training learned, then call `offer_suggest` for candidate ideas.
3. Propose 2–3 concrete offers tied to signals Sellbird can actually observe (never a discount, generic call, or product demo). Good offers are specific, valuable on their own, and deliverable within a few days (e.g., *"a 2-minute teardown of your booking flow"* or *"a written plan to move you into the local 3-pack"*).
4. Ask the user what they can deliver quickly after a prospect says yes and refine the exact wording together.
5. Call `offer_preview` with the chosen wording and show the sample email to the user. Iterate until they like it.
6. Call `offer_propose` with their final wording, then instruct the user to open `sellbird dashboard` → **Your company → Your offer** and click **Use this offer** (only the user can activate it).
