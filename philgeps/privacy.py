"""Remove personal contact details before data leaves this machine.

Used for the public dataset in git (dataset/notices.json). The full data,
with contact details, stays in data/ (not tracked).
"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List

# Fields dropped entirely from the public dataset.
PRIVATE_FIELDS = ("contact_person",)
# Free-text fields that can embed contact blocks ("BAC Secretary ... 0917-123-4567 x@y.com").
SCRUB_FIELDS = ("description",)

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# PH mobile numbers, even when glued to text ("No.09058873115", "CP#0917-123-4567", "+639171234567")
MOBILE = re.compile(r"(?<!\d)(?:\+?63|0)[\s-]?9\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)")
# Other runs of digits with phone-style separators: (02) 8123-4567, 63-45-8932208.
# Not after a letter or "/" (keeps "Php2,000,000", "RA No. 12009", dates like 11/23/2026),
# and not part of a decimal or comma-grouped amount.
PHONE_CANDIDATE = re.compile(r"(?<![A-Za-z/,])(?<!\d\.)\+?\(?\d[\d\s()\-]{5,}\d(?!\d)(?![/,]\d)(?!\.\d)")
ISO_DATE = re.compile(r"(?:19|20)\d\d-\d\d-\d\d")
# PH landlines with an area code: (047) 611-4831, 038-427-7350, 077-600-8000, (02) 8123 4567
LANDLINE = re.compile(r"(?:\(\s*0?\d{1,4}\s*\)|(?<!\d)0\d{1,3}(?=[\s-]))[\s-]?\d{3,4}[\s-]?\d{4}(?!\d)")
# Whatever number follows a phone label: "Tel. No.: 333-1234", "Telefax: 8-123-45", "CP# 0917..."
LABELLED = re.compile(r"(?i)\b(tel(?:ephone|efax)?|phone|fax|mobile|cell(?:phone)?|cp|landline)\b"
                      r"([\s.#:/]*(?:nos?\.?|number|numbers)?[\s.:#]*)(\+?[\d(][\d\s()\-/+]{5,}\d)")


def _phone(m: "re.Match") -> str:
    s = m.group(0)
    digits = re.sub(r"\D", "", s)
    if not 7 <= len(digits) <= 13 or ISO_DATE.fullmatch(s.strip()):
        return s
    return "[phone removed]"


def scrub_text(text: str) -> str:
    if not text:
        return text
    text = EMAIL.sub("[email removed]", text)
    text = MOBILE.sub("[phone removed]", text)
    text = LANDLINE.sub("[phone removed]", text)
    text = LABELLED.sub(lambda m: m.group(1) + m.group(2) + "[phone removed]", text)
    return PHONE_CANDIDATE.sub(_phone, text)


def public_rows(rows: Iterable[Dict]) -> List[Dict]:
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k not in PRIVATE_FIELDS}
        for f in SCRUB_FIELDS:
            if isinstance(r.get(f), str):
                r[f] = scrub_text(r[f])
        out.append(r)
    return out
