import hashlib
import html
import io
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

import streamlit as st
from pydantic import BaseModel
from pypdf import PdfReader

from sample_data import APPROVED_VENDORS, PROCUREMENT_POS, ensure_sample_pdfs

DB_PATH = "ap_runs.db"


class ExtractedInvoice(BaseModel):
    vendor_name: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    po_number: str | None = None
    subtotal: float | None = None
    tax: float | None = None
    total_amount: float | None = None
    extraction_mode: str = "rule_fallback"


def init_db() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS invoice_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            file_name TEXT NOT NULL,
            file_hash TEXT NOT NULL,
            invoice_number TEXT,
            po_number TEXT,
            total_amount REAL,
            decision TEXT NOT NULL,
            risk_level TEXT NOT NULL,
            summary TEXT NOT NULL,
            stages_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    conn.close()


def clear_runs() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DELETE FROM invoice_runs")
    conn.commit()
    conn.close()


def save_run(record: dict[str, Any]) -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO invoice_runs (
            created_at, file_name, file_hash, invoice_number, po_number,
            total_amount, decision, risk_level, summary, stages_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record["created_at"],
            record["file_name"],
            record["file_hash"],
            record["invoice_number"],
            record["po_number"],
            record["total_amount"],
            record["decision"],
            record["risk_level"],
            record["summary"],
            json.dumps(record["stages"]),
        ),
    )
    conn.commit()
    conn.close()


def fetch_runs() -> list[dict[str, Any]]:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute("SELECT * FROM invoice_runs ORDER BY id DESC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def check_duplicate(file_hash: str, invoice_number: str | None) -> dict[str, Any] | None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    if invoice_number:
        cur.execute(
            """
            SELECT id, created_at, file_name, invoice_number, decision
            FROM invoice_runs
            WHERE file_hash = ? OR invoice_number = ?
            ORDER BY id DESC LIMIT 1
            """,
            (file_hash, invoice_number),
        )
    else:
        cur.execute(
            """
            SELECT id, created_at, file_name, invoice_number, decision
            FROM invoice_runs
            WHERE file_hash = ?
            ORDER BY id DESC LIMIT 1
            """,
            (file_hash,),
        )
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def extract_pdf_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    chunks = []
    for page in reader.pages:
        txt = page.extract_text() or ""
        if txt.strip():
            chunks.append(txt.strip())
    return "\n".join(chunks).strip()


def _parse_money(text: str, patterns: list[str]) -> float | None:
    for pat in patterns:
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            cleaned = m.group(1).replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                continue
    return None


def extract_invoice_fields(raw_text: str) -> ExtractedInvoice:
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if api_key:
        try:
            from openai import OpenAI

            client = OpenAI(api_key=api_key)
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                temperature=0,
                response_format={"type": "json_object"},
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Extract invoice fields as JSON with keys: "
                            "vendor_name, invoice_number, invoice_date, po_number, "
                            "subtotal, tax, total_amount. Use null if missing."
                        ),
                    },
                    {"role": "user", "content": raw_text[:4000]},
                ],
            )
            data = json.loads(resp.choices[0].message.content or "{}")
            po_val = data.get("po_number")
            return ExtractedInvoice(
                vendor_name=data.get("vendor_name"),
                invoice_number=data.get("invoice_number"),
                invoice_date=data.get("invoice_date"),
                po_number=po_val.strip().upper() if isinstance(po_val, str) and po_val.strip() else None,
                subtotal=data.get("subtotal"),
                tax=data.get("tax"),
                total_amount=data.get("total_amount"),
                extraction_mode="llm_structured",
            )
        except Exception:
            pass

    vendor_match = re.search(r"(?:Vendor|From):\s*([^\n]+)", raw_text, flags=re.IGNORECASE)
    inv_match = re.search(r"Invoice\s*(?:Number|#):\s*([A-Z0-9\-]+)", raw_text, flags=re.IGNORECASE)
    date_match = re.search(r"(?:Invoice\s*Date|Date):\s*([0-9\-/]+)", raw_text, flags=re.IGNORECASE)
    po_match = re.search(
        r"(?:Purchase\s*Order|Ref\s*PO|PO\s*Number|PO):\s*(PO-[0-9]+)",
        raw_text,
        flags=re.IGNORECASE,
    )

    subtotal = _parse_money(raw_text, [r"Subtotal:\s*\$?([0-9,]+\.[0-9]{2})"])
    tax = _parse_money(raw_text, [r"Tax[^:]*:\s*\$?([0-9,]+\.[0-9]{2})"])
    total = _parse_money(
        raw_text,
        [
            r"Total\s*Due:\s*\$?([0-9,]+\.[0-9]{2})",
            r"Total:\s*\$?([0-9,]+\.[0-9]{2})",
            r"Amount:\s*\$?([0-9,]+\.[0-9]{2})",
        ],
    )

    return ExtractedInvoice(
        vendor_name=vendor_match.group(1).strip() if vendor_match else None,
        invoice_number=inv_match.group(1).strip() if inv_match else None,
        invoice_date=date_match.group(1).strip() if date_match else None,
        po_number=po_match.group(1).strip().upper() if po_match else None,
        subtotal=subtotal,
        tax=tax,
        total_amount=total,
        extraction_mode="deterministic_parser",
    )


def evaluate_invoice(file_hash: str, raw_text: str, extracted: ExtractedInvoice) -> dict[str, Any]:
    stages: list[dict[str, str]] = [
        {"stage": "1. PDF Parsing", "status": "WAITING", "detail": "Waiting to run."},
        {"stage": "2. Field & Math Check", "status": "WAITING", "detail": "Waiting to run."},
        {"stage": "3. Duplicate & Vendor", "status": "WAITING", "detail": "Waiting to run."},
        {"stage": "4. PO & Tolerance", "status": "WAITING", "detail": "Waiting to run."},
    ]

    if not raw_text:
        stages[0] = {
            "stage": "1. PDF Parsing",
            "status": "FAILED",
            "detail": "No text layer found. Needs OCR or manual intake.",
        }
        return {
            "decision": "HOLD_MISSING_DATA",
            "risk_level": "HIGH",
            "summary": "Unable to read text from PDF; routed to manual/OCR queue.",
            "stages": stages,
        }

    stages[0] = {
        "stage": "1. PDF Parsing",
        "status": "PASSED",
        "detail": f"Read {len(raw_text)} characters from PDF.",
    }

    missing_fields = []
    if not extracted.vendor_name:
        missing_fields.append("vendor_name")
    if not extracted.invoice_number:
        missing_fields.append("invoice_number")
    if extracted.total_amount is None:
        missing_fields.append("total_amount")
    if not extracted.po_number:
        missing_fields.append("po_number")

    math_note = ""
    if extracted.subtotal is not None and extracted.tax is not None and extracted.total_amount is not None:
        expected_total = round(extracted.subtotal + extracted.tax, 2)
        if abs(expected_total - extracted.total_amount) > 0.02:
            math_note = (
                f"Subtotal (${extracted.subtotal:,.2f}) + tax (${extracted.tax:,.2f}) "
                f"= ${expected_total:,.2f} vs ${extracted.total_amount:,.2f}."
            )

    stages[1] = {
        "stage": "2. Field & Math Check",
        "status": "WARNING" if (missing_fields or math_note) else "PASSED",
        "detail": (
            (f"Missing: {', '.join(missing_fields)}. " if missing_fields else "Core fields extracted. ")
            + (math_note if math_note else "Totals check out.")
        ),
    }

    dup = check_duplicate(file_hash, extracted.invoice_number)
    if dup:
        stages[2] = {
            "stage": "3. Duplicate & Vendor",
            "status": "BLOCKED",
            "detail": f"Duplicate of Run #{dup['id']} ({dup['invoice_number']}).",
        }
        return {
            "decision": "REJECT_DUPLICATE",
            "risk_level": "HIGH",
            "summary": f"Duplicate invoice blocked: matches Run #{dup['id']} ({dup['invoice_number']}).",
            "stages": stages,
        }

    vendor_norm = (extracted.vendor_name or "").strip().lower()
    if vendor_norm and vendor_norm not in APPROVED_VENDORS:
        stages[2] = {
            "stage": "3. Duplicate & Vendor",
            "status": "BLOCKED",
            "detail": f"'{extracted.vendor_name}' not in approved vendors.",
        }
        return {
            "decision": "REJECT_UNAPPROVED_VENDOR",
            "risk_level": "HIGH",
            "summary": f"Rejected: '{extracted.vendor_name}' is not an approved vendor.",
            "stages": stages,
        }

    stages[2] = {
        "stage": "3. Duplicate & Vendor",
        "status": "PASSED",
        "detail": "Not a duplicate; vendor check clear.",
    }

    if not extracted.po_number or extracted.total_amount is None:
        stages[3] = {
            "stage": "4. PO & Tolerance",
            "status": "HELD",
            "detail": "Missing PO number or total to verify balance.",
        }
        return {
            "decision": "HOLD_MISSING_DATA",
            "risk_level": "MEDIUM",
            "summary": f"Held for AP follow-up: missing {', '.join(missing_fields)}.",
            "stages": stages,
        }

    po = PROCUREMENT_POS.get(extracted.po_number)
    if not po:
        stages[3] = {
            "stage": "4. PO & Tolerance",
            "status": "FLAGGED",
            "detail": f"{extracted.po_number} not found in PO ledger.",
        }
        return {
            "decision": "FLAG_FOR_REVIEW",
            "risk_level": "MEDIUM",
            "summary": f"Flagged: PO {extracted.po_number} not found in active ledger.",
            "stages": stages,
        }

    remaining_budget = round(po["po_amount"] - po["already_billed"], 2)
    max_allowed = round(remaining_budget * (1 + po["tolerance_pct"] / 100.0), 2)

    if extracted.total_amount > max_allowed or math_note:
        overage = round(extracted.total_amount - remaining_budget, 2)
        stages[3] = {
            "stage": "4. PO & Tolerance",
            "status": "FLAGGED",
            "detail": f"Rem ${remaining_budget:,.2f} | Max ${max_allowed:,.2f} | Var ${overage:+,.2f}.",
        }
        return {
            "decision": "FLAG_FOR_REVIEW",
            "risk_level": "MEDIUM",
            "summary": (
                f"Flagged on {extracted.po_number}: ${extracted.total_amount:,.2f} exceeds "
                f"${max_allowed:,.2f} limit (incl. {po['tolerance_pct']}% tolerance)."
            ),
            "stages": stages,
        }

    stages[3] = {
        "stage": "4. PO & Tolerance",
        "status": "PASSED",
        "detail": f"{extracted.po_number} within ${max_allowed:,.2f} limit.",
    }

    return {
        "decision": "AUTO_APPROVE",
        "risk_level": "LOW",
        "summary": (
            f"Auto-approved {extracted.invoice_number} on {extracted.po_number} "
            f"(${extracted.total_amount:,.2f} within ${max_allowed:,.2f} limit)."
        ),
        "stages": stages,
    }


def inject_styles() -> None:
    st.markdown(
        """
        <style>
        @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700;800&display=swap');

        :root {
            --ink: #352d4d;
            --muted: #6c637e;
            --lavender: #8170b5;
            --lavender-dark: #69589d;
            --line: #e2d9ed;
        }

        html, body, [class*="css"] {
            font-family: 'DM Sans', sans-serif;
        }
        .stApp, [data-testid="stAppViewContainer"], [data-testid="stMain"], [data-testid="stHeader"] {
            background: linear-gradient(135deg, #faf8fd 0%, #f8f5fb 52%, #f7faf8 100%) !important;
            color: var(--ink) !important;
        }
        [data-testid="stToolbar"] { right: 1rem; }
        .block-container {
            max-width: 1440px;
            padding-top: 2rem;
            padding-bottom: 3rem;
            padding-left: 2.4rem;
            padding-right: 2.4rem;
        }
        h1, h2, h3, h4, p, label, .stMarkdown, [data-testid="stMetricLabel"] {
            color: var(--ink) !important;
        }
        h1 { font-weight: 800 !important; letter-spacing: -1.2px; }
        h2, h3 { font-weight: 750 !important; letter-spacing: -.4px; }
        p, li, label { line-height: 1.55; }
        [data-testid="stCaptionContainer"] p { color: var(--muted) !important; }

        section[data-testid="stSidebar"] {
            background: linear-gradient(180deg, #eee9f8 0%, #f5edf5 55%, #edf5f0 100%) !important;
            border-right: 1px solid #e5ddef;
        }
        section[data-testid="stSidebar"] > div { padding-top: 2rem; }
        section[data-testid="stSidebar"] * { color: var(--ink) !important; }
        section[data-testid="stSidebar"] h2 {
            font-size: 1.45rem !important;
            line-height: 1.2;
        }
        section[data-testid="stSidebar"] [data-testid="stMetric"] {
            background: #ffffff !important;
            border: 1px solid #dfd5ee;
            padding: 14px 16px;
            border-radius: 16px;
        }
        section[data-testid="stSidebar"] [data-testid="stMetricValue"] {
            color: var(--lavender-dark) !important;
            font-weight: 800;
        }
        section[data-testid="stSidebar"] .stRadio label {
            font-weight: 600;
        }

        .hero-banner {
            background: linear-gradient(112deg, #eee7f8 0%, #f9eaf1 55%, #e9f3ed 100%);
            border: 1px solid #e2d8ef;
            border-radius: 24px;
            padding: 30px 34px;
            margin: 0 0 25px 0;
            box-shadow: 0 10px 30px rgba(79, 62, 105, .07);
        }
        .hero-eyebrow {
            color: #6b589c !important;
            text-transform: uppercase;
            letter-spacing: 1.8px;
            font-size: .76rem;
            font-weight: 800;
            margin-bottom: 8px;
        }
        .hero-title {
            font-size: clamp(1.65rem, 3vw, 2.45rem);
            line-height: 1.18;
            font-weight: 800;
            color: #352d4d !important;
            margin: 0 0 10px 0;
            overflow-wrap: anywhere;
        }
        .hero-sub {
            max-width: 850px;
            font-size: 1rem;
            line-height: 1.65;
            color: #554c68 !important;
            margin: 0;
        }
        .section-kicker {
            color: #77659c !important;
            font-size: .76rem;
            font-weight: 800;
            letter-spacing: 1.4px;
            text-transform: uppercase;
            margin-bottom: 4px;
        }

        div[data-testid="stVerticalBlockBorderWrapper"] {
            background: #ffffff !important;
            border: 1px solid var(--line) !important;
            border-radius: 20px !important;
            box-shadow: 0 5px 18px rgba(62, 48, 86, .05) !important;
        }
        [data-testid="stFileUploader"] section {
            background: #f9f6fc !important;
            border: 1.5px dashed #b7a8d4 !important;
            border-radius: 16px !important;
            padding: 14px !important;
        }
        [data-testid="stFileUploader"] section,
        [data-testid="stFileUploader"] section * {
            color: #352d4d !important;
        }
        [data-testid="stFileUploader"] small { color: #6c637e !important; }
        [data-testid="stFileUploader"] button {
            background: #ece5f7 !important;
            color: #3f325e !important;
            border: 1px solid #d4c8e7 !important;
            border-radius: 10px !important;
        }

        div[data-baseweb="select"] > div,
        div[data-baseweb="input"] > div,
        div[data-baseweb="textarea"] > div {
            background: #ffffff !important;
            border: 1px solid #d5cbe4 !important;
            border-radius: 11px !important;
            min-height: 44px;
        }
        div[data-baseweb="select"] span,
        div[data-baseweb="select"] svg,
        div[data-baseweb="input"] input,
        div[data-baseweb="textarea"] textarea,
        [data-baseweb="popover"] * {
            color: #352d4d !important;
            fill: #352d4d !important;
        }
        ul[data-baseweb="menu"], li[role="option"] {
            background: #ffffff !important;
            color: #352d4d !important;
        }

        .stButton > button, .stDownloadButton > button {
            min-height: 44px;
            border-radius: 12px !important;
            font-weight: 700 !important;
            border: 1px solid #d5cbe4 !important;
            background: #ece5f7 !important;
            color: #3a2e59 !important;
            transition: all .18s ease;
        }
        .stButton > button:hover, .stDownloadButton > button:hover {
            border-color: #9e8cc2 !important;
            background: #e1d6f2 !important;
            color: #2c2147 !important;
            transform: translateY(-1px);
        }
        .stButton > button[kind="primary"] {
            background: linear-gradient(100deg, #7764ad, #916e9c) !important;
            border: 0 !important;
            color: #ffffff !important;
            box-shadow: 0 6px 14px rgba(119, 98, 159, .22);
        }
        .stButton > button[kind="primary"]:hover {
            background: linear-gradient(100deg, #65529c, #7f5c8a) !important;
            color: #ffffff !important;
        }

        .soft-note {
            background: #f1ecf9;
            border: 1px solid #d8cde9;
            border-left: 4px solid #8170b5;
            border-radius: 12px;
            padding: 12px 16px;
            margin: 12px 0;
            color: #352d4d !important;
            font-size: 0.92rem;
            font-weight: 500;
        }
        .decision-banner {
            border-radius: 16px;
            padding: 16px 20px;
            margin: 10px 0 14px 0;
            font-size: 0.96rem;
            line-height: 1.5;
        }
        .decision-pass {
            background: #e3f2e8;
            border: 1px solid #9fd4b3;
            border-left: 5px solid #3c7a56;
            color: #1e462e !important;
        }
        .decision-warn {
            background: #fcf0d4;
            border: 1px solid #ebd08d;
            border-left: 5px solid #b58325;
            color: #5c400e !important;
        }
        .decision-bad {
            background: #fce3e8;
            border: 1px solid #eba9b6;
            border-left: 5px solid #a83e56;
            color: #631e2e !important;
        }

        .stage-card {
            height: 100%;
            min-height: 174px;
            box-sizing: border-box;
            background: #ffffff;
            border: 1px solid #e2d9ed;
            border-radius: 17px;
            padding: 19px;
            box-shadow: 0 5px 16px rgba(62, 48, 86, .045);
            overflow-wrap: anywhere;
        }
        .stage-card.stage-green { border-top: 4px solid #6fa686; }
        .stage-card.stage-yellow { border-top: 4px solid #cfa54a; }
        .stage-card.stage-red { border-top: 4px solid #c97286; }
        .stage-card.stage-purple { border-top: 4px solid #8c78b8; }
        .stage-title {
            font-weight: 750;
            font-size: 1rem;
            line-height: 1.4;
            color: #352d4d !important;
            margin-bottom: 12px;
        }
        .stage-detail {
            font-size: .88rem;
            line-height: 1.55;
            color: #554c68 !important;
            margin-top: 2px;
        }
        .status-pill {
            display: inline-block;
            border-radius: 999px;
            padding: 4px 10px;
            margin-bottom: 10px;
            font-size: .72rem;
            font-weight: 800;
            letter-spacing: .45px;
        }
        .badge-pass { background: #dcf0e4; color: #26593b !important; }
        .badge-warn { background: #faeccb; color: #755318 !important; }
        .badge-bad { background: #fadce2; color: #85384b !important; }
        .badge-ready { background: #eae3f7; color: #54437a !important; }

        .table-wrap {
            width: 100%;
            overflow-x: auto;
            background: #ffffff;
            border: 1px solid #dfd5ee;
            border-radius: 16px;
            box-shadow: 0 5px 18px rgba(62, 48, 86, .05);
        }
        table.ap-table {
            width: 100%;
            border-collapse: collapse;
            font-size: 0.9rem;
            color: #352d4d;
        }
        table.ap-table thead th {
            background: #efe9f8;
            color: #352d4d;
            font-weight: 700;
            text-align: left;
            padding: 12px 14px;
            border-bottom: 1px solid #d9cde8;
            white-space: nowrap;
        }
        table.ap-table tbody td {
            padding: 11px 14px;
            border-bottom: 1px solid #eee8f5;
            color: #352d4d;
            vertical-align: top;
        }
        table.ap-table tbody tr:nth-child(even) td {
            background: #faf8fd;
        }
        table.ap-table tbody tr:last-child td {
            border-bottom: none;
        }

        [data-testid="stExpander"],
        [data-testid="stExpander"] details,
        [data-testid="stExpander"] details > summary,
        [data-testid="stExpander"] details > div,
        [data-testid="stJson"],
        pre, code {
            background: #f5f1fb !important;
            color: #352d4d !important;
            border-color: #dfd5ee !important;
        }
        [data-testid="stExpander"] {
            border: 1px solid #dfd5ee !important;
            border-radius: 14px !important;
        }
        hr { border-color: #e7e0ef !important; }

        @media (max-width: 900px) {
            .block-container { padding-left: 1rem; padding-right: 1rem; }
            .hero-banner { padding: 23px; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_html_table(headers: list[str], rows: list[list[str]]) -> None:
    th_html = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
    body_parts = []
    for row in rows:
        tds = "".join(f"<td>{html.escape(cell)}</td>" for cell in row)
        body_parts.append(f"<tr>{tds}</tr>")
    st.markdown(
        f"""
        <div class="table-wrap">
            <table class="ap-table">
                <thead><tr>{th_html}</tr></thead>
                <tbody>{''.join(body_parts)}</tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_runs_table(runs: list[dict[str, Any]]) -> None:
    if not runs:
        st.markdown(
            '<div class="soft-note">No runs recorded yet. Process an invoice to see it appear here.</div>',
            unsafe_allow_html=True,
        )
        return

    headers = [
        "Run #",
        "Timestamp (UTC)",
        "File",
        "Invoice #",
        "PO #",
        "Total ($)",
        "Decision",
        "Risk",
        "Summary",
    ]
    rows = [
        [
            str(r["id"]),
            str(r["created_at"]),
            str(r["file_name"]),
            str(r["invoice_number"] or "—"),
            str(r["po_number"] or "—"),
            f"{r['total_amount']:,.2f}" if r["total_amount"] is not None else "—",
            str(r["decision"]).replace("_", " ").title(),
            str(r["risk_level"]).title(),
            str(r["summary"]),
        ]
        for r in runs
    ]
    render_html_table(headers, rows)


def render_po_ledger() -> None:
    headers = ["PO #", "Vendor", "PO Amount ($)", "Billed ($)", "Remaining ($)", "Tolerance"]
    rows = [
        [
            str(po_id),
            str(info["vendor"]),
            f"{info['po_amount']:,.2f}",
            f"{info['already_billed']:,.2f}",
            f"{info['po_amount'] - info['already_billed']:,.2f}",
            f"{info['tolerance_pct']:.1f}%",
        ]
        for po_id, info in PROCUREMENT_POS.items()
    ]
    render_html_table(headers, rows)


def main() -> None:
    st.set_page_config(
        page_title="Zamp PS-1 | Invoice Processing",
        page_icon="📄",
        layout="wide",
        initial_sidebar_state="expanded",
    )
    init_db()
    inject_styles()
    sample_paths = ensure_sample_pdfs()
    runs = fetch_runs()

    if "last_run" not in st.session_state:
        st.session_state.last_run = None

    with st.sidebar:
        st.markdown("## ✦ Zamp PS-1")
        st.caption("INVOICE PROCESSING AGENT")
        st.markdown("---")
        nav = st.radio(
            "NAVIGATION",
            ["Workflow Runner", "Past Runs & PO Ledger"],
            label_visibility="visible",
        )
        st.markdown("---")
        st.metric("Total workflow runs", len(runs))
        st.caption("Process, validate and track invoice activity.")
        if st.button("↻  Reset Run History", use_container_width=True):
            clear_runs()
            st.session_state.last_run = None
            st.rerun()

    st.markdown(
        """
        <div class="hero-banner">
            <div class="hero-eyebrow">Zamp · Accounts Payable Automation</div>
            <div class="hero-title">Invoice Processing Workflow</div>
            <p class="hero-sub">
                Upload an invoice and let the workflow extract key details, verify vendors,
                detect duplicates, and validate purchase-order balances and tolerances.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    if nav == "Past Runs & PO Ledger":
        st.markdown('<div class="section-kicker">ACTIVITY OVERVIEW</div>', unsafe_allow_html=True)
        st.header("Past Runs Dashboard")
        st.caption("Review previous invoice decisions and their audit summaries.")
        render_runs_table(runs)
        st.markdown("---")
        st.markdown('<div class="section-kicker">PROCUREMENT</div>', unsafe_allow_html=True)
        st.header("Purchase Order Ledger")
        st.caption("Current purchase-order values, billed amounts and remaining balances.")
        render_po_ledger()
        return

    st.markdown('<div class="section-kicker">START A NEW CHECK</div>', unsafe_allow_html=True)
    st.header("Invoice intake")
    st.caption("Choose a sample scenario or upload your own invoice PDF.")

    with st.container(border=True):
        left, right = st.columns([1, 1], gap="large")
        with left:
            chosen_label = st.selectbox("Select test scenario", list(sample_paths.keys()))
            with open(sample_paths[chosen_label], "rb") as f:
                sample_bytes = f.read()
            sample_name = os.path.basename(sample_paths[chosen_label])
            st.download_button(
                "↓  Download sample PDF",
                data=sample_bytes,
                file_name=sample_name,
                mime="application/pdf",
                use_container_width=True,
            )
        with right:
            uploaded = st.file_uploader(
                "Upload custom invoice PDF",
                type=["pdf"],
                help="Upload a text-based PDF invoice. Scanned PDFs may require OCR.",
            )

        if uploaded is not None:
            active_bytes = uploaded.getvalue()
            active_name = uploaded.name
            st.markdown(
                f'<div class="soft-note">Ready to process: <strong>{html.escape(active_name)}</strong></div>',
                unsafe_allow_html=True,
            )
        else:
            active_bytes = sample_bytes
            active_name = sample_name
            st.markdown(
                f'<div class="soft-note">Using sample scenario: <strong>{html.escape(chosen_label)}</strong></div>',
                unsafe_allow_html=True,
            )

        run_clicked = st.button(
            "✦  Run automated workflow",
            type="primary",
            use_container_width=True,
        )

    if run_clicked and active_bytes is not None:
        with st.spinner("Extracting invoice details and running validation checks..."):
            file_hash = hashlib.sha256(active_bytes).hexdigest()
            raw_text = extract_pdf_text(active_bytes)
            extracted = extract_invoice_fields(raw_text)
            outcome = evaluate_invoice(file_hash, raw_text, extracted)

            save_run(
                {
                    "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                    "file_name": active_name,
                    "file_hash": file_hash,
                    "invoice_number": extracted.invoice_number,
                    "po_number": extracted.po_number,
                    "total_amount": extracted.total_amount,
                    "decision": outcome["decision"],
                    "risk_level": outcome["risk_level"],
                    "summary": outcome["summary"],
                    "stages": outcome["stages"],
                }
            )
            runs = fetch_runs()
            st.session_state.last_run = {
                "outcome": outcome,
                "extracted": extracted.model_dump(),
            }
        st.toast("Workflow completed.", icon="✅")

    default_stages = [
        {"stage": "1. PDF Parsing", "status": "READY", "detail": "Extracts readable text from the invoice PDF."},
        {"stage": "2. Field & Math Check", "status": "READY", "detail": "Checks required invoice fields and verifies totals."},
        {"stage": "3. Duplicate & Vendor", "status": "READY", "detail": "Checks for duplicate invoices and approved vendors."},
        {"stage": "4. PO & Tolerance", "status": "READY", "detail": "Validates the PO balance and allowed tolerance."},
    ]

    last_run = st.session_state.last_run
    stages_to_show = last_run["outcome"]["stages"] if last_run else default_stages

    st.markdown("---")
    st.markdown('<div class="section-kicker">VALIDATION PIPELINE</div>', unsafe_allow_html=True)
    st.header("Workflow stages")
    st.caption("Each stage checks a different part of the invoice before a decision is made.")

    stage_cols = st.columns(2, gap="medium")
    for idx, stage in enumerate(stages_to_show):
        status = stage["status"]
        if status == "PASSED":
            badge_cls, card_cls = "badge-pass", "stage-green"
        elif status in {"BLOCKED", "FAILED"}:
            badge_cls, card_cls = "badge-bad", "stage-red"
        elif status == "READY":
            badge_cls, card_cls = "badge-ready", "stage-purple"
        else:
            badge_cls, card_cls = "badge-warn", "stage-yellow"

        with stage_cols[idx % 2]:
            st.markdown(
                f"""
                <div class="stage-card {card_cls}">
                    <div class="stage-title">{html.escape(stage['stage'])}</div>
                    <span class="status-pill {badge_cls}">{html.escape(status)}</span>
                    <div class="stage-detail">{html.escape(stage['detail'])}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )

    if last_run:
        st.markdown("---")
        st.markdown('<div class="section-kicker">WORKFLOW RESULT</div>', unsafe_allow_html=True)
        st.header("Processing decision")
        decision = last_run["outcome"]["decision"]
        risk = last_run["outcome"]["risk_level"]
        summary = last_run["outcome"]["summary"]

        if decision == "AUTO_APPROVE":
            banner_cls = "decision-pass"
        elif decision.startswith("REJECT"):
            banner_cls = "decision-bad"
        else:
            banner_cls = "decision-warn"

        st.markdown(
            f"""
            <div class="decision-banner {banner_cls}">
                <strong>Decision:</strong> <code>{html.escape(decision)}</code>
                &nbsp;|&nbsp;
                <strong>Risk:</strong> <code>{html.escape(risk)}</code>
                <br/>
                <span style="margin-top:6px;display:inline-block;">{html.escape(summary)}</span>
            </div>
            """,
            unsafe_allow_html=True,
        )

        with st.expander("View extracted invoice fields"):
            st.json(last_run["extracted"])

    st.markdown("---")
    st.markdown('<div class="section-kicker">AUDIT LOG</div>', unsafe_allow_html=True)
    st.header("Recent workflow runs")
    st.caption("A record of invoices processed in this session and earlier sessions.")
    render_runs_table(runs)


if __name__ == "__main__":
    main()