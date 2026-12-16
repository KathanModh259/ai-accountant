"""Every number the bot gives for the assignment questions, checked against the sheet.

Expected values are read from the sheet's own Summary / Vendor payables tabs where they exist,
or were computed independently with a spreadsheet filter and written down here.
Run:  pytest -q
"""
import json

import pytest

from app import agent, router, tools
from app.checks import run_checks
from app.data import load


def test_all_reconciliation_checks_pass():
    failed = [(n, d) for n, ok, d in run_checks() if not ok]
    assert not failed, failed


# ---------------------------------------------------------------- Q1 Zomato October
def test_zomato_october():
    a = tools.aggregator_reconciliation("Zomato", "October")
    d = a.data
    assert d["paid_in_month"] == 2300066.65          # sum of 'Amount received', Zomato, payout date in Oct = bank credits
    assert d["pos_sales_month"] == 2883611           # Summary tab: Zomato, Oct-2026
    assert d["order_value_settled"] == 3238224       # 40 settlements covering 28 Sep - 1 Nov
    assert d["short"] == 6800                        # 1,200 (Whitefield) + 5,600 (Koramangala)
    assert d["not_received"] == 118926.12            # ZMT189047360927 + ZMT189053691004
    s = load().sales
    assert s[(s.Channel == "Zomato") & (s.month == "2026-10")]["Net sales"].sum() == load().summary["Net sales by channel"]["Zomato"]["Oct-2026"]


def test_zomato_by_outlet_biggest_gap():
    a = tools.aggregator_reconciliation("Zomato", "October", by_outlet=True)
    gaps = a.data["gaps_by_outlet"]
    assert max(gaps, key=gaps.get) == "Malleshwaram"
    assert gaps["Malleshwaram"] == 142547.32


# ---------------------------------------------------------------- Q2 vendors
def test_vendor_payables_match_sheet():
    a = tools.vendor_payables()
    ob = load().summary["Open balances as of 30 Nov 2026"]["Vendor payables outstanding"]["Amount"]
    assert a.data["total_owed"] == ob == 4211215.5
    ps = load().payables_sheet
    overdue = ps[["Overdue 1-30 days", "Overdue 31-60 days", "Overdue 61-90 days", "Overdue 90+ days"]].sum().sum()
    assert a.data["overdue"] == round(overdue, 2) == 1860082.7
    assert a.data["vendors"] == int((ps["Outstanding"] > 0).sum()) == 41


# ---------------------------------------------------------------- Q3 best outlet
def test_best_outlet_last_month():
    a = tools.outlet_performance("last month")
    nov = {k: v["Nov-2026"] for k, v in load().summary["Net sales by outlet"].items() if k != "Total"}
    assert a.data["best_outlet"] == max(nov, key=nov.get) == "Koramangala"
    assert a.data["net_sales"] == nov["Koramangala"] == 2401319


# ---------------------------------------------------------------- bonus: cash
def test_cash_if_paying_overdue():
    a = tools.cash_forecast("overdue")
    assert a.data["bank_close"] == 19165031.95       # Summary: bank closing balance
    assert a.data["pay_amount"] == 1860082.7
    assert a.data["low"] > 0


def test_catering_and_aggregator_open_balances():
    ob = {k: v["Amount"] for k, v in load().summary["Open balances as of 30 Nov 2026"].items()}
    assert tools.catering_receivables().data["open"] == ob["Catering receivable"]


# ---------------------------------------------------------------- routing + memory (no LLM)
@pytest.mark.parametrize("q,tool", [
    ("How much did Zomato pay us in October, and does it match our sales?", "aggregator_reconciliation"),
    ("Which vendors haven't we paid, and how much do we owe them?", "vendor_payables"),
    ("Which outlet did best last month?", "outlet_performance"),
    ("Compare Zomato payouts to sales for each outlet in October. Which gap is biggest?", "aggregator_reconciliation"),
    ("Which vendors are overdue, and what happens to cash if we pay them all this week?", "cash_forecast"),
    ("Is any cash missing at the outlets?", "cash_controls"),
    ("How are we doing?", "business_snapshot"),
    ("What do we owe Malnad Oil?", "vendor_payables"),
])
def test_router(q, tool):
    assert router.route(q)[0] == tool


def test_followup_keeps_context():
    agent.SESSIONS.clear()
    agent.handle("t", "How much did Zomato pay us in October?")
    r = agent.handle("t", "what about Swiggy?")
    assert r.meta["tool"]["args"]["aggregator"] == "Swiggy"
    assert "october" in str(r.meta["tool"]["args"]["month"]).lower()
    r = agent.handle("t", "for each outlet")
    assert r.meta["tool"]["args"]["by_outlet"] is True


def test_number_guard():
    a = [tools.vendor_payables()]
    assert agent.guard("You owe ₹42,11,215.50, ₹18,60,082.70 overdue.", a)
    assert not agent.guard("You owe ₹42,50,000.", a)


def test_tool_schemas_are_valid_json():
    json.dumps(tools.schemas())
    assert len(tools.schemas()) >= 12
