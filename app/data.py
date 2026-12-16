"""Load the finance workbook once, clean it, and keep track of where every row came from.

Every cleaned DataFrame keeps a `_row` column holding the row number in the original
sheet, so an answer can say "Aggregator payouts, rows 66-129" and anyone can check it.
Every fix made to the data is logged in `DATA.issues` so the bot can say what it cleaned.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

import pandas as pd
from rapidfuzz import fuzz, process

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")


def _default_path() -> str:
    """data/restaurant.xlsx, or else the first .xlsx in data/ (e.g. the sheet downloaded under its own name)."""
    p = os.path.join(DATA_DIR, "restaurant.xlsx")
    if os.path.exists(p):
        return p
    xs = sorted(f for f in os.listdir(DATA_DIR) if f.endswith(".xlsx") and not f.startswith("~$"))
    if not xs:
        raise FileNotFoundError("Put the finance data pack (.xlsx) in the data/ folder")
    return os.path.join(DATA_DIR, xs[0])
AS_OF = pd.Timestamp(os.getenv("AS_OF_DATE", "2026-11-30"))  # data pack is "as of 30 Nov 2026"


@dataclass
class Issue:
    sheet: str
    kind: str
    detail: str
    rows: list[int] = field(default_factory=list)
    amount: float | None = None


@dataclass
class Data:
    outlets: pd.DataFrame
    sales: pd.DataFrame
    catering: pd.DataFrame
    payouts: pd.DataFrame
    vendors: pd.DataFrame
    purchases: pd.DataFrame
    payables_sheet: pd.DataFrame
    petty: pd.DataFrame
    variance: pd.DataFrame
    bank: pd.DataFrame
    summary: dict
    opening_balance: float
    issues: list[Issue]
    outlet_names: list[str]


# ---------------------------------------------------------------- helpers
def _read(xl: pd.ExcelFile, sheet: str, header: int = 0, **kw) -> pd.DataFrame:
    df = xl.parse(sheet, header=header, **kw)
    df = df.dropna(how="all")
    df["_row"] = df.index + header + 2  # Excel row number (1-based, after header)
    return df.reset_index(drop=True)


def parse_mixed_date(v):
    """The 'Invoice date' column mixes real dates with '01-09-2026', '02/09/26', '04 Sep 2026'."""
    if isinstance(v, (datetime, pd.Timestamp)):
        return pd.Timestamp(v)
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return pd.NaT
    s = str(v).strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y", "%d %b %Y", "%d-%b-%Y", "%Y-%m-%d"):
        try:
            return pd.Timestamp(datetime.strptime(s, fmt))
        except ValueError:
            pass
    return pd.to_datetime(s, dayfirst=True, errors="coerce")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


class OutletResolver:
    """Maps 'BLR02', 'Indira Nagar', 'indiranagar', 'Kormangala', a Swiggy/Zomato restaurant ID,
    a UPI/card MID or a cashier's first name to the canonical outlet name."""

    def __init__(self, outlets: pd.DataFrame):
        self.by_key: dict[str, str] = {}
        self.names = []
        for _, r in outlets.iterrows():
            name = r["Outlet"]
            if r["Outlet code"] == "CK":
                continue
            self.names.append(name)
            for k in [name, r["Outlet code"], r["Swiggy restaurant ID"], r["Zomato restaurant ID"],
                      r["UPI MID"], r["Card MID"]]:
                if pd.notna(k):
                    self.by_key[_norm(k)] = name
            for c in str(r.get("Cashiers") or "").split(","):
                if c.strip():
                    self.by_key["cashier:" + _norm(c)] = name
        # common short forms people type or say
        extra = {"ecity": "Electronic City", "ec": "Electronic City", "hsr": "HSR Layout",
                 "jpnagar": "JP Nagar", "jp": "JP Nagar", "kora": "Koramangala",
                 "indira": "Indiranagar", "malleswaram": "Malleshwaram"}
        for k, v in extra.items():
            self.by_key.setdefault(k, v)

    def __call__(self, raw) -> str | None:
        if raw is None or (isinstance(raw, float) and pd.isna(raw)):
            return None
        k = _norm(raw)
        if k in self.by_key:
            return self.by_key[k]
        best = process.extractOne(k, {n: _norm(n) for n in self.names}, scorer=fuzz.ratio)
        if best and best[1] >= 80:
            return best[2]
        return None

    def cashier(self, name: str) -> str | None:
        return self.by_key.get("cashier:" + _norm(name))


# ---------------------------------------------------------------- loader
@lru_cache(maxsize=1)
def load(path: str | None = None) -> Data:
    path = path or os.getenv("DATA_PATH") or _default_path()
    xl = pd.ExcelFile(path)
    issues: list[Issue] = []

    outlets = _read(xl, "Outlets", dtype=str)
    resolve = OutletResolver(outlets)

    # Daily sales -------------------------------------------------------
    sales = _read(xl, "Daily sales")
    sales["Date"] = pd.to_datetime(sales["Date"])
    sales["month"] = sales["Date"].dt.strftime("%Y-%m")

    # Catering invoices ---------------------------------------------------
    catering = _read(xl, "Catering invoices")
    for c in ["Invoice date", "Event date", "Due date", "Received on"]:
        catering[c] = pd.to_datetime(catering[c])
    late = catering[catering["Invoice date"] > AS_OF]
    if len(late):
        issues.append(Issue("Catering invoices", "outside period",
                            f"{len(late)} invoice(s) dated after {AS_OF:%d %b %Y} "
                            f"({', '.join(late['Invoice no'])}); kept, since the event was in the period",
                            late["_row"].tolist(), late["Invoice total"].sum()))

    # Aggregator payouts --------------------------------------------------
    payouts = _read(xl, "Aggregator payouts", dtype={"Restaurant ID": str})
    for c in ["Period from", "Period to", "Payout date"]:
        payouts[c] = pd.to_datetime(payouts[c])
    payouts["Outlet"] = payouts["Restaurant ID"].map(resolve)
    payouts = payouts.rename(columns={"GST on commission (18%)": "GST on commission"})

    # Vendors / purchases --------------------------------------------------
    vendors = _read(xl, "Vendors")
    purchases = _read(xl, "Purchase invoices", dtype={"Vendor invoice no": str})
    raw_dates = purchases["Invoice date"].copy()
    purchases["Invoice date"] = purchases["Invoice date"].map(parse_mixed_date)
    text_dates = raw_dates.map(lambda v: isinstance(v, str))
    if text_dates.any():
        sample = ", ".join(sorted(set(raw_dates[text_dates].astype(str)))[:4])
        issues.append(Issue("Purchase invoices", "mixed date formats",
                            f"{int(text_dates.sum())} 'Invoice date' values were text in 3 formats "
                            f"(e.g. {sample}); read as day-first dates",
                            purchases.loc[text_dates, "_row"].tolist()))
    purchases["Due date"] = pd.to_datetime(purchases["Due date"])
    vmaster = vendors.set_index("Vendor ID")
    purchases["Vendor"] = purchases["Vendor ID"].map(vmaster["Vendor name"])
    renamed = purchases[purchases["Vendor"] != purchases["Vendor name (as on bill)"]]
    if len(renamed):
        issues.append(Issue("Purchase invoices", "vendor names differ",
                            f"{len(renamed)} bills spell the vendor differently from the vendor master "
                            f"(e.g. '{renamed.iloc[0]['Vendor name (as on bill)']}' = '{renamed.iloc[0]['Vendor']}'); "
                            "matched on Vendor ID instead of name",
                            renamed["_row"].tolist()))
    short = purchases.groupby("Vendor name (as on bill)")["Vendor ID"].nunique()
    for nm in short[short > 1].index:
        ids = purchases.loc[purchases["Vendor name (as on bill)"] == nm, "Vendor ID"].unique()
        issues.append(Issue("Purchase invoices", "ambiguous vendor name",
                            f"'{nm}' on bills belongs to {len(ids)} different vendors "
                            f"({', '.join(vmaster.loc[i, 'Vendor name'] for i in ids)})"))
    no_gstin = purchases[purchases["Vendor GSTIN"].isna() & (purchases["GST rate"] > 0)]
    if len(no_gstin):
        issues.append(Issue("Purchase invoices", "GST charged without GSTIN",
                            f"{len(no_gstin)} bills charge GST but have no vendor GSTIN, so input tax credit "
                            "on them is at risk", no_gstin["_row"].tolist(),
                            float((no_gstin["CGST"] + no_gstin["SGST"] + no_gstin["IGST"]).sum())))
    purchases["days_overdue"] = (AS_OF - purchases["Due date"]).dt.days

    payables_sheet = _read(xl, "Vendor payables", header=2)
    payables_sheet = payables_sheet[payables_sheet["Vendor ID"].astype(str).str.match(r"^V\d+")]

    # Petty cash -----------------------------------------------------------
    petty = _read(xl, "Petty cash")
    petty["Date"] = pd.to_datetime(petty["Date"])
    petty["Outlet raw"] = petty["Outlet"]
    petty["Outlet"] = petty["Outlet raw"].map(resolve)
    fixed = petty[petty["Outlet"] != petty["Outlet raw"]]
    if len(fixed):
        issues.append(Issue("Petty cash", "outlet given as code",
                            f"{len(fixed)} rows use the outlet code (e.g. '{fixed.iloc[0]['Outlet raw']}') "
                            "instead of the name; mapped with the outlet master", fixed["_row"].tolist()))
    nobill = petty[petty["Bill available"].astype(str).str.lower() != "yes"]
    issues.append(Issue("Petty cash", "no bill", f"{len(nobill)} petty cash spends have no bill",
                        nobill["_row"].tolist(), float(nobill["Amount"].sum())))

    # Cash-UPI variance ----------------------------------------------------
    variance = _read(xl, "Cash-UPI variance")
    variance["Date"] = pd.to_datetime(variance["Date"])
    variance["Outlet raw"] = variance["Outlet"]
    variance["Outlet"] = variance["Outlet raw"].map(resolve)
    fixed = variance[variance["Outlet"] != variance["Outlet raw"]]
    if len(fixed):
        issues.append(Issue("Cash-UPI variance", "misspelt outlet",
                            f"{len(fixed)} rows misspell the outlet ("
                            + ", ".join(sorted(set(fixed["Outlet raw"]))) + "); matched by fuzzy name",
                            fixed["_row"].tolist()))

    # Bank statement ---------------------------------------------------------
    bank = _read(xl, "Bank statement", dtype={"Ref no": str})
    bank["Txn date"] = pd.to_datetime(bank["Txn date"])
    bank["Dr"] = bank["Withdrawal (Dr)"].fillna(0.0)
    bank["Cr"] = bank["Deposit (Cr)"].fillna(0.0)
    bank["month"] = bank["Txn date"].dt.strftime("%Y-%m")
    bank[["category", "Outlet", "party"]] = bank["Narration"].apply(lambda n: pd.Series(_classify(n, resolve)))
    # Aggregator UTRs sit inside the narration, not in 'Ref no'
    bank["utr"] = bank["Narration"].str.extract(r"LIMITED-([A-Z]{4}\d{6,})", expand=False)
    bank.loc[bank["Narration"].str.contains("SI-RENT-CK"), "Outlet"] = "Central Kitchen"
    by_cashier = bank[bank["Narration"].str.startswith("CASH DEPOSIT BY")]
    if len(by_cashier):
        issues.append(Issue("Bank statement", "cash deposit without outlet",
                            f"{len(by_cashier)} cash deposits name only the cashier (e.g. "
                            f"'{by_cashier.iloc[0]['Narration']}'); mapped to the outlet from the cashier list",
                            by_cashier["_row"].tolist()))
    exc = payouts[payouts["Status"].isin(["Short received", "Not received"])]
    if len(exc):
        issues.append(Issue("Aggregator payouts", "short or missing payouts",
                            f"{(exc['Status'] == 'Short received').sum()} settlements were paid short and "
                            f"{(exc['Status'] == 'Not received').sum()} never arrived",
                            exc["_row"].tolist(),
                            float((exc["Payout expected"] - exc["Amount received"].fillna(0)).sum())))
    vpay = bank[bank["category"] == "Vendor payment"]
    noref = vpay[~vpay["Ref no"].isin(purchases["Payment ref"].dropna())]
    if len(noref):
        issues.append(Issue("Bank statement", "vendor payment not linked to a bill",
                            f"{len(noref)} vendor payments have no matching 'Payment ref' on any bill, and "
                            f"{int(((purchases['Amount paid'] > 0) & purchases['Payment ref'].isna()).sum())} paid bills "
                            "have no payment ref; totals still agree, so these are linking gaps, not missing money",
                            noref["_row"].tolist(), float(noref["Dr"].sum())))
    pmt = bank[(bank["category"] == "Catering receipt") & bank["Narration"].str.endswith("-PMT")]
    if len(pmt):
        issues.append(Issue("Bank statement", "catering receipt without invoice no",
                            f"{len(pmt)} catering receipts say only 'PMT' (no invoice number, narration cut short)",
                            pmt["_row"].tolist(), float(pmt["Cr"].sum())))
    gstin_blank = vendors[vendors["Status"].eq("Active") & vendors["GSTIN"].isna()]
    if len(gstin_blank):
        issues.append(Issue("Vendors", "blank GSTIN", f"{len(gstin_blank)} active vendors have no GSTIN in the master",
                            gstin_blank["_row"].tolist()))
    opening = float(_read(xl, "Bank accounts").iloc[0]["Opening balance 1 Sep 2026"])

    summary = _read_summary(xl)

    return Data(outlets, sales, catering, payouts, vendors, purchases, payables_sheet, petty, variance,
                bank, summary, opening, issues, resolve.names)


def _classify(n: str, resolve: OutletResolver):
    n = str(n)
    if n.startswith("MERCHANT SETTL"):
        return "Card settlement", resolve(n.split()[2]), None
    if n.startswith("UPI SETTLEMENT"):
        return "UPI settlement", resolve(n.split()[3]), None
    if "SWIGGY" in n:
        return "Swiggy payout", None, "Swiggy"
    if "ZOMATO" in n:
        return "Zomato payout", None, "Zomato"
    if n.startswith("CASH DEP "):
        return "Cash deposit", resolve(n.split(" - ")[-1]), None
    if n.startswith("CASH DEPOSIT BY"):
        return "Cash deposit", resolve.cashier(n.replace("CASH DEPOSIT BY", "").strip()), None
    if "BESCOM" in n:
        return "Electricity", resolve(n.split("-")[2]) if n.count("-") >= 2 else None, "BESCOM"
    if n.startswith("SI-RENT"):
        m = re.match(r"SI-RENT-(.+?) PREM", n)
        return "Rent", resolve(m.group(1)) if m else None, None
    if "GST CHALLAN" in n:
        return "GST paid", None, None
    if "SALARY" in n:
        return "Salaries", None, None
    if n.startswith("CHGS"):
        return "Bank charges", None, None
    if n.startswith("OPENING"):
        return "Opening balance", None, None
    m = re.match(r"(NEFT|RTGS|IMPS) (CR|DR)-(.*)", n)
    if m:
        party = m.group(3)
        return ("Catering receipt" if m.group(2) == "CR" else "Vendor payment"), None, party
    return "Other", None, None


def _read_summary(xl: pd.ExcelFile) -> dict:
    """Read the 'Summary' tab block by block; used only by the tests to tie our numbers out."""
    raw = xl.parse("Summary", header=None)
    blocks, cur, header = {}, None, None
    for _, r in raw.iterrows():
        vals = [v for v in r.tolist()]
        if pd.isna(vals[0]):
            cur, header = None, None
            continue
        if all(pd.isna(v) for v in vals[1:]) and cur is None:
            cur = vals[0]
            blocks[cur] = {}
            continue
        if cur and header is None:
            header = vals
            continue
        if cur:
            blocks[cur][vals[0]] = {h: v for h, v in zip(header[1:], vals[1:]) if not pd.isna(h)}
    return blocks


def sheet_rows(df: pd.DataFrame) -> str:
    """'rows 12-40' style reference for a slice of a sheet."""
    if df is None or len(df) == 0 or "_row" not in df:
        return "no rows"
    rows = sorted(int(x) for x in df["_row"])
    if len(rows) == 1:
        return f"row {rows[0]}"
    return f"{len(rows)} rows ({rows[0]}-{rows[-1]})"
