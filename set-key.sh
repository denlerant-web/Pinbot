#!/usr/bin/env bash
# Замена ключа Composio на сервере: bash /opt/pinbot/set-key.sh
set -euo pipefail
cd "$(dirname "$0")"
echo "Вставьте ключ Composio Connect (начинается с ck_) и нажмите Enter:"
read -r KEY
KEY="$(echo -n "$KEY" | tr -d '[:space:]')"
case "$KEY" in
  ck_*) ;;
  *) echo "Это не тот ключ: он начинается с '${KEY:0:3}', а нужен ck_. Скопируйте ключ кнопкой Copy на странице Sessions & API Key в Composio и запустите команду ещё раз."; exit 1 ;;
esac
grep -v '^COMPOSIO_API_KEY=' .env > .env.new || true
echo "COMPOSIO_API_KEY=$KEY" >> .env.new
mv .env.new .env && chmod 600 .env
docker compose up -d --force-recreate pinbot >/dev/null 2>&1
echo "Ключ сохранён: ${KEY:0:6}…${KEY: -4}. Агент перезапущен."
