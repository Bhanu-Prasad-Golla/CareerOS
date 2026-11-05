"""Split a posting into mandatory / nice-to-have / task text, and check education fit."""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------- sections
_REQ_HEAD = re.compile(
    r"(?i)^\W*(dein profil|ihr profil|profil|anforderung\w*|was du mitbringst|was sie mitbringen|"
    r"das bringst du mit|das bringen sie mit|qualifikation\w*|voraussetzung\w*|requirements?|"
    r"qualifications?|your profile|what you bring|who you are|must[- ]haves?|what we expect|"
    r"what you need|skills)\b")
_OTHER_HEAD = re.compile(
    r"(?i)^\W*(deine aufgaben|ihre aufgaben|aufgaben\w*|tätigkeit\w*|tasks?|your tasks|"
    r"responsibilities|your role|what you will do|what you'll do|wir bieten|was wir bieten|"
    r"benefits?|we offer|what we offer|über uns|about us|kontakt|contact|ihre vorteile|"
    r"deine vorteile)\b")
OPTIONAL = re.compile(
    r"(?i)wünschenswert|von vorteil|vorteilhaft|nice[- ]to[- ]have|\ba plus\b|is a plus|"
    r"an advantage|\bideally\b|idealerweise|\boptional\b|\bpreferred\b|\bbonus\b|"
    r"gerne auch|wäre schön|beneficial|desirable")


# Requirement given as a labelled line, e.g. "- Ausbildung: Masterstudium ..." (Bosch style)
_REQ_LABEL = re.compile(
    r"(?i)^\W*(ausbildung|studium|erfahrung\w*(?: und know-how)?|know-how|kenntnisse|"
    r"qualifikation\w*|sprachen?|fachkenntnisse|education|experience|skills|languages?|"
    r"requirements?)\s*:")


@dataclass
class Sections:
    required: str
    optional: str
    other: str
    has_sections: bool


def split_sections(text: str) -> Sections:
    req, opt, other = [], [], []
    current, found = "other", False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(stripped) < 60 and _REQ_HEAD.match(stripped):
            current, found = "required", True
            continue
        if len(stripped) < 60 and _OTHER_HEAD.match(stripped):
            current = "other"
            continue
        if OPTIONAL.search(stripped):
            opt.append(stripped)
        elif _REQ_LABEL.match(stripped):
            req.append(stripped)
            found = True
        elif current == "required":
            req.append(stripped)
        else:
            other.append(stripped)
    if not found:                     # no headings: treat non-optional text as requirements
        req, other = other, []
    return Sections("\n".join(req), "\n".join(opt), "\n".join(other), found)


# ---------------------------------------------------------------- education
FIELDS: dict[str, re.Pattern] = {
    "electrical": re.compile(r"(?i)elektrotechn\w*|electrical|elektro- und|e-technik"),
    "electronics": re.compile(r"(?i)elektronik|electronics?\b|electronic engineering"),
    "embedded": re.compile(r"(?i)embedded|eingebettete\w* systeme"),
    "computer_eng": re.compile(r"(?i)technische\w* informatik|computer engineering|"
                               r"informationstechnik|information technology"),
    "computer_science": re.compile(r"(?i)(?<!technische )(?<!technischen )informatik|"
                                   r"computer science|software engineering"),
    "mechatronics": re.compile(r"(?i)mechatroni\w*"),
    "communications": re.compile(r"(?i)nachrichtentechn\w*|communications? engineering|"
                                 r"telecommunication\w*"),
    "energy": re.compile(r"(?i)energietechn\w*|energy engineering"),
    "automation": re.compile(r"(?i)automatisierungstechn\w*|automation engineering"),
    "physics": re.compile(r"(?i)\bphysik\w*|\bphysics\b"),
    "mechanical": re.compile(r"(?i)maschinenbau\w*|mechanical engineering"),
    "industrial_eng": re.compile(r"(?i)wirtschaftsingenieur\w*|industrial engineering"),
    "business": re.compile(r"(?i)\bbwl\b|betriebswirtschaft\w*|business administration|"
                           r"wirtschaftswissenschaft\w*|\beconomics\b"),
    "other": re.compile(r"(?i)\bmedizin\w*|\bchemie\b|chemistry|biolog\w*|rechtswissenschaft\w*|"
                        r"psycholog\w*|architektur|bauingenieur\w*|civil engineering|"
                        r"pharma\w*|lehramt"),
    "generic_eng": re.compile(r"(?i)ingenieurwissenschaft\w*|engineering degree|degree in "
                              r"engineering|technische\w* studiengang|technisches studium|"
                              r"\bmint\b|\bstem\b|naturwissenschaft\w*|ingenieurstudium"),
}
# degree fields close to an electrical/electronics/embedded background
ADJACENT = {"computer_eng", "computer_science", "mechatronics", "communications", "energy",
            "automation", "physics", "industrial_eng"}
_EDU_SENTENCE = re.compile(
    r"(?i)studium|studiengang|studierende\w*|student\w*|degree|studies|studying|enrolled|"
    r"eingeschrieben|"
    r"bachelor|master|abschluss|graduate|hochschul\w*|universit\w*")
_SIMILAR = re.compile(r"(?i)vergleichbar\w*|comparable|similar|related|o\.\s?ä\.|"
                      r"oder ähnlich\w*|or equivalent|verwandt\w*")


def degree_fields_of(text: str) -> set[str]:
    return {f for f, rx in FIELDS.items() if rx.search(text or "")}


def education_fit(text: str, own_fields: set[str]) -> tuple[str, str]:
    """(fits | partial | no | not_stated, explanation) for the posting's degree requirement."""
    sentences = [s for s in re.split(r"[.\n;!?]", text or "") if _EDU_SENTENCE.search(s)]
    asked: set[str] = set()
    similar = False
    for s in sentences:
        fields = degree_fields_of(s)
        asked |= fields
        similar |= bool(fields and _SIMILAR.search(s))
    if not asked:
        return "not_stated", "No specific degree field stated"
    shown = ", ".join(sorted(asked))
    if asked & own_fields or "generic_eng" in asked:
        return "fits", f"Asks for {shown} - matches your degrees"
    if asked & ADJACENT:
        return "partial", f"Asks for {shown} - related to your degrees"
    if similar:
        return "partial", f"Asks for {shown} 'or similar' - your degrees may be accepted"
    return "no", f"Asks for {shown} - does not match your degrees"
