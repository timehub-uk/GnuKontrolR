# Security

## Authentication

### JWT Tokens

All API requests (except login) require a valid JWT token:
- Signed with `SECRET_KEY` from `.env`
- Sent as httpOnly cookies, so page scripts cannot read them
- The access token lasts 15 minutes and the refresh token 7 days
- A password change ends the user's other sessions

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
- Only the Docker API proxy mounts the socket for the panel, and it allows a fixed list of calls
- Docker socket GID detected at deploy time

### cAdvisor
- Only accessible on internal network

### Container Images
- Regular base image pulls (`docker compose pull`)
- Security updates applied via `setup.sh update`, followed by **Rebuild** on each site (Docker page)

## Secrets Management

| Secret | Location | Protection |
|--------|----------|------------|
| DB passwords | `.env` | File permissions 600 |
| JWT SECRET_KEY | `.env` | 600, never exposed in logs |
| PowerDNS API key | `.env` + `pdns.conf` | Overwritten by `setup.sh` |
| MySQL root password | `.env` | Passed via `MYSQL_PWD` env var (never in `ps aux`) |
| User passwords | Database | bcrypt hashed |

Run `sudo bash setup.sh rotate-secrets` to replace the signing key and the MySQL, PostgreSQL and Redis passwords. Everyone has to sign in again.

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

- Field-level Fernet (AES-128-CBC + HMAC-SHA256) for all PII fields
- AI provider credentials encrypted with separate Fernet key
- Encryption key derived via PBKDF2 (600k iterations) from `ENCRYPTION_KEY`/`SECRET_KEY`
- `ENCRYPTION_SALT` required in production (no hardcoded fallback)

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
- [ ] Keep system updated (`setup.sh update`)
- [ ] Use strong admin passwords
- [ ] Disable unused services in `docker-compose.yml`
