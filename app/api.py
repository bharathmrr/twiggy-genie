"""Twiggy Commerce REST API."""
import asyncio
import json
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import geo, services
from .auth import current_user, hash_password, issue_token, verify_password
from .db import SessionLocal, get_db
from .models import Restaurant, User

router = APIRouter(prefix="/api")

DIETS = ("veg", "jain", "eggetarian", "nonveg")


def _raise(e: services.TwiggyError):
    raise HTTPException(400, e.to_dict())


def profile_view(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "address": u.address, "city": u.city,
            "lat": u.lat, "lng": u.lng, "diet": u.diet, "allergens": u.allergens, "budget": u.budget}


# ---------------- auth and profile (M1)

class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=6)
    name: str = ""
    address: str = ""
    city: str = "Bengaluru"
    diet: str = "nonveg"
    allergens: list[str] = []
    budget: int = 500


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class ProfileIn(BaseModel):
    name: str | None = None
    address: str | None = None
    city: str | None = None
    lat: float | None = None
    lng: float | None = None
    diet: str | None = None
    allergens: list[str] | None = None
    budget: int | None = Field(default=None, ge=0, le=100000)


@router.post("/auth/signup")
def signup(body: SignupIn, db: Session = Depends(get_db)):
    if body.diet not in DIETS:
        raise HTTPException(422, f"diet must be one of {DIETS}")
    if db.scalar(select(User).where(User.email == body.email.lower())):
        raise HTTPException(409, "Email already registered")
    u = User(email=body.email.lower(), password_hash=hash_password(body.password), name=body.name,
             address=body.address, city=body.city, diet=body.diet,
             allergens=[a.lower() for a in body.allergens], budget=body.budget)
    db.add(u)
    db.commit()
    return {"token": issue_token(db, u), "profile": profile_view(u)}


@router.post("/auth/login")
def login(body: LoginIn, db: Session = Depends(get_db)):
    u = db.scalar(select(User).where(User.email == body.email.lower()))
    if not u or not verify_password(body.password, u.password_hash):
        raise HTTPException(401, "Wrong email or password")
    return {"token": issue_token(db, u), "profile": profile_view(u)}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return profile_view(user)


@router.patch("/me")
def update_me(body: ProfileIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    data = body.model_dump(exclude_none=True)
    if "diet" in data and data["diet"] not in DIETS:
        raise HTTPException(422, f"diet must be one of {DIETS}")
    u = db.get(User, user.id)
    for k, v in data.items():
        setattr(u, k, [a.lower() for a in v] if k == "allergens" else v)
    db.commit()
    return profile_view(u)


# ---------------- test token for automated evaluation (required contract)

class EvalProfile(BaseModel):
    diet: str = "nonveg"
    allergens: list[str] = []
    city: str = "Bengaluru"
    budget: int = 500
    address: str = ""


@router.post("/eval/token")
def eval_token(body: EvalProfile, db: Session = Depends(get_db)):
    """Create a fresh user with this profile and return a bearer token usable on /mcp."""
    if body.diet not in DIETS:
        raise HTTPException(422, f"diet must be one of {DIETS}")
    u = User(email=f"eval_{secrets.token_hex(6)}@eval.twiggy", password_hash=hash_password(secrets.token_hex(16)),
             name="Eval user", city=body.city, address=body.address, diet=body.diet,
             allergens=[a.lower() for a in body.allergens], budget=body.budget, is_eval=True)
    db.add(u)
    db.commit()
    return {"token": issue_token(db, u)}


# ---------------- commerce (M2)

@router.get("/restaurants")
def search(query: str = "", cuisine: str = "", veg_only: bool = False, max_price: int | None = None,
           min_rating: float | None = None, max_eta_min: int | None = None, min_spice: int | None = None,
           max_spice: int | None = None, jain_only: bool = False, open_only: bool = True, city: str = "",
           sort_by: str = "relevance", limit: int = Query(8, le=20),
           user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.search_restaurants(db, user, query, cuisine, veg_only, max_price, min_rating, max_eta_min,
                                       min_spice, max_spice, jain_only, open_only, city, sort_by, limit)


@router.get("/restaurants/{restaurant_id}/menu")
def menu(restaurant_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.get_menu(db, user, restaurant_id)
    except services.TwiggyError as e:
        _raise(e)


@router.get("/cart")
def cart(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.cart_summary(db, user)


class AddIn(BaseModel):
    dish_id: str
    quantity: int = 1
    replace_cart: bool = False


@router.post("/cart/items")
def cart_add(body: AddIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.add_to_cart(db, user, body.dish_id, body.quantity, body.replace_cart)
    except services.TwiggyError as e:
        _raise(e)


class QtyIn(BaseModel):
    quantity: int


@router.patch("/cart/items/{dish_id}")
def cart_qty(dish_id: str, body: QtyIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.set_cart_quantity(db, user, dish_id, body.quantity)
    except services.TwiggyError as e:
        _raise(e)


@router.delete("/cart")
def cart_clear(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return services.clear_cart(db, user)


class PreviewIn(BaseModel):
    address: str = ""


@router.post("/orders/preview")
def preview(body: PreviewIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.preview_order(db, user, body.address)
    except services.TwiggyError as e:
        _raise(e)


class PlaceIn(BaseModel):
    confirmation_id: str
    user_reconfirmed: bool = False


@router.post("/orders")
def place(body: PlaceIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.place_order(db, user, body.confirmation_id, body.user_reconfirmed)
    except services.TwiggyError as e:
        _raise(e)


@router.get("/orders")
def orders(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return {"orders": services.list_orders(db, user), "usual": services.usual_orders(db, user)}


@router.get("/orders/{order_id}")
def order(order_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.track_order(db, user, order_id)
    except services.TwiggyError as e:
        _raise(e)


@router.post("/orders/{order_id}/cancel")
def cancel(order_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return services.cancel_order(db, user, order_id)
    except services.TwiggyError as e:
        _raise(e)


@router.get("/orders/{order_id}/events")
async def order_events(order_id: str, user: User = Depends(current_user)):
    """Live tracking (G3): Server-Sent Events, one event per status change."""
    uid = user.id

    async def gen():
        last = None
        while True:
            with SessionLocal() as db:
                u = db.get(User, uid)
                try:
                    o = services.track_order(db, u, order_id)["order"]
                except services.TwiggyError as e:
                    yield f"event: error\ndata: {json.dumps(e.to_dict())}\n\n"
                    return
            if o["status"] != last:
                last = o["status"]
                yield f"data: {json.dumps(o)}\n\n"
            if last in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2)

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/cities")
def cities(db: Session = Depends(get_db)):
    names = sorted({r.city for r in db.scalars(select(Restaurant)).all()})
    return {"cities": names}


@router.get("/health")
def health():
    return {"ok": True}
