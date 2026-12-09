"""
app/backend/routes/deps.py
===========================
Shared FastAPI dependencies. `require_user` is the same Bearer-JWT-required
check `auth.py` defines locally as `_current_user` — extracted here so a
third route file (chat.py) doesn't duplicate it again. `auth.py`'s own
`_current_user` and `watchlist.py`'s optional-auth `_optional_user_id` are
left as-is (not a goal of this change to refactor working code).
"""

from __future__ import annotations

import hmac
import os
from typing import Optional, TYPE_CHECKING

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.backend.database import get_db
from app.backend.services.auth_service import get_user_from_token

if TYPE_CHECKING:
    from app.backend.database.models import User


def require_user(authorization: Optional[str] = Header(default=None),
                  db: Session = Depends(get_db)):
    """Dependency: extract and validate Bearer JWT, return User or raise 401."""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Missing or invalid Authorization header")
    token = authorization.removeprefix("Bearer ").strip()
    user = get_user_from_token(token, db)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                            detail="Invalid or expired token")
    return user


def require_admin(
    authorization: Optional[str] = Header(default=None),
    x_admin_secret: Optional[str] = Header(default=None, alias="X-Admin-Secret"),
    db: Session = Depends(get_db),
):
    """Dependency: require admin access.

    Admin access is granted via either:
    1. X-Admin-Secret header matching DB_UPLOAD_SECRET (service-to-service)
       → returns None (no user identity).
    2. A valid JWT from a user with role='admin' (Phase 3d) → returns User.

    Regular members are denied even with a valid JWT. This protects API key
    management and user administration endpoints from regular users.
    """
    admin_secret = os.environ.get("DB_UPLOAD_SECRET", "")

    # Check admin secret header (UTF-8 encode: hmac.compare_digest raises
    # TypeError on non-ASCII str operands — same bug already fixed in admin.py)
    if admin_secret and x_admin_secret:
        if hmac.compare_digest(admin_secret.encode("utf-8"),
                               x_admin_secret.encode("utf-8")):
            return None  # Admin access granted via secret

    # JWT path: only users promoted to role='admin' pass.
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        user = get_user_from_token(token, db)
        if user is not None and getattr(user, "role", "member") == "admin":
            return user

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Admin access required. Provide X-Admin-Secret header.",
    )


def model_accuracy_emails() -> frozenset[str]:
    """Sign-ins allowed to see Model Accuracy, from MODEL_ACCURACY_EMAILS
    (comma-separated). Kept in the environment, not the repo, so no address is
    committed. Unset means nobody."""
    raw = os.environ.get("MODEL_ACCURACY_EMAILS", "")
    return frozenset(e.strip().lower() for e in raw.split(",") if e.strip())


def can_view_model_accuracy(user) -> bool:
    email = (getattr(user, "email", None) or "").strip().lower()
    return bool(email) and email in model_accuracy_emails()


def require_model_accuracy_owner(
    authorization: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Dependency: a signed-in user whose email is on MODEL_ACCURACY_EMAILS.

    Deliberately narrower than require_admin: no service secret and no role
    grants it. Promoting a calibration changes every valuation, so only the
    named sign-ins may see or act on it."""
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        user = get_user_from_token(token, db)
        if user is not None and can_view_model_accuracy(user):
            return user
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                        detail="Model Accuracy is not available to this account.")


def operator_gate(
    authorization: Optional[str] = Header(default=None),
    x_admin_secret: Optional[str] = Header(default=None, alias="X-Admin-Secret"),
    db: Session = Depends(get_db),
) -> None:
    """Owner/scheduler jobs (screen refreshes and sweeps, the legacy committee graph, shared idea state) are for
    admins and the service secret only. Security review 2026-12-09 (B4): this is authorization, not billing -- it
    used to be a no-op while BILLING_ENFORCED was off, which opened every operator job to any signed-in account.
    Attach with `dependencies=[Depends(operator_gate)]`."""
    from app.backend.services import billing
    secret = os.environ.get("DB_UPLOAD_SECRET", "")
    service = bool(secret and x_admin_secret
                   and hmac.compare_digest(secret.encode("utf-8"), x_admin_secret.encode("utf-8")))
    user = None
    if not service and authorization and authorization.startswith("Bearer "):
        user = get_user_from_token(authorization.removeprefix("Bearer ").strip(), db)
    if service or (user is not None and billing._is_admin(user)):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                        detail={"code": "operator_only", "message": billing.OPERATOR_ONLY_MESSAGE})


def require_user_or_service(
    authorization: Optional[str] = Header(default=None),
    x_admin_secret: Optional[str] = Header(default=None, alias="X-Admin-Secret"),
    db: Session = Depends(get_db),
) -> Optional["User"]:
    """Dependency: accept EITHER a user JWT or the shared service secret.

    Returns the resolved User for JWT callers, or None for service calls
    (X-Admin-Secret matching DB_UPLOAD_SECRET — e.g. the cron dispatcher or
    the future Phase-4 scheduler service, which have no user identity).
    Raises 401 when neither is presented.

    Used by the research trigger endpoints: jobs are stamped with the
    triggering user's id for attribution and per-user rate limiting, while
    service-triggered jobs stay unowned (user_id NULL = global/scheduled).
    """
    admin_secret = os.environ.get("DB_UPLOAD_SECRET", "")
    if admin_secret and x_admin_secret:
        if hmac.compare_digest(admin_secret.encode("utf-8"),
                               x_admin_secret.encode("utf-8")):
            return None  # Service call — no user identity

    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
        user = get_user_from_token(token, db)
        if user is not None:
            return user

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required: Bearer token or X-Admin-Secret header",
    )
