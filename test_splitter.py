"""
Tests for the section splitter on the REAL layouts of the consolidated Act PDFs.
The sample pages below copy the formats seen in the diagnostics of the IPC, IT Act and Hindu
Marriage Act PDFs (margin numbers on their own line, footnote blocks, 4*[ markers, wrapped titles,
lists of amending Acts, contents pages, chapter banners), so a regression is caught here and not
on the user's computer.
"""
import json, random, re, shutil, tempfile
from pathlib import Path
import compare_law_versions as cv

SEP = "-" * 70

IPC_PAGES = [
"""THE INDIAN PENAL CODE, 1860
ACT NO. 45 OF 1860 1*
[6th October, 1860.]
CHAPTER I
INTRODUCTION
CHAPTER I
INTRODUCTION
Preamble.-WHEREAS it is expedient to provide a general Penal Code
for 2*[India];
It is enacted as follows:--
1.
Title and extent of operation of the Code.
1. Title and extent of operation of the Code.--This Act shall be
called the Indian Penal Code, and shall 3*[extend to the whole of
India 4*[except the State of Jammu and Kashmir]].
2.
Punishment of offences committed within India.
2. Punishment of offences committed within India.--Every person
shall be liable to punishment under this Code and not otherwise for
every act or omission contrary to the provisions thereof, of which he
shall be guilty within 5*[India] 6****.
3.
Punishment of offences committed beyond, but which by law may be tried
within, India.
3. Punishment of offences committed beyond, but which by law may
be tried within, India.--Any person liable, by any 7*[Indian law],
to be tried for an offence committed beyond 5*[India] shall be
dealt with according to the provisions of this Code for any act
committed beyond 5*[India] in the same manner as if such act had
been committed within 5*[India].
4.
Extension of Code to extra-territorial offences.
4. Extension of Code to extra-territorial offences.--The provisions of
this Code apply also to any offence committed by--
(1) any citizen of India in any place without and beyond India;
""" + SEP + """
1. The Act has been amended in its application to Madras by
Madras Act 25 of 1960, U. P. by U. P. Acts 31 of 1961.
2. Subs. by Act 3 of 1951, s. 3 and Sch., for "the whole of
the territories".
3. Subs. by the A. O. 1948, for "take effect * * * throughout
British India".
4. Subs. by Act 3 of 1951, s. 3 and Sch., for "except Part B
States".
5. Subs. by s. 3 and Sch., ibid., for "the States".
6. The words and figures "on or after the said first day of May,
1861" omitted by Act 12 of 1891.
7. Subs. by the A. O. 1937, for "law passed by the Governor-General
of India in Council".
8. Subs. by Act 4 of 1898, s. 2, for the original s. 4.
9. Subs. by the A. O. 1950, for the original cls. (1) to (4).
""",
"""(2) any person on any ship or aircraft registered in India wherever it may be.
Illustration
3***A, 4*[who is 5*[a citizen of India]], commits a murder in
Uganda. He can be tried and convicted of murder in any place in
1*[India] in which he may be found.
6* * * * *
5.
Certain laws not to be affected by this Act.
7*[5. Certain laws not to be affected by this Act.--Nothing in
this Act shall affect the provisions of any Act for punishing mutiny
and desertion of officers, soldiers, sailors or airmen in the service
of the Government of India.
CHAPTER II
GENERAL EXPLANATIONS
6.
Definitions in the Code to be understood subject to the exceptions
contained in the Chapter entitled "General Exceptions".
6. Definitions in the Code to be understood subject to
the exceptions contained in the Chapter entitled "General Exceptions".--Throughout this Code every definition of an offence is to be understood subject to the exceptions.
7.
Sense of expression once explained.
7. Sense of expression once explained.--Every expression which is
explained in any part of this Code, is used in every part of this Code in conformity with the explanation.
8.
Gender.
8. Gender.--The pronoun "he" and its derivatives are used of any
person, whether male or female.
9.
Number.
9. Number.--Unless the contrary appears from the context, words
importing the singular number include the plural number.
10.
"Man". "Woman".
10. "Man". "Woman".--The word "man" denotes a male human being of
any age; the word "woman" denotes a female human being of any age.
""" + SEP + """
1. Subs. by Act 3 of 1951, s. 3 and Sch., for "the States".
""",
"""11.
"Person".
11. "Person".--The word "person" includes any Company or Association.
12.
"Public".
12. "Public".--The word "public" includes any class of the public.
120.
Definition.
120. Definition.--In this Chapter the word is defined.
120A.
Definition of criminal conspiracy.
120A. Definition of criminal conspiracy.--When two or more persons agree to do an illegal act.
120B.
Punishment of criminal conspiracy.
120B. Punishment of criminal conspiracy.--Whoever is a party to a criminal conspiracy shall be punished.
CHAPTER VA
OF CRIMINAL CONSPIRACY
121.
Waging war.
121. Waging war.--Whoever wages war against the Government of India shall be punished with death.
""",
]

IT_PAGES = [
"""The Information Technology Act, 2000
(ACT NO. 21 OF 2000)
[As on the 27th June, 2025]
1
LIST OF AMENDING ACTS
1. The Negotiable Instruments (Amendment and Miscellaneous Provisions) Act, 2002 (55 of 2002).
2. The Information Technology (Amendment) Act, 2008 (10 of 2009).
3. The Finance Act, 2017 (7 of 2017).
4. The Jan Vishwas (Amendment of Provisions) Act, 2023 (18 of 2023).
_______
LIST OF ABBREVIATIONS USED
Cl., cls. . . . . . for Clause, clauses.
Ins. . . . . . ,, Inserted.
Subs. . . . . . ,, Substituted.
w.e.f. . . . . . ,, with effect from.
2
""",
"""THE INFORMATION TECHNOLOGY ACT, 2000
–––––––––
ARRANGEMENT OF SECTIONS
–––––––––
CHAPTER I
PRELIMINARY
SECTIONS
1. Short title, extent, commencement and application.
2. Definitions.
CHAPTER II
DIGITAL SIGNATURE AND ELECTRONIC SIGNATURE
3. Authentication of electronic records.
3A. Electronic signature.
CHAPTER III
ELECTRONIC GOVERNANCE
4. Legal recognition of electronic records.
5. Legal recognition of electronic signatures.
10. Power to make rules by Central Government in respect of electronic signature.
10A. Validity of contracts formed through electronic means.
3
""",
"""CHAPTER I
PRELIMINARY
1. Short title, extent, commencement and application.–(1) This Act may be called the Information Technology Act, 2000.
(2) It shall extend to the whole of India.
2[(4) Nothing in this Act shall apply to documents or transactions specified in the First Schedule:
Provided that the Central Government may, by notification in the Official Gazette, amend the First
Schedule by way of addition or deletion of entries thereto.
(5) Every notification issued under sub-section (4) shall be laid before each House of Parliament.]
2. Definitions.–(1) In this Act, unless the context otherwise requires,–
(a) “access” with its grammatical variations and cognate expressions means gaining entry into,
instructing or communicating with the logical, arithmetical, or memory function resources of a
computer, computer system or computer network;
1. Subs. by Act 55 of 2002, s. 2 (w.e.f. 1-1-2003).
2. Ins. by s. 8, ibid. (w.e.f. 27-10-2009).
4
""",
"""(b) “addressee” means a person who is intended by the originator to receive the electronic record;
(c) “affixing” means adding the handwritten signature.
3. Authentication of electronic records.–(1) Subject to the provisions of this section any subscriber may authenticate an electronic record.
3A. Electronic signature.–Notwithstanding anything contained in section 3, a subscriber may authenticate any electronic record.
CHAPTER III
ELECTRONIC GOVERNANCE
4. Legal recognition of electronic records.–Where any law provides that information or any other
matter shall be in writing or in the typewritten or printed form, then, notwithstanding anything contained
in such law, such requirement shall be deemed to have been satisfied if such information or matter is–
(a) rendered or made available in an electronic form; and
(b) accessible so as to be usable for a subsequent reference.
5. Legal recognition of electronic signatures.–Where any law provides that information shall be authenticated by affixing the signature.
""",
"""10. Power to make rules by Central Government in respect of 1[electronic signature].–The
Central Government may, for the purposes of this Act, by rules, prescribe–
(a) the type of 1[electronic signature];
(b) the manner and format in which the 1[electronic signature] shall be affixed;
10A. Validity of contracts formed through electronic means.–Where in a contract formation, the communication of proposals may be expressed in electronic form.
THE FIRST SCHEDULE
(See sub-section (4) of section 1)
1. A negotiable instrument.
1. Ins. by Act 10 of 2009, s. 8 (w.e.f. 27-10-2009).
5
""",
]

HMA_PAGES = [
"""The Hindu Marriage Act, 1955
(ACT NO. 25 OF 1955)
[As on the 15th April, 2026]
1
LIST OF AMENDING ACTS
1. The Hindu Marriage (Amendment) Act, 1956 (73 of 1956).
2. The Hindu Marriage (Amendment) Act, 1964 (44 of 1964).
3. The Marriage Laws (Amendment) Act, 1976 (68 of 1976).
4. The Child Marriage Restraint (Amendment) Act, 1978 (2 of 1978).
___________
LIST OF ABBREVIATIONS USED
Ins. . . . . . ,, Inserted.
Subs. . . . . . ,, Substituted.
2
""",
"""THE HINDU MARRIAGE ACT, 1955
________
ARRANGEMENT OF SECTIONS
_________
PRELIMINARY
SECTIONS
1. Short title and extent.
2. Application of Act.
3. Definitions.
4. Overriding effect of Act.
HINDU MARRIAGES
5. Conditions for a Hindu marriage.
6. [Omitted.].
7. Ceremonies for a Hindu marriage.
8. Registration of Hindu marriages.
9. Restitution of conjugal rights.
10. Judicial separation.
NULLITY OF MARRIAGE
AND DIVORCE
11. Void marriages.
3
""",
"""An act to amend and codify the law relating to marriage among Hindus.
BE it enacted by Parliament in the Sixth Year of the Republic of India as follows:—
PRELIMINARY
1. Short title and extent.—(1) This Act may be called the Hindu Marriage Act, 1955.
(2) It extends to the whole of India 2***, and applies also to Hindus domiciled in the territories to
which this Act extends who are outside the said territories.
2. Application of Act.—(1) This Act applies—
(a) to any person who is a Hindu by religion in any of its forms or developments, including a
Virashaiva, a Lingayat or a follower of the Brahmo, Prarthana or Arya Samaj,
(b) to any person who is a Buddhist, Jaina or Sikh by religion, and
(c) to any other person domiciled in the territories.
3. Definitions.—In this Act, unless the context otherwise requires,—
(a) the expressions “custom” and “usage” signify any rule which has been continuously observed;
(b) “district court” means a court.
4. Overriding effect of Act.—Save as otherwise expressly provided in this Act,—
(a) any text rule or interpretation of Hindu law or any custom or usage as part of that law in force
immediately before the commencement of this Act shall cease to have effect with respect to any
matter for which provision is made in this Act;
(b) any other law in force immediately before the commencement of this Act shall cease to have
effect in so far as it is inconsistent with any of the provisions contained in this Act.
HINDU MARRIAGES
5. Conditions for a Hindu marriage.—A marriage may be solemnized between any two Hindus, if
the following conditions are fulfilled, namely:—
(i) neither party has a spouse living at the time of the marriage;
1[(ii) at the time of the marriage, neither party—
(a) is incapable of giving a valid consent to it in consequence of unsoundness of mind;
1. Subs. by Act 68 of 1976, s. 3 (w.e.f. 27-5-1976).
2. The words “and Jammu and Kashmir” omitted by Act 34 of 2019, s. 95 and the Fifth Schedule.
4
""",
"""(b) has been suffering from mental disorder;]
6. [Omitted.].—Rep. by the Child Marriage Restraint (Amendment) Act, 1978 (2 of 1978), s. 6 and Schedule.
7. Ceremonies for a Hindu marriage.—(1) A Hindu marriage may be solemnized in accordance with the customary rites and ceremonies of either party thereto.
(2) Where such rites and ceremonies include the Saptapadi, the marriage becomes complete on the seventh step.
8. Registration of Hindu marriages.—(1) For the purpose of facilitating the proof of Hindu marriages, the State Government may make rules.
9. Restitution of conjugal rights.—When either the husband or the wife has, without reasonable excuse, withdrawn from the society of the other, the aggrieved party may apply by petition.
3. Subs. by s. 6 and Sch., ibid., for “fifteen years” (w.e.f. 1-10-1978).
4. Clause (vi) omitted by s. 6 and Sch., ibid. (w.e.f. 1-10-1978).
5. The brackets and figure “(1)” omitted by Act 68 of 1976, s. 3 (w.e.f. 27-5-1976).
6. Ins. by s. 3, ibid. (w.e.f. 27-5-1976).
7. Sub-section (2) omitted by s. 3, ibid. (w.e.f. 27-5-1976).
7
""",
"""10. Judicial separation.—1[(1) Either party to a marriage, whether solemnised before or after the
commencement of this Act, may present a petition praying for a decree for judicial separation on any of
the grounds specified in sub-section (1) of section 13.
NULLITY OF MARRIAGE
AND DIVORCE
11. Void marriages.—Any marriage solemnised after the commencement of this Act shall be null and void.
""",
]

def as_text(pages):
    return "\n\f\n".join(pages)


IPC = cv.split_with_stats(as_text(IPC_PAGES))
IT = cv.split_with_stats(as_text(IT_PAGES))
HMA = cv.split_with_stats(as_text(HMA_PAGES))
by = lambda res: {s["number"]: s for s in res[0]}

def nums(res):
    return [s["number"] for s in res[0]]

FOOTNOTE_WORDS = ("Subs. by", "Ins. by", "Madras Act", "w.e.f", "ibid", "Rep. by the Child")

# ------------------------------------------------------------------ IPC style
ipc = by(IPC)
assert nums(IPC) == ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "120", "120A", "120B", "121"], nums(IPC)
assert [w for w in IPC[1] if not w.startswith("jumped from section 12 to 120")] == [], IPC[1]
assert ipc["1"]["text"].startswith("Title and extent of operation of the Code.--This Act shall be"), ipc["1"]["text"]
assert "extend to the whole of" in ipc["1"]["text"] and "*[" not in ipc["1"]["text"] and "3*" not in ipc["1"]["text"]
assert ipc["3"]["title"].endswith("may be tried within, India"), ipc["3"]["title"]            # wrapped title joined
assert "be tried within, India.--Any person liable" in ipc["3"]["text"]
for n, sec in ipc.items():
    for w in FOOTNOTE_WORDS:
        assert w not in sec["text"], (n, w)                    # footnote blocks never leak into a section
    assert not re.search(r"(^|\n)\d{1,3}[A-Z]?\.\s*($|\n)", sec["text"]), (n, sec["text"])   # no lone margin numbers
    assert "CHAPTER" not in sec["text"] and "GENERAL EXPLANATIONS" not in sec["text"], n
assert ipc["2"]["text"].rstrip().endswith("guilty within India] ."), repr(ipc["2"]["text"][-40:])  # margin block of 3 removed
assert "Punishment of offences committed beyond" not in ipc["2"]["text"]
assert "(2) any person on any ship" in ipc["4"]["text"] and "Illustration" in ipc["4"]["text"]   # text after a footnote page kept
assert ipc["5"]["text"].startswith("Certain laws not to be affected by this Act.--Nothing in"), ipc["5"]["text"]
assert "6* *" not in ipc["4"]["text"] and "6*" not in ipc["4"]["text"]                         # omitted-section marker gone
assert "General Exceptions" in ipc["6"]["title"] and ipc["10"]["title"] == '"Man". "Woman"'
assert ipc["11"]["text"].rstrip().endswith("Association."), ipc["11"]["text"]
assert ipc["120B"]["text"].rstrip().endswith("shall be punished."), ipc["120B"]["text"]          # CHAPTER VA banner trimmed
assert ipc["120A"]["title"] == "Definition of criminal conspiracy"
assert IPC[2]["footnote_blocks"] == 2 and IPC[2]["marginal_blocks"] >= 10, IPC[2]

# ------------------------------------------------------------------ IT Act style
it = by(IT)
assert nums(IT) == ["1", "2", "3", "3A", "4", "5", "10", "10A"], nums(IT)       # amending-Acts list and contents page ignored
assert [w for w in IT[1] if not w.startswith("jumped from section 5 to 10")] == [], IT[1]
assert "LIST OF AMENDING ACTS" not in it["1"]["text"] and "(4) Nothing in this Act shall apply" in it["1"]["text"]
assert "2[" not in it["1"]["text"] and not it["1"]["text"].startswith("1.")
assert all(x in it["2"]["text"] for x in ("(a) “access”", "(b) “addressee”", "(c) “affixing”")), it["2"]["text"]   # page break inside a section
for n, sec in it.items():
    for w in FOOTNOTE_WORDS:
        assert w not in sec["text"], (n, w)
assert "ELECTRONIC GOVERNANCE" not in it["3A"]["text"] and "CHAPTER III" not in it["3A"]["text"]
assert it["10"]["title"] == "Power to make rules by Central Government in respect of electronic signature", it["10"]["title"]
assert "1[" not in it["10"]["text"] and it["10"]["text"].rstrip().endswith("shall be affixed;"), it["10"]["text"]
assert "SCHEDULE" not in it["10A"]["text"] and "negotiable" not in it["10A"]["text"]

# ------------------------------------------------------------------ Hindu Marriage Act style
hma = by(HMA)
assert nums(HMA) == [str(i) for i in range(1, 12)] and not HMA[1], (nums(HMA), HMA[1])
assert hma["6"]["title"] == "Omitted" and hma["6"]["text"].startswith("[Omitted.]")
assert "2***" not in hma["1"]["text"] and "India , and applies" in hma["1"]["text"].replace("  ", " ")
assert hma["4"]["text"].rstrip().endswith("provisions contained in this Act."), hma["4"]["text"][-80:]    # HINDU MARRIAGES banner trimmed
assert "(b) has been suffering from mental disorder;" in hma["5"]["text"] and "(ii) at the time" in hma["5"]["text"]
assert "1[" not in hma["5"]["text"] and "1[" not in hma["10"]["text"]
for n, sec in hma.items():
    for w in FOOTNOTE_WORDS[:5]:
        assert w not in sec["text"], (n, w)
assert "NULLITY" not in hma["10"]["text"] and "AND DIVORCE" not in hma["10"]["text"]     # two-line banner trimmed
assert hma["9"]["text"].rstrip().endswith("by petition."), hma["9"]["text"]
assert HMA[2]["footnote_blocks"] == 2, HMA[2]

# ------------------------------------------------------------------ the comparison itself now agrees with the stored text
tmp = Path(tempfile.mkdtemp())
try:
    rows = [
        {"section_number": "1", "section_title": "Short title and extent",
         "text": "(1) This Act may be called the Hindu Marriage Act, 1955. (2) It extends to the whole of India, and applies also "
                 "to Hindus domiciled in the territories to which this Act extends who are outside the said territories."},
        {"section_number": "5", "section_title": "Conditions for a Hindu marriage",
         "text": "A marriage may be solemnized between any two Hindus, if the following conditions are fulfilled, namely:— "
                 "(i) neither party has a spouse living at the time of the marriage; (ii) at the time of the marriage, neither party— "
                 "(a) is incapable of giving a valid consent to it in consequence of unsoundness of mind; "
                 "(b) has been suffering from mental disorder;"},
        {"section_number": "10", "section_title": "Judicial separation",
         "text": "(1) Either party to a marriage, whether solemnised before or after the commencement of this Act, may present a petition "
                 "praying for a decree for judicial separation on any of the grounds specified in sub-section (1) of section 13."},
    ]
    jp = tmp / "hma.json"
    jp.write_text(json.dumps(rows), encoding="utf-8")
    res = cv.compare(HMA[0], cv.load_stored(jp))
    assert res["unchanged"] == ["1", "5", "10"] and not res["changed"] and not res["abridged"] and not res["minor"], res
    ipc_rows = [{"section_number": "1", "section_title": "Title and extent of operation of the Code",
                 "text": "This Act shall be called the Indian Penal Code, and shall [extend to the whole of India [except the State of Jammu and Kashmir]]."},
                {"section_number": "5", "section_title": "Certain laws not to be affected by this Act",
                 "text": "Nothing in this Act shall affect the provisions of any Act for punishing mutiny and desertion of officers, soldiers, "
                         "sailors or airmen in the service of the Government of India."}]
    jp2 = tmp / "ipc.json"
    jp2.write_text(json.dumps(ipc_rows), encoding="utf-8")
    res = cv.compare(IPC[0], cv.load_stored(jp2))
    assert res["unchanged"] == ["1", "5"] and not res["changed"] and not res["abridged"], res
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ------------------------------------------------------------------ smaller rules
# 1. a page that merely ENDS with real headings is never mistaken for a footnote block
PAGE_A = "Preamble text.\n1. Short title.—This Act is the Test Act.\n2. Definitions.—In this Act—\n1. The word “shall” was inserted by Act 18 of 2023.\n3. Offences.—Whoever offends shall be punished.\n4. Appeal.—An appeal lies to the court."
PAGE_T = "ARRANGEMENT OF SECTIONS\n1. Short title.\n2. Definitions.\n3. Offences.\n4. Appeal."
s_, w_, st_ = cv.split_with_stats(PAGE_T + "\n\f\n" + PAGE_A + "\n\f\nTHE SCHEDULE\nxyz")
assert [x["number"] for x in s_] == ["1", "2", "3", "4"] and not w_ and st_["footnote_blocks"] == 0, (s_, w_, st_)

# 1b. footnotes numbered continuously through the Act (57, 58 ...) are still recognised
PAGE_B = "1. A.\u2014First sentence.\n2. B.\u2014Second sentence runs on\n57. Ins. by Act 4 of 1999, s. 2 (w.e.f. 1-1-2000).\n58. Subs. by s. 3, ibid., for \u201cold\u201d."
s_, w_, st_ = cv.split_with_stats(PAGE_B + "\n\f\nand ends here.\n3. C.\u2014Third.")
assert [x["number"] for x in s_] == ["1", "2", "3"] and st_["footnote_blocks"] == 1, (s_, st_)
assert s_[1]["text"].replace("\n", " ").endswith("Second sentence runs on and ends here."), s_[1]

# 2. text without page breaks is never cut by the footnote rules
one = "1. A.—First.\n" + "-" * 70 + "\n1. Subs. by Act 3 of 1951, s. 3.\n2. B.—Second.\n3. C.—Third.\n"
s_, w_ = cv.split_sections(one)
assert [x["number"] for x in s_] == ["1", "2", "3"], s_

# 3. numbered sub-items inside a section do not become sections, and the real heading is still found
sub = ("ARRANGEMENT OF SECTIONS\n1. A.\n2. B.\n3. C.\n4. D.\n"
       "1. A.—First.\n2. B.—In this Act—\n1. \"court\" means a court;\n3. \"person\" includes a company;\n4. \"thing\" means a thing.\n"
       "3. C.—Third sentence.\n4. D.—Fourth sentence.\n")
s_, w_ = cv.split_sections(sub)
assert [x["number"] for x in s_] == ["1", "2", "3", "4"] and not w_, (s_, w_)
assert '3. "person" includes a company;' in s_[1]["text"] and s_[2]["text"].startswith("C.—Third"), s_

# 4. long gaps (sections that are not printed at all) are reported but do not stop the split
gap = "1. A.—First.\n2. B.—Second.\n60. Z.—Sixtieth.\n61. Y.—Next.\n"
s_, w_ = cv.split_sections(gap)
assert [x["number"] for x in s_] == ["1", "2", "60", "61"] and len(w_) == 1 and "2 to 60" in w_[0], (s_, w_)

# 5. nothing but a contents page is reported as a failed split, not as a valid one
toc_only = "ARRANGEMENT OF SECTIONS\n" + "\n".join(f"{i}. Heading {i}." for i in range(1, 12)) + "\n" + "\n".join(["Some long body text line."] * 30)
s_, w_ = cv.split_sections(toc_only)
assert any(x.startswith("split looks wrong") for x in w_), (len(s_), w_)

# 6. markers
assert cv.clean_markers("India 4*[except the State]] 6**** and 2*** x 6* * * * * y 1[(ii) z") == "India except the State]] and x y (ii) z"
assert cv._norm("to the whole of India 2***, and applies") == cv._norm("to the whole of India, and applies")
assert cv._norm("Act 3 of 1951[") == "act3of1951"                       # a year is not a marker

# 7. letters: 153 -> 153A -> 153AA -> 153B, and 376A -> 376AB
lt = "".join(f"{n}. T{n}.—Text {n}.\n" for n in ["152", "153", "153A", "153AA", "153B", "154"]) + "1. X.—x.\n"
s_, w_ = cv.split_sections("1. First.—One.\n" + "".join(f"{n}. T.—Text.\n" for n in ["2", "3", "3A", "3AA", "3B", "4", "4A", "4AB", "4B", "5"]))
assert [x["number"] for x in s_] == ["1", "2", "3", "3A", "3AA", "3B", "4", "4A", "4AB", "4B", "5"] and not w_, (nums((s_, w_)), w_)

# ------------------------------------------------------------------ IPC "reflowed" layout (diagnostics of 2026-11-29)
# A footnote block is opened by a ruled line and closed by another one; it may run over a page break;
# a printed page number can sit between two sections; repealed sections show only a lone margin number.
IPC2_PAGES = [
f"""THE INDIAN PENAL CODE, 1860
ACT NO. 45 OF 1860 1*
CHAPTER I
INTRODUCTION
It is enacted as follows:--
1.
Title and extent of operation of the Code.
1. Title and extent of operation of the Code.--This Act shall be
called the Indian Penal Code, and shall 3*[extend to the whole of
India 4*[except the State of Jammu and Kashmir]].
2.
Punishment of offences committed within India.
2. Punishment of offences committed within India.--Every person
shall be liable to punishment under this Code and not otherwise.
11.
"Person".
11. "Person".--The word "person" includes any Company or Association.
12.
"Public".
12. "Public".--The word "public" includes any class of the public.
{SEP}
1. Subs. by Act 3 of 1951, s. 3 and Sch., for "the States".
2. Ins. by Act 52 of 1959, s. 2 (w.e.f. 15-1-1960).
{SEP}
13
13.
[Definition of "Queen".] Rep. by the A. O. 1950.
14.
"Servant of Government".
1*[14. "Servant of Government".--The words "servant of
Government" denote any officer or servant continued, appointed or
employed in India by or under the authority of Government.]
15.
[Definition of "British India".] Rep. by the A. O. 1937.
16.
Definition of "Government of India".] Rep., ibid.
17.
"Government".
2*[17 "Government".--The word "Government" denotes the Central
Government or the Government of a 3****State.]
18.
"India".
18. "India".--"India" means the territory of India excluding Jammu.
19.
"Judge".
19. "Judge".--The word "Judge" denotes every person who is
officially designated as a Judge, and every person--
Tenth.--Every officer whose duty it is, as such officer, to
take, receive, keep or expend any property, to make any survey or
{SEP}
1. Cl. First omitted by the A. O. 1950.
2. Subs. by Act 10 of 1927, s. 2 and Sch. I, for "or Naval".
""",
f"""3. Subs. by the A. O. 1948, for "of the Queen while serving under
any Government in British India or the Crown Representative".
4. The words "the territories comprised in" were rep. by Act 48 of
1952, s. 3 and Sch. II.
{SEP}
109
20.
"Court of Justice".
20. "Court of Justice".--The words "Court of Justice" denote a Judge.
21.
"Illegal".
"Legally bound to do".
21. "Illegal". "Legally bound to do".--The word "illegal" is
applicable to everything which is an offence.
22.
"Injury".
22. "Injury".--The word "injury" denotes any harm whatever illegally caused.
{SEP}
1. Subs. by Act 3 of 1951, s. 3 and Sch., for "the States".
7. The words "the territories comprised in" were rep. by Act 48 of
1952, s. 3 and Sch. II.
""",
f"""23.
Prohibition of fictitious stamps.
1*[23. Prohibition of fictitious stamps.--(1) Whoever-
(a) makes, knowingly utters, deals in or sells any fictitious stamp, or
(b) knowingly uses for any postal purpose any fictitious stamp.
(2) Any person who has in his possession any fictitious stamp
shall be punished with fine.]
24.
Fraudulent use of false instrument for weighing.
24. Fraudulent use of false instrument for weighing.--Whoever
fraudulently uses any false instrument for weighing shall be punished.
""",
]
IPC2 = cv.split_with_stats(as_text(IPC2_PAGES))
ipc2 = by(IPC2)
assert nums(IPC2) == ["1", "2", "11", "12", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24"], nums(IPC2)
assert [w for w in IPC2[1] if not w.startswith("jumped from section 2 to 11")] == [], IPC2[1]
for n, sec in ipc2.items():
    for w in ("Subs. by", "Ins. by", "w.e.f", "Cl. First omitted", "territories comprised"):
        assert w not in sec["text"], (n, w, sec["text"])       # a block over a page break and a closing ruled line
    assert not re.search(r"(^|\n)\d{1,3}[A-Z]?\.\s*($|\n)", sec["text"]), (n, sec["text"])
assert ipc2["12"]["text"].rstrip().endswith("any class of the public."), ipc2["12"]["text"]        # footnote 2 not glued on
assert ipc2["13"]["text"] == '[Definition of "Queen".] Rep. by the A. O. 1950.' and ipc2["13"]["title"] == 'Definition of "Queen"'
assert ipc2["15"]["text"].startswith('[Definition of "British India".] Rep.'), ipc2["15"]
assert ipc2["16"]["title"] == 'Definition of "Government of India"', ipc2["16"]["title"]           # no opening bracket
assert ipc2["17"]["text"].startswith('"Government".--The word "Government" denotes'), ipc2["17"]["text"]   # 2*[17 "Government".--
assert ipc2["17"]["text"].rstrip().endswith("of a State.]"), ipc2["17"]["text"]
assert ipc2["19"]["text"].rstrip().endswith("make any survey or"), ipc2["19"]["text"]               # cut where the block starts
assert ipc2["22"]["text"].rstrip().endswith("illegally caused."), ipc2["22"]["text"]                # block with no closing line
assert ipc2["21"]["title"] == '"Illegal". "Legally bound to do"', ipc2["21"]["title"]
assert ipc2["23"]["text"].startswith("Prohibition of fictitious stamps.--(1) Whoever-"), ipc2["23"]["text"]
assert IPC2[2]["footnote_blocks"] == 3 and IPC2[2]["margin"] >= 3, IPC2[2]

# ------------------------------------------------------------------ Indian Contract Act: no space after the number
ICA_TEXT = "\n\f\n".join([
"""THE INDIAN CONTRACT ACT, 1872
ARRANGEMENT OF SECTIONS
1. Short title.
2. Interpretation-clause.
3. Communication, acceptance and revocation of proposals.
4. Communication when complete.
5. “Undue influence” defined.
6. Agreement void.
""",
"""1. Short title.—This Act may be called the Indian Contract Act, 1872.
Extent, Commencement.—It extends to the whole of India 2[ 3***]; and it shall come into force on
the first day of September, 1872.
2. Interpretation-clause.—In this Act the following words and expressions are used in the following
senses, unless a contrary intention appears from the context:—
(a) When one person signifies to another his willingness to do anything he is said to make a proposal.
CHAPTER I
OF THE COMMUNICATION, ACCEPTANCE AND REVOCATION OF PROPOSALS
3.Communication, acceptance and revocation of proposals.—The communication of proposals
is deemed to be made by any act or omission of the party proposing.
11
4.Communication when complete.—The communication of a proposal is complete when it comes to the knowledge of the person.
Illustration
A proposes by letter to sell a house to B.
1[5.“Undue influence” defined.—(1) A contract is said to be induced by “undue influence” where the
relations subsisting between the parties are such that one is in a position to dominate the will of the other.]
6.[‘Goods’ of defined.] Rep. by s. 65, ibid.
7.Agreement void.—An agreement is void.
""",
])
ICA_S = cv.split_with_stats(ICA_TEXT)
ica = by(ICA_S)
assert nums(ICA_S) == ["1", "2", "3", "4", "5", "6", "7"], (nums(ICA_S), ICA_S[1])
assert ica["3"]["title"] == "Communication, acceptance and revocation of proposals" and ica["3"]["text"].startswith("Communication, acceptance")
assert "CHAPTER I" not in ica["2"]["text"] and "Illustration" in ica["4"]["text"]
assert ica["5"]["text"].startswith("“Undue influence” defined.—(1) A contract") and "1[" not in ica["5"]["text"]
assert ica["6"]["title"] == "‘Goods’ of defined" and ica["6"]["text"].startswith("[‘Goods’ of defined.] Rep."), ica["6"]
assert ica["7"]["text"].startswith("Agreement void.—An agreement is void."), ica["7"]
assert ICA_S[0] and not ICA_S[1], ICA_S[1]

# ------------------------------------------------------------------ CrPC style: lone number, margin title, then "N. Title. Text" (no dash)
CRPC_TEXT = "\n\f\n".join([
"""THE CODE OF CRIMINAL PROCEDURE, 1973
CHAPTER I
PRELIMINARY
1.
Short title extent and commencement.
1. Short title extent and commencement. (1) This Act may be
called the Code of Criminal Procedure, 1973.
(2) It extends to the whole of India.
2.
Definitions.
2. Definitions. In this Code, unless the context otherwise
requires,-
(a) "bailable offence" means an offence which is shown as bailable.
3.
Court of Session.
3.Court of Session. (1) The State Government shall establish a
Court of Session for every sessions division.
4.
Subordination of Assistant Sessions Judges.
4. Subordination of Assistant Sessions Judges.(1) All
Assistant Sessions Judges shall be subordinate to the Sessions Judge.
""",
])
CRPC_S = cv.split_with_stats(CRPC_TEXT)
crpc = by(CRPC_S)
assert nums(CRPC_S) == ["1", "2", "3", "4"], (nums(CRPC_S), CRPC_S[1])
assert crpc["1"]["text"].startswith("Short title extent and commencement. (1) This Act"), crpc["1"]["text"]
assert crpc["2"]["text"].rstrip().endswith("shown as bailable.") and "Court of Session" not in crpc["2"]["text"], crpc["2"]
assert crpc["3"]["text"].startswith("Court of Session. (1) The State Government"), crpc["3"]["text"]
assert crpc["4"]["text"].startswith("Subordination of Assistant Sessions Judges.(1) All"), crpc["4"]["text"]

# ------------------------------------------------------------------ same answer as the OLD splitter on ordinary Acts
def legacy_split(text):
    """The splitter that worked on BNS / BNSS / BSA, kept here so the new one can be checked against it."""
    head = re.compile(r"^\s*(\d{1,3}[A-Z]{0,2})\.(?:\s+|\s*[—–]\s*)(\S.*)$")
    lines = [ln for ln in text.splitlines() if not cv.PAGE_NUM_RE.match(ln)]
    heads = [(i, m.group(1), m.group(2)) for i, ln in enumerate(lines) for m in [head.match(ln)] if m]
    ones = [h for h in heads if h[1] == "1"]
    start = (ones[1] if len(ones) > 1 else ones[0])[0]

    def succ(num):
        m = re.fullmatch(r"(\d+)([A-Z]*)", num); n, suf = int(m.group(1)), m.group(2)
        out = {str(n + k) for k in range(1, 4)}
        if not suf: out.add(f"{n}A")
        elif suf[-1] != "Z": out.add(f"{n}{suf[:-1]}{chr(ord(suf[-1]) + 1)}")
        return out
    acc, cur = [], None
    for i, num, rest in heads:
        if i < start: continue
        if (num == "1") if cur is None else (num in succ(cur)):
            acc.append((i, num, rest)); cur = num
    out = []
    for k, (i, num, rest) in enumerate(acc):
        end = acc[k + 1][0] if k + 1 < len(acc) else len(lines)
        body = lines[i:end]
        if k + 1 == len(acc):
            for j, ln in enumerate(body):
                if j > 0 and cv.SCHEDULE_RE.search(ln): body = body[:j]; break
        for j, ln in enumerate(body):
            if j > 0 and cv.CHAPTER_RE.match(ln): body = body[:j]; break
        while len(body) > 1 and cv.SUBHEAD_RE.match(body[-1]): body.pop()
        while len(body) > 1 and cv._looks_like_subheading(body[-1]) and body[-2].rstrip().endswith((".", ":", ";")): body.pop()
        t = "\n".join(body)
        t = re.sub(rf"^\s*{re.escape(num)}\.(?:\s+|\s*[—–]\s*)", "", t, count=1)
        out.append((num, t))
    return out

rnd = random.Random(7)
WORDS = "the court may order that any person who fails to comply shall be liable under this Act for the thing done".split()
def sentence(n=14):
    return " ".join(rnd.choice(WORDS) for _ in range(n)).capitalize() + "."
for trial in range(60):
    n_sec = rnd.randint(8, 40)
    numbers = []
    for k in range(1, n_sec + 1):
        numbers.append(str(k))
        if rnd.random() < 0.15: numbers.append(f"{k}A")
    toc = ["ARRANGEMENT OF SECTIONS", "SECTIONS"] + [f"{x}. Title {x}." for x in numbers]
    body = ["CHAPTER I", "PRELIMINARY"]
    for x in numbers:
        if rnd.random() < 0.12 and not x.endswith("A") and int(x) > 2:
            body += [f"CHAPTER {rnd.choice(['II', 'III', 'IV'])}", "OF SOMETHING ELSE"]
        body.append(f"{x}. Title {x}.—{sentence()}")
        for _ in range(rnd.randint(0, 3)):
            body.append(sentence())
        if rnd.random() < 0.25 and int(re.match(r"\d+", x).group()) >= 4:
            body += [f"{k}. \"item {k}\" means {sentence(4)}" for k in range(1, rnd.randint(2, 4))]
        if rnd.random() < 0.15:
            body += ["Illustrations", f"(a) {sentence(6)}"]
        if rnd.random() < 0.15:
            body.append(rnd.choice(["Of offences", "Judgments of Courts when relevant"]))
    text = "\n".join(toc + [str(rnd.randint(1, 99))] + body + [rnd.choice(["THE SCHEDULE", "STATEMENT OF OBJECTS AND REASONS"]), "1. Something."])
    old = legacy_split(text)
    new = [(s["number"], s["text"]) for s in cv.split_sections(text)[0]]
    assert [o[0] for o in old] == [o[0] for o in new], (trial, [o[0] for o in old], [o[0] for o in new])
    for (n1, t1), (n2, t2) in zip(old, new):
        assert t1 == t2, (trial, n1, t1, t2)
    # and the same again when the text is spread over several pages
    pages = ["\n".join(text.splitlines()[i:i + 25]) for i in range(0, len(text.splitlines()), 25)]
    new2 = [(s["number"], s["text"]) for s in cv.split_sections("\n\f\n".join(pages))[0]]
    assert [o[0] for o in old] == [o[0] for o in new2], (trial, "paged")

# ------------------------------------------------------------------ the same pages as REAL PDFs (pdfplumber keeps the page breaks)
from reportlab.pdfgen import canvas
def write_pdf(path, pages):
    c = canvas.Canvas(str(path), pagesize=(1800, 900))
    for pg in pages:
        y = 880
        for ln in pg.splitlines():
            c.setFont("Helvetica", 9)
            c.drawString(20, y, ln)
            y -= 12
        c.showPage()
    c.save()

tmp = Path(tempfile.mkdtemp())
try:
    for name, pages, expect in (("IPC", IPC_PAGES, IPC), ("IT", IT_PAGES, IT), ("HMA", HMA_PAGES, HMA)):
        pdf = tmp / f"{name}.pdf"
        write_pdf(pdf, pages)
        raw = cv.extract_text(pdf)
        assert raw.count("\f") == len(pages) - 1, (name, raw.count("\f"))
        got = cv.split_with_stats(raw)
        assert nums(got) == nums(expect), (name, nums(got), nums(expect))
        assert [s["text"] for s in got[0]] == [s["text"] for s in expect[0]], name
        assert got[2]["footnote_blocks"] == expect[2]["footnote_blocks"], (name, got[2], expect[2])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("ALL SPLITTER TESTS PASSED")
