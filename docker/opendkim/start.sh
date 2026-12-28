#!/bin/sh
# Run OpenDKIM and reload it when the panel adds a domain or changes a key.
set -eu
keys=/etc/opendkim/keys
conf=/tmp/opendkim.conf

# The panel writes these tables with the first DKIM key. Until then OpenDKIM
# starts with empty ones, because it refuses to start without them.
: > /tmp/empty.table
write_conf() {
    signing=$keys/signing.table
    key=$keys/key.table
    if [ ! -r "$signing" ] || [ ! -r "$key" ]; then
        signing=/tmp/empty.table
        key=/tmp/empty.table
    fi
    {
        cat /etc/opendkim/opendkim.conf
        echo "KeyTable refile:$key"
        echo "SigningTable refile:$signing"
    } > "$conf"
}
state() { ls -lR --time-style=full-iso "$keys" 2>/dev/null | cksum; }

seen=$(state)
write_conf
opendkim -f -x "$conf" &
pid=$!
trap 'kill "$pid" 2>/dev/null; wait "$pid"; exit 0' TERM INT

while kill -0 "$pid" 2>/dev/null; do
    sleep 10 & wait $! || true
    now=$(state)
    if [ "$now" != "$seen" ]; then
        seen=$now
        write_conf
        kill -USR1 "$pid"
    fi
done
wait "$pid"
