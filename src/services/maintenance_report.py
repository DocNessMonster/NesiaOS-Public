"""Read maintenance invoices and calculate monthly expenses."""

import sqlite3
from pathlib import Path

import pandas as pd

from src.services.maintenance_importer import DEFAULT_DB


def read_invoices(db_path=DEFAULT_DB):
    columns = [
        "invoice_id",
        "invoice_date",
        "category",
        "invoice_total_cents",
        "payment_status",
        "payment_date",
        "payment_source",
        "payment_amount_cents",
    ]

    db_path = Path(db_path)

    if not db_path.is_file():
        return pd.DataFrame(columns=columns)

    with sqlite3.connect(db_path) as conn:
        return pd.read_sql_query(
            f"SELECT {', '.join(columns)} "
            "FROM maintenance_invoices ORDER BY invoice_date",
            conn,
        )


def monthly_maintenance_report(db_path=DEFAULT_DB):
    columns = [
        "month",
        "maintenance_billed",
        "maintenance_paid",
        "unconfirmed_maintenance",
        "estimated_payment_dates",
    ]

    invoices = read_invoices(db_path)

    if invoices.empty:
        return pd.DataFrame(columns=columns)

    monthly = {}

    def get_month(month):
        return monthly.setdefault(month, {
            "month": month,
            "maintenance_billed": 0,
            "maintenance_paid": 0,
            "unconfirmed_maintenance": 0,
            "estimated_payment_dates": 0,
        })

    for row in invoices.to_dict("records"):
        bill_month = row["invoice_date"][:7]
        billed = get_month(bill_month)

        billed["maintenance_billed"] += (
            int(row["invoice_total_cents"])
        )

        if row["payment_status"] == "paid":
            if pd.isna(row["payment_amount_cents"]):
                raise ValueError("Paid invoice has no payment amount")

            if pd.notna(row["payment_date"]):
                payment_month = row["payment_date"][:7]
            else:
                payment_month = bill_month
                billed["estimated_payment_dates"] += 1

            get_month(payment_month)["maintenance_paid"] += (
                int(row["payment_amount_cents"])
            )
        else:
            billed["unconfirmed_maintenance"] += 1

    report = pd.DataFrame(
        monthly.values(), columns=columns
    ).sort_values("month").reset_index(drop=True)

    for column in ("maintenance_billed", "maintenance_paid"):
        report[column] = report[column] / 100

    return report
