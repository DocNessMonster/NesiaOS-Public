"""Import and validate property maintenance invoices."""

import hashlib
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB = ROOT / "local_data" / "maintenance" / "maintenance.sqlite"


def parse_pdf(path):
    import pdfplumber

    path = Path(path)

    with pdfplumber.open(path) as pdf:
        text = "\n".join(
            page.extract_text() or "" for page in pdf.pages
        )

    text = re.sub(r"\s+", " ", text).strip()

    def find(pattern):
        match = re.search(pattern, text, re.IGNORECASE)
        if not match:
            raise ValueError(f"Required invoice field missing: {pattern}")
        return match.group(1)

    def iso_date(value):
        return datetime.strptime(value, "%m/%d/%Y").date().isoformat()

    def amount(label):
        return Decimal(
            find(label + r"\s*\$([\d,]+\.\d{2})").replace(",", "")
        )

    if not re.search(r"Preventive Pest Control", text, re.IGNORECASE):
        raise ValueError("Unexpected invoice provider")

    if not re.search(r"Xeriscape Weed Control", text, re.IGNORECASE):
        raise ValueError("Unexpected maintenance service")

    identity = re.search(
        r"INVOICE NO\.\s+ACCOUNT NUMBER\s+"
        r"(?:\(\d{3}\)\s*\d{3}-\d{4}\s+|"
        r"Albuquerque,\s*NM\s*\d{5}\s+)*"
        r"(\d+)\s+(\d+)",
        text,
        re.IGNORECASE,
    )

    if not identity:
        raise ValueError("Invoice or account number missing")

    invoice_number, account_number = identity.groups()

    invoice_date = iso_date(
        find(r"INVOICE DATE\s+(\d{2}/\d{2}/\d{4})")
    )

    due_date = iso_date(
        find(
            r"DUE DATE \(NET 30 TERMS\)\s+"
            r"(?:FLAG STAFF,\s*AZ\s+)?"
            r"(\d{2}/\d{2}/\d{4})"
        )
    )

    subtotal = amount("Subtotals")
    tax = amount("Taxes")
    discounts = amount(r"\bTotal")
    total = amount(r"\bInvoice")
    paid = Decimal(find(r"Amount\s+\$([\d,]+\.\d{2})\s+Paid").replace(",", ""))
    due = Decimal(find(r"Amount\s+\$([\d,]+\.\d{2})\s+Due").replace(",", ""))

    if subtotal - discounts + tax != total:
        raise ValueError("Invoice totals do not reconcile")

    if paid + due != total:
        raise ValueError("Payment and balance do not reconcile")

    if amount("AMOUNT DUE") != due:
        raise ValueError("Conflicting outstanding balances")

    if due_date < invoice_date:
        raise ValueError("Invalid due date")

    return {
        "provider": "Preventive Pest Control",
        "account_number": account_number,
        "invoice_number": invoice_number,
        "invoice_date": invoice_date,
        "due_date": due_date,
        "description": "Xeriscape Weed Control",
        "category": "Cleaning and maintenance",
        "subtotal": str(subtotal),
        "discounts": str(discounts),
        "tax": str(tax),
        "invoice_total": str(total),
        "invoice_reported_paid": str(paid),
        "amount_due": str(due),
        "payment_date": None,
        "source_file": path.name,
        "source_hash": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def ensure_schema(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS maintenance_invoices (
            invoice_id TEXT PRIMARY KEY,
            invoice_date TEXT NOT NULL,
            category TEXT NOT NULL,
            invoice_total_cents INTEGER NOT NULL,
            payment_status TEXT NOT NULL,
            payment_date TEXT,
            payment_source TEXT,
            payment_amount_cents INTEGER,
            source_file TEXT NOT NULL,
            details_json TEXT NOT NULL
        )
    """)


def save_invoice(invoice, db_path=DEFAULT_DB, *, confirmed_paid=False, assumed_autopay=False):
    import json
    import sqlite3

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    identity = "|".join(
        invoice[k] for k in (
            "provider",
            "account_number",
            "invoice_number",
        )
    )

    invoice_id = hashlib.sha256(identity.encode()).hexdigest()
    cents = int(Decimal(invoice["invoice_total"]) * 100)

    with sqlite3.connect(db_path) as conn:
        ensure_schema(conn)

        existing = conn.execute(
            """
            SELECT invoice_total_cents, invoice_date, details_json
            FROM maintenance_invoices
            WHERE invoice_id = ?
            """,
            (invoice_id,),
        ).fetchone()

        if existing:
            original = json.loads(existing[2])
            fields = (
                "subtotal", "discounts", "tax",
                "description", "due_date",
            )

            if (
                existing[0] != cents
                or existing[1] != invoice["invoice_date"]
                or any(original[k] != invoice[k] for k in fields)
            ):
                raise ValueError(
                    "Conflicting duplicate invoice; review required"
                )

            return "SKIPPED: already imported"

        conn.execute("""
            INSERT INTO maintenance_invoices (
                invoice_id, invoice_date, category,
                invoice_total_cents, payment_status,
                payment_date, payment_source,
                payment_amount_cents, source_file,
                details_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            invoice_id,
            invoice["invoice_date"],
            invoice["category"],
            cents,
            "paid" if confirmed_paid or assumed_autopay else "unconfirmed",
            None,
            ("owner_confirmed" if confirmed_paid else "autopay_assumed" if assumed_autopay else None),
            cents if confirmed_paid or assumed_autopay else None,
            invoice["source_file"],
            json.dumps(invoice, sort_keys=True),
        ))

    return "SAVED"
