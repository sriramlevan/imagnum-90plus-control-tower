"""Native Excel (.xlsx), CSV, and Printable PDF/HTML Report Exporter."""

from __future__ import annotations

import csv
import html
import io
import zipfile
from typing import Any, Dict, List, Sequence
from xml.sax.saxutils import escape


def _col_name(index: int) -> str:
    """0-based index to Excel column letter (0 -> A, 25 -> Z, 26 -> AA)."""
    name = ""
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        name = chr(65 + rem) + name
    return name


def build_xlsx_bytes(sheets: List[Dict[str, Any]]) -> bytes:
    """
    Build a genuine multi-sheet .xlsx Excel workbook using pure Python OOXML.
    Each item in sheets: {"name": str, "headers": [str], "rows": [[Any]]}
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        content_types = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        wb_sheets = []
        wb_rels = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
            '<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>',
        ]

        for idx, sh in enumerate(sheets, start=1):
            safe_name = escape(str(sh["name"])[:31])
            wb_sheets.append(f'<sheet name="{safe_name}" sheetId="{idx}" r:id="rId{idx}"/>')
            wb_rels.append(
                f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>'
            )
            content_types.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )

            headers: Sequence[str] = sh["headers"]
            rows: Sequence[Sequence[Any]] = sh["rows"]

            # Compute column widths
            widths = [max(len(str(h)) + 4, 12) for h in headers]
            for r in rows[:200]:
                for c_i, val in enumerate(r):
                    if c_i < len(widths):
                        widths[c_i] = min(44, max(widths[c_i], len(str(val or "")) + 3))

            cols_xml = "".join(
                f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
                for i, w in enumerate(widths)
            )

            sheet_xml_parts = [
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
                f'<cols>{cols_xml}</cols>' if cols_xml else "",
                "<sheetData>",
            ]

            # Header row (style s="1" bold indigo fill)
            hdr_cells = []
            for c_i, h in enumerate(headers):
                ref = f"{_col_name(c_i)}1"
                hdr_cells.append(
                    f'<c r="{ref}" t="inlineStr" s="1"><is><t>{escape(str(h))}</t></is></c>'
                )
            sheet_xml_parts.append(f'<row r="1">{"".join(hdr_cells)}</row>')

            for r_i, row_vals in enumerate(rows, start=2):
                cells = []
                for c_i, val in enumerate(row_vals):
                    ref = f"{_col_name(c_i)}{r_i}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cells.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        cells.append(
                            f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val if val is not None else ""))}</t></is></c>'
                        )
                sheet_xml_parts.append(f'<row r="{r_i}">{"".join(cells)}</row>')

            sheet_xml_parts.append("</sheetData></worksheet>")
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", "".join(sheet_xml_parts))

        content_types.append("</Types>")
        wb_rels.append("</Relationships>")

        workbook_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{"".join(wb_sheets)}</sheets>'
            "</workbook>"
        )

        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2">'
            '<font><sz val="10"/><name val="Calibri"/></font>'
            '<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Calibri"/></font>'
            '</fonts>'
            '<fills count="3">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FF1E293B"/></patternFill></fill>'
            '</fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
            '</cellXfs>'
            '</styleSheet>'
        )

        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )

        zf.writestr("[Content_Types].xml", "".join(content_types))
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", "".join(wb_rels))
        zf.writestr("xl/styles.xml", styles_xml)

    return buf.getvalue()


def build_csv_bytes(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return out.getvalue().encode("utf-8-sig")


def build_printable_report_html(
    kpis: Dict[str, Any],
    ai_summary: Dict[str, Any],
    top_clients: List[Dict[str, Any]],
    top_claims: List[Dict[str, Any]],
) -> str:
    """Generate a clean print-to-PDF HTML Executive Control Tower report."""
    client_rows = "".join(
        f"<tr><td>{html.escape(str(c['client_code']))}</td>"
        f"<td>{html.escape(str(c['client_name']))}</td>"
        f"<td>${c['total_ar']:,.2f}</td>"
        f"<td>${c['ar_90_plus']:,.2f}</td>"
        f"<td><strong>{c['pct_90_plus']}%</strong></td>"
        f"<td>${c['gap_to_target']:,.2f}</td></tr>"
        for c in top_clients[:15]
    )
    claim_rows = "".join(
        f"<tr><td>{html.escape(str(c['claim_id']))}</td>"
        f"<td>{html.escape(str(c.get('mrn_chart', '')))}</td>"
        f"<td>{html.escape(str(c.get('cpt_code', '')))}</td>"
        f"<td>{html.escape(str(c['client_name']))}</td>"
        f"<td>{html.escape(str(c['payer']))}</td>"
        f"<td>{c['aging_days']}d</td>"
        f"<td>${c['claim_balance']:,.2f}</td>"
        f"<td>{c['ai_score']}</td>"
        f"<td>{html.escape(str(c['ai_action_code']))}</td></tr>"
        for c in top_claims[:20]
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>iMagnum 90+ AR Control Tower - Executive PDF Report</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; color: #0f172a; margin: 28px; }}
  .header {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 2px solid #1e293b; padding-bottom: 12px; margin-bottom: 20px; }}
  .title {{ font-size: 22px; font-weight: 700; }}
  .subtitle {{ color: #475569; font-size: 13px; }}
  .grid {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-bottom: 22px; }}
  .kpi {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px; background: #f8fafc; }}
  .kpi .lbl {{ font-size: 11px; color: #64748b; text-transform: uppercase; }}
  .kpi .val {{ font-size: 18px; font-weight: 700; margin-top: 4px; }}
  .ai-box {{ background: #eef2ff; border-left: 4px solid #4f46e5; padding: 12px 16px; border-radius: 6px; margin-bottom: 20px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 22px; font-size: 12px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 7px 8px; text-align: left; }}
  th {{ background: #0f172a; color: #fff; }}
  .btn-print {{ background: #4f46e5; color: #fff; border: none; padding: 8px 14px; border-radius: 6px; cursor: pointer; font-weight: 600; }}
  @media print {{ .no-print {{ display: none; }} body {{ margin: 12px; }} }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <div class="title">iMagnum 90+ AR Control Tower — Executive Report</div>
      <div class="subtitle">Target Benchmark: &le; 5.0% 90+ AR Across All Clients | Generated from Live Control Tower</div>
    </div>
    <button class="btn-print no-print" onclick="window.print()">Print / Save as PDF</button>
  </div>
  <div class="grid">
    <div class="kpi"><div class="lbl">Total AR</div><div class="val">${kpis['total_ar']:,.0f}</div></div>
    <div class="kpi"><div class="lbl">Total 90+ AR</div><div class="val">${kpis['total_90_ar']:,.0f}</div></div>
    <div class="kpi"><div class="lbl">90+ Percentage</div><div class="val">{kpis['pct_90_plus']}%</div></div>
    <div class="kpi"><div class="lbl">Recovery %</div><div class="val">{kpis['recovery_pct']}%</div></div>
    <div class="kpi"><div class="lbl">Nearing / Exceeding TFL</div><div class="val">{kpis['nearing_tfl_count']} / {kpis['exceeding_tfl_count']}</div></div>
  </div>
  <div class="ai-box">
    <strong>AI Path-to-5% Executive Projection:</strong> Current 90+ AR is <strong>{ai_summary['pct_90_plus']}%</strong>.
    Clearing <strong>${ai_summary['gap_to_5_dollars']:,.0f}</strong> achieves the &le;5.0% target.
    Executing top 25 AI-prioritized claims recovers an estimated <strong>${ai_summary['top_25_est_recovery']:,.0f}</strong>,
    reducing 90+ AR to <strong>{ai_summary['projected_pct_after_top25']}%</strong>.
  </div>
  <h3>Top Clients Above 5.0% Target</h3>
  <table>
    <thead><tr><th>Code</th><th>Client Name</th><th>Total AR</th><th>90+ AR</th><th>90+ %</th><th>Gap to 5%</th></tr></thead>
    <tbody>{client_rows}</tbody>
  </table>
  <h3>Top AI-Prioritized 90+ Claims</h3>
  <table>
    <thead><tr><th>Visit/Claim #</th><th>MRN / Chart #</th><th>CPT</th><th>Client</th><th>Payer</th><th>Age</th><th>Balance</th><th>AI Score</th><th>Next Action</th></tr></thead>
    <tbody>{claim_rows}</tbody>
  </table>
</body>
</html>"""
