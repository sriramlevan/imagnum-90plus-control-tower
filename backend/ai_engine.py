"""AI Recommendation & Next-Best-Action Engine for 90+ AR Control Tower."""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List

from backend.db import build_claim_where, is_yet_to_address

STATUS_PLAYBOOKS: Dict[str, Dict[str, Any]] = {
    "CO-50 Med Necessity": {
        "action_code": "APPEAL_L1",
        "recovery_prob": 0.78,
        "playbook": "Attach operative notes & clinical medical-necessity summary; submit Level 1 electronic appeal.",
        "rca_category": "Clinical Documentation Deficiency",
    },
    "CO-16 Missing Info": {
        "action_code": "REBILL",
        "recovery_prob": 0.89,
        "playbook": "Validate referring NPI / modifier / demographic field and trigger same-day clearinghouse rebill.",
        "rca_category": "Front-End Demographic / Coding Gap",
    },
    "CO-197 Pre-Auth": {
        "action_code": "AUTH_RETRO",
        "recovery_prob": 0.68,
        "playbook": "Request retro-authorization with clinical urgency attestation and escalate to Payer Provider Rep.",
        "rca_category": "Prior Auth Workflow Gap",
    },
    "CO-29 Time Limit": {
        "action_code": "APPEAL_L1",
        "recovery_prob": 0.42,
        "playbook": "Compile proof of timely submission (277CA / clearinghouse trace) and file TFL reconsideration.",
        "rca_category": "Timely Filing SLA Blindspot",
    },
    "PR-1 Deductible": {
        "action_code": "EOB_VERIFY",
        "recovery_prob": 0.84,
        "playbook": "Verify secondary insurance crossover or PR-1 responsibility routing.",
        "rca_category": "PR-1 Responsibility / COB Verification",
    },
    "OA-23 Prior Payer": {
        "action_code": "EOB_VERIFY",
        "recovery_prob": 0.86,
        "playbook": "Attach primary payer EOB/ERA and resubmit secondary claim via 837COB.",
        "rca_category": "COB / Secondary EOB Crossover Delay",
    },
    "CO-97 Bundled Service": {
        "action_code": "CODING_AUDIT",
        "recovery_prob": 0.72,
        "playbook": "Audit NCCI bundling edits; apply Modifier 59/XS where distinct procedural service applies.",
        "rca_category": "Coding / Modifier Accuracy",
    },
    "PEND-REVIEW": {
        "action_code": "PAYER_CALL",
        "recovery_prob": 0.81,
        "playbook": "Contact payer claims desk for adjudication status and obtain reference number.",
        "rca_category": "Payer Adjudication Bottleneck",
    },
    "NO-RESPONSE": {
        "action_code": "ESC_PAYER",
        "recovery_prob": 0.74,
        "playbook": "Escalate aged silent claim to Payer Relations JOC queue with batch tracking ID.",
        "rca_category": "EDI / Payer Portal Hold",
    },
}


def score_claim(row: Dict[str, Any]) -> Dict[str, Any]:
    """Compute AI Risk & Recovery Priority Score (0-100), Next-Best-Action, and explanation."""
    balance = float(row.get("claim_balance") or 0)
    aging_days = int(row.get("aging_days") or 0)
    nearing_tfl = bool(row.get("nearing_tfl"))
    exceeding_tfl = bool(row.get("exceeding_tfl"))
    tfl_days = int(row.get("tfl_days_remaining") or 90)
    worked_by = (row.get("worked_by") or "").strip()
    inv_status = row.get("inventory_status") or ""
    status_code = row.get("status_code") or ""
    high_dollar_threshold = float(row.get("high_dollar_threshold") or 5000.0)

    is_no_touch = is_yet_to_address(status_code)
    is_high_dollar = balance >= high_dollar_threshold

    score = 18.0
    reasons: List[str] = []

    # Financial weight (up to 28 pts)
    if balance >= 20000:
        score += 28
        reasons.append(f"Ultra-high balance (${balance:,.0f})")
    elif is_high_dollar:
        score += 20
        reasons.append(f"High-dollar claim (${balance:,.0f})")
    elif balance >= 2000:
        score += 10

    # Aging weight (up to 22 pts)
    if aging_days >= 181:
        score += 22
        reasons.append(f"Severe 181+ aging ({aging_days}d)")
    elif aging_days >= 121:
        score += 17
        reasons.append(f"121-180d aged ({aging_days}d)")
    elif aging_days > 90:
        score += 12
        reasons.append(f"90+ AR bucket ({aging_days}d)")

    # TFL urgency (up to 22 pts)
    if exceeding_tfl:
        score += 22
        reasons.append(f"Exceeded TFL ({abs(tfl_days)}d overdue)")
    elif nearing_tfl:
        score += 18
        reasons.append(f"Nearing TFL ({max(tfl_days, 1)}d left)")

    # No Touch penalty (up to 12 pts)
    if is_no_touch:
        score += 12
        reasons.append("Unworked No-Touch inventory")

    playbook = STATUS_PLAYBOOKS.get(
        status_code,
        {
            "action_code": "PAYER_CALL",
            "recovery_prob": 0.76,
            "playbook": "Review claim adjudication status and assign analyst follow-up.",
            "rca_category": "General AR Follow-up",
        },
    )

    rec_action = playbook["action_code"]
    if exceeding_tfl or (nearing_tfl and tfl_days <= 10):
        rec_action = "ESC_PAYER"

    prob = float(playbook["recovery_prob"])
    if exceeding_tfl:
        prob = max(0.32, prob - 0.25)
    elif is_no_touch and aging_days > 120:
        prob = max(0.50, prob - 0.08)

    est_recovery = round(balance * prob, 2)
    final_score = min(99, int(round(score)))

    return {
        "ai_score": final_score,
        "ai_tier": "Immediate" if final_score >= 78 else ("High" if final_score >= 58 else "Standard"),
        "ai_action_code": rec_action,
        "ai_recovery_prob": round(prob * 100, 1),
        "ai_est_recovery": est_recovery,
        "ai_recommendation": playbook["playbook"],
        "ai_rationale": " • ".join(reasons) if reasons else "Routine aging monitoring",
        "ai_rca_category": playbook["rca_category"],
        "escalate_recommended": bool(exceeding_tfl or (nearing_tfl and balance >= 5000) or (is_no_touch and balance >= 12000)),
    }


def generate_ai_recommendations(conn: sqlite3.Connection, filters: Dict[str, Any]) -> Dict[str, Any]:
    """Analyze filtered portfolio and produce actionable AI insights, Path-to-5% plan, and top claim actions."""
    where_sql, params = build_claim_where(filters)
    rows = conn.execute(
        f"""
        SELECT c.*, cl.client_name, cl.client_code, cl.target_90_pct, cl.high_dollar_threshold, cl.ops_manager
        FROM claims c
        JOIN clients cl ON c.client_id = cl.id
        WHERE {where_sql}
        """,
        params,
    ).fetchall()

    claims = [dict(r) for r in rows]
    total_ar = sum(c["claim_balance"] for c in claims)
    ar_90_plus = sum(c["claim_balance"] for c in claims if c["aging_days"] > 90)
    pct_90 = (ar_90_plus / total_ar * 100.0) if total_ar > 0 else 0.0

    # Score 90+ and risk claims
    scored_claims: List[Dict[str, Any]] = []
    client_buckets: Dict[int, Dict[str, Any]] = {}
    payer_buckets: Dict[str, Dict[str, Any]] = {}
    status_buckets: Dict[str, Dict[str, Any]] = {}

    no_touch_90_val = 0.0
    no_touch_90_cnt = 0
    nearing_tfl_val = 0.0
    nearing_tfl_cnt = 0
    exceeding_tfl_val = 0.0
    exceeding_tfl_cnt = 0
    high_dollar_90_val = 0.0
    high_dollar_90_cnt = 0

    for c in claims:
        bal = float(c["claim_balance"])
        is_90 = c["aging_days"] > 90
        cid = c["client_id"]
        cb = client_buckets.setdefault(
            cid,
            {
                "client_id": cid,
                "client_code": c["client_code"],
                "client_name": c["client_name"],
                "target_pct": float(c["target_90_pct"] or 5.0),
                "total_ar": 0.0,
                "ar_90_plus": 0.0,
                "no_touch_90": 0.0,
                "tfl_risk_ar": 0.0,
                "high_dollar_90": 0.0,
            },
        )
        cb["total_ar"] += bal
        if is_90:
            cb["ar_90_plus"] += bal
            if is_yet_to_address(c["status_code"]):
                cb["no_touch_90"] += bal
                no_touch_90_val += bal
                no_touch_90_cnt += 1
                if bal >= float(c["high_dollar_threshold"] or 5000.0):
                    cb["high_dollar_90"] += bal
                    high_dollar_90_val += bal
                    high_dollar_90_cnt += 1

        if c["nearing_tfl"]:
            nearing_tfl_val += bal
            nearing_tfl_cnt += 1
            cb["tfl_risk_ar"] += bal
        if c["exceeding_tfl"]:
            exceeding_tfl_val += bal
            exceeding_tfl_cnt += 1
            cb["tfl_risk_ar"] += bal

        if is_90:
            pb = payer_buckets.setdefault(c["payer"], {"payer": c["payer"], "ar_90": 0.0, "count": 0, "tfl": 0})
            pb["ar_90"] += bal
            pb["count"] += 1
            if c["nearing_tfl"] or c["exceeding_tfl"]:
                pb["tfl"] += 1

            sb = status_buckets.setdefault(c["status_code"] or "UNSPECIFIED", {"status_code": c["status_code"] or "UNSPECIFIED", "ar_90": 0.0, "count": 0})
            sb["ar_90"] += bal
            sb["count"] += 1

        if is_90 or c["nearing_tfl"] or c["exceeding_tfl"] or bal >= float(c["high_dollar_threshold"] or 5000.0):
            ai = score_claim(c)
            scored_claims.append({**c, **ai})

    scored_claims.sort(key=lambda x: (x["ai_score"], x["claim_balance"]), reverse=True)

    # Path-to-5% Simulation across clients above target
    gap_to_5_dollars = max(0.0, ar_90_plus - (total_ar * 0.05))
    clients_above_target: List[Dict[str, Any]] = []
    for cb in client_buckets.values():
        t_ar = cb["total_ar"]
        pct = (cb["ar_90_plus"] / t_ar * 100.0) if t_ar > 0 else 0.0
        target = cb["target_pct"]
        if pct > target:
            gap_dollars = max(0.0, cb["ar_90_plus"] - (t_ar * (target / 100.0)))
            clients_above_target.append(
                {
                    **cb,
                    "pct_90_plus": round(pct, 2),
                    "gap_to_target": round(gap_dollars, 2),
                }
            )
    clients_above_target.sort(key=lambda x: x["gap_to_target"], reverse=True)

    # Estimate leverage from top 25 AI-prioritized claims
    top_claims = scored_claims[:25]
    top_25_est_recovery = sum(c["ai_est_recovery"] for c in top_claims if c["aging_days"] > 90)
    projected_pct_after_ai = ((max(0.0, ar_90_plus - top_25_est_recovery)) / total_ar * 100.0) if total_ar > 0 else 0.0

    top_payer = max(payer_buckets.values(), key=lambda x: x["ar_90"]) if payer_buckets else None
    top_status = max(status_buckets.values(), key=lambda x: x["ar_90"]) if status_buckets else None

    insights: List[Dict[str, Any]] = []

    if gap_to_5_dollars > 0:
        insights.append(
            {
                "id": "AI-PATH-5",
                "category": "Path to <5% Target",
                "severity": "Critical" if pct_90 > 7.5 else "High",
                "title": f"Clear ${gap_to_5_dollars:,.0f} in 90+ AR to achieve <5.0% enterprise compliance",
                "summary": (
                    f"Current 90+ AR stands at {pct_90:.2f}% (${ar_90_plus:,.0f} of ${total_ar:,.0f}). "
                    f"Executing the top 25 AI-ranked interventions yields an estimated ${top_25_est_recovery:,.0f} recovery, "
                    f"projecting 90+ AR down to {projected_pct_after_ai:.2f}%."
                ),
                "impact_amount": round(gap_to_5_dollars, 2),
                "recommended_action": "Launch Top-25 AI Blitz",
                "target_module": "high_dollar",
            }
        )
    else:
        insights.append(
            {
                "id": "AI-TARGET-MET",
                "category": "Target Compliance",
                "severity": "Low",
                "title": f"Portfolio is currently compliant at {pct_90:.2f}% (<5.0% target)",
                "summary": "Maintain proactive Nearing-TFL and No-Touch controls to lock in <5% performance.",
                "impact_amount": round(ar_90_plus, 2),
                "recommended_action": "Monitor TFL Radar",
                "target_module": "nearing_tfl",
            }
        )

    if nearing_tfl_cnt + exceeding_tfl_cnt > 0:
        insights.append(
            {
                "id": "AI-TFL-RESCUE",
                "category": "Timely Filing Risk",
                "severity": "Critical",
                "title": f"${nearing_tfl_val + exceeding_tfl_val:,.0f} across {nearing_tfl_cnt + exceeding_tfl_cnt} claims in TFL danger window",
                "summary": (
                    f"{nearing_tfl_cnt} claims (${nearing_tfl_val:,.0f}) are Nearing TFL and "
                    f"{exceeding_tfl_cnt} claims (${exceeding_tfl_val:,.0f}) have Exceeded TFL. "
                    "AI recommends immediate Level 2/3 Payer Escalations & certified appeals."
                ),
                "impact_amount": round(nearing_tfl_val + exceeding_tfl_val, 2),
                "recommended_action": "Open TFL Rescue Queue",
                "target_module": "nearing_tfl",
            }
        )

    if no_touch_90_cnt > 0:
        insights.append(
            {
                "id": "AI-NOTOUCH-TRIAGE",
                "category": "No-Touch Bottleneck",
                "severity": "High",
                "title": f"Reassign {no_touch_90_cnt} unworked 90+ claims (${no_touch_90_val:,.0f})",
                "summary": (
                    "Unassigned No-Touch claims in the 91-365+ day window lose ~12% collectability per 30 days. "
                    "Distribute top high-dollar No-Touch claims to senior AR analysts today."
                ),
                "impact_amount": round(no_touch_90_val, 2),
                "recommended_action": "Auto-Triage No Touch",
                "target_module": "no_touch",
            }
        )

    if top_payer and top_status:
        pb_info = STATUS_PLAYBOOKS.get(top_status["status_code"], {})
        insights.append(
            {
                "id": "AI-PAYER-RCA",
                "category": "Systemic Denial Pattern",
                "severity": "High",
                "title": f"{top_payer['payer']} + {top_status['status_code']} drives ${top_status['ar_90']:,.0f} backlog",
                "summary": (
                    f"{top_payer['payer']} holds ${top_payer['ar_90']:,.0f} in 90+ AR ({top_payer['count']} claims, "
                    f"{top_payer['tfl']} TFL-flagged). Recommended systemic RCA: {pb_info.get('rca_category', 'Payer Workflow Review')}."
                ),
                "impact_amount": round(top_payer["ar_90"], 2),
                "recommended_action": "Create Systemic RCA",
                "target_module": "rcas",
            }
        )

    if high_dollar_90_cnt > 0:
        insights.append(
            {
                "id": "AI-HIGH-DOLLAR",
                "category": "High-Dollar Leverage",
                "severity": "High",
                "title": f"{high_dollar_90_cnt} High-Dollar 90+ claims represent ${high_dollar_90_val:,.0f}",
                "summary": (
                    "Concentrating analyst capacity on High-Dollar 90+ claims achieves 3.4x faster 90+ AR % reduction "
                    "compared to FIFO queue order."
                ),
                "impact_amount": round(high_dollar_90_val, 2),
                "recommended_action": "Work High Dollar First",
                "target_module": "high_dollar",
            }
        )

    return {
        "portfolio_summary": {
            "total_ar": round(total_ar, 2),
            "ar_90_plus": round(ar_90_plus, 2),
            "pct_90_plus": round(pct_90, 2),
            "target_pct": 5.0,
            "gap_to_5_dollars": round(gap_to_5_dollars, 2),
            "projected_pct_after_top25": round(projected_pct_after_ai, 2),
            "top_25_est_recovery": round(top_25_est_recovery, 2),
            "clients_above_target_count": len(clients_above_target),
        },
        "insights": insights,
        "clients_above_target": clients_above_target[:12],
        "top_claim_recommendations": scored_claims[:20],
    }


def draft_ai_escalation_email(
    client_name: str,
    payer: str,
    claim_id: str,
    balance: float,
    status_code: str,
    tfl_days: int,
    nearing_tfl: bool,
    exceeding_tfl: bool,
) -> Dict[str, str]:
    """Generate a tailored AI escalation email subject & body for payer or client escalation."""
    urgency = "CRITICAL TFL EXCEEDED" if exceeding_tfl else ("URGENT NEARING TFL" if nearing_tfl else "HIGH PRIORITY 90+ AR")
    playbook = STATUS_PLAYBOOKS.get(status_code, {}).get(
        "playbook", "Expedited claims adjudication and payment release."
    )
    tfl_line = (
        f"Timely Filing Window Status: EXCEEDED by {abs(tfl_days)} days (Proof of prior timely submission attached)."
        if exceeding_tfl
        else (
            f"Timely Filing Window Status: {max(tfl_days, 1)} days remaining before payer TFL expiration."
            if nearing_tfl
            else f"Timely Filing Window Status: {tfl_days} days remaining."
        )
    )
    claim_part = f"Claim {claim_id}" if claim_id else "Aged 90+ Claim Batch"
    subject = f"[{urgency}] {client_name} | {payer} | {claim_part} (${balance:,.2f}) - Action Required"
    body = (
        f"Dear {payer} Provider Relations & Claims Escalation Team,\n\n"
        f"We are formally escalating {claim_part} on behalf of {client_name} with an outstanding balance of ${balance:,.2f}.\n\n"
        f"• Denial / Status Code: {status_code or 'Pending Adjudication'}\n"
        f"• {tfl_line}\n"
        f"• Recommended Resolution Path: {playbook}\n\n"
        f"Please assign a senior claims specialist and confirm adjudication reference number within 48 business hours "
        f"to prevent avoidable timely filing loss or executive JOC escalation.\n\n"
        f"Respectfully,\n"
        f"iMagnum 90+ AR Control Tower Operations"
    )
    return {"subject": subject, "body": body, "level": "Level 3 - Executive" if exceeding_tfl else "Level 2 - Payer JOC"}


def draft_ai_finding_email(
    findings: List[Dict[str, Any]],
    reminder_stage: str = "initial",
    triggered_date: str = "",
) -> Dict[str, str]:
    """Generate copy-paste ready AI email subject & body for one or more Findings across weekly reminder stages."""
    stage = (reminder_stage or "initial").strip().lower()
    stage_meta = {
        "initial": ("ACTION REQUIRED", "Initial Audit Notification", "Kindly review the finding(s) below and initiate corrective follow-up with target resolution ETA."),
        "1st": ("1ST WEEKLY REMINDER", "1st Reminder (Week 1 / 7+ Days)", "This is the 1st weekly reminder (7+ days since initial outreach). Please provide claim status and remediation update."),
        "2nd": ("2ND WEEKLY REMINDER", "2nd Reminder (Week 2 / 14+ Days)", "This is the 2nd weekly reminder (14+ days elapsed). Immediate Team Leader follow-up is required to avoid SLA breach."),
        "3rd": ("3RD WEEKLY REMINDER", "3rd Reminder (Week 3 / 21+ Days)", "This is the 3rd weekly reminder (21+ days elapsed). Final pre-escalation notice prior to Leadership review."),
        "gt3rd": ("OVERDUE ESCALATION (>3RD REMINDER)", ">3rd Reminder (Week 4+ / >21 Days)", "This item has exceeded 3 weekly reminders. Urgent executive escalation and same-day recovery plan are required."),
    }
    prefix, stage_label, opening_line = stage_meta.get(stage, stage_meta["initial"])

    codes = [f.get("finding_code", "") for f in findings if f.get("finding_code")]
    clients = sorted({f.get("client_name", "") for f in findings if f.get("client_name")})
    leaders = sorted({(f.get("team_leader") or f.get("owner") or "Team Leader").strip() for f in findings})
    total_impact = sum(float(f.get("ar_impact") or 0.0) for f in findings)
    total_claims = sum(len(f.get("linked_claims") or []) for f in findings)

    client_str = clients[0] if len(clients) == 1 else f"{len(clients)} Clients"
    code_str = ", ".join(codes[:4]) + (f" (+{len(codes) - 4} more)" if len(codes) > 4 else "")
    title_hint = findings[0].get("title", "RCM Audit Finding") if len(findings) == 1 else f"{len(findings)} Audit Findings"
    subject = f"[{prefix}] {client_str} | {code_str}: {title_hint} (${total_impact:,.2f} AR Impact)"

    lines = [
        f"Hi {', '.join(leaders)},",
        "",
        opening_line,
        "",
        f"Summary ({stage_label}):",
        f"- Findings Included: {code_str}",
        f"- Client(s): {', '.join(clients) if clients else 'Enterprise Portfolio'}",
        f"- Assigned Team Leader(s): {', '.join(leaders)}",
        f"- Total AR Impact: ${total_impact:,.2f} ({total_claims} linked claim(s))",
    ]
    if triggered_date:
        lines.append(f"- Initial Email Date: {triggered_date}")
    lines.append("")

    for f in findings:
        f_claims = f.get("linked_claims") or []
        lines.append(
            f"=== {f.get('finding_code')} | {f.get('title')} [{f.get('severity', 'High')} | ${float(f.get('ar_impact') or 0):,.2f}] ==="
        )
        lines.append(
            f"Client: {f.get('client_name', '')} | Category: {f.get('category', '')} | Team Leader: {f.get('team_leader') or f.get('owner') or ''}"
        )
        if f.get("description"):
            lines.append(f"Notes: {f['description']}")
        if f_claims:
            lines.append("Claim Breakdown:")
            for c in f_claims[:25]:
                lines.append(
                    f"  - Visit/Claim #: {c.get('claim_id')} | MRN: {c.get('mrn_chart') or 'N/A'} | "
                    f"Payer: {c.get('payer')} | DOS: {c.get('dos')} | Age: {c.get('aging_days')}d ({c.get('aging_bucket')}) | "
                    f"Bal: ${float(c.get('claim_balance') or 0):,.2f} | Status: {c.get('status_code')} | TFL: {c.get('tfl_status', 'Within TFL')}"
                )
            if len(f_claims) > 25:
                lines.append(f"  ... and {len(f_claims) - 25} additional linked claims.")
        elif f.get("claim_id"):
            lines.append(f"Claim Reference(s): {f['claim_id']}")
        lines.append("")

    lines.extend([
        "Requested Action:",
        "1. Review the root cause and linked claims above.",
        "2. Confirm corrective action (Rebill / Appeal / Retro-Auth / Payer Follow-up) and target closure date.",
        "3. Reply with updated status so this Finding can be marked Completed in the Control Tower.",
        "",
        "Regards,",
        "iMagnum 90+ AR Control Tower Operations",
    ])
    return {
        "subject": subject,
        "body": "\n".join(lines),
        "stage": stage,
        "stage_label": stage_label,
    }


def _matches_bucket_filter(claim: Dict[str, Any], bucket_filter: str) -> bool:
    if not bucket_filter:
        return True
    days = int(claim.get("aging_days") or 0)
    b = (claim.get("aging_bucket") or "").strip()
    if bucket_filter == "90+":
        return days > 90
    if bucket_filter == "<90":
        return days <= 90
    return b == bucket_filter


def _detect_bucket_in_question(q: str) -> str:
    import re

    if re.search(r"\b365\+|over 365|above 365\b", q):
        return "365+"
    if "181-365" in q or "181 to 365" in q or re.search(r"\b180\+\b", q):
        return "181-365"
    if "121-180" in q or "121 to 180" in q:
        return "121-180"
    if "91-120" in q or "91 to 120" in q:
        return "91-120"
    if "61-90" in q or "61 to 90" in q:
        return "61-90"
    if "31-60" in q or "31 to 60" in q:
        return "31-60"
    if "0-30" in q or "0 to 30" in q:
        return "0-30"
    if "under 90" in q or "<90" in q or "less than 90" in q:
        return "<90"
    if "90+" in q or "over 90" in q or "above 90" in q or ">90" in q:
        return "90+"
    return ""


def _summarize_claims_slice(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total_ar = sum(float(c.get("claim_balance") or 0.0) for c in rows)
    claims_90 = [c for c in rows if int(c.get("aging_days") or 0) > 90]
    ar_90 = sum(float(c.get("claim_balance") or 0.0) for c in claims_90)
    pct_90 = round((ar_90 / total_ar * 100.0), 2) if total_ar > 0 else 0.0
    yta = [c for c in rows if is_yet_to_address(c.get("status_code") or "")]
    tfl_ex = [c for c in rows if c.get("exceeding_tfl")]
    tfl_nr = [c for c in rows if c.get("nearing_tfl") and not c.get("exceeding_tfl")]
    top_payers: Dict[str, float] = {}
    top_statuses: Dict[str, float] = {}
    for c in rows:
        bal = float(c.get("claim_balance") or 0.0)
        p = c.get("payer") or "Unknown"
        sc = c.get("status_code") or "Unspecified"
        top_payers[p] = top_payers.get(p, 0.0) + bal
        top_statuses[sc] = top_statuses.get(sc, 0.0) + bal
    return {
        "count": len(rows),
        "total_ar": total_ar,
        "count_90": len(claims_90),
        "ar_90": ar_90,
        "pct_90": pct_90,
        "yta_count": len(yta),
        "yta_ar": sum(float(c.get("claim_balance") or 0.0) for c in yta),
        "tfl_exceeded_count": len(tfl_ex),
        "tfl_nearing_count": len(tfl_nr),
        "top_payers": sorted(top_payers.items(), key=lambda x: x[1], reverse=True)[:5],
        "top_statuses": sorted(top_statuses.items(), key=lambda x: x[1], reverse=True)[:5],
    }


def _format_claim_bullet(c: Dict[str, Any]) -> str:
    sc = score_claim(c)
    tfl_txt = (
        f"TFL EXCEEDED ({abs(int(c.get('tfl_days_remaining') or 0))}d)"
        if c.get("exceeding_tfl")
        else (f"{int(c.get('tfl_days_remaining') or 0)}d to TFL" if c.get("nearing_tfl") else f"{c.get('aging_days')}d ({c.get('aging_bucket')})")
    )
    return (
        f"- **{c['claim_id']}** ({c['client_name']} | {c['payer']}): **${float(c['claim_balance']):,.2f}** • "
        f"{tfl_txt} • Status: `{c['status_code']}` • Next: `{sc['ai_action_code']}`"
    )


def answer_ai_query(conn: sqlite3.Connection, question: str, filters: Dict[str, Any]) -> Dict[str, Any]:
    """Answer user's natural-language Control Tower question grounded in live DB data."""
    import re

    raw_q = (question or "").strip()
    q = raw_q.lower()
    tokens = {t.lower() for t in re.findall(r"[A-Za-z0-9._/\-#+]+", raw_q) if len(t) >= 2}

    where_sql, params = build_claim_where(filters)
    all_claims = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT c.*, cl.client_name, cl.client_code, cl.target_90_pct, cl.high_dollar_threshold, cl.ops_manager
            FROM claims c
            JOIN clients cl ON c.client_id = cl.id
            WHERE {where_sql}
            """,
            params,
        ).fetchall()
    ]
    recs = generate_ai_recommendations(conn, filters)
    ps = recs["portfolio_summary"]
    bucket_hint = _detect_bucket_in_question(q)

    # 1. Exact Claim ID / MRN lookup
    exact_claims = [
        c
        for c in all_claims
        if c["claim_id"].lower() in tokens
        or (c.get("mrn_chart") and c["mrn_chart"].lower() in tokens)
        or (len(c["claim_id"]) >= 4 and c["claim_id"].lower() in q)
        or (c.get("mrn_chart") and len(c["mrn_chart"]) >= 4 and c["mrn_chart"].lower() in q)
    ]

    # 2. Email escalation draft request
    if any(w in q for w in ("email", "draft", "write")) and any(w in q for w in ("escalat", "email", "mail", "draft", "payer")):
        target = exact_claims[0] if exact_claims else (recs["top_claim_recommendations"][0] if recs["top_claim_recommendations"] else None)
        if target:
            sc = score_claim(target)
            draft = draft_ai_escalation_email(
                target["client_name"],
                target["payer"],
                target["claim_id"],
                float(target["claim_balance"]),
                target["status_code"],
                int(target["tfl_days_remaining"]),
                bool(target["nearing_tfl"]),
                bool(target["exceeding_tfl"]),
            )
            return {
                "answer": (
                    f"AI escalation draft for **{target['claim_id']}** ({target['client_name']} — {target['payer']}, "
                    f"**${float(target['claim_balance']):,.2f}**, AI Score {sc['ai_score']}/100):\n\n"
                    f"**Subject:** {draft['subject']}\n\n{draft['body']}"
                ),
                "suggested_module": "escalations",
                "draft_email": draft,
            }

    # 3. Direct Visit/Claim # or MRN lookup response
    if exact_claims:
        if len(exact_claims) == 1:
            c = exact_claims[0]
            sc = score_claim(c)
            tfl_desc = (
                c.get("tfl_status")
                or ("TFL Exceeded" if c.get("exceeding_tfl") else ("Nearing TFL" if c.get("nearing_tfl") else "Within TFL"))
            )
            cpt_part = f" | CPT: `{c['cpt_code']}`" if c.get("cpt_code") else ""
            worked = c.get("worked_by") or "Unassigned"
            return {
                "answer": (
                    f"**Claim {c['claim_id']}** ({c['client_code']} — {c['client_name']}):\n"
                    f"- **MRN / Chart #:** {c.get('mrn_chart') or 'N/A'}{cpt_part}\n"
                    f"- **Payer / Location:** {c['payer']} | {c.get('location') or 'N/A'}\n"
                    f"- **DOS / Aging:** {c.get('dos') or 'N/A'} • **{c['aging_days']}d** (`{c['aging_bucket']}`)\n"
                    f"- **Claim Balance:** **${float(c['claim_balance']):,.2f}**\n"
                    f"- **Status / Action Code:** `{c['status_code']}` | `{c.get('action_code') or 'None'}`\n"
                    f"- **Inventory Status / Worked By:** {c.get('inventory_status')} | {worked}\n"
                    f"- **TFL Status:** {tfl_desc} (Limit: {c.get('tfl_limit') or 180}d, Remaining: {c.get('tfl_days_remaining')}d)\n"
                    f"- **AI Score & Next Action:** **{sc['ai_score']}/100** -> `{sc['ai_action_code']}` ({sc['ai_recommendation']})"
                ),
                "suggested_module": "priority_queue",
            }
        s = _summarize_claims_slice(exact_claims)
        lines = [_format_claim_bullet(c) for c in sorted(exact_claims, key=lambda x: float(x["claim_balance"]), reverse=True)[:5]]
        return {
            "answer": (
                f"Found **{s['count']}** matching claim(s) totaling **${s['total_ar']:,.2f}** "
                f"(**${s['ar_90']:,.2f}** in 90+ AR across {s['count_90']} claims):\n" + "\n".join(lines)
            ),
            "suggested_module": "priority_queue",
        }

    # 4. CPT Code match in question
    cpt_hits = [
        c
        for c in all_claims
        if c.get("cpt_code") and any(part.strip().lower() in tokens for part in str(c["cpt_code"]).split(",") if part.strip())
    ]
    if cpt_hits:
        scoped = [c for c in cpt_hits if _matches_bucket_filter(c, bucket_hint)]
        s = _summarize_claims_slice(scoped)
        lines = [_format_claim_bullet(c) for c in sorted(scoped, key=lambda x: float(x["claim_balance"]), reverse=True)[:5]]
        return {
            "answer": (
                f"Claims matching that CPT code{' in ' + bucket_hint if bucket_hint else ''}: "
                f"**{s['count']}** claims totaling **${s['total_ar']:,.2f}** (**${s['ar_90']:,.2f}** in 90+ AR, **{s['pct_90']}%**):\n"
                + ("\n".join(lines) if lines else "No open claims found.")
            ),
            "suggested_module": "priority_queue",
        }

    # 5. Client name / code match (skip generic word "client")
    clients_in_db = [dict(r) for r in conn.execute("SELECT id, client_code, client_name, target_90_pct, high_dollar_threshold FROM clients").fetchall()]
    matched_clients = [
        cl
        for cl in clients_in_db
        if (cl["client_code"].lower() in tokens)
        or (len(cl["client_name"]) >= 3 and cl["client_name"].lower() in q)
        or any(len(w) >= 4 and w.lower() in tokens for w in cl["client_name"].split())
    ]
    if matched_clients and not any(w in q for w in ("all client", "above 5%", "above target", "which client")):
        cl = matched_clients[0]
        cl_claims = [c for c in all_claims if int(c["client_id"]) == int(cl["id"]) and _matches_bucket_filter(c, bucket_hint)]
        s = _summarize_claims_slice(cl_claims)
        target = float(cl["target_90_pct"] or 5.0)
        gap = max(0.0, s["ar_90"] - (s["total_ar"] * (target / 100.0)))
        payer_str = ", ".join(f"{p} (${amt:,.0f})" for p, amt in s["top_payers"][:3]) or "None"
        top_lines = [_format_claim_bullet(c) for c in sorted(cl_claims, key=lambda x: float(x["claim_balance"]), reverse=True)[:4]]
        return {
            "answer": (
                f"**{cl['client_code']} — {cl['client_name']}**{' (' + bucket_hint + ')' if bucket_hint else ''}:\n"
                f"- **Open Claims / Total AR:** **{s['count']}** claims | **${s['total_ar']:,.2f}**\n"
                f"- **90+ AR / %:** **${s['ar_90']:,.2f}** (**{s['pct_90']}%**, {s['count_90']} claims | Target <= {target:.1f}%, Gap: **${gap:,.2f}**)\n"
                f"- **No Touch (Yet to address):** **{s['yta_count']}** claims (**${s['yta_ar']:,.2f}**)\n"
                f"- **TFL Risk:** **{s['tfl_exceeded_count']}** Exceeded, **{s['tfl_nearing_count']}** Nearing\n"
                f"- **Top Payers:** {payer_str}\n"
                + ("**Highest Balance Claims:**\n" + "\n".join(top_lines) if top_lines else "No open claims for this client.")
            ),
            "suggested_module": "leadership",
        }

    # 6. Specific Payer name match in question
    distinct_payers = sorted({c["payer"] for c in all_claims if c.get("payer")})
    matched_payers = [
        p
        for p in distinct_payers
        if (len(p) >= 3 and p.lower() in q) or any(len(w) >= 4 and w.lower() in tokens for w in p.split())
    ]
    if matched_payers:
        p_set = set(matched_payers)
        p_claims = [c for c in all_claims if c["payer"] in p_set and _matches_bucket_filter(c, bucket_hint)]
        s = _summarize_claims_slice(p_claims)
        top_lines = [_format_claim_bullet(c) for c in sorted(p_claims, key=lambda x: float(x["claim_balance"]), reverse=True)[:5]]
        return {
            "answer": (
                f"**Payer Analysis: {', '.join(matched_payers)}**{' (' + bucket_hint + ')' if bucket_hint else ''}:\n"
                f"- **Open Claims / Total AR:** **{s['count']}** claims | **${s['total_ar']:,.2f}**\n"
                f"- **90+ AR:** **${s['ar_90']:,.2f}** (**{s['pct_90']}%**, {s['count_90']} claims)\n"
                f"- **Yet to address / TFL Risk:** **{s['yta_count']}** Yet to address (**${s['yta_ar']:,.2f}**) • "
                f"**{s['tfl_exceeded_count']}** TFL Exceeded, **{s['tfl_nearing_count']}** Nearing TFL\n"
                + ("**Top Claims:**\n" + "\n".join(top_lines) if top_lines else "No open claims match this payer.")
            ),
            "suggested_module": "top_payers",
        }

    # 7. Specific Status Code match in question
    distinct_statuses = sorted({c["status_code"] for c in all_claims if c.get("status_code") and not is_yet_to_address(c["status_code"])})
    matched_statuses = [sc for sc in distinct_statuses if len(sc) >= 4 and (sc.lower() in q or sc.split()[0].lower() in tokens)]
    if matched_statuses:
        s_set = set(matched_statuses)
        sc_claims = [c for c in all_claims if c["status_code"] in s_set and _matches_bucket_filter(c, bucket_hint)]
        s = _summarize_claims_slice(sc_claims)
        top_lines = [_format_claim_bullet(c) for c in sorted(sc_claims, key=lambda x: float(x["claim_balance"]), reverse=True)[:5]]
        return {
            "answer": (
                f"**Status Code Analysis ({', '.join(matched_statuses[:3])})**:\n"
                f"- **{s['count']}** claims totaling **${s['total_ar']:,.2f}** (**${s['ar_90']:,.2f}** in 90+ AR)\n"
                + ("\n".join(top_lines) if top_lines else "No open claims found.")
            ),
            "suggested_module": "priority_queue",
        }

    # 8. Timely Filing (TFL) summary across ALL claims
    if any(w in q for w in ("tfl", "timely", "filing", "expir")):
        scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
        ex_nf = [c for c in scoped if c.get("exceeding_tfl") and is_yet_to_address(c.get("status_code") or "")]
        ex_fu = [c for c in scoped if c.get("exceeding_tfl") and not is_yet_to_address(c.get("status_code") or "")]
        nr_nf = [c for c in scoped if c.get("nearing_tfl") and not c.get("exceeding_tfl") and is_yet_to_address(c.get("status_code") or "")]
        nr_fu = [c for c in scoped if c.get("nearing_tfl") and not c.get("exceeding_tfl") and not is_yet_to_address(c.get("status_code") or "")]
        urgent = sorted(ex_nf + ex_fu + nr_nf + nr_fu, key=lambda x: (0 if x.get("exceeding_tfl") else 1, -float(x["claim_balance"])))[:5]
        return {
            "answer": (
                f"**TFL Exceeded & Nearing TFL Breakdown**{' (' + bucket_hint + ')' if bucket_hint else ''}:\n"
                f"- **TFL Exceeded (No followup happen):** **{len(ex_nf)}** claims (**${sum(float(c['claim_balance']) for c in ex_nf):,.2f}**)\n"
                f"- **TFL Exceeded (Already followup happen):** **{len(ex_fu)}** claims (**${sum(float(c['claim_balance']) for c in ex_fu):,.2f}**)\n"
                f"- **Nearing TFL <=15d (No followup happen):** **{len(nr_nf)}** claims (**${sum(float(c['claim_balance']) for c in nr_nf):,.2f}**)\n"
                f"- **Nearing TFL <=15d (Already followup happen):** **{len(nr_fu)}** claims (**${sum(float(c['claim_balance']) for c in nr_fu):,.2f}**)\n"
                + ("\n**Most Urgent TFL Claims:**\n" + "\n".join(_format_claim_bullet(c) for c in urgent) if urgent else "\nNo TFL-flagged claims in current scope.")
            ),
            "suggested_module": "nearing_tfl",
        }

    # 9. High Dollar Inventory ("Yet to address" & >= threshold)
    if any(w in q for w in ("high dollar", "high-dollar", "highest balance", "largest claim", "biggest claim")):
        scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
        hd = [
            c
            for c in scoped
            if is_yet_to_address(c.get("status_code") or "")
            and float(c.get("claim_balance") or 0.0) >= float(c.get("high_dollar_threshold") or 5000.0)
        ]
        hd.sort(key=lambda x: float(x["claim_balance"]), reverse=True)
        tot_hd = sum(float(c["claim_balance"]) for c in hd)
        return {
            "answer": (
                f"**High Dollar Inventory** (`Yet to address` >= client threshold{' in ' + bucket_hint if bucket_hint else ''}): "
                f"**{len(hd)}** claims totaling **${tot_hd:,.2f}**\n"
                + ("\n".join(_format_claim_bullet(c) for c in hd[:5]) if hd else "No High Dollar claims match current filters.")
            ),
            "suggested_module": "high_dollar",
        }

    # 10. No Touch Inventory ("Yet to address" only)
    if any(w in q for w in ("no touch", "no-touch", "unworked", "yet to address", "untouched", "assign")):
        scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
        nt = [c for c in scoped if is_yet_to_address(c.get("status_code") or "")]
        nt.sort(key=lambda x: (int(x["aging_days"]), float(x["claim_balance"])), reverse=True)
        nt_90 = [c for c in nt if int(c["aging_days"]) > 90]
        return {
            "answer": (
                f"**No Touch Inventory** (`Status Code = Yet to address`{' in ' + bucket_hint if bucket_hint else ''}):\n"
                f"- **Total No Touch:** **{len(nt)}** claims (**${sum(float(c['claim_balance']) for c in nt):,.2f}**)\n"
                f"- **90+ No Touch:** **{len(nt_90)}** claims (**${sum(float(c['claim_balance']) for c in nt_90):,.2f}**)\n"
                + ("\n**Top Priority No-Touch Claims:**\n" + "\n".join(_format_claim_bullet(c) for c in nt[:5]) if nt else "\nNo unworked claims match the current filter.")
            ),
            "suggested_module": "no_touch",
        }

    # 11. Top Payers / Insurance breakdown
    if any(w in q for w in ("payer", "insurance", "insurer", "carrier")):
        scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
        pmap: Dict[str, Dict[str, Any]] = {}
        for c in scoped:
            p = c.get("payer") or "Unknown"
            entry = pmap.setdefault(p, {"payer": p, "cnt": 0, "bal": 0.0, "bal_90": 0.0, "yta": 0})
            b = float(c["claim_balance"])
            entry["cnt"] += 1
            entry["bal"] += b
            if int(c["aging_days"]) > 90:
                entry["bal_90"] += b
            if is_yet_to_address(c.get("status_code") or ""):
                entry["yta"] += 1
        top_p = sorted(pmap.values(), key=lambda x: x["bal"], reverse=True)[:10]
        lines = [
            f"- **#{i}. {p['payer']}**: **${p['bal']:,.2f}** ({p['cnt']} claims | 90+: **${p['bal_90']:,.2f}** | {p['yta']} Yet to address)"
            for i, p in enumerate(top_p, start=1)
        ]
        return {
            "answer": (
                f"**Top Insurance Payers by Claim Balance**{' (' + bucket_hint + ')' if bucket_hint else ''}:\n"
                + ("\n".join(lines) if lines else "No payer claims match current filters.")
            ),
            "suggested_module": "top_payers",
        }

    # 12. Governance Modules: Findings / RCAs / Actions / Recoveries / Escalations / Weekly Compare
    if any(w in q for w in ("finding", "team leader", "reminder")):
        f_rows = [dict(r) for r in conn.execute("SELECT finding_code, title, severity, status, ar_impact, COALESCE(team_leader, owner) AS tl FROM findings ORDER BY id DESC").fetchall()]
        open_f = [f for f in f_rows if f["status"] not in ("Completed", "Resolved")]
        comp_f = [f for f in f_rows if f["status"] in ("Completed", "Resolved")]
        lines = [f"- **{f['finding_code']}** ({f['tl'] or 'Unassigned'}): {f['title']} — **${float(f['ar_impact'] or 0):,.2f}** [{f['status']}]" for f in open_f[:5]]
        return {
            "answer": (
                f"**Findings Management Summary:** **{len(open_f)}** open findings (**${sum(float(f['ar_impact'] or 0) for f in open_f):,.2f}** AR impact), "
                f"**{len(comp_f)}** completed.\n" + ("\n".join(lines) if lines else "No open findings right now.")
            ),
            "suggested_module": "findings",
        }

    if any(w in q for w in ("recover", "collect")):
        r_row = conn.execute("SELECT COUNT(*) AS cnt, COALESCE(SUM(expected_amount),0) AS exp_a, COALESCE(SUM(recovered_amount),0) AS rec_a FROM recoveries").fetchone()
        exp_a, rec_a = float(r_row["exp_a"]), float(r_row["rec_a"])
        pct_r = round((rec_a / exp_a * 100.0), 1) if exp_a > 0 else 0.0
        return {
            "answer": (
                f"**Recovery Tracker:** **{r_row['cnt']}** posted recovery entries totaling **${rec_a:,.2f}** collected "
                f"against **${exp_a:,.2f}** expected (**{pct_r}%** recovery rate)."
            ),
            "suggested_module": "recoveries",
        }

    if any(w in q for w in ("status", "denial", "reason")):
        scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
        smap: Dict[str, Dict[str, Any]] = {}
        for c in scoped:
            sc = c.get("status_code") or "Unspecified"
            e = smap.setdefault(sc, {"sc": sc, "cnt": 0, "bal": 0.0, "bal_90": 0.0})
            e["cnt"] += 1
            e["bal"] += float(c["claim_balance"])
            if int(c["aging_days"]) > 90:
                e["bal_90"] += float(c["claim_balance"])
        top_s = sorted(smap.values(), key=lambda x: x["bal"], reverse=True)[:8]
        lines = [f"- **{x['sc']}**: {x['cnt']} claims — **${x['bal']:,.2f}** (90+: **${x['bal_90']:,.2f}**)" for x in top_s]
        return {
            "answer": (
                f"**Top Status / Denial Codes**{' (' + bucket_hint + ')' if bucket_hint else ''}:\n"
                + ("\n".join(lines) if lines else "No matching claims.")
            ),
            "suggested_module": "priority_queue",
        }

    # 13. Aging Bucket / Count / Breakdown questions
    if bucket_hint or any(w in q for w in ("bucket", "breakdown", "aging", "how many claim", "count")):
        order_keys = [("90+", lambda c: int(c["aging_days"]) > 90), ("61-90", lambda c: c.get("aging_bucket") == "61-90"), ("31-60", lambda c: c.get("aging_bucket") == "31-60"), ("0-30", lambda c: c.get("aging_bucket") == "0-30")]
        if bucket_hint:
            scoped = [c for c in all_claims if _matches_bucket_filter(c, bucket_hint)]
            s = _summarize_claims_slice(scoped)
            top_lines = [_format_claim_bullet(c) for c in sorted(scoped, key=lambda x: float(x["claim_balance"]), reverse=True)[:5]]
            return {
                "answer": (
                    f"**Bucket {bucket_hint} Summary:** **{s['count']}** claims totaling **${s['total_ar']:,.2f}** "
                    f"(**{s['yta_count']}** Yet to address: **${s['yta_ar']:,.2f}**).\n"
                    + ("\n**Top Claims:**\n" + "\n".join(top_lines) if top_lines else "")
                ),
                "suggested_module": "priority_queue",
            }
        lines = []
        for label, pred in order_keys:
            sub = [c for c in all_claims if pred(c)]
            lines.append(f"- **{label}**: **{len(sub)}** claims — **${sum(float(c['claim_balance']) for c in sub):,.2f}**")
        return {
            "answer": (
                f"**Aging Bucket Breakdown** (**{len(all_claims)}** open claims | **${ps['total_ar']:,.2f}** Total AR | **{ps['pct_90_plus']}%** 90+):\n"
                + "\n".join(lines)
            ),
            "suggested_module": "priority_queue",
        }

    # 14. Clients >5% target
    if any(w in q for w in ("client", "5%", "target", "above", "compliance")):
        top_clients = recs["clients_above_target"][:8]
        lines = [
            f"- **{c['client_name']}**: **{c['pct_90_plus']}%** 90+ AR (${c['ar_90_plus']:,.2f} / ${c['total_ar']:,.2f} • Gap to 5.0%: **${c['gap_to_target']:,.2f}**)"
            for c in top_clients
        ]
        return {
            "answer": (
                f"**{ps['clients_above_target_count']}** client(s) in this view are above the 5.0% 90+ AR target. "
                f"Overall 90+ AR is **{ps['pct_90_plus']}%** (${ps['ar_90_plus']:,.2f} of ${ps['total_ar']:,.2f}).\n"
                + ("\n".join(lines) if lines else "All filtered clients are currently under the 5.0% target!")
            ),
            "suggested_module": "leadership",
        }

    # 15. Default Executive Synthesis
    top3 = recs["top_claim_recommendations"][:3]
    lines = [
        f"- **{c['claim_id']}** ({c['client_name']} | {c['payer']}): **${c['claim_balance']:,.2f}** • AI Score **{c['ai_score']}** • Next Action: `{c['ai_action_code']}`"
        for c in top3
    ]
    return {
        "answer": (
            f"**Control Tower AI Brief:** **{len(all_claims)}** open claims totaling **${ps['total_ar']:,.2f}**; "
            f"90+ AR is **{ps['pct_90_plus']}%** (**${ps['ar_90_plus']:,.2f}**). "
            f"Clear **${ps['gap_to_5_dollars']:,.2f}** in 90+ AR to reach **<5.0%**. "
            f"Resolving the top 25 AI-ranked claims yields an estimated **${ps['top_25_est_recovery']:,.2f}**, projecting 90+ AR to **{ps['projected_pct_after_top25']}%**.\n\n"
            + (f"**Top 3 Next-Best Actions:**\n" + "\n".join(lines) if lines else "No open high-risk claims currently loaded.")
        ),
        "suggested_module": "dashboard",
    }
