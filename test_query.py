"""Tests for the retrieval step of query_legal_assist.py (no model, no network: tiny stand-ins)."""
import sys, types
import numpy as np

# Stand-ins for the heavy libraries, ALWAYS (never the real ones): this test needs no model, index or network,
# and importing the real sentence_transformers breaks on some installs (it pulls in `datasets`).
import importlib.machinery

for mod, attrs in (("faiss", {}), ("sentence_transformers", {"SentenceTransformer": object}),
                   ("groq", {"Groq": object}), ("dotenv", {"load_dotenv": lambda *a, **k: None})):
    m = types.ModuleType(mod)
    m.__spec__ = importlib.machinery.ModuleSpec(mod, None)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[mod] = m

import query_legal_assist as q

D = 4
RTI = "The Right to Information Act, 2005"
POCSO = "Protection of Children from Sexual Offences Act, 2012"
BNSS = "Bharatiya Nagarik Suraksha Sanhita, 2023"
BNS = "Bharatiya Nyaya Sanhita, 2023"
CRPC = "Code of Criminal Procedure, 1973"
CONST = "The Constitution of India"
ICA = "Indian Contract Act, 1872"
IPC = "Indian Penal Code, 1860"

# (act, number, title, vector): topic axes  0=information commission  1=children/sexual  2=public prosecutor  3=contract
ROWS = [
    (BNSS, "18", "Public Prosecutors", [0, 0, 1, 0]),
    (BNS, "18", "Accident in doing a lawful act", [0, 0, 0, 0.1]),
    (CRPC, "18", "Special Metropolitan Magistrates", [0, 0, 0.5, 0]),
    (CONST, "18", "Abolition of titles", [0.1, 0, 0, 0]),
    (RTI, "18", "Powers and functions of Information Commissions", [1, 0, 0, 0]),
    (RTI, "31", "Repeal", [0.2, 0, 0, 0]),
    (POCSO, "9", "Aggravated sexual assault", [0, 1, 0, 0]),
    (BNSS, "9", "Courts of Judicial Magistrates", [0, 0, 0.3, 0]),
    (BNS, "9", "Limit of punishment of offence made up of several offences", [0, 0, 0, 0.2]),
    (CONST, "21", "Protection of life and personal liberty", [0.3, 0, 0, 0]),
    (BNSS, "21", "Courts by which offences are triable", [0, 0, 0.2, 0]),
    (ICA, "19A", "Power to set aside contract induced by undue influence", [0, 0, 0, 1]),
    (ICA, "19", "Voidability of agreements without free consent", [0, 0, 0, 0.9]),
    (ICA, "239", "'Partnership' defined", [0, 0, 0, 0.95]),
    (IPC, "420", "Cheating and dishonestly inducing delivery of property", [0, 0, 0, 0.5]),
    (CRPC, "420", "Order on application by a purchaser", [0, 0, 0.1, 0]),
]
TEXT = {(ICA, "239"): "Rep. by s. 73 and the Second Schedule, ibid."}
CHUNKS = [{"act_name": a, "number": n, "title": t, "text": TEXT.get((a, n), f"{a} s.{n} {t}"), "jurisdiction": "Central",
           "chunk_type": "statute"} for a, n, t, _ in ROWS]
# a court judgment whose id happens to be "18" must never be treated as section 18
CHUNKS.append({"act_name": "A v B", "number": "18", "title": "case", "text": "judgment text", "jurisdiction": "Central",
               "chunk_type": "judgment"})
VECS = np.array([r[3] for r in ROWS] + [[0.5, 0.5, 0.5, 0.5]], dtype="float32")


class FakeIndex:
    ntotal = len(VECS)

    def search(self, qv, k):
        d = ((VECS[None, :, :] - qv[:, None, :]) ** 2).sum(-1)
        ids = np.argsort(d, axis=1)[:, :k]
        return np.take_along_axis(d, ids, 1), ids

    def reconstruct(self, i):
        return VECS[i].copy()


class FakeModel:
    """Maps a question to a topic vector by keywords."""
    def encode(self, texts, convert_to_numpy=True):
        out = []
        for t in texts:
            t = t.lower()
            v = np.zeros(D, dtype="float32")
            if "information commission" in t or "rti" in t:
                v[0] = 1
            if "pocso" in t or "sexual" in t:
                v[1] = 1
            if "prosecutor" in t:
                v[2] = 1
            if "contract" in t or "undue influence" in t:
                v[3] = 1
            out.append(v)
        return np.stack(out)


def names(res):
    return [(c["act_name"], c["number"]) for c in res]


idx, model = FakeIndex(), FakeModel()

# 1) "section 18 of the RTI Act": only the RTI's section 18 is the exact match (the old code returned five other Acts)
r = q.retrieve("What powers does an Information Commission have under section 18 of the RTI Act?", idx, CHUNKS, model)
assert names(r)[0] == (RTI, "18") and r[0]["match_type"] == "exact_number", names(r)
assert [n for n, c in zip(names(r), r) if c["match_type"] == "exact_number"] == [(RTI, "18")], names(r)

# 2) POCSO named by its short name
r = q.retrieve("What is aggravated sexual assault under POCSO section 9?", idx, CHUNKS, model)
assert names(r)[0] == (POCSO, "9") and [n for n, c in zip(names(r), r) if c["match_type"] == "exact_number"] == [(POCSO, "9")], names(r)

# 3) no Act named: the section-18 candidates are ranked by meaning and capped, so semantic results still appear
r = q.retrieve("what does section 18 say about the public prosecutor", idx, CHUNKS, model)
exact = [c for c in r if c["match_type"] == "exact_number"]
assert names(r)[0] == (BNSS, "18"), names(r)                      # the Public Prosecutors section is closest in meaning
assert len(exact) <= q.MAX_EXACT_WHEN_ACT_NOT_NAMED and len(exact) >= 1
assert all(c["chunk_type"] != "judgment" for c in exact), names(r)   # the judgment with id 18 is never an exact match
assert exact[0]["distance"] == 0.0 or exact[0]["distance"] >= 0.0

# 4) Act named, but it has no such section: no random exact matches from other Acts
r = q.retrieve("what does section 99 of the RTI Act say about information commission", idx, CHUNKS, model)
assert all(c["match_type"] != "exact_number" for c in r), names(r)

# 5) lettered sections and lower case: "section 19a of the Indian Contract Act"
r = q.retrieve("explain section 19a of the Indian Contract Act", idx, CHUNKS, model)
assert names(r)[0] == (ICA, "19A") and r[0]["match_type"] == "exact_number", names(r)
assert (ICA, "19") not in [n for n, c in zip(names(r), r) if c["match_type"] == "exact_number"], names(r)

# 6) "Article 21" only matches the Constitution
r = q.retrieve("what does Article 21 protect", idx, CHUNKS, model)
assert names(r)[0] == (CONST, "21") and (BNSS, "21") not in [n for n, c in zip(names(r), r) if c["match_type"] == "exact_number"], names(r)

# 7) two section numbers in one question, one Act named
r = q.retrieve("compare section 19 and section 19A of the Indian Contract Act", idx, CHUNKS, model)
got = {n for n, c in zip(names(r), r) if c["match_type"] == "exact_number"}
assert got == {(ICA, "19"), (ICA, "19A")}, got

# 8) an overview question still works, and a plain topic question still uses similarity search only
r = q.retrieve("explain the RTI Act", idx, CHUNKS, model)
assert r and all(c["match_type"] == "act_overview" and c["act_name"] == RTI for c in r), names(r)
r = q.retrieve("who is a public prosecutor", idx, CHUNKS, model)
assert all(c["match_type"] == "semantic" for c in r), names(r)

# 9) the old function still works and skips judgments
old = q.exact_section_lookup("section 18", CHUNKS)
assert len(old) == 5 and all(c["chunk_type"] == "statute" and c["match_type"] == "exact_number" for c in old), names(old)
assert q.exact_section_lookup("no number here", CHUNKS) == []

# 10) naming Acts
assert q.find_named_acts("section 18 of the RTI Act", CHUNKS) == {RTI}
assert q.find_named_acts("POCSO section 9 and BNSS", CHUNKS) == {POCSO, BNSS}
assert q.find_named_acts("what is section 420", CHUNKS) == set()
# 11) the prompt tells the model to cite the Act name exactly as in the source header
pr = q.build_prompt("what does section 420 say", [CHUNKS[-2]])
assert "EXACTLY as it is written in the source header" in pr and CHUNKS[-2]["act_name"] in pr
# 12) repeal notes never fill an answer slot in a normal search or an overview, but can still be asked for by number
r = q.retrieve("explain undue influence in a contract", idx, CHUNKS, model)
assert (ICA, "19A") in names(r) and (ICA, "239") not in names(r), names(r)
r = q.retrieve("what does section 239 of the Indian Contract Act say", idx, CHUNKS, model)
assert names(r)[0] == (ICA, "239") and r[0]["match_type"] == "exact_number", names(r)
r = q.retrieve("explain the Indian Contract Act", idx, CHUNKS, model)
assert r and all(c["match_type"] == "act_overview" for c in r) and (ICA, "239") not in names(r), names(r)
for text, expect in (("Rep. by s. 65, ibid.", True), ("[Omitted.]", True), ("[Repealed]", True), ("90. [Delivery how made.] Rep. by s. 65,ibid.", True),
                     ("Omitted by Act 53 of 1952, s. 16 (w.e.f. 14-2-1956).", True),
                     ("The Freedom of Information Act, 2002 is hereby repealed.", False),
                     ("Whoever commits theft shall be punished.", False), ("x" * 500 + " Rep. by", False)):
    assert q.is_repealed_placeholder({"text": text, "chunk_type": "statute"}) is expect, text
assert q.is_repealed_placeholder({"text": "Rep. by s. 1", "chunk_type": "judgment"}) is False
assert q.is_repealed_placeholder({"text": "Section 6 (Guardianship in marriage) was omitted by Act 68 of 1976. No operative text currently exists under this section.", "chunk_type": "statute"})
# 13) a repealed section asked for by number is marked, and the prompt tells the model it is repealed
r = q.retrieve("what does section 239 of the Indian Contract Act say", idx, CHUNKS, model)
assert r[0].get("repealed") is True and q.REPEALED_TAG in r[0]["title"], r[0]
pr = q.build_prompt("what does section 239 of the Indian Contract Act say", r)
assert "REPEALED OR OMITTED SECTION" in pr and "NO operative text" in pr and "Do NOT explain what it used to" in pr, pr
assert "Rep. by s. 73 and the Second Schedule, ibid." in pr
r = q.retrieve("what does section 19A of the Indian Contract Act say", idx, CHUNKS, model)
assert not r[0].get("repealed") and q.REPEALED_TAG not in r[0]["title"]
assert "REPEALED OR OMITTED SECTION]" not in q.build_prompt("x", r)
print("ALL QUERY TESTS PASSED")
