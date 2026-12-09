"""Role-Based Access Control (RBAC), Password Hashing, and Signed Session Tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Dict, Optional, Set

ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    "Administrator": {
        "view_dashboard",
        "view_leadership",
        "manage_clients",
        "upload_aging",
        "edit_claims",
        "manage_findings",
        "manage_rcas",
        "manage_actions",
        "manage_recoveries",
        "send_escalations",
        "export_reports",
        "view_audit",
        "manage_users",
    },
    "Operations Manager": {
        "view_dashboard",
        "view_leadership",
        "manage_clients",
        "upload_aging",
        "edit_claims",
        "manage_findings",
        "manage_rcas",
        "manage_actions",
        "manage_recoveries",
        "send_escalations",
        "export_reports",
        "view_audit",
    },
    "Supervisor": {
        "view_dashboard",
        "upload_aging",
        "edit_claims",
        "manage_findings",
        "manage_rcas",
        "manage_actions",
        "manage_recoveries",
        "send_escalations",
        "export_reports",
    },
    "AR Analyst": {
        "view_dashboard",
        "edit_claims",
        "manage_findings",
        "manage_actions",
        "manage_recoveries",
        "export_reports",
    },
    "Leadership": {
        "view_dashboard",
        "view_leadership",
        "export_reports",
        "view_audit",
    },
}

DEFAULT_ROLE_ACTORS: Dict[str, str] = {
    "Administrator": "Sriram Levan",
    "Operations Manager": "Maya Patel",
    "Supervisor": "Derek Vance",
    "AR Analyst": "Priya Nair",
    "Leadership": "Robert Sterling",
}

_SESSION_SECRET = os.environ.get("CONTROL_TOWER_SECRET", "imagnum-90plus-control-tower-session-key").encode("utf-8")


def normalize_role(role: str | None) -> str:
    if role and role in ROLE_PERMISSIONS:
        return role
    return "Administrator"


def has_permission(role: str, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get(normalize_role(role), set())


def get_permissions(role: str) -> list[str]:
    return sorted(ROLE_PERMISSIONS.get(normalize_role(role), set()))


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Hash a password with PBKDF2-HMAC-SHA256."""
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${s}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or "$" not in stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
        return False
    _, salt, expected_hex = parts
    candidate = hash_password(password, salt).split("$")[2]
    return hmac.compare_digest(candidate, expected_hex)


def create_session_token(user: Dict[str, Any], ttl_seconds: int = 86400 * 7) -> str:
    payload = {
        "uid": user["id"],
        "username": user["username"],
        "full_name": user["full_name"],
        "role": normalize_role(user["role"]),
        "exp": int(time.time()) + ttl_seconds,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def verify_session_token(token: str) -> Optional[Dict[str, Any]]:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(_SESSION_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None
