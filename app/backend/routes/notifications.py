"""Notification centre + web push endpoints (owner, 2026-12-02). Every route needs a signed-in user."""
from __future__ import annotations

import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.backend.database.connection import get_db
from app.backend.services import notifications as nt
from app.backend.services import web_push
from app.backend.services.auth_service import get_user_from_token

logger = logging.getLogger(__name__)
router = APIRouter()


def _user_id(authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)) -> int:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sign in to see notifications")
    user = get_user_from_token(authorization.removeprefix("Bearer ").strip(), db)
    if not user:
        raise HTTPException(status_code=401, detail="Sign in to see notifications")
    return int(user.id)


class ReadBody(BaseModel):
    ids: Optional[list[str]] = Field(default=None, max_length=200)


class SubKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class SubscribeBody(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: SubKeys


class UnsubscribeBody(BaseModel):
    endpoint: str = Field(max_length=1000)


class PrefsBody(BaseModel):
    push_enabled: Optional[bool] = None
    push_min_severity: Optional[str] = Field(default=None, pattern="^(high|medium)$")
    muted: Optional[list[str]] = Field(default=None, max_length=500)


@router.get("")
async def list_notifications(limit: int = 50, user_id: int = Depends(_user_id)):
    return await asyncio.to_thread(nt.list_for, user_id, limit)


@router.get("/unread-count")
async def unread_count(user_id: int = Depends(_user_id)):
    return {"unread": await asyncio.to_thread(nt.unread_count, user_id)}


@router.post("/read")
async def mark_read(body: ReadBody, user_id: int = Depends(_user_id)):
    n = await asyncio.to_thread(nt.mark_read, user_id, body.ids)
    return {"marked": n, "unread": await asyncio.to_thread(nt.unread_count, user_id)}


@router.get("/push/config")
async def push_config(user_id: int = Depends(_user_id)):
    pub, _ = web_push.keys()
    return {"enabled": web_push.enabled(), "public_key": pub if web_push.enabled() else None,
            "devices": len(await asyncio.to_thread(nt.devices, user_id))}


@router.post("/push/subscribe")
async def push_subscribe(body: SubscribeBody, request: Request, user_id: int = Depends(_user_id)):
    if not web_push.enabled():
        raise HTTPException(status_code=503, detail="Push notifications are not switched on yet")
    ok = await asyncio.to_thread(nt.subscribe, user_id, body.endpoint, body.keys.p256dh, body.keys.auth,
                                 request.headers.get("user-agent"))
    if not ok:
        raise HTTPException(status_code=400, detail="This browser's push subscription was not accepted")
    return {"subscribed": True}


@router.post("/push/unsubscribe")
async def push_unsubscribe(body: UnsubscribeBody, user_id: int = Depends(_user_id)):
    return {"removed": await asyncio.to_thread(nt.unsubscribe, user_id, body.endpoint)}


@router.post("/push/test")
async def push_test(user_id: int = Depends(_user_id)):
    return await asyncio.to_thread(nt.send_test, user_id)


@router.get("/prefs")
async def get_prefs(user_id: int = Depends(_user_id)):
    return await asyncio.to_thread(nt.get_prefs, user_id)


@router.put("/prefs")
async def put_prefs(body: PrefsBody, user_id: int = Depends(_user_id)):
    return await asyncio.to_thread(nt.set_prefs, user_id, body.push_enabled, body.push_min_severity, body.muted)
