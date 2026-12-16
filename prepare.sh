#!/bin/sh
# Optional helper: prepare new private directories, not ZFS datasets or ACLs.
set -eu
[ "$(id -u)" = 0 ] || { echo 'Run as root' >&2; exit 2; }
exec python3 - "$@" <<'PY'
import json, os, sys
from pathlib import Path

def fail(message):
    raise SystemExit(message)

if len(sys.argv) not in (2,3):
    fail('Usage: sudo sh prepare.sh "/mnt/POOL/your-app-folder" ["/mnt/POOL/your-mirror-folder"]')
template=Path('truenas.yaml')
output=Path('truenas.generated.yaml')
if not template.is_file() or output.exists() or output.is_symlink():
    fail('Run beside truenas.yaml in a directory without truenas.generated.yaml')

def path_arg(value):
    p=Path(value)
    if not p.is_absolute() or len(p.parts)<4 or p.parts[1]!='mnt' or str(p)!=value.rstrip('/') or p.resolve()!=p:
        fail('Use a dedicated absolute path below /mnt/POOL, without symlinks or traversal')
    return p

def empty_or_missing(p):
    if p.exists():
        if not p.is_dir() or any(x.name!='.zfs' for x in p.iterdir()):
            fail('Directory must be empty: '+str(p))
    elif not p.parent.is_dir():
        fail('Parent directory must exist: '+str(p.parent))

root=path_arg(sys.argv[1])
state=root/'state'
mirror=path_arg(sys.argv[2]) if len(sys.argv)==3 else root/'mirror'
if mirror==root or root.is_relative_to(mirror) or (mirror.is_relative_to(root) and mirror!=root/'mirror'):
    fail('State and mirror must be separate, non-overlapping directories')
empty_or_missing(root)
if mirror!=root/'mirror':
    empty_or_missing(mirror)
    if mirror.exists() and (mirror.stat().st_uid!=10001 or not mirror.stat().st_mode & 0o200):
        fail('Existing mirror must be writable by UID 10001; set permissions in TrueNAS or choose a new folder')
if state.exists() or state.is_symlink() or mirror.is_symlink():
    fail('Refusing to overwrite existing app state or symlink')
text=template.read_text()
for old,new in (('/mnt/POOL/drweb-mirror/state',state),('/mnt/POOL/drweb-mirror/mirror',mirror)):
    # Template values are quoted strings; encode paths safely for YAML.
    literal=json.dumps(old)
    if literal not in text: fail('Unexpected YAML template')
    text=text.replace(literal,json.dumps(str(new),ensure_ascii=False))
os.umask(0o077)
if not root.exists(): root.mkdir(mode=0o700); os.chown(root,10001,10001)
for p in (state,mirror):
    if not p.exists():
        p.mkdir(mode=0o700)
        os.chown(p,10001,10001)
with output.open('x') as out: out.write(text)
print('Prepared new private directories and truenas.generated.yaml. No existing permissions or ZFS properties changed.')
print('A random admin password is created in state/admin-password on first startup.')
PY
