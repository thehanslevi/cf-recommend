#!/usr/bin/env python3
"""Find NYC job postings that omit a salary range and draft complaints for review.

Postings come from public ATS job-board APIs (Greenhouse, Lever, Ashby) or from a
local JSONL file. Nothing is ever submitted: the output is a findings CSV, a
captured-evidence folder, and one complaint draft per employer that a person
reviews, verifies, and files by hand.

Stdlib only. Python 3.9+.
"""

import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "ptcheck/0.1 (pay-transparency research; manual review before filing)"
REQUEST_DELAY_S = 1.0

# ---------------------------------------------------------------- detection

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_MONEY = rf"\$\s?(?:{_NUM})\s?(?:[kKmM]\b)?"
_SEP = r"\s*(?:-|–|—|to|and)\s*"
RANGE_RE = re.compile(rf"{_MONEY}{_SEP}\$?\s?(?:{_NUM})\s?(?:[kKmM]\b)?", re.I)
OPEN_ENDED_RE = re.compile(
    rf"(?:up\s+to|starting\s+(?:at|from)|from|minimum\s+of|at\s+least)\s+{_MONEY}|{_MONEY}\s*\+", re.I
)
MONEY_RE = re.compile(_MONEY)
VAGUE_RE = re.compile(r"competitive\s+(?:salary|pay|compensation)|\bDOE\b|depending\s+on\s+experience", re.I)
BENEFITS_RE = re.compile(
    r"\b(?:health|medical|dental|vision)\s+(?:insurance|coverage|benefits|plan)|401\s?\(?k\)?|\bPTO\b|"
    r"paid\s+time\s+off|parental\s+leave|equity|stock\s+options",
    re.I,
)

NYC_TOKENS = {
    "nyc", "new york city", "manhattan", "brooklyn", "queens", "bronx", "the bronx",
    "staten island", "long island city",
}
WORK_MODES = {"remote", "hybrid", "onsite", "on-site", "in office", "in-office"}
REMOTE_RE = re.compile(r"\bremote\b|\banywhere\b|\bhybrid\b", re.I)


def classify_location(locations):
    """Return 'nyc', 'remote' (possibly covered, needs review), or 'other'."""
    remote = False
    for loc in locations:
        if not loc:
            continue
        for segment in re.split(r"[;|/]|\s+or\s+", loc.lower()):
            tokens = [t.strip(" .()") for t in re.split(r",|\s+-\s+", segment)]
            tokens = [t for t in tokens if t and t not in WORK_MODES]
            if any(t in NYC_TOKENS for t in tokens):
                return "nyc"
            # "New York" is the city when it isn't the trailing state name ("Albany, New York").
            for i, t in enumerate(tokens):
                if t in ("new york", "new york, ny") and (i < len(tokens) - 1 or len(tokens) == 1):
                    return "nyc"
            if REMOTE_RE.search(segment):
                remote = True
    return "remote" if remote else "other"


def classify_pay(text, structured_range=None):
    """Return (status, evidence). Status is one of:
    range        min and max disclosed (compliant on its face)
    open_ended   only a floor or ceiling ("up to $X") -- likely non-compliant
    single       one figure -- compliant only if it is a fixed wage; review
    none         no pay figure at all -- likely non-compliant
    """
    if structured_range:
        return "range", structured_range
    m = RANGE_RE.search(text)
    if m:
        return "range", m.group(0)
    m = OPEN_ENDED_RE.search(text)
    if m:
        return "open_ended", m.group(0)
    m = MONEY_RE.search(text)
    if m:
        return "single", m.group(0)
    m = VAGUE_RE.search(text)
    return "none", (m.group(0) if m else "")


def mentions_benefits(text):
    return bool(BENEFITS_RE.search(text))


def html_to_text(s):
    s = html.unescape(s or "")
    s = re.sub(r"<(?:br|/p|/li|/div|/h\d)[^>]*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t\r\f\v]+", " ", html.unescape(s)).strip()


# ---------------------------------------------------------------- sources

def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read()
    time.sleep(REQUEST_DELAY_S)
    return json.loads(body)


def _posting(company, source, pid, title, locations, url, text, structured_range, raw):
    return {
        "company": company, "source": source, "id": str(pid), "title": title or "",
        "locations": [l for l in locations if l], "url": url or "", "text": text or "",
        "structured_range": structured_range, "raw": raw,
    }


def fetch_greenhouse(board, fetch=http_json):
    base = f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(board)}"
    data = fetch(f"{base}/jobs?content=true")
    for j in data.get("jobs", []):
        locs = [(j.get("location") or {}).get("name", "")]
        locs += [o.get("location") or o.get("name", "") for o in j.get("offices", [])]
        yield _posting(board, "greenhouse", j.get("id"), j.get("title"), locs,
                       j.get("absolute_url"), html_to_text(j.get("content", "")), None, j)


def greenhouse_pay_range(board, job_id, fetch=http_json):
    """Pay ranges entered in Greenhouse's pay-transparency field aren't in the list endpoint."""
    url = (f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(board)}"
           f"/jobs/{job_id}?pay_transparency=true")
    ranges = fetch(url).get("pay_input_ranges") or []
    if not ranges:
        return None
    r = ranges[0]
    lo, hi = r.get("min_cents"), r.get("max_cents")
    if lo is None or hi is None:
        return None
    return f"{r.get('currency_type', 'USD')} {lo / 100:,.0f}-{hi / 100:,.0f} ({r.get('title', '')})".strip()


def fetch_lever(site, fetch=http_json):
    data = fetch(f"https://api.lever.co/v0/postings/{urllib.parse.quote(site)}?mode=json")
    for j in data:
        cats = j.get("categories") or {}
        locs = [cats.get("location", "")] + list(cats.get("allLocations") or [])
        parts = [j.get("descriptionPlain", ""), j.get("additionalPlain", "")]
        for lst in j.get("lists") or []:
            parts += [lst.get("text", ""), html_to_text(lst.get("content", ""))]
        sr = j.get("salaryRange") or {}
        structured = None
        if sr.get("min") is not None and sr.get("max") is not None:
            structured = f"{sr.get('currency', 'USD')} {sr['min']:,}-{sr['max']:,} {sr.get('interval', '')}".strip()
        if j.get("salaryDescriptionPlain"):
            parts.append(j["salaryDescriptionPlain"])
        yield _posting(site, "lever", j.get("id"), j.get("text"), locs, j.get("hostedUrl"),
                       "\n".join(p for p in parts if p), structured, j)


def fetch_ashby(board, fetch=http_json):
    data = fetch(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(board)}"
                 f"?includeCompensation=true")
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location", "")]
        locs += [s.get("location", "") for s in j.get("secondaryLocations") or []]
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        if addr.get("addressLocality"):
            locs.append(f"{addr['addressLocality']}, {addr.get('addressRegion', '')}")
        comp = j.get("compensation") or {}
        summary = comp.get("compensationTierSummary") or comp.get("scrapeableCompensationSalarySummary")
        structured = summary if summary and RANGE_RE.search(summary) else None
        text = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml", ""))
        yield _posting(board, "ashby", j.get("id"), j.get("title"), locs, j.get("jobUrl"),
                       text, structured, j)


def load_jsonl(path):
    """Manually captured postings, one JSON object per line:
    {"company", "title", "location", "url", "description"} (+ optional "id")."""
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            j = json.loads(line)
            loc = j.get("location", "")
            yield _posting(j["company"], "manual", j.get("id") or hashlib.sha1(j.get("url", str(n)).encode()).hexdigest()[:12],
                           j.get("title"), loc if isinstance(loc, list) else [loc], j.get("url"),
                           html_to_text(j.get("description", "")), None, j)


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}


def read_companies(path):
    """Lines of `ats:board_token [Display Name]`, e.g. `greenhouse:acme Acme Corp`."""
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        spec, _, name = line.partition(" ")
        ats, _, token = spec.partition(":")
        if ats not in FETCHERS or not token:
            sys.exit(f"bad companies line: {line!r} (expected ats:token, ats in {sorted(FETCHERS)})")
        out.append((ats, token, name.strip() or token))
    return out


# ---------------------------------------------------------------- evaluation

def evaluate(p, now, fetch=http_json):
    loc_class = classify_location(p["locations"])
    structured = p["structured_range"]
    status, evidence = classify_pay(p["text"], structured)
    if loc_class == "nyc" and status != "range" and p["source"] == "greenhouse":
        try:
            structured = greenhouse_pay_range(p["company"], p["id"], fetch)
        except (urllib.error.URLError, ValueError, KeyError) as e:
            print(f"  warn: pay_transparency lookup failed for {p['url']}: {e}", file=sys.stderr)
        if structured:
            status, evidence = "range", structured
    flagged = loc_class == "nyc" and status in ("none", "open_ended")
    return {
        "captured_at": now, "company": p["company"], "source": p["source"], "id": p["id"],
        "title": p["title"], "locations": " | ".join(p["locations"]), "url": p["url"],
        "location_class": loc_class, "pay_status": status, "pay_evidence": evidence,
        "mentions_benefits": mentions_benefits(p["text"]),
        "text_sha256": hashlib.sha256(p["text"].encode("utf-8")).hexdigest(),
        "flagged": flagged,
        "needs_review": (loc_class == "nyc" and status == "single")
        or (loc_class == "remote" and status in ("none", "open_ended")),
    }


# ---------------------------------------------------------------- drafts

PAY_STATUS_TEXT = {
    "none": "no salary or wage figure appears in the posting",
    "open_ended": "only an open-ended figure appears (\"{ev}\"), not a minimum and maximum",
}


def render_draft(company, display, rows, filer):
    f = filer or {}
    lines = [
        f"# DRAFT pay transparency complaint: {display}",
        "",
        "> Review-only draft generated by ptcheck. Before filing, open every link below, confirm the",
        "> posting is still live and still lacks a range, confirm the employer has 4+ employees, and",
        "> attach your own screenshots. Only file statements you personally believe to be true.",
        "",
        "## Where to file (verify current intake channels before filing)",
        "",
        "- **NYC Commission on Human Rights** enforces NYC Admin. Code § 8-107(32) (Local Law 32 of 2022,",
        "  as amended by Local Law 59 of 2022) for jobs performed at least in part in NYC.",
        "- **NYS Department of Labor** enforces NY Labor Law § 194-b for jobs performed at least in part",
        "  in New York State.",
        "",
        "## Complainant",
        "",
        f"- Name: {f.get('name', '[YOUR NAME]')}",
        f"- Email: {f.get('email', '[YOUR EMAIL]')}",
        f"- Phone: {f.get('phone', '[YOUR PHONE]')}",
        f"- Relationship to employer: {f.get('relationship', '[e.g. job seeker / none]')}",
        "",
        "## Employer",
        "",
        f"- Name: {display}",
        "- Address: [LOOK UP]",
        "",
        "## Statement",
        "",
        f"On the dates below I viewed job advertisements published by {display} for positions located in",
        "New York City. Each advertisement failed to state a good-faith minimum and maximum salary or",
        "hourly wage, as required by NYC Admin. Code § 8-107(32) and NY Labor Law § 194-b.",
        "",
        "| # | Position | Location | Captured (UTC) | Issue | Link |",
        "|---|----------|----------|----------------|-------|------|",
    ]
    for i, r in enumerate(rows, 1):
        issue = PAY_STATUS_TEXT[r["pay_status"]].format(ev=r["pay_evidence"])
        lines.append(f"| {i} | {r['title']} | {r['locations']} | {r['captured_at']} | {issue} | {r['url']} |")
    lines += [
        "",
        "Captured text of each posting is saved under `evidence/` with the SHA-256 digests below.",
        "",
    ]
    lines += [f"- `{r['id']}`: `{r['text_sha256']}`" for r in rows]
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------- main

FIELDS = ["captured_at", "company", "source", "id", "title", "locations", "url", "location_class",
          "pay_status", "pay_evidence", "mentions_benefits", "text_sha256", "flagged", "needs_review"]


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)[:80]


def run(postings_by_company, out, filer, seen_path, fetch=http_json):
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()
    (out / "evidence").mkdir(parents=True, exist_ok=True)
    (out / "drafts").mkdir(parents=True, exist_ok=True)
    all_rows, drafted = [], 0

    for (company, display), postings in postings_by_company:
        rows = []
        try:
            for p in postings:
                row = evaluate(p, now, fetch)
                all_rows.append(row)
                if row["flagged"] or row["needs_review"]:
                    ev = out / "evidence" / safe_name(company) / f"{safe_name(row['id'])}.json"
                    ev.parent.mkdir(parents=True, exist_ok=True)
                    ev.write_text(json.dumps({"row": row, "text": p["text"], "raw": p["raw"]}, indent=2))
                key = f"{p['source']}:{company}:{p['id']}"
                if row["flagged"] and key not in seen:
                    rows.append(row)
                    seen.add(key)
        except (urllib.error.URLError, ValueError) as e:
            print(f"  error: {company}: {e}", file=sys.stderr)
            continue
        if rows:
            path = out / "drafts" / f"{safe_name(company)}.md"
            path.write_text(render_draft(company, display, rows, filer), encoding="utf-8")
            drafted += 1
        print(f"{display}: {len(rows)} new flagged posting(s)")

    report = out / "findings.csv"
    new_file = not report.exists()
    with report.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            w.writeheader()
        w.writerows(all_rows)
    seen_path.write_text(json.dumps(sorted(seen), indent=0))
    flagged = sum(r["flagged"] for r in all_rows)
    review = sum(r["needs_review"] for r in all_rows)
    print(f"\n{len(all_rows)} postings checked, {flagged} flagged, {review} need manual review, "
          f"{drafted} draft(s) in {out / 'drafts'}")
    return all_rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--companies", help="file of `ats:token [Name]` lines")
    ap.add_argument("--postings", help="JSONL file of manually captured postings")
    ap.add_argument("--filer", help="JSON file with name/email/phone/relationship for drafts")
    ap.add_argument("--out", default="out", help="output directory (default: out)")
    args = ap.parse_args(argv)
    if not args.companies and not args.postings:
        ap.error("pass --companies and/or --postings")

    out = Path(args.out)
    filer = json.loads(Path(args.filer).read_text()) if args.filer else None
    groups = []
    if args.companies:
        for ats, token, name in read_companies(args.companies):
            print(f"fetching {ats}:{token} ...", file=sys.stderr)
            groups.append(((token, name), FETCHERS[ats](token)))
    if args.postings:
        by_co = {}
        for p in load_jsonl(args.postings):
            by_co.setdefault(p["company"], []).append(p)
        groups += [((c, c), ps) for c, ps in by_co.items()]
    run(groups, out, filer, out / "seen.json")


if __name__ == "__main__":
    main()
