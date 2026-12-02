"""Streamlit presentation for preliminary rental Schedule E worksheet.

All calculations are delegated to the read-only reporting engine.
"""
import os
from pathlib import Path
import pandas as pd
import streamlit as st

from src.services.schedule_e_report import schedule_e_report
from src.services.schedule_e_export import schedule_e_csv


def render_schedule_e(owner_db, mortgage_db, water_db, capital_db,
                      available_years, maintenance_db=None):
    st.divider()
    st.subheader("Schedule E / Tax Reporting")
    st.caption(
        "Preliminary rental tax worksheet, not a completed tax return. "
        "Amounts reflect imported records across the selected calendar year, "
        "not the cash-flow dashboard's selected month."
    )
    years = sorted(set(int(y) for y in available_years), reverse=True)
    if not years:
        st.info("Import rental transactions to enable tax reporting.")
        return
    year = st.selectbox("Tax year", years, key="schedule_e_tax_year")
    rental_start = os.environ.get("NESIAOS_RENTAL_START_DATE")
    if rental_start:
        st.caption(
            f"Rental ready/available date: {rental_start}. "
            "Conversion-year allocations are preliminary and require review."
        )
    else:
        st.warning(
            "Rental availability date is not configured. Conversion-year "
            "mortgage interest and property tax totals may be overstated."
        )
    try:
        report = schedule_e_report(
            year, owner_db=owner_db, mortgage_db=mortgage_db,
            water_db=water_db, capital_db=capital_db,
            maintenance_db=maintenance_db,
            rental_start_date=rental_start,
        )
    except (ValueError, OSError, KeyError) as exc:
        st.error(f"Tax worksheet could not be generated: {exc}")
        return

    st.warning(
        "NOT FILING READY — tax basis, expense allocations, and other review "
        "items require confirmation. The provisional difference below is not "
        "taxable rental profit."
    )

    # The private asset workbench already models depreciation. Show its
    # saved estimate without automatically claiming it on Schedule E.
    # Public demo must never read local private assumptions.
    modeled = None
    if os.environ.get("NESIAOS_PUBLIC_DEMO") != "1":
        from src.services.private_depreciation_preview import preview_private_depreciation
        from src.services.private_depreciation_config import PRIVATE_PATH
        try:
            modeled = preview_private_depreciation(
                year, capital_db=capital_db,
                assumptions_path=Path(
                    os.environ.get("NESIAOS_DEPRECIATION_ASSUMPTIONS_PATH")
                    or PRIVATE_PATH
                ),
            )
        except (ValueError, OSError, KeyError) as exc:
            st.warning(
                f"Saved depreciation assumptions could not be modeled: {exc}"
            )
    if modeled:
        st.metric(
            "Previously modeled depreciation (CPA review)",
            f"${modeled['total_depreciation']:,.2f}",
        )
        st.caption(
            "Read from your saved private depreciation assumptions; "
            "this is a modeled estimate, not a verified deduction. "
            "It is NOT included in Schedule E Line 18 or the provisional "
            "difference shown below."
        )
        if rental_start and modeled["original_placed_in_service"] != rental_start:
            st.warning(
                "Saved depreciation placed-in-service date differs from the "
                "confirmed rental availability date. Update the private "
                "depreciation assumptions only after checking the date."
            )
    elif os.environ.get("NESIAOS_PUBLIC_DEMO") != "1":
        st.info(
            "No saved private depreciation assumptions were found. "
            "The separate depreciation workbench below can calculate "
            "the provisional first-year amount."
        )

    summary = st.columns(4)
    summary[0].metric("Known rental income", f"${report['income']:,.2f}")
    summary[1].metric(
        "Known expenses (excl. depreciation)",
        f"${report['known_expenses_excluding_depreciation']:,.2f}",
    )
    summary[2].metric(
        "Provisional difference",
        f"${report['provisional_difference']:,.2f}",
    )
    summary[3].metric(
        "Capital spending (not deducted)",
        f"${report['capital_spending']:,.2f}",
    )

    with st.expander("Schedule E income and expense lines", expanded=True):
        lines = [
            {"Line": f"Line {number}", "Category": report["labels"][number],
             "Amount": amount}
            for number, amount in sorted(report["lines"].items())
        ]
        st.dataframe(
            pd.DataFrame(lines),
            hide_index=True,
            use_container_width=True,
            column_config={
                "Amount": st.column_config.NumberColumn(format="$%.2f"),
            },
        )
        st.caption(
            "Line 18 is deliberately not populated from unverified depreciation "
            "assumptions. The private workbench may show an existing modeled "
            "estimate separately; do not use these totals as a filed return."
        )

    with st.expander(f"Capital improvements ({len(report['capital_improvements'])})"):
        if report["capital_improvements"]:
            assets = pd.DataFrame([
                {"Improvement": a["description"],
                 "Completed": a["completion_date"],
                 "Placed in service": a["placed_in_service_date"] or "Not confirmed",
                 "Cost": a["cost_cents"] / 100,
                 "Tax status": a["tax_treatment_status"]}
                for a in report["capital_improvements"]
            ])
            st.dataframe(
                assets, hide_index=True, use_container_width=True,
                column_config={"Cost": st.column_config.NumberColumn(format="$%.2f")},
            )
            st.caption(
                "Capital spending is displayed separately, not counted as an "
                "immediate Schedule E expense. Depreciation requires review."
            )
        else:
            st.info("No capital improvements recorded for this tax year.")

    with st.expander(f"Items requiring review ({len(report['review'])})"):
        for issue in report["review"]:
            st.write(f"• {issue}")

    st.download_button(
        "Download preliminary Schedule E CSV",
        data=schedule_e_csv(report),
        file_name=f"nesiaos_schedule_e_preview_{year}.csv",
        mime="text/csv",
        key=f"schedule_e_export_{year}",
    )
    st.caption(
        "CSV includes category totals, improvements, and review warnings. "
        "Export only when handling your private financial data appropriately."
    )
