#!/usr/bin/env bash
# Run from any directory on the Ubuntu host. Never source or print .env.lite.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
envfile=.env.lite
py=python3
python3 -V >/dev/null 2>&1 || py=python
dc() {
  local args=(-f docker/docker-compose.lite.yaml)
  if [[ -n "$(setting LITE_DOMAIN)" ]]; then args+=(-f docker/docker-compose.lite.tls.yaml); fi
  docker compose --env-file "$envfile" "${args[@]}" "$@"
}
setting() { sed -n "s/^$1=//p" "$envfile" | head -1 | tr -d '\r'; }
init() {
  if [[ -e "$envfile" ]]; then echo '保留现有 .env.lite'; return; fi
  "$py" - <<'PY'
import pathlib,secrets,re
s=pathlib.Path(".env.lite.example").read_text(encoding="utf8")
with open(".env.lite","x",encoding="utf8") as f:
    f.write(re.sub(r"(?m)^([A-Z_]+(?:SECRET|PASSWORD))=$",lambda m:m[1]+"="+secrets.token_hex(24),s))
PY
  chmod 600 "$envfile"
  echo '已生成 .env.lite。初始账号的独立密码见 AUTH_ADMIN_PASSWORD / AUTH_ANALYST_PASSWORD。'
}
health() {
  dc ps
  dc exec -T backend python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8000/internal/ready",timeout=10).read().decode())'
  local addr
  addr=$(setting LITE_BIND)
  local url="http://127.0.0.1:${addr##*:}"
  if [[ -n "$(setting LITE_DOMAIN)" ]]; then url="https://$(setting LITE_DOMAIN)"; fi
  curl --retry 5 --retry-all-errors --retry-delay 2 -fsS --max-time 10 "$url/api/auth/options"
  echo
}
backup() {
  local dir
  dir=".lite-backups/$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$dir"
  dc exec -T mysql sh -ec 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysqldump --single-transaction --no-tablespaces --set-gtid-purged=OFF -uroot --databases dw meta' | gzip > "$dir/mysql.sql.gz"
  dc exec -T postgres pg_dump -U langgraph -Fc langgraph > "$dir/postgres.dump"
  dc exec -T backend python -m app.scripts.lite_backup > "$dir/state.tar.gz"
  cp "$envfile" "$dir/secrets.env"
  gzip -t "$dir/mysql.sql.gz" "$dir/state.tar.gz"
  test -s "$dir/postgres.dump"
  (cd "$dir" && sha256sum mysql.sql.gz postgres.dump state.tar.gz secrets.env > SHA256SUMS)
  echo "已备份到 $dir。含敏感凭据，禁止放进网站目录。"
  "$py" - <<'PY'
from pathlib import Path
import re
root=Path('.lite-backups')
sets=sorted(p for p in root.iterdir() if re.fullmatch(r'\d{8}T\d{6}Z',p.name) and not p.is_symlink() and (p/'SHA256SUMS').is_file())
for p in sets[:-7]:
    for name in ('mysql.sql.gz','postgres.dump','state.tar.gz','secrets.env','SHA256SUMS'):
        (p/name).unlink(missing_ok=True)
    if not any(p.iterdir()): p.rmdir()
PY
}
reindex() {
  dc stop backend
  dc run --rm --no-deps -T backend python -m app.scripts.build_meta_knowledge -c conf/meta_config.yaml
  dc up -d --wait --wait-timeout 150 --no-build
  health
}
schedule() {
  local line
  line="17 3 * * * cd $(printf %q "$PWD") && /bin/bash scripts/lite.sh backup >/dev/null # shopkeeper-lite-backup"
  command -v crontab >/dev/null
  local current
  current=$(crontab -l 2>/dev/null || true)
  if ! grep -Fxq "$line" <<< "$current"; then
    printf '%s\n%s\n' "$current" "$line" | crontab -
  fi
  echo "已添加每日 03:17 备份任务（服务器时间）"
}
if command -v flock >/dev/null; then
  exec 9>.lite.lock
  flock -n 9 || { echo "已有部署或备份任务正在运行"; exit 1; }
fi
case "${1:-help}" in
  init) init ;;
  deploy|update)
    test -s frontend/dist/index.html || { echo "请先上传前端构建产物 frontend/dist"; exit 1; }
    if [[ "$1" == update ]]; then backup; else init; fi
    dc config --quiet
    if [[ "${LITE_PREBUILT:-0}" != 1 ]]; then dc build backend; fi
    dc up -d --wait --wait-timeout 240 mysql postgres qdrant
    if [[ "$1" == deploy ]]; then
      export AUTH_ADMIN_PASSWORD AUTH_ANALYST_PASSWORD
      AUTH_ADMIN_PASSWORD=$(setting AUTH_ADMIN_PASSWORD)
      AUTH_ANALYST_PASSWORD=$(setting AUTH_ANALYST_PASSWORD)
      dc run --rm --no-deps -T -e AUTH_ADMIN_PASSWORD -e AUTH_ANALYST_PASSWORD backend python -m app.scripts.init_prod_auth
      unset AUTH_ADMIN_PASSWORD AUTH_ANALYST_PASSWORD
    else
      dc run --rm --no-deps -T backend python -m app.scripts.init_prod_auth --schema-only
    fi
    reindex ;;
  reindex) reindex ;;
  backup) backup ;;
  schedule) schedule ;;
  health) health ;;
  stop) dc stop ;;
  start) dc up -d --no-build --wait --wait-timeout 180; health ;;
  *) echo 'bash scripts/lite.sh init|deploy|update|reindex|backup|schedule|health|stop|start'; exit 1 ;;
esac
