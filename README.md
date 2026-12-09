# iMagnum 90+ AR Control Tower

Enterprise Healthcare RCM Control Tower designed to reduce **90+ AR below 5.0%** across **100+ clients**, featuring an **AI Recommendation & Path-to-5% Engine**, multi-role RBAC, Aging Upload (CSV/TSV/XLSX), and Excel/CSV/PDF exports.

## Modules Implemented (All 12 BRD Modules + Audit Trail)
1. **Executive Dashboard** — 10-KPI ribbon, AI Recommendation Command Center, Aging Bucket Distribution, 6-Month 90+ % Trajectory vs. 5.0% Target, Payer & Status Code Breakdowns, Top AI Next-Best-Action Claims.
2. **Leadership Dashboard** — 100+ Client Compliance Matrix, Compliance Donut (`<=5%`, `Watch`, `Critical`), Ops Manager Scorecards.
3. **High Dollar Inventory** — Prioritized queue above client high-dollar thresholds with inline claim updates & AI Escalation.
4. **No Touch Inventory** — Unworked/unassigned backlog with multi-select bulk assignment.
5. **Nearing TFL Dashboard** — Timely Filing Limit countdown radar (`Nearing TFL` & `Exceeding TFL`) + AI Payer Escalation.
6. **Findings Management** — Audit & AI-flagged findings register with AR impact & status workflow.
7. **RCA Management** — 5-Why Root Cause Analysis, corrective plans, and preventive controls.
8. **Action Tracker** — SLA-governed actions with due dates and expected recovery tracking.
9. **Recovery Tracker** — Realized vs. expected recovery ledger & channel breakdown.
10. **Email Escalation Repository** — Tracked payer/client escalations with **AI Email Drafter**.
11. **Aging Upload** — Supports CSV, TSV, and native Excel `.xlsx` across all required BRD columns.
12. **Client Master** — Directory of 105 seeded clients (supports 100+ clients) with custom SLA thresholds.
13. **Audit Trail** — Immutable log of all system events and user actions.

## Running the Application
```powershell
python app.py --host 127.0.0.1 --port 8050
```
Open `http://127.0.0.1:8050` in your browser.

## Database Support
- Runs out-of-the-box on **SQLite** (`data/control_tower.db`) with zero external dependencies.
- Production **PostgreSQL** (`db/schema_postgres.sql`) and **SQL Server T-SQL** (`db/schema_sqlserver.sql`) DDL schemas are included.

## Running Automated Tests
```powershell
python -m unittest discover -s tests -v
```
