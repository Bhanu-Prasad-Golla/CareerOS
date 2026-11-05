"""Map application-form fields to answers - only from approved / user-provided data.

Answer sources, in order (nothing is ever guessed):
  facts        approved, non-private career facts (email, phone, LinkedIn, location)
  answers      personal information YOU entered (`careerpilot answers set ...`)
  documents    approved application documents (tailored CV + cover letter) and the
               documents vault (`careerpilot docs add ...`)
Sensitive items (residence/work permit, nationality, ...) need a separate approval per
run; legal declarations (privacy consent ...) are only ticked with explicit acceptance.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

# key, label pattern, kind of answer
FIELD_RULES: list[tuple[str, re.Pattern, str]] = [
    ("confirm_email", re.compile(r"(?i)(confirm|repeat|bestätig|wiederhol)\w*.{0,20}e-?mail|"
                                 r"e-?mail.{0,20}(confirm|bestätig|wiederhol)"), "fact"),
    ("email", re.compile(r"(?i)e-?mail"), "fact"),
    ("first_name", re.compile(r"(?i)first[ _-]?name|vorname|given[ _-]?name|forename"), "answer"),
    ("last_name", re.compile(r"(?i)last[ _-]?name|nachname|surname|family[ _-]?name"), "answer"),
    ("phone", re.compile(r"(?i)phone|telefon|mobil|handy|cell"), "fact"),
    ("linkedin", re.compile(r"(?i)linked\s*in"), "fact"),
    ("cover_letter", re.compile(r"(?i)cover[ _-]?letter|anschreiben|motivation\w*schreiben"),
     "document"),
    ("cv", re.compile(r"(?i)\bcv\b|resume|résumé|lebenslauf|curriculum"), "document"),
    ("transcript", re.compile(r"(?i)transcript|notenspiegel|notenübersicht|zeugnis\w*|"
                              r"grades|leistungsnachweis|transcript of records"), "document"),
    ("enrollment_certificate", re.compile(r"(?i)enrol+ment|immatrikulation\w*|"
                                          r"studienbescheinigung|certificate of enrol"),
     "document"),
    ("exam_regulations", re.compile(r"(?i)prüfungsordnung|examination regulation|study "
                                    r"regulation|studienordnung"), "document"),
    ("residence_permit", re.compile(r"(?i)aufenthalt\w*|residence permit|work permit|"
                                    r"arbeitserlaubnis|visa|aufenthaltstitel|work authori"),
     "sensitive"),
    ("nationality", re.compile(r"(?i)nationalit|staatsangehörig"), "sensitive"),
    ("date_of_birth", re.compile(r"(?i)date of birth|geburtsdatum|birth ?date"), "sensitive"),
    ("earliest_start", re.compile(r"(?i)start ?date|eintritt\w*|verfügbar|available from|"
                                  r"earliest|beginn|availability"), "answer"),
    ("salary", re.compile(r"(?i)salary|gehalt\w*|vergütung\w*"), "answer"),
    ("how_heard", re.compile(r"(?i)how did you (hear|find)|aufmerksam|wie (sind|bist) (sie|du)|"
                             r"\bsource\b|quelle"), "answer"),
    ("salutation", re.compile(r"(?i)gender|geschlecht|anrede|salutation|pronoun"), "answer"),
    ("city", re.compile(r"(?i)\bcity\b|\bort\b|wohnort|stadt|\btown\b"), "fact"),
    ("country", re.compile(r"(?i)country|\bland\b"), "fact"),
    ("postal_code", re.compile(r"(?i)postal|zip|postleitzahl|\bplz\b"), "answer"),
    ("street", re.compile(r"(?i)street|straße|strasse|address|adresse|anschrift"), "answer"),
    ("declaration", re.compile(r"(?i)privacy|datenschutz|consent|einwillig|i agree|"
                               r"zustimm|terms|bedingungen|declar|erklär|confirm that"),
     "declaration"),
    ("message", re.compile(r"(?i)message|nachricht|comment|anmerkung|additional info"),
     "optional_text"),
]
DOCUMENT_KEYS = {"cv", "cover_letter", "transcript", "enrollment_certificate",
                 "exam_regulations", "residence_permit"}
SENSITIVE_DOC_TYPES = {"residence_permit", "work_permit", "passport", "id_card"}


@dataclass
class FormField:
    index: int
    label: str
    name: str
    kind: str                       # text, email, tel, select, checkbox, radio, file, textarea, date
    required: bool
    options: list[str] = field(default_factory=list)
    page: int = 1


@dataclass
class Resolution:
    field: FormField
    key: str | None
    value: str | None = None        # text value or file path
    source: str = ""                # 'fact f02', 'answer', 'document cv', ...
    status: str = "ok"              # ok | missing | needs_approval | declaration | skipped | unmapped
    note: str = ""

    def shown_value(self) -> str:
        if self.value and self.key in ("residence_permit", "nationality", "date_of_birth"):
            return "*** (sensitive)"
        return self.value or ""


def classify(f: FormField) -> tuple[str | None, str | None]:
    text = f"{f.label} {f.name}"
    for key, rx, kind in FIELD_RULES:
        if rx.search(text):
            if key in DOCUMENT_KEYS and f.kind != "file":
                continue                      # e.g. a text field mentioning "CV"
            if f.kind == "file" and key not in DOCUMENT_KEYS:
                continue
            if key == "declaration" and f.kind not in ("checkbox", "radio"):
                continue
            return key, kind
    if f.kind == "file":
        return None, "document"
    if f.kind == "checkbox" and f.required:
        return "declaration", "declaration"
    return None, None


@dataclass
class AnswerSources:
    facts: dict[str, tuple[str, str]]      # key -> (value, fact id)
    answers: dict[str, str]                # user-provided form answers
    documents: dict[str, tuple[str, bool]] # key -> (path, sensitive)


def load_sources(conn: sqlite3.Connection, application: dict, location: str) -> AnswerSources:
    facts: dict[str, tuple[str, str]] = {}
    for r in conn.execute("SELECT fact_key, content FROM profile_facts WHERE category = "
                          "'contact' AND is_private = 0"):
        c = r["content"].strip()
        if "@" in c:
            facts["email"] = facts["confirm_email"] = (c, r["fact_key"])
        elif "linkedin" in c.lower():
            facts["linkedin"] = (c if c.startswith("http") else f"https://{c}", r["fact_key"])
        elif re.fullmatch(r"\+?[\d\s()/-]{7,}", c):
            facts["phone"] = (c, r["fact_key"])
    if location:
        city, _, country = location.partition(",")
        facts["city"] = (city.strip(), "config/cv.toml location")
        if country.strip():
            facts["country"] = (country.strip(), "config/cv.toml location")
    answers = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM form_answers")}
    documents: dict[str, tuple[str, bool]] = {}
    if application.get("cv_path"):
        documents["cv"] = (application["cv_path"], False)
    if application.get("letter_path"):
        documents["cover_letter"] = (application["letter_path"], False)
    for r in conn.execute("SELECT doc_type, file_path, sensitive FROM user_documents "
                          "ORDER BY id"):
        key = "residence_permit" if r["doc_type"] in SENSITIVE_DOC_TYPES else r["doc_type"]
        documents[key] = (r["file_path"], bool(r["sensitive"]))
    return AnswerSources(facts, answers, documents)


def _pick_option(options: list[str], value: str) -> str | None:
    v = value.lower()
    for o in options:
        if o.lower() == v:
            return o
    for o in options:
        if v in o.lower() or (o.strip() and o.lower() in v):
            return o
    return None


def resolve(f: FormField, src: AnswerSources, approved_sensitive: set[str],
            accept_declarations: bool) -> Resolution:
    key, kind = classify(f)
    if key is None:
        if kind == "document":
            return Resolution(f, None, status="missing" if f.required else "skipped",
                              note="Unrecognised upload field - which document belongs here?")
        return Resolution(f, None, status="missing" if f.required else "skipped",
                          note="Unrecognised field" + (" (required)" if f.required else ""))
    if kind == "declaration":
        if accept_declarations:
            return Resolution(f, key, "true", "your explicit acceptance", "ok")
        return Resolution(f, key, status="declaration",
                          note="Declaration - ticked only with your explicit acceptance")
    if kind == "sensitive":
        have = src.documents.get(key) if f.kind == "file" else (
            (src.answers[key], True) if key in src.answers else None)
        if not have:
            return Resolution(f, key, status="missing" if f.required else "skipped",
                              note="Sensitive item not provided - never guessed")
        if key not in approved_sensitive:
            return Resolution(f, key, status="needs_approval",
                              note=f"Sensitive: needs your separate approval "
                                   f"(--approve-sensitive {key})")
        return Resolution(f, key, have[0], f"sensitive {key} (approved for this run)")
    if kind == "document":
        doc = src.documents.get(key)
        if not doc:
            return Resolution(f, key, status="missing" if f.required else "skipped",
                              note=f"No {key.replace('_', ' ')} in the documents vault")
        return Resolution(f, key, doc[0], f"document {key}")
    if kind == "fact" and key in src.facts:
        value, fact_id = src.facts[key]
    elif key in src.answers:
        value, fact_id = src.answers[key], "your answer"
    elif kind == "optional_text":
        return Resolution(f, key, status="skipped", note="Optional free text left empty")
    else:
        return Resolution(f, key, status="missing" if f.required else "skipped",
                          note=f"No approved value for '{key}' - "
                               f"set it with: python -m careerpilot answers set {key} \"...\"")
    if f.kind == "select" or (f.kind == "radio" and f.options):
        option = _pick_option(f.options, value)
        if option is None:
            return Resolution(f, key, status="missing" if f.required else "skipped",
                              note=f"Your value '{value}' is not one of the options: "
                                   f"{', '.join(f.options[:8])}")
        value = option
    return Resolution(f, key, value, f"fact {fact_id}" if kind == "fact" else fact_id)
