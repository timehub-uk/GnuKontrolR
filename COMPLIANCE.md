# COMPLIANCE.md

Readiness assessment (**not** certification, audit, or legal opinion). Last updated 2026-12-02.

## Scope
Self-hosted, multi-domain web hosting control panel (FastAPI + React + Docker). Handles user PII, domains, databases, email, AI provider credentials, AI conversation logs, audit logs.

## Frameworks assessed
SOC 2 (Trust Services Criteria), GDPR + UK GDPR (and PECR for cookies/marketing), **CCPA / CPRA (California)**, DoD Impact Level 4 (NIST SP 800-53 + 800-171 + FIPS 140-3), CMMC Level 2, NIST SP 800-171, DISA STIG, FIPS 140-3, UK Def Stan 05-138, Cyber Essentials, OWASP ASVS L2/L3. Out of scope: PCI DSS, HIPAA.

The user's "MIL-4" requirement is read as **all four** of: DoD IL4, CMMC L2, NIST SP 800-171, and UK Def Stan 05-138.

## Crypto posture (this pass)
- **Symmetric at rest**: AES-256-GCM (FIPS-approvable) with per-field AAD binding, `enc2:` prefix; legacy Fernet (`enc:`) still decrypts.
- **KDF**: PBKDF2-HMAC-SHA512 (1.2M iters) → HKDF-SHA512 subkeys (FIPS-approved; upgraded from PBKDF2-SHA256).
- **Lookup fields**: keyed-HMAC (HMAC-SHA256) blind indexes for username/email — no plaintext PII persisted.
- **SQLCipher**: whole-DB encryption mandatory in production (fails closed; no plaintext SQLite fallback).
- **Post-quantum**: HPKE ML-KEM-768 + X25519 hybrid (`KEM.MLKEM768_X25519`) for backup/DEK wrapping.
- **RSA removed** everywhere except DKIM (RFC 6376 interop): SSH host keys → Ed25519, TLS → ECDSA/Ed25519.
- **FIPS 140-3 note**: Python `cryptography` uses OpenSSL; AES-256-GCM, PBKDF2-SHA512, HMAC-SHA256/512, ECDSA are FIPS-approvable. ML-KEM is FIPS 203-standardized but **not yet FIPS 140-3 *validated*** — a forward-looking exception (documented decision). The runtime base image is Debian Trixie (OpenSSL 3.5+) to enable ML-KEM.

## Control matrix (Met / Partial / Gap)
- TLS 1.2+ with ECDSA/Ed25519 ciphers + HSTS: Met
- Security headers (CSP, HSTS, X-Frame-Options, etc.): Met
- Field-level at-rest encryption (AES-256-GCM) for all PII + blind indexes for identifiers: Met
- Whole-DB at-rest encryption (SQLCipher) mandatory in prod: Met
- AI activity-log messages + AI provider credentials encrypted at rest: Met
- Hardcoded default credentials removed (enable_all): Met
- Secret values never logged (redacted in domains/setup/secondary_services): Met
- Keyed-HMAC IP pseudonymization (no raw IP at rest): Met
- No FIPS 140-3 *validated* crypto module: Gap (org decision — ML-KEM not yet validated)
- Backup files at rest unencrypted: Gap
- TOTP default SHA256: Met
- bcrypt + complexity + history + lockout: Met (bcrypt is not a FIPS KDF — see decisions)
- JWT (short expiry) + rotation + blacklist + cookies + CSRF + idle timeout: Met
- RBAC + admin PIN: Met
- MFA not enforced for all admins: Partial
- PasswordPolicy model unused: Partial
- Per-user audit log: Met
- Security advisor / CVE / ClamAV / fail2ban / geo-blocking: Met
- Container isolation: Met
- Logs not centralized; retention <12mo some: Partial
- Consent management (granular prefs not persisted): Partial
- DSAR + erasure + portability export: Partial (manual)
- Art. 30 register: Met
- Breach events (in-app only): Partial
- Data retention cleanup: Met
- CI (ruff/hadolint/Trivy/gitleaks; pytest added this pass): Partial
- No SBOM: Gap
- Secret in git history (PDNS key): Gap

## Top risks
1. PowerDNS API key in git history (rotate + purge).
2. MFA not enforced for all admins.
3. Backup files unencrypted at rest.
4. FIPS 140-3 validated module not used (ML-KEM forward-looking).
5. No SBOM; secret scanning non-blocking in CI.

## CCPA / CPRA (California)
Self-hosted, so GnuKontrolR is a service provider / does not "sell" personal information by default. Rights covered:
- Right to know / access → `/api/compliance` DSAR export (Partial — manual).
- Right to delete → erasure endpoint (anonymizes email/username to `deleted_<id>@deleted.local`).
- Right to correct → profile update.
- Right to opt-out of sale → N/A (no sale); marketing opt-in flag present.
- Right to limit use of sensitive personal info → consent flags + encryption of sensitive fields.
- Non-discrimination → N/A.

## Decisions needed (lead)
- FIPS 140-3 validation scope (validated module vs. approvable primitives).
- MFA enforcement for all admins.
- Backup encryption (LUKS / age / gpg).
- Secret rotation + git history rewrite (destructive).
- Password hashing for FIPS (bcrypt → PBKDF2-SHA512/Argon2 trade-off).
- Org evidence: risk register, SoA, DPIA, access reviews, training, BCP/DR tests, vendor DPAs.

## Fixed this pass (2026-12-02)
- Field encryption upgraded Fernet (AES-128-CBC) → AES-256-GCM with AAD context binding.
- Blind indexes added for username/email (no plaintext identifiers at rest).
- SQLCipher whole-DB encryption made mandatory in production (fail closed).
- RSA removed from SSH host keys, TLS ciphers, and SSH key allowlist (DKIM retained).
- Post-quantum hybrid (ML-KEM-768 + X25519) key-encapsulation layer added.
- KDF upgraded to PBKDF2-HMAC-SHA512 (FIPS-approvable).
- Hardcoded secondary-service credentials removed; secret values redacted from all logs.
- AI activity-log messages encrypted at rest.
- Base image bumped to Debian Trixie (OpenSSL 3.5+) + cryptography >= 50.0.0 for ML-KEM.

## Data map (summary)
- Users: PII encrypted at rest (AES-256-GCM); username/email additionally blind-indexed.
- Domains: acme_email + container API token encrypted.
- AI activity log: messages encrypted; AI provider API keys encrypted.
- Consent records: IP + user agent encrypted.
- Audit/request logs: IP keyed-HMAC pseudonym (no raw IP).
- Backups: unencrypted (gap).
