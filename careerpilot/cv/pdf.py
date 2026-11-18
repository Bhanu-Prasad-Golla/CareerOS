"""Render CV and cover letter as A4 PDFs, modelled on the registered Master CV.

Design taken from the Master CV (Bhanu_Prasad_Golla.pdf, inspected 2026-11-04):
- font family Source Serif (Pro in the Master CV; Source Serif 4 here, same design,
  SIL Open Font License - careerpilot/cv/fonts), A4
- centred bold name, centred contact line(s)
- bold upper-case section headings with a full-width rule underneath
- entry rows: organisation bold + role/degree italic on the left, dates | place on the
  right; simple "-" bullets; justified summary
- no colours, icons, skill bars or graphics (ATS-friendly; text stays selectable)
The CV is shortened automatically (fewer bullets, then fewer projects) to fit max_pages;
font sizes are never reduced to force content onto a page.
"""

from __future__ import annotations

import copy
import io
import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from careerpilot.cv.content import CVContent, Entry

FONT_DIR = Path(__file__).parent / "fonts"


def _register_fonts() -> tuple[str, str, str]:
    files = {"CPSerif": "SourceSerif4-Regular.ttf", "CPSerif-Bold": "SourceSerif4-Bold.ttf",
             "CPSerif-Italic": "SourceSerif4-It.ttf", "CPSerif-BoldItalic": "SourceSerif4-BoldIt.ttf"}
    if all((FONT_DIR / f).is_file() for f in files.values()):
        for name, f in files.items():
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f)))
        pdfmetrics.registerFontFamily("CPSerif", normal="CPSerif", bold="CPSerif-Bold",
                                      italic="CPSerif-Italic", boldItalic="CPSerif-BoldItalic")
        return "CPSerif", "CPSerif-Bold", "CPSerif-Italic"
    return "Times-Roman", "Times-Bold", "Times-Italic"          # fallback: built-in serif


REG, BOLD, ITAL = _register_fonts()
INK = colors.HexColor("#111111")
MARGIN_X, MARGIN_Y = 2.0 * cm, 1.8 * cm
WIDTH = A4[0] - 2 * MARGIN_X

S = {
    "name": ParagraphStyle("name", fontName=BOLD, fontSize=21, leading=25, alignment=TA_CENTER,
                           textColor=INK),
    "contact": ParagraphStyle("contact", fontName=REG, fontSize=9.6, leading=13,
                              alignment=TA_CENTER, textColor=INK),
    "section": ParagraphStyle(
    "section", fontName=BOLD,fontSize=12,leading=15,textColor=INK,spaceBefore=10,spaceAfter=0),
    "body": ParagraphStyle(
    "body", fontName=REG,fontSize=10.5, leading=14,textColor=INK),
    "justify": ParagraphStyle("justify", fontName=REG, fontSize=10, leading=13.2,
                              alignment=TA_JUSTIFY, textColor=INK),
    "left": ParagraphStyle("left", fontName=REG, fontSize=10, leading=13.2, textColor=INK),
    "right": ParagraphStyle("right", fontName=REG, fontSize=10, leading=13.2,
                            alignment=TA_RIGHT, textColor=INK),
    "sub": ParagraphStyle("sub", fontName=ITAL, fontSize=10, leading=13.2, textColor=INK),
    "bullet": ParagraphStyle("bullet",fontName=REG,fontSize=10.5, leading=14,bulletFontName=REG,bulletFontSize=10.5),
    "letter": ParagraphStyle("letter", fontName=REG, fontSize=10.8, leading=15.2,
                             spaceAfter=9, alignment=TA_JUSTIFY, textColor=INK),
}
_DATE = re.compile(r"\d{2}/\d{4}\s*[–-]\s*(?:expected\s+)?(?:\d{2}/\d{4}|Present|present|"
                   r"\w+)|SoSe \d{4}|WiSe \d{4}/\d{2}")


def _p(text: str, style: str) -> Paragraph:
    return Paragraph(escape(text), S[style])


def _section(title: str) -> list:
    return [_p(title.upper(), "section"),
            HRFlowable(width="100%", thickness=0.8, color=INK, spaceBefore=1, spaceAfter=4)]


def _two_col(left_html: str, right_text: str) -> Table:
    t = Table([[Paragraph(left_html, S["left"]), _p(right_text, "right")]],
              colWidths=[WIDTH * 0.66, WIDTH * 0.34])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                           ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _bullets(e: Entry) -> list:
    return [Paragraph(escape(b.text), S["bullet"], bulletText="-") for b in e.bullets]


def _date_of(meta: str) -> str:
    m = _DATE.search(meta or "")
    return m.group(0).replace(" - ", " – ") if m else ""


def _experience(e: Entry) -> list:
    """Master CV: 'ORGANISATION, Role' left (bold/italic), 'dates | place' right."""
    parts = [p.strip() for p in (e.meta or "").split("|") if p.strip()]
    date = _date_of(e.meta)
    org = parts[0] if parts else ""
    place = next((p for p in parts[1:] if p != date and not _DATE.search(p)), "")
    left = f"<b>{escape(org)},</b> <i>{escape(e.title)}</i>" if org else f"<b>{escape(e.title)}</b>"
    right = " | ".join(x for x in (date, place) if x)
    return [_two_col(left, right), Spacer(1, 1)] + _bullets(e) + [Spacer(1, 5)]


def _project(e: Entry) -> list:
    parts = [p.strip() for p in (e.meta or "").split("|") if p.strip()]
    date = _date_of(e.meta)
    rest = [p for p in parts if p != date and not _DATE.search(p)]
    flow = [_two_col(f"<b>{escape(e.title)}</b>", date)]
    if rest:
        flow.append(_p(" · ".join(rest), "sub"))
    # a project is short: never split it across pages
    return [KeepTogether(flow + _bullets(e)), Spacer(1, 4)]


def _education(e: Entry) -> list:
    """As in the Master CV: institution bold left, 'dates | place' right; degree (+ grade)
    in italics on the next line."""
    text, _, grade = e.title.partition("|")
    parts = [p.strip() for p in text.split(",") if p.strip()]
    degree = parts[0] if parts else e.title
    inst = parts[1] if len(parts) > 1 else ""
    place = ", ".join(parts[2:])
    right = " | ".join(x for x in (e.meta, place) if x)
    flow = [_two_col(f"<b>{escape(inst or degree)}</b>", right)]
    sub = degree if inst else ""
    if grade.strip():
        sub = f"{sub} | {grade.strip()}" if sub else grade.strip()
    if sub:
        flow.append(_p(sub, "sub"))
    return [KeepTogether(flow), Spacer(1, 3)]


def _skills(c: CVContent) -> list:
    rows = []
    for s in c.skills:
        label, sep, items = s.text.partition(":")
        if sep and len(label) < 45:
            rows.append(Paragraph(f"<b>{escape(label.strip())}:</b> {escape(items.strip())}",
                                  S["body"]))
        else:
            rows.append(_p(s.text, "body"))
    return rows


def _cv_story(c: CVContent) -> list:
    contact = [x for x in c.contact if "linkedin" not in x.lower()]
    linked = [x for x in c.contact if "linkedin" in x.lower()]
    story = [_p(c.name, "name")]
    if c.role:      # required order: Name, Job-specific Role, Professional Summary, ...
        story.append(_p(c.role, "contact"))
    story.append(_p("  |  ".join(contact), "contact"))
    if linked:
        story.append(_p(linked[0], "contact"))
    story.append(Spacer(1, 2))
    if c.profile:
        story += _section("Professional Summary" if c.role else "Summary")
        story.append(_p(" ".join(x.text.rstrip(".") + "." for x in c.profile), "left"))
    if c.skills:
        story += _section("Technical Skills" if c.role else "Skills")
        story += _skills(c)
    if c.experience:
        story += _section("Professional Experience")
        for e in c.experience:
            story += _experience(e)
    if c.projects:
        story += _section("Projects")
        for e in c.projects:
            story += _project(e)
    if c.education:
        story += _section("Education")
        for e in c.education:
            story += _education(e)
    extra = []
    if c.certifications:
        extra.append(("Certifications", "; ".join(x.text for x in c.certifications)))
    if c.awards:
        extra.append(("Award" if len(c.awards) == 1 else "Awards",
                      "; ".join(x.text for x in c.awards)))
    if c.languages:
        langs = "; ".join(x.text for x in c.languages)
        langs = re.sub(r"\b(English|German|French|Spanish|Hindi|Telugu)\s+([ABC][12])\b",
                       r"\1 - \2", langs).replace("; ", " | ")
        extra.append(("Languages", langs))
    extra += [(label, ln.text) for label, ln in getattr(c, "additional", [])]
    if extra:   # one compact section, kept together
        names = [n for n, _ in extra]
        title = (", ".join(names[:-1]) + " & " + names[-1]) if len(names) > 1 else names[0]
        if len(names) > 3 or c.role:      # too long for one heading line / required name
            title = "Additional Information"
        story.append(KeepTogether(_section(title) + [
            Paragraph(f"<b>{escape(n)}:</b> {escape(v)}", S["body"]) for n, v in extra]))
    return story


def _render(story: list, title: str, author: str) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN_X, rightMargin=MARGIN_X,
                            topMargin=MARGIN_Y, bottomMargin=MARGIN_Y, title=title,
                            author=author)
    doc.build(story)
    return buf.getvalue()


def page_count(pdf: bytes) -> int:
    return pdf.count(b"/Type /Page") - pdf.count(b"/Type /Pages")


def render_cv(content: CVContent, max_pages: int = 2, min_bullets: int = 3,
              title: str = "Curriculum Vitae") -> tuple[bytes, CVContent, int]:
    """Render within max_pages; prefer ONE page if that only costs the least relevant
    bullets (>= 4 kept per entry, >= 3 projects). Returns (pdf, printed content, pages)."""
    pdf, printed, pages = _fit(content, max_pages, min_bullets, 2, title)
    if pages > 1:
        one = _fit(content, 1, max(min_bullets, 4), 3, title)
        if one[2] == 1:
            return one
    return pdf, printed, pages


def _fit(content: CVContent, max_pages: int, min_bullets: int, min_projects: int,
         title: str) -> tuple[bytes, CVContent, int]:
    c = copy.deepcopy(content)
    while True:
        pdf = _render(_cv_story(c), title, c.name)
        pages = page_count(pdf)
        if pages <= max_pages:
            return pdf, c, pages
        longest = max((e for e in c.experience + c.projects), key=lambda e: len(e.bullets),
                      default=None)
        if longest is not None and len(longest.bullets) > min_bullets:
            drop = min(range(len(longest.bullets)), key=lambda i: longest.bullets[i].relevance)
            longest.bullets.pop(drop)
        elif len(c.projects) > min_projects:
            c.projects.pop()                              # least relevant project
        else:
            return pdf, c, pages                          # cannot shrink further


def render_letter(sender: str, contact: list[str], date_text: str, recipient: list[str],
                  subject: str, paragraphs: list[str]) -> bytes:
    story = [_p(sender, "name"), _p("  |  ".join(contact), "contact"), Spacer(1, 20)]
    story += [_p(line, "body") for line in recipient if line]
    story += [Spacer(1, 10), Paragraph(escape(date_text), S["right"]), Spacer(1, 14),
              Paragraph(f"<b>{escape(subject)}</b>", S["letter"])]
    story += [_p(p, "letter") for p in paragraphs]
    return _render(story, subject, sender)
