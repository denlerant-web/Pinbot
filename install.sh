#!/usr/bin/env bash
# Установка pinbot на чистый Ubuntu-сервер. Запуск от root:
#   bash install.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null; then
  apt-get update -y && apt-get install -y ca-certificates curl
  curl -fsSL https://get.docker.com | sh
fi

IP=$(curl -fsS https://api.ipify.org || hostname -I | awk '{print $1}')
DOMAIN="${DOMAIN:-${IP//./-}.sslip.io}"   # бесплатный адрес с HTTPS без покупки домена

if [ ! -f .env ]; then
  echo "Вставьте ключ API Composio (ввод не отображается) и нажмите Enter:"
  read -rs COMPOSIO_KEY; echo
  echo "Ключ Claude API для уникальных текстов (Enter, чтобы пропустить):"
  read -rs ANTHROPIC_KEY; echo
  cat > .env <<ENV
PUBLIC_BASE_URL=https://$DOMAIN
ADMIN_SECRET=$(openssl rand -hex 24)
COMPOSIO_API_KEY=$COMPOSIO_KEY
ANTHROPIC_API_KEY=$ANTHROPIC_KEY
DRY_RUN=true
ENV
  chmod 600 .env
fi
[ -f config.yaml ] || cp config.example.yaml config.yaml
mkdir -p data
printf '%s {\n  reverse_proxy pinbot:8080\n}\n' "$DOMAIN" > Caddyfile

docker compose up -d --build

# Auto-update from GitHub every 5 minutes, so code changes arrive without manual steps.
chmod +x autoupdate.sh
echo "*/5 * * * * root $(pwd)/autoupdate.sh" > /etc/cron.d/pinbot-autoupdate
chmod 644 /etc/cron.d/pinbot-autoupdate

SECRET=$(grep ^ADMIN_SECRET .env | cut -d= -f2)
echo
echo "Готово. Адрес коннектора для Claude: https://$DOMAIN/$SECRET/mcp"
echo "Сейчас включён тестовый режим (DRY_RUN=true): пины только готовятся, не публикуются."
echo "Включить публикацию: sed -i 's/DRY_RUN=true/DRY_RUN=false/' .env && docker compose up -d"
