"""The Answer object every tool returns, plus number formatting and Telegram rendering."""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field


def inr(x, paise: bool | None = None) -> str:
    """Indian digit grouping: 2883611 -> ₹28,83,611. Paise shown only when present."""
    if x is None:
        return "-"
    neg = x < 0
    x = abs(float(x))
    x = round(x, 2)
    show_paise = paise if paise is not None else abs(x - round(x)) >= 0.005
    whole = int(x) if show_paise else int(round(x))
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        s = head + "," + tail
    if show_paise:
        s += f".{int(round((x - whole) * 100)):02d}"
    return ("-₹" if neg else "₹") + s


def lakh(x) -> str:
    return f"₹{x / 1e5:,.2f} L"


def pct(x, digits=1) -> str:
    return f"{x * 100:.{digits}f}%"


@dataclass
class Table:
    title: str
    columns: list[str]
    rows: list[list]
    # right-align numeric columns
    note: str = ""


@dataclass
class Answer:
    title: str
    lines: list[str] = field(default_factory=list)       # headline + explanation, Telegram-safe HTML
    tables: list[Table] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)     # "Sheet: what was used (rows)"
    notes: list[str] = field(default_factory=list)       # messy-data caveats relevant to this answer
    followups: list[str] = field(default_factory=list)   # suggested next questions
    data: dict = field(default_factory=dict)             # compact facts for the LLM / follow-ups

    # ------------------------------------------------------------- rendering
    def to_telegram(self, max_rows: int = 12) -> str:
        out = [f"<b>{html.escape(self.title)}</b>", ""]
        out += self.lines
        for t in self.tables:
            out.append("")
            if t.title:
                out.append(f"<b>{html.escape(t.title)}</b>")
            out.append("<pre>" + html.escape(_text_table(t, max_rows)) + "</pre>")
            if t.note:
                out.append(f"<i>{html.escape(t.note)}</i>")
        if self.notes:
            out.append("")
            out += [f"⚠️ {n}" for n in self.notes]
        if self.sources:
            out.append("")
            out.append("<b>Where these numbers come from</b>")
            out += [f"• <i>{html.escape(s)}</i>" for s in self.sources]
        return "\n".join(out).strip()

    def to_plain(self) -> str:
        t = self.to_telegram(max_rows=50)
        t = re.sub(r"</?(b|i|pre|code)>", "", t)
        return html.unescape(t)

    def all_text(self) -> str:
        """Every string the answer contains, used by the number guard."""
        parts = [self.title, *self.lines, *self.notes]
        for t in self.tables:
            parts += [str(c) for row in t.rows for c in row]
        return "\n".join(parts)


def _text_table(t: Table, max_rows: int) -> str:
    rows = [[str(c) for c in r] for r in t.rows]
    hidden = 0
    if len(rows) > max_rows:
        hidden = len(rows) - max_rows
        # keep a 'Total' row if it is last
        if rows and rows[-1][0].lower().startswith("total"):
            rows = rows[: max_rows - 1] + [rows[-1]]
        else:
            rows = rows[:max_rows]
    cols = [str(c) for c in t.columns]
    widths = [max(len(cols[i]), *(len(r[i]) for r in rows)) if rows else len(cols[i]) for i in range(len(cols))]
    num = [all(_is_num(r[i]) for r in rows) and i > 0 for i in range(len(cols))]

    def fmt(r):
        return "  ".join(c.rjust(widths[i]) if num[i] else c.ljust(widths[i]) for i, c in enumerate(r)).rstrip()

    lines = [fmt(cols), "  ".join("-" * w for w in widths)] + [fmt(r) for r in rows]
    if hidden:
        lines.append(f"... {hidden} more rows in the PDF")
    return "\n".join(lines)


def _is_num(s: str) -> bool:
    return bool(re.fullmatch(r"-?₹?-?[\d,]+(\.\d+)?%?( L)?|-", s.strip()))


def short(name: str, n: int = 22) -> str:
    name = str(name)
    for a, b in [(" Private Limited", ""), (" Pvt Ltd", ""), (" Enterprises", ""), (" Agencies", ""),
                 (" Traders", ""), (" & Sons", ""), (" Co.", ""), ("Vegetables", "Veg"), ("Supplies", "Sup.")]:
        name = name.replace(a, b)
    return name if len(name) <= n else name[: n - 1] + "…"
