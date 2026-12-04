"""Tests for the Bitcoin verification added to ots_anchor.py. No network: the block explorers are stand-ins."""
import os, io, json, hashlib, tempfile, urllib.error
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
os.chdir(tmp)

import ots_anchor as oa

# A REAL, Bitcoin-confirmed OpenTimestamps proof made by this project (anchor of 2026-12-03, block 978556).
REAL_PROOF_HEX = (
    "004f70656e54696d657374616d7073000050726f6f6600bf89e2e884e8929401085a06b475ac92cc93296574c1c254f2"
    "4226c6702530e7f9db14a595683bb01c36f008c47d92bcf3dcd02208f0105ee6a74e551e8153b9ad6ddb9c82179508f0"
    "20f49a1259324896fead46ecc3026b0910de72f27f292aa5908fb0cf762f3b562d08f0200d7e5f27aeb0f93ad5cba777"
    "540408c51beb8596712b187c30abbf931e50f78008f02070882fe53551a70f9f290ade2b649093be3cf2ed41a39a5bb5"
    "6197584e320eda08f1046b10c31bf0086740b1a52ceb2f05ff0083dfe30d2ef90c8e2e2d68747470733a2f2f616c6963"
    "652e6274632e63616c656e6461722e6f70656e74696d657374616d70732e6f726708f020950836e7126caa61e7b7fa6a"
    "898aa200fa6d02a4184a3b1862f6a98bd0c448c908f02040d70fcf23bead7e031b5ec57ee53da2e5b405bfceee6e7ea0"
    "4291dc9bb1718b08f02050ca958354b1191298f3869a12f36aa27c5d406b715b47563447792eb61dafbf08f1207993b5"
    "1de5f5b7ceae4ca30c706f8a0c0d30ff308abc6b34a47f61cc75f3d3f208f12088b8e548c54186995564cc53e23a169f"
    "d5565589e203c0b8ada4aa1428a3417608f0207ccf14b353db1b13e8765631581d1e74562badfafbf27c989b044ef9a0"
    "6af75b08f020f0ca68b647a5a66940fb1ad75d28a814a7cc02bbc053b60f01a35bf75ef11a0308f0203827a7da109e13"
    "48ebafb7c05255d0eeb43e6ef018dd431b282a6e5f77fb203e08f120a527f7724c309b51752aedad13b594ecd7cdde92"
    "1c42432b4bb26f8c3d7469aa08f020c965ae3c34f3f839ece8fe0ed5785d4aa1b8f097377430fb9ce7d3b6a2ea8d4108"
    "f020107b03f66ea37c6af1a1d4a1316408183448e93c4832d83847d816a9c892cb1808f159010000000155103fb292b6"
    "bcf47add75d9c213c66e26948595acc32a7f19001a72abf910810000000000feffffff02cf8c000000000000160014f7"
    "0c57051e6e8969d74c3132aeb48eee9f3997ca0000000000000000226a20f0047bee0e000808f02014d2b0ff202800c9"
    "09f5ed54639aede57ca1ad0b3f78fa135327bc74b8a37a540808f120ff9545e404b6865e23d18f6744c4af67b9058878"
    "5830d3f3b823b5137a6067540808f0204f02c752a40a1c51ca515aa38db7f410b988a438f2fda23f2e6aa41e9f02187c"
    "0808f120ad34329a1149f864a5b6668e94535acdad9ee924bf31dcb78a8550f1a5ea081b0808f020d4b029d05535eb18"
    "ed35c380b9e670c444418af8ac06fd45f3558dcb044187700808f120fc51fb473531cce92e872daf03d27601254f096e"
    "50866875244b3b706f7f31440808f020eca30d0dde5ab210d99ae1b487caf248b338d6c1f05167a4282577946999ed62"
    "0808f0203665bf7218f22a793adeccd90293d621c3fe34342f4484bfbb273eb53223990a0808f120a0ac963dfa3ec95a"
    "44c47db756da3e7e869ccf80de07b3e1ecd396e22002fbcc0808f020bc9479af5071bc245d288f64c1af902d5433635d"
    "6b4a122e2a641b7a44f998170808f12035dd2e6abffc05894f3dc10e102205fefee0b5367bc332edc50a7671a849b163"
    "0808f120fdab45d367abfba99c07f1d82942101961c728fa095276229e5018ab16fab6d30808000588960d73d7190103"
    "fcdc3b"
)

REAL_PROOF = bytes.fromhex(REAL_PROOF_HEX)


def raises(exc, fn, *a, **k):
    try:
        fn(*a, **k)
    except exc:
        return True
    return False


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


def bitcoin(height):
    return b"\x00" + oa.BITCOIN_TAG + varbytes(varuint(height))


def pending(uri):
    return b"\x00" + oa.PENDING_TAG + varbytes(varbytes(uri.encode()))


# 1) the real proof: replayed offline, locked to known values -------------------------------------------------------
info = oa.read_proof(REAL_PROOF)
assert info["digest"] == "5a06b475ac92cc93296574c1c254f24226c6702530e7f9db14a595683bb01c36"
assert {"type": "bitcoin", "height": 978556} in info["attestations"]
commits = oa.bitcoin_commitments(REAL_PROOF)
assert len(commits) == 1 and commits[0]["height"] == 978556
assert commits[0]["merkle_root"] == "3d1abaeba5c6d98b1c5fd11c78332d017e14d4c191607c80c7ecd6752778f008"
assert commits[0]["merkle_root_display"] == "08f0782775d6ecc7807c6091c1d4147e012d33781cd15f1c8bd9c6a5ebba1a3d"
# the replay passes through the real Bitcoin transaction: its lock time is 978555 (0x000eee7b) = the block before 978556
assert bytes.fromhex("7bee0e00") in REAL_PROOF
for bad in (REAL_PROOF[:-5], REAL_PROOF + b"\x00", b"junk"):
    assert raises(ValueError, oa.bitcoin_commitments, bad)

# 2) a proof we build ourselves, checked against fake explorers ---------------------------------------------------
def make_proof(anchor_bytes, path_ops, attestation):
    digest = hashlib.sha256(anchor_bytes).digest()
    return oa.MAGIC + bytes([oa.VERSION, oa.OP_SHA256]) + digest + path_ops + attestation


ANCHOR = b'{"version": 1, "created_at": 1}'
anchor_file = tmp / "anchor_test.json"
anchor_file.write_bytes(ANCHOR)
# append "X", sha256, prepend "Y", sha256, sha256  -> Bitcoin block 123
ops = b"\xf0" + varbytes(b"X") + b"\x08" + b"\xf1" + varbytes(b"Y") + b"\x08\x08"
d = hashlib.sha256(ANCHOR).digest()
d = hashlib.sha256(d + b"X").digest()
d = hashlib.sha256(b"Y" + d).digest()
root_internal = hashlib.sha256(d).digest()
proof = make_proof(ANCHOR, ops, bitcoin(123))
assert oa.bitcoin_commitments(proof) == [{"height": 123, "merkle_root": root_internal.hex(), "merkle_root_display": root_internal[::-1].hex()}]
ots_file = tmp / "anchor_test.json.ots"


class Resp:
    def __init__(self, body):
        self.buf = io.BytesIO(body)

    def read(self, n=-1):
        return self.buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Explorer:
    """Fake block explorers: {base_url: (block_hash, merkle_root) | Exception}."""
    def __init__(self, table):
        self.table, self.urls = table, []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.urls.append(url)
        base = next(b for b in self.table if url.startswith(b))
        entry = self.table[base]
        if isinstance(entry, Exception):
            raise entry
        bh, mr = entry
        if "/block-height/" in url:
            return Resp(bh.encode())
        return Resp(json.dumps({"id": bh, "height": 123, "timestamp": 1764700000, "merkle_root": mr}).encode())


BH = "00" * 4 + "ab" * 28
B1, B2 = oa.EXPLORERS
ots_file.write_bytes(proof)
oa._urlopen = Explorer({B1: (BH, root_internal[::-1].hex()), B2: ConnectionError("not used")})
v = oa.verify_on_bitcoin(anchor_file)
assert v["state"] == "confirmed" and v["height"] == 123 and v["block_hash"] == BH and v["source"] == B1, v
assert v["computed_root"] == v["block_root"] == root_internal[::-1].hex() and v["block_time"] == 1764700000
assert all("/block" in u for u in oa._urlopen.urls) and len(oa._urlopen.urls) == 2        # only the height / hash are sent
# an explorer that reports the root in the other byte order is also accepted (exactly one order is the real one)
oa._urlopen = Explorer({B1: (BH, root_internal.hex()), B2: ConnectionError("x")})
assert oa.verify_on_bitcoin(anchor_file)["state"] == "confirmed"
# the first explorer is down: the second one is used
oa._urlopen = Explorer({B1: urllib.error.URLError("down"), B2: (BH, root_internal[::-1].hex())})
v = oa.verify_on_bitcoin(anchor_file)
assert v["state"] == "confirmed" and v["source"] == B2
# a block whose Merkle root differs: FAILED, never "confirmed"
oa._urlopen = Explorer({B1: (BH, "ee" * 32), B2: (BH, "ee" * 32)})
v = oa.verify_on_bitcoin(anchor_file)
assert v["state"] == "failed" and "NOT" in v["text"], v
# nothing reachable: offline, but the locally replayed root is still reported
oa._urlopen = Explorer({B1: urllib.error.URLError("no internet"), B2: OSError("no internet")})
v = oa.verify_on_bitcoin(anchor_file)
assert v["state"] == "offline" and v["computed_root"] == root_internal[::-1].hex(), v
# an explorer answering with garbage is refused
class Garbage(Explorer):
    def __call__(self, req, timeout=None):
        return Resp(b"<html>rate limited</html>")
oa._urlopen = Garbage({B1: None, B2: None})
assert oa.verify_on_bitcoin(anchor_file)["state"] == "offline"

# 3) states that never reach the network ----------------------------------------------------------------------------
oa._urlopen = Explorer({B1: ConnectionError("must not be called"), B2: ConnectionError("must not be called")})
ots_file.unlink()
assert oa.verify_on_bitcoin(anchor_file)["state"] == "none"
ots_file.write_bytes(make_proof(ANCHOR, b"\x08", pending("https://alice.example")))
assert oa.verify_on_bitcoin(anchor_file)["state"] == "pending" and not oa._urlopen.urls
ots_file.write_bytes(proof)
anchor_file.write_bytes(ANCHOR + b" ")                                                   # anchor edited after stamping
assert oa.verify_on_bitcoin(anchor_file)["state"] == "mismatch" and not oa._urlopen.urls
anchor_file.write_bytes(ANCHOR)
ots_file.write_bytes(b"not a proof")
assert oa.verify_on_bitcoin(anchor_file)["state"] == "invalid"

# 4) an operation we cannot replay (keccak256) is skipped, not guessed ---------------------------------------------
ots_file.write_bytes(make_proof(ANCHOR, b"\x67", bitcoin(5)))
c = oa.bitcoin_commitments(ots_file.read_bytes())
assert c == [{"height": 5, "merkle_root": None, "merkle_root_display": None}]
assert oa.verify_on_bitcoin(anchor_file)["state"] == "invalid"
# two branches: the replayable one is used
ots_file.write_bytes(make_proof(ANCHOR, b"\xff\x67" + bitcoin(5) + b"\x08", bitcoin(123)))
c = oa.bitcoin_commitments(ots_file.read_bytes())
assert [x["height"] for x in c] == [5, 123] and c[0]["merkle_root"] is None and c[1]["merkle_root"] == hashlib.sha256(hashlib.sha256(ANCHOR).digest()).digest().hex()
oa._urlopen = Explorer({B1: (BH, hashlib.sha256(hashlib.sha256(ANCHOR).digest()).digest()[::-1].hex()), B2: ConnectionError("x")})
assert oa.verify_on_bitcoin(anchor_file)["state"] == "confirmed"

print("ALL BITCOIN VERIFY TESTS PASSED")
