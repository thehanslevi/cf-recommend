# ptcheck: NYC pay transparency checker

Scans public job boards for NYC postings that leave out a salary range. For each employer with flagged postings, it writes a complaint draft for you to check and file yourself. **It never submits anything.**

## What the law requires

| Law | Enforced by | Requires | Applies to |
|-----|-------------|----------|------------|
| NYC Admin. Code § 8-107(32) (Local Law 32/59 of 2022, in force since Nov 1, 2022) | NYC Commission on Human Rights | Good-faith **minimum and maximum** salary or hourly wage | Employers with 4+ employees; jobs done at least partly in NYC |
| NY Labor Law § 194-b (in force since Sep 17, 2023) | NYS Department of Labor | Compensation range, plus the job description if one exists | Employers with 4+ employees; jobs done at least partly in NYS or reporting to a NY supervisor |

**Benefits disclosure is not required by either law.** The `mentions_benefits` column is informational only, and a missing benefits section is never flagged or put in a draft. Check each agency's site for current intake channels before filing.

## Usage

```sh
cp companies.example.txt companies.txt   # edit: ats:board_token [Name]
cp filer.example.json filer.json         # edit: your contact details
python3 ptcheck.py --companies companies.txt --filer filer.json --out out
# or, for postings you copied by hand from other sites:
python3 ptcheck.py --postings postings.example.jsonl --filer filer.json --out out
```

Outputs in `out/`:

- `findings.csv`: every posting checked, appended on each run
- `evidence/<company>/<id>.json`: the captured text and raw API response for each flagged or needs-review posting, with a SHA-256 digest
- `drafts/<company>.md`: one complaint draft per employer, listing only postings not drafted before
- `seen.json`: postings already drafted, so later runs don't produce duplicates

## How postings are classified

| `pay_status` | Meaning | Flagged? |
|---|---|---|
| `range` | Min and max found in the text or the ATS pay field | No |
| `none` | No pay figure at all | **Yes** |
| `open_ended` | Only "up to $X", "starting at $X", or "$X+" | **Yes** |
| `single` | One figure; this is compliant if it's a fixed wage | Review |

Location is matched against the posting's location fields, never the description. NYC, the five boroughs, LIC, and "New York" used as a city name count as NYC. Remote postings with no range are marked `needs_review` rather than flagged. They may be covered by these laws, but drafts only include clear NYC cases.

## Before you file

1. Open each link and confirm the posting is live and still has no range. Take your own screenshots.
2. Confirm the employer has 4+ employees. Staffing-agency postings have separate rules.
3. Edit the statement so it's accurate for you, then file through the agency's own form.

The script sends public API requests at a rate of 1 per second and identifies itself in the User-Agent header. Don't use it to scrape sites whose terms forbid it. For postings from those sites, use `--postings`.

## Tests

```sh
python3 -m unittest test_ptcheck
```
