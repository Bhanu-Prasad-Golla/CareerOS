"""Common job record used by every connector, plus normalisation helpers."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

JOB_TYPES = ("internship", "master_thesis", "werkstudent", "full_time")


@dataclass
class RawJob:
    source: str                         # connector name, e.g. 'greenhouse', 'manual'
    title: str
    company: str
    url: str | None = None              # posting page
    location: str | None = None
    country: str | None = None          # ISO code if known, e.g. 'DE'
    description: str = ""               # plain text
    employment_type: str | None = None  # raw label from the source
    posted_at: str | None = None        # ISO date (YYYY-MM-DD)
    deadline: str | None = None
    apply_url: str | None = None
    external_id: str | None = None      # ID at the source
    job_type: str | None = None         # one of JOB_TYPES if the source states it
    query: str | None = None            # search term that found it (for yield stats)
    # posted_at = ORIGINAL publication (any format; normalised to UTC on save)
    date_source: str | None = None      # evidence, e.g. 'bundesagentur:datumErsteVeroeffentlichung'
    source_updated_at: str | None = None    # update at the source - never makes a job new
    republished_at: str | None = None       # re-publication - never makes a job new


# ---------------------------------------------------------------- HTML -> text
class _TextExtractor(HTMLParser):
    _BLOCK = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._BLOCK:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(value: str | None) -> str:
    if not value:
        return ""
    parser = _TextExtractor()
    parser.feed(html.unescape(value))  # some APIs return escaped HTML
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


# ---------------------------------------------------------------- job type
_TYPE_RULES = [
    ("master_thesis", re.compile(
        r"(?i)master\s*-?\s*arbeit|abschlussarbeit|masterand|master'?s?\s+thesis|\bthesis\b|"
        r"abschlussarbeit")),
    ("werkstudent", re.compile(
        r"(?i)werkstudent|working\s+student|studentische[rn]?\s+(?:mit)?arbeiter|"
        r"studentische\s+hilfskraft|student\s+assistant|student\s+job")),
    ("internship", re.compile(r"(?i)praktik|internship|\bintern\b|\binterns\b")),
]
_SOURCE_TYPE_LABELS = {
    "intern": "internship", "internship": "internship", "praktikum": "internship",
    "working_student": "werkstudent", "werkstudent": "werkstudent",
    "thesis": "master_thesis",
}


def classify_job_type(title: str, employment_type: str | None = None) -> str:
    """Decide the job type from the title (and the source's label).

    The description is ignored on purpose: full-time ads often mention
    internships or theses in passing.
    """
    if employment_type:
        label = employment_type.strip().lower().replace("-", "_").replace(" ", "_")
        if label in _SOURCE_TYPE_LABELS:
            return _SOURCE_TYPE_LABELS[label]
    for job_type, pattern in _TYPE_RULES:
        if pattern.search(title or ""):
            return job_type
    return "full_time"


# ---------------------------------------------------------------- location
COUNTRY_NAMES = {
    "DE": ["germany", "deutschland"], "AT": ["austria", "österreich"],
    "CH": ["switzerland", "schweiz", "suisse"], "NL": ["netherlands", "niederlande", "nederland"],
    "BE": ["belgium", "belgien", "belgique"], "FR": ["france", "frankreich"],
    "IT": ["italy", "italien", "italia"], "ES": ["spain", "spanien", "españa"],
    "PT": ["portugal"], "PL": ["poland", "polen", "polska"], "CZ": ["czech", "tschechien"],
    "SE": ["sweden", "schweden", "sverige"], "DK": ["denmark", "dänemark", "danmark"],
    "NO": ["norway", "norwegen", "norge"], "FI": ["finland", "finnland", "suomi"],
    "IE": ["ireland", "irland"], "LU": ["luxembourg", "luxemburg"], "HU": ["hungary", "ungarn"],
    "RO": ["romania", "rumänien"], "GB": ["united kingdom", "england", "scotland", "uk"],
}
EUROPE = set(COUNTRY_NAMES)
# common non-European locations, so such jobs can be filtered out
COUNTRY_NAMES.update({
    "US": ["usa", "united states", "u.s."], "CA": ["canada", "kanada"],
    "IN": ["india", "indien"], "CN": ["china"], "JP": ["japan"], "KR": ["korea"],
    "SG": ["singapore", "singapur"], "AU": ["australia", "australien"], "BR": ["brazil", "brasilien"],
    "MX": ["mexico", "mexiko"], "IL": ["israel"], "AE": ["united arab emirates", "dubai"],
})
GERMAN_CITIES = {
    "berlin", "hamburg", "münchen", "munich", "köln", "cologne", "frankfurt", "stuttgart",
    "düsseldorf", "dortmund", "essen", "leipzig", "bremen", "bremerhaven", "dresden", "hannover",
    "hanover", "nürnberg", "nuremberg", "duisburg", "bochum", "wuppertal", "bielefeld", "bonn",
    "münster", "karlsruhe", "mannheim", "augsburg", "wiesbaden", "aachen", "braunschweig",
    "kiel", "chemnitz", "magdeburg", "freiburg", "erlangen", "ingolstadt", "wolfsburg",
    "regensburg", "ulm", "heilbronn", "darmstadt", "paderborn", "oldenburg", "osnabrück",
    "würzburg", "jena", "göttingen", "kassel", "rostock", "saarbrücken", "mainz", "potsdam",
    "lübeck", "friedrichshafen", "böblingen", "sindelfingen", "weissach", "renningen",
    "gerlingen", "hildesheim", "salzgitter", "zwickau", "schweinfurt", "herzogenaurach",
}
_CODE_RE = re.compile(r"^[A-Za-z]{2}$")


def infer_country(location: str | None, country: str | None = None) -> str | None:
    """ISO country code from the source's country field or the location text."""
    for value in (country, location):
        if not value:
            continue
        v = value.strip()
        if _CODE_RE.match(v) and v.upper() in COUNTRY_NAMES:
            return v.upper()
        low = v.lower()
        for code, names in COUNTRY_NAMES.items():
            if any(re.search(rf"\b{re.escape(n)}\b", low) for n in names):
                return code
        if re.search(r"(?:,|\s)\s*DE\s*$", v):
            return "DE"
        if any(re.search(rf"\b{re.escape(c)}\b", low) for c in GERMAN_CITIES):
            return "DE"
    return None


# ---------------------------------------------------------------- language
_DE_WORDS = {"und", "der", "die", "das", "mit", "für", "wir", "sie", "ihre", "bei", "von", "zu",
             "eine", "ist", "auf", "des", "im", "kenntnisse", "aufgaben", "dein", "deine"}
_EN_WORDS = {"and", "the", "with", "for", "we", "you", "your", "of", "to", "in", "is", "are",
             "our", "experience", "skills", "will"}


def detect_language(text: str) -> str | None:
    words = re.findall(r"[a-zäöüß]+", (text or "").lower())
    if len(words) < 20:
        return None
    de = sum(w in _DE_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    return "de" if de > en else "en"


# ---------------------------------------------------------------- duplicates
_GENDER_TAG = re.compile(
    r"\(\s*(?:[mwfdxi]\s*[/|,]\s*){1,3}[mwfdxi]\s*\)|\(\s*all\s+genders?\s*\)|\(\s*gn\*?\s*\)|"
    r"\(\s*w/m/d\s*\)|\*in\b|:in\b", re.IGNORECASE)
_COMPANY_SUFFIX = re.compile(
    r"\b(?:gmbh|ag|se|kg|kgaa|mbh|co|ltd|limited|inc|llc|bv|b\.v|sa|s\.a|plc|ug|gbr|e\.v)\b\.?",
    re.IGNORECASE)


def _norm(text: str) -> str:
    text = text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def normalise_title(title: str) -> str:
    return _norm(_GENDER_TAG.sub(" ", title or ""))


def normalise_company(company: str) -> str:
    return _norm(_COMPANY_SUFFIX.sub(" ", (company or "").replace("&", " ")))


def normalise_city(location: str | None) -> str:
    if not location:
        return ""
    first = re.split(r"[,/;|(]", location)[0]
    return _norm(first)


def dedup_key(job: RawJob) -> str:
    """Same company + title + city => same vacancy, whichever site it came from."""
    company = normalise_company(job.company)
    if not company and job.url:      # e.g. alert without company: the link identifies it
        raw = f"url|{job.url}"
    else:
        raw = "|".join((company, normalise_title(job.title), normalise_city(job.location)))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
