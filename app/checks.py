"""Reconciliation checks: our numbers, recomputed from the raw tabs, against the sheet's own
Summary and Vendor payables tabs and the bank statement. Run on every start-up and in tests.
Each check returns (name, passed, detail)."""
from __future__ import annotations

import pandas as pd

from .data import load

TOL = 0.05  # rupees


def _close(a, b):
    return abs(float(a) - float(b)) <= TOL


def run_checks() -> list[tuple[str, bool, str]]:
    d = load()
    out = []
    sm = d.summary
    month_cols = {"2026-09": "Sep-2026", "2026-10": "Oct-2026", "2026-11": "Nov-2026"}

    # 1. Net sales by outlet x month == Summary
    bad = []
    for outlet, row in sm["Net sales by outlet"].items():
        for m, col in month_cols.items():
            q = d.sales[(d.sales["month"] == m) & ((d.sales["Outlet"] == outlet) if outlet != "Total" else True)]["Net sales"].sum()
            if not _close(q, row[col]):
                bad.append(f"{outlet} {col}")
    out.append(("Net sales by outlet & month = Summary tab (27 cells)", not bad, ", ".join(bad)))

    # 2. Net sales by channel x month == Summary
    bad = []
    for ch, row in sm["Net sales by channel"].items():
        for m, col in month_cols.items():
            q = d.sales[(d.sales["month"] == m) & ((d.sales["Channel"] == ch) if ch != "Total" else True)]["Net sales"].sum()
            if not _close(q, row[col]):
                bad.append(f"{ch} {col}")
    out.append(("Net sales by channel & month = Summary tab (18 cells)", not bad, ", ".join(bad)))

    # 3. Purchases by location == Summary
    bad = []
    for loc, row in sm["Purchases by location (invoice total incl. GST)"].items():
        p = d.purchases if loc == "Total" else d.purchases[d.purchases["Bill to"] == loc]
        for k, col in [("Invoice total", "Invoice total"), ("Amount paid", "Paid"), ("Balance due", "Balance due")]:
            if not _close(p[k].sum(), row[col]):
                bad.append(f"{loc} {col}")
    out.append(("Purchases by location = Summary tab", not bad, ", ".join(bad)))

    # 4. Vendor ageing == Vendor payables tab
    asof = d.purchases["days_overdue"]
    bad = []
    buckets = {"Not yet due": asof <= 0, "Overdue 1-30 days": asof.between(1, 30), "Overdue 31-60 days": asof.between(31, 60),
               "Overdue 61-90 days": asof.between(61, 90), "Overdue 90+ days": asof > 90}
    for _, r in d.payables_sheet.iterrows():
        mine = d.purchases[d.purchases["Vendor ID"] == r["Vendor ID"]]
        if not _close(mine["Balance due"].sum(), r["Outstanding"]):
            bad.append(r["Vendor ID"])
        for b, mask in buckets.items():
            if not _close(d.purchases.loc[mask & (d.purchases["Vendor ID"] == r["Vendor ID"]), "Balance due"].sum(), r[b]):
                bad.append(f"{r['Vendor ID']} {b}")
    out.append((f"Vendor outstanding & ageing = Vendor payables tab ({len(d.payables_sheet)} vendors)", not bad, ", ".join(bad[:5])))

    # 5. Open balances
    ob = {k: v["Amount"] for k, v in sm["Open balances as of 30 Nov 2026"].items()}
    P = d.payouts
    checks = {
        "Vendor payables outstanding": d.purchases["Balance due"].sum(),
        "Catering receivable": d.catering["Balance"].sum(),
        "Aggregator payouts not yet received": P.loc[P["Amount received"].isna(), "Payout expected"].sum(),
        "Aggregator short receipts": -P["Difference"].fillna(0).sum(),
        "Bank closing balance": d.bank["Balance"].iloc[-1],
    }
    bad = [k for k, v in checks.items() if not _close(v, ob[k])]
    out.append(("Open balances (5) = Summary tab", not bad, ", ".join(bad)))

    # 6. Each settlement's order value == POS sales for that outlet/channel/week
    bad = []
    for _, r in P.iterrows():
        s = d.sales[(d.sales["Outlet"] == r["Outlet"]) & (d.sales["Channel"] == r["Aggregator"])
                    & d.sales["Date"].between(r["Period from"], r["Period to"])]
        if not _close(s["Net sales"].sum(), r["Net order value"]) or not _close(s["Aggregator commission"].sum(), r["Commission"]):
            bad.append(r["Settlement ID"])
    out.append((f"All {len(P)} aggregator settlements tie to POS sales & commission", not bad, ", ".join(bad[:5])))

    # 7. Payout arithmetic
    calc = P["Net order value"] - P["Commission"] - P["GST on commission"] - P["Penalties"] - P["Ads / promotions"] - P["TDS 194-O"]
    bad = P.loc[(calc - P["Payout expected"]).abs() > TOL, "Settlement ID"].tolist()
    out.append(("Payout expected = order value - deductions", not bad, ", ".join(bad[:5])))

    # 8. Every received payout is in the bank (UTR, date, amount)
    rec = P[P["UTR"].notna()].merge(d.bank[["utr", "Txn date", "Cr"]], left_on="UTR", right_on="utr", how="left")
    bad = rec.loc[(rec["Cr"] - rec["Amount received"]).abs().fillna(1) > TOL, "Settlement ID"].tolist()
    out.append((f"{len(rec)} received payouts found in bank by UTR with same amount", not bad, ", ".join(bad[:5])))

    # 9. Bank running balance unbroken
    bal = d.opening_balance
    breaks = 0
    for _, r in d.bank.iloc[1:].iterrows():
        bal = round(bal - r["Dr"] + r["Cr"], 2)
        breaks += abs(bal - r["Balance"]) > TOL
    out.append(("Bank running balance has no breaks", bool(breaks == 0), f"{breaks} breaks"))

    # 10. Vendor payments in bank == amounts paid on bills; catering receipts == amounts received
    vp = d.bank.loc[d.bank["category"] == "Vendor payment", "Dr"].sum()
    out.append(("Vendor payments in bank = 'Amount paid' on bills", _close(vp, d.purchases["Amount paid"].sum()),
                f"{vp} vs {d.purchases['Amount paid'].sum()}"))
    cr = d.bank.loc[d.bank["category"] == "Catering receipt", "Cr"].sum()
    out.append(("Catering receipts in bank = 'Amount received' on invoices", _close(cr, d.catering["Amount received"].sum()),
                f"{cr} vs {d.catering['Amount received'].sum()}"))

    # 11. Catering POS rows == catering invoices
    out.append(("Catering POS sales = catering invoices (net)",
                _close(d.sales.loc[d.sales["Channel"] == "Catering", "Net sales"].sum(), d.catering["Net"].sum()), ""))

    # 12. POS internal arithmetic
    s = d.sales
    bad = ((s["Gross sales"] - s["Discounts"] - s["Loyalty redeemed"] - s["Net sales"]).abs() > TOL).sum()
    out.append(("POS rows: gross - discounts - loyalty = net (2,946 rows)", bool(bad == 0), f"{bad} rows"))
    return out


if __name__ == "__main__":
    for name, ok, det in run_checks():
        print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"  [{det}]"))
