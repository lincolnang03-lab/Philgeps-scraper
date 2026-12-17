"""Clean scraped notices into rows for the Databricks `notices` table.

The table keeps history: one row per version of a notice, never overwritten.

* `notice_id`  identifies a notice across time ("mphilgeps-207863"). The source
  is part of it because the old site (PhilGEPS 1.5) and the new one number
  their notices separately.
* `version`    1 for the first time a notice is seen, then 2, 3, ... each time a
  scrape finds it changed. (notice_id, version) is the primary key.
* `row_hash`   a fingerprint of the notice's own content. The writer compares it
  with the latest stored version to decide whether anything changed; see
  HASH_EXCLUDE for what does not count as a change.
* dates: `published_at`, `last_updated_at` and `closing_at` are as shown on the
  site (Philippine time, stored without a time zone); `scraped_at` is when the
  page was fetched and `loaded_at` when the row was written (both UTC).

Everything here is plain Python so it can be unit-tested without Spark; the
notebooks in databricks/ call prepare_rows() and use TABLE_SCHEMA.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional

from . import categories
from .clean import clean_description, template_phrases
from .privacy import scrub_text

LEGACY_SOURCE = "philgeps_1.5"

# (column, Spark SQL type, comment). Order = column order in the table.
COLUMNS = [
    ("notice_id", "STRING NOT NULL", "Stable id of a notice across time: <source>-<ref_id>"),
    ("version", "INT NOT NULL", "1 = first time seen; +1 each time a scrape finds it changed"),
    ("source", "STRING", "mphilgeps (philgeps.gov.ph) or philgeps_1.5 (old notices.philgeps.gov.ph)"),
    ("ref_id", "STRING", "PhilGEPS notice reference number on that site"),
    ("title", "STRING", None),
    ("notice_type", "STRING", "e.g. Invitation to Bid, Request for Quotation"),
    ("status", "STRING", "As shown on the site, e.g. Published, Closed, Active"),
    ("procuring_entity", "STRING", "Agency running the procurement"),
    ("client_agency", "STRING", "Agency the purchase is for (new site only)"),
    ("agency_address", "STRING", "Procuring entity's office address (new site only)"),
    ("procurement_mode", "STRING", None),
    ("classification", "STRING", "Goods, Civil Works, Consulting Services, ..."),
    ("business_category", "STRING", "Site's category (old site list, or UNSPSC family on the new site)"),
    ("applicable_rules", "STRING", "Applicable procurement rules / trade agreement"),
    ("funding_source", "STRING", None),
    ("delivery_location", "STRING", "Province or area of delivery"),
    ("delivery_period", "STRING", None),
    ("approved_budget", "DOUBLE", "Approved Budget for the Contract, PHP"),
    ("bid_validity_days", "INT", None),
    ("control_number", "STRING", "Agency's control number (new site)"),
    ("solicitation_number", "STRING", "Agency's solicitation number (old site)"),
    ("lot_type", "STRING", "Single Lot / Multi Lot"),
    ("bid_form_fee", "DOUBLE", None),
    ("bid_supplements", "INT", "Number of bid bulletins/supplements"),
    ("downloads", "INT", "Times the bid documents were downloaded (not a change signal)"),
    ("description", "STRING", "Notice text; phone numbers and emails removed"),
    ("description_clean", "STRING", "description without standard template sentences, max 6,000 chars"),
    ("line_items", "ARRAY<STRUCT<item_no: INT, unspsc: STRING, lot_name: STRING, "
                   "lot_description: STRING, quantity: DOUBLE, unit: STRING, abc: DOUBLE>>",
     "Items being bought (new site): UNSPSC code, name, quantity, estimated budget"),
    ("sector", "STRING", "Rule-based sector"),
    ("sector_source", "STRING", "How sector was decided: unspsc, site_category, title_keywords"),
    ("region", "STRING", None),
    ("budget_bracket", "STRING", None),
    ("url", "STRING", None),
    ("date_created", "TIMESTAMP_NTZ", "When the agency created the notice (Philippine time)"),
    ("published_at", "TIMESTAMP_NTZ", "Publish date on the site (Philippine time)"),
    ("last_updated_at", "TIMESTAMP_NTZ", "Site's 'Date Last updated' (Philippine time)"),
    ("closing_at", "TIMESTAMP_NTZ", "Bid closing date and time (Philippine time)"),
    ("scraped_at", "TIMESTAMP", "When this version was fetched from the site (UTC)"),
    ("loaded_at", "TIMESTAMP", "When this row was written to the table (UTC)"),
    ("run_id", "STRING", "Job run that loaded the row"),
    ("row_hash", "STRING", "Fingerprint of the content columns; a new version is written when it changes"),
]
TABLE_SCHEMA = ", ".join("%s %s" % (c, t.replace(" NOT NULL", "")) for c, t, _ in COLUMNS)

# Not part of a notice's content, so a difference here alone is not a new version:
# bookkeeping, things we derive ourselves (they change when our rules change),
# the download counter (ticks up all day), and the site's "Date Last updated",
# which PhilGEPS also bumps in a nightly batch when nothing visible changed.
HASH_EXCLUDE = {
    "notice_id", "version", "row_hash", "scraped_at", "loaded_at", "run_id",
    "description_clean", "sector", "sector_source", "region", "budget_bracket",
    "downloads", "last_updated_at", "url",
}
HASH_COLUMNS = [c for c, _, _ in COLUMNS if c not in HASH_EXCLUDE]


# ---------------------------------------------------------------------------
# value parsing
# ---------------------------------------------------------------------------
_DATE_FORMATS = ("%d-%b-%Y %I:%M %p", "%d-%b-%Y", "%d/%m/%Y %I:%M %p", "%d/%m/%Y")


def parse_datetime(s: Optional[str]) -> Optional[datetime]:
    """'17-Dec-2026 12:00 AM' (new site) or '09/12/2026 1:00 AM' (old site, day first)."""
    s = re.sub(r"\s+", " ", (s or "").strip())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def parse_number(s) -> Optional[float]:
    if isinstance(s, (int, float)):
        return float(s)
    s = re.sub(r"[^\d.\-]", "", str(s or ""))
    try:
        return float(s) if s not in ("", ".", "-") else None
    except ValueError:
        return None


def parse_int(s) -> Optional[int]:
    n = parse_number(s)
    return int(n) if n is not None else None


def _utc(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _blank(s) -> Optional[str]:
    s = (s or "").strip() if isinstance(s, str) else s
    return s if s not in ("", "-") else None


# ---------------------------------------------------------------------------
# per-source mapping to table columns
# ---------------------------------------------------------------------------
def _from_mphilgeps(r: Dict) -> Dict:
    items = [{
        "item_no": parse_int(it.get("item_no")),
        "unspsc": _blank(it.get("unspsc")),
        "lot_name": _blank(it.get("lot_name")),
        "lot_description": _blank(it.get("lot_description")),
        "quantity": parse_number(it.get("quantity")),
        "unit": _blank(it.get("unit")),
        "abc": parse_number(it.get("abc")),
    } for it in r.get("line_items") or []]
    return {
        "source": r["source"], "ref_id": str(r["ref_id"]),
        "title": _blank(r.get("title")), "notice_type": _blank(r.get("notice_type")),
        "status": _blank(r.get("status")), "procuring_entity": _blank(r.get("procuring_entity")),
        "client_agency": _blank(r.get("client_agency")), "agency_address": _blank(r.get("agency_address")),
        "procurement_mode": _blank(r.get("procurement_mode")),
        "classification": _blank(r.get("classification")),
        "business_category": _blank(r.get("business_category")),
        "applicable_rules": _blank(r.get("applicable_rules")),
        "funding_source": _blank(r.get("funding_source")),
        "delivery_location": _blank(r.get("delivery_location")),
        "delivery_period": _blank(r.get("delivery_period")),
        "approved_budget": parse_number(r.get("approved_budget")),
        "bid_validity_days": parse_int(r.get("bid_validity_days")),
        "control_number": _blank(r.get("control_number")), "solicitation_number": None,
        "lot_type": _blank(r.get("lot_type")),
        "bid_form_fee": parse_number(r.get("bid_form_fee")),
        "bid_supplements": parse_int(r.get("bid_supplements")),
        "downloads": parse_int(r.get("downloads")),
        "description": r.get("description"), "line_items": items, "url": r.get("url"),
        "date_created": parse_datetime(r.get("date_created")),
        "published_at": parse_datetime(r.get("published_at")),
        "last_updated_at": parse_datetime(r.get("last_updated_at")),
        "closing_at": parse_datetime(r.get("closing_at")),
        "scraped_at": _utc(r.get("scraped_at")),
    }


def _from_legacy(r: Dict) -> Dict:
    """A row of the old site's dataset (dataset/notices.json / SQLite)."""
    return {
        "source": LEGACY_SOURCE, "ref_id": str(r["ref_id"]),
        "title": _blank(r.get("title")), "notice_type": _blank(r.get("notice_type")),
        "status": _blank(r.get("status")), "procuring_entity": _blank(r.get("procuring_entity")),
        "client_agency": _blank(r.get("client_agency")), "agency_address": None,
        "procurement_mode": _blank(r.get("procurement_mode")),
        "classification": _blank(r.get("classification")),
        "business_category": _blank(r.get("site_category")),
        "applicable_rules": _blank(r.get("trade_agreement")), "funding_source": None,
        "delivery_location": _blank(r.get("area_of_delivery")),
        "delivery_period": _blank(r.get("delivery_period")),
        "approved_budget": parse_number(r.get("approved_budget")), "bid_validity_days": None,
        "control_number": None, "solicitation_number": _blank(r.get("solicitation_number")),
        "lot_type": None, "bid_form_fee": None,
        "bid_supplements": parse_int(r.get("bid_supplements")),
        "downloads": parse_int(r.get("document_requests")),
        "description": r.get("description"), "line_items": [], "url": r.get("url"),
        "date_created": parse_datetime(r.get("date_created")),
        "published_at": parse_datetime(r.get("publish_date")),
        "last_updated_at": parse_datetime(r.get("last_updated")),
        "closing_at": parse_datetime(r.get("closing_datetime")),
        "scraped_at": _utc(r.get("detail_scraped_at") or r.get("first_seen_at")),
    }


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def row_hash(row: Dict) -> str:
    content = {c: row.get(c) for c in HASH_COLUMNS}
    blob = json.dumps(content, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def prepare_rows(raw_rows: Iterable[Dict], corpus: Iterable[Dict] = ()) -> List[Dict]:
    """Raw scraped rows (either site) -> table rows, without version/loaded_at/run_id
    (the writer adds those).

    corpus: extra {"procuring_entity", "description"} rows (e.g. the latest stored
    versions) used with this batch to learn which sentences are template text.
    """
    rows = []
    for r in raw_rows:
        row = _from_mphilgeps(r) if r.get("source") == "mphilgeps" else _from_legacy(r)
        row["notice_id"] = "%s-%s" % (row["source"], row["ref_id"])
        if row["description"]:
            row["description"] = scrub_text(row["description"])
        sector, how = categories.categorize(row["business_category"], row["title"] or "",
                                            row["description"] or "", row["line_items"])
        row["sector"], row["sector_source"] = sector, how
        region = categories.region_for(row["delivery_location"])
        if region == "Unknown" and row["agency_address"]:  # "..., Los Baños, Laguna, Region IV-A"
            region = categories.region_from_entity(", " + row["agency_address"])
        if region == "Unknown":
            region = categories.region_from_entity(row["procuring_entity"])
        row["region"] = region
        row["budget_bracket"] = categories.budget_bracket(row["approved_budget"])
        rows.append(row)

    # Several scrapes of one notice in a batch: keep the newest.
    latest: Dict[str, Dict] = {}
    for row in rows:
        prev = latest.get(row["notice_id"])
        if prev is None or (row["scraped_at"] or datetime.min.replace(tzinfo=timezone.utc)) >= \
                (prev["scraped_at"] or datetime.min.replace(tzinfo=timezone.utc)):
            latest[row["notice_id"]] = row
    rows = list(latest.values())

    template = template_phrases(rows + [dict(c) for c in corpus])
    for row in rows:
        row["description_clean"] = (clean_description(row["description"], template)
                                    if row["description"] else None)
        row["row_hash"] = row_hash(row)
    return rows
