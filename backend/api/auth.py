"""GitHub OAuth and dashboard session authentication.

Session 8: Provides OAuth login via the GitHub App ("Sign in with GitHub"):
- ``GET /auth/github/login``: returns the GitHub authorization URL and anti-CSRF state.
- ``POST /auth/github/callback``: exchanges the OAuth code, queries user identity
  and accessible installations live, upserts User and UserInstallation records,
  and issues a 30-day HS256 session JWT.
- ``GET /auth/me``: returns the currently authenticated user profile and installations.
- ``POST /auth/logout``: invalidate existing sessions and clear the cookie.

OAuth credentials are encrypted at rest and used for live user-scoped repository
authorization. Installation credentials are reserved for automated app work.
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.db.database import get_db
from backend.db.models import Installation, User, UserInstallation
from backend.services.authorization import github_read, store_tokens, is_manager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

_JWT_EXPIRY_DAYS = 30
_JWT_ALGORITHM = "HS256"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class CallbackRequest(BaseModel):
    code: str
    state: str | None = None


# --------------------------------------------------------------------------- #
# Auth dependency: get_current_user
# --------------------------------------------------------------------------- #


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """Validate the session JWT from the ``session_jwt`` cookie.

    Raises HTTP 401 on missing, expired, or invalid tokens.
    """
    token = request.cookies.get("session_jwt")
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing session cookie.",
        )
    settings = get_settings()

    try:
        secret = settings.require("session_secret")
    except RuntimeError as exc:
        logger.error("Auth failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Session secret is not configured on the server.",
        ) from exc

    try:
        payload = jwt.decode(token, secret, algorithms=[_JWT_ALGORITHM])
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session token has expired.",
        ) from exc
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid session token: {exc}",
        ) from exc

    user_id = payload.get("user_id")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token payload is missing user_id.",
        )

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User belonging to this token no longer exists.",
        )

    if payload.get("session_version", 0) != user.session_version:
        raise HTTPException(401, "Session was revoked; sign in again.")

    return user


# --------------------------------------------------------------------------- #
# Endpoints
# --------------------------------------------------------------------------- #


@router.get("/github/login")
def github_login(response: Response) -> dict[str, str]:
    """Return the GitHub OAuth authorization URL and set an httpOnly anti-CSRF state cookie."""
    settings = get_settings()
    client_id = settings.github_app_client_id
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GITHUB_APP_CLIENT_ID is not configured.",
        )

    state = secrets.token_urlsafe(32)
    response.set_cookie(
        key="oauth_state",
        value=state,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    url = (
        f"https://github.com/login/oauth/authorize"
        f"?client_id={client_id}&state={state}&prompt=select_account"
    )
    return {"url": url, "state": state}


@router.post("/github/callback")
def github_callback(
    req: CallbackRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Exchange an OAuth authorization code for a session JWT with server-side CSRF validation.

    1. Validates and deletes the single-use httpOnly ``oauth_state`` cookie via constant-time compare.
    2. Exchanges ``code`` with GitHub for a temporary user access token.
    3. Queries ``GET /user`` for identity.
    4. Queries ``GET /user/installations`` to discover visible installations.
    5. Upserts ``User`` and updates ``UserInstallation`` links.
    6. Issues an HS256 session JWT valid for 30 days.
    """
    cookie_state = request.cookies.get("oauth_state")
    response.delete_cookie("oauth_state")  # Single-use: always invalidate on attempt

    if not cookie_state or not req.state or not secrets.compare_digest(cookie_state, req.state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or missing OAuth state parameter.",
        )

    settings = get_settings()

    try:
        client_id = settings.require("github_app_client_id")
        client_secret = settings.require("github_app_client_secret")
        session_secret = settings.require("session_secret")
    except RuntimeError as exc:
        logger.error("OAuth callback failed configuration check: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc

    # Step 1: Exchange code for user token
    token_url = "https://github.com/login/oauth/access_token"
    token_payload = {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": req.code,
    }
    if req.state:
        token_payload["state"] = req.state

    try:
        with httpx.Client(timeout=15) as client:
            token_resp = client.post(token_url, json=token_payload, headers={"Accept": "application/json"})
            token_resp.raise_for_status()
            token_data = token_resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("GitHub OAuth exchange failed (%s).", type(exc).__name__)
        raise HTTPException(502, "GitHub token exchange is unavailable.") from None

    if not isinstance(token_data, dict):
        raise HTTPException(502, "Invalid GitHub token response.")
    user_token = token_data.get("access_token")
    if not isinstance(user_token, str) or not user_token:
        raise HTTPException(400, "GitHub did not authorize sign-in.")
    if ("refresh_token" in token_data and not isinstance(token_data["refresh_token"], str)
        or "expires_in" in token_data and (
            type(token_data["expires_in"]) is not int or not 0 < token_data["expires_in"] <= 31536000
        )):
        raise HTTPException(502, "Invalid GitHub token response.")

    with httpx.Client(timeout=15) as client:
        gh_user = github_read(client, user_token, "/user")
        if (not isinstance(gh_user, dict) or type(gh_user.get("id")) is not int
            or not 0 < gh_user["id"] <= 2147483647
            or not isinstance(gh_user.get("login"), str) or not 0 < len(gh_user["login"]) <= 255
            or gh_user.get("avatar_url") is not None and (
                not isinstance(gh_user["avatar_url"], str) or len(gh_user["avatar_url"]) > 1024
            )):
            raise HTTPException(502, "Invalid GitHub user identity.")
        installations_data = _installation_inventory(
            lambda params: github_read(client, user_token, "/user/installations", params=params)
        )

    # Step 4: Upsert user and encrypted, user-scoped GitHub credentials.
    github_user_id = gh_user["id"]
    github_login = gh_user["login"]
    avatar_url = gh_user.get("avatar_url")

    user = (
        db.query(User)
        .filter(User.github_user_id == github_user_id)
        .first()
    )
    if user is None:
        user = User(
            github_user_id=github_user_id,
            github_login=github_login,
            avatar_url=avatar_url,
        )
        db.add(user)
    else:
        user.github_login = github_login
        user.avatar_url = avatar_url
        user.last_login_at = _utcnow()

    try:
        store_tokens(user, token_data)
        db.flush()
        active_inst_ids = _sync_installations(db, user, user_token, installations_data)
    except Exception:
        db.rollback()
        raise

    # Step 5: Issue session JWT
    now = _utcnow()
    exp = now + timedelta(days=_JWT_EXPIRY_DAYS)
    payload = {
        "sub": str(user.id),
        "user_id": user.id,
        "github_login": user.github_login,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "session_version": user.session_version,
    }
    session_token = jwt.encode(payload, session_secret, algorithm=_JWT_ALGORITHM)

    logger.info(
        "OAuth login successful for user %s (id=%d, %d installations synced).",
        user.github_login,
        user.id,
        len(active_inst_ids),
    )

    response.set_cookie(
        key="session_jwt",
        value=session_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=_JWT_EXPIRY_DAYS * 24 * 3600,
    )

    return {
        "user": {
            "id": user.id,
            "github_user_id": user.github_user_id,
            "github_login": user.github_login,
            "avatar_url": user.avatar_url,
        },
    }


def _installation_inventory(fetch_page) -> list[dict]:
    items = []
    seen = set()
    total = None
    for page in range(1, 101):
        data = fetch_page({"per_page": 100, "page": page})
        batch = data.get("installations") if isinstance(data, dict) else None
        count = data.get("total_count") if isinstance(data, dict) else None
        if (not isinstance(batch, list) or len(batch) > 100
            or type(count) is not int or not 0 <= count <= 10000
            or total is not None and count != total
            or len(items) + len(batch) > count):
            raise HTTPException(502, "Invalid installation inventory from GitHub.")
        total = count
        for item in batch:
            if (not isinstance(item, dict) or type(item.get("id")) is not int
                or not 0 < item["id"] <= 2147483647 or item["id"] in seen
                or not isinstance(item.get("account"), dict)):
                raise HTTPException(502, "Invalid installation metadata from GitHub.")
            account = item["account"]
            for value, maximum in ((account.get("login"), 255), (account.get("type"), 32),
                                   (item.get("app_slug", ""), 255), (item.get("repository_selection", "selected"), 32)):
                if not isinstance(value, str) or len(value) > maximum:
                    raise HTTPException(502, "Invalid installation metadata from GitHub.")
            seen.add(item["id"])
        items.extend(batch)
        if len(items) == total:
            return items
        if not batch:
            break
    raise HTTPException(502, "Incomplete installation inventory from GitHub.")


def _sync_installations(db: Session, user: User, token: str, installations_data: list[dict]) -> set[int]:
    # Refresh user_installations links live
    active_inst_ids = set()
    for inst_item in installations_data:
        if not isinstance(inst_item, dict) or type(inst_item.get('id')) is not int or inst_item['id'] <= 0 or not isinstance(inst_item.get('account'), dict):
            raise HTTPException(502, 'Invalid installation metadata from GitHub.')
        inst_id = inst_item["id"]
        active_inst_ids.add(inst_id)
        account = inst_item.get("account", {})

        # Ensure installation row exists
        inst_row = db.get(Installation, inst_id)
        if inst_row is None:
            inst_row = Installation(
                id=inst_id,
                account_login=account.get("login", ""),
                account_type=account.get("type", "User"),
                app_slug=inst_item.get("app_slug", ""),
                target_type=inst_item.get("repository_selection", "selected"),
            )
            db.add(inst_row)
            db.flush()

        inst_row.account_login = account.get("login", inst_row.account_login)
        inst_row.account_type = account.get("type", inst_row.account_type)
        inst_row.app_slug = inst_item.get("app_slug", inst_row.app_slug)
        inst_row.target_type = inst_item.get("repository_selection", inst_row.target_type)
        inst_row.uninstalled_at = None
        if "suspended_at" in inst_item:
            value = inst_item["suspended_at"]
            if value is not None and not isinstance(value, str):
                raise HTTPException(502, 'Invalid installation suspension metadata from GitHub.')
            try:
                inst_row.suspended_at = datetime.fromisoformat(value.replace("Z", "+00:00")) if value is not None else None
            except ValueError as exc:
                raise HTTPException(502, 'Invalid installation suspension metadata from GitHub.') from exc

        # Link user to installation
        existing_link = (
            db.query(UserInstallation)
            .filter(
                UserInstallation.user_id == user.id,
                UserInstallation.installation_id == inst_id,
            )
            .first()
        )
        role = "admin" if is_manager(token, user.github_login, account.get("login", ""), account.get("type", "User")) else "member"
        if existing_link is None:
            db.add(
                UserInstallation(
                    user_id=user.id,
                    installation_id=inst_id,
                    role=role,
                )
            )
        else:
            existing_link.role = role

    # Remove links to installations the user no longer has access to
    (
        db.query(UserInstallation)
        .filter(
            UserInstallation.user_id == user.id,
            ~UserInstallation.installation_id.in_(active_inst_ids),
        )
        .delete(synchronize_session=False)
    )
    db.commit()

    db.expire(user, ["installation_links"])
    return active_inst_ids


@router.get("/me")
def get_me(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return the profile and active installations of the logged-in user."""
    installations = [
        {
            "id": link.installation.id,
            "account_login": link.installation.account_login,
            "account_type": link.installation.account_type,
            "target_type": link.installation.target_type,
            "role": link.role,
            "suspended": link.installation.suspended_at is not None,
        }
        for link in current_user.installation_links
        if link.installation and not link.installation.uninstalled_at
    ]

    return {
        "id": current_user.id,
        "github_user_id": current_user.github_user_id,
        "github_login": current_user.github_login,
        "avatar_url": current_user.avatar_url,
        "installations": installations,
    }


@router.get("/installation-url")
def installation_url(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Public App metadata, never credentials; usable before first installation."""
    import re
    slug = get_settings().github_app_slug
    if not slug:
        from backend.db.models import Installation
        known = db.query(Installation).filter(Installation.app_slug != "").order_by(Installation.id).first()
        slug = known.app_slug if known else ""
    if not re.fullmatch(r"[A-Za-z0-9-]+", slug):
        raise HTTPException(503, "GitHub App installation URL is not configured. Set GITHUB_APP_SLUG on the server.")
    return {"url": f"https://github.com/apps/{slug}/installations/new"}


@router.post("/installations/refresh")
def refresh_installations(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """Reconcile access from GitHub, never from setup-URL query parameters."""
    from backend.services.authorization import user_token, github_json
    token = user_token(current_user)
    items = _installation_inventory(lambda params: github_json(token, "/user/installations", params=params))
    try:
        _sync_installations(db, current_user, token, items)
    except HTTPException:
        db.rollback()
        raise
    except (KeyError, ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(502, "Invalid installation metadata from GitHub.") from exc
    return get_me(current_user)


@router.post("/logout")
def logout(response: Response, request: Request, db: Session = Depends(get_db)) -> dict[str, str]:
    """Acknowledge user logout and clear session cookie."""
    settings = get_settings()
    try:
        user = get_current_user(request, db)
    except HTTPException:
        user = None
    if user:
        user.session_version += 1
        db.commit()
    response.delete_cookie("session_jwt", httponly=True, secure=settings.cookie_secure, samesite="lax")
    return {"status": "ok"}
