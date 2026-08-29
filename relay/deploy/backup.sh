#!/usr/bin/env bash
set -euo pipefail

app_dir="${TLIAO_RELAY_APP_DIR:-/srv/tliao/apps/tliao/relay}"
backup_dir="${TLIAO_RELAY_BACKUP_DIR:-/srv/tliao/backups/relay}"
retention_days="${TLIAO_RELAY_BACKUP_RETENTION_DAYS:-14}"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"

install -d -m 700 "$backup_dir"
umask 077
cd "$app_dir"

docker compose --env-file .env exec -T postgres \
  pg_dump --format=custom --no-owner --username=relay --dbname=relay \
  > "$backup_dir/relay-$timestamp.dump"

find "$backup_dir" -type f -name 'relay-*.dump' -mtime "+$retention_days" -delete
test -s "$backup_dir/relay-$timestamp.dump"
printf 'backup=%s\n' "$backup_dir/relay-$timestamp.dump"
