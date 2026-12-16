"""One dedicated mirror mount, real base directory, recoverable renames."""
import json, os, re, uuid
from pathlib import Path
from datetime import datetime, timezone

GEN = re.compile(r'\d{8}T\d{6}-[0-9a-f]{8}')
MARKER = '.drweb-storage-v2'
TOKEN = b'DrWeb Mirror Manager storage v2\n'

def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)

def real_dir(path):
    return path.is_dir() and not path.is_symlink()

class MirrorStorage:
    def __init__(self, root, state):
        self.root, self.state = Path(root), Path(state)
        self.root.mkdir(parents=True, exist_ok=True)
        if not real_dir(self.root): raise RuntimeError('invalid mirror root')
        self.base = self.root/'base'
        self.generations = self.root/'generations'
        self.pointer = self.root/'.previous.json'
        marker = self.root/MARKER
        legacy = self.root/'current'
        if not marker.exists() and not marker.is_symlink():
            names = {p.name for p in self.root.iterdir()}
            if names - {'generations','current'}:
                raise RuntimeError('mirror must be empty or a known legacy mirror; existing files untouched')
            if names:
                if not real_dir(self.generations):
                    raise RuntimeError('invalid legacy generations')
                for p in self.generations.iterdir():
                    if not GEN.fullmatch(p.name.lstrip('.')) or not real_dir(p):
                        raise RuntimeError('unknown legacy file; existing files untouched')
                if 'current' in names: self.legacy_target(legacy)
            self.generations.mkdir(exist_ok=True)
            fd = os.open(marker, os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'wb') as out:
                out.write(TOKEN); out.flush(); os.fsync(out.fileno())
            sync_dir(self.root)
        if marker.is_symlink() or not marker.is_file() or marker.read_bytes()!=TOKEN or not real_dir(self.generations):
            raise RuntimeError('invalid mirror ownership marker')
        if self.base.is_symlink() or (self.base.exists() and not self.base.is_dir()):
            raise RuntimeError('invalid base directory')
        # Legacy migration is same-filesystem rename, not a second copy.
        if legacy.is_symlink():
            raw = Path(os.readlink(legacy))
            if len(raw.parts)!=2 or raw.parts[0]!='generations' or not GEN.fullmatch(raw.parts[1]):
                raise RuntimeError('invalid legacy pointer')
            target = self.generations/raw.parts[1]
            if not self.base.exists():
                if not real_dir(target): raise RuntimeError('legacy generation missing')
                prev = self.state/'previous.json'
                if prev.is_file() and not prev.is_symlink():
                    name = json.loads(prev.read_text()).get('name')
                    if isinstance(name,str) and GEN.fullmatch(name) and name!=target.name and real_dir(self.generations/name):
                        self.set_previous(name)
                target.rename(self.base)
                sync_dir(self.generations); sync_dir(self.root)
            elif target.exists():
                raise RuntimeError('ambiguous legacy migration; no files removed')
            legacy.unlink()
            sync_dir(self.root)
        elif legacy.exists(): raise RuntimeError('unexpected legacy path')
        # Interrupted publication: restore the former base before serving.
        if not self.base.exists():
            previous = self.previous()
            if previous:
                previous.rename(self.base)
                sync_dir(self.generations); sync_dir(self.root)
                self.set_previous(None)

    def legacy_target(self, link):
        if not link.is_symlink(): raise RuntimeError('invalid legacy pointer')
        raw=Path(os.readlink(link))
        if len(raw.parts)!=2 or raw.parts[0]!='generations' or not GEN.fullmatch(raw.parts[1]):
            raise RuntimeError('invalid legacy pointer')
        target=self.generations/raw.parts[1]
        if not real_dir(target): raise RuntimeError('legacy target missing')
        return target

    def current(self):
        if self.base.is_symlink() or (self.base.exists() and not self.base.is_dir()):
            raise RuntimeError('invalid base directory')
        return self.base if self.base.is_dir() else None

    def previous(self):
        if self.pointer.is_symlink(): raise RuntimeError('invalid previous pointer')
        if not self.pointer.exists(): return None
        name=json.loads(self.pointer.read_text()).get('name')
        if name is None: return None
        if not isinstance(name,str) or not GEN.fullmatch(name): raise RuntimeError('invalid previous name')
        target=self.generations/name
        return target if real_dir(target) else None

    def set_previous(self, name):
        tmp=self.root/('.previous-'+uuid.uuid4().hex)
        try:
            fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'w') as out:
                json.dump({'name':name},out); out.flush(); os.fsync(out.fileno())
            os.replace(tmp,self.pointer); sync_dir(self.root)
        finally: tmp.unlink(missing_ok=True)

    def publish(self, stage):
        stage=Path(stage)
        if stage.parent!=self.generations or not real_dir(stage) or not GEN.fullmatch(stage.name.lstrip('.')):
            raise RuntimeError('invalid publication source')
        old=self.current()
        old_previous=self.previous()
        backup=None
        if old:
            name=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'-'+uuid.uuid4().hex[:8]
            backup=self.generations/name
            self.set_previous(name)
            old.rename(backup)
            sync_dir(self.root); sync_dir(self.generations)
        try:
            stage.rename(self.base)
        except Exception:
            if backup is not None and not self.base.exists():
                backup.rename(self.base)
                self.set_previous(old_previous.name if old_previous else None)
            raise
        sync_dir(self.generations); sync_dir(self.root)
        if not old: self.set_previous(None)
