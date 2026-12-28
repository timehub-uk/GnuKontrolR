# docker/dovecot/

Dovecot IMAP/POP3 mail server configuration.

## Configuration

Dovecot uses the default configuration of the `dovecot/dovecot` Docker image.
`panel.conf` in this folder is added to it. It switches POP3 on and keeps Dovecot on IPv4.

Every mailbox accepts the same password, `USER_PASSWORD` in `.env`. The ports are
therefore published on `127.0.0.1` only. Set up real accounts before you set
`MAIL_BIND_ADDRESS=0.0.0.0`. The image also contains a self-signed certificate that is the
same for everyone who downloads it, so mount your own over `/etc/dovecot/ssl` first.

## Ports

| Port | Protocol |
|---|---|
| 143 | IMAP |
| 993 | IMAPS (TLS) |
| 110 | POP3 |
| 995 | POP3S (TLS) |

## Customisation

Add settings to `panel.conf`, then run `docker compose up -d --force-recreate dovecot`.

## Mail storage

Mail is stored in the `dovecot_data` Docker volume at `/srv/vmail` inside the container.

## Integration with Postfix

Postfix delivers mail; Dovecot handles retrieval (IMAP/POP3). In a production
deployment you will need to configure Dovecot's auth backend to match your
user database and set up Postfix → Dovecot LMTP delivery.
