#!/bin/sh
set -eu

: "${DOMAIN:?DOMAIN must be set}"

cert_dir=/etc/nginx/certs

# Разбиваем строку DOMAIN по запятым
DOMAINS=$(echo "$DOMAIN" | tr ',' ' ')

PRIMARY_DOMAIN=""
SAN_LIST=""

for d in $DOMAINS; do
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ -z "$PRIMARY_DOMAIN" ]; then
        PRIMARY_DOMAIN="$d"
        SAN_LIST="DNS:$d"
    else
        SAN_LIST="$SAN_LIST,DNS:$d"
    fi
done

if [ -z "$PRIMARY_DOMAIN" ]; then
    echo "Error: No valid domains found in DOMAIN variable" >&2
    exit 1
fi

cert_file="$cert_dir/$PRIMARY_DOMAIN.crt"
key_file="$cert_dir/$PRIMARY_DOMAIN.key"

# Проверяем, существует ли сертификат и подходит ли он под все указанные домены
need_gen=0
if [ ! -s "$cert_file" ] || [ ! -s "$key_file" ]; then
    need_gen=1
else
    for d in $DOMAINS; do
        d=$(echo "$d" | xargs)
        [ -z "$d" ] && continue
        if ! openssl x509 -in "$cert_file" -noout -checkhost "$d" >/dev/null 2>&1; then
            need_gen=1
            break
        fi
    done
fi

if [ "$need_gen" -eq 1 ]; then
    openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
        -keyout "$key_file" \
        -out "$cert_file" \
        -subj "/CN=$PRIMARY_DOMAIN" \
        -addext "subjectAltName=$SAN_LIST"
fi

# Создаем символические ссылки для остальных доменов из списка
for d in $DOMAINS; do
    d=$(echo "$d" | xargs)
    [ -z "$d" ] && continue

    if [ "$d" != "$PRIMARY_DOMAIN" ]; then
        if [ ! -e "$cert_dir/$d.crt" ]; then
            ln -sf "$PRIMARY_DOMAIN.crt" "$cert_dir/$d.crt"
        fi
        if [ ! -e "$cert_dir/$d.key" ]; then
            ln -sf "$PRIMARY_DOMAIN.key" "$cert_dir/$d.key"
        fi
    fi
done

# Обновляем default.crt и default.key
if [ ! -s "$cert_dir/default.crt" ] ||
    [ ! -s "$cert_dir/default.key" ] ||
    ! openssl x509 -in "$cert_dir/default.crt" -noout -checkhost "$PRIMARY_DOMAIN" >/dev/null 2>&1; then
    cp "$cert_file" "$cert_dir/default.crt"
    cp "$key_file" "$cert_dir/default.key"
fi
