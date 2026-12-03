"""
Legal Assist+ : Security layer (Phase 5 + hardening)
----------------------------------------------------
Confidentiality
- AES-256-GCM encryption of uploaded documents, reviews and chats at rest
- User accounts (scrypt-hashed passwords) in SQLite, JWT session tokens
- Per-user document isolation, per-user chat history, auto-deletion of old uploads

Abuse resistance
- Login lockout: 5 wrong passwords -> the account is locked for 15 minutes
- Upload checks: size limit, must really be a PDF, per-user document limit
- Password policy: minimum length, no very common passwords

Accountability and integrity
- Admin role (admin-only dashboard functions, enforced here and not only in the UI)
- Audit log: who did what and when, hash-chained so edits or deletions are detectable.
  It never stores passwords, emails, file names or document text. Failed logins are
  recorded under a keyed pseudonym of the email, not the email itself.
- Document ledger: SHA-256 of every uploaded document in a hash chain (hashes only)
- Anchors: signed snapshots of the ledger/audit chain heads. Anything recorded before an
  anchor cannot be rewritten without the anchor check failing.
- Integrity certificates: a user can prove a stored document is unchanged since upload

HONEST LIMITS: the ledger and the audit log are TAMPER-EVIDENT, not tamper-proof, and not a
distributed blockchain: someone who controls both the database and the .env keys could
rebuild everything. Publishing an anchor's head hash somewhere outside this machine (for
example committing the anchor file to GitHub, or e-mailing it) closes that gap.

Setup (once):
    pip install cryptography PyJWT
    python security_utils.py --gen-keys      # prints two values; put them in .env
.env must contain:
    APP_MASTER_KEY=<base64 32-byte key>
    JWT_SECRET=<random string>

Command line (run from the project folder):
    python security_utils.py --make-admin you@example.com   # give an existing account the admin role
    python security_utils.py --verify                       # check ledger, audit log and anchors
    python security_utils.py --anchor                       # write a signed anchor to data/anchors/
    python security_utils.py --unlock you@example.com       # clear a login lockout
"""

import os
import re
import json
import time
import base64
import hmac
import hashlib
import secrets
import sqlite3
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import jwt
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv

load_dotenv()

DATA_DIR = Path("data")
DB_PATH = DATA_DIR / "app.db"
UPLOAD_DIR = DATA_DIR / "secure_uploads"
CHAT_DIR = DATA_DIR / "user_chats"
ANCHOR_DIR = DATA_DIR / "anchors"

JWT_ALGORITHM = "HS256"
JWT_TTL_SECONDS = 8 * 60 * 60        # session lasts 8 hours
DEFAULT_RETENTION_DAYS = 7           # uploads auto-deleted after this
MIN_PASSWORD_LEN = 8
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB per upload
MAX_DOCS_PER_USER = 20               # saved documents per account
MAX_FAILED_LOGINS = 5                # wrong passwords before a lockout
FAIL_WINDOW_SECONDS = 15 * 60        # failures older than this are forgotten
LOCKOUT_SECONDS = 15 * 60            # how long a lockout lasts

COMMON_PASSWORDS = {
    "password", "password1", "password123", "passw0rd", "p@ssw0rd", "12345678", "123456789",
    "1234567890", "11111111", "00000000", "qwertyui", "qwertyuiop", "qwerty123", "iloveyou",
    "admin123", "letmein123", "welcome123", "abc12345", "india123", "india@123", "changeme",
}


def _now() -> int:
    return int(time.time())


# ---------------------------------------------------------
# KEYS
# ---------------------------------------------------------
def generate_keys():
    master = base64.b64encode(AESGCM.generate_key(bit_length=256)).decode()
    jwt_secret = secrets.token_urlsafe(48)
    return master, jwt_secret


def _master_key() -> bytes:
    raw = os.getenv("APP_MASTER_KEY")
    if not raw:
        raise RuntimeError(
            "APP_MASTER_KEY missing. Run `python security_utils.py --gen-keys` "
            "and add the output to your .env file."
        )
    key = base64.b64decode(raw)
    if len(key) != 32:
        raise RuntimeError("APP_MASTER_KEY must decode to exactly 32 bytes (AES-256).")
    return key


def _jwt_secret() -> str:
    s = os.getenv("JWT_SECRET")
    if not s:
        raise RuntimeError("JWT_SECRET missing. Run `python security_utils.py --gen-keys`.")
    return s


def _derived_key(label: bytes) -> bytes:
    """Separate sub-keys (anchor signing, pseudonyms) derived from the master key."""
    return hmac.new(_master_key(), b"legal-assist-" + label, hashlib.sha256).digest()


def _pseudonym(email: str) -> str:
    """Keyed, one-way label for an email address, used where we must not store the email."""
    digest = hmac.new(_derived_key(b"pseudonym-v1"), email.strip().lower().encode(), hashlib.sha256)
    return "u:" + digest.hexdigest()[:16]


# ---------------------------------------------------------
# ENCRYPTION (AES-256-GCM). Blob layout: 12-byte nonce || ciphertext+tag
# user_id is bound in as associated data, so a file copied into another
# user's folder will fail to decrypt.
# ---------------------------------------------------------
def encrypt_bytes(data: bytes, user_id: int) -> bytes:
    nonce = os.urandom(12)
    ct = AESGCM(_master_key()).encrypt(nonce, data, str(user_id).encode())
    return nonce + ct


def decrypt_bytes(blob: bytes, user_id: int) -> bytes:
    nonce, ct = blob[:12], blob[12:]
    return AESGCM(_master_key()).decrypt(nonce, ct, str(user_id).encode())


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------
# DATABASE
# ---------------------------------------------------------
def _conn():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _db(immediate: bool = False):
    """Commit-and-close connection. immediate=True takes the write lock up front."""
    c = _conn()
    try:
        if immediate:
            c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db():
    with _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT UNIQUE NOT NULL,
                pw_salt BLOB NOT NULL,
                pw_hash BLOB NOT NULL,
                role TEXT NOT NULL DEFAULT 'user',
                consent_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                original_name TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                path TEXT NOT NULL,
                uploaded_at INTEGER NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS ledger (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL,
                doc_sha256 TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL,
                ts INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_attempts (
                who TEXT PRIMARY KEY,
                fails INTEGER NOT NULL,
                first_fail_ts INTEGER NOT NULL,
                locked_until INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                actor TEXT NOT NULL,
                event TEXT NOT NULL,
                detail TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );
            """
        )


# ---------------------------------------------------------
# AUDIT LOG (hash-chained; no passwords, emails, file names or document text)
# ---------------------------------------------------------
_audit_lock = threading.Lock()
GENESIS = "0" * 64


def _actor(who) -> str:
    if who is None:
        return "system"
    if isinstance(who, dict):
        return f"user:{who['id']}"
    return str(who)


def _audit_hash(prev: str, ts: int, actor: str, event: str, detail: str) -> str:
    blob = json.dumps([prev, ts, actor, event, detail], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def _audit_append(c, event: str, actor: str, detail: str = ""):
    """Appends one entry using the caller's connection (the caller owns the transaction)."""
    last = c.execute("SELECT entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    prev = last["entry_hash"] if last else GENESIS
    ts = _now()
    detail = str(detail)[:300]
    c.execute(
        "INSERT INTO audit_log (ts, actor, event, detail, prev_hash, entry_hash) VALUES (?,?,?,?,?,?)",
        (ts, actor, event, detail, prev, _audit_hash(prev, ts, actor, event, detail)),
    )


def audit(event: str, who=None, detail: str = ""):
    """
    Records one event. `who` is a user dict, an actor label such as 'system', or None.
    Never raises: a logging problem must not stop a login or an upload.
    """
    try:
        with _audit_lock, _db(immediate=True) as c:
            _audit_append(c, event, _actor(who), detail)
    except sqlite3.Error as e:
        print(f"[audit warning] could not record '{event}': {e}", file=sys.stderr)


def verify_audit():
    """Returns (ok, first_bad_seq). Detects any edited, inserted or removed entry."""
    with _conn() as c:
        rows = c.execute("SELECT * FROM audit_log ORDER BY seq").fetchall()
    prev = GENESIS
    for r in rows:
        expected = _audit_hash(prev, r["ts"], r["actor"], r["event"], r["detail"])
        if r["prev_hash"] != prev or r["entry_hash"] != expected:
            return False, r["seq"]
        prev = r["entry_hash"]
    return True, None


# ---------------------------------------------------------
# USERS / AUTH
# ---------------------------------------------------------
def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)


def _password_problem(email: str, password: str):
    if len(password) < MIN_PASSWORD_LEN:
        return f"Password must be at least {MIN_PASSWORD_LEN} characters."
    if password.lower() in COMMON_PASSWORDS:
        return "That password is too common. Please choose something less guessable."
    if len(set(password)) < 4:
        return "That password is too repetitive. Please choose something less guessable."
    if password.strip().lower() == email:
        return "Your password must not be the same as your email address."
    return None


def register_user(email: str, password: str, consent: bool):
    """Returns (ok, message). Consent is required (DPDP Act 2023)."""
    email = email.strip().lower()
    if not consent:
        return False, "You must accept the data-processing consent to create an account."
    if not EMAIL_RE.match(email):
        return False, "Please enter a valid email address."
    problem = _password_problem(email, password)
    if problem:
        return False, problem
    salt = os.urandom(16)
    now = _now()
    try:
        with _db(immediate=True) as c:
            cur = c.execute(
                "INSERT INTO users (email, pw_salt, pw_hash, consent_at, created_at) "
                "VALUES (?,?,?,?,?)",
                (email, salt, _hash_password(password, salt), now, now),
            )
            _audit_append(c, "register", f"user:{cur.lastrowid}", "")
    except sqlite3.IntegrityError:
        return False, "An account with this email already exists."
    return True, "Account created. You can log in now."


def authenticate(email: str, password: str):
    """Returns user dict or None. Constant-time hash comparison. (No lockout: use login().)"""
    email = email.strip().lower()
    with _conn() as c:
        row = c.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not row:
        _hash_password(password, os.urandom(16))  # equalize timing
        return None
    candidate = _hash_password(password, row["pw_salt"])
    if not secrets.compare_digest(candidate, row["pw_hash"]):
        return None
    return {"id": row["id"], "email": row["email"], "role": row["role"]}


# ---------------------------------------------------------
# LOGIN WITH LOCKOUT
# ---------------------------------------------------------
def _lock_remaining(who: str) -> int:
    with _conn() as c:
        row = c.execute("SELECT locked_until FROM login_attempts WHERE who=?", (who,)).fetchone()
    if not row:
        return 0
    return max(0, row["locked_until"] - _now())


def _record_failure(who: str) -> bool:
    """Counts one failed attempt. Returns True if this attempt locked the account."""
    now = _now()
    with _db(immediate=True) as c:
        row = c.execute("SELECT * FROM login_attempts WHERE who=?", (who,)).fetchone()
        if row is None or now - row["first_fail_ts"] > FAIL_WINDOW_SECONDS:
            fails, first = 1, now
        else:
            fails, first = row["fails"] + 1, row["first_fail_ts"]
        locked_until = 0
        if fails >= MAX_FAILED_LOGINS:
            locked_until = now + LOCKOUT_SECONDS
            fails, first = 0, now
        c.execute(
            "INSERT OR REPLACE INTO login_attempts (who, fails, first_fail_ts, locked_until) VALUES (?,?,?,?)",
            (who, fails, first, locked_until),
        )
        # forget rows that are neither locked nor inside the failure window (keeps the table small)
        c.execute(
            "DELETE FROM login_attempts WHERE locked_until < ? AND first_fail_ts < ?",
            (now, now - FAIL_WINDOW_SECONDS),
        )
    return locked_until > 0


def _clear_attempts(who: str):
    with _db() as c:
        c.execute("DELETE FROM login_attempts WHERE who=?", (who,))


def login(email: str, password: str):
    """
    The login the app should use. Returns (user_or_None, message).
    Locks an email for LOCKOUT_SECONDS after MAX_FAILED_LOGINS wrong passwords. The lock applies
    whether or not the email has an account, so it does not reveal which emails are registered.
    """
    if not email.strip() or not password:
        return None, "Please enter your email and password."
    who = _pseudonym(email)
    remaining = _lock_remaining(who)
    if remaining > 0:
        audit("login_blocked", who, "")
        minutes = max(1, -(-remaining // 60))
        return None, f"Too many failed attempts. Please try again in {minutes} minute(s)."
    user = authenticate(email, password)
    if user:
        _clear_attempts(who)
        audit("login_ok", user)
        return user, "ok"
    if _record_failure(who):
        audit("lockout", who, f"locked for {LOCKOUT_SECONDS // 60} minutes")
        return None, f"Too many failed attempts. This account is locked for {LOCKOUT_SECONDS // 60} minutes."
    audit("login_fail", who, "")
    return None, "Incorrect email or password."


# ---------------------------------------------------------
# JWT
# ---------------------------------------------------------
def create_token(user: dict) -> str:
    now = _now()
    payload = {
        "sub": str(user["id"]),
        "email": user["email"],
        "role": user["role"],
        "iat": now,
        "exp": now + JWT_TTL_SECONDS,
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=JWT_ALGORITHM)


def verify_token(token: str):
    """Returns user dict, or None if invalid/expired."""
    try:
        p = jwt.decode(token, _jwt_secret(), algorithms=[JWT_ALGORITHM])
        return {"id": int(p["sub"]), "email": p["email"], "role": p["role"]}
    except jwt.PyJWTError:
        return None


# ---------------------------------------------------------
# ADMIN ROLE
# ---------------------------------------------------------
def is_admin(user_id) -> bool:
    """Checked against the database each time, so a demotion takes effect immediately."""
    if user_id is None:
        return False
    with _conn() as c:
        row = c.execute("SELECT role FROM users WHERE id=?", (user_id,)).fetchone()
    return bool(row) and row["role"] == "admin"


def _require_admin(actor):
    if not isinstance(actor, dict) or not is_admin(actor.get("id")):
        raise PermissionError("Admin access required.")


def set_role(email: str, role: str) -> bool:
    """Command-line use (whoever can run this on the server is trusted). Returns True if changed."""
    if role not in ("user", "admin"):
        raise ValueError("role must be 'user' or 'admin'")
    email = email.strip().lower()
    with _db(immediate=True) as c:
        cur = c.execute("UPDATE users SET role=? WHERE email=?", (role, email))
        if cur.rowcount == 0:
            return False
        _audit_append(c, "role_change", "cli", f"{_pseudonym(email)} -> {role}")
    return True


def list_locked(actor):
    """Admin only. Accounts currently locked out: [{'email': str|None, 'who': str, 'seconds_left': int}]."""
    _require_admin(actor)
    now = _now()
    with _conn() as c:
        rows = c.execute(
            "SELECT who, locked_until FROM login_attempts WHERE locked_until > ?", (now,)
        ).fetchall()
        emails = [r["email"] for r in c.execute("SELECT email FROM users").fetchall()]
    by_pseudonym = {_pseudonym(e): e for e in emails}
    return [
        {"who": r["who"], "email": by_pseudonym.get(r["who"]), "seconds_left": r["locked_until"] - now}
        for r in rows
    ]


def unlock_account(actor, email: str) -> bool:
    """Admin only. Clears a lockout. Returns True if there was something to clear."""
    _require_admin(actor)
    return _unlock(email, _actor(actor))


def _unlock(email: str, who_did_it: str) -> bool:
    key = _pseudonym(email)
    with _db(immediate=True) as c:
        cur = c.execute("DELETE FROM login_attempts WHERE who=?", (key,))
        _audit_append(c, "admin_unlock", who_did_it, key)
    return cur.rowcount > 0


def admin_overview(actor) -> dict:
    _require_admin(actor)
    with _conn() as c:
        one = lambda sql, *a: c.execute(sql, a).fetchone()[0]
        return {
            "users": one("SELECT COUNT(*) FROM users"),
            "admins": one("SELECT COUNT(*) FROM users WHERE role='admin'"),
            "documents": one("SELECT COUNT(*) FROM documents"),
            "ledger_entries": one("SELECT COUNT(*) FROM ledger"),
            "audit_entries": one("SELECT COUNT(*) FROM audit_log"),
            "injection_flags": one("SELECT COUNT(*) FROM audit_log WHERE event='injection_flagged'"),
            "locked_accounts": one("SELECT COUNT(*) FROM login_attempts WHERE locked_until > ?", _now()),
            "anchors": len(list_anchors()),
        }


def read_audit(actor, limit: int = 100):
    """Admin only. Newest first: [{'seq','ts','who','event','detail'}]."""
    _require_admin(actor)
    with _conn() as c:
        rows = c.execute("SELECT * FROM audit_log ORDER BY seq DESC LIMIT ?", (int(limit),)).fetchall()
        emails = {r["id"]: r["email"] for r in c.execute("SELECT id, email FROM users").fetchall()}
    out = []
    for r in rows:
        who = r["actor"]
        if who.startswith("user:"):
            uid = int(who.split(":", 1)[1])
            who = emails.get(uid, f"deleted user #{uid}")
        out.append({"seq": r["seq"], "ts": r["ts"], "who": who, "event": r["event"], "detail": r["detail"]})
    return out


# ---------------------------------------------------------
# UPLOAD CHECKS
# ---------------------------------------------------------
def validate_upload(name: str, data: bytes):
    """Returns (ok, message). Cheap checks to run before a file is stored or parsed."""
    if not data:
        return False, "The file is empty."
    if len(data) > MAX_UPLOAD_BYTES:
        mb = MAX_UPLOAD_BYTES // (1024 * 1024)
        return False, f"The file is too large. The limit is {mb} MB."
    if not str(name).lower().endswith(".pdf"):
        return False, "Only PDF files are accepted."
    if b"%PDF-" not in data[:1024]:
        return False, "This file does not look like a real PDF."
    return True, "ok"


# ---------------------------------------------------------
# DOCUMENT VAULT (encrypted, per-user) + LEDGER
# ---------------------------------------------------------
def _ledger_append(c, doc_id: str, doc_sha: str):
    last = c.execute("SELECT entry_hash FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
    prev = last["entry_hash"] if last else GENESIS
    ts = _now()
    entry = hashlib.sha256(f"{prev}|{doc_id}|{doc_sha}|{ts}".encode()).hexdigest()
    c.execute(
        "INSERT INTO ledger (doc_id, doc_sha256, prev_hash, entry_hash, ts) VALUES (?,?,?,?,?)",
        (doc_id, doc_sha, prev, entry, ts),
    )


def store_document(user_id: int, original_name: str, data: bytes) -> str:
    """Encrypts and saves a document. Returns the document id. Raises ValueError if refused."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"The file is too large. The limit is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
    if len(list_documents(user_id)) >= MAX_DOCS_PER_USER:
        raise ValueError(
            f"You already have {MAX_DOCS_PER_USER} saved documents. Delete one to save another."
        )
    doc_id = uuid.uuid4().hex
    user_dir = UPLOAD_DIR / str(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    path = user_dir / f"{doc_id}.enc"
    path.write_bytes(encrypt_bytes(data, user_id))
    doc_sha = sha256_hex(data)
    with _db(immediate=True) as c:      # one writer at a time, so the hash chains cannot fork
        c.execute(
            "INSERT INTO documents (id, user_id, original_name, sha256, path, uploaded_at) "
            "VALUES (?,?,?,?,?,?)",
            (doc_id, user_id, str(original_name)[:200], doc_sha, str(path), _now()),
        )
        _ledger_append(c, doc_id, doc_sha)
        _audit_append(c, "upload", f"user:{user_id}", f"doc={doc_id} bytes={len(data)}")
    return doc_id


def list_documents(user_id: int):
    with _conn() as c:
        rows = c.execute(
            "SELECT id, original_name, uploaded_at FROM documents WHERE user_id=? "
            "ORDER BY uploaded_at DESC", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def load_document(user_id: int, doc_id: str) -> bytes:
    """Decrypts in memory. Enforces ownership and verifies integrity."""
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM documents WHERE id=? AND user_id=?", (doc_id, user_id)
        ).fetchone()
    if not row:
        raise PermissionError("Document not found or not yours.")
    data = decrypt_bytes(Path(row["path"]).read_bytes(), user_id)
    if sha256_hex(data) != row["sha256"]:
        raise ValueError("Integrity check failed: document has been altered.")
    return data


def _review_path(user_id: int, doc_id: str) -> Path:
    return UPLOAD_DIR / str(user_id) / f"{doc_id}.review.enc"


def _owns(user_id: int, doc_id: str) -> bool:
    with _conn() as c:
        return c.execute(
            "SELECT 1 FROM documents WHERE id=? AND user_id=?", (doc_id, user_id)
        ).fetchone() is not None


def save_review(user_id: int, doc_id: str, review: dict):
    """Stores a document's review results, encrypted, next to the document."""
    if not _owns(user_id, doc_id):
        raise PermissionError("Document not found or not yours.")
    blob = json.dumps(review, ensure_ascii=False).encode("utf-8")
    _review_path(user_id, doc_id).write_bytes(encrypt_bytes(blob, user_id))
    audit("review_saved", f"user:{user_id}", f"doc={doc_id}")


def load_review(user_id: int, doc_id: str):
    """Returns the saved review dict, or None if absent / not yours / unreadable."""
    if not _owns(user_id, doc_id):
        return None
    p = _review_path(user_id, doc_id)
    if not p.exists():
        return None
    try:
        return json.loads(decrypt_bytes(p.read_bytes(), user_id).decode("utf-8"))
    except Exception:
        return None


def delete_document(user_id: int, doc_id: str, _by: str = None) -> bool:
    with _db(immediate=True) as c:
        row = c.execute(
            "SELECT path FROM documents WHERE id=? AND user_id=?", (doc_id, user_id)
        ).fetchone()
        if not row:
            return False
        Path(row["path"]).unlink(missing_ok=True)
        _review_path(user_id, doc_id).unlink(missing_ok=True)
        c.execute("DELETE FROM documents WHERE id=?", (doc_id,))
        _audit_append(c, "doc_delete", _by or f"user:{user_id}", f"doc={doc_id}")
    return True


def delete_all_user_data(user_id: int):
    """Right-to-erasure: removes documents, chat history, and the account."""
    for d in list_documents(user_id):
        delete_document(user_id, d["id"])
    chat_path(user_id).unlink(missing_ok=True)
    with _db(immediate=True) as c:
        c.execute("DELETE FROM users WHERE id=?", (user_id,))
        _audit_append(c, "account_deleted", f"user:{user_id}", "")


def purge_expired(retention_days: int = DEFAULT_RETENTION_DAYS) -> int:
    """Deletes uploads older than retention. Call on app start. Returns count."""
    cutoff = _now() - retention_days * 86400
    with _conn() as c:
        rows = c.execute(
            "SELECT id, user_id FROM documents WHERE uploaded_at < ?", (cutoff,)
        ).fetchall()
    for r in rows:
        delete_document(r["user_id"], r["id"], _by="system")
    if rows:
        audit("purge", "system", f"{len(rows)} expired document(s) removed")
    return len(rows)


_last_purge = 0.0   # module-level, so it is shared by every session on this server


def purge_if_due(retention_days: int = DEFAULT_RETENTION_DAYS, interval_seconds: int = 3600) -> int:
    """
    Runs purge_expired() at most once per interval. Safe to call on every page
    interaction, so a long-running server still removes expired uploads.
    """
    global _last_purge
    now = time.time()
    if now - _last_purge < interval_seconds:
        return 0
    _last_purge = now
    return purge_expired(retention_days)


# ---------------------------------------------------------
# LEDGER VERIFICATION
# ---------------------------------------------------------
def verify_ledger():
    """Returns (ok, first_bad_seq). Detects any edited or removed entry."""
    with _conn() as c:
        rows = c.execute("SELECT * FROM ledger ORDER BY seq").fetchall()
    prev = GENESIS
    for r in rows:
        expected = hashlib.sha256(
            f"{prev}|{r['doc_id']}|{r['doc_sha256']}|{r['ts']}".encode()
        ).hexdigest()
        if r["prev_hash"] != prev or r["entry_hash"] != expected:
            return False, r["seq"]
        prev = r["entry_hash"]
    return True, None


# ---------------------------------------------------------
# ANCHORS: signed snapshots of the chain heads
# ---------------------------------------------------------
def _canonical(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _sign(body: dict) -> str:
    return hmac.new(_derived_key(b"anchor-v1"), _canonical(body), hashlib.sha256).hexdigest()


def _heads():
    with _conn() as c:
        l = c.execute("SELECT seq, entry_hash FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()
        a = c.execute("SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    return ((l["seq"], l["entry_hash"]) if l else (0, GENESIS),
            (a["seq"], a["entry_hash"]) if a else (0, GENESIS))


_ANCHOR_FIELDS = ("version", "created_at", "ledger_seq", "ledger_head", "audit_seq", "audit_head")


def create_anchor(actor=None, *, cli: bool = False) -> dict:
    """
    Writes data/anchors/anchor_<time>_L<ledger seq>_A<audit seq>.json: the current head of the document
    ledger and of the audit log, signed with a key derived from APP_MASTER_KEY. Admin only (or cli=True).
    Refuses if either chain does not verify, or if an earlier anchor no longer verifies, so a broken or
    rewritten chain is never blessed. Never overwrites an existing anchor file.
    """
    if not cli:
        _require_admin(actor)
    l_ok, _ = verify_ledger()
    a_ok, _ = verify_audit()
    if not (l_ok and a_ok):
        raise ValueError("Refusing to create an anchor: the ledger or the audit log does not verify.")
    if any(x["status"] != "ok" for x in verify_anchors()):
        raise ValueError(
            "Refusing to create an anchor: an earlier anchor no longer verifies. Investigate that first. "
            "(If you deliberately started a new database or changed keys, move the old files out of "
            "data/anchors first.)"
        )
    (ls, lh), (a_seq, ah) = _heads()
    body = {"version": 1, "created_at": _now(), "ledger_seq": ls, "ledger_head": lh,
            "audit_seq": a_seq, "audit_head": ah}
    anchor = {**body, "signature": _sign(body)}
    ANCHOR_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(body["created_at"], tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    name = f"anchor_{stamp}_L{ls}_A{a_seq}.json"
    n = 1
    while (ANCHOR_DIR / name).exists():          # never overwrite evidence
        n += 1
        name = f"anchor_{stamp}_L{ls}_A{a_seq}_{n}.json"
    (ANCHOR_DIR / name).write_text(json.dumps(anchor, indent=2), encoding="utf-8")
    audit("anchor_created", "cli" if cli else actor, f"ledger#{ls} audit#{a_seq} file={name}")
    return {**anchor, "file": name}


def list_anchors():
    out = []
    if ANCHOR_DIR.exists():
        for p in sorted(ANCHOR_DIR.glob("anchor_*.json")):
            try:
                out.append({**json.loads(p.read_text(encoding="utf-8")), "file": p.name})
            except (OSError, ValueError):
                out.append({"file": p.name, "unreadable": True})
    return out


def verify_anchors():
    """
    Checks every anchor file: signature valid, and the chains still contain the anchored heads.
    Returns [{'file', 'created_at', 'status': 'ok' | message, 'ledger_seq', ...}].
    """
    results = []
    with _conn() as c:
        for a in list_anchors():
            res = {"file": a["file"], "created_at": a.get("created_at"), "ledger_seq": a.get("ledger_seq"),
                   "audit_seq": a.get("audit_seq")}
            if a.get("unreadable"):
                res["status"] = "file unreadable"
                results.append(res)
                continue
            body = {k: a.get(k) for k in _ANCHOR_FIELDS}
            if not hmac.compare_digest(_sign(body), str(a.get("signature", ""))):
                res["status"] = "signature invalid (file edited, or signed with another key)"
                results.append(res)
                continue
            problems = []
            for table, seq_key, head_key, label in (("ledger", "ledger_seq", "ledger_head", "ledger"),
                                                    ("audit_log", "audit_seq", "audit_head", "audit log")):
                seq, head = a[seq_key], a[head_key]
                if seq == 0:
                    continue
                row = c.execute(f"SELECT entry_hash FROM {table} WHERE seq=?", (seq,)).fetchone()
                if row is None:
                    problems.append(f"{label} entry #{seq} is missing")
                elif row["entry_hash"] != head:
                    problems.append(f"{label} entry #{seq} was changed after the anchor")
            res["status"] = "ok" if not problems else "; ".join(problems)
            results.append(res)
    return results


def run_integrity_checks(actor=None, *, cli: bool = False) -> dict:
    if not cli:
        _require_admin(actor)
    l_ok, l_bad = verify_ledger()
    a_ok, a_bad = verify_audit()
    anchors = verify_anchors()
    if not (l_ok and a_ok) or any(x["status"] != "ok" for x in anchors):
        audit("integrity_failure", "cli" if cli else actor,
              f"ledger_ok={l_ok} audit_ok={a_ok} bad_anchors={sum(x['status'] != 'ok' for x in anchors)}")
    return {"ledger_ok": l_ok, "ledger_bad_seq": l_bad, "audit_ok": a_ok, "audit_bad_seq": a_bad,
            "anchors": anchors}


# ---------------------------------------------------------
# INTEGRITY CERTIFICATE (per document)
# ---------------------------------------------------------
_CERT_FIELDS = ("type", "doc_id", "original_name", "sha256", "uploaded_at", "issued_at", "file_intact",
                "ledger_seq", "ledger_prev_hash", "ledger_entry_hash", "ledger_ts", "ledger_entry_ok",
                "chain_ok", "anchored_by", "note")


def integrity_certificate(user_id: int, doc_id: str) -> dict:
    """
    For the document's owner. Re-reads the stored file and checks it against the SHA-256 recorded at
    upload and against the ledger. Returns a signed certificate dict (the app offers it for download).
    """
    with _conn() as c:
        row = c.execute("SELECT * FROM documents WHERE id=? AND user_id=?", (doc_id, user_id)).fetchone()
        led = c.execute("SELECT * FROM ledger WHERE doc_id=? ORDER BY seq LIMIT 1", (doc_id,)).fetchone()
    if not row:
        raise PermissionError("Document not found or not yours.")
    try:
        data = decrypt_bytes(Path(row["path"]).read_bytes(), user_id)
        file_intact = sha256_hex(data) == row["sha256"]
    except Exception:
        file_intact = False
    chain_ok, _ = verify_ledger()
    entry_ok = led is not None and led["doc_sha256"] == row["sha256"]
    anchored = [a["file"] for a in verify_anchors()
                if a["status"] == "ok" and led is not None and a["ledger_seq"] and a["ledger_seq"] >= led["seq"]]
    body = {
        "type": "Legal Assist+ document integrity certificate",
        "doc_id": doc_id,
        "original_name": row["original_name"],
        "sha256": row["sha256"],
        "uploaded_at": row["uploaded_at"],
        "issued_at": _now(),
        "file_intact": file_intact,
        "ledger_seq": led["seq"] if led else None,
        "ledger_prev_hash": led["prev_hash"] if led else None,
        "ledger_entry_hash": led["entry_hash"] if led else None,
        "ledger_ts": led["ts"] if led else None,
        "ledger_entry_ok": entry_ok,
        "chain_ok": chain_ok,
        "anchored_by": anchored,
        "note": ("Tamper-evident hash chain, not a distributed blockchain. The SHA-256 can be "
                 "recomputed from your own copy of the PDF."),
    }
    return {**body, "signature": _sign(body)}


def verify_certificate(cert: dict):
    """
    Checks a certificate issued earlier: signature valid, and the ledger still holds the same entry.
    Works even after the document itself was deleted. Returns (ok, [problems]).
    """
    problems = []
    if not isinstance(cert, dict):
        return False, ["not a certificate"]
    body = {k: cert.get(k) for k in _CERT_FIELDS}
    if not hmac.compare_digest(_sign(body), str(cert.get("signature", ""))):
        problems.append("signature invalid")
    seq = cert.get("ledger_seq")
    if isinstance(seq, bool) or not isinstance(seq, int):
        seq = None
    with _conn() as c:
        row = c.execute("SELECT * FROM ledger WHERE seq=?", (seq,)).fetchone() if seq else None
    if row is None:
        problems.append("ledger entry not found")
    else:
        if row["entry_hash"] != cert.get("ledger_entry_hash") or row["doc_sha256"] != cert.get("sha256"):
            problems.append("ledger entry does not match the certificate")
    ok_chain, _ = verify_ledger()
    if not ok_chain:
        problems.append("ledger chain does not verify")
    return (not problems), problems


def file_matches_certificate(cert: dict, data: bytes) -> bool:
    """True if `data` (your own copy of the PDF) has the SHA-256 written on the certificate."""
    return hmac.compare_digest(sha256_hex(data), str(cert.get("sha256", "")))


# ---------------------------------------------------------
# PER-USER CHAT HISTORY (encrypted too)
# ---------------------------------------------------------
def chat_path(user_id: int) -> Path:
    return CHAT_DIR / f"{user_id}.enc"


def load_user_chat(user_id: int) -> dict:
    p = chat_path(user_id)
    empty = {"qa_history": [], "doc_qa_history": {}}
    if not p.exists():
        return empty
    try:
        return json.loads(decrypt_bytes(p.read_bytes(), user_id).decode("utf-8"))
    except Exception:
        return empty


def save_user_chat(user_id: int, data: dict):
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False).encode("utf-8")
    chat_path(user_id).write_bytes(encrypt_bytes(blob, user_id))


# ---------------------------------------------------------
# COMMAND LINE
# ---------------------------------------------------------
def _cli(argv):
    import argparse
    p = argparse.ArgumentParser(description="Legal Assist+ security tools", add_help=True)
    p.add_argument("--gen-keys", action="store_true", help="print new APP_MASTER_KEY and JWT_SECRET")
    p.add_argument("--make-admin", metavar="EMAIL", help="give an existing account the admin role")
    p.add_argument("--remove-admin", metavar="EMAIL", help="take the admin role away again")
    p.add_argument("--verify", action="store_true", help="verify the ledger, the audit log and all anchors")
    p.add_argument("--anchor", action="store_true", help="write a signed anchor to data/anchors/")
    p.add_argument("--unlock", metavar="EMAIL", help="clear a login lockout")
    args = p.parse_args(argv)

    if args.gen_keys:
        m, j = generate_keys()
        print(f"APP_MASTER_KEY={m}\nJWT_SECRET={j}")
        return 0
    if not any([args.make_admin, args.remove_admin, args.verify, args.anchor, args.unlock]):
        print(__doc__)
        return 0

    init_db()
    if args.make_admin or args.remove_admin:
        email = args.make_admin or args.remove_admin
        role = "admin" if args.make_admin else "user"
        if set_role(email, role):
            print(f"{email}: role is now '{role}'.")
        else:
            print(f"No account with the email {email}. Create it in the app first (Sign Up).")
            return 1
    if args.unlock:
        print("Lockout cleared." if _unlock(args.unlock, "cli") else "That email was not locked.")
    if args.verify:
        res = run_integrity_checks(cli=True)
        print(f"Document ledger : {'OK' if res['ledger_ok'] else 'BROKEN at entry #' + str(res['ledger_bad_seq'])}")
        print(f"Audit log       : {'OK' if res['audit_ok'] else 'BROKEN at entry #' + str(res['audit_bad_seq'])}")
        if not res["anchors"]:
            print("Anchors         : none yet (run --anchor)")
        for a in res["anchors"]:
            print(f"Anchor {a['file']}: {a['status']}")
        if not (res["ledger_ok"] and res["audit_ok"]) or any(a["status"] != "ok" for a in res["anchors"]):
            return 2
    if args.anchor:
        a = create_anchor(cli=True)
        print(f"Anchor written: {ANCHOR_DIR / a['file']}")
        print(f"  ledger head (entry #{a['ledger_seq']}): {a['ledger_head']}")
        print(f"  audit head  (entry #{a['audit_seq']}): {a['audit_head']}")
        print("Keep a copy of this file somewhere outside this computer (e-mail, cloud drive, or commit it to GitHub).")
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
