# Legal Assist+ : security and blockchain, examiner Q&A

Short, honest answers. Everything here is implemented in the code; the page *Security & Blockchain Lab* in the app demonstrates it live.

## Algorithms at a glance

| Purpose | Algorithm | Parameters | Code |
|---|---|---|---|
| Document encryption | **AES-256-GCM (authenticated encryption)** | 256-bit key, fresh random 12-byte nonce per file, 16-byte tag, user id bound as associated data | `security_utils.encrypt_bytes / decrypt_bytes` |
| Password storage | **scrypt (memory-hard KDF)** | n=2^14, r=8, p=1, 16-byte random salt per user, 32-byte output (about 16 MiB per guess) | `security_utils._hash_password` |
| Sessions | **JWT, HS256 (HMAC-SHA256)** | 8 hours expiry, signature checked on every interaction, role re-read from the database | `security_utils.create_token / verify_token` |
| Document and audit chains | **SHA-256 hash chain** | each entry hashes the previous entry's hash, so changing any entry breaks every later link | `security_utils._ledger_append / _audit_append` |
| Anchors | **HMAC-SHA256 signature** | signing key derived from the master key with HMAC-SHA256; covers both chain heads and the time | `security_utils.create_anchor` |
| Public timestamp | **OpenTimestamps (Merkle tree, Bitcoin)** | SHA-256 of the anchor file goes to calendar servers; their Merkle root is written into a Bitcoin transaction | `ots_anchor.stamp_file / verify_on_bitcoin` |
| Brute-force defence | **Lockout** | 5 wrong passwords then 15 minutes lock (also for unknown e-mails; failures stored under a keyed pseudonym) | `security_utils.login` |
| Hostile uploads | **Validation + prompt-injection guard** | PDF only, magic bytes %PDF, max 10 MB; document text fenced as untrusted; hidden characters removed; images stripped from model output | `security_utils.validate_upload, prompt_guard.py` |

## Questions and answers

### 1. Which hash algorithm do you use, and why?

SHA-256 (256-bit output). It is collision-resistant, standard, fast to verify and it is the same hash that Bitcoin and OpenTimestamps use, so our anchor hash can be checked by anybody. SHA-1 and MD5 are broken and are not used.

### 2. How does your hash chain work, and what does it protect?

Every entry stores the hash of the previous entry. The hash of an entry is SHA-256 over (previous hash, time, actor, event, detail). Changing, inserting or removing an old entry changes its hash, so the next entry's 'previous hash' no longer matches and verification fails at that exact entry. This makes the log tamper-EVIDENT. It is not tamper-proof: someone who controls the database could recompute all hashes.

### 3. Then how do you stop someone recomputing the whole chain?

With anchors. An anchor freezes the newest hash of each chain and is signed with HMAC-SHA256. Its SHA-256 is then timestamped on the Bitcoin blockchain. A rewritten chain has a different head than the one on Bitcoin, and nobody can change a Bitcoin block afterwards. The lab's second tamper button shows exactly this.

### 4. Is this a blockchain?

We do not run our own blockchain. We use private hash chains for our records and the public Bitcoin blockchain as a notary for their heads. Only a 32-byte hash is sent: never documents, names or user data.

### 5. What exactly is written to Bitcoin?

Not our hash directly. OpenTimestamps calendar servers collect many hashes into a Merkle tree and put the tree's root into one Bitcoin transaction. Our .ots proof file contains the path (a list of 'append bytes' and 'SHA-256' steps) from our anchor hash up to the Merkle root of the Bitcoin block.

### 6. How can you prove it, independently of your own software?

Two ways. (1) Drop the anchor .json and the .ots file on opentimestamps.org. (2) Use the lab's 'Verify on the Bitcoin network' button: it replays the proof itself and compares the result with the Merkle root that a public block explorer reports for that block. Equal roots prove the anchor existed no later than that block.

### 7. Why AES-GCM and not plain AES-CBC?

GCM is authenticated encryption: besides hiding the content it produces a 16-byte tag, so any change to the ciphertext is detected and decryption is refused. CBC gives secrecy only and needs a separate MAC.

### 8. What are the nonce and the associated data?

The nonce is a fresh random 12-byte value per file (a nonce must never repeat under the same key). The associated data is the user id: it is not encrypted but it is authenticated, so a file copied into another user's folder fails to decrypt. The lab shows this.

### 9. Why scrypt for passwords and not SHA-256?

SHA-256 is designed to be fast, which helps attackers. scrypt is deliberately slow and memory-hard (about 16 MiB per guess with n=2^14, r=8), which makes mass guessing on GPUs expensive. A random salt per user means equal passwords give different hashes and prevents rainbow tables.

### 10. How do sessions work? What is a JWT?

After login the server issues a JSON Web Token signed with HS256 (HMAC-SHA256 with a secret key). It carries user id, role and expiry (8 hours). If anybody edits the payload (for example role=admin) the signature no longer matches and the token is rejected. Admin rights are also re-read from the database on every call.

### 11. Where is the key, and what if it is lost?

The 256-bit master key and the JWT secret are in the .env file (never in Git). Sub-keys (anchor signing, pseudonyms) are derived from the master key with HMAC-SHA256. If the master key is lost the encrypted documents cannot be read, so it must be backed up. In production it would live in a key vault with rotation.

### 12. What attacks are covered, and what is NOT covered?

Covered: stolen database or disk (encrypted data, salted slow password hashes), password guessing (lockout, scrypt), edited logs (hash chain + anchors), forged sessions (HMAC), hostile PDFs (validation, injection guard). Not covered: multi-factor login, password reset flow, rate limiting of questions, HTTPS in the demo (a TLS proxy is needed in production), an external penetration test. We list these openly in SECURITY.md.

### 13. How does this relate to the law?

The consent step, the 7-day automatic deletion and the 'delete my data' button follow the data-minimisation and erasure ideas of the Digital Personal Data Protection Act, 2023. Documents are never put on a blockchain, so erasure stays possible.

## Five-minute demo script

1. Open **Security & Blockchain Lab** > *Overview*: say the four layers and show the flow from upload to Bitcoin.
2. *Hash chain lab*: change one character in the SHA-256 box (about 128 of 256 bits flip). Click **Edit block 3 only** (chain breaks at block 3). Click **Reset**, then **Edit block 3 and recompute all hashes**: the chain passes but the anchor check fails. Say: this is why we anchor on Bitcoin.
3. *Encryption lab*: **Encrypt and attack it**: owner decrypts, another user fails, one flipped bit fails. Then **Hash it twice** (scrypt) and **Issue a token and try to forge it** (JWT).
4. *Live system & Bitcoin*: show the real counts and the green integrity line, select the anchor, click **Verify on the Bitcoin network**: the two Merkle roots are equal. Open the block link to show the same root on a public explorer.
5. Close with the limits (no MFA, no password reset, demo has no HTTPS) and say they are listed in SECURITY.md.
