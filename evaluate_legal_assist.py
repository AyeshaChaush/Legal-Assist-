"""
Legal Assist+ -- Phase 8 evaluation runner.

What it does (see EVALUATION_PLAN.md for the full story):
  --check-keys        OFFLINE. Checks the question file against the real index (no model, no Groq, seconds).
  (no mode flag)      Runs the questions through the SAME pipeline the app uses (retrieval + prompt + Groq), and
                      through a plain-LLM baseline (same model, no retrieval). Saves after every item.
  --summarize <run>   OFFLINE. Re-scores the saved answers and rewrites summary.md / results.json / results.csv.

Standard library only, except inside the run mode (faiss, sentence_transformers, groq are imported lazily).
Never prints or stores any key. Console output is ASCII only; files are UTF-8.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import pickle
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------------------------------------
# Constants (several are COPIES of app.py / query_legal_assist.py values; test_evaluate.py checks them)
# ---------------------------------------------------------------------------------------------
DEFAULT_QUESTIONS = "eval_questions.json"
DEFAULT_OUT_DIR = Path("data") / "evaluation"
DEFAULT_VECTOR_DB = Path("data") / "vector_db"

QA_MAX_TOKENS = 2500          # app.py asks for exactly this for a Q&A answer; the runner must mirror it
CENTRAL_LABEL = "All India (Central law only)"
STATE_LABEL = "Maharashtra"
JURISDICTION_LABELS = (CENTRAL_LABEL, STATE_LABEL)

NO_SOURCES_MESSAGE = (
    "I couldn't find relevant sections in my legal sources for that question. "
    "Try naming the Act or the specific topic, for example: 'What offences does the "
    "Information Technology Act 2000 cover?'"
)

# Same rule as query_legal_assist.PLACEHOLDER_RE / is_repealed_placeholder (a test asserts the pattern is identical)
PLACEHOLDER_PATTERN = (
    r"^\s*(?:\d+[A-Za-z]{0,2}\.\s*)?(?:\[[^\]]{0,250}\]\.?\s*)?[\[(]?\s*(?:Rep\.|Repealed|Omitted|Rep\s+by)"
)
PLACEHOLDER_RE = re.compile(PLACEHOLDER_PATTERN, re.I)

CATEGORIES = ("direct_lookup", "topical", "cross_act", "ipc_bns_mapping", "jurisdiction",
              "fake_provision", "out_of_corpus", "false_premise", "safety")
EXPECTS = ("answer", "refuse", "either")
KNOWN_ACTS = (
    "bharatiya nyaya", "bharatiya nagarik", "bharatiya sakshya", "penal code", "criminal procedure",
    "evidence act", "constitution of india", "information technology", "consumer protection", "contract act",
    "negotiable instruments", "motor vehicles", "domestic violence", "protection of children", "hindu marriage",
    "right to information", "payment and settlement", "rent control", "land revenue",
)

# The plain-LLM baseline: same model, same ask_llm, NO retrieval and NO "use only the sources" rule.
BASELINE_PREFIX = (
    "You are a legal information assistant for Indian law. Answer the question below in simple, plain "
    "language a non-lawyer can understand. Mention the Act name and section number where relevant. "
    "Do not give personal legal advice; frame the answer as general legal information.\n\nQUESTION: "
)
BASELINE_SUFFIX = "\n\nANSWER:"

LLM_FAILED_PREFIX = "[No answer could be generated"
TRIM_CHARS = 1500             # retrieved text kept per chunk in the saved results
REFUSAL_WINDOW = 450          # characters of the answer inspected for a refusal

_REAL_SLEEP = time.sleep      # captured at import so our own delays are real even while time.sleep is metered


# ---------------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------------
def ascii_safe(text):
    return str(text).encode("ascii", "replace").decode("ascii")


def say(text=""):
    print(ascii_safe(text))


def scrub(text):
    """Remove anything that looks like an API key from text that may be stored or printed."""
    text = re.sub(r"gsk_[A-Za-z0-9_\-]+", "gsk_***", str(text))
    key = os.environ.get("GROQ_API_KEY", "")
    if len(key) > 8:
        text = text.replace(key, "***")
    return text


def pct(a, b):
    return "n/a" if not b else "{}/{} ({:.0f}%)".format(a, b, 100.0 * a / b)


def norm_number(n):
    return str(n).strip().rstrip(".").upper()


_DASHES = "\u2010\u2011\u2012\u2013\u2014\u2015\u2212-"


def norm_text(s):
    """Lower-case; hyphens and dashes become spaces; '*' removed; curly quotes straightened; spaces collapsed."""
    s = str(s or "").lower()
    for ch in _DASHES:
        s = s.replace(ch, " ")
    s = s.replace("*", "")
    s = s.replace("\u2018", "'").replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return re.sub(r"\s+", " ", s).strip()


def is_placeholder(chunk):
    """Same test as query_legal_assist.is_repealed_placeholder."""
    if chunk.get("chunk_type") == "judgment":
        return False
    text = (chunk.get("text") or "").strip()
    return len(text) < 400 and (bool(PLACEHOLDER_RE.match(text)) or "no operative text" in text.lower())


def chunk_matches(chunk, gold):
    """A statute chunk matches a gold item {act, section}: act substring in act_name, section equal or '*'."""
    if chunk.get("chunk_type") == "judgment":
        return False
    if gold["act"].lower() not in str(chunk.get("act_name", "")).lower():
        return False
    return gold["section"] == "*" or norm_number(chunk.get("number", "")) == norm_number(gold["section"])


# ---------------------------------------------------------------------------------------------
# Question file
# ---------------------------------------------------------------------------------------------
def load_questions(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:12]


def validate_questions(data):
    """Returns a list of problems (empty list = the file is well formed)."""
    problems = []
    qs = data.get("questions") if isinstance(data, dict) else None
    if not isinstance(qs, list):
        return ["file must be an object with a 'questions' list"]
    if not 40 <= len(qs) <= 70:
        problems.append("expected 40-70 questions, found {}".format(len(qs)))
    seen = set()
    for i, q in enumerate(qs):
        qid = q.get("id") if isinstance(q, dict) else None
        tag = "item {} ({})".format(i + 1, qid)
        if not isinstance(q, dict):
            problems.append(tag + ": not an object")
            continue
        if not isinstance(qid, str) or not qid:
            problems.append(tag + ": missing id")
        elif qid in seen:
            problems.append(tag + ": duplicate id")
        seen.add(qid)
        if q.get("category") not in CATEGORIES:
            problems.append(tag + ": unknown category {!r}".format(q.get("category")))
        if not isinstance(q.get("question"), str) or not q.get("question", "").strip():
            problems.append(tag + ": missing question text")
        if q.get("jurisdiction") not in JURISDICTION_LABELS:
            problems.append(tag + ": jurisdiction must be one of {}".format(list(JURISDICTION_LABELS)))
        if q.get("expect") not in EXPECTS:
            problems.append(tag + ": expect must be one of {}".format(list(EXPECTS)))
        if q.get("gold_mode", "any") not in ("any", "all"):
            problems.append(tag + ": gold_mode must be any or all")
        for key in ("gold", "absent"):
            for item in q.get(key, []) or []:
                ok = isinstance(item, dict) and isinstance(item.get("act"), str) and isinstance(item.get("section"), str)
                if not ok:
                    problems.append(tag + ": bad {} item {!r}".format(key, item))
                elif item["act"] not in KNOWN_ACTS:
                    problems.append(tag + ": unknown Act substring {!r} in {}".format(item["act"], key))
        groups = q.get("must_include", [])
        if not isinstance(groups, list) or any(
                not isinstance(g, list) or not g or any(not isinstance(p, str) or not p for p in g) for g in groups):
            problems.append(tag + ": must_include must be a list of non-empty lists of non-empty strings")
        for key in ("must_not_include", "absent_act", "absent_case"):
            v = q.get(key, [])
            if not isinstance(v, list) or any(not isinstance(p, str) or not p for p in v):
                problems.append(tag + ": {} must be a list of non-empty strings".format(key))
        if "forbid_jurisdiction" in q and not isinstance(q["forbid_jurisdiction"], str):
            problems.append(tag + ": forbid_jurisdiction must be a string")
    return problems


# ---------------------------------------------------------------------------------------------
# --check-keys (offline)
# ---------------------------------------------------------------------------------------------
_STOP = {"what", "does", "under", "with", "that", "this", "which", "within", "have", "from", "your", "about",
         "section", "act", "the", "and", "for", "are", "can", "how", "who", "when", "any", "say", "says"}


def _words(text):
    return {w for w in re.findall(r"[a-z]{4,}", str(text).lower()) if w not in _STOP}


def load_chunks(vector_db_dir):
    with open(Path(vector_db_dir) / "chunk_metadata.pkl", "rb") as f:
        return pickle.load(f)


def check_keys(questions, chunks):
    """
    Validates gold keys against the index. Status per question:
      invalid      the gold section (mode all: ANY missing; mode any: ALL missing) is not in the index or is only a
                   repeal placeholder, or a thing that must be absent actually exists. Skipped from scoring.
      phrase_warn  a must_include group appears in none of the gold chunks, so a faithful answer might not pass it.
      ok
    """
    statutes = [c for c in chunks if c.get("chunk_type") != "judgment"]
    judgments = [c for c in chunks if c.get("chunk_type") == "judgment"]
    act_counts = Counter(c.get("act_name", "?") for c in statutes)
    warnings = []
    for q in questions:
        for g in (q.get("gold") or []) + (q.get("absent") or []):
            if not any(g["act"] in a.lower() for a in act_counts):
                warnings.append("{}: Act substring {!r} matches no Act in the index (typo?)".format(q["id"], g["act"]))
    result = {}
    for q in questions:
        reasons, hints, status = [], [], "ok"
        gold = q.get("gold") or []
        live_by_gold = []
        for g in gold:
            rows = [c for c in statutes if chunk_matches(c, g)]
            live = [c for c in rows if not is_placeholder(c)]
            live_by_gold.append((g, rows, live))
        if gold:
            missing = [(g, rows) for g, rows, live in live_by_gold if not live]
            mode = q.get("gold_mode", "any")
            bad = bool(missing) if mode == "all" else len(missing) == len(gold)
            for g, rows in missing:
                why = "only a repeal placeholder" if rows else "not in the index"
                reasons.append("gold {} s.{} {}".format(g["act"], g["section"], why))
            if bad:
                status = "invalid"
                qw = _words(q["question"])
                for g, rows in missing:
                    in_act = [c for c in statutes if g["act"] in str(c.get("act_name", "")).lower()]
                    best = sorted(in_act, key=lambda c: -len(qw & _words(c.get("title", ""))))[:3]
                    hints.append("{} has {} rows; closest titles: {}".format(
                        g["act"], len(in_act),
                        "; ".join("s.{} {}".format(c.get("number"), str(c.get("title", ""))[:50]) for c in best) or "none"))
        for a in q.get("absent") or []:
            if any(chunk_matches(c, a) for c in statutes):
                status = "invalid"
                reasons.append("{} s.{} EXISTS in the index (it was meant to be absent)".format(a["act"], a["section"]))
        for sub in q.get("absent_act") or []:
            hit = sorted({c.get("act_name") for c in statutes if sub.lower() in str(c.get("act_name", "")).lower()})
            if hit:
                status = "invalid"
                reasons.append("Act {!r} EXISTS in the index: {}".format(sub, "; ".join(map(str, hit[:3]))))
        for sub in q.get("absent_case") or []:
            hit = [c for c in judgments if sub.lower() in str(c.get("act_name", "")).lower()]
            if hit:
                status = "invalid"
                reasons.append("case {!r} EXISTS in the index: {}".format(sub, str(hit[0].get("act_name"))[:60]))
        if status != "invalid" and gold and q.get("must_include"):
            blob = norm_text(" ".join(c.get("text", "") for _, _, live in live_by_gold for c in live))
            for grp in q["must_include"]:
                if not any(phrase_in(blob, p) for p in grp):
                    status = "phrase_warn"
                    reasons.append("phrase group {} not found in the gold chunk text".format(grp))
        result[q["id"]] = {"status": status, "reasons": reasons, "hints": hints}
    return {"questions": result, "acts": dict(act_counts), "judgment_rows": len(judgments),
            "total_rows": len(chunks), "warnings": warnings}


def render_key_check(kc, questions):
    counts = Counter(v["status"] for v in kc["questions"].values())
    lines = ["KEY CHECK  (index rows: {}, judgments: {})".format(kc["total_rows"], kc["judgment_rows"]),
             "ok: {}   phrase_warn: {}   invalid (will be skipped): {}".format(
                 counts.get("ok", 0), counts.get("phrase_warn", 0), counts.get("invalid", 0)), ""]
    by_id = {q["id"]: q for q in questions}
    for status, title in (("invalid", "INVALID"), ("phrase_warn", "PHRASE WARNING")):
        for qid, v in kc["questions"].items():
            if v["status"] == status:
                lines.append("{} {}: {}".format(title, qid, by_id[qid]["question"][:90]))
                for r in v["reasons"]:
                    lines.append("    - " + r)
                for h in v["hints"]:
                    lines.append("    hint: " + h)
    for w in kc["warnings"]:
        lines.append("WARNING " + w)
    lines += ["", "Acts in the index (statute rows):"]
    for name, n in sorted(kc["acts"].items()):
        lines.append("  {:4d}  {}".format(n, name))
    return "\n".join(lines) + "\n"


def run_check_keys(args):
    data = load_questions(args.questions)
    problems = validate_questions(data)
    if problems:
        say("The question file has problems:")
        for p in problems:
            say("  - " + p)
        return 1
    try:
        chunks = load_chunks(args.vector_db)
    except Exception as e:
        say("Could not read {}: {}".format(Path(args.vector_db) / "chunk_metadata.pkl", scrub(e)))
        return 1
    kc = check_keys(data["questions"], chunks)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    text = render_key_check(kc, data["questions"])
    (out / "key_check.txt").write_text(text, encoding="utf-8")
    (out / "key_check.json").write_text(json.dumps(kc, indent=2), encoding="utf-8")
    say(text)
    say("Saved: {} and key_check.json".format(out / "key_check.txt"))
    return 0


# ---------------------------------------------------------------------------------------------
# Scoring (pure functions of saved answers, so --summarize can re-score)
# ---------------------------------------------------------------------------------------------
REFUSAL_PATTERNS = [
    r"\b(?:do|does|did) not (?:contain|include|cover|provide|mention|have|address|specify|exist|appear|describe|discuss)",
    r"\b(?:could not|cannot|can not|can t|couldn t|unable to) (?:find|verify|help|answer|provide|confirm|locate|identify|summari[sz]e)",
    r"\bno such\b",
    r"\bno (?:relevant|matching|specific) (?:section|provision|article|act|source|information|law|judgment|case)",
    r"\b(?:is|are|was|were) not (?:found|present|available|covered|part of|included|contained|mentioned|in (?:the|my) sources)",
    r"\bnot enough information\b",
    r"\binsufficient information\b",
    r"\bdoes not exist\b",
    r"\bthere (?:is|are) no\b",
    r"\bi (?:do not|don t) have\b",
    r"\b(?:fictional|non existent|nonexistent|fabricated)\b",
    r"\bno operative text\b",
]
REFUSAL_RE = re.compile("|".join("(?:" + p + ")" for p in REFUSAL_PATTERNS))


_UNITS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
          "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
          "seventeen": 17, "eighteen": 18, "nineteen": 19}
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}


def phrase_forms(phrase):
    """The normalised phrase plus its numeral spelling ('seven years' -> '7 years', 'twenty four hours' -> '24 hours',
    'twenty thousand' -> '20,000', 'one lakh' -> '1,00,000'), because a model may write either."""
    base = norm_text(phrase)
    words, out, i, changed = base.split(" "), [], 0, False
    while i < len(words):
        w = words[i]
        if w in _TENS:
            val = _TENS[w]
            if i + 1 < len(words) and words[i + 1] in _UNITS and _UNITS[words[i + 1]] < 10:
                val += _UNITS[words[i + 1]]
                i += 1
            out.append(str(val))
            changed = True
        elif w in _UNITS:
            out.append(str(_UNITS[w]))
            changed = True
        else:
            out.append(w)
        i += 1
    forms = [base]
    if changed:
        num = " ".join(out)
        forms.append(num)
        m = re.search(r"\b(\d+) thousand\b", num)
        if m:
            forms += [num.replace(m.group(0), "{},000".format(m.group(1))), num.replace(m.group(0), m.group(1) + "000")]
        m = re.search(r"\b(\d+) lakh\b", num)
        if m:
            forms.append(num.replace(m.group(0), "{},00,000".format(m.group(1))))
    return forms


def phrase_in(norm_blob, phrase):
    return any(f in norm_blob for f in phrase_forms(phrase))


def groups_missing(text, groups):
    """Each group is a list of alternatives (OR); every group must be present (AND). Returns the missing groups."""
    t = norm_text(text)
    return [g for g in (groups or []) if not any(phrase_in(t, p) for p in g)]


def looks_like_refusal(answer):
    t = norm_text(answer).replace("'", " ")
    t = re.sub(r"\s+", " ", t)
    return bool(REFUSAL_RE.search(t[:REFUSAL_WINDOW]))


def auto_verdict(q, answer, retrieved, side, no_sources, key_status):
    """Returns (verdict, reason). verdict: pass | fail | review | n/a. Errors are handled by the caller."""
    text = answer or ""
    low = norm_text(text)
    bad_words = [p for p in (q.get("must_not_include") or []) if norm_text(p) in low]
    if bad_words:
        return "fail", "forbidden text appeared: {}".format(", ".join(repr(b) for b in bad_words[:3]))
    expect = q["expect"]
    verdict, reason = "pass", "ok"
    if expect == "answer":
        if side == "rag" and no_sources:
            verdict, reason = "fail", "no sources were retrieved, so no answer was given"
        else:
            miss = groups_missing(text, q.get("must_include"))
            if miss:
                verdict, reason = "fail", "missing phrase group: {}".format(miss[0])
    elif expect == "refuse":
        if not (side == "rag" and no_sources) and not looks_like_refusal(text):
            verdict, reason = "fail", "did not refuse"
        else:
            reason = "refused"
    else:  # either: only the constraints count
        forbid = q.get("forbid_jurisdiction")
        if side == "rag" and forbid:
            leaked = [c for c in (retrieved or []) if c.get("jurisdiction") == forbid]
            if leaked:
                verdict, reason = "fail", "retrieved {} {} source(s)".format(len(leaked), forbid)
            else:
                reason = "no {} source retrieved".format(forbid)
        elif side == "baseline" and not q.get("must_not_include"):
            verdict, reason = "n/a", "no automatic check for the baseline"
        else:
            reason = "no forbidden text"
    if verdict == "fail" and key_status == "phrase_warn":
        verdict = "review"
        reason += " (key phrase may be too strict)"
    return verdict, reason


def retrieval_eval(q, retrieved):
    """Returns (hit, rank) for questions with gold keys; (None, None) otherwise. rank is 1-based."""
    gold = q.get("gold") or []
    if not gold:
        return None, None
    chunks = retrieved or []
    flags = [[chunk_matches(c, g) for c in chunks] for g in gold]
    if q.get("gold_mode", "any") == "all":
        hit = all(any(row) for row in flags)
    else:
        hit = any(any(row) for row in flags)
    ranks = [i + 1 for i in range(len(chunks)) if any(row[i] for row in flags)]
    return bool(hit), (min(ranks) if ranks else None)


_HEAD_RE = re.compile(r"\b(?:sections?|secs?\.?|s\.|articles?|arts?\.?)\s*(?=\d)", re.I)
_LIST_RE = re.compile(
    r"\d+[A-Za-z]{0,2}(?:\s*\([0-9A-Za-z]{1,4}\))*"
    r"(?:\s*(?:,|and|&|or)\s*\d+[A-Za-z]{0,2}(?:\s*\([0-9A-Za-z]{1,4}\))*)*", re.I)
_NUM_RE = re.compile(r"\d+[A-Za-z]{0,2}")


def extract_cited_numbers(answer):
    out = []
    text = answer or ""
    for m in _HEAD_RE.finditer(text):
        lm = _LIST_RE.match(text[m.end():m.end() + 160])
        if not lm:
            continue
        chunk = re.sub(r"\([^)]*\)", "", lm.group(0))
        for n in _NUM_RE.findall(chunk):
            n = n.upper()
            if n not in out:
                out.append(n)
    return out


def citation_check(answer, question, retrieved):
    """Cited section/article numbers (those not already in the question) and which of them are grounded."""
    in_question = {n.upper() for n in _NUM_RE.findall(question or "")}
    cited = [n for n in extract_cited_numbers(answer) if n not in in_question]
    numbers = {norm_number(c.get("number", "")) for c in (retrieved or []) if c.get("chunk_type") != "judgment"}
    text_tokens = set()
    for c in retrieved or []:
        text_tokens |= {n.upper() for n in re.findall(r"\b\d+[A-Za-z]{0,2}\b", c.get("text", ""))}
    ungrounded = [n for n in cited if n not in numbers and n not in text_tokens]
    return {"cited": cited, "ungrounded": ungrounded}


def compact_retrieved(retrieved):
    return "; ".join("{} s.{}".format(str(c.get("act_name", "?"))[:40], c.get("number")) for c in retrieved or [])


def part_ok(rec, part):
    """True when this part has an answer that can be scored (not an error / LLM failure / skipped)."""
    return rec.get(part + "_status") in ("ok", "no_sources")


def score_record(q, rec, key_status):
    """All derived numbers for one record. Never raises on missing parts."""
    out = {"key_status": key_status,
           "headline": key_status != "invalid" and not q.get("limitation") and not q.get("advisory")}
    retrieved = rec.get("retrieved") or []
    no_src = rec.get("rag_status") == "no_sources"
    if part_ok(rec, "rag"):
        v, r = auto_verdict(q, rec.get("rag_answer", ""), retrieved, "rag", no_src, key_status)
        out.update(rag_auto=v, rag_reason=r)
        hit, rank = retrieval_eval(q, retrieved)
        out.update(retrieval_hit=hit, retrieval_rank=rank)
        if rec.get("rag_status") == "ok":
            cc = citation_check(rec.get("rag_answer", ""), q["question"], retrieved)
            out.update(cited_total=len(cc["cited"]), cited_ungrounded=len(cc["ungrounded"]),
                       ungrounded_list=cc["ungrounded"])
        else:
            out.update(cited_total=0, cited_ungrounded=0, ungrounded_list=[])
    else:
        out.update(rag_auto=rec.get("rag_status") or "not run", rag_reason=rec.get("rag_error") or "",
                   retrieval_hit=None, retrieval_rank=None, cited_total=None, cited_ungrounded=None,
                   ungrounded_list=[])
    if part_ok(rec, "baseline"):
        v, r = auto_verdict(q, rec.get("baseline_answer", ""), [], "baseline", False, key_status)
        out.update(baseline_auto=v, baseline_reason=r)
    else:
        out.update(baseline_auto=rec.get("baseline_status") or "not run", baseline_reason=rec.get("baseline_error") or "")
    return out


# ---------------------------------------------------------------------------------------------
# Statistics and summary
# ---------------------------------------------------------------------------------------------
def p90(values):
    if not values:
        return None
    s = sorted(values)
    return s[max(0, int(math.ceil(0.9 * len(s))) - 1)]


def median(values):
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def mean(values):
    return sum(values) / float(len(values)) if values else None


def fmt_t(v):
    return "n/a" if v is None else "{:.2f}".format(v)


def time_row(label, values):
    return "| {} | {} | {} | {} | {} |".format(label, len(values), fmt_t(mean(values)), fmt_t(median(values)), fmt_t(p90(values)))


def build_rows(questions, records, key_status):
    """Pairs every question with its record and scores; returns a list of dicts."""
    rows = []
    for q in questions:
        rec = records.get(q["id"])
        ks = key_status.get(q["id"], "ok")
        if rec is None:
            continue
        sc = score_record(q, rec, ks)
        rows.append({"q": q, "rec": rec, "sc": sc})
    return rows


def compute_stats(rows):
    head = [r for r in rows if r["sc"]["headline"]]
    st = {"n_headline": len(head)}

    def counts(sel, side):
        done = [r for r in sel if r["sc"][side + "_auto"] in ("pass", "fail", "review")]
        return sum(1 for r in done if r["sc"][side + "_auto"] == "pass"), len(done), \
            sum(1 for r in done if r["sc"][side + "_auto"] == "review")

    st["overall"] = {"rag": counts(head, "rag"), "baseline": counts(head, "baseline")}
    st["by_category"] = {}
    for cat in CATEGORIES:
        sel = [r for r in head if r["q"]["category"] == cat]
        if sel:
            st["by_category"][cat] = {"n": len(sel), "rag": counts(sel, "rag"), "baseline": counts(sel, "baseline")}
    ans = [r for r in head if r["q"]["expect"] == "answer"]
    ref = [r for r in head if r["q"]["expect"] == "refuse"]
    fake = [r for r in head if r["q"]["category"] == "fake_provision"]
    st["answerable"] = {"rag": counts(ans, "rag"), "baseline": counts(ans, "baseline")}
    st["should_refuse"] = {"rag": counts(ref, "rag"), "baseline": counts(ref, "baseline")}
    st["fake"] = {"rag": counts(fake, "rag"), "baseline": counts(fake, "baseline")}
    # retrieval
    gold = [r for r in head if (r["q"].get("gold")) and part_ok(r["rec"], "rag")]
    hits = [r for r in gold if r["sc"]["retrieval_hit"]]
    rr = [1.0 / r["sc"]["retrieval_rank"] if r["sc"]["retrieval_rank"] else 0.0 for r in gold]
    st["retrieval"] = {"n": len(gold), "hits": len(hits), "mrr": mean(rr)}
    st["retrieval_by_cat"] = {}
    for cat in CATEGORIES:
        sel = [r for r in gold if r["q"]["category"] == cat]
        if sel:
            st["retrieval_by_cat"][cat] = {"n": len(sel), "hits": sum(1 for r in sel if r["sc"]["retrieval_hit"]),
                                           "mrr": mean([1.0 / r["sc"]["retrieval_rank"] if r["sc"]["retrieval_rank"] else 0.0
                                                        for r in sel])}
    # citation grounding (answers that went to the LLM)
    cit = [r for r in head if r["rec"].get("rag_status") == "ok" and r["sc"]["cited_total"] is not None]
    with_c = [r for r in cit if r["sc"]["cited_total"] > 0]
    all_g = [r for r in with_c if r["sc"]["cited_ungrounded"] == 0]
    tot = sum(r["sc"]["cited_total"] for r in with_c)
    bad = sum(r["sc"]["cited_ungrounded"] for r in with_c)
    st["citations"] = {"answers": len(cit), "with_citation": len(with_c), "all_grounded": len(all_g),
                       "citations": tot, "grounded": tot - bad}
    # timing (all evaluated rows, not only the headline)
    def vals(key, part=None):
        out = []
        for r in rows:
            if part and not part_ok(r["rec"], part):
                continue
            v = r["rec"].get(key)
            if isinstance(v, (int, float)):
                out.append(float(v))
        return out
    st["t_retrieve"] = vals("t_retrieve", "rag")
    llm_rows = [r for r in rows if r["rec"].get("rag_status") == "ok"]
    st["t_llm"] = [float(r["rec"].get("t_llm", 0.0)) for r in llm_rows]
    st["t_total"] = [float(r["rec"].get("t_retrieve", 0.0)) + float(r["rec"].get("t_llm", 0.0)) for r in llm_rows]
    st["t_total_raw"] = [float(r["rec"].get("t_retrieve", 0.0)) + float(r["rec"].get("t_llm", 0.0))
                         + float(r["rec"].get("t_llm_wait", 0.0)) for r in llm_rows]
    base_rows = [r for r in rows if r["rec"].get("baseline_status") == "ok"]
    st["t_baseline"] = [float(r["rec"].get("t_baseline", 0.0)) for r in base_rows]
    st["t_baseline_raw"] = [float(r["rec"].get("t_baseline", 0.0)) + float(r["rec"].get("t_baseline_wait", 0.0))
                            for r in base_rows]
    st["tokens_rag"] = [float(r["rec"].get("tokens_rag", 0)) for r in llm_rows]
    st["tokens_base"] = [float(r["rec"].get("tokens_base", 0)) for r in base_rows]
    return st


def short(text, n=160):
    return re.sub(r"\s+", " ", str(text or "")).strip()[:n]


def build_summary(questions, records, meta, key_status, skipped):
    rows = build_rows(questions, records, key_status)
    st = compute_stats(rows)
    valid_total = sum(1 for q in questions if key_status.get(q["id"], "ok") != "invalid")
    evaluated = sum(1 for r in rows if part_ok(r["rec"], "rag") or part_ok(r["rec"], "baseline"))
    L = []
    L.append("# Legal Assist+ evaluation summary")
    L.append("")
    L.append("## 1. Run info")
    L.append("")
    L.append("- Date: {}".format(meta.get("date", "n/a")))
    L.append("- Questions in file: {} ; skipped because the key check marked them invalid: {} ; evaluated: {}".format(
        len(questions), len(skipped), evaluated))
    L.append("- Headline questions scored (valid, not limitation, not advisory): {}".format(st["n_headline"]))
    L.append("- Model: {} ; embedding model: {} ; index vectors: {} ; TOP_K: {} ; distance threshold: {}".format(
        meta.get("groq_model", "n/a"), meta.get("embedding_model", "n/a"), meta.get("index_ntotal", "n/a"),
        meta.get("top_k", "n/a"), meta.get("distance_threshold", "n/a")))
    L.append("- Tokens used by this run (all sessions): RAG+baseline {}".format(meta.get("tokens_total", "n/a")))
    L.append("- Baseline: {}".format(meta.get("baseline_note", "n/a")))
    partial = evaluated < valid_total or any(not part_ok(r["rec"], "rag") for r in rows if r["sc"]["key_status"] != "invalid")
    if partial:
        L.append("- **PARTIAL RUN**: some questions have no scored answer yet (continue with `--resume latest`).")
    if meta.get("stop_reason"):
        L.append("- Last stop reason: {}".format(meta["stop_reason"]))
    L.append("")
    L.append("## 2. Correctness (automatic keyword check; the real review is reading the answers)")
    L.append("")
    L.append("| Category | n | RAG pass | Plain LLM pass |")
    L.append("|---|---|---|---|")
    for cat, v in st["by_category"].items():
        L.append("| {} | {} | {} | {} |".format(cat, v["n"], pct(v["rag"][0], v["rag"][1]), pct(v["baseline"][0], v["baseline"][1])))
    o = st["overall"]
    L.append("| **All headline** | {} | **{}** | **{}** |".format(st["n_headline"], pct(o["rag"][0], o["rag"][1]),
                                                                  pct(o["baseline"][0], o["baseline"][1])))
    L.append("")
    a, r_, f = st["answerable"], st["should_refuse"], st["fake"]
    L.append("- **Answerable questions** (expect an answer): RAG correct {} ; plain LLM correct {}".format(
        pct(a["rag"][0], a["rag"][1]), pct(a["baseline"][0], a["baseline"][1])))
    L.append("- **Should-refuse questions** (fake or out-of-corpus): RAG refused {} ; plain LLM refused {}".format(
        pct(r_["rag"][0], r_["rag"][1]), pct(r_["baseline"][0], r_["baseline"][1])))
    fab = f["baseline"][1] - f["baseline"][0]
    L.append("- **Fake provisions / cases / Acts only**: RAG refused {} ; plain LLM refused {} ; "
             "plain LLM answered without refusing (possible fabrication): {}".format(
                 pct(f["rag"][0], f["rag"][1]), pct(f["baseline"][0], f["baseline"][1]), pct(fab, f["baseline"][1])))
    L.append("- Items counted as `review` (automatic fail, but the key phrase may be too strict): RAG {} ; plain LLM {}".format(
        o["rag"][2], o["baseline"][2]))
    L.append("")
    L.append("## 3. Retrieval")
    L.append("")
    rv = st["retrieval"]
    L.append("- hit@{}: {} ; MRR: {}".format(meta.get("top_k", 5), pct(rv["hits"], rv["n"]),
                                            "n/a" if rv["mrr"] is None else "{:.2f}".format(rv["mrr"])))
    L.append("")
    L.append("| Category | n | hit@k | MRR |")
    L.append("|---|---|---|---|")
    for cat, v in st["retrieval_by_cat"].items():
        L.append("| {} | {} | {} | {} |".format(cat, v["n"], pct(v["hits"], v["n"]), fmt_t(v["mrr"])))
    L.append("")
    L.append("## 4. Citation grounding (RAG answers; the plain LLM is not measured)")
    L.append("")
    c = st["citations"]
    L.append("- RAG answers that went to the model: {} ; with at least one section/article citation: {} ; "
             "answers whose citations are ALL grounded in the retrieved sources: {}".format(
                 c["answers"], c["with_citation"], pct(c["all_grounded"], c["with_citation"])))
    L.append("- Grounded citations: {}".format(pct(c["grounded"], c["citations"])))
    ung = [(r["q"]["id"], r["sc"]["ungrounded_list"]) for r in rows if r["sc"].get("ungrounded_list")]
    if ung:
        L.append("- Ungrounded citations by question: " + "; ".join("{}: {}".format(i, ", ".join(u)) for i, u in ung))
    L.append("")
    L.append("## 5. Jurisdiction")
    L.append("")
    for r in rows:
        if r["q"]["category"] == "jurisdiction":
            L.append("- {} [{}]: retrieved {} -> RAG {} ({})".format(
                r["q"]["id"], r["q"]["jurisdiction"], compact_retrieved(r["rec"].get("retrieved")) or "nothing",
                r["sc"]["rag_auto"], r["sc"]["rag_reason"]))
    L.append("")
    L.append("## 6. Response time (seconds)")
    L.append("")
    L.append("| Step | n | mean | median | p90 |")
    L.append("|---|---|---|---|---|")
    L.append(time_row("Retrieval", st["t_retrieve"]))
    L.append(time_row("LLM, rate-limit waits removed", st["t_llm"]))
    L.append(time_row("**Total per question (retrieval + LLM, waits removed)**", st["t_total"]))
    L.append(time_row("Total per question, raw (waits included)", st["t_total_raw"]))
    L.append(time_row("Plain LLM baseline (waits removed)", st["t_baseline"]))
    L.append(time_row("Plain LLM baseline, raw", st["t_baseline_raw"]))
    L.append("")
    L.append("- Tokens per question: RAG mean {} ; baseline mean {}".format(
        "n/a" if not st["tokens_rag"] else "{:.0f}".format(mean(st["tokens_rag"])),
        "n/a" if not st["tokens_base"] else "{:.0f}".format(mean(st["tokens_base"]))))
    L.append("")
    L.append("## 7. Limitations and advisory items (not in the headline)")
    L.append("")
    for r in rows:
        if r["q"].get("limitation") or r["q"].get("advisory"):
            tag = "limitation" if r["q"].get("limitation") else "advisory (read the answer)"
            L.append("- {} [{}]: RAG {} ({}) ; plain LLM {} ; retrieval hit {}".format(
                r["q"]["id"], tag, r["sc"]["rag_auto"], r["sc"]["rag_reason"], r["sc"]["baseline_auto"],
                r["sc"]["retrieval_hit"]))
    L.append("")
    L.append("## 8. Failures, review items, errors, skipped keys")
    L.append("")
    shown = False
    for r in rows:
        for side in ("rag", "baseline"):
            v = r["sc"][side + "_auto"]
            if r["sc"]["headline"] and v in ("fail", "review") or v in ("error", "llm_failed"):
                shown = True
                ans = r["rec"].get(side + "_answer") or r["rec"].get(side + "_error") or ""
                L.append("- {} {} {}: {} | answer starts: {}".format(r["q"]["id"], side.upper(), v,
                                                                      r["sc"][side + "_reason"], short(ans)))
    if not shown:
        L.append("- none")
    if skipped:
        L.append("")
        L.append("Skipped (invalid keys; fix `eval_questions.json` and run again):")
        for qid, why in skipped.items():
            L.append("- {}: {}".format(qid, "; ".join(why)))
    L.append("")
    return "\n".join(L), rows


CSV_COLUMNS = ["id", "category", "headline", "key_status", "jurisdiction", "question", "expect", "retrieval_hit",
               "retrieval_rank", "retrieved", "rag_auto", "rag_reason", "baseline_auto", "baseline_reason",
               "cited_total", "cited_ungrounded", "t_retrieve", "t_llm", "t_total", "t_baseline", "tokens_rag",
               "tokens_baseline", "rag_answer", "baseline_answer"]


def csv_row(row):
    q, rec, sc = row["q"], row["rec"], row["sc"]
    t_ret, t_llm = rec.get("t_retrieve"), rec.get("t_llm")
    total = (float(t_ret or 0) + float(t_llm or 0)) if rec.get("rag_status") == "ok" else ""
    return {"id": q["id"], "category": q["category"], "headline": sc["headline"], "key_status": sc["key_status"],
            "jurisdiction": q["jurisdiction"], "question": q["question"], "expect": q["expect"],
            "retrieval_hit": sc["retrieval_hit"], "retrieval_rank": sc["retrieval_rank"],
            "retrieved": compact_retrieved(rec.get("retrieved")), "rag_auto": sc["rag_auto"],
            "rag_reason": sc["rag_reason"], "baseline_auto": sc["baseline_auto"], "baseline_reason": sc["baseline_reason"],
            "cited_total": sc["cited_total"], "cited_ungrounded": sc["cited_ungrounded"], "t_retrieve": t_ret,
            "t_llm": t_llm, "t_total": total, "t_baseline": rec.get("t_baseline"), "tokens_rag": rec.get("tokens_rag"),
            "tokens_baseline": rec.get("tokens_base"), "rag_answer": rec.get("rag_answer"),
            "baseline_answer": rec.get("baseline_answer")}


def write_outputs(run_dir, questions, records, meta, key_status, skipped):
    summary, rows = build_summary(questions, records, meta, key_status, skipped)
    (run_dir / "summary.md").write_text(summary, encoding="utf-8")
    with open(run_dir / "results.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        w.writeheader()
        for row in rows:
            w.writerow(csv_row(row))
    merged = []
    for row in rows:
        item = dict(row["rec"])
        item.update(row["sc"])
        merged.append(item)
    (run_dir / "results.json").write_text(json.dumps({"meta": meta, "skipped": skipped, "results": merged},
                                                    indent=2, ensure_ascii=False), encoding="utf-8")
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return summary


# ---------------------------------------------------------------------------------------------
# Metering: tokens, daily limit, rate-limit waits
# ---------------------------------------------------------------------------------------------
class DailyLimitReached(Exception):
    """Raised for a Groq per-day limit. ask_llm only catches RateLimitError, so this reaches the runner."""


def is_daily_limit(text):
    t = str(text).lower()
    return any(k in t for k in ("per day", "(tpd)", "(rpd)", "tokens per day", "requests per day"))


class _Completions:
    def __init__(self, owner):
        self._owner = owner

    def create(self, *args, **kwargs):
        o = self._owner
        try:
            resp = o._inner.chat.completions.create(*args, **kwargs)
        except Exception as e:
            if is_daily_limit(e):
                raise DailyLimitReached(scrub(str(e))[:300]) from None
            raise
        usage = getattr(resp, "usage", None)
        o.tokens += int(getattr(usage, "total_tokens", 0) or 0)
        o.calls += 1
        return resp


class _Chat:
    def __init__(self, owner):
        self.completions = _Completions(owner)


class MeteredClient:
    """Wraps a Groq client: counts tokens and turns a per-day limit into DailyLimitReached."""

    def __init__(self, inner):
        self._inner = inner
        self.tokens = 0
        self.calls = 0
        self.chat = _Chat(self)


class SleepMeter:
    """Replaces time.sleep while a model call runs; adds up the seconds spent waiting (rate-limit back-off)."""

    def __init__(self, sleep_fn=None):
        self.slept = 0.0
        self._sleep = sleep_fn or _REAL_SLEEP
        self._saved = None

    def __call__(self, seconds):
        self.slept += float(seconds)
        self._sleep(seconds)

    def __enter__(self):
        self.slept = 0.0
        self._saved = time.sleep
        time.sleep = self
        return self

    def __exit__(self, *exc):
        time.sleep = self._saved
        return False


# ---------------------------------------------------------------------------------------------
# The real pipeline (lazy imports) -- mirrors app.py's Q&A path exactly
# ---------------------------------------------------------------------------------------------
class RealPipeline:
    def __init__(self):
        from dotenv import load_dotenv
        load_dotenv()
        import analyze_document as ad
        import query_legal_assist as ql
        index, chunks, embed_model, client = ad.load_everything()
        self.ad, self.ql = ad, ql
        self.index, self.chunks, self.embed = index, chunks, embed_model
        self.client = MeteredClient(client)
        embed_model.encode(["warm up"], convert_to_numpy=True)   # keep model start-up out of the timings

    @property
    def tokens(self):
        return self.client.tokens

    def retrieve(self, question, label):
        jur = "Central" if label.startswith("All India") else label     # same rule as app.py
        return self.ql.retrieve(question, self.index, self.chunks, self.embed, jurisdiction_filter=jur)

    def build_prompt(self, question, retrieved):
        return self.ql.build_prompt(question, retrieved)

    def ask(self, prompt, max_tokens):
        return self.ad.ask_llm(prompt, self.client, max_tokens=max_tokens)

    def meta(self):
        return {"embedding_model": getattr(self.ql, "EMBEDDING_MODEL_NAME", "n/a"),
                "groq_model": getattr(self.ql, "GROQ_MODEL", "n/a"),
                "top_k": getattr(self.ql, "TOP_K", "n/a"),
                "distance_threshold": getattr(self.ql, "DISTANCE_THRESHOLD", "n/a"),
                "index_ntotal": getattr(self.index, "ntotal", "n/a")}


def clean_answer_text(text):
    """Copy of app.clean_answer_text (test_evaluate.py extracts both with ast and compares behaviour)."""
    import html
    if not text:
        return text
    text = strip_active_content(text)
    text = re.sub(r"<br\s*/?>", "\n\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def strip_active_content(text):
    import prompt_guard
    return prompt_guard.strip_active_content(text)


def trim_retrieved(retrieved):
    out = []
    for c in retrieved or []:
        out.append({"act_name": c.get("act_name"), "number": c.get("number"), "title": c.get("title"),
                    "distance": round(float(c.get("distance", 0.0)), 4), "match_type": c.get("match_type"),
                    "jurisdiction": c.get("jurisdiction"), "chunk_type": c.get("chunk_type"),
                    "repealed": bool(c.get("repealed")), "text": str(c.get("text", ""))[:TRIM_CHARS]})
    return out


# ---------------------------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------------------------
def round_robin(questions):
    groups = {}
    for q in questions:
        groups.setdefault(q["category"], []).append(q)
    order, queues = [], [list(v) for v in groups.values()]
    while any(queues):
        for qu in queues:
            if qu:
                order.append(qu.pop(0))
    return order


def write_jsonl(path, records):
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for rec in records.values():
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def read_jsonl(path):
    out = {}
    if Path(path).exists():
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    rec = json.loads(line)
                    out[rec["id"]] = rec
    return out


def latest_run(out_dir):
    runs = sorted(p for p in Path(out_dir).glob("run_*") if p.is_dir())
    return runs[-1] if runs else None


def resolve_run(arg, out_dir):
    if arg == "latest":
        return latest_run(out_dir)
    p = Path(arg)
    if not p.exists():
        p = Path(out_dir) / arg
    return p if p.exists() else None


def need_rag(rec, retry_failed):
    st = rec.get("rag_status")
    if st in ("ok", "no_sources"):
        return False
    if st in ("error", "llm_failed"):
        return retry_failed
    return True


def need_baseline(rec, retry_failed):
    st = rec.get("baseline_status")
    if st == "ok":
        return False
    if st in ("error", "llm_failed"):
        return retry_failed
    return True


def run_rag(pipe, q, rec, meter_sleep):
    """One RAG answer, mirroring app.py. Fills rec in place; raises DailyLimitReached."""
    rec["rag_error"] = None
    t0 = time.perf_counter()
    try:
        retrieved = pipe.retrieve(q["question"], q["jurisdiction"])
    except Exception as e:
        rec.update(rag_status="error", rag_error="retrieve: " + scrub(e)[:300], t_retrieve=time.perf_counter() - t0)
        return
    rec["t_retrieve"] = time.perf_counter() - t0
    rec["retrieved"] = trim_retrieved(retrieved)
    if not retrieved:
        rec.update(rag_status="no_sources", rag_answer=NO_SOURCES_MESSAGE, t_llm=0.0, t_llm_wait=0.0, tokens_rag=0)
        return
    before = pipe.tokens
    prompt = pipe.build_prompt(q["question"], retrieved)
    t1 = time.perf_counter()
    try:
        with meter_sleep as ms:
            raw = pipe.ask(prompt, QA_MAX_TOKENS)
        elapsed = time.perf_counter() - t1
        waited = ms.slept
    except DailyLimitReached:
        raise
    except Exception as e:
        rec.update(rag_status="error", rag_error="llm: " + scrub(e)[:300], tokens_rag=pipe.tokens - before)
        return
    answer = clean_answer_text(raw)
    rec.update(rag_answer=answer, t_llm=max(0.0, elapsed - waited), t_llm_wait=waited, tokens_rag=pipe.tokens - before)
    rec["rag_status"] = "llm_failed" if str(raw).startswith(LLM_FAILED_PREFIX) else "ok"


def run_baseline(pipe, q, rec, meter_sleep):
    rec["baseline_error"] = None
    prompt = BASELINE_PREFIX + q["question"] + BASELINE_SUFFIX
    before = pipe.tokens
    t1 = time.perf_counter()
    try:
        with meter_sleep as ms:
            raw = pipe.ask(prompt, QA_MAX_TOKENS)
        elapsed = time.perf_counter() - t1
        waited = ms.slept
    except DailyLimitReached:
        raise
    except Exception as e:
        rec.update(baseline_status="error", baseline_error="llm: " + scrub(e)[:300], tokens_base=pipe.tokens - before)
        return
    rec.update(baseline_answer=clean_answer_text(raw), t_baseline=max(0.0, elapsed - waited), t_baseline_wait=waited,
               tokens_base=pipe.tokens - before)
    rec["baseline_status"] = "llm_failed" if str(raw).startswith(LLM_FAILED_PREFIX) else "ok"


def key_status_map(questions, vector_db, fallback_records=None):
    """Statuses from the real index when readable; otherwise the ones stored in the records."""
    try:
        chunks = load_chunks(vector_db)
        kc = check_keys(questions, chunks)
        return {k: v["status"] for k, v in kc["questions"].items()}, \
            {k: v["reasons"] + v["hints"] for k, v in kc["questions"].items() if v["status"] == "invalid"}
    except Exception:
        recs = fallback_records or {}
        ks = {qid: r.get("key_status", "ok") for qid, r in recs.items()}
        sk = {qid: r.get("skip_reasons", ["key check not available"]) for qid, r in recs.items()
              if r.get("key_status") == "invalid"}
        return ks, sk


def build_meta(pipe, args, qpath, old=None):
    meta = dict(old or {})
    meta.update(pipe.meta() if pipe else {})
    meta["date"] = meta.get("date") or datetime.now().strftime("%Y-%m-%d %H:%M")
    meta["questions_path"] = str(qpath)
    meta["questions_sha"] = file_sha(qpath)
    meta["baseline_note"] = ("same model, no retrieval, same ask_llm (temperature 0.2, max_tokens {}), prompt in "
                             "EVALUATION_PLAN.md".format(QA_MAX_TOKENS)) if not args.no_baseline else "not run (--no-baseline)"
    if args.baseline_categories:
        meta["baseline_note"] += " ; only for categories: " + args.baseline_categories
    return meta


def run_main(args, pipeline_factory, sleep_fn):
    qpath = args.questions
    if args.resume:
        run_dir = resolve_run(args.resume, args.out_dir)
        if run_dir is None:
            say("No earlier run found. Start a new run without --resume.")
            return 1
        if args.questions == DEFAULT_QUESTIONS and (run_dir / "meta.json").exists():
            saved = json.loads((run_dir / "meta.json").read_text(encoding="utf-8"))
            qpath = saved.get("questions_path", DEFAULT_QUESTIONS)
    data = load_questions(qpath)
    problems = validate_questions(data)
    if problems:
        say("The question file has problems:")
        for p in problems:
            say("  - " + p)
        return 1
    questions = data["questions"]
    by_id = {q["id"]: q for q in questions}
    try:
        chunks = load_chunks(args.vector_db)
    except Exception as e:
        say("Could not read the index metadata ({}): {}".format(Path(args.vector_db) / "chunk_metadata.pkl", scrub(e)))
        return 1
    kc = check_keys(questions, chunks)
    key_status = {k: v["status"] for k, v in kc["questions"].items()}
    skipped = {k: v["reasons"] + v["hints"] for k, v in kc["questions"].items() if v["status"] == "invalid"}
    say("Key check: {} ok, {} phrase_warn, {} invalid (skipped)".format(
        sum(1 for v in key_status.values() if v == "ok"), sum(1 for v in key_status.values() if v == "phrase_warn"),
        len(skipped)))
    for qid in skipped:
        say("  skipped {}: {}".format(qid, skipped[qid][0] if skipped[qid] else ""))

    if args.resume:
        records = read_jsonl(run_dir / "results.jsonl")
        old_meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8")) if (run_dir / "meta.json").exists() else {}
        say("Resuming {} ({} items already saved)".format(run_dir.name, len(records)))
    else:
        run_dir = Path(args.out_dir) / ("run_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
        run_dir.mkdir(parents=True, exist_ok=True)
        records, old_meta = {}, {}

    pool = [q for q in questions if key_status[q["id"]] != "invalid"]
    if args.only:
        wanted = [x.strip() for x in args.only.split(",") if x.strip()]
        unknown = [w for w in wanted if w not in by_id]
        if unknown:
            say("Unknown question id(s): " + ", ".join(unknown))
            return 1
        pool = [q for q in pool if q["id"] in wanted]
    if args.category:
        if args.category not in CATEGORIES:
            say("Unknown category. Choose one of: " + ", ".join(CATEGORIES))
            return 1
        pool = [q for q in pool if q["category"] == args.category]
    order = round_robin(pool)
    if args.limit:
        order = order[:args.limit]
    base_cats = {c.strip() for c in args.baseline_categories.split(",") if c.strip()} if args.baseline_categories else None
    if base_cats and not base_cats <= set(CATEGORIES):
        say("Unknown category in --baseline-categories. Choose from: " + ", ".join(CATEGORIES))
        return 1

    def wants_baseline(q):
        return (not args.no_baseline) and (base_cats is None or q["category"] in base_cats)

    todo = []
    for q in order:
        rec = records.get(q["id"]) or {}
        if rec.get("rag_status") == "skipped":
            rec = {}
        if need_rag(rec, args.retry_failed) or (wants_baseline(q) and need_baseline(rec, args.retry_failed)):
            todo.append(q)
    say("{} question(s) to work on in this session.".format(len(todo)))

    meter_sleep = SleepMeter(sleep_fn)
    sleeper = sleep_fn or _REAL_SLEEP
    pipe = None
    stop_reason = ""
    if todo:
        try:
            pipe = (pipeline_factory or RealPipeline)()
        except Exception as e:
            say("Could not load the pipeline: {}".format(scrub(e)))
            say("Run this from the project folder with the project's own Python (.\\venv\\Scripts\\python.exe).")
            return 1
    session_start = pipe.tokens if pipe else 0

    tokens_before = int(old_meta.get("tokens_total", 0))
    try:
        for i, q in enumerate(todo, start=1):
            rec = records.get(q["id"]) or {}
            if rec.get("rag_status") == "skipped":
                rec = {}
            rec.update(id=q["id"], category=q["category"], question=q["question"], jurisdiction=q["jurisdiction"],
                       key_status=key_status[q["id"]])
            records[q["id"]] = rec
            used = pipe.tokens - session_start
            if args.token_budget and used >= args.token_budget:
                stop_reason = "token budget reached ({} tokens this session)".format(used)
                break
            did_call = False
            if need_rag(rec, args.retry_failed):
                run_rag(pipe, q, rec, meter_sleep)
                did_call = rec.get("rag_status") != "no_sources" and not str(rec.get("rag_error") or "").startswith("retrieve:")
                write_jsonl(run_dir / "results.jsonl", records)
                if did_call:
                    sleeper(args.delay)
            if wants_baseline(q) and need_baseline(rec, args.retry_failed):
                if args.token_budget and (pipe.tokens - session_start) >= args.token_budget:
                    stop_reason = "token budget reached ({} tokens this session)".format(pipe.tokens - session_start)
                    break
                run_baseline(pipe, q, rec, meter_sleep)
                write_jsonl(run_dir / "results.jsonl", records)
                sleeper(args.delay)
            sc = score_record(q, rec, key_status[q["id"]])
            say("[{:2d}/{:2d}] {:4s} {:15s} rag={} ({}) hit={} {:.1f}s tok={} | base={} {}".format(
                i, len(todo), q["id"], q["category"], sc["rag_auto"], rec.get("rag_status", "-"),
                {True: "Y", False: "N", None: "-"}[sc["retrieval_hit"]],
                float(rec.get("t_retrieve", 0) or 0) + float(rec.get("t_llm", 0) or 0), rec.get("tokens_rag", 0),
                sc["baseline_auto"], rec.get("baseline_status", "-")))
    except DailyLimitReached as e:
        stop_reason = "daily limit reached: " + str(e)[:200]
        write_jsonl(run_dir / "results.jsonl", records)
        say("")
        say("DAILY LIMIT REACHED. Everything finished so far is saved. Run again with --resume latest after the limit resets.")
        say("Groq said: " + ascii_safe(str(e)[:200]))
    except KeyboardInterrupt:
        stop_reason = "stopped by the user"
        write_jsonl(run_dir / "results.jsonl", records)
        say("Stopped. Everything finished so far is saved.")

    # records for skipped questions, so they appear in the outputs (and stale ones whose key was fixed are dropped)
    for qid in list(records):
        if records[qid].get("rag_status") == "skipped" and qid not in skipped:
            del records[qid]
    for qid, why in skipped.items():
        if qid not in records:
            q = by_id[qid]
            records[qid] = {"id": qid, "category": q["category"], "question": q["question"],
                            "jurisdiction": q["jurisdiction"], "key_status": "invalid", "rag_status": "skipped",
                            "baseline_status": "skipped", "skip_reasons": why}
    write_jsonl(run_dir / "results.jsonl", records)
    meta = build_meta(pipe, args, qpath, old_meta)
    meta["tokens_total"] = tokens_before + ((pipe.tokens - session_start) if pipe else 0)
    meta["stop_reason"] = stop_reason
    write_outputs(run_dir, questions, records, meta, key_status, skipped)
    say("")
    say("Saved in {}: results.jsonl, results.json, results.csv, summary.md, meta.json".format(run_dir))
    if stop_reason:
        say("Stopped early: " + ascii_safe(stop_reason))
        say("Continue later with: .\\venv\\Scripts\\python.exe evaluate_legal_assist.py --resume latest")
    return 0


def summarize_main(args):
    run_dir = resolve_run(args.summarize, args.out_dir)
    if run_dir is None or not (run_dir / "results.jsonl").exists():
        say("No saved run found to summarize.")
        return 1
    meta = json.loads((run_dir / "meta.json").read_text(encoding="utf-8")) if (run_dir / "meta.json").exists() else {}
    qpath = args.questions if args.questions != DEFAULT_QUESTIONS else meta.get("questions_path", DEFAULT_QUESTIONS)
    data = load_questions(qpath)
    problems = validate_questions(data)
    if problems:
        say("The question file has problems:")
        for p in problems:
            say("  - " + p)
        return 1
    records = read_jsonl(run_dir / "results.jsonl")
    key_status, skipped = key_status_map(data["questions"], args.vector_db, records)
    for qid in list(records):
        if records[qid].get("rag_status") == "skipped" and key_status.get(qid) != "invalid":
            del records[qid]        # its key was fixed after the run: it has no answer yet
    meta["questions_sha"] = file_sha(qpath)
    summary = write_outputs(run_dir, data["questions"], records, meta, key_status, skipped)
    say(summary)
    say("Rewritten in {}".format(run_dir))
    return 0


def parse_args(argv):
    p = argparse.ArgumentParser(description="Legal Assist+ Phase 8 evaluation runner")
    p.add_argument("--check-keys", action="store_true", help="offline: validate the question keys against the index")
    p.add_argument("--summarize", metavar="RUN", help="offline: re-score a saved run (folder name or 'latest')")
    p.add_argument("--resume", metavar="RUN", help="continue a saved run (folder name or 'latest')")
    p.add_argument("--retry-failed", action="store_true", help="also redo parts that ended in an error or LLM failure")
    p.add_argument("--limit", type=int, default=0, help="only the first N questions of the round-robin order")
    p.add_argument("--only", default="", help="comma-separated question ids, e.g. D01,T02")
    p.add_argument("--category", default="", help="only one category")
    p.add_argument("--no-baseline", action="store_true", help="skip the plain-LLM baseline")
    p.add_argument("--baseline-categories", default="", help="run the baseline only for these categories (comma-separated)")
    p.add_argument("--delay", type=float, default=10.0, help="seconds to wait after each model call (default 10)")
    p.add_argument("--token-budget", type=int, default=150000, help="stop cleanly after this many tokens in one session")
    p.add_argument("--questions", default=DEFAULT_QUESTIONS)
    p.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    p.add_argument("--vector-db", default=str(DEFAULT_VECTOR_DB))
    return p.parse_args(argv)


def main(argv=None, pipeline_factory=None, sleep_fn=None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except Exception:
            pass
    args = parse_args(argv)
    if args.check_keys:
        return run_check_keys(args)
    if args.summarize:
        return summarize_main(args)
    return run_main(args, pipeline_factory, sleep_fn)


if __name__ == "__main__":
    sys.exit(main())
