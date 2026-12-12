"""Aging Report Importer supporting CSV, TSV, and native XLSX files."""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.db import (
    AGING_BUCKETS,
    bucket_from_days,
    classify_tfl,
    is_yet_to_address,
    log_audit,
    parse_dos_date,
    sync_current_month_trend,
)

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
    "cpt": "cpt_code",
    "cptcode": "cpt_code",
    "cptcodes": "cpt_code",
    "hcpcs": "cpt_code",
    "procedure": "cpt_code",
    "procedurecode": "cpt_code",
    "claimbalance": "claim_balance",
    "balance": "claim_balance",
    "arbalance": "claim_balance",
    "agingdays": "aging_days",
    "agedays": "aging_days",
    "days": "aging_days",
    "agingbucket": "aging_bucket",
    "bucket": "aging_bucket",
    "actioncode": "action_code",
    "statuscode": "status_code",
    "denialcode": "status_code",
    "tfllimit": "tfl_limit",
    "tfl": "tfl_limit",
    "tfldayslimit": "tfl_limit",
    "tflwindow": "tfl_limit",
}

TEMPLATE_HEADER_LABELS: List[str] = [
    "Visit/Claim #",
    "Client Code",
    "MRN / Chart #",
    "Payer",
    "Location",
    "DOS",
    "CPT",
    "Claim Balance",
    "Aging Days",
    "Aging Bucket",
    "Action Code",
    "Status Code",
    "TFL Limit",
]

REQUIRED_TEMPLATE_FIELDS: Tuple[str, ...] = (
    "claim_id",
    "mrn_chart",
    "payer",
    "location",
    "dos",
    "claim_balance",
    "aging_days",
    "aging_bucket",
    "action_code",
    "status_code",
    "tfl_limit",
)

PLACEHOLDER_TEXT_VALUES = {
    "na",
    "n/a",
    "none",
    "null",
    "nil",
    "unknown",
    "unspecified",
    "-",
    "--",
    "tbd",
    "test",
}


class AgingValidationError(ValueError):
    """Raised when an uploaded aging file fails header or field-level validation."""

    def __init__(self, message: str, errors: Optional[List[str]] = None) -> None:
        super().__init__(message)
        self.errors: List[str] = errors or [message]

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


def _strict_int(val: Any) -> Optional[int]:
    s = str(val or "").strip().replace(",", "")
    if not s or not re.fullmatch(r"-?\d+(?:\.0+)?", s):
        return None
    return int(float(s))


def _strict_float(val: Any) -> Optional[float]:
    s = str(val or "").strip().replace("$", "").replace(",", "").strip()
    if not s or not re.fullmatch(r"-?\d+(?:\.\d+)?", s):
        return None
    return float(s)


def _validate_aging_bucket(bucket_raw: str, aging_days: Optional[int]) -> Tuple[Optional[str], Optional[str]]:
    """
    Validate and normalize PM Aging Bucket labels including 181-365, 365+, 181+, 90+, etc.
    Returns (canonical_bucket, error_message_if_invalid).
    """
    cleaned = re.sub(r"\s*days?\b", "", (bucket_raw or "").strip(), flags=re.IGNORECASE).strip()
    cleaned_nospace = re.sub(r"\s+", "", cleaned)
    if not cleaned_nospace:
        return None, "Value is required."

    # Check open-ended N+ (e.g. 180+, 181+, 365+, 366+, 90+)
    m_plus = re.fullmatch(r"(\d+)\+", cleaned_nospace)
    if m_plus:
        low = int(m_plus.group(1))
        if aging_days is not None and aging_days < low and not (low == 180 and aging_days >= 180):
            return None, f"'{bucket_raw}' does not match Aging Days {aging_days} (expected '{bucket_from_days(aging_days)}')."
        return (bucket_from_days(aging_days) if aging_days is not None else ("365+" if low >= 365 else "181-365")), None

    # Check range A-B (e.g. 0-30, 31-60, 61-90, 91-120, 121-180, 181-365, 181-360, 91-180)
    m_range = re.fullmatch(r"(\d+)-(\d+)", cleaned_nospace)
    if m_range:
        low, high = int(m_range.group(1)), int(m_range.group(2))
        if low > high:
            return None, f"Invalid bucket range '{bucket_raw}'."
        if aging_days is not None and not (low <= aging_days <= high):
            return None, f"'{bucket_raw}' does not match Aging Days {aging_days} (expected '{bucket_from_days(aging_days)}')."
        return (bucket_from_days(aging_days) if aging_days is not None else bucket_from_days(high)), None

    return None, (
        f"Invalid value '{bucket_raw}'. Use standard buckets (0-30, 31-60, 61-90, 91-120, 121-180, 181-365, 365+)."
    )


def _validate_and_prepare_rows(
    conn: sqlite3.Connection,
    raw_rows: List[Dict[str, str]],
    default_client_id: Optional[int],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Strictly validate headers and all 12 template fields across every row."""
    errors: List[str] = []
    phi_stripped_set: set[str] = set()
    today = date.today()

    # Validate headers from first row keys
    raw_headers = [h for h in raw_rows[0].keys() if h is not None and str(h).strip()]
    mapped_fields: set[str] = set()
    unsupported_headers: List[str] = []
    for h in raw_headers:
        nk = _norm_header(h)
        if nk in PHI_EXCLUDED_HEADERS:
            phi_stripped_set.add(h.strip())
            continue
        mapped = HEADER_ALIASES.get(nk)
        if not mapped:
            unsupported_headers.append(h.strip())
        else:
            mapped_fields.add(mapped)

    if unsupported_headers:
        errors.append(
            f"Header validation error — unsupported/unrelated column(s): {', '.join(unsupported_headers)}. "
            f"Allowed 13-column template: {', '.join(TEMPLATE_HEADER_LABELS)}."
        )

    missing_fields = [f for f in REQUIRED_TEMPLATE_FIELDS if f not in mapped_fields]
    if default_client_id is None and "client_code" not in mapped_fields and "client" not in mapped_fields:
        missing_fields.insert(1, "client_code")
    if missing_fields:
        label_map = {
            "claim_id": "Visit/Claim #",
            "client_code": "Client Code",
            "mrn_chart": "MRN / Chart #",
            "payer": "Payer",
            "location": "Location",
            "dos": "DOS",
            "claim_balance": "Claim Balance",
            "aging_days": "Aging Days",
            "aging_bucket": "Aging Bucket",
            "action_code": "Action Code",
            "status_code": "Status Code",
            "tfl_limit": "TFL Limit",
        }
        missing_labels = [label_map.get(f, f) for f in missing_fields]
        errors.append(
            f"Missing required column(s): {', '.join(missing_labels)}. "
            f"Required template: {', '.join(TEMPLATE_HEADER_LABELS)}."
        )

    if errors:
        raise AgingValidationError(errors[0], errors)

    clients_by_name: Dict[str, Tuple[int, str]] = {}
    clients_by_code: Dict[str, Tuple[int, str]] = {}
    clients_by_id: Dict[int, str] = {}
    for row in conn.execute("SELECT id, client_code, client_name FROM clients ORDER BY id").fetchall():
        clients_by_id[int(row["id"])] = row["client_code"]
        clients_by_name[row["client_name"].strip().lower()] = (int(row["id"]), row["client_code"])
        clients_by_code[row["client_code"].strip().lower()] = (int(row["id"]), row["client_code"])

    bucket_lookup = {b.strip().lower(): b for b in AGING_BUCKETS}

    grouped_lines: Dict[str, List[Dict[str, Any]]] = {}

    for idx, raw in enumerate(raw_rows, start=2):
        norm: Dict[str, str] = {}
        for k, v in raw.items():
            nk = _norm_header(k)
            if nk in PHI_EXCLUDED_HEADERS:
                phi_stripped_set.add(k.strip())
                continue
            mapped = HEADER_ALIASES.get(nk)
            if mapped:
                norm[mapped] = (v or "").strip() if isinstance(v, str) else str(v or "").strip()

        row_errs: List[str] = []

        # 1. Visit/Claim # (multiple CPT lines allowed per Visit/Claim #; consolidated below)
        claim_id = norm.get("claim_id", "")
        if not claim_id:
            row_errs.append(f"Row {idx} [Visit/Claim #]: Value is required.")
        elif len(claim_id) > 64 or not re.fullmatch(r"[A-Za-z0-9._/\-#]+", claim_id):
            row_errs.append(
                f"Row {idx} [Visit/Claim #]: Invalid format '{claim_id}'. Use letters, digits, '-', '_', '/', '.' without spaces."
            )

        # 2. Client Code
        c_code = norm.get("client_code", "")
        c_name = norm.get("client", "")
        cid: Optional[int] = None
        if c_code:
            hit = clients_by_code.get(c_code.lower()) or clients_by_name.get(c_code.lower())
            if not hit:
                row_errs.append(f"Row {idx} [Client Code]: '{c_code}' does not match any client in Client Master.")
            else:
                cid = hit[0]
                if default_client_id is not None and cid != default_client_id:
                    row_errs.append(
                        f"Row {idx} [Client Code]: '{c_code}' does not match selected upload client ({clients_by_id.get(default_client_id, default_client_id)})."
                    )
        elif c_name:
            hit = clients_by_name.get(c_name.lower()) or clients_by_code.get(c_name.lower())
            if not hit:
                row_errs.append(f"Row {idx} [Client]: '{c_name}' does not match any client in Client Master.")
            else:
                cid = hit[0]
                if default_client_id is not None and cid != default_client_id:
                    row_errs.append(
                        f"Row {idx} [Client]: '{c_name}' does not match selected upload client ({clients_by_id.get(default_client_id, default_client_id)})."
                    )
        elif default_client_id is not None and default_client_id in clients_by_id:
            cid = default_client_id
        else:
            row_errs.append(f"Row {idx} [Client Code]: Value is required when no target client is selected.")

        # 3. MRN / Chart #
        mrn_chart = norm.get("mrn_chart", "")
        if not mrn_chart:
            row_errs.append(f"Row {idx} [MRN / Chart #]: Value is required.")
        elif len(mrn_chart) > 64 or not re.fullmatch(r"[A-Za-z0-9._/\-#]+", mrn_chart):
            row_errs.append(
                f"Row {idx} [MRN / Chart #]: Invalid format '{mrn_chart}'. Use letters, digits, '-', '_', '/', '.' without spaces."
            )

        # 4. Payer
        payer = norm.get("payer", "")
        if not payer:
            row_errs.append(f"Row {idx} [Payer]: Value is required.")
        elif (
            len(payer) < 2
            or len(payer) > 80
            or payer.lower() in PLACEHOLDER_TEXT_VALUES
            or not re.search(r"[A-Za-z]{2,}", payer)
            or not re.fullmatch(r"[A-Za-z0-9 &.,'/\-()]+", payer)
        ):
            row_errs.append(f"Row {idx} [Payer]: Invalid payer name '{payer}'. Enter a valid insurance payer name.")

        # 5. Location
        location = norm.get("location", "")
        if not location:
            row_errs.append(f"Row {idx} [Location]: Value is required.")
        elif (
            len(location) < 2
            or len(location) > 80
            or location.lower() in PLACEHOLDER_TEXT_VALUES
            or not re.search(r"[A-Za-z]{2,}", location)
            or not re.fullmatch(r"[A-Za-z0-9 &.,'/\-()#]+", location)
        ):
            row_errs.append(f"Row {idx} [Location]: Invalid location '{location}'. Enter a valid clinic/facility name.")

        # 6. DOS
        dos_raw = norm.get("dos", "")
        dos_parsed = parse_dos_date(dos_raw)
        if not dos_raw:
            row_errs.append(f"Row {idx} [DOS]: Value is required.")
        elif not dos_parsed:
            row_errs.append(f"Row {idx} [DOS]: Invalid date '{dos_raw}'. Use MM/DD/YYYY or YYYY-MM-DD.")
        elif dos_parsed > (today + timedelta(days=1)):
            row_errs.append(f"Row {idx} [DOS]: Date of service '{dos_raw}' cannot be in the future.")

        # 7. Claim Balance
        bal_raw = norm.get("claim_balance", "")
        claim_balance = _strict_float(bal_raw)
        if not bal_raw:
            row_errs.append(f"Row {idx} [Claim Balance]: Value is required.")
        elif claim_balance is None or claim_balance < 0:
            row_errs.append(f"Row {idx} [Claim Balance]: Invalid amount '{bal_raw}'. Enter a non-negative number.")

        # 8. Aging Days
        days_raw = norm.get("aging_days", "")
        aging_days = _strict_int(days_raw)
        if not days_raw:
            row_errs.append(f"Row {idx} [Aging Days]: Value is required.")
        elif aging_days is None or aging_days < 0 or aging_days > 3650:
            row_errs.append(f"Row {idx} [Aging Days]: Invalid integer '{days_raw}'. Enter a whole number between 0 and 3650.")

        # 9. Aging Bucket (accepts standard & PM buckets like 181-365, 365+ and normalizes to canonical)
        bucket_raw = norm.get("aging_bucket", "")
        aging_bucket, b_err = _validate_aging_bucket(bucket_raw, aging_days)
        if b_err:
            row_errs.append(f"Row {idx} [Aging Bucket]: {b_err}")

        # 10. Action Code (client-specific; accepted verbatim as inputted)
        action_code = norm.get("action_code", "").strip()

        # 11. Status Code (client-specific; accepted verbatim up to long notes, only "Yet to address" triggers unworked logic)
        stat_raw = norm.get("status_code", "").strip()
        if not stat_raw:
            row_errs.append(f"Row {idx} [Status Code]: Value is required.")
            status_code = ""
        else:
            status_code = "Yet to address" if is_yet_to_address(stat_raw) else stat_raw

        # 12. TFL Limit
        tfl_raw = norm.get("tfl_limit", "")
        tfl_limit = _strict_int(tfl_raw)
        if not tfl_raw:
            row_errs.append(f"Row {idx} [TFL Limit]: Value is required.")
        elif tfl_limit is None or tfl_limit < 1 or tfl_limit > 730:
            row_errs.append(f"Row {idx} [TFL Limit]: Invalid days '{tfl_raw}'. Enter a whole number between 1 and 730.")

        # 13. CPT (optional/standard CPT/HCPCS code per line)
        cpt_code = norm.get("cpt_code", "").strip()

        if row_errs:
            errors.extend(row_errs)
            continue

        dos_iso = dos_parsed.isoformat()  # type: ignore[union-attr]
        grouped_lines.setdefault(claim_id.lower(), []).append(
            {
                "claim_id": claim_id,
                "client_id": cid,
                "mrn_chart": mrn_chart,
                "payer": payer,
                "location": location,
                "dos": dos_iso,
                "cpt_code": cpt_code,
                "claim_balance": float(claim_balance or 0.0),
                "aging_days": int(aging_days or 0),
                "aging_bucket": aging_bucket or bucket_from_days(int(aging_days or 0)),
                "action_code": action_code,
                "status_code": status_code,
                "tfl_limit": int(tfl_limit or 180),
            }
        )

    if errors:
        summary = f"Upload rejected — {len(errors)} validation error(s) found. First issue: {errors[0]}"
        raise AgingValidationError(summary, errors[:50])

    # Consolidate multi-CPT rows into unique Visit/Claim # records (sum balances, keep unique Visit/Claim # count)
    prepared: List[Dict[str, Any]] = []
    for lines in grouped_lines.values():
        first = lines[0]
        total_bal = round(sum(l["claim_balance"] for l in lines), 2)
        max_days = max(l["aging_days"] for l in lines)
        earliest_dos = min(l["dos"] for l in lines)
        min_tfl = min(l["tfl_limit"] for l in lines)
        cpts_joined = ", ".join(dict.fromkeys(l["cpt_code"] for l in lines if l["cpt_code"]))
        actions_joined = ", ".join(dict.fromkeys(l["action_code"] for l in lines if l["action_code"]))

        raw_statuses = [l["status_code"] for l in lines if l["status_code"]]
        if raw_statuses and all(is_yet_to_address(s) for s in raw_statuses):
            merged_status = "Yet to address"
        else:
            worked_statuses = list(dict.fromkeys(s for s in raw_statuses if not is_yet_to_address(s)))
            merged_status = " | ".join(worked_statuses) if worked_statuses else "Yet to address"

        merged_bucket = bucket_from_days(max_days)
        tfl_info = classify_tfl(earliest_dos, min_tfl, merged_status, fallback_aging_days=max_days, ref_today=today)
        inv_status = "No Touch" if is_yet_to_address(merged_status) else "In Progress"
        priority = (
            "Critical"
            if max_days > 120 or total_bal >= 10000
            else ("High" if max_days > 90 else "Medium")
        )
        prepared.append(
            {
                "claim_id": first["claim_id"],
                "client_id": first["client_id"],
                "mrn_chart": first["mrn_chart"],
                "payer": first["payer"],
                "location": first["location"],
                "dos": earliest_dos,
                "cpt_code": cpts_joined,
                "claim_balance": total_bal,
                "aging_days": max_days,
                "aging_bucket": merged_bucket,
                "action_code": actions_joined,
                "status_code": merged_status,
                "inv_status": inv_status,
                "priority": priority,
                "tfl_limit": min_tfl,
                "nearing_tfl": tfl_info["nearing_tfl"],
                "exceeding_tfl": tfl_info["exceeding_tfl"],
                "tfl_days_remaining": tfl_info["tfl_days_remaining"],
                "tfl_status": tfl_info["tfl_status"],
            }
        )

    return prepared, sorted(phi_stripped_set)


def import_aging_file(
    conn: sqlite3.Connection,
    file_bytes: bytes,
    file_name: str,
    uploaded_by: str,
    actor_role: str,
    default_client_id: Optional[int] = None,
    notes: str = "",
    progress_cb: Optional[Callable[[int, str, int, int], None]] = None,
) -> Dict[str, Any]:
    """Validate and parse CSV/TSV/XLSX aging report, then atomically batch-upsert claims into database."""
    def report(pct: int, stage: str, processed: int = 0, total: int = 0) -> None:
        if progress_cb:
            progress_cb(pct, stage, processed, total)

    report(28, f"Parsing {file_name}...", 0, 0)
    lower = (file_name or "").lower()
    if lower.endswith(".xlsx"):
        raw_rows = parse_xlsx_bytes(file_bytes)
    else:
        raw_rows = parse_delimited_bytes(file_bytes, file_name)

    if not raw_rows:
        raise AgingValidationError("Uploaded file contains no data rows. Verify headers and rows.")

    report(42, f"Validating {len(raw_rows)} row(s) & rolling up CPT lines...", 0, len(raw_rows))
    prepared_rows, phi_stripped = _validate_and_prepare_rows(conn, raw_rows, default_client_id)

    total_unique = len(prepared_rows)
    report(58, f"Preparing {total_unique} unique Visit/Claim # records...", 0, total_unique)

    import secrets
    batch_code = f"BATCH-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2).upper()}"
    cur = conn.execute(
        """
        INSERT INTO aging_uploads (
            batch_code, file_name, client_id, uploaded_by, total_rows, status, notes
        ) VALUES (?, ?, ?, ?, ?, 'Processing', ?)
        RETURNING id
        """,
        (batch_code, file_name, default_client_id, uploaded_by, total_unique, notes),
    )
    batch_id = cur.fetchone()[0]

    # Single-roundtrip chunked lookup of existing claim_ids so inserted vs updated counts remain exact
    all_cids = [item["claim_id"] for item in prepared_rows]
    existing_ids: set[str] = set()
    for i in range(0, len(all_cids), 500):
        chunk_ids = all_cids[i : i + 500]
        ph = ",".join("?" for _ in chunk_ids)
        for er in conn.execute(f"SELECT claim_id FROM claims WHERE claim_id IN ({ph})", chunk_ids).fetchall():
            existing_ids.add(er[0])

    updated = sum(1 for item in prepared_rows if item["claim_id"] in existing_ids)
    inserted = total_unique - updated
    total_ar = sum(float(item["claim_balance"]) for item in prepared_rows)
    ar_90_plus = sum(float(item["claim_balance"]) for item in prepared_rows if int(item["aging_days"]) > 90)

    # Chunked multi-row bulk upserts (dramatically faster over remote Neon Postgres network)
    claim_cols_ph = "(?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    snap_cols_ph = "(?, ?, ?, ?, ?, ?, ?, ?, ?)"
    chunk_size = 200

    for start in range(0, total_unique, chunk_size):
        chunk = prepared_rows[start : start + chunk_size]

        claim_placeholders = ",".join(claim_cols_ph for _ in chunk)
        claim_params: List[Any] = []
        snap_placeholders = ",".join(snap_cols_ph for _ in chunk)
        snap_params: List[Any] = []

        for item in chunk:
            bal = item["claim_balance"]
            claim_params.extend(
                [
                    item["claim_id"], item["client_id"], item["mrn_chart"], item["payer"],
                    item["location"], item["dos"], item["cpt_code"], bal, bal,
                    item["aging_days"], item["aging_bucket"], item["priority"], item["inv_status"],
                    item["action_code"], item["status_code"], item["nearing_tfl"], item["exceeding_tfl"],
                    item["tfl_limit"], item["tfl_days_remaining"], item["tfl_status"], batch_id,
                ]
            )
            snap_params.extend(
                [
                    batch_id, item["client_id"], item["claim_id"], item["mrn_chart"],
                    item["payer"], item["aging_days"], item["aging_bucket"], bal, item["inv_status"],
                ]
            )

        conn.execute(
            f"""
            INSERT INTO claims (
                claim_id, client_id, mrn_chart, payer, provider, location, dos, cpt_code, billed_amount, claim_balance,
                aging_days, aging_bucket, worked_by, last_touch_date, priority, inventory_status,
                action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days_remaining, tfl_status, upload_batch_id
            ) VALUES {claim_placeholders}
            ON CONFLICT (claim_id) DO UPDATE SET
                client_id=excluded.client_id,
                mrn_chart=excluded.mrn_chart,
                payer=excluded.payer,
                provider='',
                location=excluded.location,
                dos=excluded.dos,
                cpt_code=excluded.cpt_code,
                billed_amount=excluded.billed_amount,
                claim_balance=excluded.claim_balance,
                aging_days=excluded.aging_days,
                aging_bucket=excluded.aging_bucket,
                worked_by='',
                last_touch_date='',
                priority=excluded.priority,
                inventory_status=excluded.inventory_status,
                action_code=excluded.action_code,
                status_code=excluded.status_code,
                nearing_tfl=excluded.nearing_tfl,
                exceeding_tfl=excluded.exceeding_tfl,
                tfl_limit=excluded.tfl_limit,
                tfl_days_remaining=excluded.tfl_days_remaining,
                tfl_status=excluded.tfl_status,
                upload_batch_id=excluded.upload_batch_id,
                updated_at=CURRENT_TIMESTAMP
            """,
            claim_params,
        )

        conn.execute(
            f"""
            INSERT INTO upload_claim_snapshots (
                upload_batch_id, client_id, claim_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inventory_status
            ) VALUES {snap_placeholders}
            ON CONFLICT (upload_batch_id, claim_id) DO UPDATE SET
                mrn_chart=excluded.mrn_chart,
                payer=excluded.payer,
                aging_days=excluded.aging_days,
                aging_bucket=excluded.aging_bucket,
                claim_balance=excluded.claim_balance,
                inventory_status=excluded.inventory_status
            """,
            snap_params,
        )

        done_cnt = min(total_unique, start + len(chunk))
        pct = 60 + int(round((done_cnt / max(total_unique, 1)) * 32))
        report(pct, f"Saving claims batch ({done_cnt} / {total_unique} unique Visit/Claim #s)...", done_cnt, total_unique)

    report(95, "Finalizing weekly comparison & dashboard trends...", total_unique, total_unique)
    conn.execute(
        """
        UPDATE aging_uploads
        SET inserted_rows=?, updated_rows=?, rejected_rows=0, total_ar_amount=?, ar_90_plus_amount=?, status='Completed'
        WHERE id=?
        """,
        (inserted, updated, round(total_ar, 2), round(ar_90_plus, 2), batch_id),
    )

    log_audit(
        conn,
        uploaded_by,
        actor_role,
        "Aging Upload",
        "IMPORT_COMPLETED",
        batch_code,
        f"File={file_name}; Inserted={inserted}; Updated={updated}; Rejected=0; 90+ AR=${ar_90_plus:,.2f}",
    )
    sync_current_month_trend(conn)

    comparison = None
    if default_client_id:
        comparison = compare_upload_batches(conn, default_client_id, current_batch_id=batch_id)
    else:
        snap_cids = conn.execute(
            "SELECT DISTINCT client_id FROM upload_claim_snapshots WHERE upload_batch_id = ?", (batch_id,)
        ).fetchall()
        if len(snap_cids) == 1:
            comparison = compare_upload_batches(conn, snap_cids[0][0], current_batch_id=batch_id)

    report(100, "Upload complete!", total_unique, total_unique)

    return {
        "batch_id": batch_id,
        "batch_code": batch_code,
        "file_name": file_name,
        "total_rows": len(prepared_rows),
        "cpt_lines": len(raw_rows),
        "unique_claims": len(prepared_rows),
        "inserted_rows": inserted,
        "updated_rows": updated,
        "rejected_rows": 0,
        "total_ar_amount": round(total_ar, 2),
        "ar_90_plus_amount": round(ar_90_plus, 2),
        "phi_columns_stripped": phi_stripped,
        "comparison": comparison,
        "errors": [],
    }


def delete_upload_batch(
    conn: sqlite3.Connection,
    batch_id: int,
    actor_name: str,
    actor_role: str,
    progress_cb: Optional[Callable[[int, str, int, int], None]] = None,
) -> Dict[str, Any]:
    """Delete a mistakenly uploaded aging batch using chunked SQL and remove/revert its claims safely."""
    def report(pct: int, stage: str, processed: int = 0, total: int = 0) -> None:
        if progress_cb:
            progress_cb(pct, stage, processed, total)

    batch = conn.execute("SELECT * FROM aging_uploads WHERE id = ?", (batch_id,)).fetchone()
    if not batch:
        raise ValueError("Upload batch not found.")

    report(12, f"Inspecting claims in {batch['file_name']}...", 0, 0)
    affected_claims = conn.execute(
        "SELECT id, claim_id FROM claims WHERE upload_batch_id = ?", (batch_id,)
    ).fetchall()
    total_affected = len(affected_claims)
    report(22, f"Checking prior snapshots for {total_affected} claim(s)...", 0, total_affected)

    latest_prev: Dict[str, Dict[str, Any]] = {}
    all_cids = [r["claim_id"] for r in affected_claims]
    for start in range(0, len(all_cids), 500):
        chunk_cids = all_cids[start : start + 500]
        ph = ",".join("?" for _ in chunk_cids)
        snaps = conn.execute(
            f"SELECT * FROM upload_claim_snapshots WHERE claim_id IN ({ph}) AND upload_batch_id != ? ORDER BY upload_batch_id DESC",
            [*chunk_cids, batch_id],
        ).fetchall()
        for s in snaps:
            if s["claim_id"] not in latest_prev:
                latest_prev[s["claim_id"]] = dict(s)

    to_delete_ids = [r["id"] for r in affected_claims if r["claim_id"] not in latest_prev]
    to_restore = [(latest_prev[r["claim_id"]], r["id"]) for r in affected_claims if r["claim_id"] in latest_prev]

    removed_claims = len(to_delete_ids)
    restored_claims = len(to_restore)
    processed = 0

    for start in range(0, len(to_delete_ids), 250):
        del_chunk = to_delete_ids[start : start + 250]
        ph = ",".join("?" for _ in del_chunk)
        conn.execute(f"DELETE FROM claims WHERE id IN ({ph})", del_chunk)
        processed += len(del_chunk)
        pct = 25 + int(round((processed / max(total_affected, 1)) * 60))
        report(pct, f"Removing mistaken claims ({processed} / {total_affected})...", processed, total_affected)

    for start in range(0, len(to_restore), 200):
        res_chunk = to_restore[start : start + 200]
        conn.executemany(
            """
            UPDATE claims
            SET client_id=?, mrn_chart=?, payer=?, aging_days=?, aging_bucket=?,
                claim_balance=?, inventory_status=?, upload_batch_id=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            [
                (
                    s["client_id"],
                    s["mrn_chart"],
                    s["payer"],
                    s["aging_days"],
                    s["aging_bucket"],
                    s["claim_balance"],
                    s["inventory_status"],
                    s["upload_batch_id"],
                    row_id,
                )
                for s, row_id in res_chunk
            ],
        )
        processed += len(res_chunk)
        pct = 25 + int(round((processed / max(total_affected, 1)) * 60))
        report(pct, f"Reverting prior claims ({processed} / {total_affected})...", processed, total_affected)

    report(90, "Cleaning up batch snapshots & refreshing KPIs...", total_affected, total_affected)
    conn.execute("DELETE FROM upload_claim_snapshots WHERE upload_batch_id = ?", (batch_id,))
    conn.execute("DELETE FROM aging_uploads WHERE id = ?", (batch_id,))
    sync_current_month_trend(conn)
    log_audit(
        conn,
        actor_name,
        actor_role,
        "Aging Upload",
        "UPLOAD_DELETED",
        batch["batch_code"],
        f"Deleted file={batch['file_name']}; RemovedClaims={removed_claims}; RestoredClaims={restored_claims}",
    )
    report(100, "Batch deletion complete!", total_affected, total_affected)
    return {
        "deleted_batch_id": batch_id,
        "batch_code": batch["batch_code"],
        "file_name": batch["file_name"],
        "removed_claims": removed_claims,
        "restored_claims": restored_claims,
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
