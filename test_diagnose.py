import io, json, shutil, tempfile, contextlib
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
import check_all_acts as ca
import diagnose_pdf as dg
import compare_law_versions as cv

tmp = Path(tempfile.mkdtemp())
try:
    # contents page lists "N. Title." ; the body prints marginal-style headings the splitter cannot read
    lines = ["ARRANGEMENT OF SECTIONS"] + [f"{i}. Heading {i}." for i in range(1, 11)] + [""]
    for i in range(1, 11):
        lines += [f"Heading {i}.", f"{i}.(1) The court may do thing number {i} for the purpose of justice here.",
                  f"(2) Further matter {i} applies as set out in this Act."]
    (tmp / "pdfs").mkdir(); (tmp / "json").mkdir()
    c = canvas.Canvas(str(tmp / "pdfs" / "ZZZ_2001.pdf"), pagesize=A4); y = 820
    for ln in lines:
        if y < 40: c.showPage(); y = 820
        c.drawString(30, y, ln); y -= 12
    c.save()
    rows = [{"section_number": str(i), "section_title": f"Heading {i}",
             "text": f"({1}) The court may do thing number {i} for the purpose of justice here.\n(2) Further matter {i} applies as set out in this Act."}
            for i in range(1, 11)]
    (tmp / "json" / "z.json").write_text(json.dumps(rows), encoding="utf-8")

    # the splitter must notice that it used the contents page and lumped the body into the last section
    secs, warns = cv.split_sections(cv.extract_text(tmp / "pdfs" / "ZZZ_2001.pdf"))
    assert any(w.startswith("split looks wrong") for w in warns), (len(secs), warns)

    ca.ACTS = [("ZZZ_2001", "z.json", "Test Act")]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ca.main(["--pdf-dir", str(tmp / "pdfs"), "--json-dir", str(tmp / "json"), "--reports-dir", str(tmp / "rep")])
    row = [l for l in buf.getvalue().splitlines() if l.startswith("ZZZ_2001")][0]
    assert row.rstrip().endswith("SPLIT FAILED"), buf.getvalue()     # not a false "NEEDS REBUILD"

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dg.main(["--pdf-dir", str(tmp / "pdfs"), "--json-dir", str(tmp / "json"), "--out-dir", str(tmp / "diag")])
    txt = (tmp / "diag" / "ZZZ_2001.txt").read_text(encoding="utf-8")
    assert "Pages: 1" in txt and "first 30 lines" in txt, txt[:400]
    assert "where stored section 2 starts" in txt and "2.(1) The court may do thing number 2" in txt, txt
    sec5 = txt.split("where stored section 5 starts")[1].split("---")[1]
    assert "5.(1) The court may do thing number 5" in sec5 and "number 2" not in sec5, sec5
    assert "split looks wrong" in txt
    assert "footnote blocks removed from 0 pages" in txt and "numbered lines seen: 10" in txt, txt[-700:]
    assert "largest sections: 10 (" in txt and "plain numbers missing between 1 and 10: 0" in txt, txt[-700:]
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ALL DIAGNOSE TESTS PASSED")
