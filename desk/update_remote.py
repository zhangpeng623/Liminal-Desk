"""Atomically update an installed Liminal Desk app on the CAM.

Run on the CAM from a staged directory under /maixapp/apps/:
    python3 -B update_remote.py STAGE /maixapp/apps/liminal_desk [--include-maixvision]
"""
import argparse
import hashlib
import os
import shutil
import tempfile
import time
from pathlib import Path

APPS = Path('/maixapp/apps')
NAME = 'liminal_desk'
VISION = Path('/tmp/maixpy_run')
PROC = Path('/proc')


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def running(targets):
    for entry in PROC.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            args = (entry / 'cmdline').read_bytes().decode('utf8', 'replace').split('\0')
        except (FileNotFoundError, ProcessLookupError):
            continue
        if any(str(folder / 'main.py') in arg for arg in args for folder in targets):
            return entry.name
        if 'main.py' in args or './main.py' in args:
            try:
                if (entry / 'cwd').resolve(strict=True) in targets:
                    return entry.name
            except (FileNotFoundError, ProcessLookupError):
                continue
    return None


def parse_yaml(path):
    values = {}
    for line in Path(path).read_text('utf8').splitlines():
        if ':' in line and not line.startswith((' ', '-', '#')):
            key, value = line.split(':', 1)
            values[key.strip()] = value.strip()
    return values


def update_app_info(stage, backup):
    info = APPS / 'app.info'
    before = info.read_bytes()
    meta = parse_yaml(stage / 'app.yaml')
    entry = ('\n[%s]\nname=%s\nicon=/maixapp/share/icon/icon.json\nversion=%s\n'
             'exec=main.py\nauthor=%s\ndesc=%s\n') % (
        NAME, meta.get('name', 'Liminal Desk'), meta.get('version', '0.0.0'),
        meta.get('author', 'Liminal'), meta.get('desc', ''))
    text = before.decode('utf8')
    marker = '[' + NAME + ']'
    if marker in text:
        new_lines = []
        skipping = False
        for line in text.splitlines():
            if line.strip() == marker:
                skipping = True
                new_lines.append(entry.strip())
                continue
            if skipping and line.startswith('[') and line.strip() != marker:
                skipping = False
            if not skipping:
                new_lines.append(line)
        text = '\n'.join(new_lines).rstrip('\n') + '\n'
    else:
        text = text.rstrip('\n') + entry
    tmp = stage / '.app.info.tmp'
    tmp.write_bytes(text.encode('utf8'))
    saved = backup / 'app.info.before'
    stream = saved.open('xb')
    try:
        with stream:
            stream.write(before)
        os.replace(tmp, info)
    except BaseException:
        saved.unlink()
        raise


def verify_project(folder):
    meta, script = folder / 'app.yaml', folder / 'main.py'
    if (folder.is_symlink() or meta.is_symlink() or script.is_symlink()
            or not meta.is_file() or not script.is_file() or parse_yaml(meta).get('id') != NAME):
        raise SystemExit('Not a verified Liminal Desk project: %s. No update applied.' % folder)


def check_stopped(targets):
    pid = running(targets)
    if pid:
        raise SystemExit('Desk is running (pid %s). Exit Desk on CAM and stop MaixVision first.' % pid)


def check_runtime(stage):
    # Check the board interpreter and text storage before replacing a working app.
    try:
        import sqlite3
        sqlite3.connect(':memory:').close()
        for script in stage.rglob('*.py'):
            compile(script.read_bytes(), str(script.relative_to(stage)), 'exec')
    except (ImportError, SyntaxError, OSError) as exc:
        raise SystemExit('CAM Python preflight failed. No update applied: %s' % exc)


def prepare(stage, files, folder, candidate):
    # Keep local extras in each tree. Never follow a link from the old app when writing.
    shutil.copytree(folder, candidate, symlinks=True, ignore=shutil.ignore_patterns('__pycache__'))
    for source in files:
        relative = source.relative_to(stage)
        target = candidate / relative
        if target.resolve() != candidate.resolve() / relative or target.is_symlink():
            raise OSError('unsafe update path: %s' % relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if relative == Path('main.py'):
            target.chmod(0o755)
        if sha256(source) != sha256(target):
            raise OSError('hash mismatch: %s' % relative)


def update(stage, dest, include_maixvision=False):
    stage, dest = stage.resolve(), dest.resolve()
    if stage.parent != APPS or not stage.name.startswith('.desk-update-'):
        raise SystemExit('bad stage directory')
    if dest != APPS / NAME:
        raise SystemExit('bad destination')
    if not dest.is_dir():
        raise SystemExit('target app is not installed')
    verify_project(stage)
    verify_project(dest)
    targets = [dest]
    if include_maixvision and (VISION.exists() or VISION.is_symlink()):
        verify_project(VISION)
        targets.append(VISION)
    check_stopped(targets)
    check_runtime(stage)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backups = {p: p.with_name(p.name + '.bak-' + stamp) for p in targets}
    if any(p.exists() or p.is_symlink() for p in backups.values()):
        raise SystemExit('Backup already exists. Retry in a moment.')
    files = [p for p in stage.rglob('*') if p.is_file() and p.name not in ('update_remote.py', '.app.info.tmp')
             and '__pycache__' not in p.parts]
    candidates = {}
    moved = []
    installed = []
    try:
        for folder in targets:
            work = Path(tempfile.mkdtemp(prefix='.desk-prepare-', dir=folder.parent))
            candidates[folder] = work / 'app'
            prepare(stage, files, folder, candidates[folder])
        check_stopped(targets)
        if VISION in targets:
            verify_project(VISION)
        # Rename on each directory's own filesystem. Keep both originals until all
        # replacement trees are ready. Updating app.info atomically is the last step.
        for folder in targets:
            folder.rename(backups[folder])
            moved.append(folder)
        for folder in targets:
            candidates[folder].rename(folder)
            installed.append(folder)
        update_app_info(stage, backups[dest])
    except BaseException as exc:
        failures = []
        for folder in reversed(moved):
            try:
                if folder in installed:
                    folder.rename(candidates[folder])
                backups[folder].rename(folder)
            except OSError:
                failures.append(str(backups[folder]))
        if failures:
            raise SystemExit('Restore manually from %s: %s' % (failures, exc))
        raise SystemExit('Update cancelled, original apps retained: %s' % exc)
    finally:
        for candidate in candidates.values():
            shutil.rmtree(candidate.parent, ignore_errors=True)
    for folder in targets:
        print('updated', folder, 'backup', backups[folder])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('stage', type=Path)
    parser.add_argument('dest', type=Path)
    parser.add_argument('--include-maixvision', action='store_true')
    args = parser.parse_args()
    update(args.stage, args.dest, args.include_maixvision)


if __name__ == '__main__':
    main()
