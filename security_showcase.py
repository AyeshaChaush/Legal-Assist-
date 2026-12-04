"""
Legal Assist+ : "Security & Blockchain Lab" page
-------------------------------------------------
A page for everyone (guests too) that explains and DEMONSTRATES every security algorithm the project uses:
  * live, interactive demos (SHA-256 avalanche, hash chain tampering, AES-256-GCM, scrypt, JWT)
  * the real system status (ledger, audit log, signed anchors, Bitcoin proof) with a button that rebuilds the
    proof and compares it with the real Bitcoin block
  * short answers to the questions an examiner usually asks (also saved in VIVA_SECURITY_QA.md)

The demos use throw-away demo keys. They never touch the real master key, real documents or real users.
The streamlit module is passed in (render_showcase(st, ...)) so the logic below can be tested without a browser.
"""
import base64
import hashlib
import hmac
import html
import json
import secrets
import time
from datetime import datetime, timedelta, timezone

import security_utils as su
import ots_anchor as oa

IST = timezone(timedelta(hours=5, minutes=30))

CSS = """
<style>
.lab-hero{background:linear-gradient(135deg,#0b2a55 0%,#1f5fbf 100%);color:#fff;border-radius:14px;padding:26px 30px;margin-bottom:18px}
.lab-hero h1{color:#fff;margin:0 0 6px 0;font-size:2.0rem}
.lab-hero p{color:#dbe7ff;margin:0;font-size:1.02rem}
.lab-badges span{display:inline-block;background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.35);color:#fff;border-radius:999px;padding:3px 12px;margin:10px 8px 0 0;font-size:.82rem}
.lab-card{border:1px solid #d6e0f2;border-top:5px solid #1f5fbf;border-radius:10px;padding:14px 16px;background:#f8fafe;height:100%}
.lab-card h4{margin:0 0 6px 0;color:#0b2a55}
.lab-card ul{margin:6px 0 0 18px;padding:0;color:#223}
.lab-flow{display:flex;flex-wrap:wrap;align-items:stretch;gap:6px;margin:8px 0 4px 0}
.lab-step{flex:1 1 110px;background:#eef3fc;border:1px solid #c9d8f3;border-radius:8px;padding:8px 10px;font-size:.84rem;color:#0b2a55;text-align:center}
.lab-step b{display:block;font-size:.9rem}
.lab-arrow{align-self:center;color:#1f5fbf;font-weight:700}
.blk{border:2px solid #2e7d4f;background:#f1faf4;border-radius:10px;padding:9px 11px;font-family:Consolas,monospace;font-size:.78rem;color:#123;word-break:break-all}
.blk.bad{border-color:#c0392b;background:#fdf1ef}
.blk.warn{border-color:#d68910;background:#fef7e8}
.blk .t{font-family:inherit;font-weight:700;font-size:.85rem}
.lab-ok{background:#e8f6ee;border-left:6px solid #2e7d4f;padding:10px 14px;border-radius:6px;margin:6px 0}
.lab-bad{background:#fdeceb;border-left:6px solid #c0392b;padding:10px 14px;border-radius:6px;margin:6px 0}
.lab-note{background:#fff8e6;border-left:6px solid #d68910;padding:10px 14px;border-radius:6px;margin:6px 0}
.mono{font-family:Consolas,monospace;font-size:.8rem;word-break:break-all}
</style>
"""


def esc(x):
    return html.escape(str(x), quote=True)


def short(h, n=12):
    h = str(h)
    return h if len(h) <= n * 2 + 1 else h[:n] + "..." + h[-6:]


def fmt_ist(ts):
    if ts is None:
        return "n/a"
    return datetime.fromtimestamp(int(ts), tz=IST).strftime("%d %b %Y, %H:%M IST")


# ---------------------------------------------------------------------------------------------
# 1) SHA-256 avalanche
# ---------------------------------------------------------------------------------------------
def sha256_hex(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bit_difference(hex_a, hex_b):
    """Number of differing bits between two equal-length hex strings (out of 4 * length)."""
    a, b = int(hex_a, 16), int(hex_b, 16)
    return bin(a ^ b).count("1")


# ---------------------------------------------------------------------------------------------
# 2) Hash chain (uses the project's REAL audit-log hash function)
# ---------------------------------------------------------------------------------------------
DEMO_EVENTS = [
    (1764000000, "system", "server_start", "app started"),
    (1764000060, "user:1", "login", "ok"),
    (1764000120, "user:1", "upload", "contract stored, sha256 recorded"),
    (1764000180, "user:2", "login_failed", "wrong password (attempt 1 of 5)"),
    (1764000240, "admin", "anchor_created", "head of the chain signed"),
]


def chain_build(events):
    blocks, prev = [], su.GENESIS
    for ts, actor, event, detail in events:
        h = su._audit_hash(prev, ts, actor, event, detail)
        blocks.append({"ts": ts, "actor": actor, "event": event, "detail": detail, "prev": prev, "hash": h})
        prev = h
    return blocks


def chain_verify(blocks):
    """Same rule as security_utils.verify_audit, on a list. Returns (ok, index_of_first_bad_block or None)."""
    prev = su.GENESIS
    for i, b in enumerate(blocks):
        expected = su._audit_hash(prev, b["ts"], b["actor"], b["event"], b["detail"])
        if b["prev"] != prev or b["hash"] != expected:
            return False, i
        prev = b["hash"]
    return True, None


def chain_tamper(blocks, index, new_detail, reforge):
    """
    The attacker changes the text of block `index`.
    reforge False: hashes are left alone                     -> the chain itself shows the edit.
    reforge True : the attacker recomputes every later hash  -> the chain is internally consistent again.
    """
    out = [dict(b) for b in blocks]
    out[index]["detail"] = new_detail
    if reforge:
        prev = out[index]["prev"]
        for i in range(index, len(out)):
            out[i]["prev"] = prev
            out[i]["hash"] = su._audit_hash(prev, out[i]["ts"], out[i]["actor"], out[i]["event"], out[i]["detail"])
            prev = out[i]["hash"]
    return out


def chain_status(blocks, anchored_head):
    """What an examiner sees: the chain check and the anchor check (the head published on Bitcoin)."""
    ok, bad = chain_verify(blocks)
    anchor_ok = blocks[-1]["hash"] == anchored_head
    return {"chain_ok": ok, "first_bad": bad, "anchor_ok": anchor_ok}


# ---------------------------------------------------------------------------------------------
# 3) AES-256-GCM
# ---------------------------------------------------------------------------------------------
def aes_demo(message, user_id, other_user_id, key):
    """Encrypts like security_utils.encrypt_bytes (12-byte nonce, user id as associated data) with a DEMO key."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    nonce = secrets.token_bytes(12)
    aes = AESGCM(key)
    sealed = aes.encrypt(nonce, message.encode("utf-8"), str(user_id).encode())
    ct, tag = sealed[:-16], sealed[-16:]
    result = {"nonce": nonce.hex(), "ciphertext": ct.hex(), "tag": tag.hex(), "key_bits": len(key) * 8}

    def attempt(blob, uid):
        try:
            return True, aes.decrypt(nonce, blob, str(uid).encode()).decode("utf-8", "replace")
        except InvalidTag:
            return False, "InvalidTag: authentication failed, nothing is decrypted"

    result["right_user"] = attempt(sealed, user_id)
    result["other_user"] = attempt(sealed, other_user_id)
    flipped = bytearray(sealed)
    flipped[0] ^= 0x01                                           # change ONE bit of the ciphertext
    result["tampered"] = attempt(bytes(flipped), user_id)
    return result


# ---------------------------------------------------------------------------------------------
# 4) scrypt password hashing (same parameters as security_utils._hash_password)
# ---------------------------------------------------------------------------------------------
SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_LEN = 2 ** 14, 8, 1, 32


def scrypt_demo(password):
    rows = []
    for _ in range(2):
        salt = secrets.token_bytes(16)
        t0 = time.perf_counter()
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_LEN)
        rows.append({"salt": salt.hex(), "hash": dk.hex(), "ms": (time.perf_counter() - t0) * 1000.0})
    mean_ms = sum(r["ms"] for r in rows) / len(rows)
    return {"rows": rows, "memory_mib": 128 * SCRYPT_R * SCRYPT_N / (1024 * 1024), "mean_ms": mean_ms,
            "guesses_per_hour": 3600000.0 / mean_ms if mean_ms > 0 else 0.0}


# ---------------------------------------------------------------------------------------------
# 5) JWT (HS256 = HMAC-SHA256)
# ---------------------------------------------------------------------------------------------
def _b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64u_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def jwt_demo(secret=None):
    import jwt as pyjwt
    secret = secret or secrets.token_urlsafe(32)
    now = int(time.time())
    payload = {"sub": "42", "role": "user", "iat": now, "exp": now + su.JWT_TTL_SECONDS}
    token = pyjwt.encode(payload, secret, algorithm=su.JWT_ALGORITHM)
    head, body, sig = token.split(".")
    forged_payload = dict(payload, role="admin")
    forged = ".".join([head, _b64u(json.dumps(forged_payload, separators=(",", ":")).encode()), sig])

    def check(tok):
        try:
            pyjwt.decode(tok, secret, algorithms=[su.JWT_ALGORITHM])
            return True, "valid"
        except pyjwt.PyJWTError as e:
            return False, type(e).__name__ + ": " + str(e)

    # HS256 is exactly HMAC-SHA256 over "header.payload"
    manual = _b64u(hmac.new(secret.encode(), (head + "." + body).encode(), hashlib.sha256).digest())
    return {"token": token, "header": json.loads(_b64u_decode(head)), "payload": json.loads(_b64u_decode(body)),
            "signature": sig, "manual_signature_matches": manual == sig, "genuine": check(token),
            "forged_token": forged, "forged": check(forged)}


# ---------------------------------------------------------------------------------------------
# 6) Live system status (read-only; hashes and counts only)
# ---------------------------------------------------------------------------------------------
def live_status():
    try:
        with su._conn() as c:
            ledger_n = c.execute("SELECT COUNT(*) AS n FROM ledger").fetchone()["n"]
            audit_n = c.execute("SELECT COUNT(*) AS n FROM audit_log").fetchone()["n"]
        l_ok, l_bad = su.verify_ledger()
        a_ok, a_bad = su.verify_audit()
        anchors = su.verify_anchors()
        rows = []
        for a in su.list_anchors():
            if a.get("unreadable"):
                continue
            state = oa.proof_status(su.ANCHOR_DIR / a["file"])
            check = next((x["status"] for x in anchors if x["file"] == a["file"]), "unknown")
            rows.append({"file": a["file"], "created_at": a.get("created_at"), "ledger_seq": a.get("ledger_seq"),
                         "audit_seq": a.get("audit_seq"), "ledger_head": a.get("ledger_head"),
                         "audit_head": a.get("audit_head"), "signature_ok": check == "ok", "check": check,
                         "proof_state": state["state"], "proof_text": state["text"], "height": state.get("height")})
        enc = 0
        if su.UPLOAD_DIR.exists():
            enc = sum(1 for p in su.UPLOAD_DIR.rglob("*.enc") if not p.name.endswith(".review.enc"))
        return {"ok": True, "ledger_n": ledger_n, "audit_n": audit_n, "ledger_ok": l_ok, "ledger_bad": l_bad,
                "audit_ok": a_ok, "audit_bad": a_bad, "anchors": rows, "encrypted_files": enc}
    except Exception as e:                                          # a demo page must never crash the app
        return {"ok": False, "error": str(e)[:200]}


# ---------------------------------------------------------------------------------------------
# 7) Content: algorithm table and examiner questions
# ---------------------------------------------------------------------------------------------
def algorithm_rows():
    return [
        ("Document encryption", "AES-256-GCM (authenticated encryption)",
         "256-bit key, fresh random 12-byte nonce per file, 16-byte tag, user id bound as associated data",
         "security_utils.encrypt_bytes / decrypt_bytes"),
        ("Password storage", "scrypt (memory-hard KDF)",
         "n=2^14, r=8, p=1, 16-byte random salt per user, 32-byte output (about 16 MiB per guess)",
         "security_utils._hash_password"),
        ("Sessions", "JWT, HS256 (HMAC-SHA256)",
         "{} expiry, signature checked on every interaction, role re-read from the database".format(
             "%d hours" % (su.JWT_TTL_SECONDS // 3600)),
         "security_utils.create_token / verify_token"),
        ("Document and audit chains", "SHA-256 hash chain",
         "each entry hashes the previous entry's hash, so changing any entry breaks every later link",
         "security_utils._ledger_append / _audit_append"),
        ("Anchors", "HMAC-SHA256 signature",
         "signing key derived from the master key with HMAC-SHA256; covers both chain heads and the time",
         "security_utils.create_anchor"),
        ("Public timestamp", "OpenTimestamps (Merkle tree, Bitcoin)",
         "SHA-256 of the anchor file goes to calendar servers; their Merkle root is written into a Bitcoin transaction",
         "ots_anchor.stamp_file / verify_on_bitcoin"),
        ("Brute-force defence", "Lockout",
         "%d wrong passwords then %d minutes lock (also for unknown e-mails; failures stored under a keyed pseudonym)"
         % (su.MAX_FAILED_LOGINS, su.LOCKOUT_SECONDS // 60), "security_utils.login"),
        ("Hostile uploads", "Validation + prompt-injection guard",
         "PDF only, magic bytes %PDF, max {} MB; document text fenced as untrusted; hidden characters removed; "
         "images stripped from model output".format(su.MAX_UPLOAD_BYTES // (1024 * 1024)),
         "security_utils.validate_upload, prompt_guard.py"),
    ]


VIVA_QA = [
    ("Which hash algorithm do you use, and why?",
     "SHA-256 (256-bit output). It is collision-resistant, standard, fast to verify and it is the same hash that "
     "Bitcoin and OpenTimestamps use, so our anchor hash can be checked by anybody. SHA-1 and MD5 are broken and are not used."),
    ("How does your hash chain work, and what does it protect?",
     "Every entry stores the hash of the previous entry. The hash of an entry is SHA-256 over (previous hash, time, "
     "actor, event, detail). Changing, inserting or removing an old entry changes its hash, so the next entry's "
     "'previous hash' no longer matches and verification fails at that exact entry. This makes the log "
     "tamper-EVIDENT. It is not tamper-proof: someone who controls the database could recompute all hashes."),
    ("Then how do you stop someone recomputing the whole chain?",
     "With anchors. An anchor freezes the newest hash of each chain and is signed with HMAC-SHA256. Its SHA-256 is "
     "then timestamped on the Bitcoin blockchain. A rewritten chain has a different head than the one on Bitcoin, "
     "and nobody can change a Bitcoin block afterwards. The lab's second tamper button shows exactly this."),
    ("Is this a blockchain?",
     "We do not run our own blockchain. We use private hash chains for our records and the public Bitcoin blockchain "
     "as a notary for their heads. Only a 32-byte hash is sent: never documents, names or user data."),
    ("What exactly is written to Bitcoin?",
     "Not our hash directly. OpenTimestamps calendar servers collect many hashes into a Merkle tree and put the "
     "tree's root into one Bitcoin transaction. Our .ots proof file contains the path (a list of 'append bytes' and "
     "'SHA-256' steps) from our anchor hash up to the Merkle root of the Bitcoin block."),
    ("How can you prove it, independently of your own software?",
     "Two ways. (1) Drop the anchor .json and the .ots file on opentimestamps.org. (2) Use the lab's "
     "'Verify on the Bitcoin network' button: it replays the proof itself and compares the result with the "
     "Merkle root that a public block explorer reports for that block. Equal roots prove the anchor existed no later than that block."),
    ("Why AES-GCM and not plain AES-CBC?",
     "GCM is authenticated encryption: besides hiding the content it produces a 16-byte tag, so any change to the "
     "ciphertext is detected and decryption is refused. CBC gives secrecy only and needs a separate MAC."),
    ("What are the nonce and the associated data?",
     "The nonce is a fresh random 12-byte value per file (a nonce must never repeat under the same key). The "
     "associated data is the user id: it is not encrypted but it is authenticated, so a file copied into another "
     "user's folder fails to decrypt. The lab shows this."),
    ("Why scrypt for passwords and not SHA-256?",
     "SHA-256 is designed to be fast, which helps attackers. scrypt is deliberately slow and memory-hard (about 16 MiB "
     "per guess with n=2^14, r=8), which makes mass guessing on GPUs expensive. A random salt per user means equal "
     "passwords give different hashes and prevents rainbow tables."),
    ("How do sessions work? What is a JWT?",
     "After login the server issues a JSON Web Token signed with HS256 (HMAC-SHA256 with a secret key). It carries "
     "user id, role and expiry (8 hours). If anybody edits the payload (for example role=admin) the signature no "
     "longer matches and the token is rejected. Admin rights are also re-read from the database on every call."),
    ("Where is the key, and what if it is lost?",
     "The 256-bit master key and the JWT secret are in the .env file (never in Git). Sub-keys (anchor signing, "
     "pseudonyms) are derived from the master key with HMAC-SHA256. If the master key is lost the encrypted "
     "documents cannot be read, so it must be backed up. In production it would live in a key vault with rotation."),
    ("What attacks are covered, and what is NOT covered?",
     "Covered: stolen database or disk (encrypted data, salted slow password hashes), password guessing (lockout, "
     "scrypt), edited logs (hash chain + anchors), forged sessions (HMAC), hostile PDFs (validation, injection guard). "
     "Not covered: multi-factor login, password reset flow, rate limiting of questions, HTTPS in the demo (a TLS proxy is needed in production), "
     "an external penetration test. We list these openly in SECURITY.md."),
    ("How does this relate to the law?",
     "The consent step, the 7-day automatic deletion and the 'delete my data' button follow the data-minimisation and "
     "erasure ideas of the Digital Personal Data Protection Act, 2023. Documents are never put on a blockchain, so "
     "erasure stays possible."),
]


# ---------------------------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------------------------
def _flow_html():
    steps = [("1. Upload", "PDF checked: type, size, %PDF"),
             ("2. Hash", "SHA-256 of the file"),
             ("3. Ledger", "entry = SHA-256(prev, doc, hash, time)"),
             ("4. Encrypt", "AES-256-GCM, bound to user"),
             ("5. Anchor", "chain heads, HMAC-signed"),
             ("6. Calendar", "Merkle tree of many hashes"),
             ("7. Bitcoin", "root inside a transaction")]
    parts = []
    for i, (t, d) in enumerate(steps):
        parts.append("<div class='lab-step'><b>%s</b>%s</div>" % (esc(t), esc(d)))
        if i < len(steps) - 1:
            parts.append("<div class='lab-arrow'>&#10140;</div>")
    return "<div class='lab-flow'>" + "".join(parts) + "</div>"


def _block_html(i, b, state):
    cls = {"ok": "blk", "bad": "blk bad", "warn": "blk warn"}[state]
    label = {"ok": "valid", "bad": "BROKEN", "warn": "valid chain, but head differs from Bitcoin anchor"}[state]
    return ("<div class='%s'><div class='t'>Block %d &middot; %s &middot; %s</div>"
            "<div>%s</div><div>prev: %s</div><div>hash: %s</div></div>"
            % (cls, i + 1, esc(b["event"]), label, esc(b["detail"]), esc(short(b["prev"], 8)), esc(short(b["hash"], 8))))


def render_showcase(st, go_to=None, is_admin=False):
    st.markdown(CSS, unsafe_allow_html=True)
    status = live_status()
    confirmed = [a for a in status.get("anchors", []) if a["proof_state"] == "bitcoin"] if status["ok"] else []
    badge = "Bitcoin-anchored" if confirmed else "Bitcoin anchoring ready"
    st.markdown(
        "<div class='lab-hero'><h1>&#128274; Security &amp; Blockchain Lab</h1>"
        "<p>Every algorithm that protects your documents and your audit trail, explained and demonstrated live.</p>"
        "<div class='lab-badges'><span>AES-256-GCM</span><span>scrypt</span><span>JWT HS256</span>"
        "<span>SHA-256 hash chain</span><span>HMAC-signed anchors</span><span>%s</span></div></div>" % esc(badge),
        unsafe_allow_html=True)

    t_over, t_chain, t_crypto, t_live, t_viva = st.tabs(
        ["Overview", "Hash chain lab", "Encryption lab", "Live system & Bitcoin", "Examiner Q&A"])

    # ------------------------------------------------------------------ overview
    with t_over:
        st.markdown("#### Four layers of protection")
        cols = st.columns(4)
        cards = [
            ("#1f5fbf", "1. Confidentiality", ["AES-256-GCM for every document, review and chat",
                                              "scrypt password hashing with a salt per user",
                                              "user id bound into each ciphertext"]),
            ("#2e7d4f", "2. Access control", ["JWT sessions (HS256), 8-hour expiry",
                                             "admin role checked in the database each time",
                                             "lockout after %d wrong passwords" % su.MAX_FAILED_LOGINS,
                                             "upload checks + prompt-injection guard"]),
            ("#8e44ad", "3. Integrity", ["SHA-256 hash chain for documents",
                                        "separate hash-chained audit log",
                                        "HMAC-signed anchors of both chain heads",
                                        "downloadable integrity certificates"]),
            ("#d68910", "4. Public proof", ["anchor hash timestamped via OpenTimestamps",
                                           "Merkle root written into a Bitcoin block",
                                           "anyone can verify it without trusting us"]),
        ]
        for col, (accent, title, items) in zip(cols, cards):
            with col:
                st.markdown("<div class='lab-card' style='border-top-color:%s'><h4>%s</h4><ul>%s</ul></div>" % (
                    accent, esc(title), "".join("<li>%s</li>" % esc(i) for i in items)), unsafe_allow_html=True)
        st.markdown("#### What happens to a document")
        st.markdown(_flow_html(), unsafe_allow_html=True)
        st.markdown("#### Algorithms, parameters and where they live in the code")
        rows = algorithm_rows()
        st.markdown("| Purpose | Algorithm | Parameters | Code |\n|---|---|---|---|\n" +
                    "\n".join("| %s | **%s** | %s | `%s` |" % r for r in rows))
        st.markdown(
            "<div class='lab-note'><b>Honest wording.</b> The hash chains are tamper-<i>evident</i>, not tamper-proof. "
            "What makes tampering detectable even by someone who controls this computer is the public Bitcoin "
            "timestamp. We use Bitcoin as a notary: we run no nodes, and no document or personal data ever "
            "goes on a blockchain.</div>", unsafe_allow_html=True)

    # ------------------------------------------------------------------ hash chain lab
    with t_chain:
        st.markdown("#### 1. SHA-256 and the avalanche effect")
        a = st.text_input("Text A", "Rent is Rs 25,000 per month", key="lab_sha_a")
        b = st.text_input("Text B (change one character)", "Rent is Rs 25,001 per month", key="lab_sha_b")
        ha, hb = sha256_hex(a), sha256_hex(b)
        st.markdown("<div class='mono'>A: %s<br>B: %s</div>" % (esc(ha), esc(hb)), unsafe_allow_html=True)
        diff = bit_difference(ha, hb)
        st.markdown("<div class='%s'>%d of 256 output bits differ%s.</div>" % (
            "lab-ok" if diff else "lab-note", diff,
            " (about half is expected: a tiny change flips the whole fingerprint)" if diff else " (identical text)"),
            unsafe_allow_html=True)

        st.markdown("#### 2. Hash chain: try to tamper with it")
        st.caption("Uses the project's real audit-log hash function. Each block's hash covers the previous block's hash.")
        if "lab_chain" not in st.session_state:
            st.session_state.lab_chain = chain_build(DEMO_EVENTS)
            st.session_state.lab_anchor = st.session_state.lab_chain[-1]["hash"]     # the head "published on Bitcoin"
        new_text = st.text_input("Replacement text for block 3 (the upload)", "contract stored, sha256 CHANGED",
                                 key="lab_tamper_text")
        c1, c2, c3 = st.columns(3)
        base = chain_build(DEMO_EVENTS)
        if c1.button("Edit block 3 only", use_container_width=True, key="lab_t1"):
            st.session_state.lab_chain = chain_tamper(base, 2, new_text, reforge=False)
        if c2.button("Edit block 3 and recompute all hashes", use_container_width=True, key="lab_t2"):
            st.session_state.lab_chain = chain_tamper(base, 2, new_text, reforge=True)
        if c3.button("Reset", use_container_width=True, key="lab_t0"):
            st.session_state.lab_chain = base
        blocks = st.session_state.lab_chain
        stt = chain_status(blocks, st.session_state.lab_anchor)
        cols = st.columns(len(blocks))
        for i, (col, blk) in enumerate(zip(cols, blocks)):
            if not stt["chain_ok"] and i >= stt["first_bad"]:
                state = "bad"
            elif stt["chain_ok"] and not stt["anchor_ok"] and i >= 2:
                state = "warn"
            else:
                state = "ok"
            with col:
                st.markdown(_block_html(i, blk, state), unsafe_allow_html=True)
        if stt["chain_ok"] and stt["anchor_ok"]:
            st.markdown("<div class='lab-ok'><b>Chain check: PASS. Anchor check: PASS.</b> Nothing was changed.</div>",
                        unsafe_allow_html=True)
        elif not stt["chain_ok"]:
            st.markdown("<div class='lab-bad'><b>Chain check: FAIL at block %d.</b> The stored hash no longer matches "
                        "the content, so that block and every block after it are rejected.</div>" % (stt["first_bad"] + 1),
                        unsafe_allow_html=True)
        else:
            st.markdown(
                "<div class='lab-bad'><b>Chain check: PASS (the attacker recomputed every hash), but anchor check: FAIL.</b> "
                "The newest hash is no longer the one that was frozen in the signed anchor and timestamped on Bitcoin. "
                "This is why a hash chain alone is not enough and why we anchor it publicly.</div>",
                unsafe_allow_html=True)
        st.caption("Anchored head (what Bitcoin remembers): " + short(st.session_state.lab_anchor, 16))

    # ------------------------------------------------------------------ crypto lab
    with t_crypto:
        st.markdown("#### 3. AES-256-GCM: encryption that also detects tampering")
        st.caption("Demo key, created fresh for this browser session. It is NOT the real master key.")
        if "lab_key" not in st.session_state:
            st.session_state.lab_key = secrets.token_bytes(32)
        msg = st.text_input("Secret message", "Salary: Rs 12 lakh per annum, 3 month notice", key="lab_msg")
        ca, cb = st.columns(2)
        uid = ca.number_input("Owner (user id)", min_value=1, value=1, step=1, key="lab_uid")
        other = cb.number_input("Another user (user id)", min_value=1, value=2, step=1, key="lab_uid2")
        if st.button("Encrypt and attack it", key="lab_aes_btn"):
            st.session_state.lab_aes = aes_demo(msg, int(uid), int(other), st.session_state.lab_key)
        res = st.session_state.get("lab_aes")
        if res:
            st.markdown("<div class='mono'>key: %d bits<br>nonce (12 bytes): %s<br>ciphertext: %s<br>"
                        "auth tag (16 bytes): %s</div>" % (res["key_bits"], esc(res["nonce"]), esc(short(res["ciphertext"], 40)),
                                                           esc(res["tag"])), unsafe_allow_html=True)
            for label, key in (("Decrypt as the owner", "right_user"), ("Decrypt as another user (wrong associated data)", "other_user"),
                               ("Decrypt after flipping ONE bit of the ciphertext", "tampered")):
                ok, text = res[key]
                st.markdown("<div class='%s'><b>%s:</b> %s</div>" % ("lab-ok" if ok else "lab-bad", esc(label), esc(text)),
                            unsafe_allow_html=True)

        st.markdown("#### 4. scrypt: passwords are stored slowly and with a salt")
        pw = st.text_input("Try a password (only used here, never stored)", "Sunshine#2026", key="lab_pw")
        if pw and st.button("Hash it twice", key="lab_scrypt_btn"):
            st.session_state.lab_scrypt = scrypt_demo(pw)
        sc = st.session_state.get("lab_scrypt")
        if sc:
            for i, r in enumerate(sc["rows"], start=1):
                st.markdown("<div class='mono'>hash %d: salt %s<br>&nbsp;&nbsp;&nbsp;&rarr; %s (%.0f ms)</div>" % (
                    i, esc(r["salt"][:16] + "..."), esc(r["hash"]), r["ms"]), unsafe_allow_html=True)
            st.markdown("<div class='lab-note'>Same password, different salt, completely different hash. Each guess costs "
                        "about %.0f ms and %.0f MiB of memory, so this computer could try only about %s guesses per hour per core."
                        "</div>" % (sc["mean_ms"], sc["memory_mib"], format(int(sc["guesses_per_hour"]), ",")),
                        unsafe_allow_html=True)

        st.markdown("#### 5. JWT: a signed session ticket")
        if st.button("Issue a token and try to forge it", key="lab_jwt_btn"):
            st.session_state.lab_jwt = jwt_demo()
        j = st.session_state.get("lab_jwt")
        if j:
            st.markdown("<div class='mono'>header: %s<br>payload: %s<br>signature: %s</div>" % (
                esc(json.dumps(j["header"])), esc(json.dumps(j["payload"])), esc(j["signature"])), unsafe_allow_html=True)
            st.markdown("<div class='lab-ok'><b>Genuine token:</b> %s. Recomputing HMAC-SHA256(header.payload, secret) "
                        "by hand gives the same signature: %s.</div>" % (
                            esc(j["genuine"][1]), "yes" if j["manual_signature_matches"] else "no"), unsafe_allow_html=True)
            st.markdown("<div class='lab-bad'><b>Forged token</b> (payload edited to role=admin, old signature kept): %s</div>"
                        % esc(j["forged"][1]), unsafe_allow_html=True)

    # ------------------------------------------------------------------ live system
    with t_live:
        st.markdown("#### The real system, right now")
        if not status["ok"]:
            st.warning("Live status is not available yet (%s). Start the app once so the security database exists." % status["error"])
        else:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Ledger entries", status["ledger_n"])
            m2.metric("Audit-log entries", status["audit_n"])
            m3.metric("Signed anchors", len(status["anchors"]))
            m4.metric("Encrypted files", status["encrypted_files"])
            ok_all = status["ledger_ok"] and status["audit_ok"] and all(x["signature_ok"] for x in status["anchors"])
            st.markdown("<div class='%s'><b>Integrity: %s.</b> Ledger chain %s, audit chain %s, anchors %s.</div>" % (
                "lab-ok" if ok_all else "lab-bad", "ALL CHECKS PASS" if ok_all else "PROBLEM FOUND",
                "verified" if status["ledger_ok"] else "BROKEN at #%s" % status["ledger_bad"],
                "verified" if status["audit_ok"] else "BROKEN at #%s" % status["audit_bad"],
                "verified" if all(x["signature_ok"] for x in status["anchors"]) else "NOT all verified"),
                unsafe_allow_html=True)
            if status["anchors"]:
                st.markdown("| Anchor | Created | Ledger # | Audit # | Signature | Bitcoin proof |\n|---|---|---|---|---|---|\n" +
                            "\n".join("| `%s` | %s | %s | %s | %s | %s |" % (
                                a["file"], fmt_ist(a["created_at"]), a["ledger_seq"], a["audit_seq"],
                                "valid" if a["signature_ok"] else "INVALID",
                                ("confirmed, block %s" % a["height"]) if a["proof_state"] == "bitcoin" else a["proof_state"])
                                for a in status["anchors"]))
            else:
                st.info("No anchor yet. An admin creates one in the Security dashboard.")

            st.markdown("#### Verify an anchor against the real Bitcoin blockchain")
            stamped = [a for a in status["anchors"] if a["proof_state"] == "bitcoin"]
            if not stamped:
                st.info("No anchor has a confirmed Bitcoin proof yet. A new proof is 'pending' for about 12 hours after stamping.")
            else:
                names = [a["file"] for a in stamped]
                pick = st.selectbox("Anchor", names, index=len(names) - 1, key="lab_anchor_pick")
                st.caption("This replays the proof file on this computer, then asks a public block explorer for the block's "
                           "Merkle root. Only the block height is sent.")
                if st.button("Verify on the Bitcoin network", type="primary", key="lab_btc_btn"):
                    with st.spinner("Replaying the proof and asking the Bitcoin network..."):
                        st.session_state.lab_btc = dict(oa.verify_on_bitcoin(su.ANCHOR_DIR / pick), anchor=pick)
                v = st.session_state.get("lab_btc")
                if v:
                    if v["state"] == "confirmed":
                        st.markdown(
                            "<div class='lab-ok'><b>VERIFIED on Bitcoin.</b> %s.<br>Anchor: <span class='mono'>%s</span><br>"
                            "Block height: <b>%s</b> &middot; block time: %s<br>Merkle root rebuilt from our proof:<br>"
                            "<span class='mono'>%s</span><br>Merkle root reported for the block by %s:<br>"
                            "<span class='mono'>%s</span><br>Block hash: <span class='mono'>%s</span></div>" % (
                                esc(v["text"]), esc(v["anchor"]), v["height"], esc(fmt_ist(v.get("block_time"))),
                                esc(v["computed_root"]), esc(v["source"]), esc(v["block_root"]), esc(v["block_hash"])),
                            unsafe_allow_html=True)
                        st.markdown("Cross-check by hand: https://blockstream.info/block/%s and https://opentimestamps.org" % v["block_hash"])
                    elif v["state"] == "offline":
                        st.markdown("<div class='lab-note'><b>Proof replayed locally, but the Bitcoin network could not be reached.</b> %s<br>"
                                    "Merkle root rebuilt from our proof (height %s):<br><span class='mono'>%s</span></div>" % (
                                        esc(v["text"]), v.get("height"), esc(v.get("computed_root", ""))), unsafe_allow_html=True)
                    else:
                        st.markdown("<div class='lab-bad'><b>%s.</b> %s</div>" % (esc(v["state"].upper()), esc(v["text"])),
                                    unsafe_allow_html=True)
            st.markdown("#### How the proof works")
            st.markdown(
                "1. We take **SHA-256 of the anchor file** (it holds the two chain heads and an HMAC signature).\n"
                "2. A calendar server adds it to a **Merkle tree** with thousands of other hashes and writes the tree's **root** into a Bitcoin transaction.\n"
                "3. The `.ots` file stores the **path** from our hash to that root: a short list of *append bytes* and *SHA-256* steps, ending in the Bitcoin transaction and its position in the block.\n"
                "4. Replaying the path gives the **block's Merkle root**. It equals the root in the real block header, which Bitcoin's miners secured with proof-of-work.\n"
                "5. So the anchor existed **no later than that block**, and changing it later would need a different hash path: impossible without redoing Bitcoin's work.")
            if is_admin and go_to is not None:
                st.button("Open the admin Security dashboard", on_click=go_to, args=("security",), key="lab_to_dash")

    # ------------------------------------------------------------------ viva
    with t_viva:
        st.markdown("#### Questions an examiner is likely to ask")
        for q, a in VIVA_QA:
            with st.expander(q):
                st.write(a)
        st.caption("The full design, limits and commands are in SECURITY.md and VIVA_SECURITY_QA.md.")


def viva_markdown():
    """Text of VIVA_SECURITY_QA.md (generated from the same data as the page)."""
    L = ["# Legal Assist+ : security and blockchain, examiner Q&A", "",
         "Short, honest answers. Everything here is implemented in the code; the page *Security & Blockchain Lab* "
         "in the app demonstrates it live.", "", "## Algorithms at a glance", "",
         "| Purpose | Algorithm | Parameters | Code |", "|---|---|---|---|"]
    for r in algorithm_rows():
        L.append("| %s | **%s** | %s | `%s` |" % r)
    L += ["", "## Questions and answers", ""]
    for i, (q, a) in enumerate(VIVA_QA, start=1):
        L += ["### %d. %s" % (i, q), "", a, ""]
    L += ["## Five-minute demo script", "",
          "1. Open **Security & Blockchain Lab** > *Overview*: say the four layers and show the flow from upload to Bitcoin.",
          "2. *Hash chain lab*: change one character in the SHA-256 box (about 128 of 256 bits flip). Click **Edit block 3 only** "
          "(chain breaks at block 3). Click **Reset**, then **Edit block 3 and recompute all hashes**: the chain passes but the anchor check fails. "
          "Say: this is why we anchor on Bitcoin.",
          "3. *Encryption lab*: **Encrypt and attack it**: owner decrypts, another user fails, one flipped bit fails. Then **Hash it twice** (scrypt) and **Issue a token and try to forge it** (JWT).",
          "4. *Live system & Bitcoin*: show the real counts and the green integrity line, select the anchor, click **Verify on the Bitcoin network**: "
          "the two Merkle roots are equal. Open the block link to show the same root on a public explorer.",
          "5. Close with the limits (no MFA, no password reset, demo has no HTTPS) and say they are listed in SECURITY.md.", ""]
    return "\n".join(L)
