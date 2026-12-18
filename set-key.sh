#!/usr/bin/env bash
# Ключи Composio на сервере: bash /opt/pinbot/set-key.sh
#   ak_... — ключ проекта (тариф Hobby), основной
#   ck_... — ключ Composio Connect, запасной
set -euo pipefail
cd "$(dirname "$0")"
echo "Вставьте ключ Composio и нажмите Enter:"
read -r KEY
KEY="$(echo -n "$KEY" | tr -d '[:space:]')"
case "$KEY" in
  ck_*) VAR=COMPOSIO_API_KEY; WHAT="ключ Composio Connect (запасной)" ;;
  ak_*) VAR=COMPOSIO_PROJECT_KEY; WHAT="ключ проекта Composio (основной)" ;;
  *) echo "Ключ начинается с '${KEY:0:3}'. Нужен ключ проекта (ak_...) или Connect (ck_...). Ничего не изменено."; exit 1 ;;
esac
grep -v "^$VAR=" .env > .env.new || true
echo "$VAR=$KEY" >> .env.new
mv .env.new .env && chmod 600 .env
docker compose up -d --force-recreate pinbot >/dev/null 2>&1
echo "Сохранён $WHAT: ${KEY:0:6}…${KEY: -4}. Агент перезапущен."
