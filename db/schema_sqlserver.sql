-- iMagnum 90+ AR Control Tower - Microsoft SQL Server (T-SQL) Enterprise Schema
-- Supports 100+ clients, multi-user RBAC, Aging Uploads, Findings, RCA, Actions, Recoveries, Escalations & Audit Trail

CREATE TABLE clients (
    id INT IDENTITY(1,1) PRIMARY KEY,
    client_code NVARCHAR(32) NOT NULL UNIQUE,
    client_name NVARCHAR(160) NOT NULL,
    specialty NVARCHAR(80) NOT NULL,
    region NVARCHAR(60) NOT NULL,
    ops_manager NVARCHAR(100) NOT NULL,
    supervisor NVARCHAR(100) NOT NULL,
    target_90_pct DECIMAL(5,2) NOT NULL DEFAULT 5.00,
    high_dollar_threshold DECIMAL(12,2) NOT NULL DEFAULT 5000.00,
    tfl_warning_days INT NOT NULL DEFAULT 30,
    status NVARCHAR(32) NOT NULL DEFAULT 'Active',
    baseline_total_ar DECIMAL(14,2) NOT NULL DEFAULT 0,
    baseline_90_ar DECIMAL(14,2) NOT NULL DEFAULT 0,
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE users (
    id INT IDENTITY(1,1) PRIMARY KEY,
    username NVARCHAR(64) NOT NULL UNIQUE,
    full_name NVARCHAR(120) NOT NULL,
    email NVARCHAR(160) NOT NULL UNIQUE,
    role NVARCHAR(40) NOT NULL CHECK (role IN ('Administrator', 'Operations Manager', 'Supervisor', 'AR Analyst', 'Leadership')),
    password_hash NVARCHAR(256) NOT NULL DEFAULT '',
    assigned_clients NVARCHAR(MAX) DEFAULT 'ALL',
    is_active BIT NOT NULL DEFAULT 1,
    last_login_at DATETIME2 NULL,
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE aging_uploads (
    id INT IDENTITY(1,1) PRIMARY KEY,
    batch_code NVARCHAR(64) NOT NULL UNIQUE,
    file_name NVARCHAR(255) NOT NULL,
    client_id INT NULL FOREIGN KEY REFERENCES clients(id),
    uploaded_by NVARCHAR(100) NOT NULL,
    total_rows INT NOT NULL DEFAULT 0,
    inserted_rows INT NOT NULL DEFAULT 0,
    updated_rows INT NOT NULL DEFAULT 0,
    rejected_rows INT NOT NULL DEFAULT 0,
    total_ar_amount DECIMAL(14,2) NOT NULL DEFAULT 0,
    ar_90_plus_amount DECIMAL(14,2) NOT NULL DEFAULT 0,
    status NVARCHAR(32) NOT NULL DEFAULT 'Completed',
    notes NVARCHAR(MAX),
    uploaded_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE claims (
    id INT IDENTITY(1,1) PRIMARY KEY,
    claim_id NVARCHAR(64) NOT NULL UNIQUE,
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    mrn_chart NVARCHAR(64) DEFAULT '',
    payer NVARCHAR(120) NOT NULL,
    provider NVARCHAR(120) NOT NULL,
    location NVARCHAR(120) NOT NULL,
    dos DATE NOT NULL,
    cpt_code NVARCHAR(MAX) NOT NULL DEFAULT '',
    billed_amount DECIMAL(12,2) NOT NULL,
    claim_balance DECIMAL(12,2) NOT NULL,
    aging_days INT NOT NULL,
    aging_bucket NVARCHAR(24) NOT NULL,
    worked_by NVARCHAR(100) DEFAULT '',
    last_touch_date DATE NULL,
    priority NVARCHAR(24) NOT NULL DEFAULT 'Medium',
    inventory_status NVARCHAR(40) NOT NULL DEFAULT 'No Touch',
    action_code NVARCHAR(40) NOT NULL DEFAULT '',
    status_code NVARCHAR(64) NOT NULL DEFAULT '',
    nearing_tfl BIT NOT NULL DEFAULT 0,
    exceeding_tfl BIT NOT NULL DEFAULT 0,
    tfl_limit INT NOT NULL DEFAULT 180,
    tfl_days_remaining INT NOT NULL DEFAULT 90,
    tfl_status NVARCHAR(64) NOT NULL DEFAULT 'Within TFL',
    upload_batch_id INT NULL FOREIGN KEY REFERENCES aging_uploads(id),
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE INDEX idx_claims_client ON claims(client_id);
CREATE INDEX idx_claims_bucket ON claims(aging_bucket);
CREATE INDEX idx_claims_payer ON claims(payer);
CREATE INDEX idx_claims_status ON claims(inventory_status);
CREATE INDEX idx_claims_tfl ON claims(nearing_tfl, exceeding_tfl);

CREATE TABLE upload_claim_snapshots (
    id INT IDENTITY(1,1) PRIMARY KEY,
    upload_batch_id INT NOT NULL FOREIGN KEY REFERENCES aging_uploads(id),
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    claim_id NVARCHAR(64) NOT NULL,
    mrn_chart NVARCHAR(64) DEFAULT '',
    payer NVARCHAR(120) NOT NULL,
    aging_days INT NOT NULL,
    aging_bucket NVARCHAR(24) NOT NULL,
    claim_balance DECIMAL(12,2) NOT NULL,
    inventory_status NVARCHAR(40) NOT NULL DEFAULT 'No Touch'
);

CREATE TABLE findings (
    id INT IDENTITY(1,1) PRIMARY KEY,
    finding_code NVARCHAR(40) NOT NULL UNIQUE,
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    claim_id NVARCHAR(64) NULL,
    title NVARCHAR(200) NOT NULL,
    category NVARCHAR(80) NOT NULL,
    severity NVARCHAR(24) NOT NULL,
    ar_impact DECIMAL(12,2) NOT NULL DEFAULT 0,
    owner NVARCHAR(100) NOT NULL,
    status NVARCHAR(32) NOT NULL DEFAULT 'Open',
    description NVARCHAR(MAX),
    ai_generated BIT NOT NULL DEFAULT 0,
    created_by NVARCHAR(100) NOT NULL,
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE rcas (
    id INT IDENTITY(1,1) PRIMARY KEY,
    rca_code NVARCHAR(40) NOT NULL UNIQUE,
    finding_id INT NULL FOREIGN KEY REFERENCES findings(id),
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    payer NVARCHAR(120) NOT NULL,
    root_cause_category NVARCHAR(100) NOT NULL,
    why_summary NVARCHAR(MAX) NOT NULL,
    corrective_plan NVARCHAR(MAX) NOT NULL,
    preventive_control NVARCHAR(MAX),
    owner NVARCHAR(100) NOT NULL,
    target_date DATE NULL,
    status NVARCHAR(32) NOT NULL DEFAULT 'In Review',
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE actions (
    id INT IDENTITY(1,1) PRIMARY KEY,
    action_code_ref NVARCHAR(40) NOT NULL UNIQUE,
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    finding_id INT NULL FOREIGN KEY REFERENCES findings(id),
    rca_id INT NULL FOREIGN KEY REFERENCES rcas(id),
    claim_id NVARCHAR(64) NULL,
    title NVARCHAR(200) NOT NULL,
    action_type NVARCHAR(60) NOT NULL,
    priority NVARCHAR(24) NOT NULL,
    owner NVARCHAR(100) NOT NULL,
    due_date DATE NOT NULL,
    status NVARCHAR(32) NOT NULL DEFAULT 'Open',
    expected_recovery DECIMAL(12,2) NOT NULL DEFAULT 0,
    notes NVARCHAR(MAX),
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
    updated_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE recoveries (
    id INT IDENTITY(1,1) PRIMARY KEY,
    recovery_code NVARCHAR(40) NOT NULL UNIQUE,
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    claim_id NVARCHAR(64) NULL,
    payer NVARCHAR(120) NOT NULL,
    collector NVARCHAR(100) NOT NULL,
    recovery_date DATE NOT NULL,
    expected_amount DECIMAL(12,2) NOT NULL,
    recovered_amount DECIMAL(12,2) NOT NULL,
    recovery_channel NVARCHAR(60) NOT NULL,
    notes NVARCHAR(MAX),
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE escalations (
    id INT IDENTITY(1,1) PRIMARY KEY,
    escalation_code NVARCHAR(40) NOT NULL UNIQUE,
    client_id INT NOT NULL FOREIGN KEY REFERENCES clients(id),
    claim_id NVARCHAR(64) NULL,
    payer NVARCHAR(120) NOT NULL,
    recipient_email NVARCHAR(160) NOT NULL,
    recipient_role NVARCHAR(80) NOT NULL,
    subject NVARCHAR(240) NOT NULL,
    email_body NVARCHAR(MAX) NOT NULL,
    escalation_level NVARCHAR(32) NOT NULL,
    ar_at_risk DECIMAL(12,2) NOT NULL DEFAULT 0,
    status NVARCHAR(32) NOT NULL DEFAULT 'Sent',
    sla_due_date DATE NULL,
    sent_by NVARCHAR(100) NOT NULL,
    sent_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE monthly_trends (
    id INT IDENTITY(1,1) PRIMARY KEY,
    month_label NVARCHAR(16) NOT NULL,
    client_id INT NULL FOREIGN KEY REFERENCES clients(id),
    total_ar DECIMAL(14,2) NOT NULL,
    ar_90_plus DECIMAL(14,2) NOT NULL,
    pct_90_plus DECIMAL(5,2) NOT NULL,
    recovered_amount DECIMAL(14,2) NOT NULL
);

CREATE TABLE audit_logs (
    id INT IDENTITY(1,1) PRIMARY KEY,
    actor_name NVARCHAR(100) NOT NULL,
    actor_role NVARCHAR(40) NOT NULL,
    module NVARCHAR(64) NOT NULL,
    action NVARCHAR(64) NOT NULL,
    entity_ref NVARCHAR(120),
    details NVARCHAR(MAX),
    created_at DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);
