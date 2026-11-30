"""
Legal Assist+ : Phase 6, step 2 -- compare an Act PDF with your stored sections
-------------------------------------------------------------------------------
Reads an Act PDF, splits it into numbered sections, and compares each section
with the matching entry in your structured JSON (data/statutes/cleaned/...).

Reports:
  * sections that are NEW in the PDF (not in your JSON)
  * sections MISSING from the PDF (in your JSON, not found in the PDF)
  * sections whose text CHANGED, with a short word-level diff
  * sections with MINOR differences (usually PDF text-extraction noise)

It never edits your JSON or the vector index. It only writes a report to
data/law_updates/reports/ for a human to read.

IMPORTANT -- calibrate first. Run it on the PDF your JSON was made from (your
baseline file). A good run shows almost everything UNCHANGED. Any differences
then show how noisy the splitter / PDF text is, so you know how much to trust a
real "changed" result later.

Usage:
    python compare_law_versions.py --act BNS_2023 --pdf "data\\law_updates\\downloads\\bns.pdf"
    python compare_law_versions.py --act BNS_2023            # uses the pending file, if any
    python compare_law_versions.py --act BNS_2023 --pdf x.pdf --json path\\to\\other.json
"""

import re
import sys
import json
import time
import argparse
import difflib
from pathlib import Path

CONFIG_PATH = Path("law_sources.json")
UPDATES_DIR = Path("data/law_updates")

# "12. Title.-Text"  or  "255.-Title.-Text" (some Acts print no space after the number).
# A heading may start with an amendment marker such as  7*[5.  or  1[10.
LEAD_MARK = r"(?:\d{1,2}\*{0,4}\s*\[\s*|\[\s*)*"
DASH = r"(?:[\u2014\u2013]|--)"
# After the full stop: a space, a dash, or (ICA "3.Communication", "76.[Goods", "16.“Undue") the first letter itself.
AFTER_DOT = r"(?:\s+|\s*" + DASH + r"\s*|(?=[^\s\d.(]))"
HEAD_RE = re.compile(r"^\s*" + LEAD_MARK + r"(\d{1,3}[A-Z]{0,2})\." + AFTER_DOT + r"(\S.*)$")
# a footnote marker printed right against the number, as plain digits:  "1151. Care to be taken"  (= 151 + marker 1)
GLUED_RE = re.compile(r"^\s*\d([1-9]\d{1,2}[A-Z]{0,2})\." + AFTER_DOT + r"(\S.*)$")
# a section number alone on its line (the margin note comes next):  "13."  "29A."
LONE_RE = re.compile(r"^\s*(\d{1,3}[A-Z]{0,2})\.\s*$")
# contents-page dot leaders:  "Application. . . . . . 1"
LEADER_RE = re.compile(r"(?:\.\s){3,}|\.{4,}")
# "Title.--Text", "Title.-\u2013Text", "Title.-Text": the dash right after the title's full stop is what
# separates a real section heading from a contents-page line or a footnote.
TITLE_DASH_RE = re.compile(r"^(?P<title>.{1,300}?[.\]])\s*(?:[\u2014\u2013]|--|-(?=\S))")
OMITTED_RE = re.compile(r"^\[\s*(?:Omitted|Repealed|Rep\.)|^\[[^\]]{1,200}\]\s*(?:Omitted|Repealed|Rep\b)", re.I)
PAGE_NUM_RE = re.compile(r"^\s*\d{1,3}\s*$")
# what follows the LAST section: schedules, statement of objects, memoranda
SCHEDULE_RE = re.compile(
    r"^\s*THE\s+(FIRST\s+)?SCHEDULE\b|^\s*SCHEDULE\b|STATEMENT OF OBJECTS|^\s*FINANCIAL MEMORANDUM")
CHAPTER_RE = re.compile(r"^\s*\[?\s*(CHAPTER|PART)\s+[IVXLC]+[A-Z]{0,2}\b")   # chapter / part banners (also "VA", "XXA", "[CHAPTER VII")
SUBHEAD_RE = re.compile(r"^\s*Of\s+\S[^.]{0,100}$")               # e.g. "Of theft" (no full stop)
END_PUNCT = tuple(".;:,)\u2014-\"'\u201d\u2019]")
LEADING_NUM_RE = re.compile(r"^\s*\d{1,3}[A-Z]{0,2}\.\s*")
# Amendment footnote markers printed inside the text:  4*[...]   1[   2***   6* * * * *
MARKER_RE = re.compile(r"(?<!\d)\d{1,2}(?:\s*\*(?:\s*\*)*\s*\[?|\[)")
# a long ruled line that introduces the footnotes at the bottom of a page
SEPARATOR_RE = re.compile(r"^\s*[-_\u2013\u2014=]{30,}\s*$")
# a footnote entry:  "2. Ins. by s. 8, ibid. (w.e.f. 27-10-2009)."
FN_START_RE = re.compile(r"^\s*(\d{1,3})\.\s+\S")
FN_SIGNAL_RE = re.compile(
    r"\b(?:Ins|Subs|[Rr]ep|Added|[Oo]mitted|ibid|Notifn|Gazette|vide|Substituted|Inserted|Repealed|"
    r"Renumbered|Re-numbered)\b|w\.e\.f|\bSch\.|\bAct\s+\d+\s+of\s+\d{4}|\bss?\.\s*\d|"
    r"Adaptation of Laws|Order,?\s+19\d\d")
# footnotes that open with a phrase instead of "Ins." / "Subs.":  "6. The words and figures ... omitted by ..."
FN_LEAD_RE = re.compile(
    r"^\s*\d{1,2}\.\s+(?:The\s+(?:words?|figures?|brackets?|letters?|punctuation|sub-sections?|sections?|clauses?|"
    r"provisos?|marginal|expressions?|entr(?:y|ies)|heading)|Clauses?|Sub-sections?|Sub-clauses?|Proviso|Sections?|"
    r"Explanation|Paragraphs?|Entr(?:y|ies)|Rules?|Articles?)\b")
MAX_SKIP = 3            # a plain (contents-style) line may skip up to this many numbers
MAX_SKIP_STRONG = 200   # a clear "N. Title.--Text" heading may skip more (sections not printed at all)
# how much a clear heading / a lone margin number / a bare numbered line counts when choosing the best sequence
STRONG_W, MARGIN_W, WEAK_W = 3, 2, 1
WEIGHT = {"strong": STRONG_W, "margin": MARGIN_W, "weak": WEAK_W}
MAX_FN_LINES = 100      # a separator-introduced footnote block that never closes is cut off after this many lines


# ---------------------------------------------------------------- PDF -> text
def _keep_horizontal(obj):
    """Drops rotated characters (the diagonal India Code watermark), keeps normal text."""
    if obj.get("object_type") != "char":
        return True
    m = obj.get("matrix")
    if not m:
        return True
    a, b = m[0], m[1]
    return abs(b) <= 0.05 * max(abs(a), 1e-9)


PAGE_BREAK = "\n\f\n"      # marks where one PDF page ends (footnotes live at the bottom of a page)


def extract_text(pdf_path):
    import pdfplumber
    pages = []
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            try:
                text = page.filter(_keep_horizontal).extract_text()
            except Exception:                       # fall back to plain extraction
                text = page.extract_text()
            pages.append(text or "")
    return PAGE_BREAK.join(pages)


# ---------------------------------------------------------------- splitting
def _looks_like_subheading(line):
    t = line.strip()
    return (0 < len(t) <= 110 and t[0].isalpha() and t[0].isupper()
            and not t.endswith(END_PUNCT))


def _is_banner(line):
    """An ALL-CAPS chapter-title line such as 'HINDU MARRIAGES' (no digits, no sentence)."""
    t = line.strip()
    return (3 <= len(t) <= 110 and t == t.upper() and sum(c.isalpha() for c in t) >= 3
            and not any(c.isdigit() for c in t) and not t.endswith((".", ";", ":", ",")))


def split_suspect(sections):
    """Message if the split looks broken (one 'section' holds a big share of the whole text), else None."""
    if len(sections) < 8:
        return None
    total = sum(len(s["text"]) for s in sections) or 1
    big = max(sections, key=lambda s: len(s["text"]))
    share = len(big["text"]) / total
    if share > 0.30:
        return (f"split looks wrong: section {big['number']} holds {share:.0%} of all the text "
                "(the real section headings were probably not recognised, so the contents page or "
                "footnotes were used instead)")
    return None


def _num_key(num):
    m = re.fullmatch(r"(\d+)([A-Z]*)", num)
    return int(m.group(1)), m.group(2)


def _title_from(rest):
    return re.split(r"\s*\.?\s*(?:[\u2014\u2013]|--)\s*", rest, maxsplit=1)[0].strip(" .")


def _clean_title(t):
    return MARKER_RE.sub("", t).strip(" .[]")


def clean_markers(text):
    """Removes amendment footnote markers (4*[ 1[ 2*** 6* * * * *) and tidies the spaces they leave."""
    text = MARKER_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text)


# ---- footnotes -------------------------------------------------------------------
def _footnote_block_start(lines):
    """
    Index where a block of footnotes begins at the bottom of `lines` (one page), else None.
    A footnote block is a run of entries numbered 1, 2, 3 ... that runs to the end of the page, where
    EVERY entry reads like an amendment note ("Ins. by", "Subs. by", "w.e.f." ...) and none of the
    lines is a real section heading (so a page that happens to end with sections 3, 4, 5 is safe).
    """
    starts = [(k, int(FN_START_RE.match(ln).group(1))) for k, ln in enumerate(lines) if FN_START_RE.match(ln)]
    for pos, (k, _first) in enumerate(starts):
        nums = [n for _, n in starts[pos:]]
        if not all(0 < b - a <= 2 for a, b in zip(nums, nums[1:])):
            continue
        ok = True
        for q in range(pos, len(starts)):
            kq = starts[q][0]
            nxt = starts[q + 1][0] if q + 1 < len(starts) else len(lines)
            entry = " ".join(lines[kq:min(nxt, kq + 2)])      # the note itself and, at most, one wrapped line
            if not (FN_SIGNAL_RE.search(entry) or FN_LEAD_RE.match(lines[kq])):
                ok = False
                break
        if not ok:
            continue
        for ln in lines[k:]:
            hm = HEAD_RE.match(ln)
            if (hm and TITLE_DASH_RE.match(hm.group(2))) or CHAPTER_RE.match(ln):
                ok = False
                break
        if ok:
            return k
    return None


def _clean_page(page_text):
    """Lines of one page: blank lines and lone page numbers are dropped."""
    lines = [ln.strip() for ln in page_text.splitlines()]
    return [ln for ln in lines if ln and not PAGE_NUM_RE.match(ln)]


def _strong_at(lines, i):
    """True when line `i` is a clear section heading ("N. Title.--Text")."""
    m = HEAD_RE.match(lines[i])
    return bool(m) and _probe(lines, i, m.group(2))[0]


def _opens_footnotes(lines, j):
    """Does line `j` (the line after a ruled separator) read like the first footnote of a block?"""
    ln = lines[j]
    if not (FN_START_RE.match(ln) or FN_LEAD_RE.match(ln) or re.match(r"^\s*[*\u2020\u2021]", ln)):
        return False
    return not _strong_at(lines, j)


def _strip_footnotes(page_lines, stats):
    """
    Removes footnotes from the whole text, page by page.
      * A ruled line (about 70 dashes) followed by "1. Subs. by ..." opens a footnote block; the block runs
        until the next ruled line, or until a lone margin number or a clear section heading shows that the
        real text has started again. A block still open at a page break goes on only if the next page starts
        like a carried-over footnote ("7. ..." or a lower-case word); the IPC PDF is laid out this way.
      * A page with no ruled line whose bottom is a run of numbered amendment notes is cut at that run
        (the IT Act and Hindu Marriage Act PDFs).
    """
    flat = [ln for pl in page_lines for ln in pl]
    page_of = [p for p, pl in enumerate(page_lines) for _ in pl]
    keep = [True] * len(flat)
    touched = set()
    is_open, n_in = False, 0
    for i, ln in enumerate(flat):
        if SEPARATOR_RE.match(ln):
            keep[i] = False
            touched.add(page_of[i])
            if is_open:
                is_open = False
            elif i + 1 < len(flat) and _opens_footnotes(flat, i + 1):
                is_open, n_in = True, 0
                stats["footnote_blocks"] += 1
            continue
        if is_open:
            touched.add(page_of[i])
            new_page = i > 0 and page_of[i] != page_of[i - 1]
            continues = bool(FN_START_RE.match(ln)) or ln[:1].islower() or ln[:1] in "\"'\u201c\u2018"   # carried over
            if (LONE_RE.match(ln) or n_in >= MAX_FN_LINES or _strong_at(flat, i)
                    or (new_page and not continues)):
                is_open = False                      # the real text is back
            else:
                keep[i] = False
                n_in += 1
                stats["footnote_lines"] += 1
    out, start = [], 0
    for p, pl in enumerate(page_lines):
        kept = [flat[start + k] for k in range(len(pl)) if keep[start + k]]
        start += len(pl)
        if p not in touched:
            cut = _footnote_block_start(kept)
            if cut is not None:
                stats["footnote_blocks"] += 1
                stats["footnote_lines"] += len(kept) - cut
                kept = kept[:cut]
        out.extend(kept)
    return out


# ---- headings --------------------------------------------------------------------
def _probe(lines, i, rest):
    """
    Is the numbered line `i` a real section heading ("strong": a title, a full stop, then a dash and
    the text), as opposed to a contents-page line, a list entry or a footnote? A long title may wrap
    onto the next one to three lines, so those are joined before looking for the dash.
    Returns (strong, title).
    """
    if OMITTED_RE.match(rest):
        m = TITLE_DASH_RE.match(rest)
        if m:
            return True, _clean_title(m.group("title"))
        mb = re.match(r"^\[\s*([^\]]{1,150}?)\s*\]", rest)
        if mb and not re.match(r"(?i)(omitted|repealed|rep\b)", mb.group(1)):
            return True, _clean_title(mb.group(1))
        return True, _clean_title(rest[:60])
    text = rest
    for extra in range(0, 4):
        if extra:
            j = i + extra
            if (j >= len(lines) or HEAD_RE.match(lines[j]) or CHAPTER_RE.match(lines[j])
                    or SEPARATOR_RE.match(lines[j]) or LONE_RE.match(lines[j])):
                break
            text = text + " " + lines[j]
        m = TITLE_DASH_RE.match(text)
        if m:
            return True, _clean_title(m.group("title"))
    return False, _clean_title(_title_from(rest))


def _candidates(lines):
    """
    Every line that could start a section:
      strong  "12. Title.--Text"            a title, a full stop and a dash
      weak    "12. Title" / "12. Title. Text" a numbered line (contents page, list item, CrPC-style heading)
      margin  "12."                         the number alone on a line, the margin note follows
    """
    out = []
    for i, ln in enumerate(lines):
        if LEADER_RE.search(ln):                    # a contents-page line with dot leaders
            continue
        m = HEAD_RE.match(ln)
        if m:
            strong, title = _probe(lines, i, m.group(2))
            out.append({"i": i, "num": m.group(1), "kind": "strong" if strong else "weak", "title": title})
            continue
        m = GLUED_RE.match(ln)
        if m:
            strong, title = _probe(lines, i, m.group(2))
            if strong:
                out.append({"i": i, "num": m.group(1), "kind": "strong", "title": title, "glued": True})
            continue
        m = LONE_RE.match(ln)
        if m:
            out.append({"i": i, "num": m.group(1), "kind": "margin", "title": ""})
    return out


def _best_chain(cands):
    """
    Picks the best run of headings 1, 2, 3, 3A, 4 ... out of every numbered line in the document.
    A clear heading counts more than a lone margin number, and that more than a bare numbered line, so the
    real body beats the contents page, a list of amending Acts, numbered sub-items and footnotes, whatever
    order they come in.
    """
    by_int, score, prev = {}, [], []
    for j, c in enumerate(cands):
        n, suf = _num_key(c["num"])
        strong = c["kind"] == "strong"
        w = WEIGHT[c["kind"]]
        reach = MAX_SKIP_STRONG if strong else MAX_SKIP
        best_p = None
        for d in range(0, reach + 1):
            if n - d < 1:
                break
            if d > 0 and suf:                      # a new whole number is never lettered (7A comes after 7)
                continue
            for p in by_int.get(n - d, ()):
                if d == 0 and not suf > _num_key(cands[p]["num"])[1]:
                    continue                       # same number: only a later letter may follow (3 -> 3A -> 3B)
                if best_p is None or (score[p], p) > (score[best_p], best_p):
                    best_p = p
        if best_p is not None:
            score.append(score[best_p] + w)
            prev.append(best_p)
        elif c["num"] == "1" or (strong and not suf and n <= 3):
            score.append(w)
            prev.append(None)
        else:
            score.append(None)
            prev.append(None)
        if score[j] is not None:
            by_int.setdefault(n, []).append(j)
    ok = [j for j in range(len(cands)) if score[j] is not None]
    if not ok:
        return []
    j = max(ok, key=lambda x: (score[x], x))
    chain = []
    while j is not None:
        chain.append(cands[j])
        j = prev[j]
    return chain[::-1]


def _marginal_start(lines, i, end, num):
    """
    Some Acts print the section number on a line of its own, then the margin title, then the heading:
        2.
        Punishment of offences committed within India.
        2. Punishment of offences committed within India.--Every person ...
    Those lines belong to the NEXT section. Returns the index of the lone number line, else None.
    """
    rx = re.compile(r"^\s*" + re.escape(num) + r"\.\s*$")
    for t in range(end - 1, max(i, end - 8), -1):
        if rx.match(lines[t]):
            return t
    return None


def _heading_re(num, glued=False):
    """Matches the start of the heading line of section `num` (also with an amendment marker in front of it)."""
    n = re.escape(num)
    lead = r"[1-9]" if glued else LEAD_MARK
    return re.compile(r"^\s*" + lead + n + r"\." + AFTER_DOT +
                      r"|^\s*(?:\d{1,2}\*{0,4}\s*\[\s*|\[\s*)+" + n + r"\s+(?=\S)")     # "2*[17 Title" (no full stop)


def _margin_section(lines, i, end, num):
    """
    A section found from its lone margin number line `i`. Returns (start index, title): the heading line
    (within the next few lines) if there is one, else the line after the number (a repealed section prints
    only  [Definition of "Queen".] Rep. by the A. O. 1950.).
    """
    rx = _heading_re(num)
    for t in range(i + 1, min(end, i + 7)):
        if rx.match(lines[t]):
            return t, _clean_title(" ".join(lines[i + 1:t]))[:200]
    first = lines[i + 1] if i + 1 < end else ""
    mb = re.match(r"^\[?\s*([^\]]{1,150}?)\s*\]", first)
    return i + 1, _clean_title(mb.group(1) if mb else first[:80])


def split_with_stats(text):
    """Returns (sections, warnings, stats). Each section: {"number", "title", "text"}."""
    stats = {"pages": 0, "footnote_blocks": 0, "footnote_lines": 0, "marginal_blocks": 0,
             "numbered_lines": 0, "strong": 0, "margin": 0, "weak": 0}
    pages = text.split("\f")
    stats["pages"] = len(pages)
    page_lines = [_clean_page(pg) for pg in pages]
    if len(pages) > 1:
        lines = _strip_footnotes(page_lines, stats)
    else:
        lines = [ln for pl in page_lines for ln in pl]
    cands = _candidates(lines)
    stats["numbered_lines"] = len(cands)
    heads = _best_chain(cands)
    if not heads:
        return [], ["no section 1 heading found; is this an Act PDF?"], stats
    for h in heads:
        stats[h["kind"]] += 1

    warnings, sections = [], []
    prev_num = None
    for k, h in enumerate(heads):
        num, i = h["num"], h["i"]
        if prev_num is None:
            if num != "1":
                warnings.append(f"section 1 heading not found; the first heading found is section {num}")
        else:
            cur_n = re.match(r"\d+", prev_num).group()
            expected = str(int(cur_n) + 1)
            if num != expected and not re.fullmatch(cur_n + r"[A-Z]+", num):
                warnings.append(f"jumped from section {prev_num} to {num}; check for a missed heading")
        prev_num = num

        end = heads[k + 1]["i"] if k + 1 < len(heads) else len(lines)
        if k + 1 < len(heads) and heads[k + 1]["kind"] != "margin":
            t = _marginal_start(lines, i, end, heads[k + 1]["num"])
            if t is not None:
                end = t
                stats["marginal_blocks"] += 1
        start, title = i, h["title"]
        if h["kind"] == "margin":
            start, title = _margin_section(lines, i, end, num)
        body = lines[start:end]
        if k + 1 == len(heads):             # last section: stop at schedules / statement of objects
            for j, ln in enumerate(body):
                if j > 0 and SCHEDULE_RE.search(ln):
                    body = body[:j]
                    break
        for j, ln in enumerate(body):       # chapter / part banners belong to the NEXT section
            if j > 0 and CHAPTER_RE.match(ln):
                body = body[:j]
                break
        while len(body) > 1 and (SUBHEAD_RE.match(body[-1]) or _is_banner(body[-1])):
            body.pop()                      # trailing "Of theft" / "HINDU MARRIAGES"-style headings
        # trailing unpunctuated heading line, e.g. "Judgments of Courts when relevant"
        while (len(body) > 1 and _looks_like_subheading(body[-1])
               and body[-2].rstrip().endswith((".", ":", ";"))):
            body.pop()
        body_text = "\n".join(body)
        m = _heading_re(num, glued=bool(h.get("glued"))).match(body_text)
        if m:
            body_text = body_text[m.end():]
        sections.append({"number": num, "title": title, "text": clean_markers(body_text)})
    suspect = split_suspect(sections)
    if suspect:
        warnings.append(suspect)
    elif len(heads) >= 8 and (stats["strong"] + stats["margin"]) < 0.3 * len(heads):
        warnings.append(
            f"split looks wrong: only {stats['strong'] + stats['margin']} of {len(heads)} headings are clear "
            "('N. Title.--Text' or a number on its own line); the rest are bare numbered lines, so this PDF is "
            "laid out in a way the splitter cannot read")
    return sections, warnings, stats


def split_sections(text):
    """
    Returns (sections, warnings). Each section: {"number", "title", "text"}.
    Finds the best run of headings 1, 2, 3, 3A ... in the whole text (so contents pages, lists of
    amending Acts, numbered sub-items and footnotes are not mistaken for sections), drops page
    numbers, the footnote block at the bottom of each page, margin notes and chapter banners, and
    removes amendment markers such as 4*[ and 1[ from the text.
    """
    sections, warnings, _ = split_with_stats(text)
    return sections, warnings


# ---------------------------------------------------------------- stored JSON
def load_stored(json_path):
    data = json.loads(Path(json_path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if not lists:
            raise SystemExit(f"{json_path}: expected a list of sections")
        data = lists[0]
    stored = {}
    for row in data:
        num = str(row.get("section_number", row.get("number", ""))).strip().rstrip(".")
        if not num:
            continue
        title = LEADING_NUM_RE.sub("", (row.get("section_title") or row.get("title") or "").strip(), count=1)
        text = LEADING_NUM_RE.sub("", (row.get("text") or "").strip(), count=1)
        if num in stored:                       # duplicate entries for one number: join them
            stored[num]["text"] += "\n" + text
        else:
            stored[num] = {"title": title, "text": text}
    return stored


# ---------------------------------------------------------------- comparing
def _norm(s):
    return re.sub(r"[^a-z0-9]", "", MARKER_RE.sub("", s).lower().replace("\u00ad", ""))


def similarity_detail(stored_row, pdf_row):
    """
    Returns (ratio, precision, recall) of the best match of the PDF section against the
    stored text (with or without its title).
      precision = share of the STORED text that is found in the PDF
      recall    = share of the PDF text that is found in the stored text
    Low recall with high precision means the stored text is missing content the PDF has.
    """
    p = _norm(pdf_row["text"])        # already starts with the heading text (title included)
    candidates = [_norm(stored_row["text"]), _norm(stored_row["title"] + " " + stored_row["text"])]
    best = (0.0, 0.0, 0.0)
    for c in candidates:
        if c == p:
            return (1.0, 1.0, 1.0)
        if not c or not p:
            continue
        sm = difflib.SequenceMatcher(None, c, p, autojunk=False)
        if sm.real_quick_ratio() < best[0] or sm.quick_ratio() < best[0]:
            continue
        matched = sum(b.size for b in sm.get_matching_blocks())
        ratio = 2.0 * matched / (len(c) + len(p))
        if ratio > best[0]:
            best = (ratio, matched / len(c), matched / len(p))
    return best


def similarity(stored_row, pdf_row):
    return similarity_detail(stored_row, pdf_row)[0]


def diff_snippet(stored_row, pdf_row, max_ops=3, width=140):
    a = (stored_row["text"] or stored_row["title"]).split()
    b = pdf_row["text"].split()
    ops = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != "equal"]
    out = []
    for tag, i1, i2, j1, j2 in ops[:max_ops]:
        old, new = " ".join(a[i1:i2])[:width], " ".join(b[j1:j2])[:width]
        out.append({"replace": f"stored: \"{old}\"  ->  PDF: \"{new}\"",
                    "delete": f"only in stored: \"{old}\"",
                    "insert": f"only in PDF: \"{new}\""}[tag])
    if len(ops) > max_ops:
        out.append(f"... and {len(ops) - max_ops} more difference(s)")
    return out


def _order(nums):
    def key(n):
        m = re.fullmatch(r"(\d+)([A-Z]*)", n)
        return (int(m.group(1)), m.group(2)) if m else (10**9, n)
    return sorted(nums, key=key)


def compare(pdf_sections, stored, minor_below=0.995, changed_below=0.95):
    by_num = {s["number"]: s for s in pdf_sections}
    new = [n for n in _order(by_num) if n not in stored]
    missing = [n for n in _order(stored) if n not in by_num]
    unchanged, minor, changed, abridged = [], [], [], []
    for n in _order(n for n in by_num if n in stored):
        r, precision, recall = similarity_detail(stored[n], by_num[n])
        if r >= minor_below:
            unchanged.append(n)
        elif precision >= 0.95 and recall < 0.95:
            abridged.append((n, recall))      # stored text is (almost) a subset of the PDF text
        elif r >= changed_below:
            minor.append((n, r))
        else:
            changed.append((n, r))
    return {"new": new, "missing": missing, "unchanged": unchanged, "minor": minor,
            "changed": changed, "abridged": abridged}


# ---------------------------------------------------------------- report
def build_report(act_id, pdf_path, json_path, result, pdf_sections, stored, warnings):
    by_num = {s["number"]: s for s in pdf_sections}
    L = [f"# Law comparison: {act_id}", "",
         f"- PDF: `{pdf_path}`", f"- Compared against: `{json_path}`",
         f"- Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}", "",
         "## Summary", "",
         f"- Sections found in PDF: {len(pdf_sections)}",
         f"- Sections in reference: {len(stored)}",
         f"- Unchanged: {len(result['unchanged'])}",
         f"- Minor differences: {len(result['minor'])}",
         f"- Changed: {len(result['changed'])}",
         f"- Stored text missing content (abridged): {len(result['abridged'])}",
         f"- New in PDF: {len(result['new'])}",
         f"- Missing from PDF: {len(result['missing'])}", ""]
    if warnings:
        L += ["## Splitter warnings", ""] + [f"- {w}" for w in warnings[:50]] + [""]
    if result["abridged"]:
        L += ["## Stored text is missing content that the PDF has (abridged)", "",
              "Most likely provisos, explanations, illustrations or sub-clauses that were left out "
              "of the stored text. Lowest coverage first.", ""]
        for n, rec in sorted(result["abridged"], key=lambda x: x[1]):
            L.append(f"### Section {n}: {by_num[n]['title']}  (stored text covers {rec:.0%} of the PDF text)")
            L += [f"- {d}" for d in diff_snippet(stored[n], by_num[n], max_ops=2)] + [""]
    if result["changed"]:
        L += ["## Changed sections", ""]
        for n, r in result["changed"]:
            L.append(f"### Section {n}: {by_num[n]['title']}  (similarity {r:.2f})")
            L += [f"- {d}" for d in diff_snippet(stored[n], by_num[n])] + [""]
    if result["minor"]:
        L += ["## Minor differences (often extraction noise)", ""]
        for n, r in result["minor"]:
            L.append(f"### Section {n}: {by_num[n]['title']}  (similarity {r:.3f})")
            L += [f"- {d}" for d in diff_snippet(stored[n], by_num[n], max_ops=2)] + [""]
    if result["new"]:
        L += ["## New in PDF", ""] + [f"- Section {n}: {by_num[n]['title']}" for n in result["new"]] + [""]
    if result["missing"]:
        L += ["## Missing from PDF", ""] + [f"- Section {n}: {stored[n]['title']}" for n in result["missing"]] + [""]
    return "\n".join(L)


# ---------------------------------------------------------------- CLI
def resolve_paths(act_id, pdf_arg, json_arg, config_path=CONFIG_PATH, updates_dir=UPDATES_DIR,
                  old_pdf_arg=None, vs_baseline=False):
    """Returns (pdf_path, reference_path, reference_kind) where kind is 'json' or 'pdf'."""
    config = json.loads(Path(config_path).read_text(encoding="utf-8"))
    act = next((a for a in config["acts"] if a["id"] == act_id), None)
    if not act:
        raise SystemExit(f"No Act with id {act_id!r} in {config_path}")

    if old_pdf_arg or vs_baseline:
        reference, kind = old_pdf_arg, "pdf"
        if not reference:
            reference = str(Path(updates_dir) / "baseline" / f"{act_id}.pdf")
            if not Path(reference).is_file():
                raise SystemExit(
                    f"No saved baseline copy at {reference}. Copy your baseline PDF there first, "
                    "or pass --old-pdf with its path.")
    else:
        reference, kind = json_arg or act.get("json_path"), "json"
        if not reference:
            raise SystemExit("No stored JSON path: pass --json or add json_path for this Act in law_sources.json")
    pdf_path = pdf_arg
    if not pdf_path:
        sp = Path(updates_dir) / "state.json"
        state = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
        pdf_path = state.get(act_id, {}).get("pending_file")
        if not pdf_path:
            raise SystemExit("No --pdf given and no pending file recorded for this Act.")
    return pdf_path, reference, kind


def run(act_id, pdf_arg=None, json_arg=None, config_path=CONFIG_PATH, updates_dir=UPDATES_DIR,
        old_pdf=None, vs_baseline=False):
    pdf_path, reference, kind = resolve_paths(act_id, pdf_arg, json_arg, config_path, updates_dir,
                                              old_pdf, vs_baseline)
    if not Path(pdf_path).is_file():
        raise SystemExit(f"PDF not found: {pdf_path}")
    if not Path(reference).is_file():
        raise SystemExit(f"Reference file not found: {reference}")
    sections, warnings = split_sections(extract_text(pdf_path))
    if kind == "pdf":
        # Same extraction on both sides, so PDF text-extraction noise cancels out.
        old_sections, old_warnings = split_sections(extract_text(reference))
        stored = {s["number"]: {"title": s["title"], "text": s["text"]} for s in old_sections}
        warnings = warnings + [f"(reference PDF) {w}" for w in old_warnings]
        label = f"{reference} (previous PDF)"
    else:
        stored = load_stored(reference)
        label = f"{reference} (stored JSON)"
    result = compare(sections, stored)
    report = build_report(act_id, pdf_path, label, result, sections, stored, warnings)
    out_dir = Path(updates_dir) / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{act_id}_{time.strftime('%Y%m%d_%H%M%S')}.md"
    out.write_text(report, encoding="utf-8")
    return result, sections, stored, warnings, out


def main():
    ap = argparse.ArgumentParser(description="Compare an Act PDF with your stored JSON sections.")
    ap.add_argument("--act", required=True, help="Act id from law_sources.json, e.g. BNS_2023")
    ap.add_argument("--pdf", help="PDF to compare (default: the pending file for this Act)")
    ap.add_argument("--json", help="stored JSON (default: json_path in law_sources.json)")
    ap.add_argument("--old-pdf", help="compare against a previous PDF instead of the JSON")
    ap.add_argument("--vs-baseline", action="store_true",
                    help="compare against the saved baseline PDF data/law_updates/baseline/<ACT>.pdf")
    args = ap.parse_args()

    result, sections, stored, warnings, out = run(
        args.act, args.pdf, args.json, old_pdf=args.old_pdf, vs_baseline=args.vs_baseline)
    print(f"\nComparison for {args.act}\n" + "-" * 60)
    print(f"Sections in PDF: {len(sections)}   in reference: {len(stored)}")
    print(f"Unchanged: {len(result['unchanged'])}   Minor differences: {len(result['minor'])}   "
          f"Changed: {len(result['changed'])}   Abridged: {len(result['abridged'])}")
    print(f"New in PDF: {len(result['new'])}   Missing from PDF: {len(result['missing'])}   "
          f"Splitter warnings: {len(warnings)}")
    print("-" * 60)
    print(f"Full report: {out}")


if __name__ == "__main__":
    main()
