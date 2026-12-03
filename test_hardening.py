"""Tests for the security hardening in security_utils.py: lockout, admin role, audit log,
upload checks, anchors, integrity certificates, concurrency, upgrade from the old database."""
import os, sys, io, json, time, shutil, sqlite3, hashlib, tempfile, threading, contextlib
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.chdir(tmp)

import security_utils as su
m, j = su.generate_keys()
os.environ["APP_MASTER_KEY"], os.environ["JWT_SECRET"] = m, j


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    return False


def sql(q, *args):
    with sqlite3.connect(su.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        return c.execute(q, args).fetchall()


# ---------------------------------------------------------------
# 0) UPGRADE: a database made by the old Phase 5 code keeps working
# ---------------------------------------------------------------
Path("data").mkdir()
old = sqlite3.connect(su.DB_PATH)
old.executescript("""
CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, pw_salt BLOB NOT NULL,
    pw_hash BLOB NOT NULL, role TEXT NOT NULL DEFAULT 'user', consent_at INTEGER NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE documents (id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, original_name TEXT NOT NULL,
    sha256 TEXT NOT NULL, path TEXT NOT NULL, uploaded_at INTEGER NOT NULL, FOREIGN KEY(user_id) REFERENCES users(id));
CREATE TABLE ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT NOT NULL, doc_sha256 TEXT NOT NULL,
    prev_hash TEXT NOT NULL, entry_hash TEXT NOT NULL, ts INTEGER NOT NULL);
""")
salt = b"S" * 16
old.execute("INSERT INTO users (email, pw_salt, pw_hash, consent_at, created_at) VALUES (?,?,?,?,?)",
            ("old@x.com", salt, su._hash_password("oldpassword1", salt), 1, 1))
prev = "0" * 64
for n in range(2):                                  # two ledger entries written the way the old code wrote them
    doc, sha, ts = f"olddoc{n}", hashlib.sha256(f"file{n}".encode()).hexdigest(), 1000 + n
    entry = hashlib.sha256(f"{prev}|{doc}|{sha}|{ts}".encode()).hexdigest()
    old.execute("INSERT INTO ledger (doc_id, doc_sha256, prev_hash, entry_hash, ts) VALUES (?,?,?,?,?)",
                (doc, sha, prev, entry, ts))
    prev = entry
old.commit(); old.close()

su.init_db()                                        # adds the new tables, touches nothing else
assert su.verify_ledger() == (True, None), "old ledger no longer verifies"
assert su.verify_audit() == (True, None)
u_old, msg = su.login("old@x.com", "oldpassword1")
assert u_old and u_old["role"] == "user", msg
d_old = su.store_document(u_old["id"], "after_upgrade.pdf", b"%PDF-1.4 new doc")
assert su.verify_ledger() == (True, None) and len(sql("SELECT * FROM ledger")) == 3
su.init_db()                                        # running it again is harmless
assert su.verify_ledger() == (True, None)

# ---------------------------------------------------------------
# 1) password policy
# ---------------------------------------------------------------
assert not su.register_user("c@x.com", "password123", True)[0]          # common
assert not su.register_user("c@x.com", "aaaaaaaaaa", True)[0]           # repetitive
assert not su.register_user("c@x.com", "short", True)[0]
assert not su.register_user("c@x.com", "c@x.com", True)[0]              # same as email
assert su.register_user("alice@x.com", "Alice-pass-77", True)[0]
assert su.register_user("bob@x.com", "Bob-pass-88", True)[0]
assert su.register_user("root@x.com", "Root-pass-99", True)[0]

# ---------------------------------------------------------------
# 2) login lockout
# ---------------------------------------------------------------
clock = [int(time.time())]
su._now = lambda: clock[0]

u, msg = su.login("alice@x.com", "wrong-1")
assert u is None and msg == "Incorrect email or password."
assert su.login("", "x")[0] is None
for k in range(3):
    assert su.login("alice@x.com", f"wrong-{k + 2}")[0] is None
u, msg = su.login("alice@x.com", "wrong-5")                              # 5th failure locks
assert u is None and "locked" in msg and "15" in msg, msg
u, msg = su.login("alice@x.com", "Alice-pass-77")                        # right password, but locked
assert u is None and "try again in" in msg, msg
clock[0] += 14 * 60
assert su.login("alice@x.com", "Alice-pass-77")[0] is None               # still locked at 14 minutes
clock[0] += 61
u, msg = su.login("alice@x.com", "Alice-pass-77")                        # lock expired
assert u and msg == "ok"
for k in range(4):
    su.login("alice@x.com", "nope")
assert su.login("alice@x.com", "Alice-pass-77")[0]                       # 4 failures then success: counter cleared
for k in range(4):
    su.login("alice@x.com", "nope")
clock[0] += 16 * 60                                                      # failures older than the window are forgotten
assert su.login("alice@x.com", "nope")[0] is None
assert su._lock_remaining(su._pseudonym("alice@x.com")) == 0
# an email with no account locks the same way (no way to find out who is registered)
for k in range(5):
    r = su.login("ghost@x.com", "whatever1")
assert "locked" in r[1]
assert su.login("ghost@x.com", "whatever1")[1].startswith("Too many failed attempts. Please try again")
# the lock table holds only pseudonyms, never an email address
assert not any("@" in str(row["who"]) for row in sql("SELECT who FROM login_attempts"))

# ---------------------------------------------------------------
# 3) admin role
# ---------------------------------------------------------------
alice = su.authenticate("alice@x.com", "Alice-pass-77")
root = su.authenticate("root@x.com", "Root-pass-99")
assert not su.is_admin(alice["id"]) and not su.is_admin(None) and not su.is_admin(99999)
for fn, args in ((su.admin_overview, ()), (su.list_locked, ()), (su.read_audit, ()),
                 (su.create_anchor, ()), (su.run_integrity_checks, ()),
                 (su.unlock_account, ("alice@x.com",))):
    assert raises(PermissionError, fn, alice, *args), fn.__name__
    assert raises(PermissionError, fn, None, *args), fn.__name__
forged = {"id": alice["id"], "email": "alice@x.com", "role": "admin"}      # a forged role claim changes nothing
assert raises(PermissionError, su.admin_overview, forged)
assert raises(ValueError, su.set_role, "root@x.com", "superuser")
assert su.set_role("root@x.com", "admin") and not su.set_role("nobody@x.com", "admin")
root = su.authenticate("root@x.com", "Root-pass-99")
assert root["role"] == "admin" and su.is_admin(root["id"])
ov = su.admin_overview(root)
assert ov["users"] == 4 and ov["admins"] == 1 and ov["anchors"] == 0
for k in range(5):
    su.login("bob@x.com", "bad-bad-1")
locked_now = su.list_locked(root)
assert sorted(str(x["email"]) for x in locked_now) == ["None", "bob@x.com"]      # the unknown "ghost" lock has no account
assert all(x["seconds_left"] > 0 for x in locked_now)
assert su.unlock_account(root, "bob@x.com") is True
assert [x["email"] for x in su.list_locked(root)] == [None]
assert su.unlock_account(root, "ghost@x.com") is True and su.list_locked(root) == []
assert su.login("bob@x.com", "Bob-pass-88")[0]
su.set_role("root@x.com", "user")                                          # demotion is immediate
assert raises(PermissionError, su.admin_overview, root)
su.set_role("root@x.com", "admin")

# ---------------------------------------------------------------
# 4) audit log: chained, private, tamper-evident
# ---------------------------------------------------------------
bob = su.authenticate("bob@x.com", "Bob-pass-88")
doc = su.store_document(bob["id"], "secret_contract_name.pdf", b"%PDF-1.4 bob's secret")
events = [r["event"] for r in su.read_audit(root, 500)]
for must in ("register", "login_ok", "login_fail", "lockout", "login_blocked", "upload", "admin_unlock", "role_change"):
    assert must in events, must
assert su.verify_audit() == (True, None)
dump = json.dumps([dict(r) for r in sql("SELECT * FROM audit_log")])
for private in ("@", "secret_contract_name", "Alice-pass", "Bob-pass", "wrong-", "nope"):
    assert private not in dump, f"audit log leaks {private!r}"
newest = su.read_audit(root, 1)[0]
assert newest["who"] in ("system", "cli") or "@" in newest["who"] or newest["who"].startswith(("u:", "deleted"))

seq_mid = sql("SELECT seq FROM audit_log ORDER BY seq")[len(sql("SELECT seq FROM audit_log")) // 2]["seq"]
with sqlite3.connect(su.DB_PATH) as c:                                      # edit one entry
    c.execute("UPDATE audit_log SET detail='edited' WHERE seq=?", (seq_mid,))
assert su.verify_audit() == (False, seq_mid)
with sqlite3.connect(su.DB_PATH) as c:
    c.execute("UPDATE audit_log SET detail=(SELECT detail FROM audit_log WHERE seq=?) WHERE seq=?", (seq_mid, seq_mid))
# restore the real text by rebuilding the whole chain honestly (test helper), then try deleting an entry
def rechain_audit():
    with sqlite3.connect(su.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        prev = su.GENESIS
        for r in c.execute("SELECT * FROM audit_log ORDER BY seq").fetchall():
            h = su._audit_hash(prev, r["ts"], r["actor"], r["event"], r["detail"])
            c.execute("UPDATE audit_log SET prev_hash=?, entry_hash=? WHERE seq=?", (prev, h, r["seq"]))
            prev = h
rechain_audit()
assert su.verify_audit() == (True, None)
with sqlite3.connect(su.DB_PATH) as c:                                      # remove one entry
    c.execute("DELETE FROM audit_log WHERE seq=?", (seq_mid,))
assert su.verify_audit()[0] is False
rechain_audit()
assert su.verify_audit() == (True, None)

# ---------------------------------------------------------------
# 5) upload checks
# ---------------------------------------------------------------
good = b"%PDF-1.7\n" + b"x" * 100
assert su.validate_upload("a.pdf", good) == (True, "ok")
assert su.validate_upload("A.PDF", good)[0]
assert not su.validate_upload("a.pdf", b"")[0]
assert "too large" in su.validate_upload("a.pdf", good + b"x" * su.MAX_UPLOAD_BYTES)[1]
assert "Only PDF" in su.validate_upload("a.exe", good)[1] and "Only PDF" in su.validate_upload("a.pdf.txt", good)[1]
assert "real PDF" in su.validate_upload("a.pdf", b"MZ\x90\x00 not a pdf at all")[1]
assert raises(ValueError, su.store_document, bob["id"], "big.pdf", b"%PDF-" + b"x" * su.MAX_UPLOAD_BYTES)
su.MAX_DOCS_PER_USER = len(su.list_documents(bob["id"])) + 1
su.store_document(bob["id"], "one-more.pdf", good)
assert raises(ValueError, su.store_document, bob["id"], "over-limit.pdf", good)
su.MAX_DOCS_PER_USER = 20

# ---------------------------------------------------------------
# 6) anchors (the "blockchain-style" part)
# ---------------------------------------------------------------
assert raises(PermissionError, su.create_anchor, alice)
a1 = su.create_anchor(root)
assert Path("data/anchors", a1["file"]).exists() and a1["ledger_seq"] == len(sql("SELECT * FROM ledger"))
assert [x["status"] for x in su.verify_anchors()] == ["ok"]
assert su.run_integrity_checks(root)["ledger_ok"] is True

# 6a) an attacker who rewrites the WHOLE ledger consistently still fails the anchor check
rows = sql("SELECT * FROM ledger ORDER BY seq")
with sqlite3.connect(su.DB_PATH) as c:
    prev = su.GENESIS
    for r in rows:
        sha = "ab" * 32 if r["seq"] == 2 else r["doc_sha256"]
        h = hashlib.sha256(f"{prev}|{r['doc_id']}|{sha}|{r['ts']}".encode()).hexdigest()
        c.execute("UPDATE ledger SET doc_sha256=?, prev_hash=?, entry_hash=? WHERE seq=?", (sha, prev, h, r["seq"]))
        prev = h
assert su.verify_ledger() == (True, None), "the forged chain is internally consistent (that is the point)"
res = su.verify_anchors()[0]
assert res["status"] != "ok" and "changed after the anchor" in res["status"], res
chk = su.run_integrity_checks(root)
assert any(x["status"] != "ok" for x in chk["anchors"])
assert "integrity_failure" in [r["event"] for r in su.read_audit(root, 20)]
assert raises(ValueError, su.create_anchor, root)                 # the chain looks consistent, but an old anchor disagrees
assert len(list(Path("data/anchors").glob("*.json"))) == 1       # so nothing was blessed
# put the ledger back the way it was, to continue testing
with sqlite3.connect(su.DB_PATH) as c:
    for r in rows:
        c.execute("UPDATE ledger SET doc_sha256=?, prev_hash=?, entry_hash=? WHERE seq=?",
                  (r["doc_sha256"], r["prev_hash"], r["entry_hash"], r["seq"]))
assert su.verify_ledger() == (True, None) and su.verify_anchors()[0]["status"] == "ok"

# two anchors taken in the same second (same fake clock) never overwrite each other
a1b = su.create_anchor(root)
assert a1b["file"] != a1["file"] and Path("data/anchors", a1["file"]).exists()
Path("data/anchors", a1b["file"]).unlink()

# 6b) a plainly broken chain refuses to be anchored
with sqlite3.connect(su.DB_PATH) as c:
    c.execute("UPDATE ledger SET doc_sha256='00' WHERE seq=1")
assert raises(ValueError, su.create_anchor, root)
with sqlite3.connect(su.DB_PATH) as c:
    c.execute("UPDATE ledger SET doc_sha256=? WHERE seq=1", (rows[0]["doc_sha256"],))
assert su.verify_ledger() == (True, None)

# 6c) editing an anchor file, or signing with another key, is detected
p = Path("data/anchors", a1["file"])
good_text = p.read_text()
d = json.loads(good_text); d["ledger_head"] = "f" * 64; p.write_text(json.dumps(d))
assert "signature invalid" in su.verify_anchors()[0]["status"]
p.write_text(good_text)
assert su.verify_anchors()[0]["status"] == "ok"
saved_key = os.environ["APP_MASTER_KEY"]
os.environ["APP_MASTER_KEY"] = su.generate_keys()[0]
assert "signature invalid" in su.verify_anchors()[0]["status"]
os.environ["APP_MASTER_KEY"] = saved_key
p.write_text("{ not json")
assert su.verify_anchors()[0]["status"] == "file unreadable"
p.write_text(good_text)

# ---------------------------------------------------------------
# 7) integrity certificates
# ---------------------------------------------------------------
pdf = b"%PDF-1.4 certificate test document"
cd_ = su.store_document(bob["id"], "cert.pdf", pdf) if len(su.list_documents(bob["id"])) < su.MAX_DOCS_PER_USER else None
a2 = su.create_anchor(root)                                           # anchor taken after the upload
cert = su.integrity_certificate(bob["id"], cd_)
assert cert["file_intact"] and cert["ledger_entry_ok"] and cert["chain_ok"]
assert cert["sha256"] == hashlib.sha256(pdf).hexdigest() and a2["file"] in cert["anchored_by"]
assert su.verify_certificate(cert) == (True, [])
assert su.file_matches_certificate(cert, pdf) and not su.file_matches_certificate(cert, pdf + b"!")
assert raises(PermissionError, su.integrity_certificate, alice["id"], cd_)     # only the owner can ask
bad = dict(cert, sha256="00" * 32)
ok, problems = su.verify_certificate(bad)
assert not ok and "signature invalid" in problems
bad = dict(cert, ledger_entry_hash="11" * 32)
assert not su.verify_certificate(bad)[0]
assert su.verify_certificate("nonsense")[0] is False and su.verify_certificate({})[0] is False
assert su.verify_certificate(dict(cert, ledger_seq=[1, 2]))[0] is False       # odd types never crash it
cert_json = json.loads(json.dumps(cert))                              # survives being saved as a file
assert su.verify_certificate(cert_json) == (True, [])
enc = Path("data/secure_uploads", str(bob["id"]), f"{cd_}.enc")        # tamper with the stored file
raw = bytearray(enc.read_bytes()); raw[20] ^= 1; enc.write_bytes(bytes(raw))
assert su.integrity_certificate(bob["id"], cd_)["file_intact"] is False
assert su.delete_document(bob["id"], cd_)                              # delete it; the old certificate still verifies
assert su.verify_certificate(cert_json) == (True, [])

# ---------------------------------------------------------------
# 8) many writers at once: no errors, chains stay valid
# ---------------------------------------------------------------
errors = []
def worker(n):
    try:
        for k in range(4):
            su.audit("load_test", f"t{n}", str(k))
            su.store_document(alice["id"], f"w{n}-{k}.pdf", b"%PDF-1.4 " + f"{n}-{k}".encode())
    except Exception as e:                                               # pragma: no cover
        errors.append(repr(e))
su.MAX_DOCS_PER_USER = 1000
threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
[t.start() for t in threads]; [t.join() for t in threads]
assert not errors, errors
assert su.verify_ledger() == (True, None) and su.verify_audit() == (True, None)
assert len(sql("SELECT * FROM audit_log WHERE event='load_test'")) == 24

# ---------------------------------------------------------------
# 9) erasure and the audit trail, keys, command line
# ---------------------------------------------------------------
su.delete_all_user_data(bob["id"])
assert su.login("bob@x.com", "Bob-pass-88")[0] is None
ev = su.read_audit(root, 50)
assert any(e["event"] == "account_deleted" and e["who"].startswith("deleted user #") for e in ev)
assert su.verify_audit() == (True, None) and su.verify_ledger() == (True, None)
assert su._pseudonym("A@x.com") == su._pseudonym(" a@x.com ") and su._pseudonym("a@x.com") != su._pseudonym("b@x.com")
k0 = su._pseudonym("a@x.com"); os.environ["APP_MASTER_KEY"] = su.generate_keys()[0]
assert su._pseudonym("a@x.com") != k0
os.environ["APP_MASTER_KEY"] = saved_key

def cli(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = su._cli(list(args))
    return code, buf.getvalue()

assert cli("--make-admin", "alice@x.com")[0] == 0 and su.is_admin(alice["id"])
assert cli("--remove-admin", "alice@x.com")[0] == 0 and not su.is_admin(alice["id"])
assert cli("--make-admin", "nobody@x.com")[0] == 1
code, out = cli("--verify"); assert code == 0 and "Document ledger : OK" in out and "Audit log       : OK" in out
code, out = cli("--anchor"); assert code == 0 and "Anchor written" in out
for k in range(5):
    su.login("alice@x.com", "bad-bad-bad")
assert "Lockout cleared" in cli("--unlock", "alice@x.com")[1]
with sqlite3.connect(su.DB_PATH) as c:
    c.execute("UPDATE ledger SET doc_sha256='dead' WHERE seq=1")
code, out = cli("--verify"); assert code == 2 and "BROKEN" in out
code, out = cli(); assert code == 0 and "Security layer" in out

print("ALL HARDENING TESTS PASSED")
shutil.rmtree(tmp, ignore_errors=True)
