"""
Legal Assist+ : quick scan for summarised (not word-for-word) statute text -- NO PDFs needed
--------------------------------------------------------------------------------------------
The BSA file turned out to hold LLM-style summaries ("... subject to several provisos allowing
proof of ...") instead of the real wording. This scans every statute JSON for that tell-tale
language and prints one line per Act, so you know which Acts to check first against the
official PDFs.

It is a SUSPICION score, not proof: only a comparison with the official PDF is proof.
Run:   python scan_summarised_text.py
       python scan_summarised_text.py --show 5      (show 5 example sections per Act)
"""
import re
import sys
import json
import argparse
from pathlib import Path

CLEANED_DIR = Path("data") / "statutes" / "cleaned"

TELLTALE = [
    ("subject to proviso/exception", r"\bsubject to (?:an? |several |certain |specified |specific )(?:provisos?|exceptions?|limits?|conditions?)\b"),
    ("subject to the requirement/limits", r"\bsubject to (?:the requirement|limits on)\b"),
    ("specific means / for each category", r"\bby the specific means\b|\bfor each (?:category|class)\b"),
    ("various ... including", r"\b(?:various|several) (?:facts|categories|specified|cases|offences|documents|matters) including\b"),
    ("in specified cases/circumstances", r"\bin specified (?:cases|circumstances)\b|\bspecified exceptions\b"),
    ("exceptions specified in this section", r"\bexceptions? specified in this section\b"),
]
TELLTALE_RE = [(n, re.compile(p, re.I)) for n, p in TELLTALE]


def hits(text):
    return [n for n, rx in TELLTALE_RE if rx.search(text or "")]


def rows_of(data):
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        data = lists[0] if lists else []
    return [r for r in data if isinstance(r, dict)]


def scan_file(path):
    rows = rows_of(json.loads(Path(path).read_text(encoding="utf-8")))
    flagged = []
    for r in rows:
        h = hits(r.get("text", ""))
        if h:
            num = r.get("section_number", r.get("number", "?"))
            flagged.append((str(num), h, (r.get("text") or "")))
    return len(rows), flagged


def level(n_rows, n_flagged):
    share = n_flagged / n_rows if n_rows else 0
    if n_flagged >= 10 or share >= 0.05:
        return "HIGH"
    if n_flagged >= 3 or share >= 0.02:
        return "MEDIUM"
    return "low"


def main():
    ap = argparse.ArgumentParser(description="Scan statute JSON files for summary-style wording.")
    ap.add_argument("--dir", default=str(CLEANED_DIR))
    ap.add_argument("--show", type=int, default=0, help="show this many example sections per Act")
    a = ap.parse_args()

    files = sorted(Path(a.dir).glob("*.json"), key=lambda p: p.name.lower())
    if not files:
        raise SystemExit(f"No JSON files in {a.dir}")
    print(f"\n{'Act file':<66}{'Entries':>8}{'Flagged':>9}  Suspicion")
    print("-" * 94)
    for f in files:
        try:
            n, flagged = scan_file(f)
        except Exception as e:                      # keep going if one file is odd
            print(f"{f.name:<66} could not read: {e}")
            continue
        print(f"{f.name:<66}{n:>8}{len(flagged):>9}  {level(n, len(flagged))}")
        for num, h, text in flagged[:a.show]:
            snippet = re.sub(r"\s+", " ", text)[:160]
            print(f"      Section {num}: [{'; '.join(h)}]  {snippet}...")
    print("-" * 94)
    print("Flagged = sections containing summary-style wording. Only the official PDF can prove a problem.")


if __name__ == "__main__":
    main()
