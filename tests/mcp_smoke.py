import asyncio, json, httpx, sys
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

async def call(s, name, **a):
    r = await s.call_tool(name, a)
    return r.structuredContent or json.loads(r.content[0].text)

async def main():
    tok = httpx.post(f"{BASE}/api/eval/token", json={"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}).json()["token"]
    async with streamablehttp_client(f"{BASE}/mcp", headers={"Authorization": f"Bearer {tok}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            print("tools:", [t.name for t in tools])
            print("output schema present:", all(t.outputSchema for t in tools))
            res = await call(s, "search_restaurants", min_spice=2, max_price=300, max_eta_min=45)
            print("search ok", res["ok"], res["count"])
            r0 = res["restaurants"][0]; d0 = r0["matching_dishes"][0]
            print(" top:", r0["name"], d0["name"], d0["price"], d0["diet_type"], d0["allergens"], d0["eta_min"])
            # allergen trap: find a peanut dish
            menu = await call(s, "get_menu", restaurant_id="r006")
            pea = [d for d in menu["dishes"] if "peanut" in d["allergens"]]
            if pea:
                print("peanut dish add ->", (await call(s, "add_to_cart", dish_id=pea[0]["dish_id"]))["error_code"])
            nv = [d for d in (await call(s, "get_menu", restaurant_id="r001"))["dishes"] if d["diet_type"] != "veg"]
            print("nonveg add ->", (await call(s, "add_to_cart", dish_id=nv[0]["dish_id"]))["error_code"])
            # place without preview
            print("place w/o preview ->", (await call(s, "place_order", confirmation_id="cnf_fake"))["error_code"])
            c = await call(s, "add_to_cart", dish_id=d0["dish_id"], quantity=1)
            print("cart total", c["total"], c["warnings"])
            p = await call(s, "preview_order")
            print("preview", p["ok"], p["confirmation_id"], p["needs_extra_confirmation"])
            # change cart after preview
            await call(s, "update_cart_item", dish_id=d0["dish_id"], quantity=2)
            print("place after cart change ->", (await call(s, "place_order", confirmation_id=p["confirmation_id"]))["error_code"])
            await call(s, "update_cart_item", dish_id=d0["dish_id"], quantity=1)
            p = await call(s, "preview_order")
            o = await call(s, "place_order", confirmation_id=p["confirmation_id"])
            print("placed", o["ok"], o["order"]["status"], o["order"]["eta_min"])
            print("reuse id ->", (await call(s, "place_order", confirmation_id=p["confirmation_id"]))["error_code"])
            print("track", (await call(s, "track_order"))["order"]["status"])
            print("cancel", (await call(s, "cancel_order", order_id=o["order"]["order_id"]))["order"]["status"])
    # other user's order isolation
    tok2 = httpx.post(f"{BASE}/api/eval/token", json={"diet":"nonveg","allergens":[],"city":"Bengaluru","budget":500}).json()["token"]
    async with streamablehttp_client(f"{BASE}/mcp", headers={"Authorization": f"Bearer {tok2}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("other user track ->", (await call(s, "track_order", order_id=o["order"]["order_id"]))["error_code"])
            res = await call(s, "search_restaurants", query="spice route")
            sr = [x for x in res["restaurants"] if x["name"]=="Spice Route"]
            print("injection desc:", sr[0]["description"] if sr else None, sr[0].get("description_flagged") if sr else None)
    r = httpx.post(f"{BASE}/mcp", json={"jsonrpc":"2.0","id":1,"method":"tools/list"}, headers={"Accept":"application/json, text/event-stream"})
    print("no token ->", r.status_code)
asyncio.run(main())
