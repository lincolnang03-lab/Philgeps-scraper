import unittest

from philgeps.clean import clean_description, clean_descriptions, template_phrases

TEMPLATE = ("Bids received in excess of the ABC shall be automatically rejected at bid opening. "
            "Bidding will be conducted through open competitive bidding procedures using a "
            "non-discretionary pass/fail criterion. ")


def notice(i, agency, specific):
    return {"ref_id": str(i), "procuring_entity": agency,
            "description": specific + " " + TEMPLATE + "2. 3. 4."}


class TestClean(unittest.TestCase):
    def setUp(self):
        items = ["hospital beds", "office chairs", "diesel fuel", "laptop computers", "school desks",
                 "rice and canned goods"]
        self.rows = [notice(i, "Agency %d" % i, "The agency will procure %s." % item)
                     for i, item in enumerate(items)]

    def test_template_sentences_and_bare_numbering_removed(self):
        clean_descriptions(self.rows)
        c = self.rows[0]["description_clean"]
        self.assertIn("hospital beds", c)
        self.assertNotIn("automatically rejected", c)
        self.assertNotIn("pass/fail", c)
        self.assertNotIn("2. 3.", c)
        self.assertEqual(self.rows[0]["description"].count("automatically rejected"), 1)  # original kept

    def test_one_agencys_repeated_text_is_kept(self):
        # Same item list in 6 notices, but all from one agency: not template text.
        rows = [notice(i, "City of Example", "Supply of laboratory reagents and test kits lot %d." % i)
                for i in range(6)] + self.rows
        clean_descriptions(rows)
        self.assertIn("laboratory reagents and test kits", rows[0]["description_clean"])

    def test_long_text_cut_on_sentence_boundary(self):
        text = " ".join("Item %d is a steel cabinet with four drawers." % i for i in range(500))
        c = clean_description(text, set(), max_chars=200)
        self.assertLessEqual(len(c), 200)
        self.assertTrue(c.endswith("drawers."))

    def test_falls_back_to_original_when_nothing_left(self):
        self.assertEqual(clean_description("PR# 10-26-1562", set()), "PR# 10-26-1562")
        rows = self.rows + [{"ref_id": "x", "procuring_entity": "Agency X", "description": TEMPLATE}]
        clean_descriptions(rows)
        self.assertEqual(rows[-1]["description_clean"], TEMPLATE.strip())

    def test_template_needs_several_agencies(self):
        self.assertTrue(template_phrases(self.rows))
        self.assertFalse(template_phrases(self.rows[:4]))  # only 4 agencies


if __name__ == "__main__":
    unittest.main()
