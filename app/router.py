"""Keyword router: answers the common questions with no LLM at all.
Used when no API key is set, when the LLM fails, and as a cross-check in tests.
Also resolves short follow-ups ('what about Swiggy?', 'and for Indiranagar?') against the last question."""
from __future__ import annotations

import re

from .data import load, OutletResolver

MONTH_WORDS = r"\b(jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?)\b"


def find_month(t: str) -> str | None:
    t = t.lower()
    if re.search(r"last month|previous month|this month|latest month|recent month", t):
        return "last month"
    if re.search(r"\b(all months|overall|whole period|three months|3 months|quarter|so far|total)\b", t):
        return "all"
    ms = re.findall(MONTH_WORDS, t)
    return " ".join(m[0] for m in ms) if ms else None


def find_outlet(t: str) -> str | None:
    d = load()
    res = OutletResolver(d.outlets)
    low = t.lower()
    for name in d.outlet_names:
        if name.lower() in low or name.lower().replace(" ", "") in low.replace(" ", ""):
            return name
    for m in re.findall(r"\bblr0?\d\b", low):
        return res(m.upper())
    words = re.findall(r"[a-z]+", low)
    for w in words + [a + b for a, b in zip(words, words[1:])]:
        if len(w) >= 5:
            o = res(w)
            if o:
                return o
    for alias in ["hsr", "ecity", "e city", "jp nagar", "jpnagar"]:
        if re.search(rf"\b{alias}\b", low):
            return res(alias.replace(" ", ""))
    return None


def find_agg(t: str) -> str | None:
    t = t.lower()
    z, s = "zomato" in t, "swiggy" in t
    if z and s or re.search(r"\b(aggregators|both)\b", t):
        return "both"
    return "Zomato" if z else ("Swiggy" if s else None)


def route(text: str, last: dict | None = None) -> tuple[str, dict] | None:
    """Return (tool_name, args) or None. Missing arguments are carried over from the last
    question when it used the same tool, so 'what about Swiggy?' keeps the month."""
    r = _route(text, last)
    if r and last and _is_followup(text):
        if r[0] == last["tool"]:
            merged = {k: v for k, v in last.get("args", {}).items() if k not in ("vendor", "text", "client")}
            merged.update({k: v for k, v in r[1].items() if v not in (None, False, "")})
            return r[0], merged
        if "month" in r[1] and not r[1].get("month") and last.get("args", {}).get("month") \
                and re.match(r"\s*(and|what about|how about|same|now|only|just|also)\b", text.lower()):
            r[1]["month"] = last["args"]["month"]  # keep the period the user was talking about
    return r


def _is_followup(text: str) -> bool:
    return len(text.split()) <= 5 or bool(re.match(r"\s*(and|what about|how about|same|now|only|just|also|for)\b", text.lower()))


GENERIC = {"sri", "shri", "shree", "and", "&", "pvt", "ltd", "private", "limited", "traders", "agencies", "co.",
           "co", "enterprises", "sons", "the", "works", "services", "supplies", "products", "distributors", "stores"}


def find_vendor(text: str) -> str | None:
    """Vendor named in free text. Returns the full name if one vendor fits best, or the shared words
    (e.g. 'green valley') if several vendors fit equally, so the caller can show the choice."""
    from rapidfuzz import fuzz
    d = load()
    toks = re.findall(r"[a-z]+", text.lower())
    scored = []
    for name in d.vendors["Vendor name"]:
        words = [w for w in re.findall(r"[a-z]+", name.lower()) if w not in GENERIC]
        hit = [w for w in words if any(len(t) >= 3 and fuzz.ratio(w, t) >= 85 for t in toks)]
        if hit and (len(hit) >= 2 or (len(hit[0]) >= 5 and hit[0] in words[:1])):
            scored.append((len(hit), len(hit) / len(words), name, tuple(hit)))
    if not scored:
        return None
    scored.sort(reverse=True)
    top = [x for x in scored if x[0] == scored[0][0]]
    if len(top) == 1 or top[0][1] > top[1][1]:
        return top[0][2]
    return " ".join(top[0][3])


def _route(text: str, last: dict | None = None) -> tuple[str, dict] | None:
    t = text.lower().strip()
    month, outlet, agg = find_month(t), find_outlet(t), find_agg(t)
    by_outlet = bool(re.search(r"each outlet|per outlet|by outlet|every outlet|outlet[- ]wise|which outlet|for each", t))

    if re.search(r"overdue|owe|payable|unpaid|haven'?t paid|not paid|pending bills|dues", t) and \
            re.search(r"cash|afford|bank|what happens|if we pay|pay (them|all|everything)|balance", t):
        pay = "all_outstanding" if re.search(r"everything|all (we owe|bills|outstanding)", t) else "overdue"
        return "cash_forecast", {"pay": pay}
    if agg or re.search(r"payout|settlement|aggregator|commission", t):
        return "aggregator_reconciliation", {"aggregator": agg or (last or {}).get("args", {}).get("aggregator", "both"),
                                             "month": month, "outlet": outlet if not by_outlet else None,
                                             "by_outlet": by_outlet or "gap" in t}
    m = re.search(r"\bv\s?0*(\d{1,3})\b", t)
    if m and int(m.group(1)) <= 100:
        return "vendor_payables", {"vendor": f"V{int(m.group(1)):03d}"}
    vend = find_vendor(text)
    if vend and not re.search(r"which vendors|all vendors", t):
        return "vendor_payables", {"vendor": vend}
    if re.search(r"vendor|supplier|payable|owe|bills? (due|pending)|creditor", t):
        m = re.search(r"(?:vendor|supplier|bills? (?:of|from|for))\s+([A-Z][\w&. ]{3,})", text)
        return "vendor_payables", {"only_overdue": bool(re.search(r"overdue|late|past due", t)),
                                   "vendor": m.group(1).strip() if m and not re.search(r"haven|have|are|is|we", m.group(1).lower()) else None,
                                   "location": outlet}
    if re.search(r"day of (the )?week|weekday|weekend|which day", t):
        return "sales_report", {"month": month, "group_by": "weekday",
                                "metric": "orders" if "orders" in t else "net_sales"}
    if re.search(r"\bgst\b", t) and re.search(r"collect|charged|output|sales", t):
        return "sales_report", {"month": month, "group_by": "month", "metric": "gst"}
    if re.search(r"how (are|is) (we|the business|business)|overview|snapshot|dashboard|summary of|kpi|health", t):
        return "business_snapshot", {"month": month or "last month"}
    if re.search(r"catering|receivable|clients? owe|debtor", t):
        return "catering_receivables", {"only_overdue": "overdue" in t}
    if re.search(r"forecast|afford|cash position|cash flow next|runway|this week|next week", t):
        return "cash_forecast", {"pay": "none" if "vendor" not in t else "overdue"}
    if re.search(r"petty|deposit|cash (missing|short|leak|control)|variance|cashier|upi.*cash|leakage|theft", t):
        return "cash_controls", {"outlet": outlet, "month": month}
    if re.search(r"bank|balance|expense|spend(ing)?|salar|rent|electricity|bescom|gst paid|money (in|out)|burn", t) \
            and not re.search(r"purchase", t):
        if re.search(r"\b(find|search|show)\b.*\b(transaction|payment|entry|entries)\b", t):
            return "search_transactions", {"text": text.split()[-1], "month": month}
        return "bank_summary", {"month": month}
    if re.search(r"purchase|bought|procure|raw material|food cost", t):
        gb = "location" if re.search(r"location|outlet|kitchen", t) else ("vendor" if "vendor" in t else "category")
        return "purchases_report", {"month": month, "group_by": gb}
    if re.search(r"clean|messy|data quality|errors? in|issues? in|check (the )?numbers|reconcil", t):
        return "data_quality", {}
    if re.search(r"\b(best|worst|top|bottom|rank|ranking|leader|perform)", t) or ("which outlet" in t):
        return "outlet_performance", {"month": month or "last month"}
    if outlet and re.search(r"how (is|was|did)|doing|about|summary|overview|profile|tell me", t):
        return "outlet_profile", {"outlet": outlet, "month": month or "last month"}
    if re.search(r"sales|revenue|orders|turnover|aov|average order|discount|business|sold", t):
        gb = "channel" if re.search(r"channel|dine|takeaway|delivery", t) else \
            "month" if re.search(r"month|trend|monthly", t) else \
            "weekday" if re.search(r"weekday|day of (the )?week|weekend", t) else \
            "date" if re.search(r"daily|per day|each day", t) else ("channel" if outlet else "outlet")
        metric = "orders" if re.search(r"\borders\b", t) and "average" not in t else \
            "aov" if re.search(r"aov|average order", t) else "discounts" if "discount" in t else \
            "gst" if "gst" in t else "net_sales"
        ch = next((c for c in ["dine-in", "takeaway", "swiggy", "zomato", "catering", "delivery"] if c in t.replace("dine in", "dine-in")), None)
        return "sales_report", {"month": month, "outlet": outlet, "group_by": gb, "metric": metric, "channel": ch}

    # follow-up: no intent words, but new entities -> re-run the last tool with them swapped in
    if last and (month or outlet or agg or by_outlet):
        args = dict(last.get("args", {}))
        if month:
            args["month"] = month
        if outlet:
            args["outlet" if last["tool"] != "vendor_payables" else "location"] = outlet
        if agg and last["tool"] == "aggregator_reconciliation":
            args["aggregator"] = agg
        if by_outlet and last["tool"] == "aggregator_reconciliation":
            args["by_outlet"] = True
            args.pop("outlet", None)
        return last["tool"], args
    return None
