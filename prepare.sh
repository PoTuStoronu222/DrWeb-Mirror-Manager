#!/bin/sh
set -eu
[ "$#" -eq 1 ] || { echo 'Usage: sudo sh prepare.sh /mnt/POOL/drweb-mirror'; exit 2; }
ROOT=$1
case "$ROOT" in /mnt/*/drweb-mirror) ;; *) echo 'Use a NEW dedicated /mnt/POOL/drweb-mirror directory'; exit 2;; esac
case "$ROOT" in *[!a-zA-Z0-9_./-]*|*/../*|*/./*) echo 'Unsupported path'; exit 2;; esac
[ ! -e "$ROOT" ] || { echo 'Directory already exists; refusing to change it'; exit 2; }
[ "$(id -u)" = 0 ] || { echo 'Run as root'; exit 2; }
umask 077
mkdir "$ROOT"
mkdir "$ROOT/vendor" "$ROOT/state" "$ROOT/mirror"
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$ROOT/state/admin-password"
chown -R 10001:10001 "$ROOT/vendor" "$ROOT/state" "$ROOT/mirror"
chmod 0750 "$ROOT"
chmod 0700 "$ROOT/vendor" "$ROOT/state" "$ROOT/mirror"
sed "s|/mnt/POOL/drweb-mirror|$ROOT|g" truenas.yaml > truenas.generated.yaml
echo 'Created isolated directories and truenas.generated.yaml. Copy vendor files as root; install via TrueNAS Apps.'
