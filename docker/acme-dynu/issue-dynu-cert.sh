#!/bin/sh
set -eu

: "${DOMAIN:?DOMAIN must be set}"
: "${LETSENCRYPT_EMAIL:?LETSENCRYPT_EMAIL must be set}"
: "${Dynu_ClientId:?Set DYNU_CLIENT_ID in .env for DNS-01}"
: "${Dynu_Secret:?Set DYNU_CLIENT_SECRET in .env for DNS-01}"

DOMAINS=$(echo "$DOMAIN" | tr ',' ' ')

DOMAIN_ARGS=""
PRIMARY_DOMAIN=""
SUBDOMAINS=""

for d in $DOMAINS; do
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ -z "$PRIMARY_DOMAIN" ]; then
        PRIMARY_DOMAIN="$d"
        DOMAIN_ARGS="-d $d"
    else
        SUBDOMAINS="$SUBDOMAINS $d"
        SUB_PREFIX="${d%%.*}"
        DOMAIN_ARGS="$DOMAIN_ARGS -d $d --challenge-alias _acme-challenge-${SUB_PREFIX}.${PRIMARY_DOMAIN}"
    fi
done

if [ -z "$PRIMARY_DOMAIN" ]; then
    echo "Error: No valid domains found in DOMAIN variable" >&2
    exit 1
fi

acme.sh --set-default-ca --server letsencrypt

set +e
# shellcheck disable=SC2086
acme.sh --issue --dns dns_dynu $DOMAIN_ARGS --accountemail "$LETSENCRYPT_EMAIL"
STATUS=$?
set -e

if [ "$STATUS" -ne 0 ] && [ "$STATUS" -ne 2 ]; then
    echo "Error: acme.sh --issue failed with exit code $STATUS" >&2
    exit "$STATUS"
fi

for sub in $SUBDOMAINS; do
    rm -f "/etc/nginx/certs/$sub.crt" "/etc/nginx/certs/$sub.key"
done

acme.sh --install-cert -d "$PRIMARY_DOMAIN" \
    --key-file "/etc/nginx/certs/$PRIMARY_DOMAIN.key" \
    --fullchain-file "/etc/nginx/certs/$PRIMARY_DOMAIN.crt" \
    --reloadcmd "docker restart nginx-proxy"

for sub in $SUBDOMAINS; do
    ln -sf "$PRIMARY_DOMAIN.crt" "/etc/nginx/certs/$sub.crt"
    ln -sf "$PRIMARY_DOMAIN.key" "/etc/nginx/certs/$sub.key"
done

docker restart nginx-proxy

exec /entry.sh daemon
