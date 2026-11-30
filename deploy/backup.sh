#!/bin/sh
set -eu
umask 077

cd "$(dirname "$0")/.."
retention="${BACKUP_RETENTION_DAYS:-30}"
case "$retention" in ''|*[!0-9]*) echo "BACKUP_RETENTION_DAYS must be a nonnegative integer" >&2; exit 1 ;; esac
if [ -n "${BACKUP_AGE_RECIPIENT:-}" ]; then
  command -v age >/dev/null 2>&1 || { echo "age is required when BACKUP_AGE_RECIPIENT is set" >&2; exit 1; }
fi

compose() {
  docker compose --env-file .env.production -f docker-compose.prod.yml "$@"
}

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
backup_root="${BACKUP_DIR:-./backups}"
mkdir -p "$backup_root"
backup_root="$(cd "$backup_root" && pwd)"
work="$(mktemp -d "$backup_root/.compost-incomplete.XXXXXXXX")"
trap 'rm -rf -- "$work"' EXIT
trap 'exit 1' HUP INT TERM
target="$backup_root/$timestamp"

docker volume inspect compost_minio-data compost_firmware-data >/dev/null

compose exec -T postgres sh -ec 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$work/postgres.dump"
compose exec -T telemetry-postgres pg_dump -U telemetry -d telemetry -Fc > "$work/telemetry-postgres.dump"
docker run --rm -v compost_minio-data:/source:ro -v "$work:/backup" alpine:3.22 \
  tar -czf /backup/minio-data.tar.gz -C /source .
docker run --rm -v compost_firmware-data:/source:ro -v "$work:/backup" alpine:3.22 \
  tar -czf /backup/firmware-data.tar.gz -C /source .

(cd "$work" && sha256sum postgres.dump telemetry-postgres.dump minio-data.tar.gz firmware-data.tar.gz > SHA256SUMS)

if [ -n "${BACKUP_AGE_RECIPIENT:-}" ]; then
  archive="$work/backup.tar.gz"
  tar -czf "$archive" -C "$work" SHA256SUMS postgres.dump telemetry-postgres.dump minio-data.tar.gz firmware-data.tar.gz
  age -r "$BACKUP_AGE_RECIPIENT" -o "$work/backup.age" "$archive"
  target="$target.age"
  ln "$work/backup.age" "$target"
else
  mv -T --no-clobber "$work" "$target"
  if [ -d "$work" ]; then
    echo "Backup already exists: $target" >&2
    exit 1
  fi
fi

# Limit retention to paths this script can have published.
stamp='[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z'
find "$backup_root" -mindepth 1 -maxdepth 1 -mtime "+$retention" \
  \( \( -type d -name "$stamp" -exec test -f '{}/SHA256SUMS' \; \) -o \( -type f -name "$stamp.age" \) \) \
  -exec rm -rf -- {} +
echo "Backup created and checksummed: $target"
