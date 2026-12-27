#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
dir=${BACKUP_DIR:-./backups}
mkdir -p "$dir"
stamp=$(date -u +%Y%m%dT%H%M%SZ)
tmp=$(mktemp "$dir/.almaly-XXXXXX")
trap 'rm -f "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
docker compose exec -T postgres pg_dump -U postgres -d almaly -Fc > "$tmp"
test -s "$tmp"
docker compose exec -T postgres pg_restore --list < "$tmp" > /dev/null
mv "$tmp" "$dir/almaly-$stamp.dump"
find "$dir" -type f -name 'almaly-????????T??????Z.dump' -mtime +13 -exec rm -f {} +
printf '%s\n' "$dir/almaly-$stamp.dump"
