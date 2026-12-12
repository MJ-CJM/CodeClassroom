import re
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.auth import COOKIE_NAME, authenticated_user, current_user, hash_password, serialize_user, token_digest, verify_password
from app.config import settings
from app.password_policy import MIN_PASSWORD_LENGTH, MAX_PASSWORD_LENGTH
from app.db import get_db
from app.models import SessionToken, User, utcnow
from app.schemas import RequestBody

router = APIRouter(prefix="/auth", tags=["auth"])
_attempts = defaultdict(deque)
_lock = Lock()
_dummy_hash = hash_password("timing-placeholder-password")
_english_name = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,79}")
_login_error = "账号或密码错误；英文名重名时请改用学号登录"


class LoginBody(RequestBody):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class PasswordBody(RequestBody):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


def limit_login(key: str, limit: int, *, record: bool = True):
    now = time.monotonic()
    with _lock:
        if len(_attempts) > 10000:
            for expired in [k for k, q in _attempts.items() if not q or q[-1] < now - 600]:
                del _attempts[expired]
            if len(_attempts) > 10000:
                raise HTTPException(429, "登录请求过多，请稍后再试")
        queue = _attempts[key]
        while queue and queue[0] < now - 600:
            queue.popleft()
        if len(queue) >= limit:
            raise HTTPException(429, "登录尝试过多，请 10 分钟后再试")
        if record:
            queue.append(now)


def login_user(db: Session, identifier: str) -> User | None:
    # Existing account names always win, including disabled accounts. Never try
    # another person's display name after a password mismatch.
    username_query = select(User).where(func.lower(User.username) == identifier.lower())
    user = db.scalar(username_query.with_for_update().execution_options(populate_existing=True))
    if user is not None or not _english_name.fullmatch(identifier):
        return user
    alias_condition = (
        User.role == "student",
        func.lower(func.trim(User.name)) == identifier.lower(),
    )
    # Include inactive students when detecting duplicate display names. Locks
    # refresh credentials after concurrent resets and keep the chosen name stable.
    candidates = db.scalars(select(User).where(*alias_condition).order_by(User.id).limit(2)
                            .with_for_update().execution_options(populate_existing=True)).all()
    if len(candidates) != 1:
        return None
    candidate = candidates[0]
    # READ COMMITTED can wait for a renamed row. Recheck uniqueness and original
    # username precedence after acquiring the candidate lock, before verification.
    if db.scalar(username_query.with_only_columns(User.id)) is not None:
        return None
    alias_ids = db.scalars(select(User.id).where(*alias_condition).order_by(User.id).limit(2)).all()
    if (alias_ids != [candidate.id] or candidate.role != "student"
            or not _english_name.fullmatch(candidate.name.strip())
            or candidate.name.strip().lower() != identifier.lower()):
        return None
    return candidate


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response, db: Session = Depends(get_db)):
    identifier = body.username.strip()
    limit_login("identity:" + identifier.casefold(), 15)
    # Only trust the transport peer; forwarded headers are not accepted as authority.
    limit_login("ip:" + (request.client.host if request.client else "unknown"), 300)
    # Both account names and aliases share the same account lock/failure budget.
    user = login_user(db, identifier)
    account_key = "account:" + user.id if user else None
    if account_key:
        limit_login(account_key, 15, record=False)
    valid = verify_password(user.password_hash if user else _dummy_hash, body.password)
    if not user or not user.active or not valid:
        if account_key:
            limit_login(account_key, 15)
        raise HTTPException(401, _login_error)
    with _lock:
        _attempts.pop(account_key, None)
    token = secrets.token_urlsafe(32)
    db.add(SessionToken(token_hash=token_digest(token), user_id=user.id, expires_at=utcnow() + timedelta(hours=settings.session_hours)))
    db.commit()
    response.set_cookie(COOKIE_NAME, token, max_age=settings.session_hours * 3600, httponly=True, secure=settings.cookie_secure, samesite="lax", path="/api")
    return serialize_user(user)


@router.get("/me")
def me(user: User = Depends(authenticated_user)):
    return serialize_user(user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = request.cookies.get(COOKIE_NAME)
    if token:
        db.execute(delete(SessionToken).where(SessionToken.token_hash == token_digest(token)))
        db.commit()
    response.delete_cookie(COOKIE_NAME, path="/api", secure=settings.cookie_secure, httponly=True, samesite="lax")


@router.post("/password", status_code=204)
def password(body: PasswordBody, response: Response, user: User = Depends(authenticated_user), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.id == user.id).with_for_update().execution_options(populate_existing=True))
    if not user or not user.active:
        raise HTTPException(401, "账号已停用")
    if not verify_password(user.password_hash, body.current_password):
        raise HTTPException(400, "原密码错误")
    if body.current_password == body.new_password:
        raise HTTPException(422, "新密码不能与原密码相同")
    user.password_hash = hash_password(body.new_password)
    user.must_change_password = False
    db.execute(delete(SessionToken).where(SessionToken.user_id == user.id))
    db.commit()
    response.delete_cookie(COOKIE_NAME, path="/api")


class ProfileBody(RequestBody):
    name: str = Field(min_length=1, max_length=100)


@router.patch("/me")
def profile(body: ProfileBody, user: User = Depends(current_user), db: Session = Depends(get_db)):
    user.name = body.name.strip()
    if not user.name:
        raise HTTPException(422, "姓名不能为空")
    db.commit()
    return serialize_user(user)
