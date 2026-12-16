"""Deterministic finance tools. Every number the bot sends comes from one of these functions,
computed with pandas straight from the sheet. The LLM only chooses a tool and its arguments.
"""
from __future__ import annotations

import re
from datetime import timedelta

import pandas as pd
from rapidfuzz import fuzz, process

from .answer import Answer, Table, inr, lakh, pct, short
from .data import AS_OF, load, sheet_rows

TOOLS: dict[str, dict] = {}


def tool(description: str, params: dict, required: list[str] | None = None):
    def wrap(fn):
        TOOLS[fn.__name__] = {
            "fn": fn,
            "schema": {
                "type": "function",
                "function": {
                    "name": fn.__name__,
                    "description": description,
                    "parameters": {"type": "object", "properties": params, "required": required or []},
                },
            },
        }
        return fn
    return wrap


MONTH_P = {"type": "string", "description": "Month(s) in plain words, e.g. 'October', 'Sep 2026', "
           "'last month', 'Sep and Oct', or 'all'. Data covers Sep-Nov 2026. 'last month' = Nov 2026."}
OUTLET_P = {"type": "string", "description": "Outlet name or code, e.g. 'Indiranagar', 'BLR02', 'HSR'. Omit for all outlets."}
AGG_P = {"type": "string", "enum": ["Zomato", "Swiggy", "both"], "description": "Which aggregator."}

MONTH_NAMES = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


# ------------------------------------------------------------------- resolvers
def resolve_months(text) -> tuple[list[str], str]:
    d = load()
    avail = sorted(d.sales["month"].unique())
    label = lambda ms: " + ".join(pd.Timestamp(m + "-01").strftime("%b %Y") for m in ms)
    if text is None or str(text).strip().lower() in ("", "all", "none", "overall", "total", "all months",
                                                      "sep-nov", "q3", "quarter", "period", "ytd"):
        return avail, f"{pd.Timestamp(avail[0] + '-01'):%b}-{pd.Timestamp(avail[-1] + '-01'):%b %Y}"
    s = str(text).lower()
    if any(k in s for k in ["last month", "previous month", "latest", "recent", "this month", "current month"]):
        return [avail[-1]], label([avail[-1]])
    found = []
    for m in re.findall(r"(20\d\d)[-/](\d{1,2})", s):
        found.append(f"{m[0]}-{int(m[1]):02d}")
    for w in re.findall(r"[a-z]+", s):
        if w[:3] in MONTH_NAMES and (len(w) == 3 or w.startswith(("janu", "febr", "marc", "apri", "may", "june",
                                                                    "july", "augu", "sept", "octo", "nove", "dece"))):
            found.append(f"2026-{MONTH_NAMES[w[:3]]:02d}")
    found = [m for m in dict.fromkeys(found) if m in avail]
    if not found:
        return avail, label(avail)
    return sorted(found), label(sorted(found))


def resolve_outlet(text) -> str | None:
    if not text or str(text).strip().lower() in ("all", "none", "any", "all outlets"):
        return None
    from .data import OutletResolver
    d = load()
    return OutletResolver(d.outlets)(text)


def _src(sheet: str, df: pd.DataFrame, what: str = "") -> str:
    return f"{sheet}: {what + ' - ' if what else ''}{sheet_rows(df)}"


def _issue_notes(*sheets_kinds) -> list[str]:
    d = load()
    out = []
    for sheet, kind in sheets_kinds:
        for i in d.issues:
            if i.sheet == sheet and (kind is None or i.kind == kind):
                out.append(f"{i.sheet}: {i.detail}.")
    return out


# =================================================================== SALES
METRICS = {
    "net_sales": "Net sales", "gross_sales": "Gross sales", "orders": "Orders", "discounts": "Discounts",
    "loyalty": "Loyalty redeemed", "gst": "GST @5%", "total_billed": "Total billed",
    "cash": "Cash", "upi": "UPI", "card": "Card", "aov": None,
}


@tool("Sales numbers from the POS. Use for any question about sales, revenue, orders, discounts, GST "
      "collected, average order value, or how sales split by outlet, channel, month, weekday or day.",
      {"month": MONTH_P, "outlet": OUTLET_P,
       "channel": {"type": "string", "description": "Dine-in, Takeaway, Swiggy, Zomato, Catering, or 'delivery' "
                   "for Swiggy+Zomato. Omit for all."},
       "group_by": {"type": "string", "enum": ["outlet", "channel", "month", "weekday", "date", "none"]},
       "metric": {"type": "string", "enum": list(METRICS)}})
def sales_report(month=None, outlet=None, channel=None, group_by="outlet", metric="net_sales") -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    o = resolve_outlet(outlet)
    df = d.sales[d.sales["month"].isin(months)]
    if o:
        df = df[df["Outlet"] == o]
    chans = None
    if channel and str(channel).lower() not in ("all", "none"):
        c = str(channel).lower()
        chans = ["Swiggy", "Zomato"] if c in ("delivery", "aggregator", "aggregators", "online") else \
            [x for x in d.sales["Channel"].unique() if x.lower().replace("-", "") in c.replace("-", "")
             or c.replace("-", "") in x.lower().replace("-", "")]
        if chans:
            df = df[df["Channel"].isin(chans)]
    metric = metric if metric in METRICS else "net_sales"
    group_by = group_by or "outlet"
    keys = {"outlet": "Outlet", "channel": "Channel", "month": "month", "weekday": "Day", "date": "Date"}
    scope = " · ".join(x for x in [mlabel, o, "/".join(chans) if chans else None] if x)

    def val(g):
        if metric == "aov":
            return g["Net sales"].sum() / max(g["Orders"].sum(), 1)
        return g[METRICS[metric]].sum()

    mname = "Avg order value (net)" if metric == "aov" else METRICS[metric]
    total = val(df)
    fmtv = (lambda v: f"{int(v):,}") if metric == "orders" else inr
    ans = Answer(title=f"{mname} · {scope}")
    ans.lines.append(f"<b>{mname}: {fmtv(total) if metric != 'aov' else inr(total)}</b>"
                     + (f" from {int(df['Orders'].sum()):,} orders" if metric not in ("orders", "aov") else ""))
    if group_by != "none" and group_by in keys:
        k = keys[group_by]
        g = df.groupby(k).apply(val, include_groups=False)
        if group_by in ("month", "date"):
            g = g.sort_index()
        elif group_by == "weekday":
            g = g.reindex([x for x in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] if x in g.index])
        else:
            g = g.sort_values(ascending=False)
        rows = []
        for idx, v in g.items():
            lab = pd.Timestamp(idx + "-01").strftime("%b %Y") if group_by == "month" else \
                (idx.strftime("%d %b") if group_by == "date" else str(idx))
            share = pct(v / total) if metric not in ("aov",) and total else ""
            rows.append([lab, fmtv(v) if metric != "aov" else inr(v), share] if metric != "aov" else [lab, inr(v)])
        if metric != "aov":
            rows.append(["Total", fmtv(total), "100%"])
        cols = [group_by.capitalize(), mname, "Share"] if metric != "aov" else [group_by.capitalize(), mname]
        ans.tables.append(Table("", cols, rows))
        if len(g) > 1:
            lab = lambda i: (pd.Timestamp(i + "-01").strftime("%b %Y") if group_by == "month" else
                             (i.strftime("%d %b") if group_by == "date" else str(i)))
            ans.lines.append(f"Highest: <b>{lab(g.idxmax())}</b> ({fmtv(g.max())}). Lowest: {lab(g.idxmin())} ({fmtv(g.min())}).")
    ans.sources.append(_src("Daily sales", df, f"POS rows, column '{METRICS.get(metric) or 'Net sales / Orders'}'"))
    if metric == "net_sales":
        ans.sources.append("Net sales = Gross sales - Discounts - Loyalty redeemed, before 5% GST (same basis as the Summary tab).")
    ans.data = {"metric": metric, "total": round(float(total), 2), "months": months, "outlet": o, "channel": chans}
    ans.followups = ["Which outlet did best last month?", "Break that down by channel"]
    return ans


@tool("Rank outlets for a month: net sales, growth vs the previous month, orders, average order value, "
      "delivery share and contribution after direct costs. Use for 'which outlet did best/worst', "
      "'top outlets', 'compare outlets'.",
      {"month": MONTH_P})
def outlet_performance(month="last month") -> Answer:
    d = load()
    months, mlabel = resolve_months(month or "last month")
    avail = sorted(d.sales["month"].unique())
    m = months[-1] if len(months) == 1 else None
    s = d.sales[d.sales["month"].isin(months)]
    g = s.groupby("Outlet").agg(net=("Net sales", "sum"), orders=("Orders", "sum"))
    deliv = s[s["Channel"].isin(["Swiggy", "Zomato"])].groupby("Outlet")["Net sales"].sum()
    g["aov"] = g["net"] / g["orders"]
    g["deliv"] = deliv / g["net"]
    prev = None
    if m and avail.index(m) > 0:
        pm = avail[avail.index(m) - 1]
        prev = d.sales[d.sales["month"] == pm].groupby("Outlet")["Net sales"].sum()
        g["growth"] = g["net"] / prev - 1
    seats = d.outlets.set_index("Outlet")["Seats"].astype(float)

    g = g.sort_values("net", ascending=False)

    best = g.index[0]
    ans = Answer(title=f"Outlet ranking · {mlabel}")
    line = f"<b>{best}</b> did best on sales: {inr(g.loc[best, 'net'])} net"
    if prev is not None:
        line += f" ({'+' if g.loc[best, 'growth'] >= 0 else ''}{pct(g.loc[best, 'growth'])} vs {pd.Timestamp(pm + '-01'):%b})"
    ans.lines.append(line + f", {pct(g.loc[best, 'net'] / g['net'].sum())} of the chain.")
    if prev is not None:
        gb, gw = g["growth"].idxmax(), g["growth"].idxmin()
        if (g["growth"] < 0).all():
            ans.lines.append(f"Every outlet sold less than in {pd.Timestamp(pm + '-01'):%b} (chain {pct(g['net'].sum() / prev.sum() - 1)}). "
                             f"Smallest drop: {gb} ({pct(g.loc[gb, 'growth'])}); biggest: {gw} ({pct(g.loc[gw, 'growth'])}).")
        else:
            ans.lines.append(f"Best growth: {gb} ({pct(g.loc[gb, 'growth'])}); weakest: {gw} ({pct(g.loc[gw, 'growth'])}).")
    spd = (g["net"] / seats.reindex(g.index)).dropna()
    if len(spd):
        ans.lines.append(f"Sales per seat leader: {spd.idxmax()} ({inr(spd.max())}/seat).")
    rows = [[short(o, 15), inr(r.net), (f"{'+' if r.growth >= 0 else ''}{pct(r.growth)}" if prev is not None else "-"),
             pct(r.net / g["net"].sum(), 1)] for o, r in g.iterrows()]
    rows.append(["Total", inr(g["net"].sum()), (pct(g["net"].sum() / prev.sum() - 1) if prev is not None else "-"), "100%"])
    ans.tables.append(Table("By net sales", ["Outlet", "Net sales", "vs prev", "Share"], rows,
                            note="Ranked on net sales (after discounts and loyalty, before GST), the basis of the Summary tab. "
                                 "Profit by outlet isn't possible from this data: most food is bought by the central kitchen "
                                 "and salaries aren't split by outlet."))
    ans.tables.append(Table("Detail", ["Outlet", "Orders", "AOV", "Delivery"],
                            [[short(o, 15), f"{int(r.orders):,}", inr(r.aov), pct(r.deliv, 0)] for o, r in g.iterrows()]))
    ans.sources += [_src("Daily sales", s, "net sales and orders"), "Outlets: seats per outlet"]
    ans.data = {"best_outlet": best, "net_sales": round(float(g.loc[best, "net"]), 2), "months": months,
                "ranking": {o: round(float(v), 2) for o, v in g["net"].items()}}
    ans.followups = [f"Tell me more about {best}", "Compare Zomato payouts to sales by outlet"]
    return ans


# =================================================================== AGGREGATORS
@tool("Swiggy/Zomato payouts vs sales. Use for: how much did Zomato/Swiggy pay us, does the payout match sales, "
      "short or missing payouts, commission taken, and per-outlet payout vs sales gaps (set by_outlet=true).",
      {"aggregator": AGG_P, "month": MONTH_P, "outlet": OUTLET_P,
       "by_outlet": {"type": "boolean", "description": "true to compare payouts to sales for each outlet"}},
      ["aggregator"])
def aggregator_reconciliation(aggregator="Zomato", month=None, outlet=None, by_outlet=False) -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    o = resolve_outlet(outlet)
    plats = ["Swiggy", "Zomato"] if str(aggregator).lower() in ("both", "all", "none", "") else \
        [p for p in ["Swiggy", "Zomato"] if p.lower() in str(aggregator).lower()] or ["Zomato"]
    P = d.payouts[d.payouts["Aggregator"].isin(plats)]
    if o:
        P = P[P["Outlet"] == o]
    name = " + ".join(plats)
    m_start = pd.Timestamp(months[0] + "-01")
    m_end = pd.Timestamp(months[-1] + "-01") + pd.offsets.MonthEnd(0)

    # (1) cash actually paid in the month: settlements whose payout date falls in the month
    paid = P[(P["Payout date"] >= m_start) & (P["Payout date"] <= m_end)]
    recd = paid["Amount received"].fillna(0).sum()
    bank_hits = d.bank[d.bank["utr"].isin(paid["UTR"].dropna())]
    # (2) sales of the month per POS
    pos = d.sales[d.sales["Channel"].isin(plats) & d.sales["month"].isin(months)]
    if o:
        pos = pos[pos["Outlet"] == o]
    pos_sales = pos["Net sales"].sum()
    # (3) settlements covering the month's sales days
    cov = P[(P["Period to"] >= m_start) & (P["Period from"] <= m_end)]
    cov_pos = 0.0
    for _, r in cov.iterrows():
        cov_pos += d.sales[(d.sales["Channel"] == r["Aggregator"]) & (d.sales["Outlet"] == r["Outlet"])
                           & d.sales["Date"].between(r["Period from"], r["Period to"])]["Net sales"].sum()
    nov = cov["Net order value"].sum()
    ded = {k: cov[k].sum() for k in ["Commission", "GST on commission", "Penalties", "Ads / promotions", "TDS 194-O"]}
    expected = cov["Payout expected"].sum()
    got = cov["Amount received"].fillna(0).sum()
    both = pd.concat([cov, paid]).drop_duplicates("Settlement ID")
    short_ = both[both["Status"] == "Short received"]
    missing = both[both["Status"] == "Not received"]
    pending = both[both["Status"].str.startswith("Pending")]
    unsettled_days = pos[pos["Date"] > P["Period to"].max()] if len(P) else pos.iloc[0:0]

    ans = Answer(title=f"{name} payouts vs sales · {mlabel}" + (f" · {o}" if o else ""))
    ans.lines.append(f"<b>{name} paid {inr(recd)} in {mlabel}</b> ({paid['Amount received'].notna().sum()} weekly "
                     f"settlements credited to the bank, for sales {paid['Period from'].min():%d %b}-{paid['Period to'].max():%d %b}).")
    ans.lines.append(f"Your POS shows <b>{inr(pos_sales)}</b> of {name} net sales in {mlabel}.")
    ans.lines.append("")
    tie = abs(nov - cov_pos) < 1
    ans.lines.append(f"<b>Does it match?</b> {'Yes on sales' if tie else 'NO'}: the {len(cov)} settlements covering "
                     f"{mlabel} sales ({cov['Period from'].min():%d %b}-{cov['Period to'].max():%d %b}) report order value "
                     f"{inr(nov)}, {'exactly' if tie else 'vs'} the POS {'figure' if tie else inr(cov_pos)} for those weeks. "
                     f"The payout is lower because of deductions:")
    total_ded = sum(ded.values())
    ans.tables.append(Table(f"Sales to payout bridge ({len(cov)} settlements for {mlabel} sales)", ["Item", "Amount", "% of sales"], [
        ["Order value (=POS)", inr(nov), "100%"],
        *[[k.replace("GST on commission", "GST on comm.").replace("Ads / promotions", "Ads").replace("TDS 194-O", "TDS 194-O"),
           "-" + inr(v), pct(v / nov) if nov else "-"] for k, v in ded.items()],
        ["Payout expected", inr(expected), pct(expected / nov) if nov else "-"],
        ["Received so far", inr(got), pct(got / nov) if nov else "-"],
    ]))
    probs = []
    if len(short_):
        probs.append(f"<b>{len(short_)} short payment(s)</b>: {inr(-short_['Difference'].sum())} less than the statement")
    if len(missing):
        probs.append(f"<b>{len(missing)} payout(s) not received</b>: {inr(missing['Payout expected'].sum())}")
    if len(pending):
        probs.append(f"{len(pending)} payout(s) not yet due: {inr(pending['Payout expected'].sum())} "
                     f"(due {pending['Payout date'].min():%d %b})")
    if probs:
        ans.lines.append("Gaps to chase: " + "; ".join(probs) + ".")
    else:
        ans.lines.append("Every settlement for these weeks arrived in full.")
    ans.lines.append(f"Effective {name} take: {pct(total_ded / nov) if nov else '-'} of order value.")
    if len(unsettled_days):
        ans.notes.append(f"Sales after {P['Period to'].max():%d %b} ({inr(unsettled_days['Net sales'].sum())}) are not in any settlement yet.")
    if abs(cov_pos - pos_sales) >= 1:
        ans.notes.append(f"Settlement weeks don't follow calendar months: the weeks above hold {inr(cov_pos)} of sales "
                         f"vs {inr(pos_sales)} for the calendar month, so compare week by week, not month vs month.")

    exc = both[both["Status"] != "Reconciled"]
    if len(exc):
        ans.tables.append(Table("Exceptions", ["Settlement", "Outlet", "Week to", "Expected", "Received", "Status"],
                                [[r["Settlement ID"], short(r["Outlet"], 12), f"{r['Period to']:%d %b}", inr(r["Payout expected"]),
                                  inr(r["Amount received"]) if pd.notna(r["Amount received"]) else "-",
                                  r["Status"] + (f" ({r['Remarks']})" if pd.notna(r["Remarks"]) else "")]
                                 for _, r in exc.sort_values("Period to").iterrows()]))

    if by_outlet or (not o and len(plats) == 1 and by_outlet is None):
        rows, gaps = [], {}
        for oo, c in cov.groupby("Outlet"):
            s_ = c["Net order value"].sum()
            r_ = c["Amount received"].fillna(0).sum()
            abn = (c["Payout expected"] - c["Amount received"].fillna(0))[~c["Status"].str.startswith("Pending")].sum()
            pend = c.loc[c["Status"].str.startswith("Pending"), "Payout expected"].sum()
            gaps[oo] = (s_ - r_, (s_ - r_) / s_, abn, pend, s_, r_)
        for oo, (gap, gp, abn, pend, s_, r_) in sorted(gaps.items(), key=lambda kv: -kv[1][0]):
            rows.append([short(oo, 14), inr(s_), inr(r_), inr(gap), pct(gp), inr(abn) if abn > 0.5 else "-"])
        tot_s = sum(v[4] for v in gaps.values()); tot_r = sum(v[5] for v in gaps.values())
        rows.append(["Total", inr(tot_s), inr(tot_r), inr(tot_s - tot_r), pct((tot_s - tot_r) / tot_s) if tot_s else "-",
                     inr(sum(v[2] for v in gaps.values()))])
        ans.tables.insert(0, Table(f"By outlet ({cov['Period from'].min():%d %b}-{cov['Period to'].max():%d %b} settlement weeks)",
                                   ["Outlet", "Sales", "Received", "Gap", "Gap %", "Short/unpaid"], rows,
                                   note="Gap = POS sales - money received. Most of it is commission and fees; "
                                        "'Short/unpaid' is money the aggregator still owes against its own statement."))
        big = max(gaps, key=lambda k: gaps[k][0])
        bigp = max(gaps, key=lambda k: gaps[k][1])
        bad = max(gaps, key=lambda k: gaps[k][2])
        ans.lines.insert(0, f"<b>Biggest gap: {big}</b>, {inr(gaps[big][0])} between sales and payout "
                            f"({pct(gaps[big][1])} of its sales)." +
                         (f" Highest as a % of sales: {bigp} ({pct(gaps[bigp][1])})." if bigp != big else "") +
                         (f" The gap that isn't fees: <b>{bad}</b>, {inr(gaps[bad][2])} short or unpaid." if gaps[bad][2] > 0.5 else ""))
        ans.data["gaps_by_outlet"] = {k: round(v[0], 2) for k, v in gaps.items()}

    ans.sources += [_src("Aggregator payouts", cov, f"{name} settlements covering {mlabel} sales"),
                    _src("Daily sales", pos, f"{name} channel POS rows"),
                    f"Bank statement: {len(bank_hits)} {name} credits matched by UTR in the narration "
                    f"(total {inr(bank_hits['Cr'].sum())}, equals 'Amount received')",
                    "Outlets: Swiggy/Zomato restaurant ID -> outlet"]
    ans.data.update({"aggregator": plats, "months": months, "paid_in_month": round(float(recd), 2),
                     "pos_sales_month": round(float(pos_sales), 2), "order_value_settled": round(float(nov), 2),
                     "expected": round(float(expected), 2), "received": round(float(got), 2),
                     "short": round(float(-short_["Difference"].sum()), 2), "not_received": round(float(missing["Payout expected"].sum()), 2)})
    ans.followups = ["Compare Zomato payouts to sales for each outlet in October. Which gap is biggest?",
                     "What about Swiggy?"]
    return ans


# =================================================================== VENDORS
@tool("What we owe vendors: unpaid and part-paid bills, overdue amounts and ageing as of 30 Nov 2026. "
      "Use for 'which vendors haven't we paid', 'how much do we owe', 'overdue vendors', or one vendor's bills.",
      {"only_overdue": {"type": "boolean", "description": "true to list only vendors with overdue bills"},
       "vendor": {"type": "string", "description": "A vendor name or ID to show bill-by-bill"},
       "location": {"type": "string", "description": "Bill-to location (outlet or Central Kitchen)"},
       "category": {"type": "string", "description": "e.g. Dairy, Packaging"}})
def vendor_payables(only_overdue=False, vendor=None, location=None, category=None) -> Answer:
    d = load()
    p = d.purchases.copy()
    scope = []
    if location:
        locs = p["Bill to"].unique()
        o = resolve_outlet(location)
        hit = [o] if o in locs else [l for l in locs if str(location).lower()[:5] in l.lower()]
        if hit:
            p = p[p["Bill to"].isin(hit)]
            scope.append("/".join(hit))
    if category:
        cats = p["Category"].unique()
        best = process.extractOne(str(category), cats, scorer=fuzz.partial_ratio)
        if best and best[1] > 70:
            p = p[p["Category"] == best[0]]
            scope.append(best[0])
    if vendor:
        return _vendor_detail(p, vendor)
    open_ = p[p["Balance due"] > 0.004]
    od = open_[open_["days_overdue"] > 0]
    by = open_.groupby(["Vendor ID", "Vendor"]).agg(bills=("Balance due", "size"), owed=("Balance due", "sum"),
                                                     oldest=("Due date", "min"), paid=("Amount paid", "sum"))
    by["overdue"] = od.groupby(["Vendor ID", "Vendor"])["Balance due"].sum().reindex(by.index).fillna(0)
    by["max_days"] = od.groupby(["Vendor ID", "Vendor"])["days_overdue"].max().reindex(by.index).fillna(0)
    never = p.groupby("Vendor ID")["Amount paid"].sum()
    if only_overdue:
        by = by[by["overdue"] > 0]
    by = by.sort_values("overdue" if only_overdue else "owed", ascending=False)

    buckets = [("Not yet due", open_["days_overdue"] <= 0), ("1-30 days", open_["days_overdue"].between(1, 30)),
               ("31-60 days", open_["days_overdue"].between(31, 60)), ("61-90 days", open_["days_overdue"].between(61, 90)),
               ("90+ days", open_["days_overdue"] > 90)]
    title = "Overdue vendor bills" if only_overdue else "Vendor payables"
    ans = Answer(title=f"{title} · as of {AS_OF:%d %b %Y}" + (f" · {', '.join(scope)}" if scope else ""))
    ans.lines.append(f"<b>You owe {inr(open_['Balance due'].sum())} to {open_['Vendor ID'].nunique()} vendors</b> "
                     f"across {len(open_)} unpaid or part-paid bills.")
    ans.lines.append(f"<b>{inr(od['Balance due'].sum())} is overdue</b> ({od['Vendor ID'].nunique()} vendors, {len(od)} bills); "
                     f"the oldest is {int(od['days_overdue'].max()) if len(od) else 0} days past due.")
    zero = [v for v in by.index if never.get(v[0], 0) == 0]
    if zero and not only_overdue:
        ans.lines.append(f"Not paid a single rupee yet ({len(zero)}): " + ", ".join(short(v[1], 30) for v in zero) + ".")
    ans.tables.append(Table("Ageing", ["Bucket", "Amount", "Bills"],
                            [[n, inr(open_.loc[m, "Balance due"].sum()), int(m.sum())] for n, m in buckets]))
    rows = [[short(v, 24), inr(r.owed), inr(r.overdue) if r.overdue else "-", f"{int(r.max_days)}d" if r.max_days else "-"]
            for (vid, v), r in by.iterrows()]
    rows.append(["Total", inr(by["owed"].sum()), inr(by["overdue"].sum()), ""])
    ans.tables.append(Table("By vendor", ["Vendor", "Owed", "Overdue", "Late"], rows))
    ans.sources += [_src("Purchase invoices", open_, "bills with 'Balance due' > 0; matched to vendors by Vendor ID"),
                    "Overdue = 'Due date' before 30 Nov 2026. Ties to the 'Vendor payables' tab vendor by vendor."]
    ans.notes += _issue_notes(("Purchase invoices", "vendor names differ"), ("Purchase invoices", "mixed date formats"))
    ans.data = {"total_owed": round(float(open_["Balance due"].sum()), 2), "overdue": round(float(od["Balance due"].sum()), 2),
                "vendors": int(open_["Vendor ID"].nunique()), "overdue_vendors": int(od["Vendor ID"].nunique())}
    ans.followups = ["What happens to cash if we pay all overdue vendors this week?", "Show bills for the top vendor"]
    return ans


def _vendor_detail(p: pd.DataFrame, vendor: str) -> Answer:
    d = load()
    v = d.vendors
    ids = []
    if re.fullmatch(r"[vV]\d{1,3}", str(vendor).strip()):
        ids = [f"V{int(str(vendor)[1:]):03d}"]
    else:
        names = dict(zip(v["Vendor ID"], v["Vendor name"]))
        q = str(vendor).lower().strip()
        exact = [i for i, n in names.items() if n.lower() == q]
        contains = [i for i, n in names.items() if q in n.lower() and i in set(p["Vendor ID"])]
        if exact or len(contains) == 1:
            return _vendor_detail(p, (exact or contains)[0])
        if len(contains) > 1:
            ids = contains
    if not ids:
        bill_names = p.groupby("Vendor name (as on bill)")["Vendor ID"].first().to_dict()
        cands = process.extract(str(vendor), {**names, **{f"b:{k}": k for k in bill_names}}, scorer=fuzz.WRatio, limit=6)
        ids = []
        for _, score, key in cands:
            vid = bill_names[key[2:]] if str(key).startswith("b:") else key
            if score >= 85 and vid not in ids:
                ids.append(vid)
        ids = [i for i in ids if i in set(p["Vendor ID"])] or ids[:1]
    if not ids:
        return Answer(title=f"No vendor called '{vendor}'",
                      lines=["I couldn't find that vendor. Ask 'which vendors do we owe' to see the list."])
    if len(ids) > 1:
        ans = Answer(title=f"Which '{vendor}'?")
        ans.lines.append(f"'{vendor}' matches {len(ids)} vendors. Their bills are kept apart by Vendor ID:")
        for i in ids:
            b = p[p["Vendor ID"] == i]
            ans.lines.append(f"• {i} {v.set_index('Vendor ID').loc[i, 'Vendor name']}: owes {inr(b['Balance due'].sum())}")
        ans.notes += _issue_notes(("Purchase invoices", "ambiguous vendor name"))
        ans.data = {"ambiguous": ids}
        return ans
    vid = ids[0]
    vm = v.set_index("Vendor ID").loc[vid]
    b = p[p["Vendor ID"] == vid].sort_values("Invoice date")
    ans = Answer(title=f"{vm['Vendor name']} ({vid})")
    ans.lines.append(f"{vm['Category']} · {int(vm['Credit days'])} days credit · {vm['Status']}"
                     + (f" · GSTIN {vm['GSTIN']}" if pd.notna(vm["GSTIN"]) else " · <b>no GSTIN on file</b>"))
    ans.lines.append(f"<b>Outstanding {inr(b['Balance due'].sum())}</b> of {inr(b['Invoice total'].sum())} billed; "
                     f"overdue {inr(b.loc[b['days_overdue'] > 0, 'Balance due'].sum())}.")
    ans.tables.append(Table("Bills", ["Invoice", "Date", "Total", "Due", "Balance", "Status"],
                            [[r["Vendor invoice no"], f"{r['Invoice date']:%d %b}", inr(r["Invoice total"]),
                              f"{r['Due date']:%d %b}", inr(r["Balance due"]),
                              r["Payment status"] + (f" ({int(r['days_overdue'])}d late)" if r["days_overdue"] > 0 and r["Balance due"] > 0 else "")]
                             for _, r in b.iterrows()]))
    alias = sorted(set(b["Vendor name (as on bill)"]) - {vm["Vendor name"]})
    if alias:
        ans.notes.append(f"Bills spell this vendor as: {', '.join(alias)}.")
    ans.sources.append(_src("Purchase invoices", b, f"Vendor ID {vid}"))
    ans.data = {"vendor": vid, "outstanding": round(float(b["Balance due"].sum()), 2)}
    return ans


# =================================================================== CASH
@tool("Cash position and a day-by-day forecast for the next days. Use for 'what happens to cash if we pay all "
      "overdue vendors this week', 'how much cash do we have', 'can we afford to pay X', bank balance.",
      {"pay": {"type": "string", "enum": ["overdue", "all_outstanding", "due_this_week", "none"],
               "description": "Which vendor bills to pay in the window"},
       "days": {"type": "integer", "description": "Forecast window in days (default 7)"},
       "extra_payment": {"type": "number", "description": "Any other one-off payment to model, in INR"}})
def cash_forecast(pay="overdue", days=7, extra_payment=0) -> Answer:
    d = load()
    days = int(days or 7)
    start = AS_OF + timedelta(days=1)
    end = AS_OF + timedelta(days=days)
    bank_close = float(d.bank["Balance"].iloc[-1])
    p = d.purchases[d.purchases["Balance due"] > 0.004]
    overdue = p[p["days_overdue"] > 0]
    due_win = p[(p["Due date"] >= AS_OF) & (p["Due date"] <= end) & (p["days_overdue"] <= 0)]
    pay = pay or "overdue"
    pay_now = {"overdue": overdue, "all_outstanding": p, "due_this_week": pd.concat([overdue, due_win]),
               "none": p.iloc[0:0]}.get(pay, overdue)

    events = []  # (date, label, amount, kind)  kind: known / estimate
    if len(pay_now):
        events.append((start, f"Vendor payments ({pay_now['Vendor ID'].nunique()} vendors, {len(pay_now)} bills)",
                       -pay_now["Balance due"].sum(), "decision"))
    if extra_payment:
        events.append((start, "Other payment you asked about", -float(extra_payment), "decision"))
    # Nov 30 card/UPI sales settle next day
    last = d.sales[d.sales["Date"] == AS_OF]
    mdr = 1 - d.bank[d.bank["category"] == "Card settlement"]["Cr"].sum() / d.sales[d.sales["Date"] < AS_OF]["Card"].sum()
    events.append((start, f"Card+UPI settlement of {AS_OF:%d %b} sales", last["UPI"].sum() + last["Card"].sum() * (1 - mdr), "known"))
    agg = d.payouts[d.payouts["Status"].str.startswith("Pending") & d.payouts["Payout date"].between(start, end)]
    for dt, g in agg.groupby("Payout date"):
        events.append((dt, f"{'/'.join(g['Aggregator'].unique())} payouts ({len(g)})", g["Payout expected"].sum(), "known"))
    cat = d.catering[(d.catering["Balance"] > 0) & d.catering["Due date"].between(start, end)]
    for _, r in cat.iterrows():
        events.append((r["Due date"], f"Catering due: {short(r['Client'], 18)}", r["Balance"], "expected"))
    # recurring outflows, from the last three months of the bank statement
    sal = d.bank[d.bank["category"] == "Salaries"]
    rent = d.bank[d.bank["category"] == "Rent"]
    powr = d.bank[d.bank["category"] == "Electricity"]
    gst = d.bank[d.bank["category"] == "GST paid"]
    for df_, label, day in [(sal, "Salaries (same as last month)", None), (rent, "Rent, 9 premises", None),
                            (powr, "BESCOM power bills (3-month avg)", None), (gst, "GST payment (last month's)", None)]:
        last_m = df_[df_["month"] == df_["month"].max()]
        dt = last_m["Txn date"].iloc[0] + pd.DateOffset(months=1)
        amt = last_m["Dr"].sum() if "avg" not in label else df_.groupby("month")["Dr"].sum().mean()
        if start <= dt <= end:
            events.append((dt, label, -amt, "recurring"))
    # daily takings (estimate): average daily non-aggregator collections in the last month
    lm = d.bank[(d.bank["month"] == d.bank["month"].max()) & d.bank["category"].isin(["Card settlement", "UPI settlement", "Cash deposit"])]
    daily = lm["Cr"].sum() / AS_OF.day
    events.append((end, f"Daily takings, {days - 1} more days (Nov avg {inr(daily)}/day)", daily * (days - 1), "estimate"))
    events.sort(key=lambda e: e[0])

    bal, low, low_d = bank_close, bank_close, AS_OF
    rows = [[f"{AS_OF:%d %b}", "Bank balance (statement)", "", inr(bank_close)]]
    for dt, label, amt, kind in events:
        bal += amt
        if bal < low:
            low, low_d = bal, dt
        rows.append([f"{dt:%d %b}", label + (" ~" if kind == "estimate" else ""), ("+" if amt >= 0 else "") + inr(amt), inr(bal)])
    known_only = bank_close + sum(a for _, _, a, k in events if k in ("decision", "known", "recurring"))

    ans = Answer(title=f"Cash if you pay {'all overdue vendors' if pay == 'overdue' else pay.replace('_', ' ')} · next {days} days")
    ans.lines.append(f"Bank balance on {AS_OF:%d %b}: <b>{inr(bank_close)}</b>.")
    if len(pay_now):
        ans.lines.append(f"Paying {pay_now['Vendor ID'].nunique()} vendors {inr(pay_now['Balance due'].sum())} takes it to "
                         f"<b>{inr(bank_close - pay_now['Balance due'].sum() - (extra_payment or 0))}</b> straight away.")
    ans.lines.append(f"With the week's known flows (salaries, rent, payouts due in), the balance is about "
                     f"<b>{inr(bal)}</b> on {end:%d %b} and never drops below {inr(low)} ({low_d:%d %b}).")
    verdict = "comfortably affordable" if low > 2_500_000 else ("affordable but tight" if low > 0 else "NOT affordable without new money")
    ans.lines.append(f"Verdict: <b>{verdict}</b>. Without counting any new takings, you'd end at {inr(known_only)}.")
    if pay == "overdue" and len(due_win):
        ans.lines.append(f"Another {inr(due_win['Balance due'].sum())} of bills falls due by {end:%d %b} "
                         f"({due_win['Vendor ID'].nunique()} vendors), not included above.")
    ans.tables.append(Table("Day by day", ["Date", "What", "Amount", "Balance"], rows))
    ans.notes.append(f"Card settlements arrive net of ~{pct(mdr)} card fee (MDR), measured from Sep-Nov. "
                     "Lines marked ~ are estimates; everything else comes from the sheet.")
    od_agg = d.payouts[d.payouts["Status"] == "Not received"]
    if len(od_agg):
        ans.notes.append(f"Not counted: {inr(od_agg['Payout expected'].sum())} of Zomato payouts that never arrived, "
                         f"and {inr(d.catering.loc[(d.catering['Balance'] > 0) & (d.catering['Due date'] < AS_OF), 'Balance'].sum())} of overdue catering bills. Chasing them adds headroom.")
    ans.sources += [f"Bank statement: closing balance row {int(d.bank['_row'].iloc[-1])}; salaries, rent, BESCOM, GST rows for the run-rate",
                    _src("Purchase invoices", pay_now, "bills paid in this scenario"),
                    _src("Aggregator payouts", agg, "pending settlements"), _src("Catering invoices", cat, "due in window")]
    ans.data = {"bank_close": bank_close, "pay_amount": round(float(pay_now["Balance due"].sum()), 2),
                "end_balance": round(bal, 2), "low": round(low, 2)}
    ans.followups = ["Which vendors are overdue?", "What if we pay everything we owe?"]
    return ans


@tool("Catering receivables: what corporate/event clients owe us, overdue catering invoices, collections.",
      {"only_overdue": {"type": "boolean"}, "client": {"type": "string"}})
def catering_receivables(only_overdue=False, client=None) -> Answer:
    d = load()
    c = d.catering.copy()
    if client:
        best = process.extractOne(str(client), c["Client"].unique(), scorer=fuzz.WRatio)
        if best and best[1] > 70:
            c = c[c["Client"] == best[0]]
    open_ = c[c["Balance"] > 0.004]
    od = open_[open_["Due date"] < AS_OF]
    view = od if only_overdue else open_
    ans = Answer(title=f"Catering receivables · as of {AS_OF:%d %b %Y}")
    ans.lines.append(f"<b>Clients owe {inr(open_['Balance'].sum())}</b> on {len(open_)} invoices "
                     f"(billed {inr(c['Invoice total'].sum())}, received {inr(c['Amount received'].sum())}).")
    ans.lines.append(f"<b>{inr(od['Balance'].sum())} is overdue</b> on {len(od)} invoices"
                     + (f"; worst: {od.sort_values('Due date').iloc[0]['Client']} ({inr(od.sort_values('Due date').iloc[0]['Balance'])}, "
                        f"due {od.sort_values('Due date').iloc[0]['Due date']:%d %b})." if len(od) else "."))
    ans.tables.append(Table("Open invoices", ["Invoice", "Client", "Due", "Balance", "Status"],
                            [[r["Invoice no"].replace("NO/CAT/", ""), short(r["Client"], 18), f"{r['Due date']:%d %b}",
                              inr(r["Balance"]), r["Status"]] for _, r in view.sort_values("Due date").iterrows()]))
    by = open_.groupby("Client")["Balance"].sum().sort_values(ascending=False)
    ans.lines.append(f"Biggest debtor: {by.index[0]} ({inr(by.iloc[0])})." if len(by) else "")
    ans.sources.append(_src("Catering invoices", c))
    ans.notes += _issue_notes(("Catering invoices", None))
    ans.data = {"open": round(float(open_["Balance"].sum()), 2), "overdue": round(float(od["Balance"].sum()), 2)}
    return ans


@tool("Cash and UPI controls per outlet: cash billed vs deposited, petty cash spent, cash not yet deposited, "
      "UPI wrongly billed as cash, cashier variances. Use for 'is any cash missing', 'cash leakage', 'petty cash'.",
      {"outlet": OUTLET_P, "month": MONTH_P})
def cash_controls(outlet=None, month=None) -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    o = resolve_outlet(outlet)
    s = d.sales[d.sales["month"].isin(months)]
    v = d.variance[d.variance["Date"].dt.strftime("%Y-%m").isin(months)]
    pc = d.petty[d.petty["Date"].dt.strftime("%Y-%m").isin(months)]
    dep = d.bank[(d.bank["category"] == "Cash deposit") & d.bank["month"].isin(months)]
    t = pd.DataFrame({"pos_cash": s.groupby("Outlet")["Cash"].sum()})
    t["var"] = v.groupby("Outlet")["Cash difference"].sum()
    t["petty"] = pc.groupby("Outlet")["Amount"].sum()
    t["dep"] = dep.groupby("Outlet")["Cr"].sum()
    t["upi_as_cash"] = v[v["Cashier remarks"].fillna("").str.contains("cash key|billed as cash|entered cash|rung as cash", case=False)] \
        .groupby("Outlet")["UPI difference"].sum()
    t = t.fillna(0)
    t["undeposited"] = t["pos_cash"] + t["var"] - t["petty"] - t["dep"]
    if o:
        t = t.loc[[o]]
    t = t.sort_values("undeposited", ascending=False)
    ans = Answer(title=f"Cash controls · {mlabel}" + (f" · {o}" if o else ""))
    ans.lines.append(f"Cash billed on POS {inr(t['pos_cash'].sum())}; counted at closing {inr(t['pos_cash'].sum() + t['var'].sum())}; "
                     f"petty cash spent {inr(t['petty'].sum())}; deposited {inr(t['dep'].sum())}.")
    ans.lines.append(f"<b>Cash still at counters / not deposited: {inr(t['undeposited'].sum())}</b>."
                     + (" Part of this is the last 2-3 days' takings, which are deposited every 2-3 days." if months[-1] == "2026-11" else ""))
    ans.lines.append(f"Cashier count differences: {inr(t['var'].sum())} net on cash. "
                     f"UPI payments wrongly billed as cash: {inr(t['upi_as_cash'].sum())} (the money is fine, the POS tender is wrong).")
    ans.tables.append(Table("By outlet", ["Outlet", "Cash billed", "Short/over", "Petty", "Not deposited"],
                            [[short(i, 14), inr(r.pos_cash), inr(r["var"]), inr(r.petty), inr(r.undeposited)] for i, r in t.iterrows()]))
    nb = pc[pc["Bill available"].astype(str).str.lower() != "yes"]
    if o:
        nb = nb[nb["Outlet"] == o]
    ans.lines.append(f"Petty cash without a bill: {inr(nb['Amount'].sum())} ({len(nb)} spends).")
    ans.sources += [_src("Daily sales", s, "Cash column"), _src("Cash-UPI variance", v), _src("Petty cash", pc),
                    _src("Bank statement", dep, "CASH DEP / CASH DEPOSIT BY rows")]
    ans.notes += _issue_notes(("Bank statement", "cash deposit without outlet"), ("Cash-UPI variance", None), ("Petty cash", "outlet given as code"))
    ans.data = {"undeposited": round(float(t["undeposited"].sum()), 2)}
    return ans


@tool("Bank statement view: opening/closing balance, money in and out by type (salaries, rent, power, GST, vendors, "
      "UPI, card, cash, aggregators, catering) for a month. Use for spending, expenses, cash flow, burn questions.",
      {"month": MONTH_P})
def bank_summary(month=None) -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    b = d.bank[d.bank["month"].isin(months) & (d.bank["category"] != "Opening balance")]
    first = d.bank[d.bank["month"].isin(months)].iloc[0]
    opening = first["Balance"] + first["Dr"] - first["Cr"] if first["category"] != "Opening balance" else first["Balance"]
    closing = d.bank[d.bank["month"].isin(months)]["Balance"].iloc[-1]
    ins = b.groupby("category")["Cr"].sum()
    outs = b.groupby("category")["Dr"].sum()
    ins, outs = ins[ins > 0].sort_values(ascending=False), outs[outs > 0].sort_values(ascending=False)
    ans = Answer(title=f"Bank (HDFC current a/c) · {mlabel}")
    ans.lines.append(f"Opening {inr(opening)} → closing <b>{inr(closing)}</b>; in {inr(ins.sum())}, out {inr(outs.sum())}, "
                     f"net {'+' if ins.sum() >= outs.sum() else ''}{inr(ins.sum() - outs.sum())}.")
    ans.tables.append(Table("Money in", ["Type", "Amount", "Share"], [[k, inr(v), pct(v / ins.sum())] for k, v in ins.items()]))
    ans.tables.append(Table("Money out", ["Type", "Amount", "Share"], [[k, inr(v), pct(v / outs.sum())] for k, v in outs.items()]))
    ans.sources.append(_src("Bank statement", b, "classified from the narration"))
    ans.data = {"opening": round(float(opening), 2), "closing": round(float(closing), 2),
                "in": round(float(ins.sum()), 2), "out": round(float(outs.sum()), 2)}
    return ans


@tool("Spend on purchases (vendor bills, accrual basis) by category, location or vendor for a month.",
      {"month": MONTH_P, "group_by": {"type": "string", "enum": ["category", "location", "vendor"]},
       "location": {"type": "string"}})
def purchases_report(month=None, group_by="category", location=None) -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    p = d.purchases[d.purchases["Invoice date"].dt.strftime("%Y-%m").isin(months)]
    if location:
        o = resolve_outlet(location)
        hit = [l for l in p["Bill to"].unique() if l == o or str(location).lower()[:5] in l.lower()]
        p = p[p["Bill to"].isin(hit)]
    k = {"category": "Category", "location": "Bill to", "vendor": "Vendor"}.get(group_by or "category", "Category")
    g = p.groupby(k).agg(total=("Invoice total", "sum"), taxable=("Taxable value", "sum"), n=("Invoice total", "size")) \
        .sort_values("total", ascending=False)
    ans = Answer(title=f"Purchases by {group_by or 'category'} · {mlabel}")
    ans.lines.append(f"<b>{inr(p['Invoice total'].sum())}</b> billed on {len(p)} purchase invoices "
                     f"({inr(p['Taxable value'].sum())} before GST; GST {inr((p['CGST'] + p['SGST'] + p['IGST']).sum())}).")
    rows = [[short(i, 22), inr(r.total), int(r.n)] for i, r in g.iterrows()] + [["Total", inr(g["total"].sum()), int(g["n"].sum())]]
    ans.tables.append(Table("", [k, "Invoice total", "Bills"], rows))
    ans.sources.append(_src("Purchase invoices", p, "by invoice date (mixed date formats normalised)"))
    ans.data = {"total": round(float(p["Invoice total"].sum()), 2)}
    return ans


@tool("One-page view of a single outlet for a month: sales by channel, growth, aggregator payout problems, "
      "cash issues, purchases, rent and power. Use for 'how is <outlet> doing', 'tell me about <outlet>'.",
      {"outlet": OUTLET_P, "month": MONTH_P}, ["outlet"])
def outlet_profile(outlet, month="last month") -> Answer:
    d = load()
    o = resolve_outlet(outlet)
    if not o:
        return Answer(title="Outlet not found", lines=[f"I couldn't match '{outlet}' to an outlet. Outlets: {', '.join(d.outlet_names)}."])
    months, mlabel = resolve_months(month or "last month")
    s = d.sales[(d.sales["Outlet"] == o) & d.sales["month"].isin(months)]
    om = d.outlets.set_index("Outlet").loc[o]
    ans = Answer(title=f"{o} ({om['Outlet code']}) · {mlabel}")
    ans.lines.append(f"{om['Format']}, {om['Seats']} seats · manager {om['Outlet manager']}")
    ans.lines.append(f"<b>Net sales {inr(s['Net sales'].sum())}</b> from {int(s['Orders'].sum()):,} orders "
                     f"(AOV {inr(s['Net sales'].sum() / max(s['Orders'].sum(), 1))}); discounts {inr(s['Discounts'].sum())}.")
    ch = s.groupby("Channel")["Net sales"].sum().sort_values(ascending=False)
    ans.tables.append(Table("By channel", ["Channel", "Net sales", "Share"], [[k, inr(v), pct(v / ch.sum())] for k, v in ch.items()]))
    agg = aggregator_reconciliation("both", month, o)
    issues = [l for l in agg.lines if l.startswith("Gaps to chase")]
    ans.lines += [f"Aggregators: {i.replace('Gaps to chase: ', '')}" for i in issues] or ["Aggregators: all payouts for these weeks received in full."]
    cc = cash_controls(o, month)
    ans.lines.append(cc.lines[1].replace("<b>", "").replace("</b>", "") if len(cc.lines) > 1 else "")
    ans.sources += [_src("Daily sales", s), *agg.sources[:1], *cc.sources[1:3]]
    ans.data = {"outlet": o, "net_sales": round(float(s["Net sales"].sum()), 2)}
    return ans


@tool("Data quality report: what was messy in the sheet, what was fixed, and which reconciliations pass. "
      "Use for 'is the data clean', 'what problems are in the data', 'how do you check the numbers'.", {})
def data_quality() -> Answer:
    d = load()
    ans = Answer(title="Data checks and clean-up")
    from .checks import run_checks
    res = run_checks()
    ok = sum(1 for r in res if r[1])
    ans.lines.append(f"<b>{ok}/{len(res)} reconciliation checks pass.</b>")
    ans.tables.append(Table("Checks", ["Check", "Result"], [[c, "PASS" if p else "FAIL " + det] for c, p, det in res]))
    ans.lines.append("")
    ans.lines.append("<b>What I cleaned or flagged</b>")
    for i in d.issues:
        ans.lines.append(f"• {i.sheet}: {i.detail}" + (f" ({inr(i.amount)})" if i.amount else "") + ".")
    ans.sources.append("All 13 tabs; each fix keeps the original sheet row number.")
    return ans


@tool("Search bank transactions or purchase bills by text (vendor, client, UTR, invoice no) and/or amount.",
      {"text": {"type": "string"}, "month": MONTH_P, "min_amount": {"type": "number"}}, ["text"])
def search_transactions(text, month=None, min_amount=None) -> Answer:
    d = load()
    months, mlabel = resolve_months(month)
    q = str(text).upper()
    b = d.bank[d.bank["month"].isin(months) & (d.bank["Narration"].str.upper().str.contains(re.escape(q[:20]), na=False)
                                               | d.bank["Ref no"].fillna("").str.upper().str.contains(re.escape(q), na=False))]
    if min_amount:
        b = b[(b["Dr"] + b["Cr"]) >= float(min_amount)]
    ans = Answer(title=f"Bank lines matching '{text}' · {mlabel}")
    ans.lines.append(f"{len(b)} lines: in {inr(b['Cr'].sum())}, out {inr(b['Dr'].sum())}.")
    ans.tables.append(Table("", ["Date", "Narration", "Amount"],
                            [[f"{r['Txn date']:%d %b}", r["Narration"][:34], ("+" if r["Cr"] else "-") + inr(r["Cr"] or r["Dr"])]
                             for _, r in b.iterrows()]))
    ans.sources.append(_src("Bank statement", b))
    return ans


@tool("Headline snapshot of the whole business for a month: sales and growth, best outlet, bank balance, what we owe "
      "vendors, what clients and aggregators owe us. Use for 'how are we doing', 'overview', 'give me a summary'.",
      {"month": MONTH_P})
def business_snapshot(month="last month") -> Answer:
    d = load()
    months, mlabel = resolve_months(month or "last month")
    perf = outlet_performance(month or "last month")
    vp = vendor_payables()
    cr = catering_receivables()
    P = d.payouts
    s = d.sales[d.sales["month"].isin(months)]
    ch = s.groupby("Channel")["Net sales"].sum()
    ans = Answer(title=f"Business snapshot · {mlabel}")
    ans.lines.append(f"<b>Net sales {inr(s['Net sales'].sum())}</b> from {int(s['Orders'].sum()):,} orders; "
                     f"delivery apps {pct((ch.get('Swiggy', 0) + ch.get('Zomato', 0)) / ch.sum())} of sales.")
    ans.lines.append(perf.lines[0])
    if len(perf.lines) > 1 and "Every outlet" in perf.lines[1]:
        ans.lines.append(perf.lines[1])
    ans.lines.append(f"Bank balance {inr(d.bank['Balance'].iloc[-1])} on {AS_OF:%d %b}.")
    ans.lines.append(f"We owe vendors {inr(vp.data['total_owed'])}, of which <b>{inr(vp.data['overdue'])} is overdue</b>.")
    ans.lines.append(f"Catering clients owe us {inr(cr.data['open'])} ({inr(cr.data['overdue'])} overdue); "
                     f"Swiggy/Zomato owe {inr(P.loc[P['Amount received'].isna(), 'Payout expected'].sum())} "
                     f"(incl. {inr(P.loc[P['Status'] == 'Not received', 'Payout expected'].sum())} that never arrived) "
                     f"plus {inr(-P['Difference'].fillna(0).sum())} paid short.")
    ans.tables.append(Table("Sales by channel", ["Channel", "Net sales", "Share"],
                            [[k, inr(v), pct(v / ch.sum())] for k, v in ch.sort_values(ascending=False).items()]))
    ans.sources += [_src("Daily sales", s), "Vendor payables / Purchase invoices, Catering invoices, Aggregator payouts, "
                    "Bank statement (same figures as the Summary tab's open balances)"]
    ans.data = {"net_sales": round(float(s["Net sales"].sum()), 2), "best_outlet": perf.data["best_outlet"]}
    ans.followups = ["Which vendors are overdue?", "Which outlet did best last month?"]
    return ans


def schemas() -> list[dict]:
    return [t["schema"] for t in TOOLS.values()]


def run(name: str, args: dict) -> Answer:
    fn = TOOLS[name]["fn"]
    import inspect
    sig = inspect.signature(fn)
    clean = {k: v for k, v in (args or {}).items() if k in sig.parameters and v not in (None, "")}
    return fn(**clean)
