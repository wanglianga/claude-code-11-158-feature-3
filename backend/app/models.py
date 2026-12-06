"""Request models and authentication dependencies."""

from __future__ import annotations

from typing import Literal

from fastapi import Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field

from .db import connect

ROLE_LABEL = {
    "producer": "制片人",
    "reporter": "记者",
    "host": "主持人",
    "director": "导播",
    "operator": "热线接线员",
    "safety": "安全播出员",
}


def user_from_token(token: str | None):
    if not token:
        raise HTTPException(status_code=401, detail="缺少身份令牌（X-Token）")
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id,name,role,title,token FROM users WHERE token=?", (token,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=401, detail="身份令牌无效")
    return dict(row)


def current_user(
    request: Request,
    x_token: str | None = Header(default=None, alias="X-Token"),
    token: str | None = Query(default=None),
):
    header = x_token
    if header is None and request.headers.get("authorization", "").startswith("Bearer "):
        header = request.headers["authorization"][7:]
    return user_from_token(header or token)


def require(*roles: str):
    def dep(user=Depends(current_user)):
        if user["role"] not in roles:
            raise HTTPException(
                status_code=403,
                detail=f"当前身份为{ROLE_LABEL.get(user['role'], user['role'])}，无权执行该操作",
            )
        return user
    return dep


class ScriptIn(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    note: str | None = None


class ReturnIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class AudioIn(BaseModel):
    ready: bool


class OutlinePoint(BaseModel):
    key: str
    label: str
    sec: int = Field(ge=0, le=3600)


class OutlineIn(BaseModel):
    text: str = Field(default="", max_length=8000)
    points: list[OutlinePoint] = Field(default_factory=list)


class StartIn(BaseModel):
    segment_id: str


class StopIn(BaseModel):
    note: str | None = None


class ReorderIn(BaseModel):
    ordered_ids: list[str]


class ApproveIn(BaseModel):
    mode: Literal["compress", "withdraw"]
    withdraw_ids: list[str] = Field(default_factory=list)
    note: str | None = None


class ManualItem(BaseModel):
    id: str
    duration_sec: int = Field(ge=0, le=3600)


class ManualPlanIn(BaseModel):
    durations: list[ManualItem] = Field(default_factory=list)
    withdraw_ids: list[str] = Field(default_factory=list)
    note: str | None = None


class OverrideIn(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)


class TodoIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    segment_id: str | None = None


class ClockPauseIn(BaseModel):
    note: str | None = None


class ClockAdvanceIn(BaseModel):
    seconds: int = Field(ge=1, le=900)
    note: str | None = None


# ---------------------------------------------------------------- hotline
class CallRegisterIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=60)
    topic: str = Field(default="", max_length=200)
    contact_real: str = Field(default="", max_length=200)


class CallIdIn(BaseModel):
    call_id: str


class ConsentIn(BaseModel):
    call_id: str
    consent: bool


class DisconnectIn(BaseModel):
    call_id: str | None = None
    reason: str = Field(default="通话结束", max_length=200)


class CallerTextIn(BaseModel):
    call_id: str | None = None
    text: str = Field(min_length=1, max_length=500)


class HostTextIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class FlagIn(BaseModel):
    segment_id: int
    reason: str = Field(default="含隐私，安全员标记切除", max_length=200)


class SafetyResumeIn(BaseModel):
    call_id: str
    confirm_same_call: bool
    confirm_consent: bool


class HoldReleaseIn(BaseModel):
    note: str = Field(min_length=1, max_length=300)


class HotlineAdvanceIn(BaseModel):
    seconds: int = Field(ge=1, le=600)
