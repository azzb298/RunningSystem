import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import db_session
from app.errors import ApiError
from app.models import AccessToken, Admin, AdminSchool, User, UserProfile, utcnow
from app.schemas import AdminLogin, MockLogin, WechatLogin

DB = Annotated[Session, Depends(db_session, scope="function")]
router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False)


def password_hash(password: str):
    salt = secrets.token_hex(16)
    digest = hashlib.scrypt(
        password.encode(), salt=salt.encode(), n=16384, r=8, p=1
    ).hex()
    return f"scrypt$16384$8$1${salt}${digest}"


def password_matches(password: str, stored: str):
    try:
        name, n, r, p, salt, expected = stored.split("$")
        if name != "scrypt" or (n, r, p) != ("16384", "8", "1"):
            return False
        digest = hashlib.scrypt(
            password.encode(), salt=salt.encode(), n=int(n), r=int(r), p=int(p)
        ).hex()
        return hmac.compare_digest(expected, digest)
    except (ValueError, TypeError):
        return False


@dataclass
class Principal:
    token: AccessToken
    user: User | None
    admin: Admin | None


def principal(
    db: DB, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
):
    if credentials is None:
        raise ApiError(401, "UNAUTHENTICATED", "请先登录")
    digest = hashlib.sha256(credentials.credentials.encode()).hexdigest()
    token = db.scalar(select(AccessToken).where(AccessToken.token_hash == digest))
    if token is None or token.revoked or token.expires_at <= utcnow():
        raise ApiError(401, "TOKEN_EXPIRED", "登录凭证无效或已过期")
    return Principal(
        token,
        db.get(User, token.user_id) if token.user_id else None,
        db.get(Admin, token.admin_id) if token.admin_id else None,
    )


def current_user(who: Annotated[Principal, Depends(principal)]):
    if who.user is None:
        raise ApiError(403, "USER_REQUIRED", "需要学生身份")
    return who.user


def current_admin(who: Annotated[Principal, Depends(principal)]):
    if who.admin is None:
        raise ApiError(403, "ADMIN_REQUIRED", "需要管理员身份")
    return who.admin


Student = Annotated[User, Depends(current_user)]
Staff = Annotated[Admin, Depends(current_admin)]


def current_manager(admin: Staff):
    if admin.role == "teacher":
        raise ApiError(403, "MANAGER_REQUIRED", "该操作需要学校管理员权限")
    return admin


Manager = Annotated[Admin, Depends(current_manager)]


def school_scope(db, admin, school_id):
    if admin.role != "platform" and db.get(AdminSchool, (admin.id, school_id)) is None:
        raise ApiError(403, "SCHOOL_SCOPE_DENIED", "无权操作此学校资源")


def issue_token(db, subject, is_admin=False):
    raw = secrets.token_urlsafe(32)
    expires = utcnow() + timedelta(hours=1 if is_admin else 24)
    db.add(
        AccessToken(
            token_hash=hashlib.sha256(raw.encode()).hexdigest(),
            admin_id=subject.id if is_admin else None,
            user_id=None if is_admin else subject.id,
            expires_at=expires,
        )
    )
    db.flush()
    return {
        "access_token": raw,
        "token_type": "bearer",
        "expires_at": expires,
        "subject_id": str(subject.id),
        "identity_kind": "admin" if is_admin else "student",
    }


def find_or_create_user(db, subject):
    # Transaction advisory lock serializes first login, without storing raw OpenID.
    from sqlalchemy import text

    lock = int.from_bytes(
        hashlib.sha256(subject.encode()).digest()[:8], "big", signed=True
    )
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock})
    user = db.scalar(select(User).where(User.external_subject == subject))
    if user is None:
        user = User(external_subject=subject)
        db.add(user)
        db.flush()
        db.add(UserProfile(user_id=user.id))
        db.flush()
    return user


def exchange_wechat_code(settings, code):
    if (
        not settings.wechat_app_id
        or not settings.wechat_app_secret
        or not settings.token_signing_key
    ):
        raise ApiError(503, "WECHAT_UNCONFIGURED", "真实微信登录尚未配置")
    try:
        # Keep HTTP client debug logging off: the endpoint uses query secrets.
        with httpx.Client(timeout=5, follow_redirects=False) as client:
            response = client.get(
                "https://api.weixin.qq.com/sns/jscode2session",
                params={
                    "appid": settings.wechat_app_id,
                    "secret": settings.wechat_app_secret,
                    "js_code": code,
                    "grant_type": "authorization_code",
                },
            )
            response.raise_for_status()
            payload = response.json()
        openid = payload.get("openid")
        if (
            payload.get("errcode", 0) != 0
            or not isinstance(openid, str)
            or not 1 <= len(openid) <= 128
        ):
            raise ValueError("invalid exchange")
        return (
            "wechat:"
            + hmac.new(
                settings.token_signing_key.encode(), openid.encode(), hashlib.sha256
            ).hexdigest()
        )
    except httpx.HTTPError:
        raise ApiError(
            503, "WECHAT_UNAVAILABLE", "微信登录服务暂不可用，请稍后重新获取 code 重试"
        ) from None
    except (ValueError, TypeError, AttributeError):
        raise ApiError(
            401, "WECHAT_LOGIN_FAILED", "微信登录未成功，请重新获取 code 后重试"
        ) from None


@router.post("/auth/mock")
def mock_login(payload: MockLogin, db: DB, request: Request):
    config = request.app.state.settings
    if config.app_env == "production" or config.auth_mode != "mock":
        raise ApiError(403, "MOCK_DISABLED", "当前环境禁止开发身份")
    user = find_or_create_user(db, "mock:" + payload.mock_subject)
    return {**issue_token(db, user), "mock": True}


@router.post("/auth/wechat")
def wechat_login(payload: WechatLogin, db: DB, request: Request):
    if request.app.state.settings.auth_mode != "wechat":
        raise ApiError(
            409, "WECHAT_MODE_DISABLED", "当前为开发身份模式，请使用开发登录入口"
        )
    subject = exchange_wechat_code(request.app.state.settings, payload.code)
    return {**issue_token(db, find_or_create_user(db, subject)), "mock": False}


@router.post("/auth/admin")
def admin_login(payload: AdminLogin, db: DB):
    admin = db.scalar(select(Admin).where(Admin.username == payload.username))
    stored = admin.password_hash if admin else password_hash("unavailable-account")
    if not password_matches(payload.password, stored) or admin is None:
        raise ApiError(401, "INVALID_CREDENTIALS", "账号或密码不正确")
    return issue_token(db, admin, True)


@router.post("/auth/logout", status_code=204)
def logout(db: DB, who: Annotated[Principal, Depends(principal)]):
    who.token.revoked = True
