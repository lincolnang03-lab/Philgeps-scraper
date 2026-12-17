import copy
import unittest
from datetime import datetime, timezone
from pathlib import Path

from philgeps import categories
from philgeps.mphilgeps import parse_notice
from philgeps.pipeline import (COLUMNS, HASH_COLUMNS, TABLE_SCHEMA, parse_datetime,
                               prepare_rows, row_hash)

FIXTURES = Path(__file__).parent / "fixtures"


def scraped(ref_id, when="2026-12-17T03:00:00+00:00"):
    html = (FIXTURES / ("mphilgeps_%s.html" % ref_id)).read_text(encoding="utf-8")
    r = parse_notice(html, ref_id)
    r["scraped_at"] = when
    return r


LEGACY = {
    "ref_id": "13308848", "url": "https://notices.philgeps.gov.ph/x?refID=13308848",
    "title": "1209 HOME FOR THE GIRLS", "procuring_entity": "CITY OF CEBU", "site_category": "Food Stuff",
    "publish_date": "02/12/2026", "closing_datetime": "09/12/2026 1:00 AM",
    "notice_type": "Request for Quotation", "solicitation_number": "RFQ-1",
    "trade_agreement": "Implementing Rules and Regulations", "procurement_mode": "Small Value Procurement",
    "classification": "Goods", "approved_budget": 6889800.0, "delivery_period": "7 Day/s",
    "client_agency": None, "status": "Active", "area_of_delivery": "Cebu",
    "date_created": "01/12/2026", "last_updated": "02/12/2026 12:00 AM",
    "description": "Rice and canned goods. Call 0917 123 4567.", "bid_supplements": None,
    "document_requests": 3, "detail_scraped_at": "2026-12-02T05:00:00+00:00",
}


class ParseTest(unittest.TestCase):
    def test_dates_both_sites(self):
        self.assertEqual(parse_datetime("17-Dec-2026 12:00 AM"), datetime(2026, 12, 17, 0, 0))
        self.assertEqual(parse_datetime("21-Dec-2026 09:00 AM"), datetime(2026, 12, 21, 9, 0))
        # old site is day first: 09/12 is 9 December
        self.assertEqual(parse_datetime("09/12/2026 1:00 AM"), datetime(2026, 12, 9, 1, 0))
        self.assertEqual(parse_datetime("02/12/2026"), datetime(2026, 12, 2))
        self.assertIsNone(parse_datetime(""))
        self.assertIsNone(parse_datetime("soon"))

    def test_schema_matches_columns(self):
        for name, _, _ in COLUMNS:
            self.assertRegex(TABLE_SCHEMA, r"(^|, )%s " % name)
        self.assertNotIn("last_updated_at", HASH_COLUMNS)
        self.assertIn("status", HASH_COLUMNS)


class PrepareRowsTest(unittest.TestCase):
    def test_new_site_row(self):
        (row,) = prepare_rows([scraped("207863")])
        self.assertEqual(row["notice_id"], "mphilgeps-207863")
        self.assertEqual(row["approved_budget"], 125822.98)
        self.assertEqual(row["bid_validity_days"], 120)
        self.assertEqual(row["published_at"], datetime(2026, 12, 17, 0, 0))
        self.assertEqual(row["last_updated_at"], datetime(2026, 12, 16, 16, 1))
        self.assertEqual(row["closing_at"], datetime(2026, 12, 21, 9, 0))
        self.assertEqual(row["scraped_at"], datetime(2026, 12, 17, 3, 0, tzinfo=timezone.utc))
        self.assertEqual(row["line_items"][0]["quantity"], 909.0)
        self.assertEqual((row["sector"], row["sector_source"]),
                         ("Vehicles, Fuel & Transport Equipment", "unspsc"))
        self.assertEqual(row["region"], "BARMM")
        self.assertTrue(row["description_clean"])
        self.assertEqual(set(row) | {"version", "loaded_at", "run_id"}, {c for c, _, _ in COLUMNS})

    def test_region_from_address_when_location_blank(self):
        raw = scraped("207109")
        raw["delivery_location"] = ""
        raw["procuring_entity"] = "DEPARTMENT OF TRADE AND INDUSTRY"
        raw["agency_address"] = "Pawing, Palo, Leyte, Region VIII"
        self.assertEqual(prepare_rows([raw])[0]["region"], "Region VIII - Eastern Visayas")
        raw["agency_address"] = "Paseo de Valmayor, Timugan, Los Baños, Laguna, Region IV-A"
        self.assertEqual(prepare_rows([raw])[0]["region"], "Region IV-A - CALABARZON")
        raw["delivery_location"] = "North Cotabato"
        self.assertEqual(prepare_rows([raw])[0]["region"], "Region XII - SOCCSKSARGEN")

    def test_legacy_row(self):
        (row,) = prepare_rows([LEGACY])
        self.assertEqual(row["notice_id"], "philgeps_1.5-13308848")
        self.assertEqual(row["business_category"], "Food Stuff")
        self.assertEqual(row["sector"], "Food & Catering")
        self.assertEqual(row["closing_at"], datetime(2026, 12, 9, 1, 0))
        self.assertEqual(row["downloads"], 3)
        self.assertEqual(row["line_items"], [])
        self.assertNotIn("0917", row["description"])  # phone scrubbed

    def test_hash_ignores_counters_and_site_timestamp(self):
        (a,) = prepare_rows([scraped("207863")])
        b_raw = scraped("207863", when="2026-12-18T03:00:00+00:00")
        b_raw["downloads"] = "12"
        b_raw["last_updated_at"] = "17-Dec-2026 04:01 PM"
        (b,) = prepare_rows([b_raw])
        self.assertEqual(a["row_hash"], b["row_hash"])

    def test_hash_changes_with_content(self):
        (a,) = prepare_rows([scraped("207863")])
        for field, value in [("status", "Closed"), ("closing_at", "28-Dec-2026 09:00 AM"),
                             ("approved_budget", "130,000.00"), ("bid_supplements", "1")]:
            raw = scraped("207863")
            raw[field] = value
            (b,) = prepare_rows([raw])
            self.assertNotEqual(a["row_hash"], b["row_hash"], field)
        raw = scraped("207863")
        raw["line_items"] = copy.deepcopy(raw["line_items"])
        raw["line_items"][0]["quantity"] = "1000"
        self.assertNotEqual(a["row_hash"], prepare_rows([raw])[0]["row_hash"])

    def test_batch_keeps_newest_scrape(self):
        old = scraped("207863", when="2026-12-17T03:00:00+00:00")
        new = scraped("207863", when="2026-12-17T09:00:00+00:00")
        new["status"] = "Closed"
        rows = prepare_rows([new, old])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "Closed")

    def test_hash_is_deterministic(self):
        (a,) = prepare_rows([scraped("207109")])
        self.assertEqual(a["row_hash"], row_hash(dict(a)))


class UnspscTest(unittest.TestCase):
    def test_segments_and_families(self):
        self.assertEqual(categories.sector_for_unspsc("43211503"), "IT & Telecommunications")
        self.assertEqual(categories.sector_for_unspsc("15101506"), "Vehicles, Fuel & Transport Equipment")
        self.assertEqual(categories.sector_for_unspsc("90101603"), "Food & Catering")  # family 9010
        self.assertIsNone(categories.sector_for_unspsc(""))

    def test_budget_weighted_vote(self):
        items = [{"unspsc": "43211503", "abc": 900000.0},   # one laptop line, big budget
                 {"unspsc": "44121701", "abc": 5000.0},     # two cheap office supply lines
                 {"unspsc": "44121702", "abc": 5000.0}]
        self.assertEqual(categories.sector_from_line_items(items), "IT & Telecommunications")
        self.assertEqual(categories.sector_from_line_items(
            [{"unspsc": "44121701"}, {"unspsc": "44121702"}, {"unspsc": "43211503"}]),
            "Office Supplies & Equipment")


if __name__ == "__main__":
    unittest.main()
