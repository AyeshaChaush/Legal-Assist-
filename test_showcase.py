"""Tests for security_showcase.py (the Security & Blockchain Lab page). No browser, no network, no real keys."""
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
APP_SOURCE = (HERE / "app.py").read_text(encoding="utf-8")
VIVA_FILE = HERE / "VIVA_SECURITY_QA.md"

tmp = Path(tempfile.mkdtemp())
os.chdir(tmp)

import security_utils as su
import ots_anchor as oa
import security_showcase as sh

master, jwt_secret = su.generate_keys()
os.environ["APP_MASTER_KEY"], os.environ["JWT_SECRET"] = master, jwt_secret


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    return False


# ---------------------------------------------------------------------------------------------
# 1) SHA-256 avalanche
# ---------------------------------------------------------------------------------------------
a, b = sh.sha256_hex("Rent is Rs 25,000 per month"), sh.sha256_hex("Rent is Rs 25,001 per month")
assert a == hashlib.sha256(b"Rent is Rs 25,000 per month").hexdigest()
assert 90 < sh.bit_difference(a, b) < 166, sh.bit_difference(a, b)          # about half of 256 bits flip
assert sh.bit_difference(a, a) == 0

# ---------------------------------------------------------------------------------------------
# 2) The demo chain IS the real audit-log algorithm
# ---------------------------------------------------------------------------------------------
su.init_db()
times = iter(ev[0] for ev in sh.DEMO_EVENTS)
real_now = su._now
su._now = lambda: next(times)
try:
    with su._db(immediate=True) as c:
        for ts, actor, event, detail in sh.DEMO_EVENTS:
            su._audit_append(c, event, actor, detail)
finally:
    su._now = real_now
with su._conn() as c:
    db_hashes = [r["entry_hash"] for r in c.execute("SELECT entry_hash FROM audit_log ORDER BY seq").fetchall()]
chain = sh.chain_build(sh.DEMO_EVENTS)
assert [x["hash"] for x in chain] == db_hashes, "the lab must use exactly the project's audit hash"
assert chain[0]["prev"] == su.GENESIS and chain[1]["prev"] == chain[0]["hash"]
assert sh.chain_verify(chain) == (True, None)
assert su.verify_audit() == (True, None)

edit_only = sh.chain_tamper(chain, 2, "contract stored, sha256 CHANGED", reforge=False)
assert sh.chain_verify(edit_only) == (False, 2)
assert chain[2]["detail"] != edit_only[2]["detail"], "tamper must not modify the original list"
head = chain[-1]["hash"]
s1 = sh.chain_status(edit_only, head)
assert not s1["chain_ok"] and s1["first_bad"] == 2 and s1["anchor_ok"]
forged = sh.chain_tamper(chain, 2, "contract stored, sha256 CHANGED", reforge=True)
s2 = sh.chain_status(forged, head)
assert s2["chain_ok"] and not s2["anchor_ok"], "a re-forged chain passes alone but must fail the anchor check"
assert forged[1]["hash"] == chain[1]["hash"] and forged[2]["hash"] != chain[2]["hash"] and forged[4]["hash"] != head
s0 = sh.chain_status(chain, head)
assert s0["chain_ok"] and s0["anchor_ok"]
# editing the last block without re-forging is also caught
assert sh.chain_verify(sh.chain_tamper(chain, 4, "x", False)) == (False, 4)

# ---------------------------------------------------------------------------------------------
# 3) AES-GCM, scrypt, JWT demos
# ---------------------------------------------------------------------------------------------
key = os.urandom(32)
r = sh.aes_demo("Salary: Rs 12 lakh", 1, 2, key)
assert r["key_bits"] == 256 and len(bytes.fromhex(r["nonce"])) == 12 and len(bytes.fromhex(r["tag"])) == 16
assert r["right_user"] == (True, "Salary: Rs 12 lakh")
assert r["other_user"][0] is False and "InvalidTag" in r["other_user"][1]
assert r["tampered"][0] is False
assert sh.aes_demo("same", 1, 2, key)["nonce"] != sh.aes_demo("same", 1, 2, key)["nonce"], "a nonce must never repeat"
assert len(bytes.fromhex(r["ciphertext"])) == len("Salary: Rs 12 lakh")

sc = sh.scrypt_demo("Sunshine#2026")
assert sc["rows"][0]["hash"] != sc["rows"][1]["hash"] and sc["rows"][0]["salt"] != sc["rows"][1]["salt"]
assert sc["memory_mib"] == 16.0
for row in sc["rows"]:                                              # same parameters as the real password hash
    assert su._hash_password("Sunshine#2026", bytes.fromhex(row["salt"])).hex() == row["hash"]
assert sc["mean_ms"] > 0 and sc["guesses_per_hour"] > 0

j = sh.jwt_demo()
assert j["header"]["alg"] == su.JWT_ALGORITHM == "HS256" and j["payload"]["role"] == "user"
assert j["genuine"][0] is True and j["manual_signature_matches"] is True
assert j["forged"][0] is False and "Signature" in j["forged"][1]
assert j["payload"]["exp"] - j["payload"]["iat"] == su.JWT_TTL_SECONDS

# ---------------------------------------------------------------------------------------------
# 4) Live status from a real (temporary) database, anchor and Bitcoin proof
# ---------------------------------------------------------------------------------------------
assert su.register_user("root@x.com", "Root-pass-99", True)[0]
assert su.register_user("alice@x.com", "Alice-pass-77", True)[0]
su.set_role("root@x.com", "admin")
alice = su.authenticate("alice@x.com", "Alice-pass-77")
su.store_document(alice["id"], "c.pdf", b"%PDF-1.4 test contract")
st0 = sh.live_status()
assert st0["ok"] and st0["ledger_n"] == 1 and st0["audit_n"] >= 5 and st0["ledger_ok"] and st0["audit_ok"]
assert st0["anchors"] == [] and st0["encrypted_files"] == 1, st0
anchor = su.create_anchor(cli=True)
anchor_path = su.ANCHOR_DIR / anchor["file"]
st1 = sh.live_status()
assert len(st1["anchors"]) == 1 and st1["anchors"][0]["signature_ok"] and st1["anchors"][0]["proof_state"] == "none"
# a Bitcoin-confirmed proof for this anchor (hand-built, same shape as a real one)
digest = hashlib.sha256(anchor_path.read_bytes()).digest()
d = hashlib.sha256(digest + b"X").digest()
root = hashlib.sha256(hashlib.sha256(b"Y" + d).digest()).digest()


def varuint(n):
    out = bytearray()
    while True:
        b7 = n & 0x7F
        n >>= 7
        out.append(b7 | (0x80 if n else 0))
        if not n:
            return bytes(out)


path_ops = b"\xf0" + varuint(1) + b"X" + b"\x08" + b"\xf1" + varuint(1) + b"Y" + b"\x08\x08"
attest = b"\x00" + oa.BITCOIN_TAG + varuint(len(varuint(978556))) + varuint(978556)
(anchor_path.with_name(anchor_path.name + ".ots")).write_bytes(
    oa.MAGIC + bytes([oa.VERSION, oa.OP_SHA256]) + digest + path_ops + attest)
st2 = sh.live_status()
assert st2["anchors"][0]["proof_state"] == "bitcoin" and st2["anchors"][0]["height"] == 978556
# a broken database state is reported, never raised
real_conn = su._conn
su._conn = lambda: (_ for _ in ()).throw(RuntimeError("no database"))
assert sh.live_status()["ok"] is False
su._conn = real_conn


# ---------------------------------------------------------------------------------------------
# 5) Render the whole page with a recording fake Streamlit
# ---------------------------------------------------------------------------------------------
class SessionState(dict):
    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(k)

    def __setattr__(self, k, v):
        self[k] = v


class FakeSt:
    def __init__(self):
        self.session_state = SessionState()
        self.inputs, self.clicks, self.out = {}, [], []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def columns(self, spec, **k):
        return [self] * (spec if isinstance(spec, int) else len(spec))

    def tabs(self, names):
        self.out.append(("tabs", "|".join(names)))
        return [self] * len(names)

    def expander(self, label, **k):
        self.out.append(("expander", label))
        return self

    def spinner(self, text=""):
        return self

    def container(self, **k):
        return self

    def _o(kind):
        def f(self, text="", *a, **k):
            self.out.append((kind, str(text)))
        return f
    markdown, write, caption, info, warning, success, error = (_o("md"), _o("md"), _o("md"), _o("md"), _o("md"),
                                                                _o("md"), _o("md"))

    def metric(self, label, value, **k):
        self.out.append(("md", "metric %s=%s" % (label, value)))

    def text_input(self, label, value="", key=None, **k):
        return self.inputs.get(key or label, value)

    def number_input(self, label, min_value=None, value=0, step=1, key=None, **k):
        return self.inputs.get(key or label, value)

    def selectbox(self, label, options, index=0, key=None, **k):
        return self.inputs.get(key or label, list(options)[index])

    def button(self, label, on_click=None, args=(), key=None, **k):
        hit = (key or label) in self.clicks
        if hit and on_click:
            on_click(*args)
        return hit

    def run(self, clicks=(), is_admin=False, **inputs):
        self.inputs.update(inputs)
        self.clicks, self.out = list(clicks), []
        sh.render_showcase(self, go_to=lambda p: self.session_state.update(page=p), is_admin=is_admin)
        return self

    def has(self, needle):
        return any(needle in t for _, t in self.out)


fake = FakeSt()
fake.run()
assert fake.has("Security &amp; Blockchain Lab") and fake.has("Overview|Hash chain lab|Encryption lab|Live system & Bitcoin|Examiner Q&A")
assert fake.has("AES-256-GCM") and fake.has("scrypt") and fake.has("Bitcoin-anchored"), "badge shows once a proof is confirmed"
assert fake.has("ALL CHECKS PASS") and fake.has("metric Ledger entries=1")
assert fake.has("confirmed, block 978556") and fake.has("Verify an anchor against the real Bitcoin blockchain")
assert fake.has("Chain check: PASS. Anchor check: PASS.")
for q, _ in sh.VIVA_QA:
    assert ("expander", q) in fake.out, q
for row in sh.algorithm_rows():
    assert row[0] in "".join(t for _, t in fake.out)
assert fake.has("lockout after %d wrong passwords" % su.MAX_FAILED_LOGINS)

# hash chain buttons (state is kept between runs like st.session_state)
fake.run(clicks=["lab_t1"])
assert fake.has("Chain check: FAIL at block 3") and not fake.has("Anchor check: PASS")
assert fake.has("<span class='tag'>BROKEN</span>") and fake.has("<span class='tag'>VALID</span>")
fake.run()                                                       # a later run without a click keeps the tampered chain
assert fake.has("Chain check: FAIL at block 3")
fake.run(clicks=["lab_t2"])
assert fake.has("anchor check: FAIL") and fake.has("recomputed every hash")
assert fake.has("<span class='tag'>HEAD DIFFERS</span>")
fake.run(clicks=["lab_t0"])
assert fake.has("Chain check: PASS. Anchor check: PASS.")
fake.run(lab_sha_a="x", lab_sha_b="x")
assert fake.has("0 of 256 output bits differ") and fake.has("identical text")
# text typed into the tamper box is escaped
fake.run(clicks=["lab_t1"], lab_tamper_text="<script>alert(1)</script>")
assert fake.has("&lt;script&gt;") and not fake.has("<script>alert")

# crypto lab
fake.run(clicks=["lab_aes_btn"], lab_msg="Salary: 12 lakh")
assert fake.has("InvalidTag") and fake.has("Salary: 12 lakh") and fake.has("nonce (12 bytes)")
fake.run(clicks=["lab_scrypt_btn"])
assert fake.has("Same password, different salt") and fake.has("16 MiB")
fake.run(clicks=["lab_jwt_btn"])
assert fake.has("Forged token") and fake.has("InvalidSignatureError")
fake.run(is_admin=True, clicks=["lab_to_dash"])
assert fake.session_state.get("page") == "security", "admins get a link to the dashboard"
fake.run(is_admin=False)
assert not fake.has("Open the admin Security dashboard")

# Bitcoin verification button, with fake explorers


class Resp:
    def __init__(self, body):
        self.buf = io.BytesIO(body)

    def read(self, n=-1):
        return self.buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


BH = "0000000000000000000" + "a" * 45


def explorer(root_hex, fail=False):
    def f(req, timeout=None):
        if fail:
            raise urllib.error.URLError("offline")
        if "/block-height/" in req.full_url:
            return Resp(BH.encode())
        return Resp(json.dumps({"id": BH, "height": 978556, "timestamp": 1764720000, "merkle_root": root_hex}).encode())
    return f


oa._urlopen = explorer(root[::-1].hex())
fake.run(clicks=["lab_btc_btn"])
assert fake.has("VERIFIED on Bitcoin") and fake.has(root[::-1].hex()) and fake.has(BH) and fake.has("blockstream.info/block/" + BH)
assert fake.has("IST")
oa._urlopen = explorer("ee" * 32)
fake.run(clicks=["lab_btc_btn"])
assert fake.has("FAILED") and fake.has("does NOT equal") and not fake.has("VERIFIED on Bitcoin")
oa._urlopen = explorer("", fail=True)
fake.run(clicks=["lab_btc_btn"])
assert fake.has("could not be reached") and fake.has(root[::-1].hex())

# a tampered anchor shows up in the live panel
anchor_path.write_text(anchor_path.read_text(encoding="utf-8").replace('"ledger_seq": 1', '"ledger_seq": 9'), encoding="utf-8")
fake.run()
assert fake.has("PROBLEM FOUND") and fake.has("NOT all verified")

# no database at all: the page still renders and explains
su._conn = lambda: (_ for _ in ()).throw(RuntimeError("no database"))
fake.run()
assert fake.has("Live status is not available yet") and fake.has("Examiner Q&A")
su._conn = real_conn

# ---------------------------------------------------------------------------------------------
# 6) app.py is wired to the lab; the viva sheet matches the page
# ---------------------------------------------------------------------------------------------
assert "import security_showcase as showcase" in APP_SOURCE
assert re.search(r'st\.button\("Security & Blockchain Lab".*args=\("lab",\)', APP_SOURCE)
assert 'elif st.session_state.page == "lab":' in APP_SOURCE and "showcase.render_showcase(" in APP_SOURCE
assert 'args=("lab",)' in APP_SOURCE and "Everything you can do" in APP_SOURCE
# polish: shared banner on every page, readable sidebar dropdowns, no Deploy button
assert APP_SOURCE.count("page_hero(") == 5, "one definition and four pages"      # def + home, ask, document, security
for title in ("Welcome to Legal Assist+", "Ask a Legal Question", "Analyze My Document", "Security dashboard"):
    assert re.search(r'page_hero\(\s*"' + re.escape(title) + '"', APP_SOURCE), title
assert 'section[data-testid="stSidebar"] [data-baseweb="select"] div { background-color: #1a3a5c !important; }' in APP_SOURCE
assert "-webkit-text-fill-color: #ffffff !important" in APP_SOURCE
assert 'st.radio(\n        "Filter by state (optional)"' in APP_SOURCE and 'key="language_select"' in APP_SOURCE
assert "stAppDeployButton" in APP_SOURCE and ".hero h1" in APP_SOURCE
assert "html.escape(title)" in APP_SOURCE and "html.escape(subtitle)" in APP_SOURCE and "html.escape(b)" in APP_SOURCE
assert "Edit + recompute all hashes" in sh.viva_markdown()
md = sh.viva_markdown()
for q, _ in sh.VIVA_QA:
    assert q in md
assert "Five-minute demo script" in md
assert VIVA_FILE.exists() and VIVA_FILE.read_text(encoding="utf-8") == md, "VIVA_SECURITY_QA.md is out of date with security_showcase.py"
# every parameter quoted on the page comes from the code
assert sh.SCRYPT_N == 2 ** 14 and sh.SCRYPT_R == 8 and sh.SCRYPT_P == 1
src = open(HERE / "security_utils.py", encoding="utf-8").read()
assert "n=2**14, r=8, p=1, dklen=32" in src

print("ALL SHOWCASE TESTS PASSED")
