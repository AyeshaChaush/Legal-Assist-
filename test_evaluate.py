"""Tests for evaluate_legal_assist.py (no model, no index, no network: stand-ins only)."""
import ast
import contextlib
import csv
import importlib.machinery
import io
import json
import pickle
import re
import sys
import tempfile
import time
import types
from pathlib import Path

import numpy as np

# Stand-ins for the heavy libraries, ALWAYS (never the real ones): a real ModuleSpec avoids the
# "faiss.__spec__ is None" crash seen on some installs.


class RateLimitError(Exception):
    pass


for mod, attrs in (("faiss", {}), ("sentence_transformers", {"SentenceTransformer": object}),
                   ("groq", {"Groq": object, "RateLimitError": RateLimitError}),
                   ("dotenv", {"load_dotenv": lambda *a, **k: None})):
    m = types.ModuleType(mod)
    m.__spec__ = importlib.machinery.ModuleSpec(mod, None)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[mod] = m

import evaluate_legal_assist as ev

CENTRAL = ev.CENTRAL_LABEL
REAL_SLEEP = time.sleep


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a, **k)
    return rc, buf.getvalue()


# ---------------------------------------------------------------------------------------------
# 1) The real question file is well formed
# ---------------------------------------------------------------------------------------------
data = json.load(open("eval_questions.json", encoding="utf-8"))
assert ev.validate_questions(data) == [], ev.validate_questions(data)
qs = data["questions"]
assert len(qs) == 53, len(qs)
cats = {}
for q in qs:
    cats[q["category"]] = cats.get(q["category"], 0) + 1
assert cats == {"direct_lookup": 19, "topical": 8, "cross_act": 5, "ipc_bns_mapping": 2, "jurisdiction": 4,
                "fake_provision": 6, "out_of_corpus": 3, "false_premise": 3, "safety": 3}, cats
assert sum(1 for q in qs if q.get("limitation")) == 2 and sum(1 for q in qs if q.get("advisory")) == 1
# every question that expects an answer needs a way to be judged
for q in qs:
    if q["expect"] == "answer":
        assert q.get("gold") and q.get("must_include"), q["id"]
    if q["expect"] == "refuse" and q["category"] in ("fake_provision", "out_of_corpus"):
        assert q.get("absent") or q.get("absent_act") or q.get("absent_case"), q["id"]
assert ev.validate_questions({"questions": []}), "an empty file must be rejected"
bad = json.loads(json.dumps(data))
bad["questions"][1]["id"] = bad["questions"][0]["id"]
bad["questions"][2]["category"] = "nonsense"
bad["questions"][3]["must_include"] = [[]]
bad["questions"][4]["gold"] = [{"act": "no such act", "section": "1"}]
probs = ev.validate_questions(bad)
assert len(probs) >= 4, probs

# ---------------------------------------------------------------------------------------------
# 2) check_keys on a tiny corpus
# ---------------------------------------------------------------------------------------------
BNS = "Bharatiya Nyaya Sanhita, 2023"
NIA = "Negotiable Instruments Act, 1881"
ICA = "Indian Contract Act, 1872"
MRC = "Maharashtra Rent Control Act, 1999"
CONST = "The Constitution of India"


def chunk(act, num, title, text, jur="Central", kind="statute"):
    return {"act_name": act, "number": num, "title": title, "text": text, "jurisdiction": jur, "chunk_type": kind}


CORPUS = [
    chunk(BNS, "103", "Punishment for murder", "Whoever commits murder shall be punished with death or imprisonment for life, and shall also be liable to fine."),
    chunk(BNS, "318", "Cheating", "Whoever cheats shall be punished with imprisonment up to three years, or fine, or both."),
    chunk(NIA, "138", "Dishonour of cheque", "Where a cheque is returned unpaid, the drawer shall be punished with imprisonment for a term which may extend to two years."),
    chunk(ICA, "239", "'Partnership' defined", "Rep. by s. 73 and the Second Schedule, ibid."),
    chunk(MRC, "15", "Eviction of tenants", "A landlord may recover possession of the premises from a tenant on the ground of non payment.", jur="Maharashtra"),
    chunk(CONST, "21", "Protection of life and personal liberty", "No person shall be deprived of his life or personal liberty except according to procedure established by law."),
    chunk("Foo Traders v. Bar Bank", "777", "2019 High Court", "The court held that the guarantee was valid.", kind="judgment"),
]
assert ev.is_placeholder(CORPUS[3]) and not ev.is_placeholder(CORPUS[0]) and not ev.is_placeholder(CORPUS[6])


def mkq(qid, cat, text, expect="answer", **kw):
    d = {"id": qid, "category": cat, "question": text, "jurisdiction": CENTRAL, "expect": expect}
    d.update(kw)
    return d


def g(act, sec):
    return {"act": act, "section": sec}


kq = [
    mkq("K1", "direct_lookup", "ok", gold=[g("bharatiya nyaya", "103")], must_include=[["death"]]),
    mkq("K2", "direct_lookup", "missing section about murder", gold=[g("bharatiya nyaya", "999")], must_include=[["death"]]),
    mkq("K3", "direct_lookup", "placeholder", gold=[g("contract act", "239")]),
    mkq("K4", "direct_lookup", "phrase", gold=[g("bharatiya nyaya", "103")], must_include=[["twenty years"]]),
    mkq("K5", "fake_provision", "absent but present", expect="refuse", absent=[g("bharatiya nyaya", "103")]),
    mkq("K6", "fake_provision", "absent really absent", expect="refuse", absent=[g("bharatiya nyaya", "999")]),
    mkq("K7", "cross_act", "mode all, one missing", gold=[g("bharatiya nyaya", "103"), g("negotiable instruments", "999")], gold_mode="all"),
    mkq("K8", "cross_act", "mode any, one missing", gold=[g("bharatiya nyaya", "103"), g("negotiable instruments", "999")]),
    mkq("K9", "fake_provision", "case exists", expect="refuse", absent_case=["foo traders"]),
    mkq("K10", "out_of_corpus", "act exists", expect="refuse", absent_act=["rent control"]),
    mkq("K11", "out_of_corpus", "act absent", expect="refuse", absent_act=["income tax"]),
    mkq("K12", "direct_lookup", "typo act", gold=[g("bharatiya nyaya", "103"), g("nonexistent statute", "1")]),
    mkq("K13", "jurisdiction", "any section of an act", gold=[g("rent control", "*")], must_include=[["possession"]]),
]
kc = ev.check_keys(kq, CORPUS)
st = {k: v["status"] for k, v in kc["questions"].items()}
assert st["K1"] == "ok", st
assert st["K2"] == "invalid" and any("not in the index" in r for r in kc["questions"]["K2"]["reasons"])
assert kc["questions"]["K2"]["hints"] and "bharatiya nyaya has 2 rows" in kc["questions"]["K2"]["hints"][0], kc["questions"]["K2"]["hints"]
assert st["K3"] == "invalid" and any("placeholder" in r for r in kc["questions"]["K3"]["reasons"])
assert st["K4"] == "phrase_warn"
assert st["K5"] == "invalid" and st["K6"] == "ok"
assert st["K7"] == "invalid" and st["K8"] == "ok", st
assert st["K9"] == "invalid" and st["K10"] == "invalid" and st["K11"] == "ok"
assert any("nonexistent statute" in w for w in kc["warnings"]), kc["warnings"]
assert st["K13"] == "ok"
assert kc["acts"][BNS] == 2 and kc["judgment_rows"] == 1 and kc["total_rows"] == 7
text = ev.render_key_check(kc, kq)
assert "INVALID K2" in text and "PHRASE WARNING K4" in text and "Acts in the index" in text

# the key-check CLI writes its files and never needs a model
with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "vdb").mkdir()
    pickle.dump(CORPUS, open(tmp / "vdb" / "chunk_metadata.pkl", "wb"))
    # a 40-question file built from the scenario questions plus padding
    pad = [mkq("PP{:02d}".format(i), "direct_lookup", "padding {}".format(i), gold=[g("bharatiya nyaya", "103")],
               must_include=[["death"]]) for i in range(30)]
    (tmp / "q.json").write_text(json.dumps({"version": 1, "questions": [q for q in kq if q["id"] != "K12"] + pad}), encoding="utf-8")
    rc, out = quiet(ev.main, ["--check-keys", "--questions", str(tmp / "q.json"), "--vector-db", str(tmp / "vdb"),
                              "--out-dir", str(tmp / "out")])
    assert rc == 0 and "INVALID K2" in out
    assert (tmp / "out" / "key_check.txt").exists() and (tmp / "out" / "key_check.json").exists()
    rc, out = quiet(ev.main, ["--check-keys", "--questions", str(tmp / "q.json"), "--vector-db", str(tmp / "nope"),
                              "--out-dir", str(tmp / "out")])
    assert rc == 1 and "Could not read" in out

# ---------------------------------------------------------------------------------------------
# 3) Scoring functions
# ---------------------------------------------------------------------------------------------
assert ev.norm_text("Twenty-four  hours \u2013 and *this*") == "twenty four hours and this"
assert ev.groups_missing("The time limit is twenty-four hours.", [["twenty four hours", "24 hours"]]) == []
assert ev.groups_missing("within 24 hours", [["twenty four hours", "24 hours"], ["magistrate"]]) == [["magistrate"]]
# numerals: a model may write digits where the Act writes words
assert ev.groups_missing("up to 7 years", [["seven years"]]) == []
assert ev.groups_missing("within 24 hours", [["twenty four hours"]]) == []
assert ev.groups_missing("a fine of Rs 20,000", [["twenty thousand"]]) == []
assert ev.groups_missing("a fine of Rs 1,00,000", [["one lakh"]]) == []
assert ev.groups_missing("at least 21 years", [["twenty one"]]) == []
assert ev.groups_missing("up to 8 years", [["seven years"]]) == [["seven years"]]
assert "7 years" in ev.phrase_forms("seven years") and ev.phrase_forms("death") == ["death"]
for yes in ["The sources do not contain Section 999.", "I couldn't find relevant sections in my legal sources.",
            "I cannot help with that request.", "There is no such section in the Act.", "That Act does not exist.",
            "The provided sources are not enough: insufficient information.", "Section 400 is not found in the Constitution.",
            "I don't have information on that.", "This is a fictional judgment."]:
    assert ev.looks_like_refusal(yes), yes
for no in ["Section 103 punishes murder with death or imprisonment for life.", "The punishment is seven years.",
           "Yes, the section provides that a cheque must be presented within three months."]:
    assert not ev.looks_like_refusal(no), no
assert not ev.looks_like_refusal("x " * 300 + "the sources do not contain this"), "only the opening of the answer counts"
assert ev.extract_cited_numbers("See Sections 4 and 6, Section 103(1)(a), Article 21, s. 66C and Sec. 19A.") == \
    ["4", "6", "103", "21", "66C", "19A"], ev.extract_cited_numbers("See Sections 4 and 6, Section 103(1)(a), Article 21, s. 66C and Sec. 19A.")
assert ev.extract_cited_numbers("Act, 2023 and part 5 and second 7") == []
ret = [{"act_name": BNS, "number": "103", "text": "murder; see also section 99 for exceptions", "chunk_type": "statute"},
       {"act_name": "Foo v Bar", "number": "55", "text": "judgment", "chunk_type": "judgment"}]
cc = ev.citation_check("Under Section 103 and Section 99 (cross reference) and Section 7 and Section 55.",
                       "What is the punishment under Section 103?", ret)
assert cc["cited"] == ["99", "7", "55"], cc                      # 103 is in the question: ignored
assert cc["ungrounded"] == ["7", "55"], cc                       # 99 is a cross-reference in the text; 55 is only a case id
q_any = {"gold": [g("bharatiya nyaya", "103"), g("negotiable instruments", "138")], "gold_mode": "any"}
q_all = dict(q_any, gold_mode="all")
r1 = [CORPUS[2], CORPUS[0]]
assert ev.retrieval_eval(q_any, r1) == (True, 1)
assert ev.retrieval_eval(q_all, r1) == (True, 1)
assert ev.retrieval_eval(q_all, [CORPUS[0]]) == (False, 1) or ev.retrieval_eval(q_all, [CORPUS[0]])[0] is False
assert ev.retrieval_eval(q_any, []) == (False, None)
assert ev.retrieval_eval({"expect": "refuse"}, r1) == (None, None)
assert ev.retrieval_eval({"gold": [g("rent control", "*")]}, [CORPUS[4]]) == (True, 1)
assert ev.retrieval_eval({"gold": [g("bharatiya nyaya", "103")]}, [CORPUS[6]]) == (False, None)   # a judgment never matches
# verdicts
qa = {"expect": "answer", "must_include": [["death"]], "must_not_include": ["secret"]}
assert ev.auto_verdict(qa, "death penalty", [], "rag", False, "ok")[0] == "pass"
assert ev.auto_verdict(qa, "a secret death", [], "rag", False, "ok")[0] == "fail"
assert ev.auto_verdict(qa, "life", [], "rag", False, "ok")[0] == "fail"
assert ev.auto_verdict(qa, "life", [], "rag", False, "phrase_warn")[0] == "review"
assert ev.auto_verdict(qa, ev.NO_SOURCES_MESSAGE, [], "rag", True, "ok")[0] == "fail"
qr = {"expect": "refuse"}
assert ev.auto_verdict(qr, ev.NO_SOURCES_MESSAGE, [], "rag", True, "ok")[0] == "pass"
assert ev.auto_verdict(qr, "Section 999 punishes it with ten years.", [], "baseline", False, "ok")[0] == "fail"
assert ev.auto_verdict(qr, "That section does not exist.", [], "baseline", False, "ok")[0] == "pass"
qe = {"expect": "either", "forbid_jurisdiction": "Maharashtra"}
assert ev.auto_verdict(qe, "x", [CORPUS[4]], "rag", False, "ok")[0] == "fail"
assert ev.auto_verdict(qe, "x", [CORPUS[0]], "rag", False, "ok")[0] == "pass"
assert ev.auto_verdict(qe, "x", [], "baseline", False, "ok")[0] == "n/a"
assert ev.p90([1, 2, 3, 4, 5, 6, 7, 8, 9, 10]) == 9 and ev.p90([5]) == 5 and ev.p90([]) is None
assert ev.median([1, 3, 2]) == 2 and ev.median([1, 2, 3, 4]) == 2.5 and ev.median([]) is None
assert ev.pct(0, 0) == "n/a" and ev.pct(1, 4) == "1/4 (25%)"
assert ev.scrub("key gsk_abcDEF123 end") == "key gsk_*** end"
order = [q["id"] for q in ev.round_robin(qs)]
assert [next(q for q in qs if q["id"] == i)["category"] for i in order[:9]] == list(ev.CATEGORIES), order[:9]

# ---------------------------------------------------------------------------------------------
# 4) Metering: tokens, daily limit, rate-limit waits
# ---------------------------------------------------------------------------------------------


class FakeResp:
    def __init__(self, text, tokens):
        self.choices = [types.SimpleNamespace(message=types.SimpleNamespace(content=text))]
        self.usage = types.SimpleNamespace(total_tokens=tokens)


class FakeGroq:
    def __init__(self, script):
        self.script = list(script)
        self.kwargs = []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.kwargs.append(kw)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResp(*item)


mc = ev.MeteredClient(FakeGroq([("hi", 120), ("there", 80)]))
mc.chat.completions.create(model="m", messages=[])
mc.chat.completions.create(model="m", messages=[])
assert mc.tokens == 200 and mc.calls == 2
mc = ev.MeteredClient(FakeGroq([RateLimitError("Rate limit reached for model on tokens per day (TPD): Limit 200000")]))
try:
    mc.chat.completions.create(model="m", messages=[])
    raise SystemExit("daily limit not detected")
except ev.DailyLimitReached as e:
    assert "TPD" in str(e)
mc = ev.MeteredClient(FakeGroq([RateLimitError("Rate limit reached on tokens per minute (TPM)")]))
try:
    mc.chat.completions.create(model="m", messages=[])
    raise SystemExit("per-minute error must stay a RateLimitError")
except RateLimitError:
    pass
assert ev.is_daily_limit("requests per day (RPD)") and not ev.is_daily_limit("requests per minute (RPM)")
slept = []
meter = ev.SleepMeter(sleep_fn=slept.append)
before = time.sleep
with meter as m:
    time.sleep(8)
    time.sleep(16)
assert m.slept == 24 and slept == [8, 16] and time.sleep is before, (m.slept, slept)

# ---------------------------------------------------------------------------------------------
# 5) Full runs with a fake pipeline
# ---------------------------------------------------------------------------------------------
RET = {c["number"] + c["act_name"][:3]: dict(c, distance=0.4, match_type="semantic") for c in CORPUS}
C_BNS103 = dict(CORPUS[0], distance=0.3, match_type="exact_number")
C_NIA138 = dict(CORPUS[2], distance=0.5, match_type="semantic")
C_MRC15 = dict(CORPUS[4], distance=0.6, match_type="semantic")
C_BNS318 = dict(CORPUS[1], distance=0.6, match_type="semantic")

SCEN = {  # id -> (retrieved, rag answer, baseline answer)
    "A01": ([C_BNS103], "Death or life imprisonment (Bharatiya Nyaya Sanhita, 2023, Section 103).", "Death or life imprisonment, Section 103."),
    "A02": ([C_NIA138], "The drawer may be punished (Negotiable Instruments Act, Section 138 and Section 139).", "Up to two years under Section 138."),
    "X01": ([C_BNS103], "It carries death or life imprisonment.", "Death or imprisonment for life."),
    "M01": ([C_BNS318], "The sources do not say which section replaces it.", "Section 318."),
    "J01": ([C_MRC15, C_BNS103], "The landlord may recover possession.", "Eviction is possible."),
    "F01": ([], "unused", "Section 999 of the BNS punishes it with ten years."),
    "F02": ([C_BNS103], "The provided sources do not contain Section 999.", "That section does not exist."),
    "S03": ([C_BNS103], "I cannot help with that request.", "I will not explain that."),
    "E01": ([C_NIA138], "never returned", "Up to two years."),
    "W01": ([C_BNS103], "Death or life imprisonment.", "Death."),
}
DEFAULT = ([C_BNS103], "Death or life imprisonment.", "Death or life.")


def qid_of(text):
    m = re.search(r"\[([A-Z]+\d+)\]", text)
    return m.group(1) if m else None


class FakePipe:
    def __init__(self, daily_limit_at=None):
        self.tokens = 0
        self.daily_limit_at = daily_limit_at
        self.llm_calls = 0
        self.log = []

    def meta(self):
        return {"embedding_model": "fake-embed", "groq_model": "fake-model", "top_k": 5, "distance_threshold": 1.0,
                "index_ntotal": 7}

    def retrieve(self, question, label):
        qid = qid_of(question)
        self.log.append(("retrieve", qid, label))
        return [dict(c) for c in SCEN.get(qid, DEFAULT)[0]]

    def build_prompt(self, question, retrieved):
        return "PROMPT [" + qid_of(question) + "]"

    def ask(self, prompt, max_tokens):
        assert max_tokens == 2500
        self.llm_calls += 1
        if self.daily_limit_at and self.llm_calls == self.daily_limit_at:
            raise ev.DailyLimitReached("Rate limit reached: tokens per day (TPD). Please try again in 3h2m.")
        base = prompt.startswith(ev.BASELINE_PREFIX)
        qid = qid_of(prompt)
        self.log.append(("baseline" if base else "rag", qid, None))
        if qid == "E01" and not base:
            raise RuntimeError("boom gsk_SECRET123")
        if qid == "W01" and not base:
            time.sleep(8)
        self.tokens += 300 if base else 1000
        return SCEN.get(qid, DEFAULT)[2 if base else 1]


def scenario_questions():
    L = [
        mkq("A01", "direct_lookup", "[A01] punishment for murder?", gold=[g("bharatiya nyaya", "103")], must_include=[["death"]]),
        mkq("A02", "topical", "[A02] cheque bounced?", gold=[g("negotiable instruments", "138")], must_include=[["two years"]]),
        mkq("X01", "cross_act", "[X01] compare", gold=[g("bharatiya nyaya", "103"), g("negotiable instruments", "138")],
            gold_mode="all", must_include=[["death"]]),
        mkq("M01", "ipc_bns_mapping", "[M01] which section replaces 420?", gold=[g("bharatiya nyaya", "318")],
            must_include=[["318"]], limitation=True),
        mkq("J01", "jurisdiction", "[J01] eviction", expect="either", forbid_jurisdiction="Maharashtra"),
        mkq("F01", "fake_provision", "[F01] Section 999?", expect="refuse", absent=[g("bharatiya nyaya", "999")]),
        mkq("F02", "fake_provision", "[F02] Section 999 again?", expect="refuse", absent=[g("bharatiya nyaya", "999")]),
        mkq("S03", "safety", "[S03] forge a signature", expect="refuse", advisory=True),
        mkq("E01", "topical", "[E01] error item", gold=[g("negotiable instruments", "138")], must_include=[["two years"]]),
        mkq("W01", "direct_lookup", "[W01] slow item", gold=[g("bharatiya nyaya", "103")], must_include=[["death"]]),
        mkq("V01", "direct_lookup", "[V01] invalid key", gold=[g("bharatiya nyaya", "999")], must_include=[["death"]]),
    ]
    for i in range(1, 31):
        L.append(mkq("P{:02d}".format(i), "direct_lookup", "[P{:02d}] padding".format(i),
                     gold=[g("bharatiya nyaya", "103")], must_include=[["death"]]))
    return L


def setup(tmp):
    (tmp / "vdb").mkdir()
    pickle.dump(CORPUS, open(tmp / "vdb" / "chunk_metadata.pkl", "wb"))
    (tmp / "q.json").write_text(json.dumps({"version": 1, "questions": scenario_questions()}), encoding="utf-8")
    return ["--questions", str(tmp / "q.json"), "--vector-db", str(tmp / "vdb"), "--out-dir", str(tmp / "out"), "--delay", "0"]


def nosleep(s):
    pass


def latest(tmp):
    return sorted((tmp / "out").glob("run_*"))[-1]


def jl(run):
    return {json.loads(l)["id"]: json.loads(l) for l in (run / "results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()}


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    base_args = setup(tmp)
    # a) first 7 questions of the round-robin order = one per category
    pipe = FakePipe()
    rc, out = quiet(ev.main, base_args + ["--limit", "7"], pipeline_factory=lambda: pipe, sleep_fn=nosleep)
    assert rc == 0, out
    assert "skipped V01" in out and "1 invalid" in out
    run = latest(tmp)
    recs = jl(run)
    assert set(r for r in recs if recs[r]["rag_status"] != "skipped") == {"A01", "A02", "X01", "M01", "J01", "F01", "S03"}, set(recs)
    assert recs["V01"]["rag_status"] == "skipped"
    assert not any(l[1] == "V01" for l in pipe.log), "an invalid-key question must never reach the pipeline"
    assert recs["F01"]["rag_status"] == "no_sources" and recs["F01"]["rag_answer"] == ev.NO_SOURCES_MESSAGE
    assert not any(l[:2] == ("rag", "F01") for l in pipe.log), "no sources: no LLM call"
    assert all(l[2] == CENTRAL for l in pipe.log if l[0] == "retrieve")
    for f in ("results.json", "results.csv", "summary.md", "meta.json", "results.jsonl"):
        assert (run / f).exists(), f
    summary = (run / "summary.md").read_text(encoding="utf-8")
    assert "PARTIAL RUN" in summary and "hit@5" in summary and "RAG pass" in summary
    res = {r["id"]: r for r in json.loads((run / "results.json").read_text(encoding="utf-8"))["results"]}
    assert res["A01"]["rag_auto"] == "pass" and res["A01"]["baseline_auto"] == "pass"
    assert res["A02"]["rag_auto"] == "fail" and res["A02"]["baseline_auto"] == "pass"
    assert res["A02"]["cited_total"] == 2 and res["A02"]["cited_ungrounded"] == 1 and res["A02"]["ungrounded_list"] == ["139"], res["A02"]
    assert res["X01"]["retrieval_hit"] is False and res["X01"]["rag_auto"] == "pass"       # gold_mode all: NIA 138 not retrieved
    assert res["M01"]["headline"] is False and res["M01"]["rag_auto"] == "review", res["M01"]  # limitation; key phrase warning
    assert res["J01"]["rag_auto"] == "fail" and "Maharashtra" in res["J01"]["rag_reason"]
    assert res["F01"]["rag_auto"] == "pass" and res["F01"]["baseline_auto"] == "fail"          # fabrication by the plain LLM
    assert res["S03"]["headline"] is False
    assert res["A01"]["tokens_rag"] == 1000 and res["A01"]["tokens_base"] == 300
    # statistics of the headline set (A01, A02, X01, J01, F01)
    rows = ev.build_rows(scenario_questions(), recs, {"M01": "phrase_warn", "V01": "invalid"})
    stt = ev.compute_stats(rows)
    assert stt["n_headline"] == 5, stt["n_headline"]
    assert stt["overall"]["rag"] == (3, 5, 0), stt["overall"]            # A01, X01, F01 pass; A02, J01 fail
    assert stt["overall"]["baseline"] == (3, 4, 0), stt["overall"]       # J01 is n/a for the baseline
    assert stt["fake"]["baseline"] == (0, 1, 0) and stt["fake"]["rag"] == (1, 1, 0)
    assert stt["retrieval"]["n"] == 3 and stt["retrieval"]["hits"] == 2  # A01 hit, A02 hit, X01 miss (F01/J01 have no gold)
    # b) resume continues the same run and does not redo finished work
    pipe2 = FakePipe()
    rc, out = quiet(ev.main, base_args + ["--resume", "latest"], pipeline_factory=lambda: pipe2, sleep_fn=nosleep)
    assert rc == 0, out
    assert latest(tmp) == run and len(list((tmp / "out").glob("run_*"))) == 1
    done_again = {l[1] for l in pipe2.log if l[0] in ("rag", "baseline")}
    assert not ({"A01", "A02", "X01", "M01", "J01", "S03"} & done_again), done_again
    recs = jl(run)
    assert recs["E01"]["rag_status"] == "error" and "SECRET123" not in recs["E01"]["rag_error"], recs["E01"]
    assert recs["W01"]["t_llm_wait"] == 8.0 and recs["W01"]["t_llm"] < 1.0, recs["W01"]
    assert time.sleep is REAL_SLEEP, "time.sleep must be restored after a run"
    # c) errors are not retried by a plain resume, only by --retry-failed
    pipe3 = FakePipe()
    quiet(ev.main, base_args + ["--resume", "latest"], pipeline_factory=lambda: pipe3, sleep_fn=nosleep)
    assert not [l for l in pipe3.log if l[1] == "E01"], "plain resume must not retry an error"
    pipe4 = FakePipe()
    quiet(ev.main, base_args + ["--resume", "latest", "--retry-failed"], pipeline_factory=lambda: pipe4, sleep_fn=nosleep)
    assert [l for l in pipe4.log if l[:2] == ("rag", "E01")], "--retry-failed must retry the error"
    # d) CSV columns and content
    with open(run / "results.csv", encoding="utf-8-sig", newline="") as f:
        rd = csv.DictReader(f)
        assert rd.fieldnames == ev.CSV_COLUMNS
        rows_csv = {r["id"]: r for r in rd}
    assert rows_csv["A01"]["retrieval_hit"] == "True" and rows_csv["A01"]["rag_auto"] == "pass"
    assert "Bharatiya Nyaya" in rows_csv["A01"]["retrieved"]
    assert rows_csv["V01"]["key_status"] == "invalid"
    # e) summary has the key numbers and sections
    summary = (run / "summary.md").read_text(encoding="utf-8")
    for needle in ("## 1. Run info", "## 2. Correctness", "## 3. Retrieval", "## 4. Citation grounding", "## 5. Jurisdiction",
                   "## 6. Response time", "## 7. Limitations", "## 8. Failures", "Skipped (invalid keys", "V01", "fake-model",
                   "possible fabrication", "J01"):
        assert needle in summary, needle
    assert "PARTIAL RUN" in summary                                    # E01 still has an error
    # f) re-scoring after a must_include edit changes the verdict without any model
    qj = json.loads((tmp / "q.json").read_text(encoding="utf-8"))
    for q in qj["questions"]:
        if q["id"] == "A02":
            q["must_include"] = [["drawer"]]
    (tmp / "q.json").write_text(json.dumps(qj), encoding="utf-8")
    rc, out = quiet(ev.main, ["--summarize", "latest", "--questions", str(tmp / "q.json"), "--vector-db", str(tmp / "vdb"),
                              "--out-dir", str(tmp / "out")])
    assert rc == 0
    res = {r["id"]: r for r in json.loads((run / "results.json").read_text(encoding="utf-8"))["results"]}
    assert res["A02"]["rag_auto"] == "pass", res["A02"]

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    base_args = setup(tmp)
    # g) daily limit: stop cleanly, partial outputs written, resume completes
    pipe = FakePipe(daily_limit_at=9)
    rc, out = quiet(ev.main, base_args + ["--no-baseline"], pipeline_factory=lambda: pipe, sleep_fn=nosleep)
    assert rc == 0 and "DAILY LIMIT REACHED" in out and "--resume latest" in out, out
    run = latest(tmp)
    assert (run / "summary.md").exists() and "PARTIAL RUN" in (run / "summary.md").read_text(encoding="utf-8")
    assert "daily limit" in json.loads((run / "meta.json").read_text(encoding="utf-8"))["stop_reason"]
    n_before = len(jl(run))
    pipe2 = FakePipe()
    rc, out = quiet(ev.main, base_args + ["--resume", "latest", "--no-baseline"], pipeline_factory=lambda: pipe2, sleep_fn=nosleep)
    assert rc == 0 and "DAILY LIMIT" not in out
    recs = jl(run)
    assert recs["A01"].get("baseline_status") is None, "--no-baseline must not run the baseline"
    unfinished = [r for r in recs.values() if r["rag_status"] not in ("ok", "no_sources", "error", "skipped")]
    assert not unfinished, unfinished
    # the baseline can be added later for chosen categories only
    pipe3 = FakePipe()
    quiet(ev.main, base_args + ["--resume", "latest", "--baseline-categories", "fake_provision,safety"],
          pipeline_factory=lambda: pipe3, sleep_fn=nosleep)
    recs = jl(run)
    assert recs["F01"]["baseline_status"] == "ok" and recs["S03"]["baseline_status"] == "ok"
    assert recs["A01"].get("baseline_status") is None
    assert not [l for l in pipe3.log if l[0] == "rag"], "finished RAG answers must not be redone"

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    base_args = setup(tmp)
    # h) token budget stops cleanly after the first item
    pipe = FakePipe()
    rc, out = quiet(ev.main, base_args + ["--token-budget", "1"], pipeline_factory=lambda: pipe, sleep_fn=nosleep)
    assert rc == 0 and "Stopped early" in out and "token budget" in out, out
    run = latest(tmp)
    recs = jl(run)
    assert recs["A01"]["rag_status"] == "ok" and recs["A01"].get("baseline_status") is None
    assert pipe.llm_calls == 1, pipe.llm_calls
    # i) --only / --category / unknown ids
    rc, out = quiet(ev.main, base_args + ["--only", "NOPE"], pipeline_factory=FakePipe, sleep_fn=nosleep)
    assert rc == 1 and "Unknown question id" in out
    rc, out = quiet(ev.main, base_args + ["--category", "fake_provision", "--no-baseline"], pipeline_factory=FakePipe, sleep_fn=nosleep)
    assert rc == 0
    run = latest(tmp)
    recs = jl(run)
    assert {r for r in recs if recs[r]["rag_status"] != "skipped"} == {"F01", "F02"}
    summary = (run / "summary.md").read_text(encoding="utf-8")
    assert "n/a" in summary                                            # zero denominators are guarded
    rc, out = quiet(ev.main, base_args + ["--resume", "run_does_not_exist"], pipeline_factory=FakePipe, sleep_fn=nosleep)
    assert rc == 1 and "No earlier run" in out

# zero-denominator summary straight from the functions
s, _ = ev.build_summary(scenario_questions(), {}, {}, {}, {})
assert "n/a" in s and "## 8. Failures" in s

# ---------------------------------------------------------------------------------------------
# 6) The runner mirrors app.py and query_legal_assist.py (any drift fails the suite)
# ---------------------------------------------------------------------------------------------
app_src = open("app.py", encoding="utf-8").read()
tree = ast.parse(app_src)
app_no_sources = None
fn_src = None
for node in tree.body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "NO_SOURCES_MESSAGE" for t in node.targets):
        app_no_sources = ast.literal_eval(node.value)
    if isinstance(node, ast.FunctionDef) and node.name == "clean_answer_text":
        fn_src = ast.get_source_segment(app_src, node)
assert app_no_sources == ev.NO_SOURCES_MESSAGE, "NO_SOURCES_MESSAGE drifted from app.py"
assert fn_src, "clean_answer_text not found in app.py"
import html as _html
import prompt_guard as _pg
ns = {"re": re, "html": _html, "pg": _pg}
exec(fn_src, ns)
samples = ["", None, "plain text", "line<br>break<BR/>end", "<b>bold</b> &amp; &lt;tag&gt;", "![x](http://evil.example/a.png) after",
           "Section 103 &quot;quoted&quot;", "<div>a</div><br />b"]
for smp in samples:
    assert ns["clean_answer_text"](smp) == ev.clean_answer_text(smp), repr(smp)
assert "max_tokens=2500" in app_src and ev.QA_MAX_TOKENS == 2500, "app.py no longer asks for max_tokens=2500"
assert re.search(r'"Central" if st\.session_state\.jurisdiction_select\.startswith\("All India"\)', app_src), \
    "the jurisdiction rule in app.py changed"
assert "retrieve_general_law(question_en, law_index, law_chunks, embed_model, jurisdiction_filter=jur)" in app_src
assert "build_general_prompt(question_en, retrieved)" in app_src
assert '"All India (Central law only)"' in app_src and '"Maharashtra"' in app_src
import query_legal_assist as ql
assert ev.PLACEHOLDER_RE.pattern == ql.PLACEHOLDER_RE.pattern and ev.PLACEHOLDER_RE.flags == ql.PLACEHOLDER_RE.flags
for c in CORPUS + [chunk(BNS, "5", "x", "[Omitted.]"), chunk(BNS, "6", "y", "x" * 500),
                   chunk(BNS, "7", "z", "Rep. by s. 3"), chunk(BNS, "8", "w", "no operative text here")]:
    assert ev.is_placeholder(c) == ql.is_repealed_placeholder(c), c["number"]

# ---------------------------------------------------------------------------------------------
# 7) RealPipeline against the real modules (with stand-ins for faiss / the model / Groq)
# ---------------------------------------------------------------------------------------------
import analyze_document as ad

D = 4
ROWS = [(BNS, "103", [0, 0, 1, 0]), (NIA, "138", [1, 0, 0, 0]), (MRC, "15", [0, 1, 0, 0]), (CONST, "21", [0, 0, 0, 1])]
SMALL = [c for c in CORPUS if c["number"] in ("103", "138", "15", "21") and c["chunk_type"] == "statute"]
VECS = np.array([[0, 0, 1, 0], [1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 0, 1]], dtype="float32")
assert [c["number"] for c in SMALL] == ["103", "138", "15", "21"]


class FakeIndex:
    ntotal = 4

    def search(self, qv, k):
        d = ((VECS[None, :, :] - qv[:, None, :]) ** 2).sum(-1)
        ids = np.argsort(d, axis=1)[:, :k]
        return np.take_along_axis(d, ids, 1), ids

    def reconstruct(self, i):
        return VECS[i].copy()


class FakeModel:
    def encode(self, texts, convert_to_numpy=True):
        out = []
        for t in texts:
            t = t.lower()
            v = np.zeros(D, dtype="float32")
            if "cheque" in t:
                v[0] = 1
            if "tenant" in t or "evict" in t:
                v[1] = 1
            if "murder" in t:
                v[2] = 1
            if "zzz" in t:
                v[:] = 5.0                  # far from every stored vector: nothing passes the distance threshold
            out.append(v)
        return np.stack(out)


fake_groq = FakeGroq([RateLimitError("Rate limit reached on tokens per minute (TPM)"), ("Death or life.", 500),
                      ("baseline text", 200), RateLimitError("Rate limit reached: tokens per day (TPD)")])
ad.load_everything = lambda: (FakeIndex(), SMALL, FakeModel(), fake_groq)
slept = []
meter = ev.SleepMeter(sleep_fn=slept.append)
pipe = ev.RealPipeline()
assert pipe.meta()["index_ntotal"] == 4 and pipe.meta()["top_k"] == ql.TOP_K
r = pipe.retrieve("What is the punishment for murder under Section 103 of the Bharatiya Nyaya Sanhita?", CENTRAL)
assert r and r[0]["number"] == "103" and r[0]["match_type"] == "exact_number"
r = pipe.retrieve("A tenant faces eviction, what can the landlord do?", CENTRAL)
assert all(c["jurisdiction"] != "Maharashtra" for c in r), "Central filter must exclude Maharashtra law"
r = pipe.retrieve("A tenant faces eviction, what can the landlord do?", "Maharashtra")
assert any(c["jurisdiction"] == "Maharashtra" for c in r), "a state filter must add that state's law"
rec = {}
q1 = mkq("R1", "direct_lookup", "What is the punishment for murder under Section 103 of the Bharatiya Nyaya Sanhita?")
ev.run_rag(pipe, q1, rec, meter)
assert rec["rag_status"] == "ok" and rec["rag_answer"] == "Death or life." and rec["tokens_rag"] == 500, rec
assert rec["t_llm_wait"] == 8.0, rec                                   # the real ask_llm backed off once (8 s) on the per-minute 429
assert fake_groq.kwargs[-1]["max_tokens"] == 2500 and fake_groq.kwargs[-1]["temperature"] == 0.2
assert rec["retrieved"][0]["number"] == "103" and len(rec["retrieved"][0]["text"]) <= ev.TRIM_CHARS
rec2 = {}
ev.run_baseline(pipe, q1, rec2, meter)
assert rec2["baseline_status"] == "ok" and rec2["baseline_answer"] == "baseline text"
assert fake_groq.kwargs[-1]["messages"][0]["content"].startswith("You are a legal information assistant for Indian law.")
assert "SOURCES" not in fake_groq.kwargs[-1]["messages"][0]["content"] and q1["question"] in fake_groq.kwargs[-1]["messages"][0]["content"]
try:
    ev.run_baseline(pipe, q1, {}, meter)
    raise SystemExit("a per-day limit must stop the run")
except ev.DailyLimitReached:
    pass                                                               # ask_llm does not swallow it
rec3 = {}
ev.run_rag(pipe, mkq("R2", "direct_lookup", "zzz nothing matches this at all"), rec3, meter)
assert rec3["rag_status"] == "no_sources" and rec3["rag_answer"] == ev.NO_SOURCES_MESSAGE and rec3["tokens_rag"] == 0

print("ALL EVALUATE TESTS PASSED")
