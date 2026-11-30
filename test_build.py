import json, shutil, tempfile
from pathlib import Path
import compare_law_versions as cv
import build_statute_json as b

PDF_SECS = [
 {"number": "1", "title": "Short title", "text": "Short title.—This Act is the Test Act."},
 {"number": "2", "title": "Confession", "text": "Confession.—(1) No confession shall be proved.\n(2) None in custody.\nProvided that facts discovered may be proved."},
 {"number": "3", "title": "Other", "text": "Other.—Completely new wording here for the official text."},
]
OLD = [
 {"section_number": "1", "section_title": "Short title", "chapter": "I", "text": "1. Short title.—This Act is the Test Act."},
 {"section_number": "2", "section_title": "Confession", "chapter": "I", "text": "2. Confession.—(1) No confession shall be proved.\n(2) None in custody."},
 {"section_number": "3", "section_title": "Other", "chapter": "II", "text": "3. Other.—Totally different earlier wording of this one."},
]
new, info = b.rebuild(PDF_SECS, OLD)
assert [r["section_number"] for r in new] == ["1", "2", "3"]
assert new[0]["text"] == "1. " + PDF_SECS[0]["text"] and new[0]["chapter"] == "I"      # other fields kept
assert "Provided that facts discovered" in new[1]["text"] and new[1]["text"].startswith("2. Confession")
assert info["same"] == ["1"] and [n for n, _ in info["grew"]] == ["2"] and [n for n, _ in info["rewritten"]] == ["3"], info
assert OLD[1]["text"].endswith("custody.")                                              # input not mutated
# dict wrapper is preserved
new2, _ = b.rebuild(PDF_SECS, {"act": "X", "sections": OLD})
assert new2["act"] == "X" and len(new2["sections"]) == 3
# mismatched numbering stops
nn, inf = b.rebuild(PDF_SECS[:2], OLD)
assert nn is None and inf["problems"], inf
nn, inf = b.rebuild(PDF_SECS[:2], OLD, force=True)
assert nn is not None and [r["section_number"] for r in nn] == ["1", "2", "3"]          # extra JSON row kept untouched
assert inf["kept"] == ["3"]
assert [n for n, _ in info["odd_end"]] == [], info
odd_pdf = [{"number": "1", "title": "T", "text": "T.\u2014Some words\nStray Heading Line"}]
_, inf_odd = b.rebuild(odd_pdf, [{"section_number": "1", "title": "T", "text": "1. T.\u2014Some words"}])
assert [n for n, _ in inf_odd["odd_end"]] == ["1"], inf_odd

# --- sections that exist only in the PDF are ADDED (with --force), JSON-only rows are kept
PDF_A = [
 {"number": "1", "title": "Short title", "text": "Short title.\u2014This Act is the Test Act."},
 {"number": "2", "title": "Definitions", "text": "Definitions.\u2014In this Act, words mean things."},
 {"number": "2A", "title": "New idea", "text": "New idea.\u2014Inserted later by an amending Act."},
 {"number": "3", "title": "Other", "text": "Other.\u2014Some words."},
 {"number": "4", "title": "Last", "text": "Last.\u2014The final section."},
]
OLD_A = [
 {"act_name": "T", "section_number": "1", "section_title": "Short title", "chapter": "I", "text": "1. Short title.\u2014This Act is the Test Act."},
 {"act_name": "T", "section_number": "2", "section_title": "Definitions", "chapter": "I",
  "text": "2. Definitions.\u2014In this Act, words mean things.\n[2A. New idea.\u2014Inserted later by an amending Act.]"},
 {"act_name": "T", "section_number": "3", "section_title": "Other", "chapter": "II", "text": "3. Other.\u2014Some words."},
 {"act_name": "T", "section_number": "3A", "section_title": "[Repealed]", "chapter": "II", "text": "3A. Repealed by Act 5 of 1990."},
 {"act_name": "T", "section_number": "4", "section_title": "Last", "chapter": "III",
  "text": "4. Last.\u2014The final section.\nTHE FIRST SCHEDULE\n[See section 4]\nForm of oath: I swear to be true."},
]
nn, inf = b.rebuild(PDF_A, OLD_A)
assert nn is None and "ADDED" in inf["problems"][0], inf                                   # stops without --force
nn, inf = b.rebuild(PDF_A, OLD_A, force=True)
assert [r["section_number"] for r in nn] == ["1", "2", "2A", "3", "3A", "4"], [r["section_number"] for r in nn]
added = nn[2]
assert inf["added"] == ["2A"] and added["added_from_pdf"] is True and added["act_name"] == "T" and added["chapter"] == "I"
assert added["section_title"] == "New idea" and added["text"].startswith("2A. New idea")
assert "2A. New idea" not in nn[1]["text"], "the old section must no longer carry the merged 2A text"
assert nn[4]["text"] == OLD_A[3]["text"] and "3A" in inf["kept"]                            # repealed placeholder untouched
assert "THE FIRST SCHEDULE" in nn[5]["text"] and "Form of oath" in nn[5]["text"] and inf["schedule_kept"] == ["4"], nn[5]
assert nn[5]["text"].count("THE FIRST SCHEDULE") == 1
assert "added_from_pdf" not in OLD_A[0] and OLD_A[1]["text"].endswith("amending Act.]")     # input not mutated
# a schedule that the PDF text already has is not duplicated
PDF_S = [{"number": "1", "title": "T", "text": "T.\u2014Words.\nTHE FIRST SCHEDULE\nForm of oath."}]
nn, inf = b.rebuild(PDF_S, [{"section_number": "1", "title": "T", "text": "1. T.\u2014Words.\nTHE FIRST SCHEDULE\nForm of oath."}])
assert nn[0]["text"].count("THE FIRST SCHEDULE") == 1 and inf["schedule_kept"] == [], inf
# a section only in the PDF that comes BEFORE the first stored section is added at the start
nn, inf = b.rebuild([{"number": "0", "title": "Pre", "text": "Pre.\u2014Early."}] + PDF_S, [{"section_number": "1", "title": "T", "text": "1. T.\u2014Words.\nTHE FIRST SCHEDULE\nForm of oath."}], force=True)
assert [r["section_number"] for r in nn] == ["0", "1"] and inf["added"] == ["0"]
# rows that use the "number"/"title" field names are added with the same names
nn, inf = b.rebuild(PDF_A[:3], [{"number": "1", "title": "Short title", "text": "1. Short title.\u2014This Act is the Test Act."},
                                {"number": "2", "title": "Definitions", "text": "2. Definitions.\u2014In this Act, words mean things."}], force=True)
assert nn[2]["number"] == "2A" and nn[2]["title"] == "New idea" and "section_number" not in nn[2], nn[2]
# a schedule glued into the MIDDLE of one long line (stored text without line breaks) is kept too
ONE_LINE = [{"section_number": "1", "section_title": "Repeal", "text": "1. Repeal.\u2014The old Act is repealed. THE FIRST SCHEDULE [See sections 13 (3) and 16(3)] FORM OF OATH I swear. THE SECOND SCHEDULE [See section 24] Bodies exempt: A, B."}]
nn, inf = b.rebuild([{"number": "1", "title": "Repeal", "text": "Repeal.\u2014The old Act is repealed."}], ONE_LINE)
assert inf["schedule_kept"] == ["1"], inf
assert "THE FIRST SCHEDULE" in nn[0]["text"] and "THE SECOND SCHEDULE" in nn[0]["text"] and "Bodies exempt: A, B." in nn[0]["text"], nn[0]
assert nn[0]["text"].count("THE FIRST SCHEDULE") == 1 and nn[0]["text"].startswith("1. Repeal.")
# ordinary text that merely mentions a schedule in lower case is not treated as a schedule
nn, inf = b.rebuild([{"number": "1", "title": "T", "text": "T.\u2014See the First Schedule."}], [{"section_number": "1", "title": "T", "text": "1. T.\u2014See the First Schedule."}])
assert inf["schedule_kept"] == [], inf
print("ALL BUILD TESTS PASSED")
