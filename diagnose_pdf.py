"""
Legal Assist+ : show how an Act PDF's text and headings really look (for fixing the splitter)
---------------------------------------------------------------------------------------------
For each Act whose PDF is in data\\raw_pdfs, writes a small text file to
data\\law_updates\\diagnostics\\<ID>.txt  with:
  * how many pages, and how much text was extracted (a scanned PDF has almost none)
  * the first lines of the extracted text, shown with repr() so hidden characters are visible
  * lines that look like section numbers
  * the lines AROUND where a few known sections start (found by searching for their stored text)
  * what the splitter did (footnote blocks removed, headings used, numbers it could not find)
  * the lines around up to 8 stored sections the splitter did NOT find, with "<<PAGE BREAK>>" marks,
    which shows exactly how those headings are printed in the PDF
You can attach those small files to the chat. Nothing is changed.

Run:   python diagnose_pdf.py
       python diagnose_pdf.py --only HMA_1955 IT_2000 IPC_1860
"""
import re
import argparse
from pathlib import Path

import compare_law_versions as cv
import check_all_acts as ca


def _words(text, n):
    text = cv.LEADING_NUM_RE.sub("", (text or "").strip(), count=1)
    return re.findall(r"[A-Za-z0-9]+", text)[:n]


PAGE_MARK = "<<PAGE BREAK>>"


def find_context(lines, words, before=6, after=3):
    """Lines around the first line containing the given words in order (spaces/newlines flexible)."""
    for n in (8, 6, 4, 3):
        w = words[:n]
        if len(w) < 3:
            break
        rx = re.compile(r"[\W_]+".join(map(re.escape, w)), re.I)
        joined, starts = "", []
        for i, ln in enumerate(lines):
            starts.append(len(joined))
            joined += ("" if ln == PAGE_MARK else ln) + " "
        m = rx.search(joined)
        if m:
            idx = max(i for i, s in enumerate(starts) if s <= m.start())
            lo, hi = max(0, idx - before), min(len(lines), idx + after + 1)
            return [f"{k:>6}: {lines[k]!r}" for k in range(lo, hi)]
    return ["   (could not find this section's stored text in the PDF text)"]


def diagnose(act_id, pdf_path, json_path, out_dir):
    import pdfplumber
    with pdfplumber.open(str(pdf_path)) as pdf:
        n_pages = len(pdf.pages)
    text = cv.extract_text(pdf_path)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    out = [f"Diagnostics for {act_id}", f"PDF: {pdf_path}",
           f"Pages: {n_pages}   Non-empty lines: {len(lines)}   Characters: {len(text)}   "
           f"Characters per page: {len(text) // max(1, n_pages)}", ""]
    out += ["--- first 30 lines ---"] + [f"{i:>6}: {ln!r}" for i, ln in enumerate(lines[:30])] + [""]
    numbered = [(i, ln) for i, ln in enumerate(lines) if re.match(r"^\s*\d{1,3}[A-Z]{0,2}\s*\.", ln)]
    out += [f"--- lines that start with a number and a full stop: {len(numbered)} (first 25 shown) ---"]
    out += [f"{i:>6}: {ln[:110]!r}" for i, ln in numbered[:25]] + [""]
    stored = cv.load_stored(json_path)
    wanted = [n for n in ("2", "5", "10") if n in stored] or list(stored)[:3]
    for n in wanted:
        w = _words(stored[n]["text"], 8)
        out += [f"--- where stored section {n} starts in the PDF text (first words: {' '.join(w)}) ---"]
        out += find_context(lines, w) + [""]
    sections, warnings, stats = cv.split_with_stats(text)
    out += [f"--- what the splitter found: {len(sections)} sections; warnings: {len(warnings)} ---"]
    out += [f"  {w}" for w in warnings[:10]]
    out += [f"  pages: {stats['pages']}; footnote blocks removed: {stats['footnote_blocks']} "
            f"({stats['footnote_lines']} lines); margin-number blocks removed: {stats['marginal_blocks']}",
            f"  numbered lines seen: {stats['numbered_lines']}; clear headings used: {stats['strong']}; "
            f"bare numbered lines used: {stats['weak']}"]
    if sections:
        out += ["  first sections: " + "; ".join(f"{s['number']} {s['title'][:30]}" for s in sections[:6]),
                "  last sections:  " + "; ".join(f"{s['number']} {s['title'][:30]}" for s in sections[-4:])]
        have = {s["number"] for s in sections}
        top = max(int(re.match(r"\d+", s["number"]).group()) for s in sections)
        gaps = [str(n) for n in range(1, top + 1) if str(n) not in have]
        out += [f"  plain numbers missing between 1 and {top}: {len(gaps)}" + (f"  ({', '.join(gaps[:30])}{' ...' if len(gaps) > 30 else ''})" if gaps else "")]
        total = sum(len(s["text"]) for s in sections) or 1
        big = sorted(sections, key=lambda s: -len(s["text"]))[:3]
        out += ["  largest sections: " + "; ".join(f"{s['number']} ({len(s['text']) / total:.0%})" for s in big)]
    have = {s["number"] for s in sections}
    missing = [n for n in cv._order(stored) if n not in have]
    out += ["", f"--- stored sections the splitter did NOT find: {len(missing)} of {len(stored)}"
                + (f"  ({', '.join(missing[:40])}{' ...' if len(missing) > 40 else ''})" if missing else "") + " ---"]
    marked = []
    for pg in text.split("\f"):
        marked += [ln for ln in pg.splitlines() if ln.strip()] + [PAGE_MARK]
    probe = [n for n in missing if len(_words(stored[n]["text"], 8)) >= 5]
    pick = probe[:4] + [probe[i] for i in range(4, len(probe), max(1, (len(probe) - 4) // 4))][:4] if len(probe) > 4 else probe
    for n in dict.fromkeys(pick):
        w = _words(stored[n]["text"], 8)
        out += ["", f"--- where MISSING stored section {n} starts (first words: {' '.join(w)}) ---"]
        out += find_context(marked, w, before=8, after=3)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{act_id}.txt"
    path.write_text("\n".join(out), encoding="utf-8")
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write text diagnostics for the Act PDFs.")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--pdf-dir", default=str(ca.PDF_DIR))
    ap.add_argument("--json-dir", default=str(ca.CLEANED_DIR))
    ap.add_argument("--out-dir", default=str(Path(cv.UPDATES_DIR) / "diagnostics"))
    a = ap.parse_args(argv)
    done = []
    for act_id, fname, name in ca.ACTS:
        if a.only and act_id not in a.only:
            continue
        pdf, jp = ca.find_pdf(act_id, a.pdf_dir), Path(a.json_dir) / fname
        if pdf is None or not jp.is_file():
            print(f"{act_id}: skipped ({'PDF missing' if pdf is None else 'JSON missing'})")
            continue
        p = diagnose(act_id, pdf, jp, Path(a.out_dir))
        print(f"{act_id}: wrote {p}")
        done.append(p)
    if done:
        print("\nAttach these small files to the chat.")


if __name__ == "__main__":
    main()
