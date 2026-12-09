#!/bin/sh
set -eu

: "${DOMAIN:?DOMAIN must be set}"
: "${LETSENCRYPT_EMAIL:?LETSENCRYPT_EMAIL must be set}"
: "${Dynu_ClientId:?Set DYNU_CLIENT_ID in .env for DNS-01}"
: "${Dynu_Secret:?Set DYNU_CLIENT_SECRET in .env for DNS-01}"

DOMAINS=$(echo "$DOMAIN" | tr ',' ' ')

PRIMARY_DOMAIN=""
SUBDOMAINS=""

for d in $DOMAINS; do
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ -z "$PRIMARY_DOMAIN" ]; then
        PRIMARY_DOMAIN="$d"
    else
        SUBDOMAINS="$SUBDOMAINS $d"
    fi
done

if [ -z "$PRIMARY_DOMAIN" ]; then
    echo "Error: No valid domains found in DOMAIN variable" >&2
    exit 1
fi

acme.sh --set-default-ca --server letsencrypt

# 1. Основной домен (xenia.webredirect.org) выпускаем через DNS-01 (Dynu API)
set +e
acme.sh --issue --dns dns_dynu -d "$PRIMARY_DOMAIN" --accountemail "$LETSENCRYPT_EMAIL"
STATUS=$?
set -e

if [ "$STATUS" -ne 0 ] && [ "$STATUS" -ne 2 ]; then
    echo "Error: acme.sh --issue (DNS-01) failed for $PRIMARY_DOMAIN with exit code $STATUS" >&2
    exit "$STATUS"
fi

acme.sh --install-cert -d "$PRIMARY_DOMAIN" \
    --key-file "/etc/nginx/certs/$PRIMARY_DOMAIN.key" \
    --fullchain-file "/etc/nginx/certs/$PRIMARY_DOMAIN.crt" \
    --reloadcmd "docker restart nginx-proxy"

# 2. Поддомены (us1, us2, nvkz) выпускаем через HTTP-01 (webroot на 80 порту)
for sub in $SUBDOMAINS; do
    [ -L "/etc/nginx/certs/$sub.crt" ] && rm -f "/etc/nginx/certs/$sub.crt"
    [ -L "/etc/nginx/certs/$sub.key" ] && rm -f "/etc/nginx/certs/$sub.key"

    set +e
    acme.sh --issue --webroot /usr/share/nginx/html -d "$sub" --accountemail "$LETSENCRYPT_EMAIL"
    SUB_STATUS=$?
    set -e

    if [ "$SUB_STATUS" -ne 0 ] && [ "$SUB_STATUS" -ne 2 ]; then
        echo "Error: acme.sh --issue (HTTP-01) failed for $sub with exit code $SUB_STATUS" >&2
        exit "$SUB_STATUS"
    fi

    acme.sh --install-cert -d "$sub" \
        --key-file "/etc/nginx/certs/$sub.key" \
        --fullchain-file "/etc/nginx/certs/$sub.crt" \
        --reloadcmd "docker restart nginx-proxy"
done

exec /entry.sh daemon
