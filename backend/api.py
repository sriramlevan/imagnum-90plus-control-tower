"""REST API Router for iMagnum 90+ AR Control Tower."""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlparse

from backend.ai_engine import (
    answer_ai_query,
    draft_ai_escalation_email,
    draft_ai_finding_email,
    generate_ai_recommendations,
    score_claim,
)
from backend.db import (
    ACTION_CODES,
    AGING_BUCKETS,
    BUCKETS_90_PLUS,
    INVENTORY_STATUSES,
    ROLES,
    STATUS_CODES,
    bucket_from_days,
    build_claim_where,
    classify_tfl,
    get_app_env,
    get_conn,
    get_database_url,
    is_yet_to_address,
    log_audit,
    sync_current_month_trend,
)
from backend.exporter import (
    build_csv_bytes,
    build_printable_report_html,
    build_xlsx_bytes,
)
from backend.importer import (
    AgingValidationError,
    compare_upload_batches,
    delete_upload_batch,
    import_aging_file,
)
from backend.rbac import (
    DEFAULT_ROLE_ACTORS,
    create_session_token,
    get_permissions,
    has_permission,
    hash_password,
    normalize_role,
    verify_password,
    verify_session_token,
)

FILTER_KEYS = (
    "client_id",
    "client",
    "payer",
    "provider",
    "location",
    "collector",
    "priority",
    "status_code",
    "action_code",
    "aging_bucket",
    "inventory_status",
    "tfl_status",
    "hide_moved_findings",
    "queue",
    "search",
)


def extract_filters(query: Dict[str, List[str]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k in FILTER_KEYS:
        vals = query.get(k)
        if vals and vals[0].strip():
            out[k] = vals[0].strip()
    return out


def _delete_claims_by_ids(conn: Any, raw_claim_ids: List[str]) -> Tuple[int, float]:
    """Delete claims and finding links in SQL chunks; returns (deleted_count, removed_balance)."""
    seen = set()
    claim_ids: List[str] = []
    for raw in raw_claim_ids:
        cid = str(raw or "").strip()
        if cid and cid not in seen:
            seen.add(cid)
            claim_ids.append(cid)
    if not claim_ids:
        return 0, 0.0

    total_deleted = 0
    removed_balance = 0.0
    chunk_size = 250
    for idx in range(0, len(claim_ids), chunk_size):
        chunk = claim_ids[idx : idx + chunk_size]
        ph = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT claim_id, claim_balance FROM claims WHERE claim_id IN ({ph})",
            tuple(chunk),
        ).fetchall()
        if not rows:
            continue
        matched_ids = [r["claim_id"] for r in rows]
        removed_balance += sum(float(r["claim_balance"] or 0.0) for r in rows)
        mph = ",".join("?" for _ in matched_ids)
        conn.execute(f"DELETE FROM finding_claims WHERE claim_id IN ({mph})", tuple(matched_ids))
        conn.execute(f"DELETE FROM claims WHERE claim_id IN ({mph})", tuple(matched_ids))
        total_deleted += len(matched_ids)

    if total_deleted > 0:
        sync_current_month_trend(conn)
    return total_deleted, round(removed_balance, 2)


def compute_kpis_and_breakdowns(conn: sqlite3.Connection, filters: Dict[str, Any]) -> Dict[str, Any]:
    where_sql, params = build_claim_where(filters)
    claims = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT c.*, cl.client_name, cl.client_code, cl.high_dollar_threshold, cl.target_90_pct
            FROM claims c
            JOIN clients cl ON c.client_id = cl.id
            WHERE {where_sql}
            """,
            params,
        ).fetchall()
    ]

    total_ar = 0.0
    total_90_ar = 0.0
    high_dollar_count = 0
    high_dollar_ar = 0.0
    no_touch_count = 0
    no_touch_ar = 0.0
    nearing_tfl_count = 0
    nearing_tfl_ar = 0.0
    exceeding_tfl_count = 0
    exceeding_tfl_ar = 0.0

    bucket_map = {b: {"bucket": b, "amount": 0.0, "count": 0} for b in AGING_BUCKETS}
    payer_map: Dict[str, Dict[str, Any]] = {}
    status_map: Dict[str, Dict[str, Any]] = {}
    collector_map: Dict[str, Dict[str, Any]] = {}

    for c in claims:
        bal = float(c["claim_balance"])
        is_90 = c["aging_days"] > 90
        total_ar += bal
        if is_90:
            total_90_ar += bal

        b_key = c["aging_bucket"] if c["aging_bucket"] in bucket_map else bucket_from_days(int(c["aging_days"] or 0))
        bucket_map[b_key]["amount"] += bal
        bucket_map[b_key]["count"] += 1

        is_yta = is_yet_to_address(c["status_code"])
        if is_yta and bal >= float(c["high_dollar_threshold"] or 5000.0):
            high_dollar_count += 1
            high_dollar_ar += bal

        if is_yta:
            no_touch_count += 1
            no_touch_ar += bal

        if c["nearing_tfl"]:
            nearing_tfl_count += 1
            nearing_tfl_ar += bal
        if c["exceeding_tfl"]:
            exceeding_tfl_count += 1
            exceeding_tfl_ar += bal

        pm = payer_map.setdefault(c["payer"], {"payer": c["payer"], "total_ar": 0.0, "ar_90_plus": 0.0, "count": 0})
        pm["total_ar"] += bal
        pm["count"] += 1
        if is_90:
            pm["ar_90_plus"] += bal

        if is_90:
            sc = c["status_code"] or "UNSPECIFIED"
            sm = status_map.setdefault(sc, {"status_code": sc, "amount": 0.0, "count": 0})
            sm["amount"] += bal
            sm["count"] += 1

        col_name = (c["worked_by"] or "").strip() or "Unassigned"
        cm = collector_map.setdefault(col_name, {"collector": col_name, "total_ar": 0.0, "ar_90_plus": 0.0, "count": 0})
        cm["total_ar"] += bal
        cm["count"] += 1
        if is_90:
            cm["ar_90_plus"] += bal

    pct_90_plus = round((total_90_ar / total_ar * 100.0), 2) if total_ar > 0 else 0.0

    # Recovery % scoped by client_id or payer if filtered
    rec_clauses = ["1=1"]
    rec_params: List[Any] = []
    if filters.get("client_id"):
        rec_clauses.append("client_id = ?")
        rec_params.append(int(filters["client_id"]))
    if filters.get("payer"):
        rec_clauses.append("payer = ?")
        rec_params.append(filters["payer"])
    rec_row = conn.execute(
        f"SELECT COALESCE(SUM(expected_amount), 0) AS exp_amt, COALESCE(SUM(recovered_amount), 0) AS rec_amt FROM recoveries WHERE {' AND '.join(rec_clauses)}",
        rec_params,
    ).fetchone()
    exp_amt = float(rec_row["exp_amt"])
    rec_amt = float(rec_row["rec_amt"])
    recovery_pct = round((rec_amt / exp_amt * 100.0), 1) if exp_amt > 0 else 0.0

    f_clauses = ["status IN ('Open', 'In Progress', 'Escalated')"]
    f_params: List[Any] = []
    if filters.get("client_id"):
        f_clauses.append("client_id = ?")
        f_params.append(int(filters["client_id"]))
    open_findings = conn.execute(
        f"SELECT COUNT(*) FROM findings WHERE {' AND '.join(f_clauses)}", f_params
    ).fetchone()[0]

    a_clauses = ["status IN ('Open', 'In Progress')"]
    a_params: List[Any] = []
    if filters.get("client_id"):
        a_clauses.append("client_id = ?")
        a_params.append(int(filters["client_id"]))
    open_actions = conn.execute(
        f"SELECT COUNT(*) FROM actions WHERE {' AND '.join(a_clauses)}", a_params
    ).fetchone()[0]

    payer_list = sorted(payer_map.values(), key=lambda x: x["ar_90_plus"], reverse=True)
    for p in payer_list:
        p["total_ar"] = round(p["total_ar"], 2)
        p["ar_90_plus"] = round(p["ar_90_plus"], 2)
        p["pct_90_plus"] = round((p["ar_90_plus"] / p["total_ar"] * 100.0), 1) if p["total_ar"] > 0 else 0.0

    status_list = sorted(status_map.values(), key=lambda x: x["amount"], reverse=True)[:8]
    for s in status_list:
        s["amount"] = round(s["amount"], 2)

    collector_list = sorted(collector_map.values(), key=lambda x: x["ar_90_plus"], reverse=True)
    for col in collector_list:
        col["total_ar"] = round(col["total_ar"], 2)
        col["ar_90_plus"] = round(col["ar_90_plus"], 2)

    buckets_out = [
        {
            "bucket": b,
            "amount": round(bucket_map[b]["amount"], 2),
            "count": bucket_map[b]["count"],
            "is_90_plus": b in BUCKETS_90_PLUS,
        }
        for b in AGING_BUCKETS
    ]

    trends = [
        dict(r)
        for r in conn.execute(
            "SELECT month_label, total_ar, ar_90_plus, pct_90_plus, recovered_amount FROM monthly_trends ORDER BY month_label"
        ).fetchall()
    ]

    return {
        "kpis": {
            "total_ar": round(total_ar, 2),
            "total_90_ar": round(total_90_ar, 2),
            "pct_90_plus": pct_90_plus,
            "recovery_pct": recovery_pct,
            "recovered_amount": round(rec_amt, 2),
            "high_dollar_count": high_dollar_count,
            "high_dollar_ar": round(high_dollar_ar, 2),
            "no_touch_count": no_touch_count,
            "no_touch_ar": round(no_touch_ar, 2),
            "nearing_tfl_count": nearing_tfl_count,
            "nearing_tfl_ar": round(nearing_tfl_ar, 2),
            "exceeding_tfl_count": exceeding_tfl_count,
            "exceeding_tfl_ar": round(exceeding_tfl_ar, 2),
            "open_findings": open_findings,
            "open_actions": open_actions,
            "total_claims": len(claims),
        },
        "aging_buckets": buckets_out,
        "payer_breakdown": payer_list,
        "status_breakdown": status_list,
        "collector_breakdown": collector_list,
        "monthly_trends": trends,
    }


def _compute_top_payers(conn: sqlite3.Connection, filters: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], float]:
    """Compute top 10 insurance payers ranked by total Claim Balance for the filtered bucket/scope."""
    clean_filters = {k: v for k, v in filters.items() if k not in ("queue", "payer")}
    where_sql, params = build_claim_where(clean_filters)
    bucket_tot = float(
        conn.execute(
            f"SELECT COALESCE(SUM(c.claim_balance), 0) FROM claims c JOIN clients cl ON c.client_id = cl.id WHERE {where_sql}",
            params,
        ).fetchone()[0]
        or 0.0
    )
    rows = conn.execute(
        f"""
        SELECT
            c.payer,
            COUNT(*) AS claim_count,
            COALESCE(SUM(c.claim_balance), 0) AS total_balance,
            COALESCE(SUM(CASE WHEN LOWER(TRIM(c.status_code)) = 'yet to address' THEN 1 ELSE 0 END), 0) AS yet_to_address_count,
            COALESCE(SUM(CASE WHEN c.nearing_tfl = 1 OR c.exceeding_tfl = 1 THEN 1 ELSE 0 END), 0) AS tfl_risk_count,
            COALESCE(AVG(c.aging_days), 0) AS avg_aging_days
        FROM claims c
        JOIN clients cl ON c.client_id = cl.id
        WHERE {where_sql}
        GROUP BY c.payer
        ORDER BY total_balance DESC, claim_count DESC
        LIMIT 10
        """,
        params,
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for idx, r in enumerate(rows, start=1):
        bal = round(float(r["total_balance"] or 0.0), 2)
        out.append(
            {
                "rank": idx,
                "payer": r["payer"],
                "claim_count": int(r["claim_count"] or 0),
                "total_balance": bal,
                "share_pct": round((bal / bucket_tot * 100.0), 1) if bucket_tot > 0 else 0.0,
                "yet_to_address_count": int(r["yet_to_address_count"] or 0),
                "tfl_risk_count": int(r["tfl_risk_count"] or 0),
                "avg_aging_days": round(float(r["avg_aging_days"] or 0.0), 1),
            }
        )
    return out, round(bucket_tot, 2)


def _attach_finding_flags(conn: sqlite3.Connection, claims_list: List[Dict[str, Any]]) -> None:
    """Annotate workqueue claim dicts with active Finding codes so routed claims are marked clearly."""
    if not claims_list:
        return
    cids = [c["claim_id"] for c in claims_list if c.get("claim_id")]
    if not cids:
        return
    placeholders = ",".join("?" for _ in cids)
    map_codes: Dict[str, List[str]] = {}
    rows = conn.execute(
        f"""
        SELECT fc.claim_id, f.finding_code
        FROM finding_claims fc
        JOIN findings f ON f.id = fc.finding_id
        WHERE fc.claim_id IN ({placeholders})
          AND f.status NOT IN ('Completed', 'Resolved')
        ORDER BY f.id DESC
        """,
        cids,
    ).fetchall()
    for r in rows:
        map_codes.setdefault(r["claim_id"], []).append(r["finding_code"])
    for c in claims_list:
        codes = map_codes.get(c["claim_id"], [])
        c["finding_codes"] = codes
        c["moved_to_finding"] = len(codes) > 0


def _enrich_findings(conn: sqlite3.Connection, raw_rows: List[Any], ref_today: Optional[date] = None) -> List[Dict[str, Any]]:
    """Attach linked claims and compute 7-day weekly reminder cadence (1st/2nd/3rd/>3rd)."""
    today_d = ref_today or date.today()
    findings = [dict(r) for r in raw_rows]
    if not findings:
        return findings

    fids = [f["id"] for f in findings]
    ph = ",".join("?" for _ in fids)
    fc_rows = conn.execute(
        f"""
        SELECT
            fc.finding_id, fc.claim_id,
            COALESCE(c.mrn_chart, '') AS mrn_chart,
            COALESCE(c.payer, '') AS payer,
            COALESCE(c.dos, '') AS dos,
            COALESCE(c.aging_days, 0) AS aging_days,
            COALESCE(c.aging_bucket, '') AS aging_bucket,
            COALESCE(c.claim_balance, 0) AS claim_balance,
            COALESCE(c.status_code, '') AS status_code,
            COALESCE(c.tfl_status, '') AS tfl_status,
            COALESCE(cl.client_name, '') AS client_name
        FROM finding_claims fc
        LEFT JOIN claims c ON c.claim_id = fc.claim_id
        LEFT JOIN clients cl ON cl.id = c.client_id
        WHERE fc.finding_id IN ({ph})
        ORDER BY COALESCE(c.claim_balance, 0) DESC, fc.id ASC
        """,
        fids,
    ).fetchall()

    claims_by_fid: Dict[int, List[Dict[str, Any]]] = {}
    for cr in fc_rows:
        claims_by_fid.setdefault(int(cr["finding_id"]), []).append(dict(cr))

    for f in findings:
        linked = claims_by_fid.get(int(f["id"]), [])
        f["linked_claims"] = linked
        f["linked_claim_count"] = len(linked)
        f["team_leader"] = (f.get("team_leader") or f.get("owner") or "").strip()

        status_val = (f.get("status") or "Open").strip()
        trig_str = (f.get("email_triggered_date") or "").strip()
        rem_cnt = int(f.get("reminder_count") or 0)

        if status_val in ("Completed", "Resolved"):
            f["days_since_email"] = None
            f["next_reminder_due_date"] = ""
            f["auto_due_stage"] = "completed"
            f["reminder_stage_label"] = "Completed"
            f["is_reminder_due"] = False
            continue

        if not trig_str:
            f["days_since_email"] = None
            f["next_reminder_due_date"] = ""
            f["auto_due_stage"] = "initial"
            f["reminder_stage_label"] = "Initial Email Pending"
            f["is_reminder_due"] = False
            continue

        try:
            trig_d = date.fromisoformat(trig_str[:10])
        except ValueError:
            trig_d = today_d

        days_since = max(0, (today_d - trig_d).days)
        next_week_num = rem_cnt + 1
        next_due_d = trig_d + timedelta(days=7 * next_week_num)
        f["days_since_email"] = days_since
        f["next_reminder_due_date"] = next_due_d.isoformat()

        if days_since >= 7 * next_week_num:
            f["is_reminder_due"] = True
            if rem_cnt == 0:
                f["auto_due_stage"] = "1st"
                f["reminder_stage_label"] = f"Due: 1st Reminder ({days_since}d)"
            elif rem_cnt == 1:
                f["auto_due_stage"] = "2nd"
                f["reminder_stage_label"] = f"Due: 2nd Reminder ({days_since}d)"
            elif rem_cnt == 2:
                f["auto_due_stage"] = "3rd"
                f["reminder_stage_label"] = f"Due: 3rd Reminder ({days_since}d)"
            else:
                f["auto_due_stage"] = "gt3rd"
                f["reminder_stage_label"] = f"Due: >3rd Reminder (#{rem_cnt + 1}, {days_since}d)"
        else:
            f["is_reminder_due"] = False
            days_left = max(1, (next_due_d - today_d).days)
            if rem_cnt == 0:
                f["auto_due_stage"] = "1st"
                f["reminder_stage_label"] = f"Initial Sent (1st Due in {days_left}d)"
            elif rem_cnt == 1:
                f["auto_due_stage"] = "2nd"
                f["reminder_stage_label"] = f"1st Done (2nd Due in {days_left}d)"
            elif rem_cnt == 2:
                f["auto_due_stage"] = "3rd"
                f["reminder_stage_label"] = f"2nd Done (3rd Due in {days_left}d)"
            else:
                f["auto_due_stage"] = "gt3rd"
                f["reminder_stage_label"] = f"{rem_cnt} Reminders Sent (Next in {days_left}d)"

    return findings


_UPLOAD_JOBS_LOCK = threading.Lock()
_UPLOAD_JOBS: Dict[str, Dict[str, Any]] = {}


def _set_upload_job(job_id: str, **updates: Any) -> None:
    with _UPLOAD_JOBS_LOCK:
        job = _UPLOAD_JOBS.setdefault(job_id, {"job_id": job_id})
        job.update(updates)
        if len(_UPLOAD_JOBS) > 50:
            oldest = next(iter(_UPLOAD_JOBS))
            if oldest != job_id:
                _UPLOAD_JOBS.pop(oldest, None)


def _json_resp(status: int, payload: Any) -> Tuple[int, str, bytes]:
    return status, "application/json; charset=utf-8", json.dumps(payload, default=str).encode("utf-8")


def handle_api_request(
    method: str,
    raw_path: str,
    headers: Dict[str, str],
    body_bytes: bytes,
    db_path: Optional[Path] = None,
) -> Tuple[int, str, bytes, Dict[str, str]]:
    """Route an HTTP API request and return (status, content_type, body_bytes, extra_headers)."""
    parsed = urlparse(raw_path)
    path = parsed.path.rstrip("/")
    query = parse_qs(parsed.query)

    auth_hdr = headers.get("Authorization") or headers.get("authorization") or ""
    auth_user: Optional[Dict[str, Any]] = None
    if auth_hdr.startswith("Bearer "):
        token = auth_hdr[7:].strip()
        auth_user = verify_session_token(token)
        if not auth_user:
            st, ct, bd = _json_resp(401, {"error": "Invalid or expired session token. Please log in again."})
            return st, ct, bd, {}
        role = normalize_role(auth_user["role"])
        actor = auth_user["full_name"]
    else:
        if get_app_env() == "live" and path not in ("/api/health", "/api/auth/config", "/api/auth/login"):
            st, ct, bd = _json_resp(401, {"error": "Authentication required. Please log in."})
            return st, ct, bd, {}
        role = normalize_role(headers.get("X-Role") or headers.get("x-role"))
        actor = (headers.get("X-Actor") or headers.get("x-actor") or DEFAULT_ROLE_ACTORS.get(role, "Sriram Levan")).strip()

    extra_headers: Dict[str, str] = {}

    def require_perm(perm: str) -> Optional[Tuple[int, str, bytes, Dict[str, str]]]:
        if not has_permission(role, perm):
            st, ct, bd = _json_resp(403, {"error": f"Role '{role}' lacks permission '{perm}'."})
            return st, ct, bd, extra_headers
        return None

    def parse_json_body() -> Dict[str, Any]:
        if not body_bytes:
            return {}
        return json.loads(body_bytes.decode("utf-8"))

    with get_conn(db_path) as conn:
        # 1. Health & Session
        if method == "GET" and path == "/api/health":
            c_cnt = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
            clm_cnt = conn.execute("SELECT COUNT(*) FROM claims").fetchone()[0]
            env_mode = get_app_env()
            db_engine = "postgres" if get_database_url().startswith(("postgres://", "postgresql://")) else "sqlite"
            st, ct, bd = _json_resp(
                200,
                {
                    "status": "ok",
                    "app": "iMagnum 90+ AR Control Tower",
                    "env_mode": env_mode,
                    "db_engine": db_engine,
                    "clients_count": c_cnt,
                    "claims_count": clm_cnt,
                    "target_90_pct": 5.0,
                },
            )
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/auth/config":
            env_mode = get_app_env()
            st, ct, bd = _json_resp(
                200,
                {
                    "env_mode": env_mode,
                    "show_demo_logins": env_mode != "live",
                },
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/auth/login":
            data = parse_json_body()
            ident = (data.get("username") or data.get("email") or "").strip().lower()
            password = data.get("password") or ""
            if not ident or not password:
                st, ct, bd = _json_resp(400, {"error": "Username/email and password are required."})
                return st, ct, bd, extra_headers
            row = conn.execute(
                "SELECT * FROM users WHERE LOWER(username) = ? OR LOWER(email) = ?",
                (ident, ident),
            ).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                st, ct, bd = _json_resp(401, {"error": "Invalid username or password."})
                return st, ct, bd, extra_headers
            if not row["is_active"]:
                st, ct, bd = _json_resp(403, {"error": "User account is deactivated. Contact Administrator."})
                return st, ct, bd, extra_headers
            user_dict = {
                "id": row["id"],
                "username": row["username"],
                "full_name": row["full_name"],
                "email": row["email"],
                "role": normalize_role(row["role"]),
                "assigned_clients": row["assigned_clients"],
            }
            conn.execute("UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE id = ?", (row["id"],))
            log_audit(conn, user_dict["full_name"], user_dict["role"], "Auth", "USER_LOGIN", user_dict["username"], "Signed into Control Tower")
            token = create_session_token(user_dict)
            st, ct, bd = _json_resp(
                200,
                {
                    "token": token,
                    "user": user_dict,
                    "permissions": get_permissions(user_dict["role"]),
                },
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/auth/logout":
            log_audit(conn, actor, role, "Auth", "USER_LOGOUT", actor, "Signed out")
            st, ct, bd = _json_resp(200, {"status": "logged_out"})
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/users":
            denied = require_perm("manage_users")
            if denied:
                return denied
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, username, full_name, email, role, assigned_clients, is_active, last_login_at, created_at FROM users ORDER BY id"
                ).fetchall()
            ]
            st, ct, bd = _json_resp(200, {"users": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/users":
            denied = require_perm("manage_users")
            if denied:
                return denied
            data = parse_json_body()
            username = (data.get("username") or "").strip().lower()
            full_name = (data.get("full_name") or "").strip()
            email = (data.get("email") or "").strip().lower()
            u_role = (data.get("role") or "AR Analyst").strip()
            password = data.get("password") or ""
            if not username or not full_name or not email or not password:
                st, ct, bd = _json_resp(400, {"error": "username, full_name, email, and password are required."})
                return st, ct, bd, extra_headers
            if u_role not in ROLES:
                st, ct, bd = _json_resp(400, {"error": f"Invalid role. Must be one of: {', '.join(ROLES)}"})
                return st, ct, bd, extra_headers
            if len(password) < 6:
                st, ct, bd = _json_resp(400, {"error": "Password must be at least 6 characters."})
                return st, ct, bd, extra_headers
            try:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, full_name, email, role, password_hash, assigned_clients, is_active)
                    VALUES (?, ?, ?, ?, ?, ?, 1)
                    RETURNING id
                    """,
                    (username, full_name, email, u_role, hash_password(password), data.get("assigned_clients") or "ALL"),
                )
                new_id = cur.fetchone()[0]
            except Exception as exc:
                if isinstance(exc, sqlite3.IntegrityError) or getattr(exc, "sqlstate", None) == "23505" or "unique" in str(exc).lower():
                    st, ct, bd = _json_resp(409, {"error": "Username or email already exists."})
                    return st, ct, bd, extra_headers
                raise
            log_audit(conn, actor, role, "User Management", "USER_CREATED", username, f"Role={u_role}; Email={email}")
            st, ct, bd = _json_resp(201, {"id": new_id, "username": username, "full_name": full_name, "email": email, "role": u_role})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/users/"):
            denied = require_perm("manage_users")
            if denied:
                return denied
            uid = int(path.split("/api/users/", 1)[1])
            data = parse_json_body()
            existing = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            if not existing:
                st, ct, bd = _json_resp(404, {"error": "User not found."})
                return st, ct, bd, extra_headers
            new_role = data.get("role", existing["role"])
            if new_role not in ROLES:
                st, ct, bd = _json_resp(400, {"error": "Invalid role."})
                return st, ct, bd, extra_headers
            is_active = int(data["is_active"]) if "is_active" in data else existing["is_active"]
            assigned = data.get("assigned_clients", existing["assigned_clients"])
            if data.get("password"):
                pw_hash = hash_password(data["password"])
                conn.execute(
                    "UPDATE users SET role=?, is_active=?, assigned_clients=?, password_hash=? WHERE id=?",
                    (new_role, is_active, assigned, pw_hash, uid),
                )
            else:
                conn.execute(
                    "UPDATE users SET role=?, is_active=?, assigned_clients=? WHERE id=?",
                    (new_role, is_active, assigned, uid),
                )
            log_audit(conn, actor, role, "User Management", "USER_UPDATED", existing["username"], f"Role={new_role}; Active={is_active}")
            st, ct, bd = _json_resp(200, {"id": uid, "status": "updated"})
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/session":
            users = [dict(r) for r in conn.execute("SELECT id, username, full_name, email, role FROM users ORDER BY id").fetchall()]
            st, ct, bd = _json_resp(
                200,
                {
                    "role": role,
                    "actor": actor,
                    "permissions": get_permissions(role),
                    "available_roles": ROLES,
                    "users": users,
                },
            )
            return st, ct, bd, extra_headers

        # 2. Filter Options
        if method == "GET" and path == "/api/filters/options":
            clients = [
                dict(r)
                for r in conn.execute("SELECT id, client_code, client_name FROM clients ORDER BY client_name").fetchall()
            ]
            payers = [r[0] for r in conn.execute("SELECT DISTINCT payer FROM claims ORDER BY payer").fetchall()]
            locations = [r[0] for r in conn.execute("SELECT DISTINCT location FROM claims WHERE location != '' ORDER BY location").fetchall()]
            collectors = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT CASE WHEN worked_by='' THEN 'Unassigned' ELSE worked_by END AS col FROM claims ORDER BY col"
                ).fetchall()
            ]
            active_users = [
                r[0]
                for r in conn.execute("SELECT full_name FROM users WHERE is_active = 1 ORDER BY full_name").fetchall()
            ]
            claim_workers = [
                r[0]
                for r in conn.execute("SELECT DISTINCT worked_by FROM claims WHERE worked_by != '' ORDER BY worked_by").fetchall()
            ]
            worked_by_options = sorted(set(active_users) | set(claim_workers))
            tl_rows = conn.execute(
                "SELECT full_name FROM users WHERE is_active = 1 AND role IN ('Administrator', 'Operations Manager', 'Supervisor') ORDER BY full_name"
            ).fetchall()
            mgr_rows = conn.execute("SELECT DISTINCT ops_manager, supervisor FROM clients").fetchall()
            tl_set = {r[0] for r in tl_rows if r[0]}
            for mr in mgr_rows:
                if mr[0]:
                    tl_set.add(mr[0])
                if mr[1]:
                    tl_set.add(mr[1])
            team_leaders = sorted(tl_set) if tl_set else sorted(set(active_users))
            claim_statuses = [
                r[0]
                for r in conn.execute("SELECT DISTINCT status_code FROM claims WHERE status_code != '' ORDER BY status_code").fetchall()
            ]
            claim_actions = [
                r[0]
                for r in conn.execute("SELECT DISTINCT action_code FROM claims WHERE action_code != '' ORDER BY action_code").fetchall()
            ]
            if get_app_env() == "live":
                status_options = sorted({"Yet to address"} | set(claim_statuses))
                action_options = sorted(set(claim_actions))
            else:
                status_options = sorted(set(STATUS_CODES) | set(claim_statuses))
                action_options = sorted(set(ACTION_CODES) | set(claim_actions))
            st, ct, bd = _json_resp(
                200,
                {
                    "clients": clients,
                    "payers": payers,
                    "locations": locations,
                    "collectors": collectors,
                    "worked_by_options": worked_by_options,
                    "team_leaders": team_leaders,
                    "priorities": ["Critical", "High", "Medium", "Low"],
                    "status_codes": status_options,
                    "action_codes": action_options,
                    "aging_buckets": AGING_BUCKETS,
                    "inventory_statuses": INVENTORY_STATUSES,
                    "tfl_statuses": [
                        "TFL Exceeded (No followup happen)",
                        "TFL Exceeded (Already followup happen)",
                        "Nearing TFL (No followup happen)",
                        "Nearing TFL (Already followup happen)",
                        "Within TFL",
                    ],
                },
            )
            return st, ct, bd, extra_headers

        # 3. Executive Dashboard
        if method == "GET" and path == "/api/dashboard":
            filters = extract_filters(query)
            summary = compute_kpis_and_breakdowns(conn, filters)
            ai_recs = generate_ai_recommendations(conn, filters)
            st, ct, bd = _json_resp(200, {**summary, "ai": ai_recs})
            return st, ct, bd, extra_headers

        # 4. Leadership Dashboard (100+ client portfolio)
        if method == "GET" and path == "/api/leadership":
            denied = require_perm("view_leadership")
            if denied:
                return denied
            search = (query.get("search", [""])[0]).strip().lower()
            compliance = (query.get("compliance", ["all"])[0]).strip()
            ops_mgr = (query.get("ops_manager", [""])[0]).strip()
            region = (query.get("region", [""])[0]).strip()

            rows = conn.execute(
                """
                SELECT
                    cl.id, cl.client_code, cl.client_name, cl.specialty, cl.region,
                    cl.ops_manager, cl.supervisor, cl.target_90_pct, cl.high_dollar_threshold, cl.status,
                    COUNT(c.id) AS claim_count,
                    COALESCE(SUM(c.claim_balance), 0) AS total_ar,
                    COALESCE(SUM(CASE WHEN c.aging_days > 90 THEN c.claim_balance ELSE 0 END), 0) AS ar_90_plus,
                    COALESCE(SUM(CASE WHEN c.nearing_tfl = 1 OR c.exceeding_tfl = 1 THEN c.claim_balance ELSE 0 END), 0) AS tfl_risk_ar,
                    COALESCE(SUM(CASE WHEN LOWER(TRIM(c.status_code)) = 'yet to address' THEN c.claim_balance ELSE 0 END), 0) AS no_touch_ar,
                    COALESCE(SUM(CASE WHEN c.claim_balance >= cl.high_dollar_threshold AND LOWER(TRIM(c.status_code)) = 'yet to address' AND c.aging_days > 90 THEN c.claim_balance ELSE 0 END), 0) AS high_dollar_90_ar
                FROM clients cl
                LEFT JOIN claims c ON c.client_id = cl.id AND c.inventory_status != 'Resolved'
                GROUP BY cl.id
                ORDER BY ar_90_plus DESC
                """
            ).fetchall()

            portfolio = []
            compliant_cnt = 0
            watch_cnt = 0
            critical_cnt = 0
            ops_scores: Dict[str, Dict[str, Any]] = {}

            for r in rows:
                d = dict(r)
                t_ar = float(d["total_ar"])
                a90 = float(d["ar_90_plus"])
                pct = round((a90 / t_ar * 100.0), 2) if t_ar > 0 else 0.0
                target = float(d["target_90_pct"] or 5.0)
                gap = round(max(0.0, a90 - (t_ar * target / 100.0)), 2)

                if pct <= target:
                    tier = "Compliant"
                    compliant_cnt += 1
                elif pct <= 7.5:
                    tier = "Watch"
                    watch_cnt += 1
                else:
                    tier = "Critical"
                    critical_cnt += 1

                om = ops_scores.setdefault(
                    d["ops_manager"],
                    {
                        "ops_manager": d["ops_manager"],
                        "supervisors": set(),
                        "clients": 0,
                        "compliant": 0,
                        "total_ar": 0.0,
                        "ar_90_plus": 0.0,
                    },
                )
                sup_name = (d.get("supervisor") or "").strip()
                if sup_name:
                    om["supervisors"].add(sup_name)
                om["clients"] += 1
                if pct <= target:
                    om["compliant"] += 1
                om["total_ar"] += t_ar
                om["ar_90_plus"] += a90

                d["total_ar"] = round(t_ar, 2)
                d["ar_90_plus"] = round(a90, 2)
                d["pct_90_plus"] = pct
                d["gap_to_target"] = gap
                d["compliance_tier"] = tier

                if search and search not in d["client_name"].lower() and search not in d["client_code"].lower() and search not in d["specialty"].lower():
                    continue
                if compliance == "compliant" and tier != "Compliant":
                    continue
                if compliance == "above_target" and tier == "Compliant":
                    continue
                if compliance == "critical" and tier != "Critical":
                    continue
                if ops_mgr and d["ops_manager"] != ops_mgr:
                    continue
                if region and d["region"] != region:
                    continue
                portfolio.append(d)

            ops_list = []
            for om in ops_scores.values():
                sup_list = sorted(om.get("supervisors") or set())
                om["supervisors"] = ", ".join(sup_list)
                om["pct_90_plus"] = round((om["ar_90_plus"] / om["total_ar"] * 100.0), 2) if om["total_ar"] > 0 else 0.0
                om["total_ar"] = round(om["total_ar"], 2)
                om["ar_90_plus"] = round(om["ar_90_plus"], 2)
                ops_list.append(om)
            ops_list.sort(key=lambda x: x["pct_90_plus"])

            trends = [
                dict(r)
                for r in conn.execute(
                    "SELECT month_label, total_ar, ar_90_plus, pct_90_plus, recovered_amount FROM monthly_trends ORDER BY month_label"
                ).fetchall()
            ]
            st, ct, bd = _json_resp(
                200,
                {
                    "summary": {
                        "total_clients": len(rows),
                        "compliant_count": compliant_cnt,
                        "watch_count": watch_cnt,
                        "critical_count": critical_cnt,
                        "compliance_rate": round((compliant_cnt / len(rows) * 100.0), 1) if rows else 0.0,
                    },
                    "ops_scorecard": ops_list,
                    "monthly_trends": trends,
                    "clients": portfolio,
                },
            )
            return st, ct, bd, extra_headers

        # 5. Client Master CRUD
        if method == "GET" and path == "/api/clients":
            search = (query.get("search", [""])[0]).strip().lower()
            rows = conn.execute(
                """
                SELECT cl.*,
                    COUNT(c.id) AS claim_count,
                    COALESCE(SUM(c.claim_balance), 0) AS total_ar,
                    COALESCE(SUM(CASE WHEN c.aging_days > 90 THEN c.claim_balance ELSE 0 END), 0) AS ar_90_plus
                FROM clients cl
                LEFT JOIN claims c ON c.client_id = cl.id AND c.inventory_status != 'Resolved'
                GROUP BY cl.id
                ORDER BY cl.id
                """
            ).fetchall()
            items = []
            for r in rows:
                d = dict(r)
                t_ar = float(d["total_ar"])
                a90 = float(d["ar_90_plus"])
                d["total_ar"] = round(t_ar, 2)
                d["ar_90_plus"] = round(a90, 2)
                d["pct_90_plus"] = round((a90 / t_ar * 100.0), 2) if t_ar > 0 else 0.0
                if search and search not in d["client_name"].lower() and search not in d["client_code"].lower():
                    continue
                items.append(d)
            st, ct, bd = _json_resp(200, {"clients": items, "total": len(items)})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/clients":
            denied = require_perm("manage_clients")
            if denied:
                return denied
            data = parse_json_body()
            code = (data.get("client_code") or "").strip()
            name = (data.get("client_name") or "").strip()
            if not code or not name:
                st, ct, bd = _json_resp(400, {"error": "client_code and client_name are required."})
                return st, ct, bd, extra_headers
            try:
                cur = conn.execute(
                    """
                    INSERT INTO clients (
                        client_code, client_name, specialty, region, ops_manager, supervisor,
                        target_90_pct, high_dollar_threshold, tfl_warning_days, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        code,
                        name,
                        data.get("specialty") or "Multi-Specialty",
                        data.get("region") or "Southwest",
                        data.get("ops_manager") or "Maya Patel",
                        data.get("supervisor") or "Derek Vance",
                        float(data.get("target_90_pct") or 5.0),
                        float(data.get("high_dollar_threshold") or 5000.0),
                        int(data.get("tfl_warning_days") or 30),
                        data.get("status") or "Active",
                    ),
                )
                new_id = cur.fetchone()[0]
            except Exception as exc:
                if isinstance(exc, sqlite3.IntegrityError) or getattr(exc, "sqlstate", None) == "23505" or "unique" in str(exc).lower():
                    st, ct, bd = _json_resp(409, {"error": "Client code already exists."})
                    return st, ct, bd, extra_headers
                raise
            log_audit(conn, actor, role, "Client Master", "CLIENT_CREATED", code, f"Created client {name}")
            st, ct, bd = _json_resp(201, {"id": new_id, "client_code": code, "client_name": name})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/clients/"):
            denied = require_perm("manage_clients")
            if denied:
                return denied
            cid = int(path.split("/api/clients/", 1)[1])
            data = parse_json_body()
            existing = conn.execute("SELECT * FROM clients WHERE id = ?", (cid,)).fetchone()
            if not existing:
                st, ct, bd = _json_resp(404, {"error": "Client not found."})
                return st, ct, bd, extra_headers
            conn.execute(
                """
                UPDATE clients SET
                    client_name=?, specialty=?, region=?, ops_manager=?, supervisor=?,
                    target_90_pct=?, high_dollar_threshold=?, status=?
                WHERE id=?
                """,
                (
                    data.get("client_name", existing["client_name"]),
                    data.get("specialty", existing["specialty"]),
                    data.get("region", existing["region"]),
                    data.get("ops_manager", existing["ops_manager"]),
                    data.get("supervisor", existing["supervisor"]),
                    float(data.get("target_90_pct", existing["target_90_pct"])),
                    float(data.get("high_dollar_threshold", existing["high_dollar_threshold"])),
                    data.get("status", existing["status"]),
                    cid,
                ),
            )
            log_audit(conn, actor, role, "Client Master", "CLIENT_UPDATED", existing["client_code"], f"Updated {data.get('client_name', existing['client_name'])}")
            st, ct, bd = _json_resp(200, {"id": cid, "status": "updated"})
            return st, ct, bd, extra_headers

        # 6. Claims Inventory & Priority Workqueue Bucket Counts
        if method == "GET" and path == "/api/claims/top-payers":
            filters = extract_filters(query)
            top_payers, bucket_tot = _compute_top_payers(conn, filters)
            st, ct, bd = _json_resp(200, {"top_payers": top_payers, "bucket_total_balance": bucket_tot})
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/claims/bucket-counts":
            filters = extract_filters(query)
            filters.pop("aging_bucket", None)
            if filters.get("queue") == "top_payers":
                filters.pop("queue", None)
            where_sql, params = build_claim_where(filters)
            rows = conn.execute(
                f"""
                SELECT
                    CASE
                        WHEN c.aging_days > 90 THEN '90+'
                        ELSE c.aging_bucket
                    END AS tab_bucket,
                    COUNT(*) AS cnt,
                    COALESCE(SUM(c.claim_balance), 0) AS bal
                FROM claims c
                JOIN clients cl ON c.client_id = cl.id
                WHERE {where_sql}
                GROUP BY tab_bucket
                """,
                params,
            ).fetchall()
            counts = {k: {"count": 0, "balance": 0.0} for k in ("90+", "61-90", "31-60", "0-30")}
            for r in rows:
                tb = r["tab_bucket"]
                if tb in counts:
                    counts[tb] = {"count": r["cnt"], "balance": round(float(r["bal"]), 2)}
            st, ct, bd = _json_resp(200, {"buckets": counts})
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/claims/tfl-summary":
            filters = extract_filters(query)
            filters.pop("queue", None)
            filters.pop("tfl_status", None)
            where_sql, params = build_claim_where(filters)
            rows = conn.execute(
                f"""
                SELECT c.tfl_status, COUNT(*) AS cnt, COALESCE(SUM(c.claim_balance), 0) AS bal
                FROM claims c
                JOIN clients cl ON c.client_id = cl.id
                WHERE {where_sql} AND (c.nearing_tfl = 1 OR c.exceeding_tfl = 1)
                GROUP BY c.tfl_status
                """,
                params,
            ).fetchall()
            cats = {
                "TFL Exceeded (No followup happen)": {"count": 0, "balance": 0.0},
                "TFL Exceeded (Already followup happen)": {"count": 0, "balance": 0.0},
                "Nearing TFL (No followup happen)": {"count": 0, "balance": 0.0},
                "Nearing TFL (Already followup happen)": {"count": 0, "balance": 0.0},
            }
            for r in rows:
                st_key = r["tfl_status"]
                if st_key in cats:
                    cats[st_key] = {"count": r["cnt"], "balance": round(float(r["bal"]), 2)}
            st, ct, bd = _json_resp(200, {"tfl_summary": cats})
            return st, ct, bd, extra_headers
        if method == "GET" and path == "/api/claims":
            filters = extract_filters(query)
            where_sql, params = build_claim_where(filters)
            if filters.get("queue") == "top_payers" and not filters.get("payer"):
                tp_list, _ = _compute_top_payers(conn, filters)
                tp_names = [p["payer"] for p in tp_list]
                if tp_names:
                    ph = ",".join("?" for _ in tp_names)
                    where_sql = f"{where_sql} AND c.payer IN ({ph})"
                    params = [*params, *tp_names]
                else:
                    where_sql = f"{where_sql} AND 1=0"
            page = max(1, int(query.get("page", ["1"])[0]))
            page_size = min(200, max(10, int(query.get("page_size", ["50"])[0])))
            sort_by = (query.get("sort", ["aging_days"])[0] or "aging_days").strip()
            raw_dir = (query.get("sort_dir", [""])[0] or "").strip().lower()
            sort_specs = {
                "aging_days": ("c.aging_days", "desc"),
                "claim_balance": ("c.claim_balance", "desc"),
                "tfl": ("c.tfl_days_remaining", "asc"),
                "client": ("LOWER(cl.client_name)", "asc"),
                "claim_id": ("LOWER(c.claim_id)", "asc"),
                "mrn_chart": ("LOWER(c.mrn_chart)", "asc"),
                "payer": ("LOWER(c.payer)", "asc"),
                "worked_by": ("LOWER(COALESCE(c.worked_by, ''))", "asc"),
                "inventory_status": ("LOWER(c.inventory_status)", "asc"),
                "status_code": ("LOWER(c.status_code)", "asc"),
                "action_code": ("LOWER(COALESCE(c.action_code, ''))", "asc"),
            }

            total_cnt = conn.execute(
                f"SELECT COUNT(*) FROM claims c JOIN clients cl ON c.client_id = cl.id WHERE {where_sql}",
                params,
            ).fetchone()[0]

            offset = (page - 1) * page_size
            if sort_by in ("ai_score", "ai_action_code"):
                eff_dir = raw_dir if raw_dir in ("asc", "desc") else ("desc" if sort_by == "ai_score" else "asc")
                all_rows = conn.execute(
                    f"""
                    SELECT c.*, cl.client_name, cl.client_code, cl.high_dollar_threshold
                    FROM claims c
                    JOIN clients cl ON c.client_id = cl.id
                    WHERE {where_sql}
                    """,
                    params,
                ).fetchall()
                scored_all = []
                for r in all_rows:
                    d = dict(r)
                    is_yta = is_yet_to_address(d["status_code"])
                    d["is_high_dollar"] = is_yta and (d["claim_balance"] >= float(d["high_dollar_threshold"] or 5000.0))
                    d["is_no_touch"] = is_yta
                    d.update(score_claim(d))
                    scored_all.append(d)
                if sort_by == "ai_score":
                    scored_all.sort(
                        key=lambda x: (int(x["ai_score"]), float(x["claim_balance"])),
                        reverse=(eff_dir == "desc"),
                    )
                else:
                    scored_all.sort(
                        key=lambda x: ((x.get("ai_action_code") or "").lower(), -int(x["ai_score"])),
                        reverse=(eff_dir == "desc"),
                    )
                enriched = scored_all[offset : offset + page_size]
            else:
                sql_expr, def_dir = sort_specs.get(sort_by, ("c.aging_days", "desc"))
                eff_dir = raw_dir if raw_dir in ("asc", "desc") else def_dir
                sql_dir = "ASC" if eff_dir == "asc" else "DESC"
                if sort_by == "tfl" and not raw_dir:
                    order_clause = "c.exceeding_tfl DESC, c.tfl_days_remaining ASC, c.claim_balance DESC"
                else:
                    tie = "c.aging_days DESC" if sort_by == "claim_balance" else "c.claim_balance DESC"
                    order_clause = f"{sql_expr} {sql_dir}, {tie}, c.id ASC"
                rows = conn.execute(
                    f"""
                    SELECT c.*, cl.client_name, cl.client_code, cl.high_dollar_threshold
                    FROM claims c
                    JOIN clients cl ON c.client_id = cl.id
                    WHERE {where_sql}
                    ORDER BY {order_clause}
                    LIMIT ? OFFSET ?
                    """,
                    [*params, page_size, offset],
                ).fetchall()

                enriched = []
                for r in rows:
                    d = dict(r)
                    is_yta = is_yet_to_address(d["status_code"])
                    d["is_high_dollar"] = is_yta and (d["claim_balance"] >= float(d["high_dollar_threshold"] or 5000.0))
                    d["is_no_touch"] = is_yta
                    d.update(score_claim(d))
                    enriched.append(d)
            _attach_finding_flags(conn, enriched)

            st, ct, bd = _json_resp(
                200,
                {
                    "claims": enriched,
                    "total": total_cnt,
                    "page": page,
                    "page_size": page_size,
                },
            )
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/claims/"):
            denied = require_perm("edit_claims")
            if denied:
                return denied
            claim_id = unquote(path.split("/api/claims/", 1)[1]).strip()
            data = parse_json_body()
            existing = conn.execute("SELECT * FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
            if not existing:
                st, ct, bd = _json_resp(404, {"error": f"Claim {claim_id} not found."})
                return st, ct, bd, extra_headers

            worked_by = data.get("worked_by", existing["worked_by"])
            inv_status = data.get("inventory_status", existing["inventory_status"])
            action_code = data.get("action_code", existing["action_code"])
            priority = data.get("priority", existing["priority"])
            status_code = data.get("status_code", existing["status_code"])
            last_touch = date.today().isoformat() if worked_by else existing["last_touch_date"]
            tfl_info = classify_tfl(
                existing["dos"],
                existing["tfl_limit"] if "tfl_limit" in existing.keys() else 180,
                status_code,
                fallback_aging_days=existing["aging_days"],
            )

            conn.execute(
                """
                UPDATE claims
                SET worked_by=?, inventory_status=?, action_code=?, priority=?, status_code=?,
                    nearing_tfl=?, exceeding_tfl=?, tfl_days_remaining=?, tfl_status=?,
                    last_touch_date=?, updated_at=CURRENT_TIMESTAMP
                WHERE claim_id=?
                """,
                (
                    worked_by, inv_status, action_code, priority, status_code,
                    tfl_info["nearing_tfl"], tfl_info["exceeding_tfl"], tfl_info["tfl_days_remaining"], tfl_info["tfl_status"],
                    last_touch, claim_id,
                ),
            )
            log_audit(
                conn,
                actor,
                role,
                "Claim Inventory",
                "CLAIM_UPDATED",
                claim_id,
                f"WorkedBy={worked_by}; Status={inv_status}; Action={action_code}; Priority={priority}",
            )
            sync_current_month_trend(conn)
            st, ct, bd = _json_resp(200, {"claim_id": claim_id, "status": "updated"})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/claims/bulk-assign":
            denied = require_perm("edit_claims")
            if denied:
                return denied
            data = parse_json_body()
            claim_ids = data.get("claim_ids") or []
            worked_by = (data.get("worked_by") or "").strip()
            inv_status = (data.get("inventory_status") or "In Progress").strip()
            action_code = (data.get("action_code") or "").strip()
            if not claim_ids or not worked_by:
                st, ct, bd = _json_resp(400, {"error": "claim_ids and worked_by are required."})
                return st, ct, bd, extra_headers
            today_str = date(2026, 12, 8).isoformat()
            for cid in claim_ids:
                if action_code:
                    conn.execute(
                        "UPDATE claims SET worked_by=?, inventory_status=?, action_code=?, last_touch_date=?, updated_at=CURRENT_TIMESTAMP WHERE claim_id=?",
                        (worked_by, inv_status, action_code, today_str, cid),
                    )
                else:
                    conn.execute(
                        "UPDATE claims SET worked_by=?, inventory_status=?, last_touch_date=?, updated_at=CURRENT_TIMESTAMP WHERE claim_id=?",
                        (worked_by, inv_status, today_str, cid),
                    )
            log_audit(conn, actor, role, "No Touch Inventory", "BULK_ASSIGN", f"{len(claim_ids)} claims", f"Assigned to {worked_by}")
            sync_current_month_trend(conn)
            st, ct, bd = _json_resp(200, {"updated_count": len(claim_ids), "worked_by": worked_by})
            return st, ct, bd, extra_headers

        if method == "DELETE" and path.startswith("/api/claims/"):
            denied = require_perm("edit_claims")
            if denied:
                return denied
            claim_id = unquote(path.split("/api/claims/", 1)[1]).strip()
            if not claim_id:
                st, ct, bd = _json_resp(400, {"error": "claim_id is required."})
                return st, ct, bd, extra_headers
            deleted_cnt, removed_bal = _delete_claims_by_ids(conn, [claim_id])
            if deleted_cnt == 0:
                st, ct, bd = _json_resp(404, {"error": f"Claim {claim_id} not found."})
                return st, ct, bd, extra_headers
            log_audit(
                conn,
                actor,
                role,
                "Claim Inventory",
                "CLAIM_DELETED",
                claim_id,
                f"Deleted claim (Balance=${removed_bal:,.2f})",
            )
            st, ct, bd = _json_resp(
                200,
                {"claim_id": claim_id, "deleted_count": deleted_cnt, "removed_balance": removed_bal},
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/claims/bulk-delete":
            denied = require_perm("edit_claims")
            if denied:
                return denied
            data = parse_json_body()
            claim_ids = [str(c).strip() for c in (data.get("claim_ids") or []) if str(c).strip()]
            if not claim_ids:
                st, ct, bd = _json_resp(400, {"error": "claim_ids is required."})
                return st, ct, bd, extra_headers
            deleted_cnt, removed_bal = _delete_claims_by_ids(conn, claim_ids)
            if deleted_cnt == 0:
                st, ct, bd = _json_resp(404, {"error": "No matching claims found to delete."})
                return st, ct, bd, extra_headers
            log_audit(
                conn,
                actor,
                role,
                "Claim Inventory",
                "BULK_CLAIM_DELETE",
                f"{deleted_cnt} claims",
                f"Deleted {deleted_cnt} claim(s) (Balance=${removed_bal:,.2f})",
            )
            st, ct, bd = _json_resp(
                200,
                {"deleted_count": deleted_cnt, "removed_balance": removed_bal},
            )
            return st, ct, bd, extra_headers

        # 7. Aging Upload & Weekly Comparison
        if method == "GET" and path == "/api/aging-uploads/compare":
            cid_str = (query.get("client_id", [""])[0]).strip()
            if not cid_str:
                # Default to first client with >= 2 snapshot batches
                row = conn.execute(
                    """
                    SELECT client_id FROM upload_claim_snapshots
                    GROUP BY client_id HAVING COUNT(DISTINCT upload_batch_id) >= 2
                    ORDER BY client_id LIMIT 1
                    """
                ).fetchone()
                cid = int(row[0]) if row else 1
            else:
                cid = int(cid_str)
            curr_id = int(query["current_batch_id"][0]) if query.get("current_batch_id", [""])[0] else None
            prev_id = int(query["previous_batch_id"][0]) if query.get("previous_batch_id", [""])[0] else None
            comp = compare_upload_batches(conn, cid, current_batch_id=curr_id, previous_batch_id=prev_id)
            st, ct, bd = _json_resp(200, comp)
            return st, ct, bd, extra_headers

        if method == "GET" and path.startswith("/api/aging-uploads/progress/"):
            denied = require_perm("upload_aging")
            if denied:
                return denied
            job_id = path.split("/api/aging-uploads/progress/", 1)[1].strip()
            with _UPLOAD_JOBS_LOCK:
                job = dict(_UPLOAD_JOBS.get(job_id) or {})
            if not job:
                st, ct, bd = _json_resp(404, {"error": "Upload job not found."})
                return st, ct, bd, extra_headers
            st, ct, bd = _json_resp(200, job)
            return st, ct, bd, extra_headers

        if method == "GET" and path == "/api/aging-uploads":
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT au.*, COALESCE(cl.client_name, 'Multi-Client Enterprise') AS client_name
                    FROM aging_uploads au
                    LEFT JOIN clients cl ON au.client_id = cl.id
                    ORDER BY au.id DESC
                    """
                ).fetchall()
            ]
            st, ct, bd = _json_resp(200, {"uploads": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/aging-uploads":
            denied = require_perm("upload_aging")
            if denied:
                return denied
            data = parse_json_body()
            file_name = (data.get("file_name") or "aging_upload.csv").strip()
            content_b64 = data.get("content_base64")
            raw_csv = data.get("csv_text")
            if content_b64:
                file_bytes = base64.b64decode(content_b64)
            elif raw_csv is not None:
                file_bytes = raw_csv.encode("utf-8")
            else:
                st, ct, bd = _json_resp(400, {"error": "Provide content_base64 or csv_text."})
                return st, ct, bd, extra_headers

            raw_cid = data.get("client_id")
            if raw_cid in (None, "", 0, "0"):
                st, ct, bd = _json_resp(400, {"error": "Client selection is required before uploading an aging file."})
                return st, ct, bd, extra_headers
            try:
                default_cid = int(raw_cid)
            except (TypeError, ValueError):
                st, ct, bd = _json_resp(400, {"error": "Invalid client selection for upload."})
                return st, ct, bd, extra_headers
            if not conn.execute("SELECT id FROM clients WHERE id = ?", (default_cid,)).fetchone():
                st, ct, bd = _json_resp(400, {"error": "Selected client does not exist in Client Master."})
                return st, ct, bd, extra_headers
            notes_val = data.get("notes") or ""
            is_async = bool(data.get("async")) or query.get("async", [""])[0] in ("1", "true")

            if is_async:
                job_id = secrets.token_hex(8)
                _set_upload_job(
                    job_id,
                    status="running",
                    percent=25,
                    stage=f"Starting import for {file_name}...",
                    processed=0,
                    total=0,
                )

                def _run_job() -> None:
                    try:
                        with get_conn(db_path) as job_conn:
                            res = import_aging_file(
                                job_conn,
                                file_bytes,
                                file_name,
                                uploaded_by=actor,
                                actor_role=role,
                                default_client_id=default_cid,
                                notes=notes_val,
                                progress_cb=lambda pct, stg, proc, tot: _set_upload_job(
                                    job_id,
                                    status="running",
                                    percent=pct,
                                    stage=stg,
                                    processed=proc,
                                    total=tot,
                                ),
                            )
                        _set_upload_job(job_id, status="completed", percent=100, stage="Upload complete!", result=res)
                    except AgingValidationError as exc:
                        _set_upload_job(
                            job_id,
                            status="failed",
                            percent=100,
                            stage="Validation failed",
                            error=str(exc),
                            validation_errors=exc.errors,
                        )
                    except Exception as exc:
                        _set_upload_job(
                            job_id,
                            status="failed",
                            percent=100,
                            stage="Upload failed",
                            error=str(exc),
                        )

                threading.Thread(target=_run_job, daemon=True).start()
                st, ct, bd = _json_resp(202, {"job_id": job_id, "status": "running", "percent": 25, "stage": f"Queued {file_name}..."})
                return st, ct, bd, extra_headers

            try:
                result = import_aging_file(
                    conn,
                    file_bytes,
                    file_name,
                    uploaded_by=actor,
                    actor_role=role,
                    default_client_id=default_cid,
                    notes=notes_val,
                )
            except AgingValidationError as exc:
                st, ct, bd = _json_resp(400, {"error": str(exc), "validation_errors": exc.errors})
                return st, ct, bd, extra_headers
            except ValueError as exc:
                st, ct, bd = _json_resp(400, {"error": str(exc)})
                return st, ct, bd, extra_headers
            st, ct, bd = _json_resp(201, result)
            return st, ct, bd, extra_headers

        if method == "DELETE" and path.startswith("/api/aging-uploads/"):
            denied = require_perm("upload_aging")
            if denied:
                return denied
            raw_id = path.split("/api/aging-uploads/", 1)[1]
            try:
                batch_id = int(raw_id)
            except ValueError:
                st, ct, bd = _json_resp(400, {"error": "Invalid upload batch ID."})
                return st, ct, bd, extra_headers

            is_async = query.get("async", [""])[0] in ("1", "true")
            if is_async:
                batch = conn.execute("SELECT id, batch_code, file_name FROM aging_uploads WHERE id = ?", (batch_id,)).fetchone()
                if not batch:
                    st, ct, bd = _json_resp(404, {"error": "Upload batch not found."})
                    return st, ct, bd, extra_headers
                job_id = secrets.token_hex(8)
                _set_upload_job(
                    job_id,
                    status="running",
                    percent=8,
                    stage=f"Preparing deletion for {batch['file_name']}...",
                    processed=0,
                    total=0,
                )

                def _run_del_job() -> None:
                    try:
                        with get_conn(db_path) as job_conn:
                            res = delete_upload_batch(
                                job_conn,
                                batch_id,
                                actor_name=actor,
                                actor_role=role,
                                progress_cb=lambda pct, stg, proc, tot: _set_upload_job(
                                    job_id,
                                    status="running",
                                    percent=pct,
                                    stage=stg,
                                    processed=proc,
                                    total=tot,
                                ),
                            )
                        _set_upload_job(job_id, status="completed", percent=100, stage="Batch deletion complete!", result=res)
                    except Exception as exc:
                        _set_upload_job(
                            job_id,
                            status="failed",
                            percent=100,
                            stage="Deletion failed",
                            error=str(exc),
                        )

                threading.Thread(target=_run_del_job, daemon=True).start()
                st, ct, bd = _json_resp(202, {"job_id": job_id, "status": "running", "percent": 8, "stage": f"Queued deletion for {batch['file_name']}..."})
                return st, ct, bd, extra_headers

            try:
                del_res = delete_upload_batch(conn, batch_id, actor_name=actor, actor_role=role)
            except ValueError as exc:
                st, ct, bd = _json_resp(404, {"error": str(exc)})
                return st, ct, bd, extra_headers
            st, ct, bd = _json_resp(200, del_res)
            return st, ct, bd, extra_headers

        # 8. Findings Management
        if method == "GET" and path == "/api/findings":
            cid = query.get("client_id", [""])[0]
            where = "WHERE f.client_id = ?" if cid else ""
            params = [int(cid)] if cid else []
            raw_rows = conn.execute(
                f"""
                SELECT f.*, cl.client_name, cl.client_code
                FROM findings f
                JOIN clients cl ON f.client_id = cl.id
                {where}
                ORDER BY f.id DESC
                """,
                params,
            ).fetchall()
            rows = _enrich_findings(conn, raw_rows)
            st, ct, bd = _json_resp(200, {"findings": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/findings/from-claims":
            denied = require_perm("manage_findings")
            if denied:
                return denied
            data = parse_json_body()
            claim_ids = [str(x).strip() for x in (data.get("claim_ids") or []) if str(x).strip()]
            title = (data.get("title") or "").strip()
            if not claim_ids or not title:
                st, ct, bd = _json_resp(400, {"error": "claim_ids and title are required."})
                return st, ct, bd, extra_headers

            ph = ",".join("?" for _ in claim_ids)
            claim_rows = conn.execute(
                f"SELECT id, claim_id, client_id, claim_balance FROM claims WHERE claim_id IN ({ph})",
                claim_ids,
            ).fetchall()
            if not claim_rows:
                st, ct, bd = _json_resp(404, {"error": "Selected claims were not found."})
                return st, ct, bd, extra_headers

            target_cid = int(data.get("client_id") or claim_rows[0]["client_id"])
            total_impact = round(sum(float(r["claim_balance"] or 0.0) for r in claim_rows), 2)
            team_leader = (data.get("team_leader") or data.get("owner") or actor).strip()
            next_num = (conn.execute("SELECT COALESCE(MAX(id), 0) FROM findings").fetchone()[0] or 0) + 1
            f_code = f"FND-2026-{next_num:03d}"
            claim_summary = ", ".join(r["claim_id"] for r in claim_rows[:5])
            if len(claim_rows) > 5:
                claim_summary += f" (+{len(claim_rows) - 5} more)"

            cur = conn.execute(
                """
                INSERT INTO findings (
                    finding_code, client_id, claim_id, title, category, severity,
                    ar_impact, owner, team_leader, status, description, ai_generated, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Open', ?, 0, ?)
                RETURNING id
                """,
                (
                    f_code,
                    target_cid,
                    claim_summary,
                    title,
                    data.get("category") or "Inventory Backlog",
                    data.get("severity") or "High",
                    total_impact,
                    team_leader,
                    team_leader,
                    (data.get("description") or f"Routed {len(claim_rows)} claims (${total_impact:,.2f}) from Priority Work Queue.").strip(),
                    actor,
                ),
            )
            fid = cur.fetchone()[0]
            for r in claim_rows:
                conn.execute(
                    "INSERT INTO finding_claims (finding_id, claim_id) VALUES (?, ?) ON CONFLICT (finding_id, claim_id) DO NOTHING",
                    (fid, r["claim_id"]),
                )
            log_audit(
                conn,
                actor,
                role,
                "Findings",
                "CLAIMS_MOVED_TO_FINDING",
                f_code,
                f"Moved {len(claim_rows)} claim(s) (${total_impact:,.2f}) to Team Leader={team_leader}: {title}",
            )
            st, ct, bd = _json_resp(
                201,
                {"id": fid, "finding_code": f_code, "claim_count": len(claim_rows), "ar_impact": total_impact, "team_leader": team_leader},
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/findings/generate-email":
            denied = require_perm("manage_findings")
            if denied:
                return denied
            data = parse_json_body()
            fids = [int(x) for x in (data.get("finding_ids") or []) if str(x).isdigit()]
            if not fids:
                st, ct, bd = _json_resp(400, {"error": "Select at least one Finding."})
                return st, ct, bd, extra_headers
            ph = ",".join("?" for _ in fids)
            raw_rows = conn.execute(
                f"SELECT f.*, cl.client_name, cl.client_code FROM findings f JOIN clients cl ON f.client_id = cl.id WHERE f.id IN ({ph}) ORDER BY f.id",
                fids,
            ).fetchall()
            if not raw_rows:
                st, ct, bd = _json_resp(404, {"error": "Selected findings not found."})
                return st, ct, bd, extra_headers
            enriched_f = _enrich_findings(conn, raw_rows)

            req_stage = (data.get("reminder_stage") or "auto").strip().lower()
            if req_stage == "auto":
                first_stage = enriched_f[0].get("auto_due_stage") or "initial"
                req_stage = "initial" if first_stage == "completed" else first_stage

            trig_date = (data.get("triggered_date") or "").strip() or (enriched_f[0].get("email_triggered_date") or "").strip() or date.today().isoformat()
            draft = draft_ai_finding_email(enriched_f, reminder_stage=req_stage, triggered_date=trig_date)
            final_subject = (data.get("subject") or draft["subject"]).strip()
            final_body = (data.get("email_body") or draft["body"]).strip()

            record_trigger = bool(data.get("record_trigger", True))
            escalation_code = ""
            if record_trigger:
                today_iso = date.today().isoformat()
                stage_rem_map = {"initial": 0, "1st": 1, "2nd": 2, "3rd": 3}
                for f in enriched_f:
                    eff_trig = (data.get("triggered_date") or "").strip() or (f.get("email_triggered_date") or "").strip() or today_iso
                    if req_stage == "gt3rd":
                        new_rem_cnt = max(4, int(f.get("reminder_count") or 0) + 1)
                    else:
                        new_rem_cnt = max(int(f.get("reminder_count") or 0), stage_rem_map.get(req_stage, 0))
                    conn.execute(
                        """
                        UPDATE findings
                        SET email_subject=?, email_body=?, email_triggered_date=?,
                            reminder_count=?, last_reminder_date=?, updated_at=CURRENT_TIMESTAMP
                        WHERE id=?
                        """,
                        (
                            final_subject,
                            final_body,
                            eff_trig,
                            new_rem_cnt,
                            today_iso if req_stage != "initial" else (f.get("last_reminder_date") or ""),
                            f["id"],
                        ),
                    )
                codes = ",".join(f["finding_code"] for f in enriched_f)

                # Track every Finding Initial & Weekly Reminder email centrally in Email Escalations
                next_esc = (conn.execute("SELECT COALESCE(MAX(id), 0) FROM escalations").fetchone()[0] or 0) + 1
                escalation_code = f"ESC-2026-{next_esc:03d}"
                payers_list = sorted({c.get("payer") for f in enriched_f for c in (f.get("linked_claims") or []) if c.get("payer")})
                payer_lbl = (
                    ", ".join(payers_list[:3]) + (f" (+{len(payers_list) - 3})" if len(payers_list) > 3 else "")
                    if payers_list
                    else "Finding Governance"
                )
                leaders_lbl = ", ".join(sorted({(f.get("team_leader") or f.get("owner") or actor).strip() for f in enriched_f}))
                total_risk = round(sum(float(f.get("ar_impact") or 0.0) for f in enriched_f), 2)
                week_mult = 1 if req_stage == "initial" else (2 if req_stage == "1st" else (3 if req_stage == "2nd" else 4))
                try:
                    sla_due = (date.fromisoformat(trig_date[:10]) + timedelta(days=7 * week_mult)).isoformat()
                except ValueError:
                    sla_due = (date.today() + timedelta(days=7)).isoformat()
                conn.execute(
                    """
                    INSERT INTO escalations (
                        escalation_code, client_id, claim_id, payer, recipient_email,
                        recipient_role, subject, email_body, escalation_level, ar_at_risk, status, sla_due_date, sent_by
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        escalation_code,
                        enriched_f[0]["client_id"],
                        codes,
                        payer_lbl,
                        leaders_lbl,
                        "Team Leader",
                        final_subject,
                        final_body,
                        draft["stage_label"],
                        total_risk,
                        "Logged (Copy-Paste)",
                        sla_due,
                        actor,
                    ),
                )
                log_audit(conn, actor, role, "Findings", "FINDING_EMAIL_GENERATED", codes, f"Stage={draft['stage_label']}; Esc={escalation_code}; TriggerDate={trig_date}")

            st, ct, bd = _json_resp(
                200,
                {
                    **draft,
                    "subject": final_subject,
                    "body": final_body,
                    "triggered_date": trig_date,
                    "finding_count": len(enriched_f),
                    "escalation_code": escalation_code,
                },
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/findings/complete":
            denied = require_perm("manage_findings")
            if denied:
                return denied
            data = parse_json_body()
            fids = [int(x) for x in (data.get("finding_ids") or []) if str(x).isdigit()]
            if not fids:
                st, ct, bd = _json_resp(400, {"error": "Select at least one Finding to mark completed."})
                return st, ct, bd, extra_headers
            now_str = date.today().isoformat()
            ph = ",".join("?" for _ in fids)
            conn.execute(
                f"UPDATE findings SET status='Completed', completed_at=?, completed_by=?, updated_at=CURRENT_TIMESTAMP WHERE id IN ({ph})",
                [now_str, actor, *fids],
            )
            log_audit(conn, actor, role, "Findings", "FINDING_COMPLETED", f"{len(fids)} finding(s)", f"Marked Completed by {actor}")
            st, ct, bd = _json_resp(200, {"completed_count": len(fids), "status": "Completed"})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/findings":
            denied = require_perm("manage_findings")
            if denied:
                return denied
            data = parse_json_body()
            if not data.get("title") or not data.get("client_id"):
                st, ct, bd = _json_resp(400, {"error": "client_id and title are required."})
                return st, ct, bd, extra_headers
            next_num = (conn.execute("SELECT COALESCE(MAX(id), 0) FROM findings").fetchone()[0] or 0) + 1
            f_code = f"FND-2026-{next_num:03d}"
            leader = (data.get("team_leader") or data.get("owner") or actor).strip()
            clm_ref = (data.get("claim_id") or "").strip()
            cur = conn.execute(
                """
                INSERT INTO findings (
                    finding_code, client_id, claim_id, title, category, severity,
                    ar_impact, owner, team_leader, status, description, ai_generated, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    f_code,
                    int(data["client_id"]),
                    clm_ref,
                    data["title"].strip(),
                    data.get("category") or "Inventory Backlog",
                    data.get("severity") or "High",
                    float(data.get("ar_impact") or 0),
                    leader,
                    leader,
                    data.get("status") or "Open",
                    data.get("description") or "",
                    1 if data.get("ai_generated") else 0,
                    actor,
                ),
            )
            fid = cur.fetchone()[0]
            if clm_ref:
                conn.execute(
                    "INSERT INTO finding_claims (finding_id, claim_id) VALUES (?, ?) ON CONFLICT (finding_id, claim_id) DO NOTHING",
                    (fid, clm_ref),
                )
            log_audit(conn, actor, role, "Findings", "FINDING_CREATED", f_code, data["title"])
            st, ct, bd = _json_resp(201, {"id": fid, "finding_code": f_code})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/findings/"):
            denied = require_perm("manage_findings")
            if denied:
                return denied
            fid = int(path.split("/api/findings/", 1)[1])
            data = parse_json_body()
            existing = conn.execute("SELECT * FROM findings WHERE id = ?", (fid,)).fetchone()
            if not existing:
                st, ct, bd = _json_resp(404, {"error": "Finding not found."})
                return st, ct, bd, extra_headers

            new_status = data.get("status", existing["status"])
            new_leader = data.get("team_leader", data.get("owner", existing["team_leader"] or existing["owner"]))
            new_owner = data.get("owner", new_leader)
            new_trig = data.get("email_triggered_date", existing["email_triggered_date"])
            new_rem_cnt = int(data["reminder_count"]) if "reminder_count" in data else int(existing["reminder_count"] or 0)
            new_last_rem = data.get("last_reminder_date", existing["last_reminder_date"])
            comp_at = date.today().isoformat() if new_status == "Completed" and existing["status"] != "Completed" else existing["completed_at"]
            comp_by = actor if new_status == "Completed" and existing["status"] != "Completed" else existing["completed_by"]

            conn.execute(
                """
                UPDATE findings
                SET status=?, owner=?, team_leader=?, email_triggered_date=?, reminder_count=?,
                    last_reminder_date=?, completed_at=?, completed_by=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (new_status, new_owner, new_leader, new_trig, new_rem_cnt, new_last_rem, comp_at, comp_by, fid),
            )
            log_audit(conn, actor, role, "Findings", "FINDING_UPDATED", existing["finding_code"], f"Status={new_status}; Leader={new_leader}")
            st, ct, bd = _json_resp(200, {"id": fid, "status": new_status})
            return st, ct, bd, extra_headers

        # 9. RCA Management
        if method == "GET" and path == "/api/rcas":
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.*, cl.client_name, f.finding_code
                    FROM rcas r
                    JOIN clients cl ON r.client_id = cl.id
                    LEFT JOIN findings f ON r.finding_id = f.id
                    ORDER BY r.id DESC
                    """
                ).fetchall()
            ]
            st, ct, bd = _json_resp(200, {"rcas": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/rcas":
            denied = require_perm("manage_rcas")
            if denied:
                return denied
            data = parse_json_body()
            if not data.get("client_id") or not data.get("root_cause_category"):
                st, ct, bd = _json_resp(400, {"error": "client_id and root_cause_category are required."})
                return st, ct, bd, extra_headers
            cnt = conn.execute("SELECT COUNT(*) FROM rcas").fetchone()[0] + 1
            r_code = f"RCA-2026-{cnt:03d}"
            conn.execute(
                """
                INSERT INTO rcas (
                    rca_code, finding_id, client_id, payer, root_cause_category,
                    why_summary, corrective_plan, preventive_control, owner, target_date, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r_code,
                    int(data["finding_id"]) if data.get("finding_id") else None,
                    int(data["client_id"]),
                    data.get("payer") or "UnitedHealthcare",
                    data["root_cause_category"],
                    data.get("why_summary") or "",
                    data.get("corrective_plan") or "",
                    data.get("preventive_control") or "",
                    data.get("owner") or actor,
                    data.get("target_date") or "2026-12-22",
                    data.get("status") or "In Review",
                ),
            )
            log_audit(conn, actor, role, "RCA Management", "RCA_CREATED", r_code, data["root_cause_category"])
            st, ct, bd = _json_resp(201, {"rca_code": r_code})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/rcas/"):
            denied = require_perm("manage_rcas")
            if denied:
                return denied
            rid = int(path.split("/api/rcas/", 1)[1])
            data = parse_json_body()
            conn.execute("UPDATE rcas SET status=COALESCE(?, status) WHERE id=?", (data.get("status"), rid))
            log_audit(conn, actor, role, "RCA Management", "RCA_UPDATED", f"RCA #{rid}", f"Status={data.get('status')}")
            st, ct, bd = _json_resp(200, {"id": rid, "status": "updated"})
            return st, ct, bd, extra_headers

        # 10. Action Tracker
        if method == "GET" and path == "/api/actions":
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT a.*, cl.client_name, f.finding_code
                    FROM actions a
                    JOIN clients cl ON a.client_id = cl.id
                    LEFT JOIN findings f ON a.finding_id = f.id
                    ORDER BY CASE a.status WHEN 'Open' THEN 1 WHEN 'In Progress' THEN 2 ELSE 3 END, a.due_date ASC
                    """
                ).fetchall()
            ]
            st, ct, bd = _json_resp(200, {"actions": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/actions":
            denied = require_perm("manage_actions")
            if denied:
                return denied
            data = parse_json_body()
            if not data.get("title") or not data.get("client_id"):
                st, ct, bd = _json_resp(400, {"error": "client_id and title are required."})
                return st, ct, bd, extra_headers
            cnt = conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] + 1
            a_code = f"ACT-2026-{cnt:03d}"
            conn.execute(
                """
                INSERT INTO actions (
                    action_code_ref, client_id, finding_id, rca_id, claim_id,
                    title, action_type, priority, owner, due_date, status, expected_recovery, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    a_code,
                    int(data["client_id"]),
                    int(data["finding_id"]) if data.get("finding_id") else None,
                    int(data["rca_id"]) if data.get("rca_id") else None,
                    data.get("claim_id") or "",
                    data["title"].strip(),
                    data.get("action_type") or "AR Follow-up",
                    data.get("priority") or "High",
                    data.get("owner") or actor,
                    data.get("due_date") or "2026-12-15",
                    data.get("status") or "Open",
                    float(data.get("expected_recovery") or 0),
                    data.get("notes") or "",
                ),
            )
            log_audit(conn, actor, role, "Action Tracker", "ACTION_CREATED", a_code, data["title"])
            st, ct, bd = _json_resp(201, {"action_code_ref": a_code})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/actions/"):
            denied = require_perm("manage_actions")
            if denied:
                return denied
            aid = int(path.split("/api/actions/", 1)[1])
            data = parse_json_body()
            conn.execute(
                "UPDATE actions SET status=COALESCE(?, status), owner=COALESCE(?, owner), updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (data.get("status"), data.get("owner"), aid),
            )
            log_audit(conn, actor, role, "Action Tracker", "ACTION_UPDATED", f"Action #{aid}", f"Status={data.get('status')}")
            st, ct, bd = _json_resp(200, {"id": aid, "status": "updated"})
            return st, ct, bd, extra_headers

        # 11. Recovery Tracker
        if method == "GET" and path == "/api/recoveries":
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.*, cl.client_name
                    FROM recoveries r
                    JOIN clients cl ON r.client_id = cl.id
                    ORDER BY r.recovery_date DESC, r.id DESC
                    """
                ).fetchall()
            ]
            tot_exp = sum(float(r["expected_amount"]) for r in rows)
            tot_rec = sum(float(r["recovered_amount"]) for r in rows)
            by_channel: Dict[str, float] = {}
            for r in rows:
                by_channel[r["recovery_channel"]] = by_channel.get(r["recovery_channel"], 0.0) + float(r["recovered_amount"])
            st, ct, bd = _json_resp(
                200,
                {
                    "recoveries": rows,
                    "summary": {
                        "total_expected": round(tot_exp, 2),
                        "total_recovered": round(tot_rec, 2),
                        "recovery_pct": round((tot_rec / tot_exp * 100.0), 1) if tot_exp > 0 else 0.0,
                        "by_channel": [{"channel": k, "amount": round(v, 2)} for k, v in sorted(by_channel.items(), key=lambda x: x[1], reverse=True)],
                    },
                },
            )
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/recoveries":
            denied = require_perm("manage_recoveries")
            if denied:
                return denied
            data = parse_json_body()
            if not data.get("client_id") or not data.get("recovered_amount"):
                st, ct, bd = _json_resp(400, {"error": "client_id and recovered_amount are required."})
                return st, ct, bd, extra_headers
            cnt = conn.execute("SELECT COUNT(*) FROM recoveries").fetchone()[0] + 1
            rec_code = f"REC-2026-{cnt:03d}"
            conn.execute(
                """
                INSERT INTO recoveries (
                    recovery_code, client_id, claim_id, payer, collector,
                    recovery_date, expected_amount, recovered_amount, recovery_channel, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec_code,
                    int(data["client_id"]),
                    data.get("claim_id") or "",
                    data.get("payer") or "UnitedHealthcare",
                    data.get("collector") or actor,
                    data.get("recovery_date") or "2026-12-08",
                    float(data.get("expected_amount") or data["recovered_amount"]),
                    float(data["recovered_amount"]),
                    data.get("recovery_channel") or "Payer Appeal Won",
                    data.get("notes") or "",
                ),
            )
            log_audit(conn, actor, role, "Recovery Tracker", "RECOVERY_POSTED", rec_code, f"Recovered=${float(data['recovered_amount']):,.2f}")
            sync_current_month_trend(conn)
            st, ct, bd = _json_resp(201, {"recovery_code": rec_code})
            return st, ct, bd, extra_headers

        # 12. Email Escalation Repository
        if method == "GET" and path == "/api/escalations":
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT e.*, cl.client_name
                    FROM escalations e
                    JOIN clients cl ON e.client_id = cl.id
                    ORDER BY e.id DESC
                    """
                ).fetchall()
            ]
            st, ct, bd = _json_resp(200, {"escalations": rows})
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/escalations":
            denied = require_perm("send_escalations")
            if denied:
                return denied
            data = parse_json_body()
            if not data.get("client_id") or not data.get("subject"):
                st, ct, bd = _json_resp(400, {"error": "client_id and subject are required."})
                return st, ct, bd, extra_headers
            cnt = conn.execute("SELECT COUNT(*) FROM escalations").fetchone()[0] + 1
            e_code = f"ESC-2026-{cnt:03d}"
            conn.execute(
                """
                INSERT INTO escalations (
                    escalation_code, client_id, claim_id, payer, recipient_email,
                    recipient_role, subject, email_body, escalation_level, ar_at_risk, status, sla_due_date, sent_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    e_code,
                    int(data["client_id"]),
                    data.get("claim_id") or "",
                    data.get("payer") or "UnitedHealthcare",
                    data.get("recipient_email") or "escalations@payer-relations.example",
                    data.get("recipient_role") or "Payer Relations Lead",
                    data["subject"].strip(),
                    data.get("email_body") or "",
                    data.get("escalation_level") or "Level 2 - Payer JOC",
                    float(data.get("ar_at_risk") or 0),
                    data.get("status") or "Sent",
                    data.get("sla_due_date") or "2026-12-13",
                    actor,
                ),
            )
            log_audit(conn, actor, role, "Email Escalations", "ESCALATION_SENT", e_code, data["subject"])
            st, ct, bd = _json_resp(201, {"escalation_code": e_code})
            return st, ct, bd, extra_headers

        if method == "PATCH" and path.startswith("/api/escalations/"):
            denied = require_perm("send_escalations")
            if denied:
                return denied
            eid = int(path.split("/api/escalations/", 1)[1])
            data = parse_json_body()
            conn.execute("UPDATE escalations SET status=COALESCE(?, status) WHERE id=?", (data.get("status"), eid))
            log_audit(conn, actor, role, "Email Escalations", "ESCALATION_UPDATED", f"Escalation #{eid}", f"Status={data.get('status')}")
            st, ct, bd = _json_resp(200, {"id": eid, "status": "updated"})
            return st, ct, bd, extra_headers

        # 13. AI Endpoints
        if method in ("GET", "POST") and path == "/api/ai/recommendations":
            filters = extract_filters(query)
            if method == "POST" and body_bytes:
                filters.update(parse_json_body())
            st, ct, bd = _json_resp(200, generate_ai_recommendations(conn, filters))
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/ai/draft-escalation":
            data = parse_json_body()
            draft = draft_ai_escalation_email(
                client_name=data.get("client_name") or "Selected Client",
                payer=data.get("payer") or "UnitedHealthcare",
                claim_id=data.get("claim_id") or "",
                balance=float(data.get("balance") or 10000.0),
                status_code=data.get("status_code") or "CO-50 Med Necessity",
                tfl_days=int(data.get("tfl_days") or 14),
                nearing_tfl=bool(data.get("nearing_tfl", True)),
                exceeding_tfl=bool(data.get("exceeding_tfl", False)),
            )
            st, ct, bd = _json_resp(200, draft)
            return st, ct, bd, extra_headers

        if method == "POST" and path == "/api/ai/query":
            data = parse_json_body()
            filters = data.get("filters") or {}
            ans = answer_ai_query(conn, data.get("question") or "", filters)
            st, ct, bd = _json_resp(200, ans)
            return st, ct, bd, extra_headers

        # 14. Audit Logs
        if method == "GET" and path == "/api/audit-logs":
            denied = require_perm("view_audit")
            if denied:
                return denied
            rows = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 120").fetchall()]
            st, ct, bd = _json_resp(200, {"logs": rows})
            return st, ct, bd, extra_headers

        # 15. Exports (Excel XLSX, CSV, Printable PDF Report)
        if method == "GET" and path in ("/api/export/xlsx", "/api/export/csv", "/api/export/pdf-report"):
            denied = require_perm("export_reports")
            if denied:
                return denied
            filters = extract_filters(query)
            where_sql, params = build_claim_where(filters)
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT c.*, cl.client_name, cl.client_code
                    FROM claims c
                    JOIN clients cl ON c.client_id = cl.id
                    WHERE {where_sql}
                    ORDER BY c.aging_days DESC, c.claim_balance DESC
                    LIMIT 2500
                    """,
                    params,
                ).fetchall()
            ]
            headers_row = [
                "Visit/Claim #", "MRN / Chart #", "Client", "Payer", "Location", "DOS", "CPT",
                "Claim Balance", "Aging Days", "Aging Bucket", "Worked By",
                "Inventory Status", "Action Code", "Status Code",
                "TFL Limit", "TFL Status", "AI Score", "AI Next Action",
            ]
            data_rows = []
            for r in rows:
                sc = score_claim(r)
                data_rows.append(
                    [
                        r["claim_id"], r.get("mrn_chart", ""), r["client_name"], r["payer"], r["location"], r["dos"], r.get("cpt_code", ""),
                        r["claim_balance"], r["aging_days"], r["aging_bucket"], r["worked_by"] or "Unassigned",
                        r["inventory_status"], r["action_code"], r["status_code"],
                        r.get("tfl_limit", 180), r.get("tfl_status", ""),
                        sc["ai_score"], sc["ai_action_code"],
                    ]
                )

            if path == "/api/export/csv":
                csv_bytes = build_csv_bytes(headers_row, data_rows)
                extra_headers["Content-Disposition"] = 'attachment; filename="Control_Tower_Aging_Export.csv"'
                log_audit(conn, actor, role, "Exports", "EXPORT_CSV", f"{len(data_rows)} claims", "Exported filtered claims CSV")
                return 200, "text/csv; charset=utf-8", csv_bytes, extra_headers

            if path == "/api/export/xlsx":
                ai_recs = generate_ai_recommendations(conn, filters)
                client_headers = ["Client Code", "Client Name", "Total AR", "90+ AR", "90+ %", "Gap to 5% Target"]
                client_rows = [
                    [c["client_code"], c["client_name"], round(c["total_ar"], 2), round(c["ar_90_plus"], 2), c["pct_90_plus"], c["gap_to_target"]]
                    for c in ai_recs["clients_above_target"]
                ]
                ai_headers = ["Insight ID", "Category", "Severity", "Title", "Impact ($)", "Recommended Action"]
                ai_rows = [
                    [i["id"], i["category"], i["severity"], i["title"], i["impact_amount"], i["recommended_action"]]
                    for i in ai_recs["insights"]
                ]
                xlsx_bytes = build_xlsx_bytes(
                    [
                        {"name": "Aging Inventory", "headers": headers_row, "rows": data_rows},
                        {"name": "Clients Above 5 Pct", "headers": client_headers, "rows": client_rows},
                        {"name": "AI Recommendations", "headers": ai_headers, "rows": ai_rows},
                    ]
                )
                extra_headers["Content-Disposition"] = 'attachment; filename="iMagnum_90Plus_Control_Tower.xlsx"'
                log_audit(conn, actor, role, "Exports", "EXPORT_XLSX", f"{len(data_rows)} claims", "Exported multi-sheet Excel workbook")
                return (
                    200,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    xlsx_bytes,
                    extra_headers,
                )

            # PDF Printable Report
            summary = compute_kpis_and_breakdowns(conn, filters)
            ai_recs = generate_ai_recommendations(conn, filters)
            html_str = build_printable_report_html(
                summary["kpis"],
                ai_recs["portfolio_summary"],
                ai_recs["clients_above_target"],
                ai_recs["top_claim_recommendations"],
            )
            log_audit(conn, actor, role, "Exports", "EXPORT_PDF_REPORT", "Executive Report", "Generated printable PDF Executive Report")
            return 200, "text/html; charset=utf-8", html_str.encode("utf-8"), extra_headers

    st, ct, bd = _json_resp(404, {"error": f"Unknown API endpoint: {method} {path}"})
    return st, ct, bd, extra_headers
