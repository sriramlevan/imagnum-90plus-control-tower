-- iMagnum 90+ AR Control Tower - PostgreSQL Enterprise Schema
-- Supports 100+ clients, multi-user RBAC, Aging Uploads, Findings, RCA, Actions, Recoveries, Escalations & Audit Trail

CREATE TABLE IF NOT EXISTS clients (
    id SERIAL PRIMARY KEY,
    client_code VARCHAR(32) NOT NULL UNIQUE,
    client_name VARCHAR(160) NOT NULL,
    specialty VARCHAR(80) NOT NULL,
    region VARCHAR(60) NOT NULL,
    ops_manager VARCHAR(100) NOT NULL,
    supervisor VARCHAR(100) NOT NULL,
    target_90_pct NUMERIC(5,2) NOT NULL DEFAULT 5.00,
    high_dollar_threshold NUMERIC(12,2) NOT NULL DEFAULT 5000.00,
    tfl_warning_days INTEGER NOT NULL DEFAULT 30,
    status VARCHAR(32) NOT NULL DEFAULT 'Active',
    baseline_total_ar NUMERIC(14,2) NOT NULL DEFAULT 0,
    baseline_90_ar NUMERIC(14,2) NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(64) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(160) NOT NULL UNIQUE,
    role VARCHAR(40) NOT NULL CHECK (role IN ('Administrator', 'Operations Manager', 'Supervisor', 'AR Analyst', 'Leadership')),
    password_hash TEXT NOT NULL DEFAULT '',
    assigned_clients TEXT DEFAULT 'ALL',
    is_active SMALLINT NOT NULL DEFAULT 1,
    last_login_at VARCHAR(32) DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS aging_uploads (
    id SERIAL PRIMARY KEY,
    batch_code VARCHAR(64) NOT NULL UNIQUE,
    file_name VARCHAR(255) NOT NULL,
    client_id INTEGER REFERENCES clients(id),
    uploaded_by VARCHAR(100) NOT NULL,
    total_rows INTEGER NOT NULL DEFAULT 0,
    inserted_rows INTEGER NOT NULL DEFAULT 0,
    updated_rows INTEGER NOT NULL DEFAULT 0,
    rejected_rows INTEGER NOT NULL DEFAULT 0,
    total_ar_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    ar_90_plus_amount NUMERIC(14,2) NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'Completed',
    notes TEXT,
    uploaded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS claims (
    id SERIAL PRIMARY KEY,
    claim_id VARCHAR(64) NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    mrn_chart VARCHAR(64) DEFAULT '',
    payer VARCHAR(120) NOT NULL,
    provider VARCHAR(120) NOT NULL,
    location VARCHAR(120) NOT NULL,
    dos VARCHAR(32) NOT NULL,
    cpt_code TEXT NOT NULL DEFAULT '',
    billed_amount NUMERIC(12,2) NOT NULL,
    claim_balance NUMERIC(12,2) NOT NULL,
    aging_days INTEGER NOT NULL,
    aging_bucket VARCHAR(24) NOT NULL,
    worked_by VARCHAR(100) DEFAULT '',
    last_touch_date VARCHAR(32) DEFAULT '',
    priority VARCHAR(24) NOT NULL DEFAULT 'Medium',
    inventory_status VARCHAR(40) NOT NULL DEFAULT 'No Touch',
    action_code TEXT NOT NULL DEFAULT '',
    status_code TEXT NOT NULL DEFAULT '',
    nearing_tfl SMALLINT NOT NULL DEFAULT 0,
    exceeding_tfl SMALLINT NOT NULL DEFAULT 0,
    tfl_limit INTEGER NOT NULL DEFAULT 180,
    tfl_days_remaining INTEGER NOT NULL DEFAULT 90,
    tfl_status VARCHAR(64) NOT NULL DEFAULT 'Within TFL',
    upload_batch_id INTEGER REFERENCES aging_uploads(id),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_claims_client ON claims(client_id);
CREATE INDEX IF NOT EXISTS idx_claims_bucket ON claims(aging_bucket);
CREATE INDEX IF NOT EXISTS idx_claims_payer ON claims(payer);
CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(inventory_status);
CREATE INDEX IF NOT EXISTS idx_claims_tfl ON claims(nearing_tfl, exceeding_tfl);

CREATE TABLE IF NOT EXISTS upload_claim_snapshots (
    id SERIAL PRIMARY KEY,
    upload_batch_id INTEGER NOT NULL REFERENCES aging_uploads(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    claim_id VARCHAR(64) NOT NULL,
    mrn_chart VARCHAR(64) DEFAULT '',
    payer VARCHAR(120) NOT NULL,
    aging_days INTEGER NOT NULL,
    aging_bucket VARCHAR(24) NOT NULL,
    claim_balance NUMERIC(12,2) NOT NULL,
    inventory_status VARCHAR(40) NOT NULL DEFAULT 'No Touch',
    UNIQUE (upload_batch_id, claim_id)
);

CREATE TABLE IF NOT EXISTS findings (
    id SERIAL PRIMARY KEY,
    finding_code VARCHAR(40) NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    claim_id VARCHAR(64),
    title VARCHAR(200) NOT NULL,
    category VARCHAR(80) NOT NULL,
    severity VARCHAR(24) NOT NULL,
    ar_impact NUMERIC(12,2) NOT NULL DEFAULT 0,
    owner VARCHAR(100) NOT NULL,
    team_leader VARCHAR(100) NOT NULL DEFAULT '',
    status VARCHAR(32) NOT NULL DEFAULT 'Open',
    description TEXT,
    email_subject VARCHAR(240) NOT NULL DEFAULT '',
    email_body TEXT NOT NULL DEFAULT '',
    email_triggered_date VARCHAR(32) NOT NULL DEFAULT '',
    reminder_count INTEGER NOT NULL DEFAULT 0,
    last_reminder_date VARCHAR(32) NOT NULL DEFAULT '',
    completed_at VARCHAR(40) NOT NULL DEFAULT '',
    completed_by VARCHAR(100) NOT NULL DEFAULT '',
    ai_generated SMALLINT NOT NULL DEFAULT 0,
    created_by VARCHAR(100) NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS finding_claims (
    id SERIAL PRIMARY KEY,
    finding_id INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
    claim_id VARCHAR(64) NOT NULL,
    added_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(finding_id, claim_id)
);

CREATE TABLE IF NOT EXISTS rcas (
    id SERIAL PRIMARY KEY,
    rca_code VARCHAR(40) NOT NULL UNIQUE,
    finding_id INTEGER REFERENCES findings(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    payer VARCHAR(120) NOT NULL,
    root_cause_category VARCHAR(100) NOT NULL,
    why_summary TEXT NOT NULL,
    corrective_plan TEXT NOT NULL,
    preventive_control TEXT,
    owner VARCHAR(100) NOT NULL,
    target_date DATE,
    status VARCHAR(32) NOT NULL DEFAULT 'In Review',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS actions (
    id SERIAL PRIMARY KEY,
    action_code_ref VARCHAR(40) NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    finding_id INTEGER REFERENCES findings(id),
    rca_id INTEGER REFERENCES rcas(id),
    claim_id VARCHAR(64),
    title VARCHAR(200) NOT NULL,
    action_type VARCHAR(60) NOT NULL,
    priority VARCHAR(24) NOT NULL,
    owner VARCHAR(100) NOT NULL,
    due_date DATE NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'Open',
    expected_recovery NUMERIC(12,2) NOT NULL DEFAULT 0,
    notes TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS recoveries (
    id SERIAL PRIMARY KEY,
    recovery_code VARCHAR(40) NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    claim_id VARCHAR(64),
    payer VARCHAR(120) NOT NULL,
    collector VARCHAR(100) NOT NULL,
    recovery_date DATE NOT NULL,
    expected_amount NUMERIC(12,2) NOT NULL,
    recovered_amount NUMERIC(12,2) NOT NULL,
    recovery_channel VARCHAR(60) NOT NULL,
    notes TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS escalations (
    id SERIAL PRIMARY KEY,
    escalation_code VARCHAR(40) NOT NULL UNIQUE,
    client_id INTEGER NOT NULL REFERENCES clients(id),
    claim_id VARCHAR(64),
    payer VARCHAR(120) NOT NULL,
    recipient_email VARCHAR(160) NOT NULL,
    recipient_role VARCHAR(80) NOT NULL,
    subject VARCHAR(240) NOT NULL,
    email_body TEXT NOT NULL,
    escalation_level VARCHAR(32) NOT NULL,
    ar_at_risk NUMERIC(12,2) NOT NULL DEFAULT 0,
    status VARCHAR(32) NOT NULL DEFAULT 'Sent',
    sla_due_date DATE,
    sent_by VARCHAR(100) NOT NULL,
    sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS monthly_trends (
    id SERIAL PRIMARY KEY,
    month_label VARCHAR(16) NOT NULL,
    client_id INTEGER REFERENCES clients(id),
    total_ar NUMERIC(14,2) NOT NULL,
    ar_90_plus NUMERIC(14,2) NOT NULL,
    pct_90_plus NUMERIC(5,2) NOT NULL,
    recovered_amount NUMERIC(14,2) NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id SERIAL PRIMARY KEY,
    actor_name VARCHAR(100) NOT NULL,
    actor_role VARCHAR(40) NOT NULL,
    module VARCHAR(64) NOT NULL,
    action VARCHAR(64) NOT NULL,
    entity_ref VARCHAR(120),
    details TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
