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
# PH mobile numbers, even when glued to text ("No.09058873115", "CP#0917-123-4567", "+639171234567",
# "+639 565944201")
MOBILE = re.compile(r"(?<!\d)(?:\+?63|0)[\s-]?9[\s-]?\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\d)")
# PH landlines with an area code: (047) 611-4831, 038-427-7350, 077-600-8000, (02) 8123 4567
LANDLINE = re.compile(r"(?:\(\s*0?\d{1,4}\s*\)|(?<!\d)0\d{1,3}(?=[\s-]))[\s-]?\d{3,4}[\s-]?\d{4}(?!\d)")
# Whatever number follows a phone label: "Tel. No.: 333-1234", "Telefax: 8-123-45", "CP# 0917...",
# "Contact No.: 8588-9900", "Trunk line: 8588-9900"
LABELLED = re.compile(r"(?i)\b(tel(?:ephones?|efax)?|phones?|fax|mobile|cell(?:phone)?|cp|landline|"
                      r"contact|hotline|trunk\s*line)\b"
                      r"([\s.#:/]*(?:nos?\.?|number|numbers)?[\s.:#]*)(\+?[\d(][\d\s()\-/+]{5,}\d)")
# Unlabelled numbers shaped like a PH phone number: 8588-9900, 633-9438, 8-551-2200, 626-59-57,
# (+632) 8372-3188, 63-45-8932208. Reference numbers ("GO-26-10-142", "PR No. 2026-0123",
# "20261020-01", "B20265597") are a different shape or are glued to other text, so they don't match.
PHONE_SHAPE = re.compile(
    r"(?<![\w\-/.,])"
    r"(?P<prefix>\(\+?\d{1,4}\)\s?|\+?63[\s-]\d{1,3}[\s-])?"
    r"(?P<num>\d{3,4}[\s-]\d{4}|\d-\d{3}-\d{4}|\d{3}-\d{2}-\d{2}|(?<=[\s-])\d{7,8})"
    r"(?![\w\-/]|[.,]\d)"
)
YEAR = re.compile(r"(?:19|20)\d\d")
# A reference label just before a number means it's a reference, not a phone: "PR No.", "Bid No.:", "SN", "ID"
REF_LABEL = re.compile(r"(?i)(?:\bnos?\b\.?|#|\bid\b|\bsn\b|\bref\b\.?|\bcode\b|\bseries\b|\blot\b|"
                       r"\baccount\b|\bacct\b\.?|\bpasscode\b)[\s.:#-]*$")
# More numbers listed right after a removed one: "[phone removed] or 6210-044", "[phone removed]/228-8570",
# "[phone removed] ; 0927 – 244 -1509"
FOLLOW_ON = re.compile(r"(\[phone removed\]\s*(?:/|;|,|&|\bor\b|\band\b)\s*)(\+?[\d(][\d\s()\-–]{4,}\d)")
PHONE_HINT_AFTER = re.compile(r"(?i)^\s*(?:to\s*\d{1,2}\s*)?(?:loc(?:al)?\b|\[email removed\]|\[phone removed\])")


def _phone(m: "re.Match") -> str:
    s, num = m.group(0), m.group("num")
    if m.group("prefix") is None:
        if num.isdigit():  # a bare 7-8 digit number counts only with a country/area code in front
            return s
        groups = re.split(r"[\s-]", num)
        if YEAR.fullmatch(groups[0]) or YEAR.fullmatch(groups[-1]):  # "2945-2026", "2026 1234"
            return s
        before = m.string[max(0, m.start() - 20):m.start()]
        after = m.string[m.end():m.end() + 20]
        if REF_LABEL.search(before) and not PHONE_HINT_AFTER.match(after):
            return s
    return "[phone removed]"


def scrub_text(text: str) -> str:
    if not text:
        return text
    text = EMAIL.sub("[email removed]", text)
    text = MOBILE.sub("[phone removed]", text)
    text = LANDLINE.sub("[phone removed]", text)
    text = LABELLED.sub(lambda m: m.group(1) + m.group(2) + "[phone removed]", text)
    text = PHONE_SHAPE.sub(_phone, text)
    while True:  # each pass removes the next number in a list
        new = FOLLOW_ON.sub(_follow_on, text)
        if new == text:
            return text
        text = new


def _follow_on(m: "re.Match") -> str:
    if len(re.sub(r"\D", "", m.group(2))) < 6:  # "[phone removed] or 2 other numbers"
        return m.group(0)
    return m.group(1) + "[phone removed]"


def public_rows(rows: Iterable[Dict]) -> List[Dict]:
    out = []
    for r in rows:
        r = {k: v for k, v in r.items() if k not in PRIVATE_FIELDS}
        for f in SCRUB_FIELDS:
            if isinstance(r.get(f), str):
                r[f] = scrub_text(r[f])
        out.append(r)
    return out
