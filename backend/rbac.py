"""Role-Based Access Control (RBAC) for iMagnum 90+ AR Control Tower."""

from __future__ import annotations

from typing import Dict, Set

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


def normalize_role(role: str | None) -> str:
    if role and role in ROLE_PERMISSIONS:
        return role
    return "Administrator"


def has_permission(role: str, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get(normalize_role(role), set())


def get_permissions(role: str) -> list[str]:
    return sorted(ROLE_PERMISSIONS.get(normalize_role(role), set()))
