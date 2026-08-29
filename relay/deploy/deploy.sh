#!/usr/bin/env bash
set -euo pipefail

app_dir="${TLIAO_RELAY_APP_DIR:-/srv/tliao/apps/tliao/relay}"
env_file="${TLIAO_RELAY_ENV_FILE:-$app_dir/.env}"

cd "$app_dir"
test -r "$env_file"

set -a
# shellcheck disable=SC1090
. "$env_file"
set +a

: "${TLIAO_HOSTNAME:?TLIAO_HOSTNAME is required}"
: "${TLIAO_POSTGRES_PASSWORD:?TLIAO_POSTGRES_PASSWORD is required}"
: "${TLIAO_JWT_SECRET:?TLIAO_JWT_SECRET is required}"
: "${TLIAO_CODE_PEPPER:?TLIAO_CODE_PEPPER is required}"
: "${TLIAO_PUSH_SECRET:?TLIAO_PUSH_SECRET is required}"

case "$TLIAO_HOSTNAME" in
  http://*|https://*|*/*|*:*)
    printf 'TLIAO_HOSTNAME must be a hostname without scheme, path, or port\n' >&2
    exit 1
    ;;
esac

for name in TLIAO_POSTGRES_PASSWORD TLIAO_JWT_SECRET TLIAO_CODE_PEPPER TLIAO_PUSH_SECRET; do
  value="${!name}"
  if [ "${#value}" -lt 32 ]; then
    printf '%s must contain at least 32 characters\n' "$name" >&2
    exit 1
  fi
done

docker compose --env-file "$env_file" config --quiet
docker compose --env-file "$env_file" pull
docker compose --env-file "$env_file" build --pull api worker
docker compose --env-file "$env_file" up -d --remove-orphans

deadline=$((SECONDS + 180))
until curl --fail --silent --show-error --max-time 10 \
  "https://$TLIAO_HOSTNAME/readyz" >/dev/null; do
  if [ "$SECONDS" -ge "$deadline" ]; then
    docker compose --env-file "$env_file" ps
    docker compose --env-file "$env_file" logs --tail 120 api caddy
    exit 1
  fi
  sleep 3
done

docker compose --env-file "$env_file" ps
curl --fail --silent --show-error --max-time 10 \
  "https://$TLIAO_HOSTNAME/healthz"
printf '\nrelay_deploy_ok host=%s release=%s\n' \
  "$TLIAO_HOSTNAME" "${TLIAO_RELEASE:-unknown}"
