import io, json, shutil, tempfile, contextlib
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
import check_all_acts as ca
import diagnose_pdf as dg
import compare_law_versions as cv

PAGE = "<<new page>>"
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
    assert "footnote blocks removed: 0 (0 lines)" in txt and "numbered lines seen: 10" in txt, txt[-700:]
    assert "largest sections: 10 (" in txt and "plain numbers missing between 1 and 10: 0" in txt, txt[-700:]

    # ---- a PDF where ONE heading is printed in a way the splitter cannot read (no full stop after the number)
    lines = ["ARRANGEMENT OF SECTIONS"] + [f"{i}. Heading {i}." for i in range(1, 11)] + [""]
    for i in range(1, 11):
        head = f"{i} Heading {i}.\u2014" if i == 7 else f"{i}. Heading {i}.\u2014"
        if i == 7:
            lines.append(PAGE)                              # a page break right before the odd heading
        lines += [head + f"The court may do thing number {i} for the purpose of justice here.",
                  f"(2) Further matter {i} applies as set out in this Act."]
    pages, cur = [], []
    for ln in lines:
        if ln == PAGE:
            pages.append(cur); cur = []
        else:
            cur.append(ln)
    pages.append(cur)
    c = canvas.Canvas(str(tmp / "pdfs" / "YYY_2002.pdf"), pagesize=A4)
    for pg in pages:
        y = 820
        for ln in pg:
            c.drawString(30, y, ln); y -= 12
        c.showPage()
    c.save()
    rows7 = [{"section_number": str(i), "section_title": f"Heading {i}",
              "text": f"The court may do thing number {i} for the purpose of justice here.\n(2) Further matter {i} applies as set out in this Act."}
             for i in range(1, 11)]
    (tmp / "json" / "y.json").write_text(json.dumps(rows7), encoding="utf-8")
    ca.ACTS = [("YYY_2002", "y.json", "Odd heading Act")]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        dg.main(["--pdf-dir", str(tmp / "pdfs"), "--json-dir", str(tmp / "json"), "--out-dir", str(tmp / "diag2"), "--only", "YYY_2002"])
    txt = (tmp / "diag2" / "YYY_2002.txt").read_text(encoding="utf-8")
    assert "stored sections the splitter did NOT find: 1 of 10  (7)" in txt, txt[-1500:]
    miss = txt.split("where MISSING stored section 7 starts")[1]
    assert "'7 Heading 7." in miss and "<<PAGE BREAK>>" in miss, miss
    assert "jumped from section 6 to 8" in txt
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ALL DIAGNOSE TESTS PASSED")
