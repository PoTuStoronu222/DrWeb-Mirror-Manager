"""Optional publication to a dedicated, administrator-mounted directory."""
import os
import shutil
from pathlib import Path

MARKER = '.drweb-managed-v1'
TOKEN = b'DrWeb-Mirror-Manager export v1\n'
NAMES = {MARKER, 'base', '.incoming', '.previous'}
RESERVE = 64 * 1024 * 1024

class ExportDestination:
    def __init__(self, root):
        self.root = Path(root) if root is not None else None

    def available(self):
        return self.root is not None and self.root.is_dir() and not self.root.is_symlink()

    def check(self, initialize=False):
        if not self.available():
            raise ValueError('Подключите отдельную папку к /export через TrueNAS Apps')
        root = self.root
        marker = root/MARKER
        entries = set(p.name for p in root.iterdir())
        if MARKER not in entries:
            if entries: raise ValueError('Внешняя папка должна быть пустой. Существующие файлы не изменены.')
            if not initialize: raise ValueError('Внешняя папка ещё не подготовлена')
            fd = os.open(marker, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd,'wb') as out:
                out.write(TOKEN); out.flush(); os.fsync(out.fileno())
        if marker.is_symlink() or not marker.is_file() or marker.stat().st_size != len(TOKEN) or marker.read_bytes() != TOKEN:
            raise ValueError('Неверный маркер внешней папки')
        if set(p.name for p in root.iterdir()) - NAMES:
            raise ValueError('Внешняя папка содержит посторонние файлы')
        for name in ('base','.incoming','.previous'):
            p = root/name
            if p.is_symlink() or (p.exists() and not p.is_dir()):
                raise ValueError('Небезопасный путь во внешней папке')
        return root

    def publish(self, source, size):
        root = self.check(initialize=True)
        base, stage, backup = (root/n for n in ('base','.incoming','.previous'))
        # Recover an interrupted rename before removing any stale staging copy.
        if backup.exists():
            if not base.exists(): backup.rename(base)
            else: shutil.rmtree(backup)
        if stage.exists(): shutil.rmtree(stage)
        if shutil.disk_usage(root).free < size + RESERVE:
            raise ValueError('Недостаточно места во внешней папке')
        try:
            shutil.copytree(source, stage, copy_function=shutil.copyfile, symlinks=True)
            for directory, dirs, files in os.walk(stage, followlinks=False):
                for name in dirs + files:
                    p = Path(directory)/name
                    if p.is_symlink() or (not p.is_file() and not p.is_dir()):
                        raise ValueError('Небезопасный файл в копии')
                    if p.is_file():
                        if p.suffix.lower() == '.key': raise ValueError('Ключ обнаружен в копии')
                        p.chmod(0o644)
                    else: p.chmod(0o755)
            stage.chmod(0o755)
            if base.exists(): base.rename(backup)
            try: stage.rename(base)
            except Exception:
                if backup.exists() and not base.exists(): backup.rename(base)
                raise
            if backup.exists(): shutil.rmtree(backup)
        finally:
            if stage.exists(): shutil.rmtree(stage, ignore_errors=True)
