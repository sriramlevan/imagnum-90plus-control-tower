"""Automated test suite for iMagnum 90+ AR Control Tower."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
import zipfile
import io
from pathlib import Path

from backend.api import handle_api_request
from backend.db import get_conn, init_schema, seed_database
from backend.exporter import build_xlsx_bytes


class ControlTowerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_ct.db"
        with get_conn(self.db_path) as conn:
            init_schema(conn)
            seed_database(conn)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _call(self, method: str, path: str, body: dict | None = None, role: str = "Administrator") -> tuple[int, str, bytes]:
        payload = json.dumps(body).encode("utf-8") if body is not None else b""
        st, ct, bd, _ = handle_api_request(
            method,
            path,
            {"X-Role": role, "X-Actor": f"Test {role}"},
            payload,
            db_path=self.db_path,
        )
        return st, ct, bd

    def test_seed_100_plus_clients_and_dashboard_kpis(self) -> None:
        st, _, bd = self._call("GET", "/api/health")
        self.assertEqual(st, 200)
        health = json.loads(bd)
        self.assertGreaterEqual(health["clients_count"], 105)
        self.assertGreater(health["claims_count"], 900)

        st, _, bd = self._call("GET", "/api/dashboard")
        self.assertEqual(st, 200)
        dash = json.loads(bd)
        kpis = dash["kpis"]
        for key in (
            "total_ar", "total_90_ar", "pct_90_plus", "recovery_pct",
            "high_dollar_count", "no_touch_count", "nearing_tfl_count",
            "exceeding_tfl_count", "open_findings", "open_actions",
        ):
            self.assertIn(key, kpis)
        self.assertGreater(kpis["total_ar"], kpis["total_90_ar"])
        self.assertGreater(len(dash["ai"]["insights"]), 0)
        self.assertGreater(len(dash["ai"]["top_claim_recommendations"]), 0)

    def test_filters_and_queues(self) -> None:
        st, _, bd = self._call("GET", "/api/dashboard?payer=UnitedHealthcare&aging_bucket=90+")
        self.assertEqual(st, 200)
        dash = json.loads(bd)
        self.assertAlmostEqual(dash["kpis"]["total_ar"], dash["kpis"]["total_90_ar"], places=2)

        for queue in ("high_dollar", "no_touch", "tfl_all"):
            st, _, bd = self._call("GET", f"/api/claims?queue={queue}")
            self.assertEqual(st, 200)
            res = json.loads(bd)
            self.assertGreater(res["total"], 0)
            self.assertIn("ai_score", res["claims"][0])

    def test_aging_upload_csv_and_xlsx(self) -> None:
        from datetime import date, timedelta
        d_old = (date.today() - timedelta(days=190)).strftime("%Y-%m-%d")
        d_115 = (date.today() - timedelta(days=115)).strftime("%Y-%m-%d")
        csv_text = (
            "Visit/Claim #,Client Code,MRN / Chart #,Patient Name,DOB,SSN,Payer,Location,DOS,Claim Balance,"
            "Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"CLM-TEST-701,CLT-001,MRN-701,John Doe,1980-01-01,123-45-6789,Aetna,Main Campus,{d_old},12000,190,180+,ESC_PAYER,CO-197 Pre-Auth,180\n"
        )
        # Attempting upload without selecting a client is rejected cleanly
        st_nc, _, bd_nc = self._call(
            "POST",
            "/api/aging-uploads",
            {"file_name": "no_client.csv", "csv_text": csv_text},
        )
        self.assertEqual(st_nc, 400)
        self.assertIn("Client selection is required", json.loads(bd_nc)["error"])

        st, _, bd = self._call(
            "POST",
            "/api/aging-uploads",
            {"file_name": "test_aging.csv", "client_id": 1, "csv_text": csv_text},
        )
        self.assertEqual(st, 201)
        res = json.loads(bd)
        self.assertEqual(res["inserted_rows"], 1)
        self.assertEqual(res["ar_90_plus_amount"], 12000.0)
        self.assertEqual(sorted(res["phi_columns_stripped"]), ["DOB", "Patient Name", "SSN"])

        with get_conn(self.db_path) as conn:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(claims)").fetchall()]
            self.assertIn("dos", cols)
            self.assertNotIn("patient_name", cols)
            row = conn.execute("SELECT dos FROM claims WHERE claim_id='CLM-TEST-701'").fetchone()
            self.assertEqual(row["dos"], d_old)

        # Also test XLSX upload roundtrip
        xlsx_bytes = build_xlsx_bytes(
            [
                {
                    "name": "Aging",
                    "headers": [
                        "Visit/Claim #", "Client Code", "MRN / Chart #", "Payer", "Location", "DOS",
                        "Claim Balance", "Aging Days", "Aging Bucket", "Action Code", "Status Code", "TFL Limit",
                    ],
                    "rows": [
                        ["CLM-TEST-702", "CLT-002", "MRN-702", "Cigna", "West Clinic", d_115, 8500, 115, "91-120", "APPEAL_L1", "CO-50 Med Necessity", 180],
                    ],
                }
            ]
        )
        st, _, bd = self._call(
            "POST",
            "/api/aging-uploads",
            {"file_name": "test_aging.xlsx", "client_id": 2, "content_base64": base64.b64encode(xlsx_bytes).decode("ascii")},
        )
        self.assertEqual(st, 201)
        self.assertEqual(json.loads(bd)["inserted_rows"], 1)

    def test_rbac_enforcement(self) -> None:
        # AR Analyst cannot access Leadership Dashboard or create clients
        st, _, _ = self._call("GET", "/api/leadership", role="AR Analyst")
        self.assertEqual(st, 403)
        st, _, _ = self._call("POST", "/api/clients", {"client_code": "CLT-999", "client_name": "Blocked"}, role="AR Analyst")
        self.assertEqual(st, 403)

        # Leadership can view leadership & audit, cannot upload aging
        st, _, bd = self._call("GET", "/api/leadership", role="Leadership")
        self.assertEqual(st, 200)
        lead_res = json.loads(bd)
        self.assertGreaterEqual(lead_res["summary"]["total_clients"], 105)
        self.assertIn("supervisors", lead_res["ops_scorecard"][0])
        self.assertTrue(lead_res["ops_scorecard"][0]["supervisors"])
        st, _, _ = self._call("POST", "/api/aging-uploads", {"file_name": "x.csv", "csv_text": "Claim ID\n1"}, role="Leadership")
        self.assertEqual(st, 403)

    def test_crud_ai_copilot_and_exports(self) -> None:
        # AI query & escalation draft
        st, _, bd = self._call("POST", "/api/ai/query", {"question": "Which clients are above 5%?"})
        self.assertEqual(st, 200)
        self.assertIn("5.0%", json.loads(bd)["answer"])

        st, _, bd = self._call("POST", "/api/ai/draft-escalation", {"client_name": "Apex", "payer": "Aetna", "balance": 20000})
        self.assertEqual(st, 200)
        draft = json.loads(bd)
        self.assertIn("Aetna", draft["subject"])

        # Create finding, RCA, action, recovery, escalation
        st, _, _ = self._call("POST", "/api/findings", {"client_id": 1, "title": "Test Finding", "ar_impact": 10000})
        self.assertEqual(st, 201)
        st, _, _ = self._call("POST", "/api/rcas", {"client_id": 1, "payer": "Aetna", "root_cause_category": "Auth Gap"})
        self.assertEqual(st, 201)
        st, _, _ = self._call("POST", "/api/actions", {"client_id": 1, "title": "Test Action", "expected_recovery": 9000})
        self.assertEqual(st, 201)
        st, _, _ = self._call("POST", "/api/recoveries", {"client_id": 1, "payer": "Aetna", "recovered_amount": 8500})
        self.assertEqual(st, 201)
        st, _, _ = self._call("POST", "/api/escalations", {"client_id": 1, "subject": "Test Esc", "email_body": "Body"})
        self.assertEqual(st, 201)

        # Verify Excel XLSX export is valid zip/OOXML
        st, ct, bd = self._call("GET", "/api/export/xlsx")
        self.assertEqual(st, 200)
        self.assertIn("spreadsheetml", ct)
        with zipfile.ZipFile(io.BytesIO(bd)) as zf:
            self.assertIn("xl/workbook.xml", zf.namelist())
            self.assertIn("xl/worksheets/sheet1.xml", zf.namelist())

        # Verify CSV & PDF report
        st, ct, bd = self._call("GET", "/api/export/csv")
        self.assertEqual(st, 200)
        csv_out = bd.decode("utf-8-sig")
        self.assertIn("Visit/Claim #", csv_out)
        self.assertIn("MRN / Chart #", csv_out)
        self.assertNotIn("Provider", csv_out.splitlines()[0])

        st, ct, bd = self._call("GET", "/api/export/pdf-report")
        self.assertEqual(st, 200)
        self.assertIn("iMagnum 90+ AR Control Tower", bd.decode("utf-8"))

        # Audit logs recorded mutations
        st, _, bd = self._call("GET", "/api/audit-logs")
        self.assertEqual(st, 200)
        actions = [l["action"] for l in json.loads(bd)["logs"]]
        self.assertIn("FINDING_CREATED", actions)
        self.assertIn("ESCALATION_SENT", actions)

    def test_wsgi_entrypoint(self) -> None:
        import wsgi
        os.environ["CONTROL_TOWER_DB"] = str(self.db_path)
        wsgi._BOOTSTRAPPED = False
        captured = {}

        def start_resp(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        html_chunks = list(wsgi.application({"REQUEST_METHOD": "GET", "PATH_INFO": "/", "QUERY_STRING": ""}, start_resp))
        self.assertEqual(captured["status"], "200 OK")
        self.assertIn(b"iMagnum 90+ AR Control Tower", b"".join(html_chunks))

        api_chunks = list(wsgi.application({"REQUEST_METHOD": "GET", "PATH_INFO": "/api/health", "QUERY_STRING": ""}, start_resp))
        self.assertEqual(captured["status"], "200 OK")
        health = json.loads(b"".join(api_chunks))
        self.assertEqual(health["status"], "ok")
        os.environ.pop("CONTROL_TOWER_DB", None)

    def test_auth_login_user_management_and_client_edit(self) -> None:
        # Invalid login rejected
        st, _, _ = self._call("POST", "/api/auth/login", {"username": "admin.sriram", "password": "wrong"})
        self.assertEqual(st, 401)

        # Valid admin login returns Bearer token
        st, _, bd = self._call("POST", "/api/auth/login", {"username": "admin.sriram", "password": "Admin@123"})
        self.assertEqual(st, 200)
        login_res = json.loads(bd)
        token = login_res["token"]
        self.assertEqual(login_res["user"]["role"], "Administrator")

        # Create a new AR Analyst user using Bearer token
        st, _, _, _ = handle_api_request(
            "POST",
            "/api/users",
            {"Authorization": f"Bearer {token}"},
            json.dumps({
                "username": "ar.alex",
                "full_name": "Alex Morgan",
                "email": "alex.morgan@imagnumhealth.com",
                "role": "AR Analyst",
                "password": "Password123",
            }).encode("utf-8"),
            db_path=self.db_path,
        )
        self.assertEqual(st, 201)

        # Login as the newly created user
        st, _, bd = self._call("POST", "/api/auth/login", {"username": "ar.alex", "password": "Password123"})
        self.assertEqual(st, 200)
        alex_token = json.loads(bd)["token"]

        # New AR Analyst cannot create users (403)
        st, _, _, _ = handle_api_request(
            "POST",
            "/api/users",
            {"Authorization": f"Bearer {alex_token}"},
            json.dumps({"username": "x", "full_name": "X", "email": "x@x.com", "password": "Password123"}).encode("utf-8"),
            db_path=self.db_path,
        )
        self.assertEqual(st, 403)

        # Client create + edit
        st, _, bd = self._call("POST", "/api/clients", {"client_code": "CLT-200", "client_name": "Test Health"})
        self.assertEqual(st, 201)
        cid = json.loads(bd)["id"]
        st, _, _ = self._call("PATCH", f"/api/clients/{cid}", {"high_dollar_threshold": 8000})
        self.assertEqual(st, 200)

    def test_weekly_upload_comparison_and_4tab_buckets(self) -> None:
        # 1. Seeded CLT-001 comparison has closed 90+ and <90 claims
        st, _, bd = self._call("GET", "/api/aging-uploads/compare?client_id=1")
        self.assertEqual(st, 200)
        comp = json.loads(bd)
        self.assertTrue(comp["available"])
        self.assertEqual(comp["closed_90_plus"]["count"], 3)
        self.assertEqual(comp["closed_under_90"]["count"], 2)

        # 2. Create fresh client CLT-300 and upload Week 1 vs Week 2 CSVs
        st, _, bd = self._call("POST", "/api/clients", {"client_code": "CLT-300", "client_name": "Weekly Compare Clinic"})
        self.assertEqual(st, 201)
        cid = json.loads(bd)["id"]

        from datetime import date, timedelta
        td = date.today()
        d150 = (td - timedelta(days=150)).strftime("%Y-%m-%d")
        d120 = (td - timedelta(days=120)).strftime("%Y-%m-%d")
        d45 = (td - timedelta(days=45)).strftime("%Y-%m-%d")
        d100 = (td - timedelta(days=100)).strftime("%Y-%m-%d")
        d107 = (td - timedelta(days=107)).strftime("%Y-%m-%d")
        d18 = (td - timedelta(days=18)).strftime("%Y-%m-%d")

        week1_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"WC-901,CLT-300,MRN-901,Aetna,Main Clinic,{d150},10000,150,121-180,APPEAL_L1,CO-50 Med Necessity,180\n"
            f"WC-902,CLT-300,MRN-902,Cigna,Main Clinic,{d120},6000,120,91-120,AUTH_RETRO,CO-197 Pre-Auth,180\n"
            f"WC-045,CLT-300,MRN-045,UnitedHealthcare,Main Clinic,{d45},2500,45,31-60,PAYER_CALL,PEND-REVIEW,180\n"
            f"WC-099,CLT-300,MRN-099,UnitedHealthcare,Main Clinic,{d100},4000,100,91-120,REBILL,CO-16 Missing Info,180\n"
        )
        st, _, _ = self._call("POST", "/api/aging-uploads", {"file_name": "week1.csv", "client_id": cid, "csv_text": week1_csv})
        self.assertEqual(st, 201)

        # Week 2: WC-901 and WC-902 (both 90+) and WC-045 (<90) are closed/gone; WC-099 remains open
        week2_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"WC-099,CLT-300,MRN-099,UnitedHealthcare,Main Clinic,{d107},4000,107,91-120,REBILL,CO-16 Missing Info,180\n"
            f"WC-NEW,CLT-300,MRN-NEW,Aetna,Main Clinic,{d18},1200,18,0-30,PAYER_CALL,CLEAN-IN-PROCESS,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "week2.csv", "client_id": cid, "csv_text": week2_csv})
        self.assertEqual(st, 201)
        w2_res = json.loads(bd)
        self.assertTrue(w2_res["comparison"]["available"])
        self.assertEqual(w2_res["comparison"]["closed_90_plus"]["count"], 2)
        self.assertEqual(w2_res["comparison"]["closed_90_plus"]["amount"], 16000.0)
        self.assertEqual(w2_res["comparison"]["closed_under_90"]["count"], 1)
        self.assertEqual(w2_res["comparison"]["closed_under_90"]["amount"], 2500.0)

        # 3. Verify 4-tab priority workqueue bucket counts
        st, _, bd = self._call("GET", "/api/claims/bucket-counts")
        self.assertEqual(st, 200)
        buckets = json.loads(bd)["buckets"]
        for key in ("90+", "31-60", "61-90", "0-30"):
            self.assertIn(key, buckets)
            self.assertGreater(buckets[key]["count"], 0)

    def test_live_mode_clean_seed_admin_only(self) -> None:
        live_db = Path(self.tmpdir.name) / "live_ct.db"
        old_env = os.environ.get("APP_ENV")
        os.environ["APP_ENV"] = "live"
        try:
            with get_conn(live_db) as conn:
                init_schema(conn)
                seed_database(conn)

            st, _, bd, _ = handle_api_request("GET", "/api/auth/config", {}, b"", db_path=live_db)
            self.assertEqual(st, 200)
            cfg = json.loads(bd)
            self.assertEqual(cfg["env_mode"], "live")
            self.assertFalse(cfg["show_demo_logins"])

            st, _, bd, _ = handle_api_request("GET", "/api/health", {}, b"", db_path=live_db)
            self.assertEqual(st, 200)
            h = json.loads(bd)
            self.assertEqual(h["clients_count"], 0)
            self.assertEqual(h["claims_count"], 0)
            self.assertEqual(h["env_mode"], "live")

            # Unauthenticated API requests in Live mode are rejected with 401
            st, _, _, _ = handle_api_request("GET", "/api/dashboard", {}, b"", db_path=live_db)
            self.assertEqual(st, 401)
            st, _, _, _ = handle_api_request("GET", "/api/users", {"X-Role": "Administrator"}, b"", db_path=live_db)
            self.assertEqual(st, 401)

            # Authenticate as Administrator in Live mode
            st, _, lbd, _ = handle_api_request(
                "POST", "/api/auth/login", {},
                json.dumps({"username": "admin.sriram", "password": "Admin@123"}).encode(), db_path=live_db,
            )
            self.assertEqual(st, 200)
            live_hdr = {"Authorization": f"Bearer {json.loads(lbd)['token']}"}

            # Only Administrator user exists in User Management
            st, _, bd, _ = handle_api_request("GET", "/api/users", live_hdr, b"", db_path=live_db)
            self.assertEqual(st, 200)
            users = json.loads(bd)["users"]
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0]["username"], "admin.sriram")
            self.assertEqual(users[0]["role"], "Administrator")

            # Empty dashboard renders cleanly without division-by-zero
            st, _, bd, _ = handle_api_request("GET", "/api/dashboard", live_hdr, b"", db_path=live_db)
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(bd)["kpis"]["total_ar"], 0)

            # Create a client, upload aging file, resolve a 90+ claim, and verify Executive/Leadership/Queue stay in sync
            st, _, bd, _ = handle_api_request(
                "POST", "/api/clients", live_hdr,
                json.dumps({"client_code": "LIVE-01", "client_name": "Live Ortho"}).encode(), db_path=live_db,
            )
            self.assertEqual(st, 201)
            cid = json.loads(bd)["id"]

            from datetime import date, timedelta
            d_live90 = (date.today() - timedelta(days=130)).strftime("%Y-%m-%d")
            d_live20 = (date.today() - timedelta(days=20)).strftime("%Y-%m-%d")
            live_csv = (
                "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
                f"L-901,LIVE-01,MRN-L901,Aetna,Live Clinic,{d_live90},10000,130,121-180,ESC_PAYER,Yet to address,180\n"
                f"L-020,LIVE-01,MRN-L020,UnitedHealthcare,Live Clinic,{d_live20},10000,20,0-30,PAYER_CALL,CLEAN-IN-PROCESS,180\n"
            )
            st, _, _ = handle_api_request(
                "POST", "/api/aging-uploads", live_hdr,
                json.dumps({"file_name": "live_w1.csv", "client_id": cid, "csv_text": live_csv}).encode(), db_path=live_db,
            )[:3]
            self.assertEqual(st, 201)

            _, _, d1, _ = handle_api_request("GET", "/api/dashboard", live_hdr, b"", db_path=live_db)
            dash1 = json.loads(d1)
            self.assertEqual(dash1["kpis"]["total_ar"], 20000.0)
            self.assertEqual(dash1["kpis"]["total_90_ar"], 10000.0)
            self.assertEqual(dash1["kpis"]["pct_90_plus"], 50.0)
            self.assertEqual(dash1["kpis"]["no_touch_count"], 1)
            self.assertEqual(dash1["kpis"]["high_dollar_count"], 1)
            self.assertEqual(len(dash1["monthly_trends"]), 1)

            # Verify bucket-counts work for No Touch & High Dollar ("Yet to address" only)
            _, _, nt_bk, _ = handle_api_request("GET", "/api/claims/bucket-counts?queue=no_touch", live_hdr, b"", db_path=live_db)
            self.assertEqual(json.loads(nt_bk)["buckets"]["90+"]["count"], 1)
            self.assertEqual(json.loads(nt_bk)["buckets"]["0-30"]["count"], 0)
            _, _, hd_bk, _ = handle_api_request("GET", "/api/claims/bucket-counts?queue=high_dollar", live_hdr, b"", db_path=live_db)
            self.assertEqual(json.loads(hd_bk)["buckets"]["90+"]["count"], 1)
            self.assertEqual(json.loads(hd_bk)["buckets"]["0-30"]["count"], 0)

            # Mark L-901 Resolved -> Executive, Leadership, and Priority Work Queue 90+ tab all drop immediately
            st, _, _, _ = handle_api_request(
                "PATCH", "/api/claims/L-901", live_hdr,
                json.dumps({"inventory_status": "Resolved", "worked_by": "Sriram Levan"}).encode(), db_path=live_db,
            )
            self.assertEqual(st, 200)

            _, _, d2, _ = handle_api_request("GET", "/api/dashboard", live_hdr, b"", db_path=live_db)
            dash2 = json.loads(d2)
            self.assertEqual(dash2["kpis"]["total_90_ar"], 0.0)
            self.assertEqual(dash2["kpis"]["pct_90_plus"], 0.0)
            self.assertEqual(dash2["kpis"]["no_touch_count"], 0)

            _, _, ld2, _ = handle_api_request("GET", "/api/leadership", live_hdr, b"", db_path=live_db)
            lead2 = json.loads(ld2)
            self.assertEqual(lead2["clients"][0]["pct_90_plus"], 0.0)
            self.assertEqual(lead2["clients"][0]["compliance_tier"], "Compliant")

            _, _, bq2, _ = handle_api_request("GET", "/api/claims/bucket-counts", live_hdr, b"", db_path=live_db)
            buckets2 = json.loads(bq2)["buckets"]
            self.assertEqual(buckets2["90+"]["count"], 0)
            self.assertEqual(buckets2["0-30"]["count"], 1)
        finally:
            if old_env is None:
                os.environ.pop("APP_ENV", None)
            else:
                os.environ["APP_ENV"] = old_env

    def test_postgres_qmark_translator_and_compat_row(self) -> None:
        from backend.db import CompatRow, _translate_qmarks

        sql = "SELECT * FROM claims WHERE claim_id = ? AND status = 'what?' AND client_id = ?"
        self.assertEqual(
            _translate_qmarks(sql),
            "SELECT * FROM claims WHERE claim_id = %s AND status = 'what?' AND client_id = %s",
        )
        row = CompatRow(["cnt", "name"], (42, "Apex"))
        self.assertEqual(row[0], 42)
        self.assertEqual(row["cnt"], 42)
        self.assertEqual(row["name"], "Apex")

    def test_auto_tfl_limit_classification_and_followup_status(self) -> None:
        from datetime import date, timedelta

        today = date.today()
        d_exceeded = (today - timedelta(days=220)).strftime("%m/%d/%Y")
        d_nearing = (today - timedelta(days=80)).strftime("%m/%d/%Y")
        d_safe = (today - timedelta(days=30)).strftime("%m/%d/%Y")

        csv_text = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"TFL-EX-NF,CLT-001,MRN-101,Aetna,Main,{d_exceeded},12000,220,180+,ESC_PAYER,Yet to address,180\n"
            f"TFL-EX-FU,CLT-001,MRN-102,Aetna,Main,{d_exceeded},9500,220,180+,APPEAL_L1,CO-50 Med Necessity,180\n"
            f"TFL-NR-NF,CLT-001,MRN-103,Cigna,Main,{d_nearing},6200,80,61-90,PAYER_CALL,Yet to address,90\n"
            f"TFL-NR-FU,CLT-001,MRN-104,Cigna,Main,{d_nearing},5400,80,61-90,REBILL,CO-16 Missing Info,90\n"
            f"TFL-OK,CLT-001,MRN-105,UnitedHealthcare,Main,{d_safe},2000,30,0-30,PAYER_CALL,PEND-REVIEW,180\n"
        )
        st, _, _ = self._call("POST", "/api/aging-uploads", {"file_name": "tfl_auto.csv", "client_id": 1, "csv_text": csv_text})
        self.assertEqual(st, 201)

        with get_conn(self.db_path) as conn:
            rows = {
                r["claim_id"]: dict(r)
                for r in conn.execute("SELECT * FROM claims WHERE claim_id LIKE 'TFL-%'").fetchall()
            }
        self.assertEqual(rows["TFL-EX-NF"]["exceeding_tfl"], 1)
        self.assertEqual(rows["TFL-EX-NF"]["tfl_status"], "TFL Exceeded (No followup happen)")
        self.assertEqual(rows["TFL-EX-FU"]["exceeding_tfl"], 1)
        self.assertEqual(rows["TFL-EX-FU"]["tfl_status"], "TFL Exceeded (Already followup happen)")
        self.assertEqual(rows["TFL-NR-NF"]["nearing_tfl"], 1)
        self.assertEqual(rows["TFL-NR-NF"]["tfl_status"], "Nearing TFL (No followup happen)")
        self.assertEqual(rows["TFL-NR-FU"]["nearing_tfl"], 1)
        self.assertEqual(rows["TFL-NR-FU"]["tfl_status"], "Nearing TFL (Already followup happen)")
        self.assertEqual(rows["TFL-OK"]["nearing_tfl"], 0)
        self.assertEqual(rows["TFL-OK"]["exceeding_tfl"], 0)
        self.assertEqual(rows["TFL-OK"]["tfl_status"], "Within TFL")

        # Updating status_code on TFL-EX-NF recalculates tfl_status automatically
        st, _, _ = self._call("PATCH", "/api/claims/TFL-EX-NF", {"status_code": "CO-50 Med Necessity"})
        self.assertEqual(st, 200)
        with get_conn(self.db_path) as conn:
            updated = conn.execute("SELECT tfl_status FROM claims WHERE claim_id='TFL-EX-NF'").fetchone()
            self.assertEqual(updated["tfl_status"], "TFL Exceeded (Already followup happen)")

        st, _, bd = self._call("GET", "/api/claims/tfl-summary")
        self.assertEqual(st, 200)
        ts = json.loads(bd)["tfl_summary"]
        self.assertIn("TFL Exceeded (No followup happen)", ts)
        self.assertIn("Nearing TFL (Already followup happen)", ts)

    def test_visit_claim_and_mrn_chart_template_and_search(self) -> None:
        from datetime import date, timedelta
        d_ex = (date.today() - timedelta(days=200)).strftime("%m/%d/%Y")
        csv_text = (
            "Visit/Claim #,Client Code,MRN / Chart #,Patient Name,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"VST-8801,CLT-001,CHART-9981,Jane Doe,Aetna,Main Campus,{d_ex},11500,200,180+,ESC_PAYER,Yet to address,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "visit_mrn.csv", "client_id": 1, "csv_text": csv_text})
        self.assertEqual(st, 201)
        res = json.loads(bd)
        self.assertEqual(res["inserted_rows"], 1)
        self.assertEqual(res["phi_columns_stripped"], ["Patient Name"])

        st, _, bd = self._call("GET", "/api/claims?search=CHART-9981")
        self.assertEqual(st, 200)
        claims = json.loads(bd)["claims"]
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0]["claim_id"], "VST-8801")
        self.assertEqual(claims[0]["mrn_chart"], "CHART-9981")
        self.assertEqual(claims[0]["tfl_status"], "TFL Exceeded (No followup happen)")

    def test_no_touch_high_dollar_yet_to_address_and_delete_upload_and_validation(self) -> None:
        from datetime import date, timedelta
        td = date.today()
        d75 = (td - timedelta(days=75)).strftime("%Y-%m-%d")
        d120 = (td - timedelta(days=120)).strftime("%Y-%m-%d")

        # 1. Custom client-specific Status Code (>80 chars allowed), 181-365 bucket, & multi-CPT rows under same Visit/Claim #
        d240 = (td - timedelta(days=240)).strftime("%Y-%m-%d")
        long_status = "Awaiting Payer Review - Extended Denial Reason Note Exceeding Eighty Characters From Real PM Export Report"
        custom_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,CPT,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"2136492,CLT-001,MRN-C01,Aetna,Main Clinic,{d240},99213,1500,240,181-365,CLIENT_CUSTOM_ACT,{long_status},180\n"
            f"2136492,CLT-001,MRN-C01,Aetna,Main Clinic,{d240},93000,2500,240,181-365,CLIENT_CUSTOM_ACT,{long_status},180\n"
            f"CUST-02,CLT-001,MRN-C02,Aetna,Main Clinic,{d75},99214,9500,75,61-90,,Yet to Address,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "custom_codes.csv", "client_id": 1, "csv_text": custom_csv})
        self.assertEqual(st, 201)
        up_info = json.loads(bd)
        cust_bid = up_info["batch_id"]
        self.assertEqual(up_info["cpt_lines"], 3)
        self.assertEqual(up_info["unique_claims"], 2)

        # Verify 2136492 rolled up into 1 unique claim with summed balance ($4,000), CPT list, 181-365 bucket, & long status
        st, _, cbd = self._call("GET", "/api/claims?search=2136492")
        self.assertEqual(json.loads(cbd)["total"], 1)
        rolled = json.loads(cbd)["claims"][0]
        self.assertEqual(rolled["claim_balance"], 4000.0)
        self.assertEqual(rolled["cpt_code"], "99213, 93000")
        self.assertEqual(rolled["aging_bucket"], "181-365")
        self.assertEqual(rolled["status_code"], long_status)

        # Verify custom Status Code & Action Code dynamically appear in filter options & only CUST-02 enters No Touch / High Dollar
        st, _, obd = self._call("GET", "/api/filters/options")
        opts = json.loads(obd)
        self.assertIn(long_status, opts["status_codes"])
        self.assertIn("CLIENT_CUSTOM_ACT", opts["action_codes"])

        st, _, ntbd = self._call("GET", "/api/claims?queue=no_touch&search=CUST-")
        self.assertEqual([c["claim_id"] for c in json.loads(ntbd)["claims"]], ["CUST-02"])
        st, _, hdbd = self._call("GET", "/api/claims?queue=high_dollar&search=CUST-")
        self.assertEqual([c["claim_id"] for c in json.loads(hdbd)["claims"]], ["CUST-02"])
        self._call("DELETE", f"/api/aging-uploads/{cust_bid}")

        # 1b. Multi-field invalid upload -> catches invalid non-status/action fields in validation_errors (and blank Status Code)
        bad_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"BAD-01,CLT-999,MRN-B01,12345,N/A,{d75},-50,75,0-30,CUSTOM_ACT,,0\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "bad.csv", "client_id": 1, "csv_text": bad_csv})
        self.assertEqual(st, 400)
        err_res = json.loads(bd)
        joined_errs = " | ".join(err_res["validation_errors"])
        self.assertIn("Client Code", joined_errs)
        self.assertIn("Payer", joined_errs)
        self.assertIn("Location", joined_errs)
        self.assertIn("Claim Balance", joined_errs)
        self.assertIn("Aging Bucket", joined_errs)
        self.assertIn("Status Code", joined_errs)
        self.assertIn("TFL Limit", joined_errs)

        # Verify rejected upload did NOT insert BAD-01
        st, _, bd = self._call("GET", "/api/claims?search=BAD-01")
        self.assertEqual(json.loads(bd)["total"], 0)

        # 2. Unsupported legacy/unrelated column rejects cleanly
        bad_col_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Provider Name,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"BAD-02,CLT-001,MRN-B02,Dr. Legacy,Aetna,Main Clinic,{d75},9000,75,61-90,PAYER_CALL,Yet to address,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "bad_col.csv", "client_id": 1, "csv_text": bad_col_csv})
        self.assertEqual(st, 400)
        self.assertIn("Provider Name", json.loads(bd)["error"])

        # 3. Upload valid mistaken batch -> check No Touch / High Dollar -> then Delete batch
        good_csv = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"MIST-01,CLT-001,MRN-M01,Aetna,Main Clinic,{d120},14000,120,91-120,ESC_PAYER,Yet to address,180\n"
            f"MIST-02,CLT-001,MRN-M02,Aetna,Main Clinic,{d75},12000,75,61-90,APPEAL_L1,CO-50 Med Necessity,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "mistaken.csv", "client_id": 1, "csv_text": good_csv})
        self.assertEqual(st, 201)
        up_res = json.loads(bd)
        bid = up_res["batch_id"]

        # Only MIST-01 (Yet to address) qualifies for no_touch & high_dollar
        st, _, bd = self._call("GET", "/api/claims?queue=high_dollar&search=MIST-")
        hd_claims = json.loads(bd)["claims"]
        self.assertEqual([c["claim_id"] for c in hd_claims], ["MIST-01"])

        st, _, bd = self._call("GET", "/api/claims?queue=no_touch&search=MIST-")
        nt_claims = json.loads(bd)["claims"]
        self.assertEqual([c["claim_id"] for c in nt_claims], ["MIST-01"])

        # Delete the mistaken batch
        st, _, bd = self._call("DELETE", f"/api/aging-uploads/{bid}")
        self.assertEqual(st, 200)
        del_res = json.loads(bd)
        self.assertEqual(del_res["removed_claims"], 2)

        st, _, bd = self._call("GET", "/api/claims?search=MIST-")
        self.assertEqual(json.loads(bd)["total"], 0)

    def test_top_10_payers_and_move_to_finding_and_weekly_reminders(self) -> None:
        from datetime import date, timedelta

        # 1. Top 10 Insurance payers ranked descending by total Claim Balance in 90+ bucket
        st, _, bd = self._call("GET", "/api/claims/top-payers?aging_bucket=90%2B")
        self.assertEqual(st, 200)
        tp_res = json.loads(bd)
        top_payers = tp_res["top_payers"]
        self.assertGreater(len(top_payers), 0)
        self.assertLessEqual(len(top_payers), 10)
        bals = [p["total_balance"] for p in top_payers]
        self.assertEqual(bals, sorted(bals, reverse=True))

        # Verify queue=top_payers returns claims belonging only to those Top 10 payers
        st, _, bd = self._call("GET", "/api/claims?queue=top_payers&aging_bucket=90%2B&page_size=20")
        self.assertEqual(st, 200)
        tp_claims = json.loads(bd)["claims"]
        self.assertGreater(len(tp_claims), 0)
        top_names = {p["payer"] for p in top_payers}
        self.assertTrue(all(c["payer"] in top_names for c in tp_claims))

        # 2. Select 3 claims and move them to Finding Management assigned to a Team Leader
        picked = tp_claims[:3]
        picked_ids = [c["claim_id"] for c in picked]
        expected_bal = round(sum(float(c["claim_balance"]) for c in picked), 2)
        st, _, bd = self._call(
            "POST",
            "/api/findings/from-claims",
            {
                "claim_ids": picked_ids,
                "title": "Systemic Payer Documentation Hold",
                "team_leader": "Derek Vance",
                "category": "Clinical Appeal",
                "severity": "Critical",
            },
        )
        self.assertEqual(st, 201)
        mv_res = json.loads(bd)
        fid = mv_res["id"]
        f_code = mv_res["finding_code"]
        self.assertEqual(mv_res["claim_count"], 3)
        self.assertAlmostEqual(mv_res["ar_impact"], expected_bal, places=2)

        # Claims should now show moved_to_finding=True and finding_code in workqueue API
        st, _, bd = self._call("GET", f"/api/claims?search={picked_ids[0]}")
        self.assertEqual(st, 200)
        flagged = json.loads(bd)["claims"][0]
        self.assertTrue(flagged["moved_to_finding"])
        self.assertIn(f_code, flagged["finding_codes"])

        # 3. Generate AI Copy-Paste Email & step through 7-day weekly reminder cadence (1st/2nd/3rd/>3rd)
        td = date.today()
        d_trig_8 = (td - timedelta(days=8)).isoformat()
        st, _, bd = self._call(
            "POST",
            "/api/findings/generate-email",
            {"finding_ids": [fid], "reminder_stage": "initial", "triggered_date": d_trig_8, "record_trigger": True},
        )
        self.assertEqual(st, 200)
        em0 = json.loads(bd)
        self.assertIn(f_code, em0["subject"])
        self.assertIn(picked_ids[0], em0["body"])
        self.assertTrue(em0.get("escalation_code", "").startswith("ESC-"))

        # Verify Finding email is tracked centrally in Email Escalations repository
        st, _, ebd = self._call("GET", "/api/escalations")
        self.assertEqual(st, 200)
        esc_codes = [e["escalation_code"] for e in json.loads(ebd)["escalations"]]
        self.assertIn(em0["escalation_code"], esc_codes)

        # After 8 days with reminder_count=0 -> Due 1st Reminder
        st, _, bd = self._call("GET", "/api/findings")
        f_obj = next(f for f in json.loads(bd)["findings"] if f["id"] == fid)
        self.assertEqual(f_obj["auto_due_stage"], "1st")
        self.assertTrue(f_obj["is_reminder_due"])

        # Advance through 1st, 2nd, 3rd, and check >3rd at day 29
        self._call("POST", "/api/findings/generate-email", {"finding_ids": [fid], "reminder_stage": "1st", "record_trigger": True})
        self._call("PATCH", f"/api/findings/{fid}", {"email_triggered_date": (td - timedelta(days=15)).isoformat()})
        st, _, bd = self._call("GET", "/api/findings")
        f_obj = next(f for f in json.loads(bd)["findings"] if f["id"] == fid)
        self.assertEqual(f_obj["auto_due_stage"], "2nd")

        self._call("POST", "/api/findings/generate-email", {"finding_ids": [fid], "reminder_stage": "2nd", "record_trigger": True})
        self._call("PATCH", f"/api/findings/{fid}", {"email_triggered_date": (td - timedelta(days=22)).isoformat()})
        st, _, bd = self._call("GET", "/api/findings")
        f_obj = next(f for f in json.loads(bd)["findings"] if f["id"] == fid)
        self.assertEqual(f_obj["auto_due_stage"], "3rd")

        self._call("POST", "/api/findings/generate-email", {"finding_ids": [fid], "reminder_stage": "3rd", "record_trigger": True})
        self._call("PATCH", f"/api/findings/{fid}", {"email_triggered_date": (td - timedelta(days=30)).isoformat()})
        st, _, bd = self._call("GET", "/api/findings")
        f_obj = next(f for f in json.loads(bd)["findings"] if f["id"] == fid)
        self.assertEqual(f_obj["auto_due_stage"], "gt3rd")
        self.assertTrue(f_obj["is_reminder_due"])

        # 4. Mark Completed -> stops reminders & clears active moved_to_finding lock
        st, _, bd = self._call("POST", "/api/findings/complete", {"finding_ids": [fid]})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(bd)["completed_count"], 1)

        st, _, bd = self._call("GET", "/api/findings")
        f_done = next(f for f in json.loads(bd)["findings"] if f["id"] == fid)
        self.assertEqual(f_done["status"], "Completed")
        self.assertFalse(f_done["is_reminder_due"])

    def test_async_bulk_upload_with_progress_percent(self) -> None:
        import time
        from datetime import date, timedelta

        d120 = (date.today() - timedelta(days=120)).strftime("%Y-%m-%d")
        rows_csv = [
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,CPT,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit"
        ]
        for i in range(1, 351):
            rows_csv.append(
                f"BULK-{i:04d},CLT-001,MRN-{i:04d},Aetna,Main Clinic,{d120},99213,1000,120,91-120,PAYER_CALL,Yet to address,180"
            )
        st, _, bd = self._call(
            "POST",
            "/api/aging-uploads?async=1",
            {"file_name": "bulk_350.csv", "client_id": 1, "csv_text": "\n".join(rows_csv), "async": True},
        )
        self.assertEqual(st, 202)
        job_id = json.loads(bd)["job_id"]

        final_prog = {}
        for _ in range(50):
            st, _, pbd = self._call("GET", f"/api/aging-uploads/progress/{job_id}")
            self.assertEqual(st, 200)
            final_prog = json.loads(pbd)
            if final_prog.get("status") in ("completed", "failed"):
                break
            time.sleep(0.05)

        self.assertEqual(final_prog.get("status"), "completed")
        self.assertEqual(final_prog.get("percent"), 100)
        res = final_prog["result"]
        self.assertEqual(res["unique_claims"], 350)
        self.assertEqual(res["inserted_rows"], 350)

        st, _, dbd = self._call("DELETE", f"/api/aging-uploads/{res['batch_id']}?async=1")
        self.assertEqual(st, 202)
        del_job = json.loads(dbd)["job_id"]
        del_prog = {}
        for _ in range(50):
            st, _, pbd = self._call("GET", f"/api/aging-uploads/progress/{del_job}")
            self.assertEqual(st, 200)
            del_prog = json.loads(pbd)
            if del_prog.get("status") in ("completed", "failed"):
                break
            time.sleep(0.05)
        self.assertEqual(del_prog.get("status"), "completed")
        self.assertEqual(del_prog.get("percent"), 100)
        self.assertEqual(del_prog["result"]["removed_claims"], 350)

    def test_refresh_boot_guard_prevents_login_flash(self) -> None:
        root = Path(__file__).resolve().parents[1] / "static"
        index_html = (root / "index.html").read_text(encoding="utf-8")
        styles_css = (root / "css" / "styles.css").read_text(encoding="utf-8")
        app_js = (root / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('sessionStorage.getItem("ct_token")', index_html)
        self.assertIn("auth-booting", index_html)
        self.assertIn("html.auth-booting #login-screen", styles_css)
        self.assertIn("html.auth-booting #app-shell", styles_css)
        self.assertIn("sidebar-hidden", styles_css)
        self.assertIn("resolveRestoredView", app_js)
        self.assertIn("ct_view", app_js)
        self.assertIn("setSidebarHidden", app_js)
        self.assertEqual(app_js.count("setSidebarHidden(true)"), 1)
        self.assertIn('data-view="ai_recommendations"', index_html)
        self.assertIn("renderAiRecommendations", app_js)
        self.assertEqual(app_js.count("confirmAndDeleteClaims(ids, refreshFn)"), 1)
        exec_block = app_js[app_js.index("async function renderExecutiveDashboard") : app_js.index("const DEFAULT_SORT_DIRS")]
        self.assertNotIn("renderTopAiWorkqueueCard", exec_block)
        self.assertIn("90+ Aging Share:", app_js)
        self.assertIn("90+ Aging Impact:", app_js)
        self.assertIn("renderTopAiWorkqueueCard(ai.top_claim_recommendations, canEdit, 20, false, \"ai_recommendations\", ps)", app_js)

    def test_delete_single_and_bulk_claims(self) -> None:
        st, _, bd = self._call("GET", "/api/claims?page_size=5")
        self.assertEqual(st, 200)
        claims = json.loads(bd)["claims"]
        self.assertGreaterEqual(len(claims), 3)
        c1, c2, c3 = claims[0]["claim_id"], claims[1]["claim_id"], claims[2]["claim_id"]

        # Read-only Leadership role cannot delete claims
        st, _, _ = self._call("DELETE", f"/api/claims/{c1}", role="Leadership")
        self.assertEqual(st, 403)
        st, _, _ = self._call("POST", "/api/claims/bulk-delete", {"claim_ids": [c2, c3]}, role="Leadership")
        self.assertEqual(st, 403)

        # Route c1 to a finding first, then delete it and confirm clean removal + 404 on retry
        st, _, _ = self._call(
            "POST",
            "/api/findings/from-claims",
            {"claim_ids": [c1], "team_leader": "Derek Vance", "title": "Cleanup Test"},
        )
        self.assertEqual(st, 201)

        st, _, bd = self._call("DELETE", f"/api/claims/{c1}")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(bd)["deleted_count"], 1)

        st, _, _ = self._call("DELETE", f"/api/claims/{c1}")
        self.assertEqual(st, 404)

        # Bulk delete c2 and c3
        st, _, bd = self._call("POST", "/api/claims/bulk-delete", {"claim_ids": [c2, c3]})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(bd)["deleted_count"], 2)

        st, _, bd = self._call("GET", "/api/claims?page_size=200")
        remaining_ids = {c["claim_id"] for c in json.loads(bd)["claims"]}
        self.assertNotIn(c1, remaining_ids)
        self.assertNotIn(c2, remaining_ids)
        self.assertNotIn(c3, remaining_ids)

        app_js = (Path(__file__).resolve().parents[1] / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("confirmAndDeleteClaims", app_js)
        self.assertIn("delete-selected-claims-btn", app_js)
        self.assertIn("act-del-claim", app_js)

    def test_aging_bucket_tab_order_consistent(self) -> None:
        app_js = (Path(__file__).resolve().parents[1] / "static" / "js" / "app.js").read_text(encoding="utf-8")
        help_js = (Path(__file__).resolve().parents[1] / "static" / "js" / "help.js").read_text(encoding="utf-8")
        self.assertIn("buildAgingBucketTabs", app_js)
        self.assertIn("90+, 61-90, 31-60, and 0-30", app_js)
        self.assertIn("90+, 61-90, 31-60, and 0-30", help_js)
        self.assertNotIn("90+, 31-60, 61-90", app_js)
        self.assertNotIn("90+, 31-60, 61-90", help_js)
        fn_start = app_js.index("function buildAgingBucketTabs")
        fn_block = app_js[fn_start : fn_start + 700]
        self.assertLess(fn_block.index('"90+"'), fn_block.index('"61-90"'))
        self.assertLess(fn_block.index('"61-90"'), fn_block.index('"31-60"'))
        self.assertLess(fn_block.index('"31-60"'), fn_block.index('"0-30"'))
        self.assertIn("requireSelectedUploadClient", app_js)
        self.assertIn("Select a Client (Required)", app_js)
        self.assertNotIn("${escapeHtml(c.client_code)} — ${escapeHtml(c.client_name)}", app_js)
        self.assertNotIn("${c.client_code} — ${c.client_name}", app_js)

    def test_ai_copilot_exact_answers(self) -> None:
        st, _, bd = self._call("GET", "/api/claims?page_size=5")
        self.assertEqual(st, 200)
        sample_claim = json.loads(bd)["claims"][0]

        # 1. Exact Claim ID lookup
        st, _, bd = self._call("POST", "/api/ai/query", {"question": f"Details for {sample_claim['claim_id']}"})
        self.assertEqual(st, 200)
        ans = json.loads(bd)["answer"]
        self.assertIn(sample_claim["claim_id"], ans)
        self.assertIn(sample_claim["payer"], ans)

        # 2. Payer-specific query
        st, _, bd = self._call("POST", "/api/ai/query", {"question": f"Show {sample_claim['payer']} claims in 90+"})
        self.assertEqual(st, 200)
        ans_p = json.loads(bd)["answer"]
        self.assertIn("Payer Analysis", ans_p)
        self.assertIn(sample_claim["payer"], ans_p)

        # 3. No Touch uses Yet to address, High Dollar, Bucket Breakdown, TFL 4-way, Top Payers
        for prompt, expected in [
            ("Show No Touch claims", "Yet to address"),
            ("Show high dollar 90+ claims", "High Dollar Inventory"),
            ("Aging bucket breakdown", "Aging Bucket Breakdown"),
            ("Show top TFL risks", "TFL Exceeded (No followup happen)"),
            ("Show top payers", "Top Insurance Payers"),
        ]:
            st, _, qbd = self._call("POST", "/api/ai/query", {"question": prompt})
            self.assertEqual(st, 200)
            self.assertIn(expected, json.loads(qbd)["answer"])

    def test_aging_buckets_include_181_365_and_365_plus(self) -> None:
        from datetime import date, timedelta

        st, _, bd = self._call("GET", "/api/dashboard")
        self.assertEqual(st, 200)
        bucket_names = [b["bucket"] for b in json.loads(bd)["aging_buckets"]]
        self.assertEqual(bucket_names, ["0-30", "31-60", "61-90", "91-120", "121-180", "181-365", "365+"])

        # Verify 365+ upload + legacy 180+ migration behavior
        d400 = (date.today() - timedelta(days=400)).strftime("%Y-%m-%d")
        csv_365 = (
            "Visit/Claim #,Client Code,MRN / Chart #,Payer,Location,DOS,CPT,Claim Balance,Aging Days,Aging Bucket,Action Code,Status Code,TFL Limit\n"
            f"OLD-365-1,CLT-001,MRN-365,Aetna,Main Clinic,{d400},99213,5000,400,365+,ESC_PAYER,Yet to address,180\n"
        )
        st, _, bd = self._call("POST", "/api/aging-uploads", {"file_name": "old365.csv", "client_id": 1, "csv_text": csv_365})
        self.assertEqual(st, 201)
        st, _, cbd = self._call("GET", "/api/claims?search=OLD-365-1")
        self.assertEqual(json.loads(cbd)["claims"][0]["aging_bucket"], "365+")

    def test_claims_header_sorting_all_columns(self) -> None:
        for sort_col, dir_val, extractor, reverse in [
            ("claim_balance", "asc", lambda c: float(c["claim_balance"]), False),
            ("claim_balance", "desc", lambda c: float(c["claim_balance"]), True),
            ("aging_days", "asc", lambda c: int(c["aging_days"]), False),
            ("aging_days", "desc", lambda c: int(c["aging_days"]), True),
            ("ai_score", "desc", lambda c: int(c["ai_score"]), True),
            ("ai_score", "asc", lambda c: int(c["ai_score"]), False),
            ("payer", "asc", lambda c: c["payer"].lower(), False),
        ]:
            st, _, bd = self._call("GET", f"/api/claims?page_size=25&sort={sort_col}&sort_dir={dir_val}")
            self.assertEqual(st, 200)
            rows = json.loads(bd)["claims"]
            vals = [extractor(r) for r in rows]
            self.assertEqual(vals, sorted(vals, reverse=reverse), f"Failed sort for {sort_col} {dir_val}")

        app_js = (Path(__file__).resolve().parents[1] / "static" / "js" / "app.js").read_text(encoding="utf-8")
        styles_css = (Path(__file__).resolve().parents[1] / "static" / "css" / "styles.css").read_text(encoding="utf-8")
        index_html = (Path(__file__).resolve().parents[1] / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("renderSortableTh", app_js)
        self.assertIn("toggleSortState", app_js)
        self.assertIn("sortRowsLocally", app_js)
        self.assertIn(".th-sort", styles_css)
        self.assertIn("Top Status Codes in 90+ AR", app_js)
        self.assertNotIn("Top Denial / Status Codes in 90+ AR", app_js)
        self.assertNotIn("renderInlineSectionHelp", app_js)
        self.assertIn("openSectionHelpModal", app_js)
        self.assertNotIn("f-inventory_status", index_html)
        self.assertNotIn("f-priority", index_html)
        self.assertNotIn("f-inventory_status", app_js)
        self.assertNotIn("f-priority", app_js)


if __name__ == "__main__":
    unittest.main()
