import io, json, shutil, tempfile, contextlib
from pathlib import Path
import scan_summarised_text as sc

# --- real "old (summarised)" BSA wording from your rebuild report: most should be flagged ---
SUMMARISED = [
 "no evidence of any oral agreement shall be admitted, for the purpose of contradicting its terms, subject to several provisos allowing proof of matters such as fraud, invalidity",
 "may be proved by the specific means set out in this section for each category.",
 "The Court shall take judicial notice of various facts including all laws in force in the territory of India",
 "Secondary evidence may be given in specified cases, namely where the original is in possession of the opposite party",
 "except the document itself, subject to specified exceptions relating to publicly appointed officers and probated wills.",
 "such notice to produce it as is prescribed by law, subject to certain exceptions specified in this section where such notice is not required.",
 "although the answer might tend to criminate him, subject to a proviso protecting the victim from questions about general immoral character",
 "given in reply to any such question, subject to the requirement that the judgment be based on facts declared relevant, and subject to limits on compelling privileged answers",
]
# --- genuine statute wording (the official text): must NOT be flagged ---
VERBATIM = [
 "Provided that any fact may be proved which would invalidate any document, or which would entitle any person to any decree or order relating thereto; such as fraud, intimidation, illegality",
 "The Court shall take judicial notice of the following facts, namely:— (a) all laws in force in the territory of India including laws having extra-territorial operation;",
 "Secondary evidence may be given of the existence, condition, or contents of a document in the following cases, namely:— (a) when the original is shown or appears to be in the possession",
 "Provided that such notice shall not be required in order to render secondary evidence admissible in any of the following cases, or in any other case in which the Court thinks fit to dispense with it",
 "No confession made to a police officer shall be proved as against a person accused of any offence. Subject to the provisions of this Act, the Court may act.",
 "A witness shall not be excused from answering any question as to any matter relevant to the matter in issue in any suit or in any civil or criminal proceeding",
]
assert all(sc.hits(t) for t in SUMMARISED), [t[:40] for t in SUMMARISED if not sc.hits(t)]
assert not any(sc.hits(t) for t in VERBATIM), [(t[:40], sc.hits(t)) for t in VERBATIM if sc.hits(t)]

assert sc.level(100, 0) == "low" and sc.level(100, 3) == "MEDIUM" and sc.level(100, 12) == "HIGH"
assert sc.level(1000, 2) == "low" and sc.level(0, 0) == "low"

tmp = Path(tempfile.mkdtemp())
try:
    good = [{"section_number": str(i), "text": VERBATIM[i % len(VERBATIM)]} for i in range(1, 21)]
    bad = [{"section_number": str(i), "text": SUMMARISED[i % len(SUMMARISED)]} for i in range(1, 21)]
    (tmp / "good.json").write_text(json.dumps(good), encoding="utf-8")
    (tmp / "bad.json").write_text(json.dumps({"sections": bad}), encoding="utf-8")   # dict wrapper too
    (tmp / "odd.json").write_text("not json", encoding="utf-8")
    n, fl = sc.scan_file(tmp / "bad.json"); assert n == 20 and len(fl) == 20
    import sys
    buf = io.StringIO(); old = sys.argv
    sys.argv = ["x", "--dir", str(tmp), "--show", "1"]
    with contextlib.redirect_stdout(buf):
        sc.main()
    sys.argv = old
    out = buf.getvalue()
    assert "bad.json" in out and "HIGH" in out and "good.json" in out and "could not read" in out, out
    line = [l for l in out.splitlines() if l.startswith("good.json")][0]
    assert line.rstrip().endswith("low"), line
finally:
    shutil.rmtree(tmp, ignore_errors=True)
print("ALL SCAN TESTS PASSED")
