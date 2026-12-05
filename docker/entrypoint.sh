#!/bin/sh
# Runs Grout as PUID:PGID (Unraid default 99:100, nobody:users).
# /config is Grout's own and gets its owner fixed; /output holds your files and is never chowned.
set -e

DATA="${GROUT_DATA:-/config}"
OUT="${GROUT_OUTPUT:-/output}"
mkdir -p "$DATA" "$OUT"

if [ "$(id -u)" = "0" ]; then
  PUID="${PUID:-99}"
  PGID="${PGID:-100}"
  if [ "$(stat -c '%u:%g' "$DATA")" != "$PUID:$PGID" ]; then
    echo "Grout: setting owner of $DATA to $PUID:$PGID"
    chown -R "$PUID:$PGID" "$DATA" || echo "Grout: could not change owner of $DATA, continuing"
  fi
  if ! setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- test -w "$OUT"; then
    echo "Grout: warning: $OUT is not writable by $PUID:$PGID; downloads will fail until it is"
  fi
  umask "${UMASK:-002}"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups -- "$@"
fi

umask "${UMASK:-002}"
exec "$@"
