import json
import tempfile
import unittest
from pathlib import Path

import ptcheck as pt


class LocationTests(unittest.TestCase):
    def test_nyc(self):
        for loc in ["New York, NY", "New York", "NYC", "Brooklyn, NY", "New York, New York, United States",
                    "San Francisco; New York, NY", "Remote - New York", "Long Island City, NY"]:
            self.assertEqual(pt.classify_location([loc]), "nyc", loc)

    def test_not_nyc(self):
        for loc in ["Albany, New York", "San Francisco, CA", "Newark, NJ", ""]:
            self.assertEqual(pt.classify_location([loc]), "other", loc)

    def test_remote(self):
        self.assertEqual(pt.classify_location(["Remote (US)"]), "remote")


class PayTests(unittest.TestCase):
    def test_range(self):
        for t in ["Salary: $120,000 - $150,000", "$120K–$160K per year", "$25 to $30 per hour",
                  "between $90,000 and $110,000"]:
            self.assertEqual(pt.classify_pay(t)[0], "range", t)

    def test_open_ended(self):
        for t in ["Pay up to $200,000", "starting at $80,000", "$150k+ DOE"]:
            self.assertEqual(pt.classify_pay(t)[0], "open_ended", t)

    def test_single_and_none(self):
        self.assertEqual(pt.classify_pay("We pay $22.50/hour")[0], "single")
        self.assertEqual(pt.classify_pay("Competitive salary and great benefits"), ("none", "Competitive salary"))

    def test_structured_wins(self):
        self.assertEqual(pt.classify_pay("", "USD 1-2")[0], "range")

    def test_benefits(self):
        self.assertTrue(pt.mentions_benefits("Medical insurance and 401(k) match"))
        self.assertFalse(pt.mentions_benefits("Great team"))


GREENHOUSE = {"jobs": [
    {"id": 1, "title": "Engineer", "location": {"name": "New York, NY"}, "offices": [],
     "absolute_url": "https://example.com/1", "content": "&lt;p&gt;Competitive salary&lt;/p&gt;"},
    {"id": 2, "title": "Designer", "location": {"name": "New York, NY"}, "offices": [],
     "absolute_url": "https://example.com/2", "content": "&lt;p&gt;Great team&lt;/p&gt;"},
    {"id": 3, "title": "PM", "location": {"name": "New York, NY"}, "offices": [],
     "absolute_url": "https://example.com/3", "content": "&lt;p&gt;$150,000 - $180,000&lt;/p&gt;"},
    {"id": 4, "title": "Sales", "location": {"name": "Austin, TX"}, "offices": [],
     "absolute_url": "https://example.com/4", "content": "no pay"},
]}
LEVER = [
    {"id": "a", "text": "Analyst", "categories": {"location": "Brooklyn, NY"}, "hostedUrl": "https://l/a",
     "descriptionPlain": "Health insurance", "lists": [], "salaryRange": {"min": 90000, "max": 110000,
                                                                          "currency": "USD", "interval": "per-year-salary"}},
    {"id": "b", "text": "Ops", "categories": {"location": "New York"}, "hostedUrl": "https://l/b",
     "descriptionPlain": "Up to $70,000", "lists": []},
]
ASHBY = {"jobs": [
    {"id": "x", "title": "SRE", "location": "New York", "jobUrl": "https://a/x", "isListed": True,
     "descriptionPlain": "PTO", "compensation": {"compensationTierSummary": "$170K – $210K • Offers Equity"}},
    {"id": "y", "title": "Recruiter", "location": "NYC", "jobUrl": "https://a/y", "isListed": True,
     "descriptionPlain": "Fun", "compensation": {}},
]}


def fake_fetch(url):
    if "greenhouse" in url and "/jobs/2?" in url:
        return {"pay_input_ranges": [{"min_cents": 10000000, "max_cents": 12000000,
                                      "currency_type": "USD", "title": "NYC"}]}
    if "greenhouse" in url and "/jobs/" in url and "?pay_transparency" in url:
        return {"pay_input_ranges": []}
    if "greenhouse" in url:
        return GREENHOUSE
    if "lever" in url:
        return LEVER
    if "ashby" in url:
        return ASHBY
    raise AssertionError(url)


class EndToEnd(unittest.TestCase):
    def test_scan_and_draft(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            groups = [
                (("gh", "GH Co"), pt.fetch_greenhouse("gh", fake_fetch)),
                (("lv", "Lever Co"), pt.fetch_lever("lv", fake_fetch)),
                (("ab", "Ashby Co"), pt.fetch_ashby("ab", fake_fetch)),
            ]
            rows = pt.run(groups, out, {"name": "Test Filer"}, out / "seen.json", fake_fetch)
            flagged = {(r["company"], r["id"]) for r in rows if r["flagged"]}
            # gh/2 is rescued by the pay_transparency field; gh/4 is not in NYC.
            self.assertEqual(flagged, {("gh", "1"), ("lv", "b"), ("ab", "y")})
            draft = (out / "drafts" / "gh.md").read_text()
            self.assertIn("Test Filer", draft)
            self.assertIn("https://example.com/1", draft)
            self.assertNotIn("https://example.com/2", draft)
            self.assertTrue((out / "evidence" / "gh" / "1.json").exists())

            # Second run: already-drafted postings are not drafted again.
            for f in (out / "drafts").iterdir():
                f.unlink()
            groups = [(("gh", "GH Co"), pt.fetch_greenhouse("gh", fake_fetch))]
            pt.run(groups, out, None, out / "seen.json", fake_fetch)
            self.assertFalse((out / "drafts" / "gh.md").exists())

    def test_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "p.jsonl"
            p.write_text(json.dumps({"company": "Acme", "title": "Dev", "location": "Manhattan, NY",
                                     "url": "https://x", "description": "<b>DOE</b>"}) + "\n")
            (post,) = list(pt.load_jsonl(p))
            row = pt.evaluate(post, "t", fake_fetch)
            self.assertTrue(row["flagged"])


if __name__ == "__main__":
    unittest.main()
