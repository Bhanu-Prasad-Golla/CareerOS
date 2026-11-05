"""Playwright page helpers: read form fields, fill them, find buttons, detect stops.

Nothing here decides WHAT to fill - see mapping.py and engine.py.
"""

from __future__ import annotations

import re

from careerpilot.apply.mapping import FormField

_READ_FIELDS_JS = r"""
() => {
  // markers from an earlier page (still in the DOM, now hidden) must not collide
  document.querySelectorAll('[data-cp-idx]').forEach(e => e.removeAttribute('data-cp-idx'));
  const out = []; let i = 0;
  const vis = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const t = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden','submit','button','reset','image'].includes(t)) continue;
    // file inputs are often styled invisible: use their container's visibility instead
    if (el.disabled || !(vis(el) || (t === 'file' && el.parentElement && vis(el.parentElement))))
      continue;
    if (t === 'radio' && out.some(o => o.kind === 'radio' && o.name === el.name)) continue;
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                 if (l) label = l.innerText; }
    if (!label && t !== 'radio') { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label && el.getAttribute('aria-labelledby'))
      label = el.getAttribute('aria-labelledby').split(' ')
        .map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
    if (!label && t === 'radio') { const fs = el.closest('fieldset');
      if (fs && fs.querySelector('legend')) label = fs.querySelector('legend').innerText; }
    if (!label) label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
    const required = el.required || el.getAttribute('aria-required') === 'true' ||
                     /\*\s*$/.test(label.trim());
    let options = [];
    if (el.tagName === 'SELECT')
      options = Array.from(el.options).filter(o => o.value !== '').map(o => o.text.trim());
    if (t === 'radio')
      options = Array.from(document.querySelectorAll(
          `input[type=radio][name="${CSS.escape(el.name)}"]`)).map(r => {
        const l = r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
        return ((l && l.innerText) || r.value).trim(); });
    el.setAttribute('data-cp-idx', String(i));
    out.push({index: i, kind: el.tagName === 'SELECT' ? 'select' :
                               el.tagName === 'TEXTAREA' ? 'textarea' : t,
              label: label.replace(/\s+/g, ' ').replace(/\*\s*$/, '').trim(),
              name: el.name || el.id || '', required, options});
    i++;
  }
  return out;
}
"""

NEXT = re.compile(r"(?i)^\s*(next|weiter|continue|fortfahren|nächste\w*|save (and|&) continue)\b")
SUBMIT = re.compile(r"(?i)submit|send application|absenden|bewerbung (ab)?senden|^\s*send\s*$|"
                    r"apply now|jetzt bewerben|^\s*bewerben\s*$|^\s*apply\s*$")
OPEN_FORM = re.compile(r"(?i)apply|bewerben|i'?m interested|interessiert")

CAPTCHA_FRAME = re.compile(r"(?i)recaptcha|hcaptcha|turnstile|captcha|arkoselabs|funcaptcha")
CAPTCHA_TEXT = re.compile(r"(?i)i'?m not a robot|ich bin kein roboter|verify you are human|"
                          r"bestätigen sie, dass sie ein mensch")
MFA_TEXT = re.compile(r"(?i)verification code|one-?time (pass)?code|bestätigungscode|"
                      r"two-?factor|2fa|authenticator app|sicherheitscode")
ASSESSMENT_TEXT = re.compile(r"(?i)online[- ]?assessment|coding challenge|eignungstest|"
                             r"online[- ]?test|start the test|quiz|game-based assessment")
BLOCKED_TEXT = re.compile(r"(?i)access denied|zugriff verweigert|too many requests|"
                          r"unusual traffic|request blocked")
CONFIRM_TEXT = re.compile(
    r"(?i)thank you for (your )?appl\w*|application (has been |was )?(received|submitted|sent)|"
    r"vielen dank für (ihre|deine) bewerbung|bewerbung (ist |wurde )?(erfolgreich )?"
    r"(eingegangen|übermittelt|versendet|abgeschickt)")
REF_TEXT = re.compile(r"(?i)(?:reference|referenz|application id|bewerbungs-?id|vorgangs\w*)"
                      r"\s*(?:number|nummer|no\.?|nr\.?)?\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{3,})")


def read_fields(page, page_no: int) -> list[FormField]:
    return [FormField(page=page_no, **f) for f in page.evaluate(_READ_FIELDS_JS)]


def fill(page, res) -> None:
    f = res.field
    loc = page.locator(f'[data-cp-idx="{f.index}"]')
    if f.kind == "file":
        loc.set_input_files(res.value)
    elif f.kind == "select":
        loc.select_option(label=res.value)
    elif f.kind == "checkbox":
        loc.check()
    elif f.kind == "radio":
        group = page.locator(f'input[type=radio][name="{f.name}"]')
        for i in range(group.count()):
            r = group.nth(i)
            rid = r.get_attribute("id")
            text = page.locator(f'label[for="{rid}"]').inner_text() if rid else ""
            if (text or r.get_attribute("value") or "").strip().lower() == res.value.lower():
                r.check()
                return
        raise ValueError(f"Radio option {res.value!r} not found")
    else:
        loc.fill(res.value)


def _buttons(page):
    loc = page.locator("button:visible, input[type=submit]:visible, a[role=button]:visible, "
                       "[role=button]:visible")
    out = []
    for i in range(loc.count()):
        b = loc.nth(i)
        text = (b.inner_text() or b.get_attribute("value") or b.get_attribute("aria-label")
                or "").strip()
        out.append((text, b))
    return out


def find_button(page, pattern: re.Pattern):
    for text, b in _buttons(page):
        if pattern.search(text):
            return text, b
    return None


def detect_stop(page, last_status: int | None = None) -> str | None:
    """Reason to stop and hand over to the user, or None."""
    if last_status in (401, 403, 429):
        return f"Website refused access (HTTP {last_status})"
    for frame in page.frames[1:]:
        if CAPTCHA_FRAME.search(frame.url or ""):
            try:
                el = frame.frame_element()
                box = el.bounding_box() if el else None
            except Exception:                   # detached frame
                box = None
            if box and box["width"] > 50 and box["height"] > 30:
                return "CAPTCHA shown - please complete it yourself"
    body = page.inner_text("body") if page.locator("body").count() else ""
    if CAPTCHA_TEXT.search(body):
        return "CAPTCHA shown - please complete it yourself"
    if BLOCKED_TEXT.search(body):
        return "Website restriction / blocked request"
    if page.locator("input[type=password]:visible").count():
        return "Login required - CareerPilot does not log in to accounts"
    if MFA_TEXT.search(body):
        return "Multi-factor verification requested"
    headings = " ".join(page.locator("h1, h2, h3, button").all_inner_texts())
    if ASSESSMENT_TEXT.search(headings):
        return "Assessment / test detected - must be done by you"
    return None


def captcha_present(page) -> bool:
    """Invisible CAPTCHA scripts (may block the final submit)."""
    return any(CAPTCHA_FRAME.search(f.url or "") for f in page.frames[1:]) or \
        bool(re.search(r"(?i)g-recaptcha|h-captcha|cf-turnstile|grecaptcha", page.content()))


def validation_errors(page) -> list[str]:
    texts = []
    for sel in ("[role=alert]:visible", ".error:visible", ".invalid-feedback:visible",
                ".field-error:visible", "[aria-live=assertive]:visible"):
        texts += [t.strip() for t in page.locator(sel).all_inner_texts() if t.strip()]
    invalid = page.locator("[aria-invalid=true]:visible").count()
    if invalid and not texts:
        texts.append(f"{invalid} field(s) marked invalid")
    return list(dict.fromkeys(texts))


def confirmation(page) -> tuple[str | None, str | None]:
    body = page.inner_text("body") if page.locator("body").count() else ""
    m = CONFIRM_TEXT.search(body)
    if not m:
        return None, None
    start = max(0, m.start() - 80)
    snippet = " ".join(body[start: m.end() + 200].split())
    ref = REF_TEXT.search(body)
    return snippet, (ref.group(1) if ref else None)
