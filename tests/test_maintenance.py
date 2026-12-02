import sqlite3

import pytest

from src.services.maintenance_importer import save_invoice
from src.services.maintenance_report import (
    read_invoices,
    monthly_maintenance_report,
)


@pytest.fixture
def invoice():
    return {
        "provider": "Example Maintenance Company",
        "account_number": "123456",
        "invoice_number": "900001",
        "invoice_date": "2026-03-15",
        "due_date": "2026-04-15",
        "description": "Example weed control",
        "category": "Cleaning and maintenance",
        "subtotal": "100.00",
        "discounts": "0.00",
        "tax": "8.00",
        "invoice_total": "108.00",
        "invoice_reported_paid": "0.00",
        "amount_due": "108.00",
        "payment_date": None,
        "source_file": "synthetic.pdf",
        "source_hash": "synthetic",
    }


def test_duplicate_invoice(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"

    assert save_invoice(invoice, db) == "SAVED"
    assert save_invoice(invoice, db).startswith("SKIPPED")
    assert len(read_invoices(db)) == 1


def test_conflicting_duplicate(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db)

    changed = dict(invoice, invoice_total="120.00")

    with pytest.raises(ValueError, match="Conflicting duplicate"):
        save_invoice(changed, db)


def test_owner_confirmed_payment(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db, confirmed_paid=True)

    row = read_invoices(db).iloc[0]

    assert row["payment_status"] == "paid"
    assert row["payment_source"] == "owner_confirmed"
    assert row["payment_amount_cents"] == 10800


def test_autopay_assumption(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db, assumed_autopay=True)

    row = read_invoices(db).iloc[0]

    assert row["payment_status"] == "paid"
    assert row["payment_source"] == "autopay_assumed"
    assert row["payment_amount_cents"] == 10800


def test_duplicate_preserves_confirmation(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"

    save_invoice(invoice, db, confirmed_paid=True)
    save_invoice(invoice, db, assumed_autopay=True)

    row = read_invoices(db).iloc[0]
    assert row["payment_source"] == "owner_confirmed"


def test_unconfirmed_excluded_from_cash_flow(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db)

    row = monthly_maintenance_report(db).iloc[0]

    assert row["maintenance_billed"] == 108
    assert row["maintenance_paid"] == 0
    assert row["unconfirmed_maintenance"] == 1


def test_estimated_payment_month(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db, assumed_autopay=True)

    row = monthly_maintenance_report(db).iloc[0]

    assert row["month"] == "2026-03"
    assert row["maintenance_paid"] == 108
    assert row["estimated_payment_dates"] == 1


def test_actual_payment_month(tmp_path, invoice):
    db = tmp_path / "maintenance.sqlite"
    save_invoice(invoice, db, confirmed_paid=True)

    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE maintenance_invoices SET payment_date = ?",
            ("2026-04-02",),
        )

    report = monthly_maintenance_report(db).set_index("month")

    assert report.loc["2026-03", "maintenance_billed"] == 108
    assert report.loc["2026-03", "maintenance_paid"] == 0
    assert report.loc["2026-04", "maintenance_paid"] == 108
    assert report["estimated_payment_dates"].sum() == 0


def test_missing_database(tmp_path):
    db = tmp_path / "missing.sqlite"

    assert read_invoices(db).empty
    assert monthly_maintenance_report(db).empty
    assert not db.exists()


@pytest.fixture
def invoice_text():
    return """
Invoice
Preventive Pest Control
INVOICE NO. ACCOUNT NUMBER
900001 123456
INVOICE DATE
03/15/2026
DUE DATE (NET 30 TERMS)
04/15/2026
AMOUNT DUE
$108.00
ITEM QUANTITY PRICE SUBTOTAL
Xeriscape Weed Control 1 $100.00 $100.00
Subtotals $100.00
Total $0.00
Discounts
Taxes $8.00
Invoice $108.00
Total
Amount $0.00
Paid
Amount $108.00
Due
"""


def mock_pdf(tmp_path, monkeypatch, text):
    from unittest.mock import MagicMock
    import pdfplumber

    path = tmp_path / "synthetic_invoice.pdf"
    path.write_bytes(b"synthetic test document")

    page = MagicMock()
    page.extract_text.return_value = text

    document = MagicMock()
    document.__enter__.return_value.pages = [page]

    monkeypatch.setattr(
        pdfplumber, "open", lambda *args, **kwargs: document
    )

    return path


def test_parse_invoice(tmp_path, monkeypatch, invoice_text):
    from src.services.maintenance_importer import parse_pdf

    path = mock_pdf(tmp_path, monkeypatch, invoice_text)
    invoice = parse_pdf(path)

    assert invoice["invoice_number"] == "900001"
    assert invoice["account_number"] == "123456"
    assert invoice["invoice_date"] == "2026-03-15"
    assert invoice["invoice_total"] == "108.00"
    assert invoice["category"] == "Cleaning and maintenance"


def test_wrapped_vendor_name(tmp_path, monkeypatch, invoice_text):
    from src.services.maintenance_importer import parse_pdf

    text = invoice_text.replace(
        "Preventive Pest Control",
        "Preventive Pest\nControl"
    )

    path = mock_pdf(tmp_path, monkeypatch, text)
    assert parse_pdf(path)["invoice_total"] == "108.00"


def test_invalid_invoice_totals(tmp_path, monkeypatch, invoice_text):
    from src.services.maintenance_importer import parse_pdf

    text = invoice_text.replace("Taxes $8.00", "Taxes $12.00")
    path = mock_pdf(tmp_path, monkeypatch, text)

    with pytest.raises(ValueError, match="totals do not reconcile"):
        parse_pdf(path)


def test_unexpected_service(tmp_path, monkeypatch, invoice_text):
    from src.services.maintenance_importer import parse_pdf

    text = invoice_text.replace(
        "Xeriscape Weed Control", "Unknown Service"
    )

    path = mock_pdf(tmp_path, monkeypatch, text)

    with pytest.raises(ValueError, match="Unexpected maintenance service"):
        parse_pdf(path)


@pytest.fixture
def tax_databases(tmp_path):
    owner = tmp_path / "owner.sqlite"
    mortgage = tmp_path / "mortgage.sqlite"
    water = tmp_path / "water.sqlite"
    capital = tmp_path / "missing_capital.sqlite"
    maintenance = tmp_path / "maintenance.sqlite"

    with sqlite3.connect(owner) as conn:
        conn.execute(
            "CREATE TABLE transactions "
            "(date TEXT, category TEXT, flow_type TEXT, "
            "income REAL, expense REAL, description TEXT)"
        )
        conn.execute(
            "INSERT INTO transactions VALUES "
            "('2026-07-01','rent_income','income',1000,0,'Rent')"
        )

    with sqlite3.connect(mortgage) as conn:
        conn.execute(
            "CREATE TABLE mortgage_events "
            "(effective_date TEXT, event_type TEXT, category TEXT, "
            "interest_paid REAL, escrow_disbursement REAL)"
        )

    return owner, mortgage, water, capital, maintenance


def test_schedule_e_maintenance_category(tax_databases, invoice):
    from src.services.schedule_e_report import schedule_e_report

    owner, mortgage, water, capital, maintenance = tax_databases

    save_invoice(invoice, maintenance, assumed_autopay=True)

    report = schedule_e_report(
        2026, owner, mortgage, water, capital,
        maintenance_db=maintenance,
    )

    assert report["lines"][7] == 108.00
    assert report["lines"][17] == 0
    assert report["known_expenses_excluding_depreciation"] == 108.00
    assert report["provisional_difference"] == 892.00
    assert any("Auto Pay" in note for note in report["review"])
    assert any("estimated" in note for note in report["review"])


def test_schedule_e_excludes_unconfirmed_maintenance(
    tax_databases, invoice
):
    from src.services.schedule_e_report import schedule_e_report

    owner, mortgage, water, capital, maintenance = tax_databases

    save_invoice(invoice, maintenance)

    report = schedule_e_report(
        2026, owner, mortgage, water, capital,
        maintenance_db=maintenance,
    )

    assert report["lines"][7] == 0
    assert any(
        "Maintenance payment unconfirmed" in note
        for note in report["review"]
    )


def test_schedule_e_maintenance_database_isolation(
    tax_databases, invoice, monkeypatch
):
    from src.services.schedule_e_report import schedule_e_report

    owner, mortgage, water, capital, maintenance = tax_databases

    save_invoice(invoice, maintenance, confirmed_paid=True)

    monkeypatch.setenv(
        "NESIAOS_MAINTENANCE_DB_PATH", str(maintenance)
    )

    report = schedule_e_report(
        2026, owner, mortgage, water, capital
    )

    assert report["lines"][7] == 0
    assert report["known_expenses_excluding_depreciation"] == 0
