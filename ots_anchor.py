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
    python ots_anchor.py --verify-bitcoin   # replay every proof and compare it with the real Bitcoin block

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


# ---------------------------------------------------------------------------------------------
# independent verification against the real Bitcoin chain
# ---------------------------------------------------------------------------------------------
# A confirmed proof is a recipe: start with SHA-256(anchor file), apply the listed operations (append / prepend
# bytes, SHA-256) and you must arrive at the Merkle root of one specific Bitcoin block. We replay the recipe
# ourselves and then compare the result with the Merkle root that a public block explorer reports for that block.
# Only the block height is sent over the network.
EXPLORERS = ("https://blockstream.info/api", "https://mempool.space/api")
MAX_EXPLORER_RESPONSE = 200 * 1024


def _apply_unary(op: int, d: bytes) -> bytes:
    if op == 0x08:
        return hashlib.sha256(d).digest()
    if op == 0x02:
        return hashlib.sha1(d).digest()
    if op == 0x03:
        h = hashlib.new("ripemd160")          # may be missing in some OpenSSL builds: then the branch is skipped
        h.update(d)
        return h.digest()
    if op == 0xF2:
        return d[::-1]
    if op == 0xF3:
        return d.hex().encode()
    raise ValueError("unsupported operation 0x%02x" % op)


def _replay(r: _Reader, digest, out: list, depth: int = 0):
    """Walks the proof tree like _read_items, but also computes the running digest. digest None = unverifiable branch."""
    if depth > 256:
        raise ValueError("proof is nested too deeply")
    while True:
        tag = r.byte()
        more = False
        if tag == 0xFF:
            more = True
            tag = r.byte()
        if tag == 0x00:
            kind = r.raw(8)
            payload = _Reader(r.varbytes())
            if kind == BITCOIN_TAG:
                out.append({"type": "bitcoin", "height": payload.varuint(), "digest": digest})
            elif kind == PENDING_TAG:
                out.append({"type": "pending", "uri": payload.varbytes(1000).decode("utf-8", "replace"), "digest": digest})
        elif tag in _UNARY_OPS:
            nxt = None
            if digest is not None:
                try:
                    nxt = _apply_unary(tag, digest)
                except ValueError:
                    nxt = None
            _replay(r, nxt, out, depth + 1)
        elif tag in _BINARY_OPS:
            arg = r.varbytes()
            nxt = None if digest is None else (digest + arg if tag == 0xF0 else arg + digest)
            _replay(r, nxt, out, depth + 1)
        else:
            raise ValueError("unknown element 0x%02x in proof" % tag)
        if not more:
            return


def bitcoin_commitments(ots_bytes: bytes) -> list:
    """
    Replays a complete .ots proof. Returns one entry per Bitcoin attestation:
    {'height', 'merkle_root' (hex, byte order of the block header), 'merkle_root_display' (hex, as explorers show it)}.
    merkle_root is None if the branch used an operation that cannot be replayed here.
    """
    r = _Reader(ots_bytes)
    if r.raw(len(MAGIC)) != MAGIC:
        raise ValueError("not an OpenTimestamps proof")
    if r.varuint() != VERSION:
        raise ValueError("unsupported proof version")
    if r.byte() != OP_SHA256:
        raise ValueError("proof does not start with a SHA-256 digest")
    start = r.raw(32)
    found = []
    _replay(r, start, found)
    if r.pos != len(ots_bytes):
        raise ValueError("unexpected extra bytes after the proof")
    out = []
    for f in found:
        if f["type"] == "bitcoin":
            d = f["digest"]
            out.append({"height": f["height"], "merkle_root": d.hex() if d else None,
                        "merkle_root_display": d[::-1].hex() if d else None})
    return out


def _http_get(url: str, timeout: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "LegalAssistPlus-verify/1.0"})
    with _urlopen(req, timeout=timeout) as resp:
        body = resp.read(MAX_EXPLORER_RESPONSE + 1)
    if len(body) > MAX_EXPLORER_RESPONSE:
        raise ValueError("answer is unexpectedly large")
    return body


def _is_hex64(x) -> bool:
    return isinstance(x, str) and len(x) == 64 and all(c in "0123456789abcdefABCDEF" for c in x)


def fetch_block(height: int, explorers=EXPLORERS, timeout: int = TIMEOUT_SECONDS) -> dict:
    """Asks a public block explorer for the block at this height. Returns {'hash','merkle_root','timestamp','source'}."""
    import json
    errors = {}
    for base in explorers:
        try:
            block_hash = _http_get("%s/block-height/%d" % (base, int(height)), timeout).decode("ascii", "replace").strip()
            if not _is_hex64(block_hash):
                raise ValueError("explorer returned no block hash")
            info = json.loads(_http_get("%s/block/%s" % (base, block_hash), timeout).decode("utf-8", "replace"))
            if not _is_hex64(info.get("merkle_root")):
                raise ValueError("explorer returned no Merkle root")
            if int(info.get("height", height)) != int(height):
                raise ValueError("explorer returned a different block height")
            return {"hash": block_hash, "merkle_root": info["merkle_root"].lower(), "timestamp": info.get("timestamp"),
                    "source": base}
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as e:
            errors[base] = str(getattr(e, "reason", None) or e)[:150]
    raise ConnectionError("; ".join("%s: %s" % kv for kv in errors.items()) or "no explorer answered")


def verify_on_bitcoin(anchor_path, explorers=EXPLORERS, timeout: int = TIMEOUT_SECONDS) -> dict:
    """
    Full check of one anchor against the Bitcoin chain. state:
      none | invalid | mismatch (file changed) | pending (no Bitcoin attestation yet) |
      offline (proof replayed, but no explorer answered) | confirmed (computed root == block's Merkle root) |
      failed (computed root differs from the block's Merkle root)
    """
    anchor_path = Path(anchor_path)
    status = proof_status(anchor_path)
    if status["state"] in ("none", "invalid", "mismatch", "pending"):
        return {"state": status["state"], "text": status["text"]}
    ots_bytes = _ots_path(anchor_path).read_bytes()
    try:
        commits = [c for c in bitcoin_commitments(ots_bytes) if c["merkle_root"]]
    except ValueError as e:
        return {"state": "invalid", "text": "proof cannot be replayed (%s)" % e}
    if not commits:
        return {"state": "invalid", "text": "the Bitcoin attestation uses an operation that cannot be replayed here"}
    c = commits[0]
    res = {"height": c["height"], "computed_root": c["merkle_root_display"], "anchor_sha256": proof_digest_hex(ots_bytes)}
    try:
        blk = fetch_block(c["height"], explorers, timeout)
    except ConnectionError as e:
        res.update(state="offline", text="proof replayed locally, but no block explorer could be reached (%s)" % e)
        return res
    res.update(block_hash=blk["hash"], block_root=blk["merkle_root"], block_time=blk["timestamp"], source=blk["source"])
    if blk["merkle_root"] in (c["merkle_root_display"], c["merkle_root"]):
        res.update(state="confirmed", text="the Merkle root rebuilt from our proof equals the Merkle root of Bitcoin block %d" % c["height"])
    else:
        res.update(state="failed", text="the Merkle root rebuilt from our proof does NOT equal the block's Merkle root")
    return res


def proof_digest_hex(ots_bytes: bytes) -> str:
    return read_proof(ots_bytes)["digest"]


def _cli(argv) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Timestamp anchors on the Bitcoin blockchain via OpenTimestamps")
    p.add_argument("--stamp", action="store_true", help="timestamp the newest anchor")
    p.add_argument("--status", action="store_true", help="show the proof state of every anchor")
    p.add_argument("--verify-bitcoin", action="store_true",
                   help="replay each proof and compare it with the real Bitcoin block (needs internet)")
    args = p.parse_args(argv)
    if not (args.stamp or args.status or args.verify_bitcoin):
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
    if args.verify_bitcoin:
        anchors = [a for a in su.list_anchors() if not a.get("unreadable")]
        if not anchors:
            print("No anchors yet.")
        for a in anchors:
            v = verify_on_bitcoin(su.ANCHOR_DIR / a["file"])
            print(f"{a['file']}: [{v['state'].upper()}] {v['text']}")
            if v.get("block_hash"):
                print(f"    block {v['height']}  hash {v['block_hash']}")
                print(f"    Merkle root from our proof : {v['computed_root']}")
                print(f"    Merkle root of the block   : {v['block_root']}")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
