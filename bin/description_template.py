#!/usr/bin/env python3
"""description_template.py — find templated descriptions in a yt_channel_meta capture.

Method (Justin + Ziggy, Dec 14, 2026):
- Mask special characters (emoji, symbols, punctuation noise) to whitespace,
  so decoration cannot break comparison.
- Collapse whitespace runs. Preserve CASE — shouting is evidence
  (ALL-CAPS headings/titles are a marker; do not lowercase).
- Count exact heading lines across descriptions; report templates and
  the dates they land on.

Usage: python description_template.py <videos.jsonl> [--min-count 3]
"""
import argparse, json, re, sys
from collections import Counter, defaultdict

# Anything that is not a letter, digit, or basic sentence punctuation
# becomes whitespace: emoji, symbols, decorative marks.
MASK = re.compile(r"[^\w\s.,:;!?'\-/()&]", re.UNICODE)
WS = re.compile(r"\s+")

def normalize(line: str) -> str:
    masked = MASK.sub(" ", line)          # special chars -> whitespace
    return WS.sub(" ", masked).strip()    # collapse; case preserved

def caps_ratio(text: str) -> float:
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    return sum(c.isupper() for c in letters) / len(letters)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl")
    ap.add_argument("--min-count", type=int, default=3)
    args = ap.parse_args()

    headings = Counter()
    heading_dates = defaultdict(Counter)
    n = 0
    caps = []
    with open(args.jsonl, encoding="utf-8") as fh:
        for row in fh:
            rec = json.loads(row)
            desc = rec.get("description") or ""
            if not desc:
                continue
            n += 1
            caps.append(caps_ratio(desc))
            date = (rec.get("upload_date") or rec.get("published_at") or "")[:10]
            seen = set()
            for line in desc.splitlines():
                h = normalize(line)
                # Headings: short-ish, mostly caps, no sentence ending
                if 3 <= len(h) <= 80 and caps_ratio(h) > 0.7 and h not in seen:
                    seen.add(h)
                    headings[h] += 1
                    heading_dates[h][date] += 1

    print(f"descriptions analyzed: {n}")
    print(f"median caps ratio: {sorted(caps)[len(caps)//2]:.3f}" if caps else "")
    print(f"\ntemplate headings (count >= {args.min_count}):")
    for h, c in headings.most_common():
        if c < args.min_count:
            break
        dates = ", ".join(f"{d}:{k}" for d, k in sorted(heading_dates[h].items()))
        print(f"  {c:>4}  {h!r}   [{dates}]")
    return 0

if __name__ == "__main__":
    sys.exit(main())
