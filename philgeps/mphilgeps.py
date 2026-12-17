"""Scraper for the Modernized PhilGEPS (mPhilGEPS) public Bulletin Board.

PhilGEPS 1.5 (notices.philgeps.gov.ph, scraped by scraper.py) stopped taking
new notices on 1 November 2026. Agencies now post on https://philgeps.gov.ph,
whose public pages need no login and no browser:

* ``/Indexes/index`` shows the 100 newest notices (no paging). It is only used
  here to learn the newest notice number.
* ``/Indexes/viewLiveTenderDetails/<id>`` is one notice. Ids are sequential
  integers. A number that was never published returns HTTP 500.

So new notices are found by counting up from the highest id already stored,
and updates by fetching still-open notices again. Plain ``requests`` is
enough, which is why this runs on Databricks serverless (no Chromium there).

Personal details are never collected: the parser skips the Contact Person and
Created By fields. Agency names and office addresses are kept.
"""
from __future__ import annotations

import logging
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Iterable, Iterator, List, Optional

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

log = logging.getLogger("philgeps.mphilgeps")

SOURCE = "mphilgeps"
BASE = "https://philgeps.gov.ph"
INDEX_URL = BASE + "/Indexes/index"
DETAIL_URL = BASE + "/Indexes/viewLiveTenderDetails/{ref_id}"
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# Page label -> our field name. Labels not listed here are ignored, which is how
# Contact Person and Created By are left out.
LABELS = {
    "Bid Validity Period (in Days)": "bid_validity_days",
    "Control Number": "control_number",
    "Lot Type": "lot_type",
    "Approved Budget of the Contract": "approved_budget",
    "Procurement Mode": "procurement_mode",
    "Classification": "classification",
    "Applicable Procurement Rules": "applicable_rules",
    "Funding Source": "funding_source",
    "Delivery/Project Location": "delivery_location",
    "Business Category": "business_category",
    "Delivery Period": "delivery_period",
    "Client Agency": "client_agency",
    "Date created": "date_created",
    "Published Date": "published_at",
    "Closing Date": "closing_at",
    "Date Last updated": "last_updated_at",
    "Bid Form Fee": "bid_form_fee",
    "Bid Supplements": "bid_supplements",
    "Number of Downloads": "downloads",
}
ITEM_COLUMNS = {
    "Item No.": "item_no",
    "UNSPSC": "unspsc",
    "Lot Name": "lot_name",
    "Lot Description": "lot_description",
    "Quantity": "quantity",
    "Unit of Measure": "unit",
    "ABC(Estimated Budget)": "abc",
}


class NotPublished(Exception):
    """The id has no public notice (never published, or not yet)."""


# ---------------------------------------------------------------------------
# parsing (pure functions; tested against saved pages in tests/fixtures)
# ---------------------------------------------------------------------------
def _text(node) -> str:
    if isinstance(node, NavigableString):
        return str(node)
    return node.get_text("\n") if isinstance(node, Tag) else ""


def _squash(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"[ \t\r\f\v\xa0]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s).strip()
    return s or None


def _label_value(label: Tag) -> str:
    """Text after a <label> up to the next <label> (values sit between them)."""
    parts = []
    for sib in label.next_siblings:
        if isinstance(sib, Tag) and (sib.name == "label" or sib.find("label")):
            break
        parts.append(_text(sib))
    return " ".join(p.strip() for p in parts if p.strip())


def parse_notice(html: str, ref_id: str) -> Dict:
    """Turn one notice page into a dict of raw (string) fields."""
    soup = BeautifulSoup(html, "html.parser")
    block = soup.find(id="block_content")
    if block is None or "Notice Reference Number" not in block.get_text():
        raise NotPublished(ref_id)

    row: Dict = {"source": SOURCE, "ref_id": str(ref_id), "url": DETAIL_URL.format(ref_id=ref_id)}
    for label in block.find_all("label"):
        name = label.get_text(" ", strip=True)
        if name.startswith("Notice Reference Number"):
            row["page_ref_id"] = name.split(":", 1)[-1].strip()
            continue
        key = name.rstrip(": ").strip()
        if key == "Status":
            row["status"] = _squash(_label_value(label))
        elif key in LABELS:
            row[LABELS[key]] = _squash(_label_value(label))

    centers = block.find_all("center", class_="verdhana_twelvepx")
    if centers:
        row["procuring_entity"] = _squash(centers[0].get_text(" "))
        row["notice_type"] = _squash(centers[-1].get_text(" ")) if len(centers) > 1 else None
        address = [_squash(c.get_text(" ")) for c in centers[1:-1]]
        row["agency_address"] = " ".join(a.rstrip(",") + "," for a in address if a).rstrip(",") or None
    title = block.find("center", class_="verdhana_fourteenpx")
    row["title"] = _squash(title.get_text(" ")) if title else None

    desc = block.find("div", class_="wrapped-long-string1")
    row["description"] = _squash(desc.get_text("\n")) if desc else None

    row["line_items"] = _line_items(block)
    if row.get("page_ref_id") not in (None, str(ref_id)):
        raise ValueError("page shows notice %s, expected %s" % (row["page_ref_id"], ref_id))
    row.pop("page_ref_id", None)
    return row


def _line_items(block: Tag) -> List[Dict]:
    for table in block.find_all("table"):
        header = [th.get_text(" ", strip=True) for th in table.find_all("th")]
        if "UNSPSC" not in header:
            continue
        cols = [ITEM_COLUMNS.get(h) for h in header]
        items = []
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) != len(cols):
                continue
            item = {c: _squash(td.get_text("\n")) for c, td in zip(cols, cells) if c}
            if any(item.values()):
                items.append(item)
        return items
    return []


def newest_ids(html: str) -> List[int]:
    """Notice ids listed on the Bulletin Board page."""
    return sorted({int(i) for i in re.findall(r"viewLiveTenderDetails/(\d+)", html)})


# ---------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------
@dataclass
class Settings:
    workers: int = 3              # parallel connections
    min_delay: float = 0.3        # politeness pause per request, per worker (s)
    max_delay: float = 0.9
    retries: int = 4
    timeout: float = 60.0
    missing_attempts: int = 2     # HTTP 500s before an id counts as unpublished


@dataclass
class Stats:
    requested: int = 0
    scraped: int = 0
    unpublished: int = 0
    failed: List[str] = field(default_factory=list)


class Client:
    """One requests.Session per thread; every request is retried with backoff."""

    def __init__(self, settings: Optional[Settings] = None):
        self.s = settings or Settings()
        self._local = threading.local()

    def _session(self) -> requests.Session:
        if not hasattr(self._local, "session"):
            sess = requests.Session()
            sess.headers.update({"User-Agent": USER_AGENT, "Accept-Language": "en-PH,en;q=0.9"})
            self._local.session = sess
        return self._local.session

    def get(self, url: str) -> requests.Response:
        last: Optional[Exception] = None
        for attempt in range(1, self.s.retries + 1):
            time.sleep(random.uniform(self.s.min_delay, self.s.max_delay))
            try:
                r = self._session().get(url, timeout=self.s.timeout)
                if r.status_code == 500 or r.ok:
                    return r
                last = RuntimeError("HTTP %d" % r.status_code)
            except requests.RequestException as e:
                last = e
            wait = min(60.0, 2 ** attempt) * random.uniform(0.75, 1.25)
            log.info("%s attempt %d failed (%s); retrying in %.0fs", url, attempt, last, wait)
            self._local.__dict__.pop("session", None)  # fresh cookies next time
            time.sleep(wait)
        raise RuntimeError("giving up on %s: %s" % (url, last))

    def newest_id(self) -> int:
        ids = newest_ids(self.get(INDEX_URL).text)
        if not ids:
            raise RuntimeError("Bulletin Board listed no notices")
        return ids[-1]

    def notice(self, ref_id) -> Dict:
        url = DETAIL_URL.format(ref_id=ref_id)
        for _ in range(self.s.missing_attempts):
            r = self.get(url)
            if r.status_code != 500:
                row = parse_notice(r.text, str(ref_id))
                row["scraped_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
                return row
        raise NotPublished(ref_id)

    def notices(self, ids: Iterable, stats: Optional[Stats] = None) -> Iterator[Dict]:
        """Fetch many notices in parallel. Unpublished ids are skipped; ids that
        keep failing are recorded in stats.failed and skipped."""
        stats = stats if stats is not None else Stats()
        ids = list(ids)
        with ThreadPoolExecutor(max_workers=self.s.workers) as pool:
            futures = {pool.submit(self.notice, i): i for i in ids}
            for n, fut in enumerate(as_completed(futures), 1):
                i = futures[fut]
                stats.requested += 1
                try:
                    yield fut.result()
                    stats.scraped += 1
                except NotPublished:
                    stats.unpublished += 1
                except Exception as e:  # keep going; report at the end
                    log.warning("notice %s failed: %s", i, e)
                    stats.failed.append(str(i))
                if n % 250 == 0:
                    log.info("%d/%d fetched (%d notices, %d unpublished, %d failed)",
                             n, len(ids), stats.scraped, stats.unpublished, len(stats.failed))
