"""
Legal Assist+ : check every Act's stored JSON against its official PDF in one go
--------------------------------------------------------------------------------
Put each official Act PDF in  data\\raw_pdfs\\  and name it so the file name STARTS WITH the id below,
for example  IPC_1860.pdf  or  IPC_1860_indiacode.pdf. Acts whose PDF is not there are listed as
"PDF missing". Nothing is ever changed: this only reads, compares and writes reports.

Run:   python check_all_acts.py
       python check_all_acts.py --only IPC_1860 CrPC_1973
       python check_all_acts.py --with-regression      (also re-checks BNS, BNSS and BSA from the baseline PDFs)
Reports: data\\law_updates\\reports\\<ID>_<time>.md  and  ALL_ACTS_<time>.md
"""
import re
import sys
import time
import argparse
from pathlib import Path

import compare_law_versions as cv

PDF_DIR = Path("data") / "raw_pdfs"
CLEANED_DIR = Path("data") / "statutes" / "cleaned"

# id, JSON file in data\statutes\cleaned, plain name
ACTS = [
    ("IPC_1860", "Indian_Penal_Code_1860_structured.json", "Indian Penal Code, 1860"),
    ("CrPC_1973", "Code_of_Criminal_Procedure_1973_structured.json", "Code of Criminal Procedure, 1973"),
    ("IEA_1872", "Legal_Assist_Indian_Evidence_Act_1872_CLEAN.json", "Indian Evidence Act, 1872"),
    ("IT_2000", "information_technology_act_2000.json", "Information Technology Act, 2000"),
    ("CPA_2019", "consumer_protection_act_2019.json", "Consumer Protection Act, 2019"),
    ("ICA_1872", "indian_contract_act_1872.json", "Indian Contract Act, 1872"),
    ("NIA_1881", "Negotiable_Instruments_Act_1881_structured.json", "Negotiable Instruments Act, 1881"),
    ("MVA_1988", "Motor_Vehicles_Act_1988_structured.json", "Motor Vehicles Act, 1988"),
    ("DV_2005", "Protection_of_Women_from_Domestic_Violence_Act_2005_structured.json", "Domestic Violence Act, 2005"),
    ("POCSO_2012", "Protection_of_Children_from_Sexual_Offences_Act_2012_structured.json", "POCSO Act, 2012"),
    ("HMA_1955", "hindu_marriage_act_1955.json", "Hindu Marriage Act, 1955"),
    ("RTI_2005", "Legal_Assist_Right_to_Information_Act_2005_CLEAN.json", "Right to Information Act, 2005"),
    ("PSS_2007", "payment_and_settlement_systems_act_2007.json", "Payment and Settlement Systems Act, 2007"),
    ("MRC_1999", "Maharashtra_Rent_Control_Act_1999_structured.json", "Maharashtra Rent Control Act, 1999"),
    ("MLRC_1966", "Legal_Assist_Maharashtra_Land_Revenue_Code_1966_structured.json", "Maharashtra Land Revenue Code, 1966"),
]
# Not included on purpose: BNS, BNSS, BSA (already checked) and the Constitution (Articles/Parts/Schedules
# need special handling; we will do it separately).

# Acts that already worked, kept as a safety net: `--with-regression` re-runs them from the baseline PDFs that
# check_law_updates.py saved in data\\law_updates\\baseline, to prove a splitter change did not break them.
BASELINE_DIR = Path("data") / "law_updates" / "baseline"
REGRESSION_ACTS = [
    ("BNS_2023", "BNS_2023_structured.json", "Bharatiya Nyaya Sanhita, 2023"),
    ("BNSS_2023", "BNSS_2023_structured.json", "Bharatiya Nagarik Suraksha Sanhita, 2023"),
    ("BSA_2023", "BSA_2023.json", "Bharatiya Sakshya Adhiniyam, 2023"),
]


# PDFs that cannot be compared with the stored text by this tool, whatever the splitter does. The PDF on file is a
# different KIND of document from the stored JSON, so a comparison would only produce noise. Never rebuild from them.
NOT_COMPARABLE = {
    "IPC_1860": "the PDF on file is an OLDER print of the Code (it has no 2013 sections such as 326A, 354A-D, 370A, "
                "376E and the old wording of 370, 375 and 376), so the stored JSON is NEWER than the PDF - rebuilding "
                "from it would make the data worse",
    "CrPC_1973": "the PDF is the ORIGINAL 1974 text with the amending Acts printed after it; the stored JSON is the "
                 "amended code, so sections differ by design",
    "MRC_1999": "the PDF prints each marginal note on the same lines as the section text, so the text cannot be "
                "separated reliably",
}


# a stored row that is only a repeal note ("Rep. by s. 65, ibid.", "Omitted ...", "[Repealed]")
REPEALED_RE = re.compile(r"\b(Rep\.|Repealed|Omitted|Rep\s+by)", re.I)


def repealed_placeholders(result, stored):
    """Stored sections that the PDF does not number as sections because they are only repeal notes."""
    return [n for n in result["missing"] if len(stored[n]["text"]) < 300 and REPEALED_RE.search(stored[n]["text"])]


def find_pdf(act_id, pdf_dir=PDF_DIR):
    pdf_dir = Path(pdf_dir)
    if not pdf_dir.is_dir():
        return None
    for p in sorted(pdf_dir.rglob("*.pdf")):
        if p.name.lower().startswith(act_id.lower()):
            return p
    return None


def verdict(result, n_pdf, n_json, warnings):
    n_warnings = len(warnings)
    if any(w.startswith("split looks wrong") for w in warnings):
        return "SPLIT FAILED"
    common = len(result["unchanged"]) + len(result["minor"]) + len(result["changed"]) + len(result["abridged"])
    if n_pdf == 0:
        return "SPLIT FAILED"
    if abs(n_pdf - n_json) > max(3, 0.05 * max(n_pdf, n_json)) or n_warnings > 5:
        return "CHECK SPLIT"
    bad = len(result["abridged"]) + len(result["changed"])
    share = bad / common if common else 1.0
    if share >= 0.10:
        return "NEEDS REBUILD"
    if share >= 0.02:
        return "REVIEW"
    return "OK"


def check_one(act_id, json_path, pdf_path, reports_dir):
    sections, warnings = cv.split_sections(cv.extract_text(pdf_path))
    stored = cv.load_stored(json_path)
    result = cv.compare(sections, stored)
    placeholders = repealed_placeholders(result, stored)
    report = cv.build_report(act_id, str(pdf_path), f"{json_path} (stored JSON)", result, sections, stored, warnings)
    reports_dir.mkdir(parents=True, exist_ok=True)
    out = reports_dir / f"{act_id}_{time.strftime('%Y%m%d_%H%M%S')}.md"
    out.write_text(report, encoding="utf-8")
    return {"pdf": len(sections), "json": len(stored), "warn": len(warnings), "result": result,
            "placeholders": placeholders,
            "verdict": verdict(result, len(sections), len(stored) - len(placeholders), warnings), "report": out}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compare every Act's JSON with its PDF in data\\raw_pdfs.")
    ap.add_argument("--only", nargs="*", help="only these ids")
    ap.add_argument("--pdf-dir", default=str(PDF_DIR))
    ap.add_argument("--json-dir", default=str(CLEANED_DIR))
    ap.add_argument("--reports-dir", default=str(Path(cv.UPDATES_DIR) / "reports"))
    ap.add_argument("--with-regression", action="store_true",
                    help="also re-check BNS, BNSS and BSA using the baseline PDFs")
    ap.add_argument("--baseline-dir", default=str(BASELINE_DIR))
    a = ap.parse_args(argv)

    rows, lines = [], []
    header = f"{'Id':<11}{'Act':<38}{'PDF/JSON':>10}{'Same':>6}{'Minor':>6}{'Short':>6}{'Chg':>5}  Verdict"
    lines += [header, "-" * len(header)]
    todo = [(i, f, n, a.pdf_dir) for i, f, n in ACTS]
    if a.with_regression or (a.only and any(o in {r[0] for r in REGRESSION_ACTS} for o in a.only)):
        todo += [(i, f, n, a.baseline_dir) for i, f, n in REGRESSION_ACTS]
    for act_id, fname, name, pdf_dir in todo:
        if a.only and act_id not in a.only:
            continue
        pdf = find_pdf(act_id, pdf_dir)
        jp = Path(a.json_dir) / fname
        if not jp.is_file():
            lines.append(f"{act_id:<11}{name[:36]:<38}{'':>10}{'':>23}  JSON NOT FOUND ({fname})")
            continue
        if pdf is None:
            lines.append(f"{act_id:<11}{name[:36]:<38}{'':>10}{'':>23}  PDF missing (expected {act_id}*.pdf)")
            continue
        try:
            r = check_one(act_id, jp, pdf, Path(a.reports_dir))
        except Exception as e:
            lines.append(f"{act_id:<11}{name[:36]:<38}{'':>10}{'':>23}  ERROR: {e}")
            continue
        res = r["result"]
        if act_id in NOT_COMPARABLE:
            r["verdict"] = "NOT COMPARABLE"
        lines.append(f"{act_id:<11}{name[:36]:<38}{str(r['pdf']) + '/' + str(r['json']):>10}{len(res['unchanged']):>6}"
                     f"{len(res['minor']):>6}{len(res['abridged']):>6}{len(res['changed']):>5}  {r['verdict']}")
        rows.append((act_id, r))
    lines.append("")
    lines.append("Same = identical to the PDF.  Minor = tiny differences.  Short = stored text is missing content "
                 "the PDF has.  Chg = wording differs.")
    lines.append("NEEDS REBUILD = 10%+ of sections are short/changed.  REVIEW = 2-10%.  CHECK SPLIT = section counts do not "
                 "line up, so read that report first.")
    lines.append("SPLIT FAILED = the PDF could not be split into sections properly, so the comparison is NOT valid "
                 "(run diagnose_pdf.py for that Act).")
    notes = [f"NOT COMPARABLE {i}: {why}." for i, why in NOT_COMPARABLE.items() if any(x[0] == i for x in rows)]
    notes += [f"{i}: {len(r['placeholders'])} stored sections are only repeal notes (\"Rep. by ...\") that the PDF does "
              f"not number as sections; they are left out of the count check." for i, r in rows if r["placeholders"]]
    if notes:
        lines += notes
    text = "\n".join(lines)
    print("\n" + text)
    if rows:
        out = Path(a.reports_dir) / f"ALL_ACTS_{time.strftime('%Y%m%d_%H%M%S')}.md"
        out.write_text("# All-Acts check\n\n```\n" + text + "\n```\n\nPer-Act reports are in this folder.\n", encoding="utf-8")
        print(f"\nSummary saved: {out}")
        for act_id, r in rows:
            print(f"  {act_id}: {r['report']}")


if __name__ == "__main__":
    main()
