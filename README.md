# Zamp PS-1: Automated Invoice Processing Workflow

An interactive Accounts Payable (AP) invoice triage application built with **Python**, **Streamlit**, **Pydantic**, **pypdf**, and **SQLite**. It extracts fields from invoice PDFs, evaluates business and procurement rules across a four-stage validation pipeline, assigns risk and decision outcomes, and maintains a persistent run history.

## Overview

In Accounts Payable workflows, invoices fail or require human intervention for predictable reasons—such as missing fields, subtotal/tax arithmetic mismatches, duplicate submissions, unapproved vendors, or purchase orders exceeding remaining budget and tolerance limits. This application demonstrates a structured, rule-driven intake and triage pipeline with a live stage view and an audit log of past runs.

## Pipeline Stages & Decision Logic

Each invoice passes through four sequential validation stages:

1. **PDF Parsing**: Extracts text from the uploaded or selected PDF using `pypdf` and computes a SHA-256 file hash. If no readable text layer is found, the workflow routes the item to hold/manual intake (`HOLD_MISSING_DATA`, `HIGH` risk).
2. **Field & Math Check**: Parses key fields (`vendor_name`, `invoice_number`, `invoice_date`, `po_number`, `subtotal`, `tax`, `total_amount`) using deterministic regex rules (with an optional structured OpenAI fallback when `OPENAI_API_KEY` is configured), flags missing required fields, and checks whether `subtotal + tax` matches `total_amount`.
3. **Duplicate & Vendor**: Checks SQLite run history for matching file hashes or invoice numbers (`REJECT_DUPLICATE`, `HIGH` risk) and verifies the vendor against the approved vendor master (`REJECT_UNAPPROVED_VENDOR`, `HIGH` risk).
4. **PO & Tolerance**: Looks up the referenced purchase order in the mock procurement ledger, calculates remaining PO capacity and allowed tolerance, and either auto-approves (`AUTO_APPROVE`, `LOW` risk) or routes for human review (`FLAG_FOR_REVIEW`, `MEDIUM` risk) or follow-up (`HOLD_MISSING_DATA`).

## Project Structure

```text
zamp-ps1/
├── .streamlit/
│   └── config.toml      # Light theme configuration
├── app.py               # Streamlit UI, extraction, rule engine, and SQLite persistence
├── sample_data.py       # Approved vendors, mock PO ledger, and sample PDF generator
├── requirements.txt     # Python dependencies
├── .gitignore           # Excludes local DB, generated PDFs, cache, and env files
└── README.md            # Project documentation