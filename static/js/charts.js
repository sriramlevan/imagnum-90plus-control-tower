/** Custom crisp SVG Data Visualizations for Control Tower */
import { escapeHtml, fmtCompactCurrency } from "./api.js";

export function renderAgingBucketChart(buckets) {
  if (!buckets || !buckets.length) return "<div class='card-subtitle'>No aging data in current filter.</div>";
  const maxVal = Math.max(...buckets.map((b) => b.amount), 1);
  const w = 540;
  const h = 215;
  const padL = 24;
  const padB = 34;
  const plotH = h - padB - 24;
  const barW = 48;
  const gap = (w - padL - 20 - barW * buckets.length) / Math.max(buckets.length - 1, 1);

  const bars = buckets
    .map((b, i) => {
      const x = padL + i * (barW + gap);
      const bh = Math.max(4, (b.amount / maxVal) * plotH);
      const y = 20 + plotH - bh;
      const fill = b.is_90_plus
        ? b.bucket === "365+"
          ? "#be123c"
          : b.bucket === "181-365"
          ? "#e11d48"
          : "#f97316"
        : "#3b82f6";
      return `
        <g>
          <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${bh.toFixed(1)}" rx="6" fill="${fill}" opacity="0.92"/>
          <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 6).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="700" fill="#0f172a">${fmtCompactCurrency(b.amount)}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${h - 14}" text-anchor="middle" font-size="11" font-weight="600" fill="${b.is_90_plus ? "#be123c" : "#334155"}">${escapeHtml(b.bucket)}</text>
          <text x="${(x + barW / 2).toFixed(1)}" y="${h - 2}" text-anchor="middle" font-size="10" fill="#64748b">${b.count} clms</text>
        </g>
      `;
    })
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" width="100%" style="max-height:220px;display:block">
      <line x1="${padL - 8}" y1="${20 + plotH}" x2="${w - 8}" y2="${20 + plotH}" stroke="#cbd5e1" stroke-width="1"/>
      ${bars}
    </svg>
  `;
}

export function renderTrendChart(trends) {
  if (!trends || !trends.length) return "<div class='card-subtitle'>No monthly trajectory data.</div>";
  const w = 520;
  const h = 215;
  const padL = 44;
  const padR = 20;
  const padT = 22;
  const padB = 30;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxPct = Math.max(12, ...trends.map((t) => Number(t.pct_90_plus || 0))) + 1;

  const xAt = (i) => padL + (trends.length === 1 ? plotW / 2 : (i / (trends.length - 1)) * plotW);
  const yAt = (pct) => padT + plotH - (pct / maxPct) * plotH;

  const targetY = yAt(5.0);
  const pts = trends.map((t, i) => `${xAt(i).toFixed(1)},${yAt(Number(t.pct_90_plus)).toFixed(1)}`).join(" ");
  const areaPts = `${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${pts} ${xAt(trends.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;

  const dots = trends
    .map((t, i) => {
      const cx = xAt(i);
      const cy = yAt(Number(t.pct_90_plus));
      const color = Number(t.pct_90_plus) <= 5.0 ? "#059669" : "#4f46e5";
      return `
        <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4.5" fill="${color}" stroke="#fff" stroke-width="2"/>
        <text x="${cx.toFixed(1)}" y="${(cy - 9).toFixed(1)}" text-anchor="middle" font-size="11" font-weight="700" fill="#1e293b">${t.pct_90_plus}%</text>
        <text x="${cx.toFixed(1)}" y="${h - 8}" text-anchor="middle" font-size="10.5" fill="#64748b">${escapeHtml(t.month_label)}</text>
      `;
    })
    .join("");

  return `
    <svg viewBox="0 0 ${w} ${h}" width="100%" style="max-height:220px;display:block">
      <defs>
        <linearGradient id="trendFill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#4f46e5" stop-opacity="0.22"/>
          <stop offset="100%" stop-color="#4f46e5" stop-opacity="0.02"/>
        </linearGradient>
      </defs>
      <line x1="${padL}" y1="${targetY.toFixed(1)}" x2="${w - padR}" y2="${targetY.toFixed(1)}" stroke="#059669" stroke-width="1.5" stroke-dasharray="5 4"/>
      <text x="${w - padR}" y="${(targetY - 5).toFixed(1)}" text-anchor="end" font-size="10.5" font-weight="700" fill="#059669">5.0% Target</text>
      <polygon points="${areaPts}" fill="url(#trendFill)"/>
      <polyline fill="none" stroke="#4f46e5" stroke-width="2.6" points="${pts}"/>
      ${dots}
    </svg>
  `;
}

export function renderHorizontalBars(items, labelKey, valueKey, color = "#2563eb") {
  if (!items || !items.length) return "<div class='card-subtitle'>No records in current filter.</div>";
  const top = items.slice(0, 7);
  const maxV = Math.max(...top.map((x) => Number(x[valueKey] || 0)), 1);
  return top
    .map((item) => {
      const val = Number(item[valueKey] || 0);
      const pct = Math.max(4, (val / maxV) * 100);
      return `
        <div style="margin-bottom:10px">
          <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:3px">
            <span style="font-weight:600;color:#1e293b">${escapeHtml(item[labelKey])}</span>
            <span class="num" style="font-weight:700;color:#0f172a">${fmtCompactCurrency(val)}</span>
          </div>
          <div class="progress-track">
            <div class="progress-fill" style="width:${pct.toFixed(1)}%;background:${color}"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

export function renderComplianceDonut(compliant, watch, critical) {
  const total = Math.max(1, compliant + watch + critical);
  const r = 48;
  const c = 2 * Math.PI * r;
  const seg1 = (compliant / total) * c;
  const seg2 = (watch / total) * c;
  const seg3 = (critical / total) * c;
  const rate = ((compliant / total) * 100).toFixed(1);

  return `
    <div style="display:flex;align-items:center;gap:20px;flex-wrap:wrap">
      <svg width="132" height="132" viewBox="0 0 132 132">
        <g transform="rotate(-90 66 66)">
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="#e2e8f0" stroke-width="16"/>
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="#059669" stroke-width="16" stroke-dasharray="${seg1.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="0"/>
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="#d97706" stroke-width="16" stroke-dasharray="${seg2.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="-${seg1.toFixed(1)}"/>
          <circle cx="66" cy="66" r="${r}" fill="none" stroke="#e11d48" stroke-width="16" stroke-dasharray="${seg3.toFixed(1)} ${c.toFixed(1)}" stroke-dashoffset="-${(seg1 + seg2).toFixed(1)}"/>
        </g>
        <text x="66" y="62" text-anchor="middle" font-size="18" font-weight="700" fill="#0f172a">${rate}%</text>
        <text x="66" y="79" text-anchor="middle" font-size="10.5" fill="#64748b">Under 5%</text>
      </svg>
      <div style="display:flex;flex-direction:column;gap:8px;font-size:12.5px">
        <div><span class="badge badge-success">Compliant (&le;5%)</span> <strong class="num">${compliant} clients</strong></div>
        <div><span class="badge badge-warn">Watch (5.01–7.5%)</span> <strong class="num">${watch} clients</strong></div>
        <div><span class="badge badge-danger">Critical (&gt;7.5%)</span> <strong class="num">${critical} clients</strong></div>
      </div>
    </div>
  `;
}
