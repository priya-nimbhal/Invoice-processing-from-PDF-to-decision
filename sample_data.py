import io
import os
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

PROCUREMENT_POS = {
    "PO-8821": {
        "vendor": "Apex Industrial Supply",
        "approved_vendor": True,
        "po_amount": 4200.00,
        "already_billed": 0.00,
        "tolerance_pct": 5.0,
        "status": "OPEN",
    },
    "PO-8825": {
        "vendor": "Northstar Packaging Co.",
        "approved_vendor": True,
        "po_amount": 6000.00,
        "already_billed": 3800.00,
        "tolerance_pct": 3.0,
        "status": "PARTIALLY_BILLED",
    },
    "PO-8830": {
        "vendor": "Keystone Precision Parts",
        "approved_vendor": True,
        "po_amount": 2500.00,
        "already_billed": 0.00,
        "tolerance_pct": 5.0,
        "status": "OPEN",
    },
}

APPROVED_VENDORS = {
    "apex industrial supply",
    "northstar packaging co.",
    "keystone precision parts",
}


def build_sample_pdf_bytes(scenario_key: str) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    _, height = letter

    templates = {
        "happy_path": [
            "TAX INVOICE",
            "Vendor: Apex Industrial Supply",
            "Invoice Number: INV-2026-104",
            "Invoice Date: 2026-11-20",
            "Purchase Order: PO-8821",
            "Line Item 1: Heavy Duty Conveyor Rollers (x20) - $3,800.00",
            "Subtotal: $3,800.00",
            "Tax (10%): $380.00",
            "Total Due: $4,180.00",
        ],
        "split_po": [
            "INVOICE",
            "Vendor: Northstar Packaging Co.",
            "Invoice Number: INV-2026-110",
            "Invoice Date: 2026-11-24",
            "Ref PO: PO-8825",
            "Line Item 1: Corrugated Shipping Cartons Batch B - $2,650.00",
            "Subtotal: $2,650.00",
            "Tax: $0.00",
            "Total Due: $2,650.00",
        ],
        "missing_fields": [
            "VENDOR BILLING STATEMENT",
            "From: Apex Industrial Supply",
            "Invoice Number: INV-2026-209",
            "Date: 2026-11-28",
            "Description: Custom mounting brackets and urgent freight",
            "Note: PO reference pending confirmation from plant manager",
            "Amount: $1,950.00",
        ],
        "variance_breach": [
            "COMMERCIAL INVOICE",
            "Vendor: Keystone Precision Parts",
            "Invoice Number: INV-2026-312",
            "Invoice Date: 2026-11-29",
            "PO Number: PO-8830",
            "Line Item 1: CNC Machined Aluminum Housings - $2,950.00",
            "Subtotal: $2,950.00",
            "Tax: $0.00",
            "Total Due: $2,950.00",
        ],
        "unapproved_vendor": [
            "INVOICE",
            "Vendor: Shadow Ridge Logistics LLC",
            "Invoice Number: INV-2026-405",
            "Invoice Date: 2026-11-30",
            "PO Number: PO-8821",
            "Subtotal: $1,100.00",
            "Tax: $110.00",
            "Total Due: $1,210.00",
        ],
    }

    lines = templates.get(scenario_key, templates["happy_path"])
    y = height - 80
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, y, lines[0])
    y -= 30
    c.setFont("Helvetica", 11)
    for line in lines[1:]:
        c.drawString(72, y, line)
        y -= 22

    c.showPage()
    c.save()
    buf.seek(0)
    return buf.read()


def ensure_sample_pdfs(output_dir: str = "sample_invoices") -> dict[str, str]:
    os.makedirs(output_dir, exist_ok=True)
    mapping = {
        "Happy Path — Clean Auto-Approve (INV-2026-104)": "happy_path",
        "Edge Case 1 — Split PO Over Remaining Balance (INV-2026-110)": "split_po",
        "Edge Case 2 — Missing PO & Incomplete Fields (INV-2026-209)": "missing_fields",
        "Edge Case 3 — Price Drift Over Tolerance (INV-2026-312)": "variance_breach",
        "Edge Case 4 — Unapproved Vendor (INV-2026-405)": "unapproved_vendor",
    }
    paths = {}
    for label, key in mapping.items():
        file_path = os.path.join(output_dir, f"{key}.pdf")
        with open(file_path, "wb") as f:
            f.write(build_sample_pdf_bytes(key))
        paths[label] = file_path
    return paths