"""
Legal Assist+ : show how an Act PDF's text and headings really look (for fixing the splitter)
---------------------------------------------------------------------------------------------
For each Act whose PDF is in data\\raw_pdfs, writes a small text file to
data\\law_updates\\diagnostics\\<ID>.txt  with:
  * how many pages, and how much text was extracted (a scanned PDF has almost none)
  * the first lines of the extracted text, shown with repr() so hidden characters are visible
  * lines that look like section numbers
  * the lines AROUND where a few known sections start (found by searching for their stored text)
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
            joined += ln + " "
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
    sections, warnings = cv.split_sections(text)
    out += [f"--- what the splitter found: {len(sections)} sections; warnings: {len(warnings)} ---"] + [f"  {w}" for w in warnings[:5]]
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
