import unittest

from philgeps.privacy import public_rows, scrub_text


class TestScrub(unittest.TestCase):
    def test_emails_and_phones_removed(self):
        t = ("Contact: MA. JEAN T. BRIONES, BAC Secretary, CP# No.09058873115, "
             "tel (02) 8123-4567 / +63 917 123 4567, 63-45-8932208, bac.lgu@gmail.com")
        s = scrub_text(t)
        for leak in ("09058873115", "8123-4567", "917 123 4567", "8932208", "@gmail.com"):
            self.assertNotIn(leak, s)
        self.assertIn("[email removed]", s)
        self.assertIn("[phone removed]", s)

    def test_landlines_removed(self):
        t = ("Olongapo City, 2200 (047) 611-4831; City of Batac, 2906 077-600-8000; "
             "Telephone No. 038-427-7350; Tel. No.: (033) 333-1234")
        s = scrub_text(t)
        for leak in ("611-4831", "600-8000", "427-7350", "333-1234"):
            self.assertNotIn(leak, s)
        self.assertIn("Olongapo City, 2200", s)   # postal code kept

    def test_money_dates_and_references_kept(self):
        t = ("ABC of Php2,000,000.00 (Two Million Pesos). Bids due November 23, 2026, 2:00pm "
             "on 11/23/2026. IB No. 2026-CS-001, PR No. 26-94, 150 days, Section 70 of RA No. 12009.")
        self.assertEqual(scrub_text(t), t)

    def test_public_rows_drops_contact_person(self):
        rows = public_rows([{"ref_id": "1", "contact_person": "Juan 0917 123 4567",
                             "description": "email me at a@b.co"}])
        self.assertNotIn("contact_person", rows[0])
        self.assertEqual(rows[0]["description"], "email me at [email removed]")


if __name__ == "__main__":
    unittest.main()
