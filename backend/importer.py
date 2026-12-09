"""Aging Report Importer supporting CSV, TSV, and native XLSX files."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from backend.db import bucket_from_days, classify_tfl, log_audit, parse_dos_date, sync_current_month_trend

HEADER_ALIASES: Dict[str, str] = {
    "claimid": "claim_id",
    "claimno": "claim_id",
    "claimnumber": "claim_id",
    "claim": "claim_id",
    "visitclaim": "claim_id",
    "visitclaimno": "claim_id",
    "visitclaimnumber": "claim_id",
    "visitno": "claim_id",
    "visitid": "claim_id",
    "mrn": "mrn_chart",
    "chart": "mrn_chart",
    "chartno": "mrn_chart",
    "chartnumber": "mrn_chart",
    "mrnchart": "mrn_chart",
    "mrnorchart": "mrn_chart",
    "mrnorchartno": "mrn_chart",
    "client": "client",
    "clientname": "client",
    "clientcode": "client_code",
    "payer": "payer",
    "insurance": "payer",
    "carrier": "payer",
    "provider": "provider",
    "renderingprovider": "provider",
    "location": "location",
    "facility": "location",
    "dos": "dos",
    "dateofservice": "dos",
    "servicedate": "dos",
    "billedamount": "billed_amount",
    "billed": "billed_amount",
    "chargeamount": "billed_amount",
    "claimbalance": "claim_balance",
    "balance": "claim_balance",
    "arbalance": "claim_balance",
    "agingdays": "aging_days",
    "agedays": "aging_days",
    "days": "aging_days",
    "agingbucket": "aging_bucket",
    "bucket": "aging_bucket",
    "workedby": "worked_by",
    "collector": "worked_by",
    "analyst": "worked_by",
    "priority": "priority",
    "inventorystatus": "inventory_status",
    "actioncode": "action_code",
    "statuscode": "status_code",
    "denialcode": "status_code",
    "nearingtfl": "nearing_tfl",
    "neartfl": "nearing_tfl",
    "exceedingtfl": "exceeding_tfl",
    "exceededtfl": "exceeding_tfl",
    "pasttfl": "exceeding_tfl",
    "tfldaysremaining": "tfl_days_remaining",
    "tfldays": "tfl_days_remaining",
    "tfllimit": "tfl_limit",
    "tfl": "tfl_limit",
    "tfldayslimit": "tfl_limit",
    "tflwindow": "tfl_limit",
}

PHI_EXCLUDED_HEADERS = {
    "admitdate",
    "admissiondate",
    "dischargedate",
    "patientname",
    "patient",
    "patientid",
    "patientdob",
    "firstname",
    "lastname",
    "middlename",
    "fullname",
    "dob",
    "dateofbirth",
    "birthdate",
    "ssn",
    "socialsecurity",
    "socialsecuritynumber",
    "memberid",
    "subscriberid",
    "policynumber",
    "insuredid",
    "guarantor",
    "guarantorname",
    "address",
    "street",
    "streetaddress",
    "zipcode",
    "zip",
    "phone",
    "phonenumber",
    "mobile",
    "patientphone",
    "email",
    "patientemail",
}


def _norm_header(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (h or "").strip().lower())


def _parse_bool(val: Any) -> int:
    if isinstance(val, bool):
        return 1 if val else 0
    s = str(val or "").strip().lower()
    return 1 if s in ("1", "true", "yes", "y", "t") else 0


def _parse_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    s = str(val).replace("$", "").replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return default


def _parse_int(val: Any, default: int = 0) -> int:
    if val is None or val == "":
        return default
    try:
        return int(float(str(val).replace(",", "").strip()))
    except ValueError:
        return default


def _col_letters_to_idx(ref: str) -> int:
    letters = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def parse_xlsx_bytes(data: bytes) -> List[Dict[str, str]]:
    """Parse the first worksheet of an XLSX file using standard library XML/zipfile."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in root.findall("s:si", ns):
                texts = [t.text or "" for t in si.findall(".//s:t", ns)]
                shared_strings.append("".join(texts))

        sheet_names = sorted(
            [n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        )
        if not sheet_names:
            return []

        sheet_root = ET.fromstring(zf.read(sheet_names[0]))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        raw_rows: List[List[str]] = []
        for row_el in sheet_root.findall(".//s:sheetData/s:row", ns):
            row_vals: Dict[int, str] = {}
            max_idx = -1
            for c_el in row_el.findall("s:c", ns):
                ref = c_el.attrib.get("r", "")
                c_idx = _col_letters_to_idx(ref) if ref else (max_idx + 1)
                max_idx = max(max_idx, c_idx)
                c_type = c_el.attrib.get("t", "")
                val = ""
                if c_type == "inlineStr":
                    val = "".join(t.text or "" for t in c_el.findall(".//s:t", ns))
                else:
                    v_el = c_el.find("s:v", ns)
                    if v_el is not None and v_el.text is not None:
                        if c_type == "s":
                            si_idx = int(v_el.text)
                            val = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                        else:
                            val = v_el.text
                row_vals[c_idx] = val
            if max_idx >= 0:
                raw_rows.append([row_vals.get(i, "") for i in range(max_idx + 1)])

    if len(raw_rows) < 2:
        return []
    headers = [h.strip() for h in raw_rows[0]]
    records: List[Dict[str, str]] = []
    for r in raw_rows[1:]:
        if not any(cell.strip() for cell in r):
            continue
        rec = {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers)) if headers[i]}
        records.append(rec)
    return records


def parse_delimited_bytes(data: bytes, file_name: str) -> List[Dict[str, str]]:
    text = data.decode("utf-8-sig", errors="replace")
    delimiter = "\t" if file_name.lower().endswith(".tsv") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    return [dict(row) for row in reader if any((v or "").strip() for v in row.values())]


def import_aging_file(
    conn: sqlite3.Connection,
    file_bytes: bytes,
    file_name: str,
    uploaded_by: str,
    actor_role: str,
    default_client_id: Optional[int] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """Parse CSV/TSV/XLSX aging report and upsert claims into database."""
    lower = (file_name or "").lower()
    if lower.endswith(".xlsx"):
        raw_rows = parse_xlsx_bytes(file_bytes)
    else:
        raw_rows = parse_delimited_bytes(file_bytes, file_name)

    if not raw_rows:
        raise ValueError("Uploaded file contains no data rows. Verify headers and rows.")

    # Map clients by name & code
    clients_by_name: Dict[str, int] = {}
    clients_by_code: Dict[str, int] = {}
    first_client_id: Optional[int] = None
    for row in conn.execute("SELECT id, client_code, client_name FROM clients ORDER BY id").fetchall():
        if first_client_id is None:
            first_client_id = row["id"]
        clients_by_name[row["client_name"].strip().lower()] = row["id"]
        clients_by_code[row["client_code"].strip().lower()] = row["id"]

    import secrets
    batch_code = f"BATCH-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2).upper()}"
    cur = conn.execute(
        """
        INSERT INTO aging_uploads (
            batch_code, file_name, client_id, uploaded_by, total_rows, status, notes
        ) VALUES (?, ?, ?, ?, ?, 'Processing', ?)
        RETURNING id
        """,
        (batch_code, file_name, default_client_id, uploaded_by, len(raw_rows), notes),
    )
    batch_id = cur.fetchone()[0]

    inserted = 0
    updated = 0
    rejected = 0
    errors: List[str] = []
    total_ar = 0.0
    ar_90_plus = 0.0
    phi_stripped_set: set[str] = set()
    today = date.today()

    for idx, raw in enumerate(raw_rows, start=2):
        norm: Dict[str, Any] = {}
        for k, v in raw.items():
            nk = _norm_header(k)
            if nk in PHI_EXCLUDED_HEADERS:
                phi_stripped_set.add(k.strip())
                continue
            mapped = HEADER_ALIASES.get(nk)
            if mapped:
                norm[mapped] = v.strip() if isinstance(v, str) else v

        claim_id = str(norm.get("claim_id") or "").strip()
        if not claim_id:
            rejected += 1
            errors.append(f"Row {idx}: Missing Visit/Claim #")
            continue
        mrn_chart = str(norm.get("mrn_chart") or "").strip()

        # Resolve client
        cid = default_client_id
        c_code = str(norm.get("client_code") or "").strip().lower()
        c_name = str(norm.get("client") or "").strip().lower()
        if c_code and c_code in clients_by_code:
            cid = clients_by_code[c_code]
        elif c_name and c_name in clients_by_name:
            cid = clients_by_name[c_name]
        elif cid is None:
            cid = first_client_id

        if cid is None:
            rejected += 1
            errors.append(f"Row {idx}: No target client available")
            continue

        payer = str(norm.get("payer") or "Unspecified").strip() or "Unspecified"
        provider = str(norm.get("provider") or "").strip()
        location = str(norm.get("location") or "").strip()
        dos_raw = str(norm.get("dos") or "").strip()
        dos_parsed = parse_dos_date(dos_raw)
        if norm.get("aging_days") not in (None, ""):
            aging_days = _parse_int(norm.get("aging_days"), 95)
        elif dos_parsed:
            aging_days = max(0, (today - dos_parsed).days)
        else:
            aging_days = 95
        aging_bucket = str(norm.get("aging_bucket") or "").strip() or bucket_from_days(aging_days)
        dos = dos_parsed.isoformat() if dos_parsed else (dos_raw or (today - timedelta(days=aging_days)).isoformat())
        claim_balance = _parse_float(norm.get("claim_balance"), 0.0)
        billed_amount = _parse_float(norm.get("billed_amount"), claim_balance)
        worked_by = str(norm.get("worked_by") or "").strip()
        inv_status = str(norm.get("inventory_status") or "").strip()
        if not inv_status:
            inv_status = "No Touch" if not worked_by else "In Progress"
        priority = str(norm.get("priority") or "").strip()
        if priority not in ("Critical", "High", "Medium", "Low"):
            priority = "Critical" if aging_days > 120 or claim_balance >= 10000 else ("High" if aging_days > 90 else "Medium")

        action_code = str(norm.get("action_code") or "").strip()
        status_code = str(norm.get("status_code") or "").strip() or "Yet to address"
        tfl_limit = _parse_int(norm.get("tfl_limit"), 180)
        tfl_info = classify_tfl(dos, tfl_limit, status_code, fallback_aging_days=aging_days, ref_today=today)
        nearing_tfl = tfl_info["nearing_tfl"]
        exceeding_tfl = tfl_info["exceeding_tfl"]
        tfl_days = tfl_info["tfl_days_remaining"]
        tfl_status = tfl_info["tfl_status"]
        last_touch = today.isoformat() if worked_by else ""

        existing = conn.execute("SELECT id FROM claims WHERE claim_id = ?", (claim_id,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE claims SET
                    client_id=?, mrn_chart=?, payer=?, provider=?, location=?, dos=?, billed_amount=?, claim_balance=?,
                    aging_days=?, aging_bucket=?, worked_by=?, last_touch_date=?, priority=?, inventory_status=?,
                    action_code=?, status_code=?, nearing_tfl=?, exceeding_tfl=?, tfl_limit=?, tfl_days_remaining=?, tfl_status=?,
                    upload_batch_id=?, updated_at=CURRENT_TIMESTAMP
                WHERE claim_id=?
                """,
                (
                    cid, mrn_chart, payer, provider, location, dos, billed_amount, claim_balance,
                    aging_days, aging_bucket, worked_by, last_touch, priority, inv_status,
                    action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days, tfl_status,
                    batch_id, claim_id,
                ),
            )
            updated += 1
        else:
            conn.execute(
                """
                INSERT INTO claims (
                    claim_id, client_id, mrn_chart, payer, provider, location, dos, billed_amount, claim_balance,
                    aging_days, aging_bucket, worked_by, last_touch_date, priority, inventory_status,
                    action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days_remaining, tfl_status, upload_batch_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    claim_id, cid, mrn_chart, payer, provider, location, dos, billed_amount, claim_balance,
                    aging_days, aging_bucket, worked_by, last_touch, priority, inv_status,
                    action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days, tfl_status, batch_id,
                ),
            )
            inserted += 1

        total_ar += claim_balance
        if aging_days > 90:
            ar_90_plus += claim_balance

        conn.execute(
            """
            INSERT INTO upload_claim_snapshots (
                upload_batch_id, client_id, claim_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inventory_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (upload_batch_id, claim_id) DO UPDATE SET
                mrn_chart=excluded.mrn_chart,
                payer=excluded.payer,
                aging_days=excluded.aging_days,
                aging_bucket=excluded.aging_bucket,
                claim_balance=excluded.claim_balance,
                inventory_status=excluded.inventory_status
            """,
            (batch_id, cid, claim_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inv_status),
        )

    conn.execute(
        """
        UPDATE aging_uploads
        SET inserted_rows=?, updated_rows=?, rejected_rows=?, total_ar_amount=?, ar_90_plus_amount=?, status='Completed'
        WHERE id=?
        """,
        (inserted, updated, rejected, round(total_ar, 2), round(ar_90_plus, 2), batch_id),
    )

    log_audit(
        conn,
        uploaded_by,
        actor_role,
        "Aging Upload",
        "IMPORT_COMPLETED",
        batch_code,
        f"File={file_name}; Inserted={inserted}; Updated={updated}; Rejected={rejected}; 90+ AR=${ar_90_plus:,.2f}",
    )
    sync_current_month_trend(conn)

    phi_stripped = sorted(phi_stripped_set)
    comparison = None
    if default_client_id:
        comparison = compare_upload_batches(conn, default_client_id, current_batch_id=batch_id)
    else:
        snap_cids = conn.execute(
            "SELECT DISTINCT client_id FROM upload_claim_snapshots WHERE upload_batch_id = ?", (batch_id,)
        ).fetchall()
        if len(snap_cids) == 1:
            comparison = compare_upload_batches(conn, snap_cids[0][0], current_batch_id=batch_id)

    return {
        "batch_code": batch_code,
        "file_name": file_name,
        "total_rows": len(raw_rows),
        "inserted_rows": inserted,
        "updated_rows": updated,
        "rejected_rows": rejected,
        "total_ar_amount": round(total_ar, 2),
        "ar_90_plus_amount": round(ar_90_plus, 2),
        "phi_columns_stripped": phi_stripped,
        "comparison": comparison,
        "errors": errors[:15],
    }


def compare_upload_batches(
    conn: sqlite3.Connection,
    client_id: int,
    current_batch_id: Optional[int] = None,
    previous_batch_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Compare recent aging upload vs previous upload for a client and count closed claims in 90+ vs <90 buckets."""
    client_row = conn.execute("SELECT id, client_code, client_name FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not client_row:
        return {"available": False, "reason": "Client not found."}

    batches = [
        dict(r)
        for r in conn.execute(
            """
            SELECT DISTINCT au.*
            FROM aging_uploads au
            JOIN upload_claim_snapshots ucs ON ucs.upload_batch_id = au.id
            WHERE ucs.client_id = ?
            ORDER BY au.id DESC
            """,
            (client_id,),
        ).fetchall()
    ]

    if len(batches) < 2 and (not current_batch_id or not previous_batch_id):
        return {
            "available": False,
            "client_id": client_id,
            "client_name": client_row["client_name"],
            "batches": batches,
            "reason": "Need at least 2 aging file uploads with snapshots for this client to compare.",
        }

    batch_by_id = {b["id"]: b for b in batches}
    curr_b = batch_by_id.get(current_batch_id) if current_batch_id else batches[0]
    if not curr_b:
        curr_b = batches[0]

    if previous_batch_id and previous_batch_id in batch_by_id:
        prev_b = batch_by_id[previous_batch_id]
    else:
        older = [b for b in batches if b["id"] < curr_b["id"]]
        prev_b = older[0] if older else batches[1]

    prev_rows = {
        r["claim_id"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM upload_claim_snapshots WHERE upload_batch_id = ? AND client_id = ?",
            (prev_b["id"], client_id),
        ).fetchall()
    }
    curr_rows = {
        r["claim_id"]: dict(r)
        for r in conn.execute(
            "SELECT * FROM upload_claim_snapshots WHERE upload_batch_id = ? AND client_id = ?",
            (curr_b["id"], client_id),
        ).fetchall()
    }

    closed_90_claims: List[Dict[str, Any]] = []
    closed_under_90_claims: List[Dict[str, Any]] = []
    carried_over = 0
    rolled_into_90 = 0

    for clm_id, prev_c in prev_rows.items():
        curr_c = curr_rows.get(clm_id)
        was_open = prev_c["inventory_status"] != "Resolved" and float(prev_c["claim_balance"] or 0) > 0
        is_closed = curr_c is None or (
            was_open
            and (curr_c["inventory_status"] == "Resolved" or float(curr_c["claim_balance"] or 0) <= 0)
        )
        if is_closed:
            reason = "Removed from recent aging (Paid/Closed)" if curr_c is None else f"Status={curr_c['inventory_status']}"
            entry = {
                "claim_id": clm_id,
                "mrn_chart": prev_c.get("mrn_chart", ""),
                "payer": prev_c["payer"],
                "prev_aging_days": prev_c["aging_days"],
                "prev_bucket": prev_c["aging_bucket"],
                "prev_balance": round(float(prev_c["claim_balance"]), 2),
                "close_reason": reason,
            }
            if int(prev_c["aging_days"]) > 90:
                closed_90_claims.append(entry)
            else:
                closed_under_90_claims.append(entry)
        else:
            carried_over += 1
            if int(prev_c["aging_days"]) <= 90 and int(curr_c["aging_days"]) > 90:
                rolled_into_90 += 1

    new_90_cnt = 0
    new_under_90_cnt = 0
    for clm_id, curr_c in curr_rows.items():
        if clm_id not in prev_rows:
            if int(curr_c["aging_days"]) > 90:
                new_90_cnt += 1
            else:
                new_under_90_cnt += 1

    prev_tot = sum(float(r["claim_balance"]) for r in prev_rows.values())
    prev_90 = sum(float(r["claim_balance"]) for r in prev_rows.values() if int(r["aging_days"]) > 90)
    curr_tot = sum(float(r["claim_balance"]) for r in curr_rows.values())
    curr_90 = sum(float(r["claim_balance"]) for r in curr_rows.values() if int(r["aging_days"]) > 90)

    prev_pct = round((prev_90 / prev_tot * 100.0), 2) if prev_tot > 0 else 0.0
    curr_pct = round((curr_90 / curr_tot * 100.0), 2) if curr_tot > 0 else 0.0

    closed_90_amt = round(sum(c["prev_balance"] for c in closed_90_claims), 2)
    closed_u90_amt = round(sum(c["prev_balance"] for c in closed_under_90_claims), 2)

    return {
        "available": True,
        "client_id": client_id,
        "client_code": client_row["client_code"],
        "client_name": client_row["client_name"],
        "batches": batches,
        "previous_batch": {
            "id": prev_b["id"],
            "batch_code": prev_b["batch_code"],
            "file_name": prev_b["file_name"],
            "uploaded_at": prev_b["uploaded_at"],
            "claim_count": len(prev_rows),
            "total_ar": round(prev_tot, 2),
            "ar_90_plus": round(prev_90, 2),
            "pct_90_plus": prev_pct,
        },
        "current_batch": {
            "id": curr_b["id"],
            "batch_code": curr_b["batch_code"],
            "file_name": curr_b["file_name"],
            "uploaded_at": curr_b["uploaded_at"],
            "claim_count": len(curr_rows),
            "total_ar": round(curr_tot, 2),
            "ar_90_plus": round(curr_90, 2),
            "pct_90_plus": curr_pct,
        },
        "closed_90_plus": {
            "count": len(closed_90_claims),
            "amount": closed_90_amt,
            "claims": sorted(closed_90_claims, key=lambda x: x["prev_balance"], reverse=True),
        },
        "closed_under_90": {
            "count": len(closed_under_90_claims),
            "amount": closed_u90_amt,
            "claims": sorted(closed_under_90_claims, key=lambda x: x["prev_balance"], reverse=True),
        },
        "total_closed_count": len(closed_90_claims) + len(closed_under_90_claims),
        "total_closed_amount": round(closed_90_amt + closed_u90_amt, 2),
        "new_claims_90_plus_count": new_90_cnt,
        "new_claims_under_90_count": new_under_90_cnt,
        "carried_over_count": carried_over,
        "rolled_into_90_plus_count": rolled_into_90,
        "net_90_ar_change": round(curr_90 - prev_90, 2),
    }
