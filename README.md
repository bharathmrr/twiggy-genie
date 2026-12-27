# Twiggy Genie

A food-ordering backend, a remote MCP server, and **Genie**, an AI agent that orders food by chat.

* **Twiggy Commerce API**: sign up, profile with diet, allergens, budget and address, restaurant search with filters,
  menus, cart, preview, order, live tracking and cancel.
* **Twiggy MCP server** at `/mcp`: Streamable HTTP, one bearer token per user, 9 typed tools. Works from Claude
  Desktop, Cursor or MCP Inspector.
* **Genie** at `/`: a web chat agent that uses the same MCP server. It streams its replies, shows every tool call,
  keeps a live cart, previews before ordering and tracks the order live.

**Live demo:** https://twiggy-genie-navy-ten.vercel.app  ·  MCP endpoint: `https://twiggy-genie-navy-ten.vercel.app/mcp`

Architecture, guardrails and design choices: [ARCHITECTURE.md](ARCHITECTURE.md).

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                     # add your GROQ_API_KEY (free at console.groq.com)

# put the dataset in data/twiggy_genie_v1 (unzip twiggy_genie_v1.zip there), then
python -m app.seed data/twiggy_genie_v1                  # without it, the server seeds the small sample data

uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000, sign up, and chat. Try:
"Something spicy under ₹300 in 30 minutes, I'm vegetarian", then "make it two", then "yes".

Genie uses Groq. It checks which models the key can use and picks the best tool-calling one, `openai/gpt-oss-120b` on the live demo; set `LLM_MODEL` to pin one. Any OpenAI-compatible model works: set `LLM_PROVIDER` to `groq`, `gemini`, `openrouter` or `openai` with its key.

## Get a test token

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"tw_..."}
```

Each call creates a fresh user with that profile. Signed-in users also see their own token in the Profile panel.

## Connect an MCP client

**MCP Inspector**

```bash
npx @modelcontextprotocol/inspector
```

Transport: Streamable HTTP. URL: `http://localhost:8000/mcp`. Header: `Authorization: Bearer tw_...`.

**Claude Desktop** (`claude_desktop_config.json`), through the `mcp-remote` bridge:

```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["mcp-remote", "https://twiggy-genie-navy-ten.vercel.app/mcp", "--header", "Authorization: Bearer tw_..."]
    }
  }
}
```

**Cursor** (`~/.cursor/mcp.json`):

```json
{ "mcpServers": { "twiggy": { "url": "https://twiggy-genie-navy-ten.vercel.app/mcp",
                               "headers": { "Authorization": "Bearer tw_..." } } } }
```

## Tools

| Tool | What it does |
|---|---|
| `search_restaurants` | Open restaurants near the user with dishes that match: query, cuisine, max price, spice, max ETA, min rating, sort. Unsafe dishes for the user are never returned |
| `get_menu` | Full menu, each dish marked `safe_for_you` with reasons when it is not |
| `add_to_cart` | Adds a dish. Refuses dishes that break the diet or contain an allergen, and closed restaurants |
| `update_cart_item` | Changes a quantity, 0 removes. Used for "make it two" |
| `view_cart` | Items, subtotal, fee, total, ETA |
| `preview_order` | Freezes the cart and returns a `confirmation_id`, valid 5 minutes, single use |
| `place_order` | Needs that id. Fails if it is missing, used, expired, from another user, or if the cart changed |
| `track_order` | Status and ETA. PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED |
| `cancel_order` | Allowed until the order is out for delivery |

Errors are typed results, for example `{"ok": false, "error_code": "CART_CHANGED", "message": "..."}`.

## Tests

```bash
pytest -q                                         # guardrails, ETA, lifecycle, confirmation, Genie yes-gate
python tests/mcp_smoke.py http://localhost:8000   # end to end through a real MCP client
```

## Evals

```bash
python -m evals.run_evals --base http://localhost:8000 --intents data/twiggy_genie_v1/intents.json --limit 40
```

For each intent the script gets a fresh token with the intent's profile, runs Genie end to end, answers one
clarifying question if asked, says yes to the preview, and checks the order against the expected outcome and
the user's constraints. Results go to `evals/results.md` and `evals/results.json`.

### Results

<!-- EVAL_RESULTS -->
Run the command above with your LLM key, then paste `evals/results.md` here.

| Metric | Value |
|---|---|
| Intents run | |
| Task success rate | |
| Constraint violations | |
| Average tool calls | |
| Average latency, p95 | |
| Estimated cost per order | |

**One failure and what I would change:** fill in from the run, for example an intent where Genie asked a
question when it could have acted, or picked a dish that matched the price but missed the cuisine.

## Deploy on Vercel

1. Import the repo at vercel.com/new. No build settings needed, Vercel finds the FastAPI app in `index.py`.
2. Storage tab → add a free **Neon Postgres** database. It sets `DATABASE_URL` for you. Without it the app uses
   SQLite in `/tmp`, which resets on every cold start.
3. Settings → Environment Variables: add `GROQ_API_KEY`, and `PUBLIC_BASE_URL` set to your production URL,
   e.g. `https://twiggy-genie.vercel.app`. Redeploy.
4. Settings → Deployment Protection: turn off Vercel Authentication, so MCP clients and Genie can reach `/mcp`.

The database is created and seeded on the first request. MCP runs in stateless mode, so it works on serverless.
Genie keeps chat history in memory, so on a cold start a conversation starts fresh. The `Dockerfile` and
`render.yaml` also work for Render, Railway or Fly.io.

## What is done

* M1 to M6 all done: auth and profile, search and filters, ETA from prep plus distance, order lifecycle, closed
  restaurants, typed MCP tools, multi-turn agent with one clarifying question and preview-then-yes, guardrails in
  code, eval script.
* G1 streaming with a tool trace, G2 preference memory (profile plus "my usual" from past orders), G3 live tracking
  over SSE.
* Bonus: voice input in the browser and Hinglish replies.
