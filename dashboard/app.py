"""NesiaOS unified rental dashboard (AppFolio + owner-paid mortgage).

Local only. Mortgage cash flow uses payment *effective* dates, not due dates.
Owner distributions are transfers received by the owner, not property expenses.
"""
from pathlib import Path
import os
import sqlite3

import pandas as pd
import streamlit as st
import altair as alt

from src.services.financial_report import monthly_report, DEFAULT_DB_PATH
from src.services.water_report import read_bills, monthly_water_report
from src.services.water_importer import record_payment
from src.services.maintenance_report import monthly_maintenance_report
from src.services.water_reconciliation import bill_reconciliation
from src.services.property_value_report import read_valuations, calculate_equity, equity_history
from dashboard.schedule_e_section import render_schedule_e


st.set_page_config(page_title="NesiaOS", page_icon="🏠", layout="wide")

if st.query_params.get("page") == "privacy":
    st.title("NesiaOS Privacy Policy")
    st.markdown("""
Updated December 2, 2026

### Scope
This policy covers the NesiaOS personal Gmail bill importer.
The public NesiaOS dashboard uses fictional demonstration data
and does not connect to visitors' Gmail accounts.

### Gmail access and use
The local importer requests read-only Gmail access. This permission
allows reading mailbox contents; the application uses a search query
to find candidate utility-bill and maintenance-invoice messages and PDF attachments.

It downloads matching PDFs and extracts utility account identifiers,
billing dates, service periods, charges, invoice identifiers, and balances for personal
property reporting. It does not send, delete, or modify email.

### Storage and sharing
Downloaded PDFs, extracted bill records, and Google authorization
tokens are stored on the computer running the importer. NesiaOS
does not intentionally upload this information to the public demo,
sell it, use it for advertising, or use it to train AI models.
Google processes authorization and Gmail API requests.

Google API data use follows the Google API Services User Data Policy,
including its Limited Use requirements.

### Retention and deletion
Local files remain until the user deletes them. Users can revoke
NesiaOS access in their Google Account's third-party connections.
Revoking access does not delete previously downloaded PDFs or records;
those must be deleted separately, along with any backups.

### Public website
The public demonstration is hosted by Streamlit. Website hosting
and technical usage data are subject to the hosting provider's policies.

### Contact
For questions, open an issue at
https://github.com/DocNessMonster/NesiaOS-Public/issues.
Do not include credentials, bills, or other private information.
""")
    st.stop()
    
st.title("NesiaOS")
st.subheader("Rental Property Dashboard")
st.markdown("[Privacy policy](?page=privacy)")
if os.environ.get("NESIAOS_PUBLIC_DEMO") == "1":
    st.info("PUBLIC DEMO — All statements, names, and financial figures are fictional.")
st.caption("AppFolio statements + mortgage history + water bills + maintenance | All amounts in USD")

ROOT = Path(__file__).resolve().parents[1]
MORTGAGE_DB = Path(os.environ.get("NESIAOS_MORTGAGE_DB_PATH") or ROOT / "local_data" / "mortgage" / "mortgage.sqlite").expanduser()

WATER_DB = Path(os.environ.get("NESIAOS_WATER_DB_PATH") or ROOT / "local_data" / "water" / "water.sqlite").expanduser()
MAINTENANCE_DB = Path(os.environ.get("NESIAOS_MAINTENANCE_DB_PATH") or ROOT / "local_data" / "maintenance" / "maintenance.sqlite").expanduser()
OWNER_DB = Path(os.environ.get("NESIAOS_DB_PATH") or DEFAULT_DB_PATH).expanduser()
VALUATION_DB = Path(os.environ.get("NESIAOS_VALUATION_DB_PATH") or ROOT / "local_data" / "valuation" / "valuations.sqlite").expanduser()


def dollars(value):
    return f"-${abs(value):,.2f}" if value < 0 else f"${value:,.2f}"


def static_bar_chart(data, *, stacked=False, colors=None):
    """Bar chart with automatic scaling but no hover or zoom interactions."""
    index_name = data.index.name or "index"

    plot_data = (
        data.reset_index()
        .rename(columns={index_name: "Month"})
        .melt(id_vars="Month", var_name="Category", value_name="Amount")
    )

    color = alt.Color("Category:N", legend=alt.Legend(title=None))
    if colors is not None:
        color = alt.Color(
            "Category:N",
            scale=alt.Scale(domain=list(data.columns), range=colors),
            legend=alt.Legend(title=None),
        )

    chart = (
        alt.Chart(plot_data)
        .mark_bar(tooltip=False)
        .encode(
            x=alt.X(
                "Month:N",
                sort=data.index.astype(str).tolist(),
                title=None,
            ),
            y=alt.Y(
                "Amount:Q",
                stack="zero" if stacked else None,
                scale=alt.Scale(zero=True, nice=True),
                axis=alt.Axis(format="$,.0f"),
            ),
            color=color,
        )
        .properties(height=320)
    )

    if not stacked and len(data.columns) > 1:
        chart = chart.encode(xOffset=alt.XOffset("Category:N"))

    st.altair_chart(
        chart,
        use_container_width=True,
        theme="streamlit",
        on_select="ignore",
    )


def metrics_grid(items):
    """Show six consistent metrics in two rows."""
    for start in (0, 3):
        columns = st.columns(3)
        for column, (label, amount) in zip(columns, items[start:start + 3]):
            column.metric(label, dollars(amount))


# --- AppFolio data (existing verified report) ---
report = monthly_report().copy()
expected = {"month", "operating_income", "operating_expenses", "owner_distributions"}
if report.empty or not expected.issubset(report.columns):
    st.error("The AppFolio report is empty or is missing required columns.")
    st.stop()

report["month"] = pd.to_datetime(report["month"].astype(str), errors="coerce").dt.strftime("%Y-%m")
if report["month"].isna().any():
    st.error("Could not read some AppFolio reporting months.")
    st.stop()

# --- Mortgage data (imported and validated locally) ---
if not MORTGAGE_DB.is_file():
    st.error(f"Mortgage database not found: {MORTGAGE_DB}")
    st.stop()

with sqlite3.connect(MORTGAGE_DB) as connection:
    events = pd.read_sql_query(
        """SELECT effective_date, event_type, category, payment_amount,
                  principal_paid, interest_paid, escrow_contribution,
                  escrow_disbursement, principal_balance
           FROM mortgage_events""",
        connection,
    )

if events.empty:
    st.error("Mortgage database contains no events.")
    st.stop()
if events["category"].eq("unclassified_escrow_disbursement").any():
    st.error("An unclassified escrow disbursement needs review before reporting.")
    st.stop()

events["effective_date"] = pd.to_datetime(events["effective_date"], errors="coerce")
if events["effective_date"].isna().any():
    st.error("The mortgage database contains an invalid transaction date.")
    st.stop()
events["month"] = events["effective_date"].dt.strftime("%Y-%m")

payments = events.loc[events["event_type"] == "mortgage_payment"].copy()
escrow_events = events.loc[events["event_type"] == "escrow_disbursement"].copy()
if payments.empty:
    st.error("No mortgage payments were found.")
    st.stop()

mortgage_monthly = payments.groupby("month", as_index=False).agg(
    mortgage_payment=("payment_amount", "sum"),
    principal_paid=("principal_paid", "sum"),
    interest_paid=("interest_paid", "sum"),
    escrow_contribution=("escrow_contribution", "sum"),
)

# Do not invent zero-dollar mortgage payments for months without a statement.
combined = report.merge(mortgage_monthly, on="month", how="inner")
combined = combined.sort_values("month").reset_index(drop=True)
if combined.empty:
    st.error("There are no months with both AppFolio and mortgage data.")
    st.stop()

# Utility receipts already belong to AppFolio income/distributions; never add again.
try:
    water_bills = read_bills(WATER_DB)
    water_monthly = monthly_water_report(WATER_DB, OWNER_DB)
except (ValueError, sqlite3.Error) as exc:
    st.error(f"Water records need review: {exc}")
    st.stop()
combined = combined.merge(water_monthly, on="month", how="left")
water_columns = ["water_billed", "water_paid", "utility_reimbursements", "unconfirmed_bills"]
combined[water_columns] = combined[water_columns].fillna(0)

try:
    maintenance_monthly = monthly_maintenance_report(MAINTENANCE_DB)
except (ValueError, sqlite3.Error) as exc:
    st.error(f"Maintenance records need review: {exc}")
    st.stop()

combined = combined.merge(maintenance_monthly, on="month", how="left")
maintenance_columns = [
    "maintenance_billed", "maintenance_paid",
    "unconfirmed_maintenance", "estimated_payment_dates"
]
for column in maintenance_columns:
    combined[column] = pd.to_numeric(combined[column]).fillna(0)

# Cash actually reaching the owner, minus payments from the owner's bank account.
# This is NOT the same as property operating cash flow.
combined["actual_cash_flow"] = (
    combined["owner_distributions"]
    - combined["mortgage_payment"]
    - combined["water_paid"]
    - combined["maintenance_paid"]
).round(2)

missing_appfolio = sorted(set(mortgage_monthly["month"]) - set(report["month"]))
missing_mortgage = sorted(set(report["month"]) - set(mortgage_monthly["month"]))
if missing_appfolio or missing_mortgage:
    st.caption(
        "Only months with BOTH statements are included. "
        + (f"Awaiting AppFolio: {', '.join(missing_appfolio)}. " if missing_appfolio else "")
        + (f"Awaiting mortgage records: {', '.join(missing_mortgage)}." if missing_mortgage else "")
    )

months = combined["month"].tolist()
selected_month = st.selectbox(
    "Reporting month",
    options=months,
    index=len(months) - 1,
    format_func=lambda month: pd.Period(month, freq="M").strftime("%B %Y"),
)
selected = combined.loc[combined["month"] == selected_month].iloc[0]
selected_year = selected_month[:4]
ytd = combined.loc[
    (combined["month"].str.startswith(selected_year))
    & (combined["month"] <= selected_month)
]

def summary_items(frame):
    return [
        ("Actual cash flow", frame["actual_cash_flow"]),
        ("Operating income (incl. reimbursements)", frame["operating_income"]),
        ("Operating expenses", frame["operating_expenses"]),
        ("Weed-control service", frame["maintenance_paid"]),
        ("Mortgage payments", frame["mortgage_payment"]),
        ("Principal paid", frame["principal_paid"]),
        ("Interest paid", frame["interest_paid"]),
    ]


st.subheader(f"Monthly Overview — {pd.Period(selected_month, 'M').strftime('%B %Y')}")
metrics_grid(summary_items(selected))

st.divider()
st.subheader(f"{selected_year} Year-to-Date — Through {pd.Period(selected_month, 'M').strftime('%B')}")
metrics_grid(summary_items(ytd.sum(numeric_only=True)))

st.divider()
st.subheader("Actual Monthly Cash Flow")
st.caption("Owner distributions received minus mortgage, confirmed water payments, and paid maintenance. Maintenance payments may be assumed via Auto Pay. Invoice dates are used when actual payment dates are unknown. Unconfirmed payments are excluded.")
static_bar_chart(
    combined.set_index("month")[["actual_cash_flow"]].rename(
        columns={"actual_cash_flow": "Actual cash flow"}
    ),
    colors=["#419C91"],
)

st.subheader("Monthly Cash Outflow Breakdown")
st.caption("Stacked monthly expenses and mortgage components; principal is debt repayment, not an expense.")
static_bar_chart(
    combined.set_index("month")[[
        "operating_expenses", "principal_paid", "interest_paid", "escrow_contribution", "water_paid", "maintenance_paid"
    ]].rename(columns={
        "operating_expenses": "Operating expenses",
        "principal_paid": "Principal",
        "interest_paid": "Interest",
        "escrow_contribution": "Escrow contribution",
        "water_paid": "Confirmed water payments",
        "maintenance_paid": "Weed-control service",
    }),
    stacked=True,
    colors=["#4C8DCE", "#E7A449", "#9876BB", "#59A98E", "#327C9C", "#C47C65"],
)

st.divider()
st.subheader("Water Bills & Utility Reimbursements")
water_cols = st.columns(3)
water_cols[0].metric("Water charges billed", dollars(selected["water_billed"]))
water_cols[1].metric("Utility reimbursements received", dollars(selected["utility_reimbursements"]))
water_cols[2].metric("Confirmed water payments", dollars(selected["water_paid"]))
st.caption(
    "Charges use the bill month; payments use the confirmed payment date; "
    "reimbursements use the AppFolio statement month and are already included in income. "
    "Receipts are not automatically matched to individual bills, so a monthly difference "
    "does not establish what a tenant owes."
)
if WATER_DB.is_file():
    visible_bills = water_bills.loc[water_bills["bill_date"].str[:7] <= selected_month].copy()
    balances = pd.DataFrame(bill_reconciliation(WATER_DB))
    visible_bills = visible_bills.merge(
        balances[["bill_id", "remaining_cents", "allocated_cents"]],
        on="bill_id", how="left",
    )
    visible_bills["Bank allocations"] = visible_bills["allocated_cents"].fillna(0) / 100
    visible_bills["Remaining unmatched"] = visible_bills["remaining_cents"].fillna(0) / 100
    pending_count = int((visible_bills["remaining_cents"] > 0).sum())
    if pending_count:
        st.warning(f"{pending_count} imported bill(s) through this month have an unmatched balance. "
                   "Only confirmed withdrawals are included in cash flow.")
    st.dataframe(visible_bills.drop(columns=["bill_id", "remaining_cents", "allocated_cents"]).rename(columns={
        "bill_date": "Bill date", "due_date": "Due date", "service_start": "Service start",
        "service_end": "Service end", "water": "Water", "wastewater": "Wastewater", "solid_waste": "Trash",
        "balance_forward": "Previous balance", "adjustments": "Adjustments", "payment_date": "Payment date",
        "current_charges": "Current charges", "total_due": "Total due", "payment_amount": "Legacy confirmed amount"
    }), hide_index=True, column_config={
        name: st.column_config.NumberColumn(format="$%.2f")
        for name in ("Water", "Wastewater", "Trash", "Previous balance", "Adjustments",
                     "Current charges", "Total due", "Legacy confirmed amount", "Bank allocations", "Remaining unmatched")
    })
    if not water_monthly.empty:
        static_bar_chart(water_monthly.loc[water_monthly["month"] <= selected_month].set_index("month")[[
            "water_billed", "utility_reimbursements", "water_paid"
        ]].rename(columns={"water_billed": "Charges billed", "utility_reimbursements": "Reimbursements received",
                           "water_paid": "Confirmed payments"}), stacked=False)
    if os.environ.get("NESIAOS_PUBLIC_DEMO") != "1":
        with st.expander("Confirm a water bill payment"):
            st.caption("Enter only an independently verified legacy single-bill payment. "
                       "Bank CSV combined or partial payments use the reconciliation CLI.")
            unpaid = visible_bills.loc[visible_bills["remaining_cents"] > 0]
            if unpaid.empty:
                st.write("No bills awaiting payment confirmation.")
            else:
                choices = unpaid["bill_id"].tolist()
                labels = {r["bill_id"]: f"{r['bill_date']} | charges {dollars(r['current_charges'])} | due {dollars(r['total_due'])}"
                          for r in unpaid.to_dict("records")}
                with st.form("water_payment"):
                    bill_id = st.selectbox("Bill", choices, format_func=lambda key: labels[key])
                    paid_on = st.date_input("Actual payment date")
                    paid_amount = st.number_input("Actual full payment amount", min_value=0.0, step=0.01)
                    submitted = st.form_submit_button("Record confirmed payment")
                if submitted:
                    try:
                        record_payment(WATER_DB, bill_id, paid_on.isoformat(), paid_amount)
                    except (ValueError, sqlite3.Error) as exc:
                        st.error(str(exc))
                    else:
                        st.rerun()
else:
    st.info("No water database found yet. Import bills to populate this section.")

st.divider()
st.subheader("Mortgage & Escrow Details")
selected_month_end = pd.Period(selected_month, freq="M").end_time
balance_as_of = payments.loc[payments["effective_date"] <= selected_month_end].sort_values("effective_date")
if not balance_as_of.empty:
    latest_payment = balance_as_of.iloc[-1]
    balance_col, escrow_col = st.columns(2)
    balance_col.metric("Remaining mortgage principal", dollars(latest_payment["principal_balance"]))
    balance_col.caption(f"As of {latest_payment['effective_date']:%B %d, %Y}")
else:
    escrow_col = st.container()

ytd_escrow = escrow_events.loc[
    (escrow_events["month"].str.startswith(selected_year))
    & (escrow_events["month"] <= selected_month)
]
tax_paid = ytd_escrow.loc[ytd_escrow["category"] == "property_tax", "escrow_disbursement"].sum()
insurance_paid = ytd_escrow.loc[ytd_escrow["category"] == "hazard_insurance", "escrow_disbursement"].sum()
with escrow_col:
    st.metric("Taxes paid from escrow (YTD)", dollars(tax_paid))
    st.metric("Insurance paid from escrow (YTD)", dollars(insurance_paid))

st.divider()
st.subheader("Estimated Property Equity — Latest Available")
st.caption("Uses the latest saved estimate and mortgage balance, independently of the reporting-month filter.")
try:
    valuations = read_valuations(VALUATION_DB)
    if valuations.empty:
        st.info("No property valuation saved yet. Import an estimate to show equity here.")
    else:
        valuation = valuations.iloc[-1]
        current_mortgage = payments.sort_values("effective_date").iloc[-1]
        equity, equity_percent = calculate_equity(valuation["estimated_value"], current_mortgage["principal_balance"])
        value_col, debt_col, equity_col = st.columns(3)
        value_col.metric("Estimated home value", dollars(valuation["estimated_value"]))
        value_col.caption(f"{valuation['provider']} · retrieved {valuation['retrieved_at']:%B %d, %Y}")
        if pd.notna(valuation["range_low"]) and pd.notna(valuation["range_high"]):
            value_col.caption(f"Provider range: {dollars(valuation['range_low'])}–{dollars(valuation['range_high'])}")
        debt_col.metric("Latest mortgage balance", dollars(current_mortgage["principal_balance"]))
        debt_col.caption(f"Statement balance as of {current_mortgage['effective_date']:%B %d, %Y}")
        equity_col.metric("Estimated equity", dollars(equity))
        equity_col.caption(f"{equity_percent:.1f}% of estimated value")
        age = (pd.Timestamp.now(tz="UTC") - valuation["retrieved_at"]).days
        if age > 62:
            st.warning(f"The latest valuation was retrieved {age} days ago. Refresh it for a more recent estimate.")
        st.caption("Estimated equity = estimated home value − mortgage principal. This is separate from cash flow "
                   "and does not deduct selling costs, taxes, or other loans. An automated estimate is not an appraisal.")
        history = equity_history(valuations, payments)
        if len(history) > 1:
            st.line_chart(history.set_index("valuation_date")[["estimated_value", "estimated_equity"]].rename(
                columns={"estimated_value": "Estimated home value", "estimated_equity": "Estimated equity"}))
        with st.expander("Valuation & equity history"):
            st.caption("Historical equity uses only mortgage records dated on or before each valuation retrieval date. "
                       "A missing earlier mortgage balance leaves historical equity blank.")
            history = history.rename(columns={
                "valuation_date": "Valuation retrieved", "provider": "Source", "estimated_value": "Estimated value",
                "range_low": "Range low", "range_high": "Range high", "effective_date": "Mortgage balance date",
                "principal_balance": "Mortgage balance", "estimated_equity": "Estimated equity",
            })
            st.dataframe(history.style.format({
                name: dollars for name in ("Estimated value", "Range low", "Range high", "Mortgage balance", "Estimated equity")
            }, na_rep="—"), hide_index=True, use_container_width=True)
except (ValueError, sqlite3.Error, pd.errors.DatabaseError) as exc:
    st.warning(f"Property valuations need review: {exc}")

st.divider()
st.subheader("Monthly Financial Details")
monthly_details = combined.loc[combined["month"] <= selected_month, [
        "month", "operating_income", "operating_expenses", "owner_distributions",
        "mortgage_payment", "principal_paid", "interest_paid", "escrow_contribution",
        "actual_cash_flow", "water_billed", "water_paid", "maintenance_paid", "utility_reimbursements",
    ]].rename(columns={
        "month": "Month",
        "operating_income": "Operating income (incl. reimbursements)",
        "operating_expenses": "Operating expenses",
        "owner_distributions": "Owner distributions",
        "mortgage_payment": "Mortgage payment",
        "principal_paid": "Principal",
        "interest_paid": "Interest",
        "escrow_contribution": "Escrow contribution",
        "actual_cash_flow": "Actual cash flow",
        "water_billed": "Water charges billed",
        "water_paid": "Confirmed water payments",
        "maintenance_paid": "Weed-control service",
        "utility_reimbursements": "Utility reimbursements (already in income)",
    })
st.dataframe(
    monthly_details.style.format(
        {column: dollars for column in monthly_details.columns if column != "Month"},
        na_rep="—",
    ),
    use_container_width=True,
    hide_index=True,
)

st.info(
    "Actual cash flow = AppFolio owner distributions − mortgage payments − confirmed water payments − paid maintenance. "
    "Water bills without a confirmed payment date and amount are excluded from cash flow. "
    "Maintenance payments may be assumed via Auto Pay and use invoice dates when actual payment dates are unknown. Additional owner-paid expenses may not yet be included. "
    "Mortgage principal builds equity; escrow disbursements (taxes/insurance) "
    "are not subtracted a second time. "
    "Year-to-date totals use only months available in BOTH data sources."
)


# Tax reporting is intentionally separate from the monthly operating dashboard.
CAPITAL_DB = Path(os.environ.get("NESIAOS_CAPITAL_DB_PATH") or
                  ROOT / "local_data" / "capital" / "capital.sqlite").expanduser()
render_schedule_e(
    OWNER_DB, MORTGAGE_DB, WATER_DB, CAPITAL_DB,
    available_years=report["month"].str[:4].dropna().unique(),
    maintenance_db=MAINTENANCE_DB,
)

# Public calculator deliberately uses fictional defaults only, and never touches
# source tax documents, private accounting databases, or Schedule E Line 18.
if os.environ.get("NESIAOS_PUBLIC_DEMO") == "1":
    from dashboard.depreciation_demo_section import render_depreciation_demo
    render_depreciation_demo()
else:
    from dashboard.private_depreciation_section import render_private_depreciation
    render_private_depreciation(CAPITAL_DB)
