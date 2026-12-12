/**
 * Section Help & Card Calculation Guide for iMagnum 90+ AR Control Tower.
 * Documents exact business logic and card-by-card formulas for all 15 sections.
 */

import { escapeHtml } from "./api.js";

export const SECTION_ORDER = [
  "dashboard",
  "ai_recommendations",
  "leadership",
  "priority_queue",
  "top_payers",
  "high_dollar",
  "no_touch",
  "nearing_tfl",
  "findings",
  "rcas",
  "actions",
  "recoveries",
  "escalations",
  "aging_upload",
  "clients",
  "users",
  "audit",
];

export const SECTION_HELP = {
  dashboard: {
    title: "Executive Dashboard",
    purpose: "Real-time multi-client command view showing enterprise 90+ AR health, recovery yield, TFL exposure, unworked inventory, and AI Path-to-5% recommendations.",
    logic: [
      "All KPI cards and charts dynamically respect the Global Control Tower Filters bar (Client, Payer, Aging Bucket, Inventory Status, Priority, TFL Status, Location, Collector, Status Code, Action Code, and Search).",
      "Base query excludes claims marked Inventory Status = 'Resolved' so closed claims immediately drop out of active AR totals.",
      "High Dollar Claims and No Touch Claims are strictly calculated using Status Code = 'Yet to address' only.",
      "AI Recommendation Engine scores every open 90+, TFL-risk, or high-balance claim from 0–99 across Balance, Aging Days, TFL urgency, and No-Touch decay, then simulates the Top-25 intervention blitz.",
    ],
    cards: [
      {
        name: "Total AR",
        formula: "SUM(Claim Balance) across all open claims matching active filters",
        details: "Sub-badge displays the total count of open claims. Resolved claims are excluded.",
      },
      {
        name: "Total 90+ AR",
        formula: "SUM(Claim Balance) WHERE Aging Days > 90",
        details: "Includes 91-120, 121-180, 181-365, and 365+ aging buckets. Card turns green <=5%, amber <=7.5%, red >7.5%.",
      },
      {
        name: "90+ Percentage",
        formula: "(Total 90+ AR / Total AR) x 100",
        details: "Compared against the enterprise target of <= 5.0%. Sub-label shows exact variance above target.",
      },
      {
        name: "Recovery %",
        formula: "(SUM(Recovered Amount) / SUM(Expected Amount)) x 100",
        details: "Calculated from posted remittances in Recovery Tracker (filtered by selected Client if active). Sub-label shows total realized dollars collected.",
      },
      {
        name: "High Dollar Claims",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address' AND Claim Balance >= Client High Dollar Threshold",
        details: "Only includes unworked claims ('Yet to address') meeting or exceeding each client's configured threshold (default $5,000).",
      },
      {
        name: "No Touch Claims",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address'",
        details: "Counts all open claims still sitting in 'Yet to address' status with no follow-up activity recorded yet.",
      },
      {
        name: "Nearing TFL (<=15 days)",
        formula: "COUNT & SUM(Claim Balance) WHERE 0 <= (TFL Limit - (Today - DOS)) <= 15",
        details: "Automatically derived from DOS, Today's date, and TFL Limit. Splits follow-up vs no follow-up inside the TFL Dashboard.",
      },
      {
        name: "Exceeding TFL (Critical)",
        formula: "COUNT & SUM(Claim Balance) WHERE (TFL Limit - (Today - DOS)) < 0",
        details: "Claims whose DOS has already passed their Payer/Client TFL Limit window (0 days remaining crossed).",
      },
      {
        name: "Open Findings",
        formula: "COUNT(Findings) WHERE Status IN ('Open', 'In Progress', 'Escalated')",
        details: "Counts active RCM audit findings (filtered by selected Client if chosen).",
      },
      {
        name: "Open Actions",
        formula: "COUNT(Actions) WHERE Status IN ('Open', 'In Progress')",
        details: "Counts SLA-tracked corrective tasks awaiting completion in Action Tracker.",
      },
    ],
  },

  ai_recommendations: {
    title: "AI Recommendations",
    purpose: "Dedicated Path-to-5% Intelligence & Prioritized Interventions tab scoring open claims and highlighting exact recovery levers.",
    logic: [
      "Scores every open 90+, TFL-risk, or high-balance claim from 0–99 across Balance, Aging Days, TFL urgency, and No-Touch ('Yet to address') decay.",
      "Simulates how much clearing the Top-25 AI-ranked interventions lowers 90+ AR % toward the <= 5.0% mission target.",
      "Ranks clients above 5.0% by exact dollar gap and provides one-click action buttons to open TFL Rescue, No Touch, High Dollar, or Systemic RCA.",
    ],
    cards: [
      {
        name: "AI Path-to-5% Simulation Strip",
        formula: "Gap = MAX(0, Total 90+ AR - (Total AR x 0.05)); Projected % = ((Total 90+ AR - Top-25 Est. Recovery) / Total AR) x 100",
        details: "Estimates how much clearing the top 25 AI-scored claims lowers portfolio 90+ % toward <= 5.0%.",
      },
      {
        name: "Prioritized Intervention Cards",
        formula: "Groups Path to <5% Target, Timely Filing Risk, No-Touch Bottleneck, Systemic Denial Pattern, and High-Dollar Leverage",
        details: "Each card quantifies exact AR dollar impact and jumps directly to the matching queue.",
      },
    ],
  },

  leadership: {
    title: "Leadership Dashboard",
    purpose: "Portfolio-wide executive compliance matrix across 100+ clients and Operations Manager accountability scorecards.",
    logic: [
      "Evaluates every client's active non-resolved AR portfolio independently against that client's Target 90+ % threshold (default 5.0%).",
      "Assigns compliance tiers: Compliant (<= Target %), Watch (> Target % up to 7.5%), and Critical (> 7.5%).",
      "Aggregates client portfolios by Operations Manager to rank team performance.",
      "Clicking any client name drills directly into the Executive Dashboard pre-filtered to that client.",
    ],
    cards: [
      {
        name: "100+ Client Compliance Status (Donut)",
        formula: "COUNT of clients grouped by Tier: Compliant (<=5%), Watch (5.01%–7.5%), Critical (>7.5%)",
        details: "Shows portfolio-wide client distribution above vs below SLA target.",
      },
      {
        name: "Ops Manager Leaderboard",
        formula: "COUNT(Compliant Clients) / COUNT(Assigned Clients); Ops 90+ AR % = (SUM(Ops 90+ AR) / SUM(Ops Total AR)) x 100",
        details: "Tracks each Ops Manager's portfolio rollup sorted by lowest (best) 90+ AR %.",
      },
      {
        name: "Monthly Enterprise 90+ % Chart",
        formula: "Monthly snapshot series of (Enterprise 90+ AR / Enterprise Total AR) x 100 vs 5.0% reference line",
        details: "Automatically synced whenever aging uploads, claims updates, or batch deletions occur.",
      },
      {
        name: "Client Matrix Columns (Gap to 5%, TFL Risk, No Touch)",
        formula: "Gap to 5% = MAX(0, Client 90+ AR - (Total AR x Target%/100)); No Touch = SUM(Balance WHERE Status='Yet to address')",
        details: "TFL Risk sums claims with Nearing or Exceeding TFL; High Dollar 90+ reflects >= Threshold & 'Yet to address' & >90d.",
      },
    ],
  },

  priority_queue: {
    title: "Priority Work Queue",
    purpose: "Four-bucket operational queue separating active claims into 90+, 61-90, 31-60, and 0-30 aging tabs ordered by balance and AI risk.",
    logic: [
      "All 4 tabs calculate live claim counts and dollar balances from open claims matching Global Control Tower Filters.",
      "90+ Claims tab combines Aging Days > 90 (buckets 91-120, 121-180, 181-365, and 365+).",
      "Inline edits to Worked By, Inv Status, or Action Code immediately save to the database, refresh monthly trends, and log to the Audit Trail.",
      "Multi-Select Routing: check any group of claims (e.g., 10 claims sharing one issue) and click 'Move Selected Claims to Finding Management' to route them to a Team Leader. Routed claims display a 'Moved to Finding' badge across all workqueues.",
      "Marking a claim 'Resolved' removes it from active queues, Executive Dashboard, and Leadership Dashboard.",
    ],
    cards: [
      {
        name: "90+ Claims Tab Badge",
        formula: "COUNT & SUM(Claim Balance) WHERE Aging Days > 90",
        details: "Combined backlog across 91-120, 121-180, 181-365, and 365+ buckets.",
      },
      {
        name: "61-90 Claims Tab Badge",
        formula: "COUNT & SUM(Claim Balance) WHERE Aging Bucket = '61-90'",
        details: "Pre-90 danger zone claims approaching the 90-day cutoff.",
      },
      {
        name: "31-60 Claims Tab Badge",
        formula: "COUNT & SUM(Claim Balance) WHERE Aging Bucket = '31-60'",
        details: "Mid-cycle inventory requiring follow-up before crossing 60 days.",
      },
      {
        name: "0-30 Aging Claims Tab Badge",
        formula: "COUNT & SUM(Claim Balance) WHERE Aging Bucket = '0-30'",
        details: "Freshly billed or recently denied claims in early intervention.",
      },
    ],
  },

  top_payers: {
    title: "Top 10 Insurance Claims",
    purpose: "Bucket-wise ranking of the Top 10 insurance payers by highest total Claim Balance ($) with interactive payer claim drilldown and Finding Management routing.",
    logic: [
      "Segments active claims across All Buckets, 90+, 61-90, 31-60, and 0-30 bucket tabs.",
      "Within the chosen bucket and filters, groups open claims by Payer and ranks the Top 10 Insurance Payers by SUM(Claim Balance) DESC.",
      "Clicking any Top-10 payer row filters the claims grid below to that payer sorted by Claim Balance DESC.",
      "Supports multi-select checkboxes and 'Move Selected Claims to Finding Management' to assign systemic payer issues directly to a Team Leader.",
    ],
    cards: [
      {
        name: "Top 10 Payer Ranking & Share %",
        formula: "Rank ORDER BY SUM(Claim Balance) DESC LIMIT 10; Share % = (Payer Balance / Bucket Total Balance) x 100",
        details: "Shows which 10 insurance companies drive the largest dollar exposure in each aging bucket.",
      },
      {
        name: "Bucket Tabs (All, 90+, 61-90, 31-60, 0-30)",
        formula: "COUNT & SUM(Claim Balance) per aging bucket matching active filters",
        details: "Click any bucket tab to recalculate Top 10 payers strictly for that aging tier.",
      },
      {
        name: "Yet to Address & TFL Risk Columns",
        formula: "Yet to Address = COUNT(Status Code = 'Yet to address'); TFL Risk = COUNT(Nearing OR Exceeding TFL)",
        details: "Highlights unworked exposure and timely filing risk inside each Top-10 insurance payer.",
      },
    ],
  },

  high_dollar: {
    title: "High Dollar Inventory",
    purpose: "Bucket-wise priority inventory highlighting high-balance claims that are still unworked ('Yet to address').",
    logic: [
      "ONLY calculates claims whose Status Code = 'Yet to address' AND Claim Balance >= Client's High Dollar Threshold (default $5,000).",
      "Segmented into bucket-wise tabs (All Buckets, 90+, 61-90, 31-60, 0-30) ordered by highest Claim Balance first.",
      "Changing a claim's Status Code away from 'Yet to address' or marking Inv Status = 'Resolved' immediately clears it from High Dollar Inventory.",
    ],
    cards: [
      {
        name: "All Buckets Tab",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address' AND Balance >= Threshold",
        details: "Total unworked high-dollar exposure across all aging buckets.",
      },
      {
        name: "90+ Claims Tab",
        formula: "COUNT & SUM(Balance) WHERE Status Code = 'Yet to address' AND Balance >= Threshold AND Aging Days > 90",
        details: "Highest-risk unworked high-dollar claims already past 90 days.",
      },
      {
        name: "61-90 / 31-60 / 0-30 Tabs",
        formula: "COUNT & SUM(Balance) WHERE Status Code = 'Yet to address' AND Balance >= Threshold AND Bucket matches tab",
        details: "Prevents high-balance 'Yet to address' claims from rolling into 90+ AR.",
      },
    ],
  },

  no_touch: {
    title: "No Touch Inventory",
    purpose: "Bucket-wise triage queue capturing all open claims with zero follow-up activity ('Yet to address' status code only).",
    logic: [
      "ONLY calculates claims whose Status Code = 'Yet to address' (case-insensitive).",
      "Segmented across All Buckets, 90+, 61-90, 31-60, and 0-30 tabs ordered by oldest Aging Days DESC.",
      "Supports multi-select Bulk Assign to route unworked claims to collectors and set In Progress status, or inline Status Code / Action Code updates.",
      "Once Status Code is updated from 'Yet to address' to a worked status code (or Inv Status = 'Resolved'), the claim leaves No Touch Inventory.",
    ],
    cards: [
      {
        name: "All Buckets Tab",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address'",
        details: "Total unworked portfolio balance awaiting first touch.",
      },
      {
        name: "90+ Claims Tab",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address' AND Aging Days > 90",
        details: "Critical untouched backlog already aged beyond 90 days.",
      },
      {
        name: "61-90 / 31-60 / 0-30 Tabs",
        formula: "COUNT & SUM(Claim Balance) WHERE Status Code = 'Yet to address' AND Aging Bucket matches tab",
        details: "Bucket-wise breakdown of untouched claims for daily analyst allocation.",
      },
    ],
  },

  nearing_tfl: {
    title: "TFL Exceeded and Nearing TFL Dashboard",
    purpose: "Automated Timely Filing Limit (TFL) risk radar separating claims by filing deadline proximity and whether follow-up has happened.",
    logic: [
      "TFL calculations run automatically using DOS, Today's Date, and the TFL Limit column from your upload (default 180d).",
      "Formula: Days Elapsed = Today - DOS; TFL Days Remaining = TFL Limit - Days Elapsed.",
      "Exceeded TFL triggers when TFL Days Remaining < 0. Nearing TFL triggers when 0 <= TFL Days Remaining <= 15 days.",
      "Each tier splits automatically into 'No followup happen' (Status Code = 'Yet to address') vs 'Already followup happen' (any other valid Status Code). Clicking any of the 4 cards filters the table below.",
    ],
    cards: [
      {
        name: "TFL Exceeded (No followup happen)",
        formula: "Days Remaining < 0 AND Status Code = 'Yet to address'",
        details: "Highest severity: claim already crossed TFL Limit and has never been touched.",
      },
      {
        name: "TFL Exceeded (Already followup happen)",
        formula: "Days Remaining < 0 AND Status Code != 'Yet to address'",
        details: "Claim passed TFL Limit, but follow-up / appeal / rework has already occurred.",
      },
      {
        name: "Nearing TFL (No followup happen)",
        formula: "0 <= Days Remaining <= 15 AND Status Code = 'Yet to address'",
        details: "Emergency rescue queue: TFL expires within 15 days and still unworked.",
      },
      {
        name: "Nearing TFL (Already followup happen)",
        formula: "0 <= Days Remaining <= 15 AND Status Code != 'Yet to address'",
        details: "Follow-up started, but TFL window closes within 15 days — verify payer receipt.",
      },
    ],
  },

  findings: {
    title: "Findings Management",
    purpose: "Team Leader governance register for multi-claim issues routed from Priority Workqueues, AI copy-paste email generation, and 7-day weekly reminder tracking.",
    logic: [
      "Routed batches (e.g., 10 claims moved together from a workqueue) are linked under one Finding with Combined AR Impact ($) and an assigned Team Leader.",
      "Multi-Select AI Email (No Auto-Send): check one or more Findings and click 'Generate AI Email' to create an editable Subject & Body ready to copy-paste into Outlook/Gmail.",
      "7-Day Weekly Reminder Cadence: once Email Triggered Date is saved, weekly reminders trigger at 7-day intervals: Week 1 (7d+) = 1st Reminder, Week 2 (14d+) = 2nd Reminder, Week 3 (21d+) = 3rd Reminder, Week 4+ (28d+) = >3rd Reminder.",
      "Clicking 'Mark Completed' updates Status to Completed, stops future weekly reminders, removes the active 'Moved to Finding' tag in workqueues, and drops the count from Executive Dashboard Open Findings.",
    ],
    cards: [
      {
        name: "Stage Filter Pills (Initial / 1st / 2nd / 3rd / >3rd / Completed)",
        formula: "Days Elapsed = Today - Email Triggered Date; Reminder Due WHEN Days Elapsed >= 7 x (Reminder Count + 1)",
        details: "Separates Pending Initial Email, due 1st/2nd/3rd/>3rd weekly reminders, and Completed findings.",
      },
      {
        name: "Linked Claims & Combined AR Impact",
        formula: "AR Impact ($) = SUM(Claim Balance) across all Visit/Claim # items linked in finding_claims",
        details: "Click the Claims badge on any Finding row to view the full list of linked claims.",
      },
      {
        name: "Open Findings KPI (Executive Dashboard)",
        formula: "COUNT(Findings WHERE Status IN ('Open', 'In Progress', 'Escalated'))",
        details: "Completed and Resolved findings are automatically excluded from Open Findings.",
      },
    ],
  },

  rcas: {
    title: "RCA Management",
    purpose: "Structured 5-Why Root Cause Analysis and preventive control tracking linked to Findings and Payers.",
    logic: [
      "Links recurring 90+ denials or workflow breakdowns to a 5-Why summary, Corrective Action Plan, Preventive Control, Owner, and Target Date.",
      "Progression statuses: In Review -> Approved -> Implemented.",
      "Every new RCA or status update records a governance event in Audit Trail.",
    ],
    cards: [
      {
        name: "RCA Lifecycle Metrics",
        formula: "Status tracks governance maturity across In Review, Approved, and Implemented",
        details: "Measures systemic elimination of recurring denial drivers across clients and payers.",
      },
    ],
  },

  actions: {
    title: "Action Tracker",
    purpose: "SLA-driven task board assigning corrective, rebill, coding, or appeal follow-ups with expected dollar recovery.",
    logic: [
      "Captures Action ID, Client, Title, Action Type, Priority, Owner, Due Date, Expected Recovery ($), and Status.",
      "Executive Dashboard 'Open Actions' KPI counts rows where Status is 'Open' or 'In Progress'.",
      "Marking an action Completed clears it from the Open Actions SLA queue.",
    ],
    cards: [
      {
        name: "SLA Action Metrics",
        formula: "Open Actions KPI = COUNT(Actions WHERE Status IN ('Open', 'In Progress'))",
        details: "Expected Recovery ($) represents estimated cash impact when the corrective task closes.",
      },
    ],
  },

  recoveries: {
    title: "Recovery Tracker",
    purpose: "Financial remittance ledger tracking expected vs realized 90+ AR cash collections by channel and collector.",
    logic: [
      "Every posted remittance stores Expected Amount, Recovered Amount, Recovery Channel, Payer, Collector, and Date.",
      "Posting a recovery immediately recalculates the Executive Dashboard 'Recovery %' KPI card and Channel breakdown chart.",
    ],
    cards: [
      {
        name: "Total Recovered Card",
        formula: "SUM(Recovered Amount) across all posted recovery entries",
        details: "Realized cash collected against aged inventory.",
      },
      {
        name: "Expected Recovery Card",
        formula: "SUM(Expected Amount) across all posted recovery entries",
        details: "Target remittance pool expected from submitted appeals, rebills, and escalations.",
      },
      {
        name: "Recovery Yield % Card",
        formula: "(Total Recovered / Expected Recovery) x 100",
        details: "Measures collection efficiency against expected payout (feeds Executive Dashboard Recovery %).",
      },
      {
        name: "Recovery by Channel Bars",
        formula: "SUM(Recovered Amount) GROUP BY Recovery Channel",
        details: "Ranks channels (Electronic Rebill, Payer Appeal Won, Payer Rep Escalation, Retro-Auth Approved, COB Crossover).",
      },
    ],
  },

  escalations: {
    title: "Email Escalation Repository",
    purpose: "Central tracker for all generated AI emails across Claim Escalations and Findings Management (Initial + 1st / 2nd / 3rd / >3rd Weekly Reminders).",
    logic: [
      "Every AI-generated copy-paste email saved in Findings Management (Initial Notice, 1st, 2nd, 3rd, and >3rd Reminders) automatically logs an audit-tracked record here alongside Claim Escalations.",
      "No emails are auto-sent via SMTP: use 'View / Copy' to copy Subject & Body into your email client, then update Status (Logged, Sent, Awaiting Response, Escalated, Resolved, Completed).",
      "SLA Due tracks the 7-day next reminder due date for Finding outreach or payer follow-up SLA.",
    ],
    cards: [
      {
        name: "Unified Email Tracking Columns",
        formula: "Logs Ref/Findings, Client, Payer, Stage/Level, AR at Risk ($), Recipient/Team Leader, and Next/SLA Due",
        details: "Full subject and body remain archived for Audit Trail and one-click re-copying.",
      },
    ],
  },

  aging_upload: {
    title: "Aging Upload & Weekly Comparison",
    purpose: "Weekly CSV/TSV/XLSX ingestion engine with PHI Guard, strict 12-field validation, batch deletion, and Week-over-Week closed claim analytics.",
    logic: [
      "Client Selection Required: You must select a target Client from the dropdown before uploading an aging file; every row's Client Code must match the selected client.",
      "Required 13-Column Template: Visit/Claim #, Client Code, MRN / Chart #, Payer, Location, DOS, CPT, Claim Balance, Aging Days, Aging Bucket, Action Code, Status Code, TFL Limit.",
      "Multi-CPT Rollup: Multiple CPT rows sharing the same Visit/Claim # automatically roll up into 1 unique claim count (summing CPT line balances and joining unique CPT codes).",
      "PHI Guard auto-strips Patient Name, DOB, SSN, Member ID, Address, Phone, Email, Guarantor, and Admit/Discharge Dates (while preserving DOS & MRN / Chart #).",
      "Validation Rules: rejects the file (no partial data saved) with exact row/column errors if unknown headers appear, Aging Bucket mismatches Aging Days (accepts 0-30, 31-60, 61-90, 91-120, 121-180, 181-365, 365+), DOS is invalid/future, Status Code is empty, or Client Code doesn't exist. Client-specific Status Code and Action Code values (including long status notes >80 chars) are accepted as inputted — only 'Yet to address' triggers No Touch, High Dollar, and TFL No-followup logic.",
      "Mistaken Batch Deletion: clicking Delete in Upload Batch History removes claims added solely by that batch (or restores prior snapshot values) and refreshes trends/KPIs.",
    ],
    cards: [
      {
        name: "Closed Claims (90+ Bucket)",
        formula: "COUNT & SUM(Prev Balance) WHERE Prev Aging Days > 90 AND (Claim absent in Current File OR Curr Status='Resolved' OR Curr Balance <= 0)",
        details: "Measures 90+ aged claims successfully paid or closed between the previous and recent file.",
      },
      {
        name: "Closed Claims (<90 Bucket)",
        formula: "COUNT & SUM(Prev Balance) WHERE Prev Aging Days <= 90 AND (Claim absent in Current File OR Curr Status='Resolved' OR Curr Balance <= 0)",
        details: "Measures under-90 claims resolved before aging past 90 days.",
      },
      {
        name: "Total Closed Claims & Net 90+ AR Change",
        formula: "Total Closed = Closed 90+ + Closed <90; Net 90+ AR Change = Current 90+ AR - Previous 90+ AR",
        details: "Negative Net 90+ AR Change indicates net reduction in 90+ AR exposure.",
      },
      {
        name: "New Claims & Rolled into 90+",
        formula: "New = in Current batch only; Rolled into 90+ = Prev Aging Days <= 90 AND Curr Aging Days > 90",
        details: "Highlights fresh inventory inflows and accounts that crossed the 90-day boundary this week.",
      },
    ],
  },

  clients: {
    title: "Client Master",
    purpose: "Enterprise directory governing client SLA thresholds (Target 90+ %, High Dollar Threshold) and leadership ownership.",
    logic: [
      "Supports onboarding unlimited healthcare RCM clients with unique Client Code, Specialty, Region, Ops Manager, Supervisor, Target 90+ %, and High Dollar Threshold.",
      "Editing a client's High Dollar Threshold immediately changes which 'Yet to address' claims qualify in High Dollar Inventory.",
    ],
    cards: [
      {
        name: "Client Directory Metrics",
        formula: "Client 90+ % = (Client Open 90+ AR / Client Open Total AR) x 100",
        details: "Displayed live alongside each client's High Dollar Threshold and Status.",
      },
    ],
  },

  users: {
    title: "User Management",
    purpose: "Role-Based Access Control (RBAC) directory for creating portal logins, resetting passwords, and scoping client access.",
    logic: [
      "Administrator-only module allowing user creation across 5 RBAC roles: Administrator, Operations Manager, Supervisor, AR Analyst, and Leadership.",
      "Passwords are hashed with PBKDF2-HMAC-SHA256; sessions use signed Bearer tokens scoped per browser tab (sessionStorage).",
      "Assigned Clients can be set to ALL or specific client codes from Client Master.",
    ],
    cards: [
      {
        name: "Role Permissions Matrix",
        formula: "Enforced server-side on every API endpoint via require_perm()",
        details: "Admin = Full Access; Ops Mgr = All except User Mgmt; Supervisor = Ops/Uploads/Claims/Escalations; AR Analyst = Queue Edits/Findings/Actions; Leadership = Read-Only + Exports + Audit.",
      },
    ],
  },

  audit: {
    title: "Audit Trail",
    purpose: "Immutable governance ledger capturing authentication, uploads/deletions, claim edits, findings, RCAs, actions, recoveries, and escalations.",
    logic: [
      "Records timestamp, Actor Name, Actor Role, Module, Action Code, Entity Reference, and Event Details automatically on server-side mutations.",
      "Visible to Administrator, Operations Manager, and Leadership roles for compliance verification.",
    ],
    cards: [
      {
        name: "Audit Ledger Columns",
        formula: "Ordered chronologically newest-first (DESC) up to latest 150 events",
        details: "Covers LOGIN_SUCCESS, IMPORT_COMPLETED, UPLOAD_DELETED, CLAIM_UPDATED, BULK_ASSIGN, CLIENT_CREATED, USER_CREATED, and governance updates.",
      },
    ],
  },
};

export function renderInlineSectionHelp(viewKey) {
  const info = SECTION_HELP[viewKey];
  if (!info) return "";
  return `
    <section class="card help-section-card" id="section-help-box" style="margin-top:16px;border-left:4px solid #4f46e5">
      <div class="card-header" style="margin-bottom:0;cursor:pointer" id="toggle-inline-help">
        <div>
          <h3 class="card-title">&#9432; Section Help &amp; Calculation Guide &mdash; ${escapeHtml(info.title)}</h3>
          <div class="card-subtitle">${escapeHtml(info.purpose)}</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <button type="button" class="btn btn-sm btn-outline open-all-help-btn">Browse All Sections</button>
          <button type="button" class="btn btn-sm btn-ghost" id="toggle-inline-help-btn">Show Logic &amp; Card Formulas &#9662;</button>
        </div>
      </div>
      <div id="inline-help-body" class="hidden" style="margin-top:14px;border-top:1px solid #e2e8f0;padding-top:14px">
        <div style="margin-bottom:14px">
          <div style="font-size:12px;font-weight:700;text-transform:uppercase;color:#4f46e5;margin-bottom:6px">Implemented Business Logic</div>
          <ul style="margin:0;padding-left:18px;font-size:12.5px;color:#334155;line-height:1.55">
            ${info.logic.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
          </ul>
        </div>
        <div>
          <div style="font-size:12px;font-weight:700;text-transform:uppercase;color:#0f172a;margin-bottom:8px">Card &amp; Metric Calculation Details</div>
          <div class="help-formula-grid">
            ${info.cards
              .map(
                (c) => `
              <div class="help-formula-card">
                <div class="help-formula-title">${escapeHtml(c.name)}</div>
                <div class="help-formula-code">${escapeHtml(c.formula)}</div>
                <div class="help-formula-desc">${escapeHtml(c.details)}</div>
              </div>`
              )
              .join("")}
          </div>
        </div>
      </div>
    </section>
  `;
}

export function bindInlineHelpEvents(root, openFullModalFn, currentView) {
  const toggleBtn = document.getElementById("toggle-inline-help-btn");
  const headerEl = document.getElementById("toggle-inline-help");
  const bodyEl = document.getElementById("inline-help-body");
  if (headerEl && bodyEl && toggleBtn) {
    headerEl.addEventListener("click", (e) => {
      if (e.target.closest(".open-all-help-btn")) return;
      const isHidden = bodyEl.classList.contains("hidden");
      bodyEl.classList.toggle("hidden", !isHidden);
      toggleBtn.innerHTML = isHidden ? "Hide Logic &amp; Formulas &#9652;" : "Show Logic &amp; Card Formulas &#9662;";
    });
  }
  root.querySelectorAll(".open-all-help-btn").forEach((b) => {
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      openFullModalFn(currentView);
    });
  });
}

export function buildHelpModalHtml(activeView) {
  const target = SECTION_HELP[activeView] ? activeView : "dashboard";
  const renderDetail = (vk) => {
    const info = SECTION_HELP[vk];
    return `
      <div id="help-modal-detail">
        <div style="background:#eff6ff;border:1px solid #bfdbfe;color:#1e3a8a;padding:10px 12px;border-radius:8px;font-size:12.5px;margin-bottom:12px">
          <strong>${escapeHtml(info.title)}:</strong> ${escapeHtml(info.purpose)}
        </div>
        <div style="margin-bottom:14px">
          <div style="font-size:11.5px;font-weight:700;text-transform:uppercase;color:#4f46e5;margin-bottom:6px">Section Logic &amp; Workflow Rules</div>
          <ul style="margin:0;padding-left:18px;font-size:12.5px;color:#334155;line-height:1.55">
            ${info.logic.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}
          </ul>
        </div>
        <div>
          <div style="font-size:11.5px;font-weight:700;text-transform:uppercase;color:#0f172a;margin-bottom:8px">How Each Card &amp; Metric is Calculated</div>
          <div class="help-formula-grid">
            ${info.cards
              .map(
                (c) => `
              <div class="help-formula-card">
                <div class="help-formula-title">${escapeHtml(c.name)}</div>
                <div class="help-formula-code">${escapeHtml(c.formula)}</div>
                <div class="help-formula-desc">${escapeHtml(c.details)}</div>
              </div>`
              )
              .join("")}
          </div>
        </div>
      </div>
    `;
  };

  return `
    <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:14px;border-bottom:1px solid #e2e8f0;padding-bottom:10px">
      ${SECTION_ORDER.map(
        (k) => `
        <button type="button" class="btn btn-sm ${k === target ? "btn-primary" : "btn-outline"} help-sec-tab" data-hsec="${k}">
          ${escapeHtml(SECTION_HELP[k].title)}
        </button>`
      ).join("")}
    </div>
    <div id="help-modal-content-host">${renderDetail(target)}</div>
  `;
}
