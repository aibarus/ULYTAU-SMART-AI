from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlmodel import Session, func, select

from ..auth import (ROLES, Principal, admin, check_password, current, hash_password, make_token, new_api_key,
                    user_dict)
from ..context import AppContext, get_ctx
from ..locale import LANGS
from ..models import ApiKey, User

router = APIRouter(prefix="/api", tags=["auth"])

MODULES = ("yellow_line", "parking")


class SetupIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=4, max_length=128)
    language: str = "kk"
    modules: list[str] = Field(default_factory=lambda: list(MODULES))


class LoginIn(BaseModel):
    username: str
    password: str


class UserIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=4, max_length=128)
    role: str = "viewer"
    language: str = "kk"


class UserPatch(BaseModel):
    username: str | None = None
    password: str | None = None
    role: str | None = None
    language: str | None = None


class MePatch(BaseModel):
    language: str | None = None
    password: str | None = None


class KeyIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    scope: str = "read"


def _user_count(s: Session) -> int:
    return s.exec(select(func.count()).select_from(User)).one()


def _check_lang(lang: str | None) -> None:
    if lang is not None and lang not in LANGS:
        raise HTTPException(422, f"language must be one of {', '.join(LANGS)}")


def _check_role(role: str | None) -> None:
    if role is not None and role not in ROLES:
        raise HTTPException(422, f"role must be one of {', '.join(ROLES)}")


@router.get("/setup/status")
def setup_status(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return {"needs_setup": _user_count(s) == 0}


@router.post("/setup")
def setup(body: SetupIn, ctx: AppContext = Depends(get_ctx)):
    _check_lang(body.language)
    mods = [m for m in body.modules if m in MODULES]
    with Session(ctx.db) as s:
        if _user_count(s) > 0:
            raise HTTPException(409, "setup is already done")
        u = User(username=body.username.strip(), password_hash=hash_password(body.password), role="admin",
                 language=body.language)
        s.add(u)
        s.commit()
        s.refresh(u)
    ctx.settings.update({"language_default": body.language, "modules_enabled": mods or list(MODULES)})
    return {"token": make_token(ctx.secret, u), "user": user_dict(u)}


LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}


@router.post("/login/local")
def login_local(request: Request, ctx: AppContext = Depends(get_ctx)):
    """No password on the computer that runs the server: a request from localhost is signed in as
    the first admin. Other computers on the LAN still need a password. Switch off with the setting
    `auth.local_auto_login = false`."""
    host = request.client.host if request.client else ""
    if host not in LOCAL_HOSTS or not ctx.settings.get("auth.local_auto_login", True):
        raise HTTPException(403, "password required")
    with Session(ctx.db) as s:
        u = s.exec(select(User).where(User.role == "admin").order_by(User.id)).first()
    if u is None:
        raise HTTPException(409, "no admin yet: finish setup first")
    return {"token": make_token(ctx.secret, u), "user": user_dict(u)}


@router.post("/login")
def login(body: LoginIn, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        u = s.exec(select(User).where(User.username == body.username.strip())).first()
    if u is None or not check_password(body.password, u.password_hash):
        raise HTTPException(401, "invalid username or password")
    return {"token": make_token(ctx.secret, u), "user": user_dict(u)}


@router.get("/users/me")
def me(p: Principal = Depends(current)):
    return {"id": p.id, "username": p.username, "role": p.role, "language": p.language}


@router.put("/users/me")
def update_me(body: MePatch, p: Principal = Depends(current), ctx: AppContext = Depends(get_ctx)):
    if p.via != "jwt":
        raise HTTPException(403, "API keys have no profile")
    _check_lang(body.language)
    with Session(ctx.db) as s:
        u = s.get(User, p.id)
        if body.language:
            u.language = body.language
        if body.password:
            if len(body.password) < 4:
                raise HTTPException(422, "password is too short")
            u.password_hash = hash_password(body.password)
        s.add(u)
        s.commit()
        s.refresh(u)
        return user_dict(u)


@router.get("/users", dependencies=[Depends(admin)])
def list_users(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return [user_dict(u) for u in s.exec(select(User).order_by(User.id)).all()]


@router.post("/users", dependencies=[Depends(admin)], status_code=201)
def create_user(body: UserIn, ctx: AppContext = Depends(get_ctx)):
    _check_lang(body.language)
    _check_role(body.role)
    with Session(ctx.db) as s:
        if s.exec(select(User).where(User.username == body.username.strip())).first():
            raise HTTPException(409, "username is taken")
        u = User(username=body.username.strip(), password_hash=hash_password(body.password), role=body.role,
                 language=body.language)
        s.add(u)
        s.commit()
        s.refresh(u)
        return user_dict(u)


def _admins(s: Session) -> int:
    return s.exec(select(func.count()).select_from(User).where(User.role == "admin")).one()


@router.put("/users/{uid}", dependencies=[Depends(admin)])
def update_user(uid: int, body: UserPatch, ctx: AppContext = Depends(get_ctx)):
    _check_lang(body.language)
    _check_role(body.role)
    with Session(ctx.db) as s:
        u = s.get(User, uid)
        if u is None:
            raise HTTPException(404, "user not found")
        if body.role and body.role != "admin" and u.role == "admin" and _admins(s) <= 1:
            raise HTTPException(409, "the last administrator cannot be demoted")
        if body.username and body.username.strip() != u.username:
            if s.exec(select(User).where(User.username == body.username.strip())).first():
                raise HTTPException(409, "username is taken")
            u.username = body.username.strip()
        if body.role:
            u.role = body.role
        if body.language:
            u.language = body.language
        if body.password:
            u.password_hash = hash_password(body.password)
        s.add(u)
        s.commit()
        s.refresh(u)
        return user_dict(u)


@router.delete("/users/{uid}", status_code=204)
def delete_user(uid: int, p: Principal = Depends(admin), ctx: AppContext = Depends(get_ctx)):
    if uid == p.id:
        raise HTTPException(409, "you cannot delete yourself")
    with Session(ctx.db) as s:
        u = s.get(User, uid)
        if u is None:
            raise HTTPException(404, "user not found")
        if u.role == "admin" and _admins(s) <= 1:
            raise HTTPException(409, "the last administrator cannot be deleted")
        s.delete(u)
        s.commit()
    return Response(status_code=204)


def _key_dto(k: ApiKey, key: str | None = None) -> dict:
    d = {"id": k.id, "name": k.name, "scope": k.scope, "created_ts": k.created_ts, "last_used_ts": k.last_used_ts}
    if key:
        d["key"] = key
    return d


@router.get("/api-keys", dependencies=[Depends(admin)])
def list_keys(ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        return [_key_dto(k) for k in s.exec(select(ApiKey).order_by(ApiKey.id)).all()]


@router.post("/api-keys", status_code=201)
def create_key(body: KeyIn, p: Principal = Depends(admin), ctx: AppContext = Depends(get_ctx)):
    if body.scope not in ("read", "ingest"):
        raise HTTPException(422, "scope must be read or ingest")
    key, hashed = new_api_key()
    with Session(ctx.db) as s:
        k = ApiKey(name=body.name.strip(), scope=body.scope, key_hash=hashed, prefix=key[:7], created_ts=time.time(),
                   user_id=p.id if p.id > 0 else None)
        s.add(k)
        s.commit()
        s.refresh(k)
        return _key_dto(k, key)


@router.delete("/api-keys/{kid}", dependencies=[Depends(admin)], status_code=204)
def delete_key(kid: int, ctx: AppContext = Depends(get_ctx)):
    with Session(ctx.db) as s:
        k = s.get(ApiKey, kid)
        if k is None:
            raise HTTPException(404, "API key not found")
        s.delete(k)
        s.commit()
    return Response(status_code=204)
