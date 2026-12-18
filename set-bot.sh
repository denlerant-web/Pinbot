#!/usr/bin/env bash
# Telegram-бот для управления: bash /opt/pinbot/set-bot.sh
# Токен от @BotFather хранится только в .env на сервере. Бот отвечает только тому, кто откроет его
# по ссылке со свежим кодом. Повторный запуск скрипта выдаёт новый код и сбрасывает владельца.
set -euo pipefail
cd "$(dirname "$0")"
echo "Вставьте токен бота от @BotFather (ввод не отображается) и нажмите Enter:"
read -rs TOKEN; echo
TOKEN="$(echo -n "$TOKEN" | tr -d '[:space:]')"
if ! [[ "$TOKEN" =~ ^[0-9]{6,12}:[A-Za-z0-9_-]{30,}$ ]]; then
  echo "Это не похоже на токен бота (вид: 123456789:AA...). Ничего не изменено."; exit 1
fi
ME=$(curl -fsS "https://api.telegram.org/bot$TOKEN/getMe" || true)
NAME=$(echo "$ME" | grep -o '"username":"[^"]*"' | cut -d'"' -f4)
if [ -z "$NAME" ]; then
  echo "Telegram не принял токен. Проверьте его в @BotFather. Ничего не изменено."; exit 1
fi
CODE=$(openssl rand -hex 8)
grep -v -e '^TELEGRAM_BOT_TOKEN=' -e '^TG_CLAIM_CODE=' .env > .env.new || true
echo "TELEGRAM_BOT_TOKEN=$TOKEN" >> .env.new
echo "TG_CLAIM_CODE=$CODE" >> .env.new
mv .env.new .env && chmod 600 .env
docker compose up -d --force-recreate pinbot >/dev/null 2>&1
echo
echo "Бот @$NAME подключён. Откройте ссылку в Telegram и нажмите «Старт»:"
echo "  https://t.me/$NAME?start=$CODE"
echo "После этого бот будет отвечать только вам."
