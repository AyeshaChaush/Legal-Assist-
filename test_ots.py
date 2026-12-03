"""Tests for ots_anchor.py (OpenTimestamps anchoring). No network: the calendar servers are replaced by stand-ins."""
import os, sys, io, json, hashlib, tempfile, urllib.error
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.chdir(tmp)

import security_utils as su
import ots_anchor as oa

m, j = su.generate_keys()
os.environ["APP_MASTER_KEY"], os.environ["JWT_SECRET"] = m, j


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    return False


# ---- helpers that build calendar answers the way the OpenTimestamps format writes them
def varuint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def varbytes(b):
    return varuint(len(b)) + b


def pending(uri):
    return b"\x00" + oa.PENDING_TAG + varbytes(varbytes(uri.encode()))


def bitcoin(height):
    return b"\x00" + oa.BITCOIN_TAG + varbytes(varuint(height))


ALICE = oa.CALENDARS[0]
# append 16 bytes, sha256, prepend 4 bytes, sha256, pending attestation (the shape of a real calendar answer)
FRAGMENT = b"\xf0" + varbytes(b"0123456789abcdef") + b"\x08" + b"\xf1" + varbytes(b"tail") + b"\x08" + pending(ALICE)


class FakeResponse:
    def __init__(self, body):
        self.buf = io.BytesIO(body)

    def read(self, n=-1):
        return self.buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeNet:
    """Answers per calendar: bytes = a valid answer, an Exception = a failure. Records every request."""
    def __init__(self, answers):
        self.answers, self.requests = answers, []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        base = req.full_url[: -len("/digest")]
        a = self.answers[base]
        if isinstance(a, Exception):
            raise a
        return FakeResponse(a)


# ------------------------------------------------------------------------------------------
# 1) the reader understands the format
# ------------------------------------------------------------------------------------------
assert oa.parse_fragment(FRAGMENT) == [{"type": "pending", "uri": ALICE}]
two = b"\xff" + pending("https://bob.example") + bitcoin(700123)                    # two branches (0xff = more follow)
assert oa.parse_fragment(two) == [{"type": "pending", "uri": "https://bob.example"}, {"type": "bitcoin", "height": 700123}]
assert oa.parse_fragment(b"\x00" + bytes(8) + varbytes(b"zz")) == [{"type": "other"}]   # an attestation we do not know
assert oa.parse_fragment(b"\xff" + b"\xf0" + varbytes(b"x") + pending("u") + pending("v")) == \
    [{"type": "pending", "uri": "u"}, {"type": "pending", "uri": "v"}]
for bad in (b"", b"\x00", FRAGMENT[:-3], FRAGMENT + b"\x00", b"\x99", b"<html>not a proof</html>", b"\xff"):
    assert raises(ValueError, oa.parse_fragment, bad), bad
assert raises(ValueError, oa.parse_fragment, b"\xf0" * 400 + pending("x"))             # absurd nesting is refused
assert raises(ValueError, oa.parse_fragment, b"\xf0" + varuint(2_000_000))              # absurd field size is refused

# ------------------------------------------------------------------------------------------
# 2) a real set-up: an admin, a document, an anchor
# ------------------------------------------------------------------------------------------
su.init_db()
assert su.register_user("root@x.com", "Root-pass-99", True)[0]
assert su.register_user("alice@x.com", "Alice-pass-77", True)[0]
su.set_role("root@x.com", "admin")
root = su.authenticate("root@x.com", "Root-pass-99")
alice = su.authenticate("alice@x.com", "Alice-pass-77")
su.store_document(alice["id"], "c.pdf", b"%PDF-1.4 test contract")

assert raises(ValueError, oa.stamp_newest_anchor, root)                                # no anchor yet
a1 = su.create_anchor(root)
anchor1 = su.ANCHOR_DIR / a1["file"]
assert oa.proof_status(anchor1)["state"] == "none"

# ------------------------------------------------------------------------------------------
# 3) stamping: request format, file layout, self-check
# ------------------------------------------------------------------------------------------
assert raises(PermissionError, oa.stamp_newest_anchor, alice)                          # normal users cannot
assert raises(PermissionError, oa.stamp_newest_anchor, None)
net = FakeNet({ALICE: FRAGMENT})
oa._urlopen = net
res = oa.stamp_newest_anchor(root)
assert res["ok"] and res["calendar"] == ALICE and res["anchor"] == a1["file"], res
digest = hashlib.sha256(anchor1.read_bytes()).digest()
req = net.requests[0]
assert req.full_url == ALICE + "/digest" and req.get_method() == "POST" and req.data == digest      # only the hash is sent
assert req.get_header("Accept") == "application/vnd.opentimestamps.v1"
assert req.get_header("Content-type") == "application/x-www-form-urlencoded"
assert len(net.requests) == 1                                                          # the first good answer is enough
ots = (su.ANCHOR_DIR / (a1["file"] + ".ots")).read_bytes()
assert ots == oa.MAGIC + b"\x01\x08" + digest + FRAGMENT                              # exact .ots layout
proof = oa.read_proof(ots)
assert proof["digest"] == digest.hex() and proof["attestations"] == [{"type": "pending", "uri": ALICE}]
st = oa.proof_status(anchor1)
assert st["state"] == "pending" and "Bitcoin" in st["text"]
assert "anchor_timestamped" in [r["event"] for r in su.read_audit(root)]
assert su.run_integrity_checks(root)["anchors"][0]["status"] == "ok"                  # the .ots file is not mistaken for an anchor
assert [x["file"] for x in su.list_anchors()] == [a1["file"]]

# stamping twice never overwrites the proof
res2 = oa.stamp_newest_anchor(root)
assert not res2["ok"] and res2.get("already") and (su.ANCHOR_DIR / (a1["file"] + ".ots")).read_bytes() == ots

# the anchor file edited after stamping is detected
original = anchor1.read_text(encoding="utf-8")
anchor1.write_text(original.replace('"version": 1', '"version": 1 '), encoding="utf-8")
assert oa.proof_status(anchor1)["state"] == "mismatch"
anchor1.write_text(original, encoding="utf-8")
assert oa.proof_status(anchor1)["state"] == "pending"

# a proof that has been upgraded (contains a Bitcoin attestation) is reported as such
upgraded = oa.MAGIC + b"\x01\x08" + digest + b"\xf0" + varbytes(b"zz") + b"\x08" + bitcoin(912345)
(su.ANCHOR_DIR / (a1["file"] + ".ots")).write_bytes(upgraded)
st = oa.proof_status(anchor1)
assert st["state"] == "bitcoin" and st["height"] == 912345 and "912345" in st["text"]
(su.ANCHOR_DIR / (a1["file"] + ".ots")).write_bytes(b"garbage")
assert oa.proof_status(anchor1)["state"] == "invalid"
(su.ANCHOR_DIR / (a1["file"] + ".ots")).write_bytes(ots)

# ------------------------------------------------------------------------------------------
# 4) failures: fallbacks, nothing written, refusal on a broken anchor
# ------------------------------------------------------------------------------------------
su.store_document(alice["id"], "d.pdf", b"%PDF-1.4 second contract")
a2 = su.create_anchor(root)
anchor2 = su.ANCHOR_DIR / a2["file"]
BOB, FIN = oa.CALENDARS[1], oa.CALENDARS[2]

net = FakeNet({ALICE: urllib.error.URLError("no route"), BOB: b"<html>captcha</html>", FIN: FRAGMENT})
oa._urlopen = net
res = oa.stamp_newest_anchor(root)                                                     # first two fail, the third answers
assert res["ok"] and res["calendar"] == FIN and set(res["errors"]) == {ALICE, BOB}, res
assert [r.full_url for r in net.requests] == [c + "/digest" for c in oa.CALENDARS]

su.store_document(alice["id"], "e.pdf", b"%PDF-1.4 third contract")
a3 = su.create_anchor(root)
anchor3 = su.ANCHOR_DIR / a3["file"]
net = FakeNet({c: urllib.error.URLError("offline") for c in oa.CALENDARS})
oa._urlopen = net
res = oa.stamp_newest_anchor(root)
assert not res["ok"] and len(res["errors"]) == 3
assert not (su.ANCHOR_DIR / (a3["file"] + ".ots")).exists() and not list(su.ANCHOR_DIR.glob("*.tmp"))   # nothing half-written
assert "anchor_timestamp_failed" in [r["event"] for r in su.read_audit(root)]

big = FakeNet({c: b"\x00" * (oa.MAX_RESPONSE + 5) for c in oa.CALENDARS})              # an oversized answer is refused
oa._urlopen = big
assert not oa.stamp_newest_anchor(root)["ok"]

# an anchor file that was edited (its signature no longer matches) is never timestamped
oa._urlopen = FakeNet({ALICE: FRAGMENT, BOB: FRAGMENT, FIN: FRAGMENT})
text3 = anchor3.read_text(encoding="utf-8")
forged = json.loads(text3)
forged["ledger_head"] = "0" * 64
anchor3.write_text(json.dumps(forged, indent=2), encoding="utf-8")
assert raises(ValueError, oa.stamp_newest_anchor, root)
assert not (su.ANCHOR_DIR / (a3["file"] + ".ots")).exists()
anchor3.write_text(text3, encoding="utf-8")

# ------------------------------------------------------------------------------------------
# 5) command line
# ------------------------------------------------------------------------------------------
import contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = oa._cli(["--status"])
out = buf.getvalue()
assert rc == 0 and a1["file"] in out and a3["file"] in out and "not timestamped" in out
with contextlib.redirect_stdout(io.StringIO()):
    assert oa._cli([]) == 0

print("ALL OTS TESTS PASSED")
