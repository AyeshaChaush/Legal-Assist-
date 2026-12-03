"""
Legal Assist+ : public-blockchain anchoring with OpenTimestamps
----------------------------------------------------------------
Why: our ledger and audit log are hash chains. That is tamper-EVIDENT, but whoever controls this computer
could still rebuild a whole chain. A signed *anchor* (security_utils.create_anchor) freezes the chain heads;
this module then sends the SHA-256 of that anchor file to the free OpenTimestamps calendar servers. They
collect many such hashes into one Merkle tree and write its root into a Bitcoin transaction. After that,
nobody (including us) can claim the anchor was created later than that Bitcoin block, and nobody can alter it.

What is sent: only a 32-byte hash. No document, no user data, no file name.
What it needs: internet access and nothing else (Python standard library only, no wallet, no coins, no account).
What you get: data/anchors/<anchor>.json.ots, a standard OpenTimestamps proof file.

Life cycle of a proof (this is how OpenTimestamps works, not something we added):
  1. Right after stamping the proof is PENDING: a calendar server promises to include the hash in Bitcoin.
  2. Within about 12 hours the Bitcoin transaction is confirmed. Upgrade the proof once with the standard
     OpenTimestamps client (it fetches the finished proof from the calendar) and verify it with the client or
     on https://opentimestamps.org (drop the .json and the .ots files there).

Command line (from the project folder):
    python ots_anchor.py --stamp     # timestamp the newest anchor
    python ots_anchor.py --status    # show the proof state of every anchor

Honest limits: we do not run our own blockchain nodes. Bitcoin is used as a public notary. Until step 2
is done a proof is a promise by the calendar server, not yet a confirmed Bitcoin attestation.
"""

import hashlib
import sys
import urllib.error
import urllib.request
from pathlib import Path

import security_utils as su

# Fixed values of the OpenTimestamps file format
MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"
VERSION = 1
OP_SHA256 = 0x08
PENDING_TAG = bytes.fromhex("83dfe30d2ef90c8e")
BITCOIN_TAG = bytes.fromhex("0588960d73d71901")
_UNARY_OPS = {0x02, 0x03, 0x08, 0x67, 0xF2, 0xF3}    # sha1, ripemd160, sha256, keccak256, reverse, hexlify
_BINARY_OPS = {0xF0, 0xF1}                           # append, prepend (each carries a byte string)

CALENDARS = (
    "https://alice.btc.calendar.opentimestamps.org",
    "https://bob.btc.calendar.opentimestamps.org",
    "https://finney.calendar.eternitywall.com",
)
MAX_RESPONSE = 10 * 1024
TIMEOUT_SECONDS = 15

_urlopen = urllib.request.urlopen     # replaced in tests so that no network is needed


# ---------------------------------------------------------------------------------------------
# reading the binary format (just enough to check what a calendar sent and to show a status)
# ---------------------------------------------------------------------------------------------
class _Reader:
    def __init__(self, data: bytes, pos: int = 0):
        self.data, self.pos = data, pos

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise ValueError("proof is truncated")
        b = self.data[self.pos]
        self.pos += 1
        return b

    def raw(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise ValueError("proof is truncated")
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def varuint(self) -> int:
        value, shift = 0, 0
        while True:
            b = self.byte()
            value |= (b & 0x7F) << shift
            if not b & 0x80:
                return value
            shift += 7
            if shift > 63:
                raise ValueError("number too large")

    def varbytes(self, limit: int = MAX_RESPONSE) -> bytes:
        n = self.varuint()
        if n > limit:
            raise ValueError("field too long")
        return self.raw(n)


def _read_items(r: _Reader, found: list, depth: int = 0):
    """Reads one 'timestamp': a list of items, every item but the last one introduced by 0xff."""
    if depth > 256:
        raise ValueError("proof is nested too deeply")
    while True:
        tag = r.byte()
        more = False
        if tag == 0xFF:
            more = True
            tag = r.byte()
        if tag == 0x00:                                   # an attestation
            kind = r.raw(8)
            payload = _Reader(r.varbytes())
            if kind == PENDING_TAG:
                found.append({"type": "pending", "uri": payload.varbytes(1000).decode("utf-8", "replace")})
            elif kind == BITCOIN_TAG:
                found.append({"type": "bitcoin", "height": payload.varuint()})
            else:
                found.append({"type": "other"})
        elif tag in _UNARY_OPS:
            _read_items(r, found, depth + 1)
        elif tag in _BINARY_OPS:
            r.varbytes()
            _read_items(r, found, depth + 1)
        else:
            raise ValueError("unknown element 0x%02x in proof" % tag)
        if not more:
            return


def parse_fragment(body: bytes) -> list:
    """Checks a calendar's answer; returns its attestations. Raises ValueError if it is not a valid fragment."""
    r = _Reader(body)
    found = []
    _read_items(r, found)
    if r.pos != len(body):
        raise ValueError("unexpected extra bytes after the proof")
    if not found:
        raise ValueError("no attestation in the answer")
    return found


def read_proof(ots_bytes: bytes) -> dict:
    """Parses a complete .ots file: {'digest': hex of the stamped file, 'attestations': [...]}."""
    r = _Reader(ots_bytes)
    if r.raw(len(MAGIC)) != MAGIC:
        raise ValueError("not an OpenTimestamps proof")
    if r.varuint() != VERSION:
        raise ValueError("unsupported proof version")
    if r.byte() != OP_SHA256:
        raise ValueError("proof does not start with a SHA-256 digest")
    digest = r.raw(32)
    found = []
    _read_items(r, found)
    if r.pos != len(ots_bytes):
        raise ValueError("unexpected extra bytes after the proof")
    return {"digest": digest.hex(), "attestations": found}


# ---------------------------------------------------------------------------------------------
# stamping
# ---------------------------------------------------------------------------------------------
def _ots_path(anchor_path: Path) -> Path:
    return anchor_path.with_name(anchor_path.name + ".ots")


def stamp_file(path, calendars=CALENDARS, timeout: int = TIMEOUT_SECONDS) -> dict:
    """
    Sends SHA-256(file) to the calendars (the first one that answers with a valid proof wins) and writes
    <file>.ots next to it. Never overwrites an existing proof. Returns a dict with 'ok' and details.
    """
    path = Path(path)
    ots_file = _ots_path(path)
    if ots_file.exists():
        return {"ok": False, "already": True, "errors": {}, "ots_file": ots_file.name,
                "message": f"{ots_file.name} already exists."}
    digest = hashlib.sha256(path.read_bytes()).digest()
    errors = {}
    for cal in calendars:
        req = urllib.request.Request(
            cal.rstrip("/") + "/digest", data=digest, method="POST",
            headers={"Accept": "application/vnd.opentimestamps.v1",
                     "Content-Type": "application/x-www-form-urlencoded",
                     "User-Agent": "LegalAssistPlus-anchor/1.0"},
        )
        try:
            with _urlopen(req, timeout=timeout) as resp:
                body = resp.read(MAX_RESPONSE + 1)
            if len(body) > MAX_RESPONSE:
                raise ValueError("answer is unexpectedly large")
            attestations = parse_fragment(body)
        except (urllib.error.URLError, OSError, ValueError) as e:
            errors[cal] = str(getattr(e, "reason", None) or e)[:200]
            continue
        proof = MAGIC + bytes([VERSION, OP_SHA256]) + digest + body
        read_proof(proof)                                  # self-check before anything is written
        tmp = ots_file.with_name(ots_file.name + ".tmp")
        tmp.write_bytes(proof)
        tmp.replace(ots_file)
        return {"ok": True, "calendar": cal, "ots_file": ots_file.name, "sha256": digest.hex(),
                "attestations": attestations, "errors": errors}
    return {"ok": False, "errors": errors, "message": "No calendar server answered with a valid proof."}


def proof_status(anchor_path) -> dict:
    """State of the proof that belongs to one anchor file, for the dashboard and the command line."""
    anchor_path = Path(anchor_path)
    ots_file = _ots_path(anchor_path)
    if not ots_file.exists():
        return {"state": "none", "text": "not timestamped"}
    try:
        proof = read_proof(ots_file.read_bytes())
    except (OSError, ValueError) as e:
        return {"state": "invalid", "text": f"proof file unreadable ({e})"}
    try:
        current = hashlib.sha256(anchor_path.read_bytes()).hexdigest()
    except OSError:
        return {"state": "invalid", "text": "anchor file missing"}
    if current != proof["digest"]:
        return {"state": "mismatch", "text": "anchor file was changed after it was timestamped"}
    kinds = [a["type"] for a in proof["attestations"]]
    if "bitcoin" in kinds:
        h = next(a["height"] for a in proof["attestations"] if a["type"] == "bitcoin")
        return {"state": "bitcoin", "height": h,
                "text": f"contains a Bitcoin attestation (block {h}); verify it at opentimestamps.org"}
    return {"state": "pending",
            "text": "submitted; waiting for the Bitcoin confirmation (usually under 12 hours), then upgrade the proof"}


def stamp_newest_anchor(actor=None, *, cli: bool = False, calendars=CALENDARS, timeout: int = TIMEOUT_SECONDS) -> dict:
    """Admin only (or cli=True). Timestamps the newest anchor, but only if that anchor still verifies."""
    if not cli:
        su._require_admin(actor)
    anchors = [a for a in su.list_anchors() if not a.get("unreadable")]
    if not anchors:
        raise ValueError("There is no anchor yet. Create an anchor first.")
    newest = anchors[-1]
    check = next((x for x in su.verify_anchors() if x["file"] == newest["file"]), None)
    if check is None or check["status"] != "ok":
        raise ValueError("The newest anchor does not verify (" + (check["status"] if check else "missing")
                         + "), so it will not be timestamped.")
    res = stamp_file(su.ANCHOR_DIR / newest["file"], calendars=calendars, timeout=timeout)
    res["anchor"] = newest["file"]
    who = "cli" if cli else actor
    if res["ok"]:
        su.audit("anchor_timestamped", who, f"file={newest['file']} calendar={res['calendar']}")
    elif not res.get("already"):
        su.audit("anchor_timestamp_failed", who, f"file={newest['file']}")
    return res


def _cli(argv) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Timestamp anchors on the Bitcoin blockchain via OpenTimestamps")
    p.add_argument("--stamp", action="store_true", help="timestamp the newest anchor")
    p.add_argument("--status", action="store_true", help="show the proof state of every anchor")
    args = p.parse_args(argv)
    if not (args.stamp or args.status):
        print(__doc__)
        return 0
    su.init_db()
    if args.stamp:
        try:
            res = stamp_newest_anchor(cli=True)
        except ValueError as e:
            print(str(e))
            return 1
        if res["ok"]:
            print(f"Timestamp requested for {res['anchor']} via {res['calendar']}")
            print(f"Proof file: {su.ANCHOR_DIR / res['ots_file']}")
            print("State: pending. Within about 12 hours it is written into Bitcoin; then run the OpenTimestamps")
            print("client's 'ots upgrade' on the .ots file, or verify at https://opentimestamps.org .")
        elif res.get("already"):
            print(res["message"])
        else:
            print(res["message"])
            for cal, err in res["errors"].items():
                print(f"  {cal}: {err}")
            return 1
    if args.status:
        anchors = [a for a in su.list_anchors() if not a.get("unreadable")]
        if not anchors:
            print("No anchors yet.")
        for a in anchors:
            print(f"{a['file']}: {proof_status(su.ANCHOR_DIR / a['file'])['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
