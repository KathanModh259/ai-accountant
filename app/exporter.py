"""Turn answers into a PDF or Word file the owner can forward to their CA."""
from __future__ import annotations

import html
import os
import re
import tempfile
from datetime import datetime

from .answer import Answer

FONT_DIR = os.path.join(os.path.dirname(__file__), "fonts")
BRAND = "Namma Oota Kitchens · AI Accountant"


def _plain(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", s))


def _fname(question: str, ext: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", question).strip("-")[:40] or "answer"
    return os.path.join(tempfile.mkdtemp(), f"{slug}.{ext}")


# ------------------------------------------------------------------------ PDF
def to_pdf(answers: list[Answer], question: str) -> str:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle, KeepTogether

    for name, f in [("DV", "DejaVuSans.ttf"), ("DV-B", "DejaVuSans-Bold.ttf"), ("DV-I", "DejaVuSans-Oblique.ttf")]:
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, os.path.join(FONT_DIR, f)))
    from reportlab.pdfbase.pdfmetrics import registerFontFamily
    registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV-I", boldItalic="DV-B")

    ink, muted, accent, line = colors.HexColor("#1F2328"), colors.HexColor("#5B6470"), colors.HexColor("#B4432F"), colors.HexColor("#E3E6EA")
    st = {
        "brand": ParagraphStyle("brand", fontName="DV-B", fontSize=8.5, textColor=accent, spaceAfter=2),
        "q": ParagraphStyle("q", fontName="DV-B", fontSize=15, leading=19, textColor=ink, spaceAfter=4),
        "meta": ParagraphStyle("meta", fontName="DV", fontSize=8.5, textColor=muted, spaceAfter=10),
        "h": ParagraphStyle("h", fontName="DV-B", fontSize=12, leading=15, textColor=ink, spaceBefore=8, spaceAfter=4),
        "p": ParagraphStyle("p", fontName="DV", fontSize=10, leading=14, textColor=ink, spaceAfter=3),
        "th": ParagraphStyle("th", fontName="DV-B", fontSize=8.5, leading=10.5, textColor=ink),
        "td": ParagraphStyle("td", fontName="DV", fontSize=8.5, leading=10.5, textColor=ink),
        "tdr": ParagraphStyle("tdr", fontName="DV", fontSize=8.5, leading=10.5, textColor=ink, alignment=TA_RIGHT),
        "thr": ParagraphStyle("thr", fontName="DV-B", fontSize=8.5, leading=10.5, textColor=ink, alignment=TA_RIGHT),
        "tt": ParagraphStyle("tt", fontName="DV-B", fontSize=9.5, textColor=ink, spaceBefore=6, spaceAfter=3),
        "note": ParagraphStyle("note", fontName="DV-I", fontSize=8, leading=10.5, textColor=muted, spaceAfter=2),
        "warn": ParagraphStyle("warn", fontName="DV", fontSize=8.5, leading=11, textColor=colors.HexColor("#8A4B00"), spaceAfter=2),
    }

    def para(s, style):
        s = html.escape(_plain(s)) if "<" not in s else re.sub(r"</?(pre|code)>", "", s)
        return Paragraph(s, st[style])

    path = _fname(question, "pdf")
    doc = SimpleDocTemplate(path, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm,
                            bottomMargin=14 * mm, title=question, author=BRAND)
    W = A4[0] - 32 * mm
    flow = [Paragraph(BRAND.upper(), st["brand"]), Paragraph(html.escape(question), st["q"]),
            Paragraph(f"Prepared {datetime.now():%d %b %Y %H:%M} · data as of 30 Nov 2026 · every figure computed "
                      "from the finance data pack; row references below", st["meta"])]
    for a in answers:
        flow.append(Paragraph(html.escape(a.title), st["h"]))
        for l in a.lines:
            if l.strip():
                flow.append(para(l, "p"))
        for t in a.tables:
            num = [i > 0 and all(re.fullmatch(r"-?[+]?-?₹?-?[\d,]+(\.\d+)?%?|-|", str(r[i]).strip() or "-") for r in t.rows)
                   for i in range(len(t.columns))]
            data = [[Paragraph(html.escape(str(c)), st["thr" if num[i] else "th"]) for i, c in enumerate(t.columns)]]
            for r in t.rows:
                data.append([Paragraph(html.escape(str(c)), st["tdr" if num[i] else "td"]) for i, c in enumerate(r)])
            lens = [min(max([len(str(t.columns[i]))] + [len(str(r[i])) for r in t.rows]) + 3, 46) for i in range(len(t.columns))]
            lens = [max(l, 9) for l in lens]
            widths = [W * l / sum(lens) for l in lens]
            tbl = Table(data, colWidths=widths, repeatRows=1)
            style = [("LINEBELOW", (0, 0), (-1, 0), 0.8, ink), ("LINEBELOW", (0, 1), (-1, -1), 0.3, line),
                     ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
            if t.rows and str(t.rows[-1][0]).lower().startswith("total"):
                style += [("LINEABOVE", (0, -1), (-1, -1), 0.8, ink), ("FONTNAME", (0, -1), (-1, -1), "DV-B")]
            tbl.setStyle(TableStyle(style))
            block = ([Paragraph(html.escape(t.title), st["tt"])] if t.title else []) + [tbl]
            if t.note:
                block.append(Paragraph(html.escape(t.note), st["note"]))
            flow.append(KeepTogether(block) if len(t.rows) < 25 else block[0])
            if len(t.rows) >= 25:
                flow += block[1:]
            flow.append(Spacer(1, 4))
        if a.notes:
            flow.append(Paragraph("Data notes", st["tt"]))
            flow += [Paragraph("⚠ " + html.escape(n), st["warn"]) for n in a.notes]
        if a.sources:
            flow.append(Paragraph("Where these numbers come from", st["tt"]))
            flow += [Paragraph("• " + html.escape(s), st["note"]) for s in a.sources]
        flow.append(Spacer(1, 8))

    def footer(c, d):
        c.saveState()
        c.setFont("DV", 7.5)
        c.setFillColor(muted)
        c.drawString(16 * mm, 8 * mm, BRAND)
        c.drawRightString(A4[0] - 16 * mm, 8 * mm, f"Page {d.page}")
        c.restoreState()

    doc.build(flow, onFirstPage=footer, onLaterPages=footer)
    return path


# ------------------------------------------------------------------------ DOCX
def to_docx(answers: list[Answer], question: str) -> str:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt, RGBColor

    doc = Document()
    base = doc.styles["Normal"]
    base.font.name = "Calibri"
    base.font.size = Pt(10.5)
    p = doc.add_paragraph()
    r = p.add_run(BRAND.upper())
    r.bold, r.font.size, r.font.color.rgb = True, Pt(8.5), RGBColor(0xB4, 0x43, 0x2F)
    doc.add_heading(question, level=1)
    m = doc.add_paragraph(f"Prepared {datetime.now():%d %b %Y %H:%M} · data as of 30 Nov 2026")
    m.runs[0].font.size, m.runs[0].font.color.rgb = Pt(8.5), RGBColor(0x5B, 0x64, 0x70)

    for a in answers:
        doc.add_heading(a.title, level=2)
        for l in a.lines:
            if not l.strip():
                continue
            para = doc.add_paragraph()
            for bold, txt in _runs(l):
                run = para.add_run(txt)
                run.bold = bold
        for t in a.tables:
            if t.title:
                h = doc.add_paragraph()
                h.add_run(t.title).bold = True
            tbl = doc.add_table(rows=1, cols=len(t.columns))
            tbl.style = "Light List Accent 1"
            for i, c in enumerate(t.columns):
                tbl.rows[0].cells[i].text = str(c)
            for row in t.rows:
                cells = tbl.add_row().cells
                for i, c in enumerate(row):
                    cells[i].text = str(c)
                    if i > 0 and re.search(r"\d", str(c)):
                        cells[i].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
            if t.note:
                n = doc.add_paragraph(t.note)
                n.runs[0].italic = True
                n.runs[0].font.size = Pt(8.5)
        if a.notes:
            doc.add_paragraph().add_run("Data notes").bold = True
            for n in a.notes:
                doc.add_paragraph(n, style="List Bullet")
        if a.sources:
            doc.add_paragraph().add_run("Where these numbers come from").bold = True
            for s_ in a.sources:
                q = doc.add_paragraph(s_, style="List Bullet")
                q.runs[0].font.size = Pt(9)
    path = _fname(question, "docx")
    doc.save(path)
    return path


def _runs(line: str):
    """Split '<b>x</b> y' into [(True,'x'),(False,' y')]."""
    parts = re.split(r"(<b>.*?</b>)", line)
    for p in parts:
        if not p:
            continue
        if p.startswith("<b>"):
            yield True, _plain(p)
        else:
            yield False, _plain(p)
