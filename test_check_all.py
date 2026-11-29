import io, json, shutil, tempfile, contextlib
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
import check_all_acts as ca

def make_act(pdf_path, n=10):
    toc = ["ARRANGEMENT OF SECTIONS"] + [f"{i}. Heading {i}." for i in range(1, n + 1)] + [""]
    body, rows_full, rows_short = [], [], []
    for i in range(1, n + 1):
        l1 = f"{i}. Heading {i}.—The court may do the thing number {i} in the manner set out here for the purpose of justice."
        l2 = f"Provided that the court shall first hear the other side and record reasons in writing for item {i}."
        body += [l1, l2]
        rows_full.append({"section_number": str(i), "section_title": f"Heading {i}", "text": l1 + "\n" + l2})
        rows_short.append({"section_number": str(i), "section_title": f"Heading {i}",
                           "text": l1 if i <= n // 2 else l1 + "\n" + l2})
    c = canvas.Canvas(str(pdf_path), pagesize=A4); y = 810
    for ln in toc + body:
        c.drawString(30, y, ln); y -= 14
    c.save()
    return rows_full, rows_short

tmp = Path(tempfile.mkdtemp())
try:
    pdfs, jsons, reports = tmp / "pdfs", tmp / "json", tmp / "reports"
    pdfs.mkdir(); jsons.mkdir()
    full, short = make_act(pdfs / "AAA_2001_official.pdf")
    make_act(pdfs / "BBB_2002.pdf")
    (jsons / "a.json").write_text(json.dumps(full), encoding="utf-8")
    (jsons / "b.json").write_text(json.dumps(short), encoding="utf-8")
    (jsons / "c.json").write_text(json.dumps(full), encoding="utf-8")
    ca.ACTS = [("AAA_2001", "a.json", "Faithful Act"), ("BBB_2002", "b.json", "Shortened Act"),
               ("CCC_2003", "c.json", "Act without PDF"), ("DDD_2004", "missing.json", "Act without JSON")]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ca.main(["--pdf-dir", str(pdfs), "--json-dir", str(jsons), "--reports-dir", str(reports)])
    out = buf.getvalue()
    rows = {l.split()[0]: l for l in out.splitlines() if l[:3] in ("AAA", "BBB", "CCC", "DDD")}
    assert rows["AAA_2001"].rstrip().endswith("OK"), out
    assert rows["BBB_2002"].rstrip().endswith("NEEDS REBUILD"), out
    assert "PDF missing" in rows["CCC_2003"] and "JSON NOT FOUND" in rows["DDD_2004"], out
    assert len(list(reports.glob("AAA_2001_*.md"))) == 1 and list(reports.glob("ALL_ACTS_*.md")), list(reports.iterdir())
    only = io.StringIO()
    with contextlib.redirect_stdout(only):
        ca.main(["--only", "AAA_2001", "--pdf-dir", str(pdfs), "--json-dir", str(jsons), "--reports-dir", str(reports)])
    assert "BBB_2002" not in only.getvalue().split("Summary saved")[0]
    # regression acts are read from the baseline folder, and only when asked for
    base = tmp / "baseline"; base.mkdir()
    make_act(base / "RRR_2010.pdf")
    (jsons / "r.json").write_text(json.dumps(full), encoding="utf-8")
    ca.REGRESSION_ACTS = [("RRR_2010", "r.json", "Regression Act")]
    quiet = io.StringIO()
    with contextlib.redirect_stdout(quiet):
        ca.main(["--pdf-dir", str(pdfs), "--json-dir", str(jsons), "--reports-dir", str(reports)])
    assert "RRR_2010" not in quiet.getvalue()
    withreg = io.StringIO()
    with contextlib.redirect_stdout(withreg):
        ca.main(["--with-regression", "--baseline-dir", str(base), "--pdf-dir", str(pdfs), "--json-dir", str(jsons), "--reports-dir", str(reports)])
    rr = [l for l in withreg.getvalue().splitlines() if l.startswith("RRR_2010")][0]
    assert rr.rstrip().endswith("OK"), withreg.getvalue()
    assert ca.find_pdf("aaa_2001", pdfs).name == "AAA_2001_official.pdf" and ca.find_pdf("ZZZ", pdfs) is None
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ALL CHECK-ALL TESTS PASSED")
