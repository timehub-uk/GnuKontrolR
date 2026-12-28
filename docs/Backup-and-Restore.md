# Backup & Restore

## Backup

```bash
cd /opt/gnukontrolr
sudo bash setup.sh backup
```

This creates `backups/YYYYMMDD_HHMMSS/` with:

| File | Contents |
|------|----------|
| `mysql_all.sql.gz`, `postgres_all.sql.gz` | All shared databases |
| `panel.db.gz` | The panel's own database |
| `sites.tar.gz` | Site files |
| `site-databases/` | The private database of each running site |
| `mail.tar.gz`, `powerdns.tar.gz`, `dkim.tar.gz` | Mail, DNS zones and mail signing keys |
| `env.bak`, `config.tar.gz`, `panel_ssh.tar.gz` | Settings and keys |
| `SHA256SUMS` | Checksums that the restore verifies |

The folder holds every password. Copy it to another machine and keep it safe.
Not included: Redis (cache and sessions), Prometheus and Grafana data, and Let's Encrypt
certificates, which Traefik requests again.

## Restore

```bash
cd /opt/gnukontrolr
sudo bash setup.sh restore                    # lists the backups
sudo bash setup.sh restore 20260101_030000    # or name one
```

The restore checks the checksums, asks you to type `restore`, and then replaces all
databases, site files, mail and DNS zones. The private site databases stay as they
are. The command prints how to load one of them.

A backup made before `SHA256SUMS` was added cannot be restored with this command.
Load its `mysql_all.sql` by hand:

```bash
MYSQL_PWD="$(grep ^MYSQL_ROOT_PASSWORD= .env | cut -d= -f2-)" \
  docker compose exec -T -e MYSQL_PWD mysql mysql -u root < backups/FOLDER/mysql_all.sql
```

## Automation

```bash
# Root's crontab: every day at 3 AM
0 3 * * * cd /opt/gnukontrolr && /usr/bin/bash setup.sh backup

# Delete backups older than 7 days
0 4 * * * find /opt/gnukontrolr/backups -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} +
```
