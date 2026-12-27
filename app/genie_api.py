"""HTTP endpoints for the Genie web app: streaming chat over Server-Sent Events."""
import json
import secrets

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import config
from .agent import Conversation, Genie
from .auth import current_user
from .models import User

router = APIRouter(prefix="/api/genie")
_conversations: dict[str, Conversation] = {}  # in-memory; fine for a single instance demo
_genie: Genie | None = None


def genie(request: Request) -> Genie:
    global _genie
    if _genie is None:
        base = str(request.base_url).rstrip("/")
        _genie = Genie(base_url=base)
    return _genie


class ChatIn(BaseModel):
    message: str
    conversation_id: str | None = None


@router.post("/chat")
async def chat(body: ChatIn, request: Request, user: User = Depends(current_user),
               authorization: str = Header()):
    token = authorization.split(" ", 1)[1]
    cid = body.conversation_id or "c_" + secrets.token_urlsafe(8)
    key = f"{user.id}:{cid}"
    conv = _conversations.get(key) or Conversation(token=token)
    _conversations[key] = conv
    g = genie(request)

    async def gen():
        yield f"event: meta\ndata: {json.dumps({'conversation_id': cid})}\n\n"
        if not config.LLM_API_KEY:
            msg = ("Genie has no LLM key. Set GROQ_API_KEY, or LLM_PROVIDER plus its key, and restart the server. "
                   "The MCP tools and the cart still work without it.")
            yield f"data: {json.dumps({'type': 'error', 'message': msg})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
            return
        try:
            async for ev in g.run_turn(conv, body.message):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # surface LLM/key problems to the UI instead of hanging
            while isinstance(e, BaseExceptionGroup) and e.exceptions:
                e = e.exceptions[0]
            yield f"data: {json.dumps({'type': 'error', 'message': f'{type(e).__name__}: {e}'[:400]})}\n\n"
            yield f"data: {json.dumps({'type': 'done'})}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.post("/reset")
async def reset(body: ChatIn, user: User = Depends(current_user)):
    _conversations.pop(f"{user.id}:{body.conversation_id}", None)
    return {"ok": True}


@router.get("/model")
async def genie_model():
    """Which LLM Genie is using. Never returns the key."""
    g = Genie()
    await g._resolve_model()
    return {"provider": config.LLM_PROVIDER, "model": g.model, "has_key": bool(config.LLM_API_KEY)}
