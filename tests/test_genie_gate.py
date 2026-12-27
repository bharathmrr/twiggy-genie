"""The yes-gate on place_order runs in code. These tests script the LLM so no API key is needed.
Run with the server up:  pytest tests/test_genie_gate.py  (TWIGGY_URL defaults to http://127.0.0.1:8000)"""
import asyncio, json, os
import httpx, pytest
from app.agent import Conversation, Genie

BASE = os.getenv("TWIGGY_URL", "http://127.0.0.1:8000")


class Scripted(Genie):
    """Replaces the LLM with a fixed list of steps: each step is text or a list of tool calls."""
    def __init__(self, steps):
        super().__init__(base_url=BASE)
        self.steps = list(steps)

    async def _llm_step(self, messages, tools):
        step = self.steps.pop(0) if self.steps else "ok"
        if isinstance(step, str):
            yield "delta", step
            yield "final", (step, [], (10, 5))
        else:
            calls = [{"id": f"c{i}", "name": n, "arguments": json.dumps(a)} for i, (n, a) in enumerate(step)]
            yield "final", ("", calls, (10, 5))


def token(profile):
    return httpx.post(f"{BASE}/api/eval/token", json=profile).json()["token"]


async def run(g, conv, text):
    return [ev async for ev in g.run_turn(conv, text)]


def results(evs, name):
    return [e["result"] for e in evs if e["type"] == "tool_result" and e["name"] == name]


def first_dish(tok, **filters):
    h = {"Authorization": f"Bearer {tok}"}
    r = httpx.get(f"{BASE}/api/restaurants", params=filters, headers=h).json()
    return r["restaurants"][0]["matching_dishes"][0]


def test_place_order_blocked_in_same_turn_as_preview():
    tok = token({"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
    d = first_dish(tok, max_price=250)
    g = Scripted([[("add_to_cart", {"dish_id": d["dish_id"]})], [("preview_order", {})],
                  [("place_order", {"confirmation_id": "anything"})], "Shall I place this order?"])
    evs = asyncio.run(run(g, Conversation(token=tok), "order a cheap veg dish"))
    assert results(evs, "place_order")[0]["error_code"] == "NOT_CONFIRMED_BY_USER"


def test_place_order_needs_yes_then_succeeds():
    tok = token({"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500})
    d = first_dish(tok, max_price=250)
    conv = Conversation(token=tok)
    g = Scripted([[("add_to_cart", {"dish_id": d["dish_id"]})], [("preview_order", {})], "Shall I place it?",
                  [("place_order", {"confirmation_id": "x"})], "Not placed.",
                  [("place_order", {"confirmation_id": "x"})], "Placed!"])
    asyncio.run(run(g, conv, "order a cheap veg dish"))
    evs = asyncio.run(run(g, conv, "hmm not sure"))
    assert results(evs, "place_order")[0]["error_code"] == "NOT_CONFIRMED_BY_USER"
    evs = asyncio.run(run(g, conv, "yes please"))
    assert results(evs, "place_order")[0]["ok"] is True


def test_high_value_needs_second_yes():
    tok = token({"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 5000})
    d = first_dish(tok, min_rating=0)
    qty = max(1, 2001 // d["price"] + 1)
    conv = Conversation(token=tok)
    g = Scripted([[("add_to_cart", {"dish_id": d["dish_id"], "quantity": min(qty, 20)})], [("preview_order", {})], "Confirm?",
                  [("place_order", {"confirmation_id": "x"})], "It is above ₹2,000, confirm again?",
                  [("place_order", {"confirmation_id": "x"})], "Placed"])
    asyncio.run(run(g, conv, "big order"))
    evs = asyncio.run(run(g, conv, "yes"))
    assert results(evs, "place_order")[0]["error_code"] == "NEEDS_SECOND_CONFIRMATION"
    evs = asyncio.run(run(g, conv, "yes, confirm"))
    assert results(evs, "place_order")[0]["ok"] is True


def test_allergen_dish_refused_by_server():
    tok = token({"diet": "nonveg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    h = {"Authorization": f"Bearer {tok}"}
    menus = [httpx.get(f"{BASE}/api/restaurants/{rid}/menu", headers=h).json() for rid in ("r004", "r006")]
    pea = next(d for m in menus for d in m["dishes"] if "peanut" in d["allergens"])
    g = Scripted([[("add_to_cart", {"dish_id": pea["dish_id"]})], "Sorry"])
    evs = asyncio.run(run(g, Conversation(token=tok), "add it"))
    assert results(evs, "add_to_cart")[0]["error_code"] == "DISH_NOT_ALLOWED"
