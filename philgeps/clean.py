"""Shorten notice descriptions to the part that's specific to each notice.

Most PhilGEPS descriptions are an Invitation to Bid built from the same government
template: "Bids received in excess of the ABC shall be automatically rejected...",
"Bidding will be conducted through open competitive bidding procedures...". That text
says nothing about what is being bought, and it makes every notice look alike to a
search index. A few agencies also paste whole bidding documents (200,000+ characters).

clean_descriptions() adds `description_clean` to each row:

1. Split the description into sentences.
2. Drop a sentence when most of its 5-word phrases also appear in notices from at least
   MIN_AGENCIES different agencies. Counting agencies rather than notices means one
   agency's own repeated content (say, the same item list across five lots) is kept.
3. Drop leftover fragments with no words (paragraph numbers like "2. 3. 4.").
4. Cut at MAX_CHARS, on a sentence boundary. The notice-specific details (what, where,
   budget, schedule) come first in an Invitation to Bid.
5. If nothing is left (a short notice that is all template, or just "PR# 10-26-1562"),
   keep the original text.

The original `description` is left unchanged.
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Dict, List, Set

MIN_AGENCIES = 5      # a phrase used by this many agencies is template text
TEMPLATE_SHARE = 0.6  # drop a sentence when this share of its phrases are template text
MAX_CHARS = 6000
PHRASE_WORDS = 5

_SPLIT = re.compile(r"(?<=[.;!?])\s+(?=\S)|\s+(?=\(?\d{1,2}[.)]\s)")
_WORD = re.compile(r"[a-z]+")
_HAS_WORDS = re.compile(r"[A-Za-z]{3,}")


def split_sentences(text: str) -> List[str]:
    return [s.strip() for s in _SPLIT.split(text or "") if s.strip()]


def _phrases(sentence: str) -> Set[str]:
    w = _WORD.findall(sentence.lower())
    return {" ".join(w[i:i + PHRASE_WORDS]) for i in range(len(w) - PHRASE_WORDS + 1)}


def template_phrases(rows: List[Dict], min_agencies: int = MIN_AGENCIES) -> Set[str]:
    agencies = defaultdict(set)
    for r in rows:
        seen: Set[str] = set()
        for s in split_sentences(r.get("description") or ""):
            seen |= _phrases(s)
        for p in seen:
            agencies[p].add(r.get("procuring_entity") or r.get("ref_id"))
    return {p for p, a in agencies.items() if len(a) >= min_agencies}


def clean_description(text: str, template: Set[str], max_chars: int = MAX_CHARS) -> str:
    kept, size = [], 0
    for s in split_sentences(text):
        if not _HAS_WORDS.search(s):
            continue
        p = _phrases(s)
        if p and len(p & template) / len(p) >= TEMPLATE_SHARE:
            continue
        if size + len(s) > max_chars:
            if not kept:  # one enormous "sentence": cut it at a word boundary
                kept.append(s[:max_chars].rsplit(" ", 1)[0])
            break
        kept.append(s)
        size += len(s) + 1
    if not kept:  # all template (or just a PR number): keep the original rather than nothing
        return (text or "").strip()[:max_chars]
    return " ".join(kept)


def clean_descriptions(rows: List[Dict]) -> List[Dict]:
    """Add `description_clean` to every row (in place) and return the rows."""
    template = template_phrases(rows)
    for r in rows:
        r["description_clean"] = clean_description(r.get("description") or "", template)
    return rows
