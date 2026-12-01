"""Tests for the law search and prompts of analyze_document.py (no model, no network: tiny stand-ins)."""
import sys, types
import numpy as np

for mod, attrs in (("faiss", {}), ("sentence_transformers", {"SentenceTransformer": object}),
                   ("groq", {"Groq": object, "RateLimitError": Exception}),
                   ("dotenv", {"load_dotenv": lambda *a, **k: None}), ("pdfplumber", {})):
    try:
        __import__(mod)
    except ImportError:
        m = types.ModuleType(mod)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[mod] = m

import analyze_document as ad

ICA = "Indian Contract Act, 1872"
ROWS = [
    (ICA, "19A", "Power to set aside contract induced by undue influence", "When consent is caused by undue influence the contract is voidable.", [0, 0, 0, 1.0]),
    (ICA, "239", "'Partnership' defined", "Rep. by s. 73 and the Second Schedule, ibid.", [0, 0, 0, 0.98]),
    (ICA, "257", "General duties of partners", "[Omitted.]", [0, 0, 0, 0.97]),
    (ICA, "23", "What considerations and objects are lawful", "The consideration or object of an agreement is lawful, unless forbidden by law.", [0, 0, 0, 0.9]),
    ("Maharashtra Rent Control Act, 1999", "15", "Rent increase", "Landlord may raise rent.", [0, 0, 0, 0.85]),
]
CHUNKS = [{"act_name": a, "number": n, "title": t, "text": x, "jurisdiction": "Maharashtra" if "Maharashtra" in a else "Central",
           "chunk_type": "statute"} for a, n, t, x, _ in ROWS]
VECS = np.array([r[4] for r in ROWS], dtype="float32")


class FakeIndex:
    ntotal = len(VECS)

    def search(self, qv, k):
        d = ((VECS[None, :, :] - qv[:, None, :]) ** 2).sum(-1)
        ids = np.argsort(d, axis=1)[:, :k]
        return np.take_along_axis(d, ids, 1), ids


class FakeModel:
    def encode(self, texts, convert_to_numpy=True):
        return np.array([[0, 0, 0, 1.0] for _ in texts], dtype="float32")


class FakeGroq:
    """Records the prompts it is sent and returns a fixed review."""
    def __init__(self):
        self.prompts = []
        outer = self

        class Completions:
            def create(self, model, messages, temperature, max_tokens):
                outer.prompts.append(messages[0]["content"])
                msg = types.SimpleNamespace(content="Clause 1 -- Risk: Low\nFine.")
                return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
        self.chat = types.SimpleNamespace(completions=Completions())


def names(res):
    return [(c["act_name"], c["number"]) for c in res]


# 1) repeal notes never come back as "relevant law", and the search still fills its slots from the real sections
r = ad.retrieve_law("a clause about undue influence in this contract", FakeIndex(), CHUNKS, FakeModel(), top_k=2)
assert names(r) == [(ICA, "19A"), (ICA, "23")], names(r)
r = ad.retrieve_law("a clause about undue influence in this contract", FakeIndex(), CHUNKS, FakeModel(), top_k=3)
assert (ICA, "239") not in names(r) and (ICA, "257") not in names(r), names(r)

# 2) the state filter still works (central law + the chosen state only)
r = ad.retrieve_law("contract", FakeIndex(), CHUNKS, FakeModel(), top_k=5, jurisdiction_filter="Karnataka")
assert all(c["jurisdiction"] == "Central" for c in r) and (ICA, "239") not in names(r), names(r)
r = ad.retrieve_law("contract", FakeIndex(), CHUNKS, FakeModel(), top_k=5, jurisdiction_filter="Maharashtra")
assert ("Maharashtra Rent Control Act, 1999", "15") in names(r), names(r)

# 3) the question prompt and the clause-review prompt both demand the full Act name
pr = ad.build_combined_prompt("is this clause valid", [{"clause_number": "4", "text": "x"}], r[:1])
assert "EXACTLY as it appears in the source header" in pr
g = FakeGroq()
out = ad.review_clause_batch([{"clause_number": "1", "text": "undue influence contract clause"}], FakeIndex(), CHUNKS, FakeModel(), g)
assert out.startswith("Clause 1") and len(g.prompts) == 1
p = g.prompts[0]
assert "exactly as listed" in p and "Indian Contract Act, 1872, Section 19A" in p, p
assert "Section 239" not in p and "Section 257" not in p, p

# 4) clause splitting and clause lookup are untouched
cl = ad.split_into_clauses("Agreement\n1. First clause text here.\n2. Second clause text here.\n3. Third clause.")
assert [c["clause_number"] for c in cl] == ["1", "2", "3"], cl
print("ALL ANALYZE TESTS PASSED")
