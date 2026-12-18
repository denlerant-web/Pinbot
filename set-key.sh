#!/usr/bin/env bash
# Замена ключа Composio на сервере: bash /opt/pinbot/set-key.sh
set -euo pipefail
cd "$(dirname "$0")"
echo "Вставьте ключ API проекта Composio (ввод не отображается) и нажмите Enter:"
read -rs KEY; echo
[ -n "$KEY" ] || { echo "Пустой ключ, ничего не изменено"; exit 1; }
if grep -q '^COMPOSIO_API_KEY=' .env; then
  sed -i "s|^COMPOSIO_API_KEY=.*|COMPOSIO_API_KEY=$KEY|" .env
else
  echo "COMPOSIO_API_KEY=$KEY" >> .env
fi
docker compose up -d --force-recreate pinbot >/dev/null 2>&1
echo "Ключ сохранён, агент перезапущен."
