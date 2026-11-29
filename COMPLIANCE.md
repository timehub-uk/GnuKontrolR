# COMPLIANCE.md

Readiness assessment (not certification). Last updated 2026-11-29.

## Scope
Self-hosted, multi-domain web hosting control panel (FastAPI + React + Docker). Handles user PII, domains, databases, email, AI provider credentials, audit logs.

## Frameworks assessed
SOC 2, GDPR/UK GDPR + PECR, ISO/IEC 27001:2022, NIST SP 800-53, NIST 800-171, CMMC L2, DISA STIG, FIPS 140-3, UK Def Stan 05-138, Cyber Essentials, OWASP ASVS L2/L3. Out of scope: PCI DSS, HIPAA.

## Control matrix (Met / Partial / Gap)
- TLS 1.2+ with modern ciphers + HSTS: Met
- Security headers: Met
- Field-level at-rest encryption (Fernet) for PII (extended 2026-11-29 to company, city, state, country): Met
- SQLite file + backups unencrypted: Gap
- No FIPS 140-3 validated crypto: Gap (org decision)
- TOTP default SHA256 (changed from SHA1): Met
- bcrypt + complexity + history + lockout: Met
- JWT (short expiry) + rotation + blacklist + cookies + CSRF + idle timeout: Met
- RBAC + admin PIN: Met
- MFA optional, not enforced for admins: Partial
- PasswordPolicy model unused: Partial
- Per-user audit log with IP hashing: Met
- Security advisor/CVE/ClamAV/fail2ban/geo: Met
- Container isolation: Met
- Logs not centralized; retention <12mo some: Partial
- Consent management: Partial (granular prefs not persisted)
- DSAR + erasure + portability export: Partial (manual)
- Art.30 register: Met
- Breach events (in-app only): Partial
- Data retention cleanup: Met
- CI (ruff/hadolint/Trivy/gitleaks continue-on-error, no pytest): Partial
- No SBOM: Gap
- Default changeme_* credentials: Gap
- Secret in git history (PDNS key): Gap

## Top risks
1. PowerDNS API key leaked in git history (rotate + purge).
2. MFA not enforced for admins.
3. SQLite + backups unencrypted at rest.
4. Secret scanning non-blocking in CI.
5. No tests in CI.

## Fixed this pass (2026-11-29)
- Extended field-level encryption to company, city, state, country.
- TOTP default algorithm changed to SHA256.
- AI WebSocket secured with short-lived token auth (C1).
- Dependencies updated; 0 known vulnerabilities.

## Decisions needed (lead)
- MFA enforcement for admins.
- At-rest DB encryption approach (SQLCipher vs LUKS).
- Secret rotation + git history rewrite (destructive).
- DPA/email breach notification.
- FIPS 140-3 validation scope.
- Org evidence: risk register, SoA, DPIA, access reviews, training, BCP/DR tests, vendor DPAs.

## Data map (summary)
- Users: PII encrypted at rest (field-level).
- Domains, databases, email, audit logs, AI credentials, backups (unencrypted).
