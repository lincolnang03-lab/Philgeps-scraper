import unittest
from pathlib import Path

from philgeps.mphilgeps import NotPublished, newest_ids, parse_notice

FIXTURES = Path(__file__).parent / "fixtures"


def page(ref_id):
    return (FIXTURES / ("mphilgeps_%s.html" % ref_id)).read_text(encoding="utf-8")


class ParseNoticeTest(unittest.TestCase):
    def test_single_lot_fields(self):
        r = parse_notice(page("207863"), "207863")
        self.assertEqual(r["source"], "mphilgeps")
        self.assertEqual(r["ref_id"], "207863")
        self.assertEqual(r["status"], "Published")
        self.assertEqual(r["notice_type"], "Request for Quotation")
        self.assertEqual(r["procuring_entity"], "MINISTRY OF PUBLIC WORKS - BARMM COTABATO CITY (DEO)")
        self.assertEqual(r["client_agency"], "MINISTRY OF PUBLIC WORKS - BARMM COTABATO CITY (DEO)")
        self.assertIn("Cotabato City", r["agency_address"])
        self.assertTrue(r["title"].startswith("Procurement of Supply and Delivery of Construction Materials"))
        self.assertEqual(r["approved_budget"], "125,822.98")
        self.assertEqual(r["procurement_mode"], "Small Value Procurement")
        self.assertEqual(r["classification"], "Goods")
        self.assertEqual(r["business_category"], "Fuels")
        self.assertEqual(r["delivery_location"], "Maguindanao del Norte")
        self.assertEqual(r["date_created"], "16-Dec-2026 08:51 AM")
        self.assertEqual(r["published_at"], "17-Dec-2026 12:00 AM")
        self.assertEqual(r["closing_at"], "21-Dec-2026 09:00 AM")
        self.assertEqual(r["last_updated_at"], "16-Dec-2026 04:01 PM")
        self.assertEqual(r["bid_supplements"], "0")
        self.assertEqual(r["line_items"], [{
            "item_no": "1", "unspsc": "15101506", "lot_name": "Gasoline or Petrol",
            "lot_description": "Gasoline or Petrol", "quantity": "909", "unit": "Liter"}])

    def test_no_personal_fields(self):
        r = parse_notice(page("207863"), "207863")
        self.assertNotIn("contact_person", r)
        self.assertNotIn("created_by", r)
        self.assertFalse(any("JUAN DELA CRUZ" in str(v) for v in r.values()))

    def test_multi_lot_items_have_budgets(self):
        r = parse_notice(page("207109"), "207109")
        self.assertEqual(r["lot_type"], "Multi Lot")
        self.assertEqual([(i["unspsc"], i["abc"]) for i in r["line_items"]],
                         [("40101701", "951,750.00"), ("40101701", "316,800.00")])
        self.assertIn("AIRCONDITIONING", r["description"])

    def test_closed_notice(self):
        r = parse_notice(page("190000"), "190000")
        self.assertEqual(r["status"], "Closed")
        self.assertEqual(r["closing_at"], "09-Dec-2026 09:00 AM")

    def test_page_without_notice_is_unpublished(self):
        with self.assertRaises(NotPublished):
            parse_notice("<html><body>Something went wrong</body></html>", "1")

    def test_wrong_notice_on_page_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_notice(page("207863"), "207864")

    def test_newest_ids(self):
        html = ('<a href="https://philgeps.gov.ph/Indexes/viewLiveTenderDetails/207981">x</a>'
                '<a href="/Indexes/viewLiveTenderDetails/207863">y</a>')
        self.assertEqual(newest_ids(html), [207863, 207981])


if __name__ == "__main__":
    unittest.main()
