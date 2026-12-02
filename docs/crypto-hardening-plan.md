# Crypto Hardening Plan — PQC + At-Rest Encryption + Compliance

Status: IN PROGRESS. Branch: `feat/pqc-encryption-hardening`.
Base: `origin/master` = `0013620` (2026-11-29) — confirmed latest via `git fetch origin` (0 ahead / 0 behind).

## Locked requirements (user decisions)
- **Remove RSA** everywhere except **DKIM** (protocol constraint, user chose to keep RSA-2048+ for DKIM signing).
- **Post-quantum hybrid** crypto: ML-KEM-768 + X25519 hybrid key encapsulation (MLKEM768X25519) layered on AES-256-GCM / Ed25519 / X25519.
- **Data at rest encrypted** — no plaintext sensitive data on disk.
- **No plaintext sensitive data in memory/logs** (redact secret values, encrypt before persist, keyed hashing for IPs).
- **Compliance targets ("all" / "MIL-4" = all four)**: SOC 2, GDPR + UK GDPR, CCPA/CPRA (California), DoD Impact Level 4 (NIST SP 800-53 + 800-171 + FIPS 140-3), CMMC Level 2, NIST SP 800-171, UK Def Stan 05-138.

## Audit findings (current state)

### RSA sites (to remove — except DKIM)
| File | Use | Action |
|---|---|---|
| `backend/app/dns_helper.py:140` | RSA-2048 DKIM | **KEEP** (RFC 6376 interop) |
| `docker/site-template/conf/sshd_config:9` | `HostKey ssh_host_rsa_key` | Remove → Ed25519 only |
| `docker/site-template/entrypoint.sh:141` | generates `ssh_host_rsa_key` | Remove → Ed25519 |
| `docker/site-template/container_api.py:2321` | `"ssh-rsa"` allowlist | Drop `ssh-rsa`, keep ed25519/ecdsa |
| `docker/traefik/dynamic/local-tls.yml` | `TLS_ECDHE_RSA_WITH_*` | Remove → ECDSA/Ed25519 ciphers |
| `backend/scripts/secrets-lib.sh:213` | `id_rsa` scan | Drop RSA ref |
| `docs/Troubleshooting.md:154` | `openssl rsa` cmd | Update to ed25519 |

### Symmetric / at-rest today
- Fernet (**AES-128-CBC + HMAC-SHA256**), PBKDF2-SHA256 600k — `encrypt.py`.
- SQLCipher **optional** with graceful fallback to plain SQLite — `database.py` (gap).

### Plaintext-at-rest gaps (to fix)
1. `users.email` (`String(128) unique`) — unencrypted PII.
2. `users.username` (`String(64) unique`) — unencrypted.
3. `users.last_login_ip` — unsalted SHA-256 ("hashed").
4. `domain.acme_email` — unencrypted.
5. `domain.container_api_token` — unencrypted secret token.
6. `ai_activity_log.message` — full prompts/responses plaintext.
7. `consent.ip_address` / `consent.user_agent` — unencrypted.
8. `request_log.ip_hash` — unsalted SHA-256.
9. `backend/enable_all.py:40` — hardcoded secret `"SecureN8NEncryptionKey123!"`.

### Plaintext-in-log leaks (to fix)
- `backend/app/routers/domains.py:808` — `log.info("Updated .env: %s=%s", key, value)` logs the **secret value**.
- `backend/app/routers/domains.py:664` — SSH key injection log (verify no key material).
- `backend/app/routers/secondary_services.py` — audit deploy config logs.
- `backend/app/routers/setup.py` — audit secret rotation logs.

## Target architecture

### `backend/app/crypto_core.py` (new, single crypto authority)
- **KDF**: PBKDF2-HMAC-**SHA512** (FIPS-approved), 1,200,000 iterations, salt = `ENCRYPTION_SALT` (32-byte hex). Derive 64 bytes.
- **Subkeys via HKDF-SHA512** (distinct `info` strings):
  - `FIELD_ENC_KEY` = `gnukontrolr/field-enc/v2` → 32 B (AES-256-GCM)
  - `BLIND_KEY`     = `gnukontrolr/blind-index/v2` → 32 B (HMAC-SHA256)
- **AEAD**: AES-256-GCM, random 12-byte nonce, AAD = UTF-8 context tag (e.g. `users.email`). Format: `enc2:<b64(nonce||ciphertext||tag)>`.
- **Blind index**: `HMAC-SHA256(BLIND_KEY, utf8(normalize(value)))` → hex. For lookup/equality.
- **Post-quantum**: HPKE with `KEM.MLKEM768_X25519`, `HKDF-SHA256`, `AES-256-GCM`. Provide
  `generate_pq_keypair()`, `pq_seal(pub, info, data)`, `pq_open(priv, info, sealed)`. Keypair persisted to vault (`/run/secrets/pq/mlkem_x25519.priv`, 0o600). Used to wrap backup/export keys + rotatable DEK.
- **Zeroization**: `zeroize(bytes)` helper (bytearray + memset).

### `backend/app/encrypt.py` (rewrite)
- `encrypt_field(value, context="")` → AES-256-GCM `enc2:` prefix.
- `decrypt_field(value, context="")` → try `enc2:` (AES-GCM), then legacy `enc:` (Fernet) for migration; else pass-through.
- `blind_index(value)` → HMAC hex.
- Keep `is_encrypted`, `encrypt_dict`, `decrypt_dict` signatures; add `context` param.
- Preserve legacy Fernet decryption (existing `enc:` values must keep decrypting).

### `backend/app/database.py`
- `EncryptedString` → route through new `encrypt_field`/`decrypt_field`.
- Add `BlindIndexString` type (stores HMAC hex, immutable on write).
- **SQLCipher mandatory in production** (no graceful fallback when `ENVIRONMENT=production` and `DB_ENCRYPTION_KEY` unset → fail closed).

### Model changes (blind index + encrypt)
- `users`: add `email_hash` (unique, blind index), encrypt `email`; add `username_hash` (unique), encrypt `username`; `last_login_ip` → keyed HMAC.
- `domain`: encrypt `acme_email`; encrypt `container_api_token` + add `container_api_token_hash` blind index (or store HMAC only if only compared).
- `ai_activity_log.message` → encrypted.
- `consent.ip_address` / `user_agent` → encrypted.
- `request_log.ip_hash` → keyed HMAC (blind index).

### Runtime (ML-KEM requires OpenSSL 3.5+)
- `backend/Dockerfile`: `python:3.14-slim-bookworm` → `python:3.14-slim-trixie` (both builder + runtime).
- `backend/requirements.txt`: `cryptography>=50.0.0`.

## Compliance mapping (COMPLIANCE.md rewrite)
Frameworks: SOC 2 (TSC), GDPR/UK GDPR, CCPA/CPRA, NIST 800-53, NIST 800-171, CMMC L2, DISA STIG, FIPS 140-3, Def Stan 05-138. Include:
- CCPA/CPRA: access/delete/correct/opt-out-of-sale/limit-use rights; self-hosted → no "sale"; data minimization.
- FIPS 140-3: note Python `cryptography` uses OpenSSL; AES-256-GCM/PBKDF2-SHA512/HMAC-SHA512 are FIPS-approved; ML-KEM (FIPS 203) not yet FIPS-140-3 *validated* → documented forward-looking exception.

## Verification
- `pytest backend/test_backend.py` (extend with round-trip, migration `enc:`→`enc2:`, blind index, tamper detection, PQ seal/open).
- `python -m compileall backend/app`.
- `ruff check` if configured.
- Release gate: `pwsh -NoProfile -File D:\opencode\tools\release-gate.ps1 -Path D:\Projects\GnuKontrolR`.
- Security agent scan (gitleaks/Snyk) → SECURITY-GATE.json.
