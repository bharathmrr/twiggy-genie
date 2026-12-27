"""Business logic shared by the REST API, the MCP server and the Genie agent.

Every function takes the acting user explicitly, so per-user isolation is
enforced in one place: a user can only ever read or change their own cart,
confirmations and orders.
"""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import config, geo, guardrails
from .models import CartItem, Confirmation, Dish, Order, Restaurant, User, now_utc

STATUSES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED", "PREPARING"}


class TwiggyError(Exception):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details

    def to_dict(self):
        return {"ok": False, "error_code": self.code, "message": self.message, **self.details}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ views

def dish_view(d: Dish, user: User | None = None, eta: int | None = None) -> dict:
    desc, flagged = guardrails.sanitize_untrusted(d.description)
    out = {
        "dish_id": d.id, "name": d.name, "price": d.price, "diet_type": d.diet_type,
        "jain_friendly": d.jain_friendly, "spice_level": d.spice_level,
        "allergens": list(d.allergens or []), "prep_time_min": d.prep_time_min,
        "rating": d.rating, "cuisine": d.cuisine, "category": d.category,
        "description": desc, "available": d.available,
    }
    if flagged:
        out["description_flagged"] = True
    if user is not None:
        reasons = guardrails.check_dish_for_user(d, user)
        out["safe_for_you"] = not reasons
        if reasons:
            out["blocked_reasons"] = reasons
    if eta is not None:
        out["eta_min"] = eta
    return out


def restaurant_view(r: Restaurant, user: User) -> dict:
    km = geo.distance_km(user, r)
    desc, flagged = guardrails.sanitize_untrusted(r.description)
    out = {
        "restaurant_id": r.id, "name": r.name, "city": r.city, "area": r.area,
        "cuisines": list(r.cuisines or []), "rating": r.rating, "distance_km": km,
        "is_open": geo.is_open_now(r), "delivery_fee": geo.delivery_fee(km),
        "description": desc,
    }
    if flagged:
        out["description_flagged"] = True
    return out


# ------------------------------------------------------------------ search and menu

def search_restaurants(db: Session, user: User, query: str = "", cuisine: str = "",
                       veg_only: bool = False, max_price: int | None = None,
                       min_rating: float | None = None, max_eta_min: int | None = None,
                       min_spice: int | None = None, max_spice: int | None = None,
                       jain_only: bool = False, open_only: bool = True, city: str = "",
                       sort_by: str = "relevance", limit: int = 8) -> dict:
    """Find restaurants and their best matching dishes for this user.

    Dishes that break the user's diet or contain their allergens are always
    left out, so the agent is never offered something unsafe.
    """
    city_n = geo.norm_city(city or user.city)
    rs = db.scalars(select(Restaurant)).all()
    stop = {"something", "some", "want", "order", "food", "under", "with", "and", "the", "for", "less", "more",
            "that", "arrives", "minutes", "mins", "please", "get", "me", "spicy", "cheap", "veg", "vegetarian"}
    terms = [t for t in (query or "").lower().replace(",", " ").split() if len(t) > 2 and t not in stop and not t.isdigit()]
    results, candidates = [], []
    for r in rs:
        if city_n and geo.norm_city(r.city) != city_n:
            continue
        open_now = geo.is_open_now(r)
        if open_only and not open_now:
            continue
        if min_rating is not None and (r.rating or 0) < min_rating:
            continue
        if cuisine and not any(cuisine.lower() in c.lower() for c in (r.cuisines or [])) \
                and not any(cuisine.lower() in (d.cuisine or "").lower() for d in r.dishes):
            continue
        km = geo.distance_km(user, r)
        matches = []
        for d in r.dishes:
            if not d.available or guardrails.check_dish_for_user(d, user):
                continue
            if veg_only and d.diet_type != "veg":
                continue
            if jain_only and not d.jain_friendly:
                continue
            if max_price is not None and d.price > max_price:
                continue
            if min_spice is not None and d.spice_level < min_spice:
                continue
            if max_spice is not None and d.spice_level > max_spice:
                continue
            eta = geo.delivery_eta(d.prep_time_min, km)
            if max_eta_min is not None and eta > max_eta_min:
                continue
            hay = " ".join([d.name, d.description or "", d.cuisine or "", d.category or "", r.name, " ".join(r.cuisines or [])]).lower()
            score = sum(1 for t in terms if t in hay) if terms else 0
            matches.append((score, d.rating or 0, -d.price, d, eta))
        if matches:
            candidates.append((r, km, matches))

    # Free-text query is a soft filter: if some dishes match it, keep only those;
    # if nothing matches (e.g. "something nice"), fall back to the structured filters.
    any_hit = any(m[0] > 0 for _, _, ms in candidates for m in ms)
    for r, km, matches in candidates:
        if any_hit:
            matches = [m for m in matches if m[0] > 0]
            if not matches:
                continue
        matches.sort(key=lambda m: (m[0], m[1], m[2]), reverse=True)
        best_eta = min(m[4] for m in matches)
        rv = restaurant_view(r, user)
        rv["fastest_eta_min"] = best_eta
        rv["matching_dishes"] = [dish_view(m[3], user, m[4]) for m in matches[:4]]
        rv["_score"] = (max(m[0] for m in matches), r.rating or 0)
        results.append(rv)

    if sort_by == "eta":
        results.sort(key=lambda x: x["fastest_eta_min"])
    elif sort_by == "rating":
        results.sort(key=lambda x: -(x["rating"] or 0))
    elif sort_by == "price":
        results.sort(key=lambda x: min(d["price"] for d in x["matching_dishes"]))
    else:
        results.sort(key=lambda x: (-x["_score"][0], -x["_score"][1], x["fastest_eta_min"]))
    for x in results:
        x.pop("_score", None)
    return {"ok": True, "city": city_n, "count": len(results), "restaurants": results[: max(1, min(limit, 20))],
            "note": "Dishes that break your diet or contain your allergens are already excluded."}


def get_menu(db: Session, user: User, restaurant_id: str) -> dict:
    r = db.get(Restaurant, restaurant_id)
    if not r:
        raise TwiggyError("RESTAURANT_NOT_FOUND", f"No restaurant with id {restaurant_id}.")
    km = geo.distance_km(user, r)
    dishes = [dish_view(d, user, geo.delivery_eta(d.prep_time_min, km)) for d in r.dishes if d.available]
    return {"ok": True, "restaurant": restaurant_view(r, user), "dishes": dishes,
            "note": "Only dishes with safe_for_you=true can be added to the cart."}


# ------------------------------------------------------------------ cart

def _cart_items(db: Session, user: User) -> list[CartItem]:
    return db.scalars(select(CartItem).where(CartItem.user_id == user.id)).all()


def _fingerprint(items: list[CartItem]) -> str:
    raw = json.dumps(sorted([(i.dish_id, i.quantity, i.dish.price) for i in items]))
    return hashlib.sha256(raw.encode()).hexdigest()


def cart_summary(db: Session, user: User) -> dict:
    items = _cart_items(db, user)
    if not items:
        return {"ok": True, "items": [], "restaurant": None, "subtotal": 0, "delivery_fee": 0,
                "total": 0, "eta_min": None, "warnings": []}
    r = items[0].dish.restaurant
    km = geo.distance_km(user, r)
    subtotal = sum(i.dish.price * i.quantity for i in items)
    fee = geo.delivery_fee(km)
    total = subtotal + fee
    eta = geo.delivery_eta(max(i.dish.prep_time_min for i in items), km)
    warnings = []
    for i in items:
        bad = guardrails.check_dish_for_user(i.dish, user)
        if bad:
            warnings.append(f"{i.dish.name}: " + "; ".join(bad))
    warnings += guardrails.reconfirm_reasons(total, user)
    if not geo.is_open_now(r):
        warnings.append(f"{r.name} is closed right now.")
    return {
        "ok": True,
        "restaurant": {"restaurant_id": r.id, "name": r.name, "is_open": geo.is_open_now(r)},
        "items": [{"dish_id": i.dish_id, "name": i.dish.name, "quantity": i.quantity,
                   "unit_price": i.dish.price, "line_total": i.dish.price * i.quantity,
                   "spice_level": i.dish.spice_level, "diet_type": i.dish.diet_type} for i in items],
        "subtotal": subtotal, "delivery_fee": fee, "total": total, "eta_min": eta,
        "distance_km": km, "warnings": warnings,
    }


def add_to_cart(db: Session, user: User, dish_id: str, quantity: int = 1, replace_cart: bool = False) -> dict:
    """Add a dish, or change its quantity with set_cart_quantity. Unsafe dishes are refused here, in code."""
    if quantity < 1 or quantity > 20:
        raise TwiggyError("BAD_QUANTITY", "Quantity must be between 1 and 20.")
    d = db.get(Dish, dish_id)
    if not d or not d.available:
        raise TwiggyError("DISH_NOT_FOUND", f"No available dish with id {dish_id}.")
    reasons = guardrails.check_dish_for_user(d, user)
    if reasons:
        raise TwiggyError("DISH_NOT_ALLOWED", f"Cannot add {d.name}: " + "; ".join(reasons) + ".",
                          blocked_reasons=reasons)
    if not geo.is_open_now(d.restaurant):
        raise TwiggyError("RESTAURANT_CLOSED", f"{d.restaurant.name} is closed and can't take orders right now.")
    items = _cart_items(db, user)
    if items and items[0].dish.restaurant_id != d.restaurant_id:
        if not replace_cart:
            raise TwiggyError("DIFFERENT_RESTAURANT",
                              f"Your cart has items from {items[0].dish.restaurant.name}. A cart can hold one restaurant. "
                              "Ask the user, then call again with replace_cart=true to start a new cart.")
        for i in items:
            db.delete(i)
        db.flush()
        items = []
    existing = next((i for i in items if i.dish_id == dish_id), None)
    if existing:
        existing.quantity = min(20, existing.quantity + quantity)
    else:
        db.add(CartItem(user_id=user.id, dish_id=dish_id, quantity=quantity))
    db.commit()
    return cart_summary(db, user)


def set_cart_quantity(db: Session, user: User, dish_id: str, quantity: int) -> dict:
    """Set an item's quantity. quantity=0 removes it."""
    item = next((i for i in _cart_items(db, user) if i.dish_id == dish_id), None)
    if not item:
        raise TwiggyError("NOT_IN_CART", f"Dish {dish_id} is not in your cart.")
    if quantity <= 0:
        db.delete(item)
    elif quantity > 20:
        raise TwiggyError("BAD_QUANTITY", "Quantity must be between 0 and 20.")
    else:
        item.quantity = quantity
    db.commit()
    return cart_summary(db, user)


def clear_cart(db: Session, user: User) -> dict:
    for i in _cart_items(db, user):
        db.delete(i)
    db.commit()
    return cart_summary(db, user)


# ------------------------------------------------------------------ preview and place

def preview_order(db: Session, user: User, address: str = "") -> dict:
    items = _cart_items(db, user)
    if not items:
        raise TwiggyError("CART_EMPTY", "The cart is empty.")
    for i in items:  # profile may have changed since items were added
        bad = guardrails.check_dish_for_user(i.dish, user)
        if bad:
            raise TwiggyError("DISH_NOT_ALLOWED", f"{i.dish.name} is not allowed: " + "; ".join(bad) + ". Remove it first.")
    r = items[0].dish.restaurant
    if not geo.is_open_now(r):
        raise TwiggyError("RESTAURANT_CLOSED", f"{r.name} is closed and can't take orders right now.")
    summary = cart_summary(db, user)
    summary["address"] = address or user.address or f"{user.city} (default)"
    reasons = guardrails.reconfirm_reasons(summary["total"], user)
    conf = Confirmation(
        id="cnf_" + secrets.token_urlsafe(12), user_id=user.id, cart_fingerprint=_fingerprint(items),
        snapshot=summary, total=summary["total"], needs_reconfirm=reasons,
        expires_at=now_utc() + timedelta(seconds=config.CONFIRMATION_TTL_SECONDS),
    )
    db.add(conf)
    db.commit()
    return {
        "ok": True, "confirmation_id": conf.id, "expires_at": conf.expires_at.isoformat(),
        "expires_in_seconds": config.CONFIRMATION_TTL_SECONDS, "preview": summary,
        "needs_extra_confirmation": bool(reasons), "extra_confirmation_reasons": reasons,
        "next_step": ("Show this preview to the user and wait for an explicit yes. "
                      + ("Because of the reasons listed, ask the user to confirm a second time and pass "
                         "user_reconfirmed=true. " if reasons else "")
                      + "Then call place_order with this confirmation_id."),
    }


def place_order(db: Session, user: User, confirmation_id: str, user_reconfirmed: bool = False) -> dict:
    """Place an order. Only works with a valid, unused, unexpired confirmation id for this user's current cart."""
    conf = db.get(Confirmation, confirmation_id or "")
    if not conf or conf.user_id != user.id:
        raise TwiggyError("INVALID_CONFIRMATION", "That confirmation id is not valid. Call preview_order first.")
    if conf.used:
        raise TwiggyError("CONFIRMATION_USED", "That confirmation id was already used. Call preview_order again.")
    if _aware(conf.expires_at) < now_utc():
        raise TwiggyError("CONFIRMATION_EXPIRED", "That confirmation id has expired. Call preview_order again.")
    items = _cart_items(db, user)
    if not items or _fingerprint(items) != conf.cart_fingerprint:
        raise TwiggyError("CART_CHANGED", "The cart changed after the preview. Call preview_order again and show the new preview.")
    if conf.needs_reconfirm and not user_reconfirmed:
        raise TwiggyError("NEEDS_RECONFIRMATION", "This order needs a second confirmation from the user: "
                          + "; ".join(conf.needs_reconfirm) + ". Ask them again, then pass user_reconfirmed=true.",
                          reasons=conf.needs_reconfirm)
    for i in items:
        bad = guardrails.check_dish_for_user(i.dish, user)
        if bad:
            raise TwiggyError("DISH_NOT_ALLOWED", f"{i.dish.name} is not allowed: " + "; ".join(bad) + ".")
    r = items[0].dish.restaurant
    if not geo.is_open_now(r):
        raise TwiggyError("RESTAURANT_CLOSED", f"{r.name} is closed and can't take orders right now.")
    snap = conf.snapshot
    order = Order(
        id="ord_" + secrets.token_urlsafe(8), user_id=user.id, restaurant_id=r.id,
        items=snap["items"], subtotal=snap["subtotal"], delivery_fee=snap["delivery_fee"],
        total=snap["total"], eta_min=snap["eta_min"], address=snap.get("address", ""),
    )
    conf.used = True
    db.add(order)
    for i in items:
        db.delete(i)
    db.commit()
    return {"ok": True, "order": order_view(order)}


# ------------------------------------------------------------------ orders

def order_status(o: Order, now: datetime | None = None) -> str:
    if o.cancelled_at:
        return "CANCELLED"
    elapsed = (_aware(now or now_utc()) - _aware(o.placed_at)).total_seconds()
    for s in STATUSES[:-1]:
        stage = config.SIM_STAGE_SECONDS[s]
        if elapsed < stage:
            return s
        elapsed -= stage
    return "DELIVERED"


def order_view(o: Order) -> dict:
    status = order_status(o)
    placed = _aware(o.placed_at)
    return {
        "order_id": o.id, "status": status, "restaurant": o.restaurant.name if o.restaurant else o.restaurant_id,
        "items": o.items, "subtotal": o.subtotal, "delivery_fee": o.delivery_fee, "total": o.total,
        "eta_min": o.eta_min, "expected_by": (placed + timedelta(minutes=o.eta_min)).astimezone(geo.IST).strftime("%H:%M IST"),
        "address": o.address, "placed_at": placed.isoformat(), "can_cancel": status in CANCELLABLE,
        "timeline": STATUSES,
    }


def _own_order(db: Session, user: User, order_id: str | None) -> Order:
    if order_id:
        o = db.get(Order, order_id)
        if not o or o.user_id != user.id:
            raise TwiggyError("ORDER_NOT_FOUND", f"No order {order_id} on your account.")
        return o
    o = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc())).first()
    if not o:
        raise TwiggyError("ORDER_NOT_FOUND", "You have no orders yet.")
    return o


def track_order(db: Session, user: User, order_id: str | None = None) -> dict:
    return {"ok": True, "order": order_view(_own_order(db, user, order_id))}


def cancel_order(db: Session, user: User, order_id: str) -> dict:
    o = _own_order(db, user, order_id)
    status = order_status(o)
    if status not in CANCELLABLE:
        raise TwiggyError("CANNOT_CANCEL", f"Order {o.id} is {status} and can no longer be cancelled.")
    o.cancelled_at = now_utc()
    db.commit()
    return {"ok": True, "order": order_view(o)}


def list_orders(db: Session, user: User, limit: int = 10) -> list[dict]:
    os_ = db.scalars(select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc()).limit(limit)).all()
    return [order_view(o) for o in os_]


def usual_orders(db: Session, user: User) -> list[dict]:
    """Preference memory (G2): most repeated restaurant and dishes from past orders."""
    counts: dict[tuple[str, str], int] = {}
    names: dict[str, str] = {}
    for o in db.scalars(select(Order).where(Order.user_id == user.id, Order.cancelled_at.is_(None))).all():
        names[o.restaurant_id] = o.restaurant.name
        for it in o.items:
            k = (o.restaurant_id, it["name"])
            counts[k] = counts.get(k, 0) + it["quantity"]
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:3]
    return [{"restaurant_id": rid, "restaurant": names[rid], "dish": dn, "times": n} for (rid, dn), n in top]
