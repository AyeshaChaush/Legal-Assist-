import os, sys, json, pickle, shutil, hashlib, tempfile, types
from pathlib import Path
import numpy as np

# use the real faiss when installed; otherwise a tiny stand-in with the same calls
try:
    import faiss
    REAL = True
except ImportError:
    REAL = False
    class IndexFlatL2:
        def __init__(self, d):
            self.d = d; self._x = np.zeros((0, d), "float32")
        @property
        def ntotal(self): return len(self._x)
        def add(self, x):
            assert x.dtype == np.float32 and x.flags["C_CONTIGUOUS"]
            self._x = np.vstack([self._x, x])
        def reconstruct_n(self, i, n): return self._x[i:i + n].copy()
        def search(self, q, k):
            d = ((q[:, None, :] - self._x[None]) ** 2).sum(-1)
            ids = np.argsort(d, axis=1)[:, :k]
            return np.take_along_axis(d, ids, 1), ids
    fake = types.ModuleType("faiss")
    fake.IndexFlatL2 = IndexFlatL2
    fake.write_index = lambda ix, p: pickle.dump((ix.d, ix._x), open(p, "wb"))
    def _read(p):
        d, x = pickle.load(open(p, "rb")); ix = IndexFlatL2(d); ix.add(x); return ix
    fake.read_index = _read
    sys.modules["faiss"] = fake
    import faiss

from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4

import apply_rebuilt_statute as ap
import compare_law_versions as cv

D = 16
def fake_embed(texts, normalize=False):
    out = []
    for t in texts:
        v = np.random.RandomState(int(hashlib.md5(t.encode()).hexdigest()[:8], 16)).randn(D).astype("float32")
        if normalize: v /= np.linalg.norm(v)
        out.append(v)
    return np.stack(out)
ap.load_embedder = lambda: fake_embed

tmp = Path(tempfile.mkdtemp()); here = os.getcwd(); os.chdir(tmp)
try:
    ACT = "Test Act, 2023"
    lines = ["ARRANGEMENT OF SECTIONS", "1. Short title.", "2. Confession.", "3. Other.", "",
             "1. Short title.—This Act is the Test Act, 2023.",
             "2. Confession.—(1) No confession shall be proved.",
             "Provided that facts discovered may be proved.",
             "3. Other.—Some words here."]
    c = canvas.Canvas("t.pdf", pagesize=A4); y = 800
    for ln in lines:
        c.drawString(40, y, ln); y -= 16
    c.save()

    old_rows = [
      {"act_name": ACT, "section_number": "1", "section_title": "Short title", "text": "1. Short title.—This Act is the Test Act, 2023."},
      {"act_name": ACT, "section_number": "2", "section_title": "Confession", "text": "2. Confession.—(1) No confession shall be proved."},
      {"act_name": ACT, "section_number": "3", "section_title": "Other", "text": "3. Other.—Some words here."}]
    Path("data/statutes/cleaned").mkdir(parents=True)
    jp = Path("data/statutes/cleaned/T.json")
    jp.write_text(json.dumps(old_rows), encoding="utf-8")

    def build_db(template_fn):
        chunks = [{"act_name": r["act_name"], "number": r["section_number"], "title": r["section_title"],
                   "text": r["text"], "jurisdiction": "Central", "chunk_type": "statute"} for r in old_rows]
        chunks.insert(1, {"act_name": "Other Act", "number": "2", "title": "Confession", "text": "unrelated",
                          "jurisdiction": "Central", "chunk_type": "statute"})
        chunks.append({"act_name": "A v B", "number": "9", "title": "x", "text": "judgment text",
                       "jurisdiction": "Central", "chunk_type": "judgment"})
        vecs = np.stack([fake_embed([template_fn(c)])[0] for c in chunks])
        ix = faiss.IndexFlatL2(D); ix.add(np.ascontiguousarray(vecs, dtype="float32"))
        Path("data/vector_db").mkdir(parents=True, exist_ok=True)
        faiss.write_index(ix, "data/vector_db/legal_index.faiss")
        pickle.dump(chunks, open("data/vector_db/chunk_metadata.pkl", "wb"))
        return chunks
    RECIPE = lambda c: f"{c['act_name']} Section {c['number']}: {c['title']}. {c['text']}"   # same as build_vector_db.py
    before_chunks = build_db(RECIPE)
    stray = Path("data/statutes/cleaned/T.rebuilt.json"); stray.write_text("[]", encoding="utf-8")   # leftover from an earlier run
    snap = lambda: (Path("data/vector_db/legal_index.faiss").read_bytes(), Path("data/vector_db/chunk_metadata.pkl").read_bytes(), jp.read_bytes())
    original = snap()

    args = ["--act", "T", "--pdf", "t.pdf", "--json", str(jp)]
    # 1) preview changes nothing
    ap.main(args)
    assert snap() == original, "preview modified the app data"
    assert not stray.exists(), "stray rebuilt file left in the statutes folder"
    assert list(Path("data/statutes/cleaned").glob("*.json")) == [jp], "build_vector_db.py would index extra files"
    assert Path("data/law_updates/rebuilt/T.rebuilt.json").exists()

    # 2) apply
    ap.main(args + ["--apply"])
    ix = faiss.read_index("data/vector_db/legal_index.faiss")
    ch = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb"))
    assert ix.ntotal == len(ch) == len(before_chunks)
    assert "Provided that facts discovered" in ch[2]["text"] and ch[2]["act_name"] == ACT
    assert ch[1] == before_chunks[1] and ch[-1] == before_chunks[-1]        # other Act + judgment untouched
    assert ch[0]["text"] == before_chunks[0]["text"]                         # identical section untouched
    old_ix_vecs = np.stack([fake_embed([RECIPE(c)])[0] for c in before_chunks])
    new_vecs = ix.reconstruct_n(0, ix.ntotal)
    assert np.allclose(new_vecs[[0, 1, 3, 4]], old_ix_vecs[[0, 1, 3, 4]]), "unrelated vectors changed"
    assert np.allclose(new_vecs[2], fake_embed([RECIPE(ch[2])])[0]), "new vector wrong"
    assert not np.allclose(new_vecs[2], old_ix_vecs[2])
    assert "Provided that facts discovered" in json.loads(jp.read_text(encoding="utf-8"))[1]["text"]
    backups = list(Path("data/backups").iterdir()); assert len(backups) == 1
    assert {p.name for p in backups[0].iterdir()} == {"legal_index.faiss", "chunk_metadata.pkl", "T.json", "manifest.json"}

    # 3) restore brings back the exact old files
    ap.main(["--restore", str(backups[0])])
    assert snap() == original, "restore did not return the original files"

    # 3b) a section that exists only in the PDF is ADDED (appended to the index), a schedule is kept, nothing else moves
    lines2 = ["ARRANGEMENT OF SECTIONS", "1. Short title.", "2. Confession.", "2A. Extra rule.", "3. Other.", "",
              "1. Short title.\u2014This Act is the Test Act, 2023.",
              "2. Confession.\u2014(1) No confession shall be proved.",
              "2A. Extra rule.\u2014An extra rule inserted later.",
              "3. Other.\u2014Some words here."]
    c2 = canvas.Canvas("t2.pdf", pagesize=A4); y = 800
    for ln in lines2:
        c2.drawString(40, y, ln); y -= 16
    c2.save()
    rows_sched = [dict(r) for r in old_rows]
    rows_sched[2]["text"] = "3. Other.\u2014Some words here.\nTHE FIRST SCHEDULE\nForm of oath: I swear."
    jp.write_text(json.dumps(rows_sched), encoding="utf-8")
    build_db(RECIPE)
    chs = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb"))
    for c_ in chs:
        if c_["act_name"] == ACT and c_["number"] == "3": c_["text"] = rows_sched[2]["text"]      # index matches the JSON
    ix0 = faiss.read_index("data/vector_db/legal_index.faiss")
    v0 = ix0.reconstruct_n(0, ix0.ntotal)
    for k, c_ in enumerate(chs):
        v0[k] = fake_embed([RECIPE(c_)])[0]
    ixn = faiss.IndexFlatL2(D); ixn.add(np.ascontiguousarray(v0, dtype="float32"))
    faiss.write_index(ixn, "data/vector_db/legal_index.faiss"); pickle.dump(chs, open("data/vector_db/chunk_metadata.pkl", "wb"))
    before2 = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb")); n_before = len(before2)
    args2 = ["--act", "T", "--pdf", "t2.pdf", "--json", str(jp)]
    try:
        ap.main(args2); raise AssertionError("numbering differs, should have stopped without --force")
    except SystemExit as e:
        assert "differ" in str(e), e
    snap2 = snap()
    ap.main(args2 + ["--force"])                                   # preview with --force changes nothing
    assert snap() == snap2, "preview modified the app data"
    ap.main(args2 + ["--force", "--apply"])
    first_backup = sorted(Path("data/backups").iterdir())[-1]              # taken BEFORE the section was added
    ix = faiss.read_index("data/vector_db/legal_index.faiss"); ch = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb"))
    assert ix.ntotal == len(ch) == n_before + 1, (ix.ntotal, len(ch), n_before)
    assert ch[:n_before][0] == before2[0] and ch[n_before - 1] == before2[-1]                     # old chunks stay where they were
    assert ch[-1]["number"] == "2A" and ch[-1]["act_name"] == ACT and ch[-1]["chunk_type"] == "statute"
    assert ch[-1]["title"] == "Extra rule" and "extra rule inserted later" in ch[-1]["text"], ch[-1]
    assert "THE FIRST SCHEDULE" in [c_ for c_ in ch if c_["act_name"] == ACT and c_["number"] == "3"][0]["text"]
    assert np.allclose(ix.reconstruct_n(0, ix.ntotal)[-1], fake_embed([RECIPE(ch[-1])])[0]), "added vector wrong"
    saved = json.loads(jp.read_text(encoding="utf-8"))
    assert [r["section_number"] for r in saved] == ["1", "2", "2A", "3"] and saved[2]["added_from_pdf"] is True
    # running it again changes nothing more (2A is now indexed, so it is an existing section)
    ap.main(args2 + ["--force", "--apply"])
    ix = faiss.read_index("data/vector_db/legal_index.faiss"); ch2 = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb"))
    assert ix.ntotal == n_before + 1 and len(ch2) == n_before + 1, "second run added the section again"
    # restore brings the index back to its old size
    ap.main(["--restore", str(first_backup)])
    assert faiss.read_index("data/vector_db/legal_index.faiss").ntotal == n_before
    jp.write_text(json.dumps(old_rows), encoding="utf-8")        # back to the original scenario
    for b_ in list(Path("data/backups").iterdir())[1:]:
        shutil.rmtree(b_)

    # 4) an index built with an unknown embedding recipe is refused and left alone
    build_db(lambda c: "zzz " + c["text"])
    bad = snap()
    try:
        ap.main(args + ["--apply"]); raise AssertionError("should have refused")
    except SystemExit as e:
        assert "could not reproduce" in str(e), e
    assert snap() == bad and len(list(Path("data/backups").iterdir())) == 1, "refused run still changed something"

    # 5) an index that does not contain the Act is refused
    build_db(RECIPE)
    chs = pickle.load(open("data/vector_db/chunk_metadata.pkl", "rb"))
    for c_ in chs:
        if c_["act_name"] == ACT: c_["act_name"] = "Renamed Act"
    pickle.dump(chs, open("data/vector_db/chunk_metadata.pkl", "wb"))
    try:
        ap.main(args + ["--apply"]); raise AssertionError("should have refused")
    except SystemExit as e:
        assert "do not line up" in str(e), e
    print("ALL APPLY TESTS PASSED" + (" (real faiss)" if REAL else " (stand-in faiss)"))
finally:
    os.chdir(here); shutil.rmtree(tmp, ignore_errors=True)
