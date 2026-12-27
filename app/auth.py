"""Password hashing and opaque bearer tokens.

One token type is used everywhere: the web app, the REST API and the MCP
endpoint all send `Authorization: Bearer <token>`. Tokens are random,
stored server-side, and map to exactly one user.
"""
import hashlib
import hmac
import secrets

from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .models import ApiToken, User

_ITER = 200_000


def hash_password(pw: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), _ITER).hex()
    return f"pbkdf2${_ITER}${salt}${h}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, it, salt, h = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(it)).hex()
        return hmac.compare_digest(calc, h)
    except Exception:
        return False


def issue_token(db: Session, user: User) -> str:
    tok = "tw_" + secrets.token_urlsafe(32)
    db.add(ApiToken(token=tok, user_id=user.id))
    db.commit()
    return tok


def user_for_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = db.get(ApiToken, token.strip())
    return db.get(User, row.user_id) if row else None


def current_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)) -> User:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    user = user_for_token(db, authorization.split(" ", 1)[1])
    if not user:
        raise HTTPException(401, "Invalid token")
    return user
