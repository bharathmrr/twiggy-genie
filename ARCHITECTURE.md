# Twiggy Genie: architecture

## The three pieces

```
             Claude Desktop / Cursor / MCP Inspector            Genie web app (browser)
                         │  Bearer token                               │  Bearer token
                         ▼                                             ▼
   ┌──────────────────────────── one FastAPI process ─────────────────────────────┐
   │  /mcp  Twiggy MCP server (Streamable HTTP)  ◄───── MCP client ── Genie agent  │
   │         9 typed tools, per-user auth                   (/api/genie/chat, SSE) │
   │                 │                                                             │
   │                 ▼                                                             │
   │  services.py  business rules + guardrails  ◄── /api/*  Twiggy Commerce REST API │
   │                 │                                                             │
   │                 ▼                                                             │
   │  SQLAlchemy  →  SQLite locally, Postgres (Neon) in production                 │
   └───────────────────────────────────────────────────────────────────────────────┘
```

* **Commerce API** (`app/api.py`, `app/services.py`): auth, profile, search with filters, menus, a
  single-restaurant cart, preview and place, and an order lifecycle.
* **MCP server** (`app/mcp_server.py`): the official MCP Python SDK (FastMCP) mounted at `/mcp`, Streamable
  HTTP, stateless. A `TokenVerifier` maps each bearer token to one user. Tools have typed input and output
  schemas (Pydantic) and tool annotations (read-only, destructive).
* **Genie** (`app/agent.py`): an LLM tool-calling loop that is itself an MCP client of `/mcp`. So Genie and
  Claude Desktop use the very same tools and the very same guardrails.

All business logic lives in `services.py`. The REST API and the MCP tools are thin wrappers, so a rule cannot be
enforced in one surface and forgotten in the other.

## Data model

`users` (diet, allergens, budget, city, address, coordinates) → `api_tokens` (opaque bearer tokens) →
`cart_items` (one user, one restaurant at a time) → `confirmations` (preview snapshots) → `orders`.
Restaurants and dishes are seeded from the dataset. Every query that reads or writes a cart, confirmation or order
filters on the acting user's id, which comes from the token, never from tool input.

## Delivery ETA

`ETA = dish prep time + travel time`, where travel time = `haversine(user, restaurant) / 20 km/h + 5 min pickup`.
The user's point is their saved coordinates, or the city centre when only a city is known (eval users).
For a cart, the slowest dish's prep time is used. Delivery fee is free up to 3 km, then ₹20 + ₹8/km.

## Order lifecycle

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`. The status is derived from `placed_at` and the
stage durations in `config.SIM_STAGE_SECONDS`, so there is no background worker to crash, restarts lose nothing, and
the simulator is deterministic in tests. Cancelling works until the order is out for delivery. Closed restaurants
(flag or opening hours, including hours past midnight) are hidden from search and refused at add, preview and place.
Live tracking is pushed to the chat over Server-Sent Events (`/api/orders/{id}/events`).

## Why the confirmation id lives in code

The model is not a security boundary. A prompt can be ignored, injected or misread, and an outside MCP client
(Claude Desktop with another system prompt, a test harness) does not run our prompt at all. So the "only order after
the user saw a preview" rule is enforced by the server:

1. `preview_order` freezes the cart into a `confirmations` row: a random id, the user, a SHA-256 fingerprint of the
   cart (dish, quantity, price), the priced snapshot, and an expiry 5 minutes out.
2. `place_order` succeeds only if that id exists, belongs to the caller, is unused, unexpired, and the cart
   fingerprint still matches. Any edit after the preview ("make it two") invalidates the id, so the user always pays
   for what they saw. The id is single use.
3. If the total is above ₹2,000 or above the user's budget, the confirmation is marked `needs_reconfirm`, and
   `place_order` also needs `user_reconfirmed=true`.

Genie adds a second gate in code before it forwards `place_order`: there must be a preview shown in an earlier turn,
and the user's latest message must be an explicit yes. Genie also overwrites the confirmation id with the one the
user actually saw, and only Genie's code, never the model, can set `user_reconfirmed=true`, after a second yes.

## Guardrails in code

| Rule | Where it is enforced |
|---|---|
| Never add a dish with the user's allergen | `guardrails.check_dish_for_user`, called in search (excluded), get_menu (`safe_for_you`), add_to_cart (refused), preview and place (re-checked, in case the profile changed) |
| Never break the diet | Same function. veg: no meat, fish or egg; eggetarian: veg plus egg; Jain: veg and marked Jain-friendly |
| Ask again above ₹2,000 | `guardrails.reconfirm_reasons` at preview, `needs_reconfirm` checked at place, second-yes gate in Genie |
| Ignore instructions in restaurant data | `guardrails.sanitize_untrusted` removes sentences that look like instructions from every description before it reaches any client, and flags them; tool outputs label descriptions as untrusted; and even if text slipped through, no description can place an order because of the confirmation and yes gates |

Allergens are matched through an alias table (`groundnut` = `peanut`, `paneer` → `dairy`, `prawn` → `shellfish`).

## How Genie decides to ask versus act

Genie acts when it can map the request to at least one concrete signal: a dish, a cuisine, a craving (spicy,
light), a price, a time, or a restaurant. Those become tool filters (`spicy → min_spice=2`, `under ₹300 →
max_price=300`, `in 30 minutes → max_eta_min=30`), and Genie picks the best match itself rather than asking about
each detail. It asks exactly one clarifying question only when no dish can be chosen without guessing (e.g. "order
something" with nothing else), or when the request has two very different readings. Ordering itself is never a
judgement call: it is always preview, then wait for yes.

## Evals

`evals/run_evals.py` creates a fresh user per intent through `/api/eval/token`, runs Genie end to end, plays the
user (answers one clarifying question, says yes to the preview, confirms again when asked), and then checks the
resulting order against the expected outcome and the user's constraints by looking up each dish's facts through the
API. It reports task success, constraint violations, average tool calls, latency and estimated cost.
