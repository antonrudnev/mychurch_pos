#!/bin/sh
set -eu

: "${DOMAIN:?DOMAIN must be set}"
: "${LETSENCRYPT_EMAIL:?LETSENCRYPT_EMAIL must be set}"
: "${Dynu_ClientId:?Set DYNU_CLIENT_ID in .env for DNS-01}"
: "${Dynu_Secret:?Set DYNU_CLIENT_SECRET in .env for DNS-01}"

# Разбиваем строку DOMAIN (через запятую) на отдельные домены
DOMAINS=$(echo "$DOMAIN" | tr ',' ' ')

PRIMARY_DOMAIN=""
DOMAIN_ARGS=""

for d in $DOMAINS; do
    # Удаляем случайные пробелы
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ -z "$PRIMARY_DOMAIN" ]; then
        PRIMARY_DOMAIN="$d"
    fi
    DOMAIN_ARGS="$DOMAIN_ARGS -d $d"
done

if [ -z "$PRIMARY_DOMAIN" ]; then
    echo "Error: No valid domains found in DOMAIN variable" >&2
    exit 1
fi

acme.sh --set-default-ca --server letsencrypt

# Выпускаем мультидоменный сертификат для всех указанных доменов
# (Флаг || true или проверка кода возврата 2 нужны на случай, если сертификат уже выпущен и не требует продления при рестарте контейнера)
set +e
acme.sh --issue --dns dns_dynu $DOMAIN_ARGS --accountemail "$LETSENCRYPT_EMAIL"
ISSUE_STATUS=$?
set -e

# Код 0 — успешно выпущен, код 2 — сертификат еще свежий и продление не требуется
if [ "$ISSUE_STATUS" -ne 0 ] && [ "$ISSUE_STATUS" -ne 2 ]; then
    echo "Error: acme.sh --issue failed with exit code $ISSUE_STATUS" >&2
    exit "$ISSUE_STATUS"
fi

# Устанавливаем сертификат для основного (первого) домена
acme.sh --install-cert -d "$PRIMARY_DOMAIN" \
    --key-file "/etc/nginx/certs/$PRIMARY_DOMAIN.key" \
    --fullchain-file "/etc/nginx/certs/$PRIMARY_DOMAIN.crt" \
    --reloadcmd "docker restart nginx-proxy"

# Создаем символические ссылки для всех остальных доменов в списке, чтобы nginx-proxy их подхватил
for d in $DOMAINS; do
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ "$d" != "$PRIMARY_DOMAIN" ]; then
        ln -sf "$PRIMARY_DOMAIN.key" "/etc/nginx/certs/$d.key"
        ln -sf "$PRIMARY_DOMAIN.crt" "/etc/nginx/certs/$d.crt"
    fi
done

# Перезапускаем nginx-proxy на случай, если ссылки для поддоменов были созданы впервые
docker restart nginx-proxy

exec /entry.sh daemon
