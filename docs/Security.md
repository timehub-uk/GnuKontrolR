# Security

## Authentication

### JWT Tokens

All API requests (except login) require a valid JWT token:
- Signed with `SECRET_KEY` from `.env`
- Expires after 24 hours by default
- Refreshed automatically by the frontend

### Password Storage

- Passwords are hashed with **bcrypt** using `passlib`
- Support PINs also use bcrypt hashing
- No plaintext passwords stored anywhere

### Default Credentials

The installer generates random passwords for:
- MySQL root password
- PostgreSQL password
- JWT SECRET_KEY
- PowerDNS API key

These are stored in `.env` (permissions 600).

## Network Security

### Container Isolation
- Customer site containers are fully isolated
- No host network access from customer containers
- Resource limits via Docker

### Firewall
- Fail2ban with custom jail rules
- Geo-blocking via iptables ipset (optional)
- Traefik middleware for IP whitelisting

### CVE Monitoring
- Built-in CVE feed from NVD and CVE.org
- Searchable, filterable by severity
- 6-hour cache to avoid rate limits

## API Security

### CSRF Protection
- Origin and Referer headers validated on all mutating requests
- Strict host comparison (not substring match)

### Rate Limiting
- 200 requests per 15-minute window by default
- Configurable via Traefik middleware

### Input Validation
- SQL identifiers sanitised (alphanumeric + underscore only)
- PEM certificates validated before writing
- PHP ini directives checked against security-critical keys
- No shell interpolation in admin account creation (env vars + single-quoted heredoc)

## Docker Security

### Socket Access
- Docker socket mounted read-only where possible
- Panel API user in `docker` group for container management
- Docker socket GID detected at deploy time

### cAdvisor
- Runs with `privileged: true` (required for host metrics)
- Only accessible on internal network

### Container Images
- Regular base image pulls (`docker compose pull`)
- Security updates applied via `panel update` or `setup.sh cmd_update`

## Secrets Management

| Secret | Location | Protection |
|--------|----------|------------|
| DB passwords | `.env` | File permissions 600 |
| JWT SECRET_KEY | `.env` | 600, never exposed in logs |
| PowerDNS API key | `.env` + `pdns.conf` | Overwritten by `setup.sh` |
| MySQL root password | `.env` | Passed via `MYSQL_PWD` env var (never in `ps aux`) |
| User passwords | Database | bcrypt hashed |

## Multi-Factor Authentication (MFA)

- TOTP-based (RFC 6238) with SHA-256 digest; 6 digits, 30s period
- Enforced for admin/superadmin roles (`MFA_REQUIRED_ROLES` env var)
- Recovery codes supported; device management via `/api/mfa/*`
- Short-lived MFA challenge tokens (5 min) before full session issued

## Internal Security Auditor & Debugger

- `GET /api/internal/security-audit` — admin-only; checks MFA enrollment, inactive accounts, AI abuse blocks
- `GET /api/internal/debug` — admin-only; aggregates system stats, user/log counts, version
- Both endpoints require admin role

## Encryption at Rest

- Field-level **AES-256-GCM** (authenticated, FIPS-approvable) for all PII fields, with per-field AAD context binding
- Legacy Fernet (`enc:`) values still decrypt for backward compatibility; new writes use `enc2:` (AES-256-GCM)
- Keyed-HMAC **blind indexes** for `username`/`email` so login and uniqueness work without persisting plaintext
- Post-quantum hybrid (**ML-KEM-768 + X25519**, HPKE `KEM.MLKEM768_X25519`) wraps backup/DEK keys for quantum forward-secrecy
- Keys derived via PBKDF2-HMAC-SHA512 (1.2M iterations) → HKDF-SHA512 subkeys from `ENCRYPTION_KEY`/`SECRET_KEY`
- `ENCRYPTION_SALT` required in production (no hardcoded fallback)
- SQLCipher whole-database encryption **mandatory in production** (`DB_ENCRYPTION_KEY`); fails closed (no plaintext SQLite fallback)
- AI provider credentials and AI activity-log messages encrypted at rest

## Asymmetric keys (RSA removed)

- SSH host keys: **Ed25519 only** (RSA removed)
- TLS: **ECDSA / Ed25519** ciphers (RSA suites removed)
- DKIM: RSA-2048 retained **only** for RFC 6376 mail interop (documented exception)

## OpenPGP (PGP) key infrastructure

- Every user (superadmin and ordinary users) gets an **OpenPGP keypair** generated
  automatically at account creation (UID = their email address).
- The superadmin's key is the panel **master signing key** (first user = master).
- Every ordinary user's key carries an **endorsement signature** from the
  superadmin's master key, binding `{email, fingerprint}` (web-of-trust).
- User private keys are stored **encrypted at rest** (AES-256-GCM) in the
  `user_pgp_keys` table; public keys + fingerprints are exposed via
  `GET /api/users/{id}/pgp-key` and `GET /api/users/me`.
- The **`.key` secrets backup** is PGP **signed + password-encrypted** (OpenPGP
  symmetric AES-256 + superadmin signature); `POST /api/setup/backup-key` returns
  `{filename, content, fingerprint}` and `/restore-key` decrypts it.
- Every PGP action is attributable to the actor's **fingerprint** via
  `user_id → user_pgp_keys.fingerprint`.
- Implementation: `pysequoia` (Rust Sequoia PGP bindings).

## WebSocket Security

- AI WebSocket uses short-lived (30s), single-use `ws_token` (M12-style)
- Token bound to user + domain + agent; validated on connect
- Container name validated against allowlist (SSRF prevention)

## Production Checklist

- [ ] Change all default secrets in `.env`
- [ ] Enable Fail2ban rules in Security → Fail2ban
- [ ] Configure geo-blocking if needed
- [ ] Review Grafana dashboards for anomalies
- [ ] Set up regular backups
- [ ] Monitor CVE feed weekly
- [ ] Keep system updated (`panel update`)
- [ ] Use strong admin passwords
- [ ] Disable unused services in `docker-compose.yml`
