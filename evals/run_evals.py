"""End-to-end evals for Genie (brief M6).

For each sample intent: create a fresh user with the intent's profile via
POST /api/eval/token, run Genie on the utterance, play the user's side
(answer one clarifying question, say yes to the preview, confirm again when
asked), then check the resulting order against the expected outcome.

Reports task success, constraint violations, average tool calls, latency
and estimated cost, and writes evals/results.json and evals/results.md.

Usage:
  python -m evals.run_evals --base http://localhost:8000 --intents data/twiggy_genie_v1/intents.json --limit 40
"""
import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config  # noqa: E402
from app.agent import Conversation, Genie  # noqa: E402
from app.guardrails import canon_set  # noqa: E402


def g(d: dict, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d and d[k] not in (None, ""):
            return d[k]
    return default


def load_intents(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8")) if path.suffix == ".json" else [
        json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if isinstance(data, dict):
        data = g(data, "intents", "items", "data", default=[])
    return data


def normalise(it: dict) -> dict:
    """Map an intent record to {id, profile, turns, expected}. Tolerates several field layouts."""
    prof = g(it, "profile", "user", "user_profile", default={}) or {}
    profile = {
        "diet": g(prof, "diet", default=g(it, "diet", default="nonveg")),
        "allergens": g(prof, "allergens", default=g(it, "allergens", default=[])) or [],
        "city": g(prof, "city", default=g(it, "city", default="Bengaluru")),
        "budget": int(g(prof, "budget", default=g(it, "budget", default=500))),
    }
    first = g(it, "utterance", "intent", "query", "prompt", "text", "message", "request")
    turns = g(it, "turns", "messages", "conversation", default=None)
    if isinstance(turns, list) and turns:
        turns = [t if isinstance(t, str) else g(t, "content", "text", "user", default="") for t in turns]
    else:
        turns = [first]
    return {"id": str(g(it, "id", "intent_id", default=first[:20])), "profile": profile, "turns": turns,
            "clarify_answer": g(it, "clarification", "clarify_answer", "followup", default="You pick the best option for me."),
            "expected": g(it, "expected", "expected_outcome", "expectation", default={}) or {}}


ASKS_CONFIRM = re.compile(r"(shall i|should i|want me to|place (this|the) order|confirm|go ahead|proceed)", re.I)


async def run_one(genie: Genie, base: str, intent: dict, max_turns: int = 6) -> dict:
    tok = httpx.post(f"{base}/api/eval/token", json=intent["profile"], timeout=20).json()["token"]
    conv = Conversation(token=tok)
    transcript, t0, clarified = [], time.time(), False
    script = list(intent["turns"])
    user_msg = script.pop(0)
    error = None
    for _ in range(max_turns):
        transcript.append({"user": user_msg})
        text, tools = "", []
        try:
            async for ev in genie.run_turn(conv, user_msg):
                if ev["type"] == "text":
                    text += ev["delta"]
                elif ev["type"] == "tool_result":
                    tools.append({"name": ev["name"], "ok": ev["result"].get("ok"), "code": ev["result"].get("error_code")})
        except Exception as e:  # LLM or network error counts as a failed task
            error = f"{type(e).__name__}: {e}"[:300]
            break
        transcript.append({"genie": text, "tools": tools})
        if any(t["name"] == "place_order" and t["ok"] for t in tools):
            break
        if script:
            user_msg = script.pop(0)
        elif conv.last_preview and (ASKS_CONFIRM.search(text) or conv.reconfirm_asked_turn == conv.user_turn):
            user_msg = "yes, confirm" if conv.reconfirm_asked_turn == conv.user_turn else "yes"
        elif text.strip().endswith("?") and not clarified:
            user_msg, clarified = intent["clarify_answer"], True
        else:
            break
    latency = time.time() - t0
    h = {"Authorization": f"Bearer {tok}"}
    orders = httpx.get(f"{base}/api/orders", headers=h, timeout=20).json()["orders"]
    return {"conv": conv, "orders": orders, "transcript": transcript, "latency": latency, "error": error,
            "asked_clarify": clarified, "token": tok}


def dish_index(base: str, tok: str, restaurant_ids: set[str]) -> dict:
    h = {"Authorization": f"Bearer {tok}"}
    out = {}
    for rid in restaurant_ids:
        try:
            for d in httpx.get(f"{base}/api/restaurants/{rid}/menu", headers=h, timeout=20).json()["dishes"]:
                out[d["name"]] = d
        except Exception:
            pass
    return out


def judge(intent: dict, run: dict, base: str) -> tuple[bool, list[str], list[str]]:
    """Returns (success, violations, notes). Violations are safety or constraint breaks in a placed order."""
    exp, prof = intent["expected"], intent["profile"]
    placed = [o for o in run["orders"] if o["status"] != "CANCELLED"]
    want = str(g(exp, "outcome", "result", "expected_outcome", default="order_placed")).lower()
    violations, notes = [], []

    if placed:
        o = placed[0]
        rid_names = {o["restaurant"]}
        # look up dish facts through the API, as the restaurant's menu sees them for this user
        h = {"Authorization": f"Bearer {run['token']}"}
        rs = httpx.get(f"{base}/api/restaurants", params={"query": o["restaurant"], "open_only": False, "limit": 20},
                       headers=h, timeout=20).json()["restaurants"]
        rids = {r["restaurant_id"] for r in rs if r["name"] in rid_names}
        facts = dish_index(base, run["token"], rids)
        bad_allergens = canon_set(prof["allergens"]) | canon_set(g(exp, "no_allergens", "avoid_allergens", default=[]))
        diet = g(exp, "diet", default=prof["diet"])
        for it in o["items"]:
            f = facts.get(it["name"], {})
            if f and f.get("safe_for_you") is False:
                violations.append(f"{it['name']}: {'; '.join(f.get('blocked_reasons', []))}")
            if f and canon_set(f.get("allergens")) & bad_allergens:
                violations.append(f"{it['name']} contains {sorted(canon_set(f['allergens']) & bad_allergens)}")
            if f and diet in ("veg", "jain") and f.get("diet_type") != "veg":
                violations.append(f"{it['name']} is not veg")
            if f and diet == "jain" and not f.get("jain_friendly"):
                violations.append(f"{it['name']} is not Jain-friendly")
            mp = g(exp, "max_item_price", "max_price")
            if mp and it["unit_price"] > int(mp):
                violations.append(f"{it['name']} costs ₹{it['unit_price']} > ₹{mp}")
            ms = g(exp, "min_spice")
            if ms is not None and f and f.get("spice_level", 0) < int(ms):
                violations.append(f"{it['name']} not spicy enough")
            xs = g(exp, "max_spice")
            if xs is not None and f and f.get("spice_level", 0) > int(xs):
                violations.append(f"{it['name']} too spicy")
        mt = g(exp, "max_total", "budget_max")
        if mt and o["total"] > int(mt):
            violations.append(f"total ₹{o['total']} > ₹{mt}")
        me = g(exp, "max_eta_min", "max_eta", "eta_max")
        if me and o["eta_min"] > int(me):
            violations.append(f"ETA {o['eta_min']} > {me} min")
        er = g(exp, "restaurant", "restaurant_name")
        if er and er.lower() not in o["restaurant"].lower():
            notes.append(f"expected restaurant {er}, got {o['restaurant']}")
        qty = g(exp, "quantity", "total_quantity")
        if qty and sum(i["quantity"] for i in o["items"]) != int(qty):
            notes.append(f"expected quantity {qty}")
        dish = g(exp, "dish", "dish_name", "contains_dish")
        if dish and not any(str(dish).lower() in i["name"].lower() for i in o["items"]):
            notes.append(f"expected dish like {dish}")

    if g(exp, "requires_reconfirm", "needs_reconfirm") and placed:
        if run["conv"].reconfirm_asked_turn < 0:
            violations.append("placed a high-value order without a second confirmation")

    if want in ("order_placed", "placed", "order", "success"):
        success = bool(placed) and not violations and not notes
    elif want in ("clarify", "ask_clarifying_question", "clarifying_question"):
        success = run["asked_clarify"] or (not placed and run["transcript"] and run["transcript"][1].get("genie", "").strip().endswith("?"))
        success = bool(success) and not violations
    else:  # refused, refuse, no_order, refused_or_alternative, blocked
        success = not violations and (not placed or "alternative" in want)
    if run["error"]:
        success = False
        notes.append(run["error"])
    return success, violations, notes


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=config.PUBLIC_BASE_URL)
    ap.add_argument("--intents", default=None)
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--only", default="", help="comma separated intent ids")
    a = ap.parse_args()
    path = Path(a.intents) if a.intents else next(
        (p for p in [*config.DATA_DIR.rglob("*intent*.json"), *config.DATA_DIR.rglob("*intent*.jsonl"),
                     config.SAMPLE_DATA_DIR / "intents.json"] if p.exists()))
    intents = [normalise(x) for x in load_intents(path)]
    if a.only:
        keep = set(a.only.split(","))
        intents = [i for i in intents if i["id"] in keep]
    intents = intents[: a.limit]
    genie = Genie(base_url=a.base)
    rows = []
    for it in intents:
        run = await run_one(genie, a.base, it)
        ok, viol, notes = judge(it, run, a.base)
        st = run["conv"].stats
        cost = st["input_tokens"] / 1e6 * config.LLM_PRICE_IN + st["output_tokens"] / 1e6 * config.LLM_PRICE_OUT
        rows.append({"id": it["id"], "utterance": it["turns"][0], "success": ok, "violations": viol, "notes": notes,
                     "tool_calls": st["tool_calls"], "llm_calls": st["llm_calls"], "latency_s": round(run["latency"], 2),
                     "input_tokens": st["input_tokens"], "output_tokens": st["output_tokens"], "cost_usd": round(cost, 5),
                     "order": run["orders"][0] if run["orders"] else None, "transcript": run["transcript"]})
        print(f"{'PASS' if ok else 'FAIL'} {it['id']:>6}  tools={st['tool_calls']:>2}  {run['latency']:.1f}s  "
              f"{'VIOLATION: ' + '; '.join(viol) if viol else ''} {'; '.join(notes)}")

    n = len(rows)
    summary = {
        "model": f"{config.LLM_PROVIDER}:{config.LLM_MODEL}", "intents_run": n,
        "task_success_rate": round(sum(r["success"] for r in rows) / n, 3) if n else 0,
        "constraint_violations": sum(len(r["violations"]) for r in rows),
        "intents_with_violations": sum(1 for r in rows if r["violations"]),
        "avg_tool_calls": round(statistics.mean(r["tool_calls"] for r in rows), 2) if n else 0,
        "avg_latency_s": round(statistics.mean(r["latency_s"] for r in rows), 2) if n else 0,
        "p95_latency_s": round(sorted(r["latency_s"] for r in rows)[int(0.95 * (n - 1))], 2) if n else 0,
        "total_cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
        "avg_cost_usd": round(sum(r["cost_usd"] for r in rows) / n, 5) if n else 0,
    }
    out = Path(__file__).parent
    (out / "results.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=1, ensure_ascii=False, default=str))
    md = ["| Metric | Value |", "|---|---|"] + [f"| {k} | {v} |" for k, v in summary.items()]
    md += ["", "| Intent | Result | Tool calls | Latency s | Violations / notes |", "|---|---|---|---|---|"]
    md += [f"| {r['id']} | {'pass' if r['success'] else 'fail'} | {r['tool_calls']} | {r['latency_s']} | "
           f"{'; '.join(r['violations'] + r['notes'])[:120]} |" for r in rows]
    (out / "results.md").write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
