#!/bin/sh
set -eu
fail() { printf '%s\n' "$*" >&2; exit 2; }
[ "$#" -eq 1 ] || fail 'Usage: sudo sh prepare.sh /mnt/POOL/drweb-mirror'
ROOT=$1
case "$ROOT" in /mnt/*/drweb-mirror) ;; *) fail 'Use a dedicated /mnt/POOL/drweb-mirror dataset';; esac
case "$ROOT" in *[!a-zA-Z0-9_./-]*|*/../*|*/./*|*//*) fail 'Unsupported path';; esac
[ "$(id -u)" = 0 ] || fail 'Run as root'
[ -f truenas.yaml ] || fail 'Run from the directory containing truenas.yaml'
[ ! -e truenas.generated.yaml ] && [ ! -L truenas.generated.yaml ] || fail 'Output already exists; refusing overwrite'
[ -d "$ROOT" ] && [ "$(realpath -e "$ROOT")" = "$ROOT" ] || fail 'Create the dedicated dataset in TrueNAS first; symlinks are not allowed'
command -v zfs >/dev/null || fail 'ZFS required'
DATASET=$(zfs list -H -t filesystem -o name,mountpoint | awk -F '\t' -v p="$ROOT" '$2 == p {print $1}')
[ -n "$DATASET" ] || fail 'The path must be a dedicated ZFS dataset, not an ordinary directory'
[ "$(zfs get -H -o value mounted "$DATASET")" = yes ] || fail 'Dataset is not mounted'
QUOTA=$(zfs get -Hp -o value quota "$DATASET")
case "$QUOTA" in ''|*[!0-9]*) fail 'Set a finite dataset quota including descendants in TrueNAS';; esac
[ "$QUOTA" -gt 0 ] || fail 'Set a finite dataset quota including descendants in TrueNAS'
[ -z "$(find "$ROOT" -mindepth 1 -maxdepth 1 ! -name .zfs -print -quit)" ] || fail 'Dataset must be empty; existing data will not be modified'
[ "$(zfs list -H -r -t filesystem -o name "$DATASET" | wc -l)" -eq 1 ] || fail 'No child datasets are allowed'
umask 077
install -d -m 0700 -o 10001 -g 10001 "$ROOT/vendor" "$ROOT/state" "$ROOT/mirror"
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$ROOT/state/admin-password"
chown 10001:10001 "$ROOT/state/admin-password"
chmod 0600 "$ROOT/state/admin-password"
(set -C; sed "s|/mnt/POOL/drweb-mirror|$ROOT|g" truenas.yaml > truenas.generated.yaml)
printf '%s\n' 'Prepared dedicated quota-limited dataset. Install via TrueNAS Apps. No existing dataset properties were changed.'
