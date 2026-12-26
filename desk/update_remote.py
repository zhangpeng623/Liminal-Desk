"""Atomically update an installed Liminal Desk app on the CAM.

Run on the CAM from a staged directory under /maixapp/apps/:
    python3 -B update_remote.py /maixapp/apps/.desk-update-XXXXXXXX /maixapp/apps/liminal_desk
"""
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

APPS = Path('/maixapp/apps')
NAME = 'liminal_desk'


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def running():
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf8', 'replace')
        except OSError:
            continue
        if str(APPS / NAME / 'main.py') in cmd:
            return entry.name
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
    (backup / 'app.info.before').write_bytes(before)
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
    tmp = info.with_name('app.info.tmp')
    tmp.write_bytes(text.encode('utf8'))
    os.replace(tmp, info)


def main():
    if len(sys.argv) != 3:
        raise SystemExit('usage: update_remote.py STAGE DEST')
    stage, dest = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if stage.parent != APPS or not stage.name.startswith('.desk-update-'):
        raise SystemExit('bad stage directory')
    if dest != APPS / NAME:
        raise SystemExit('bad destination')
    if not dest.is_dir():
        raise SystemExit('target app is not installed')
    pid = running()
    if pid:
        raise SystemExit('Desk is running (pid %s); exit it on CAM first' % pid)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backup = APPS / (NAME + '.bak-' + stamp)
    shutil.copytree(dest, backup, ignore=shutil.ignore_patterns('__pycache__'))
    try:
        files = [p for p in stage.rglob('*') if p.is_file() and p.name != 'update_remote.py']
        for source in files:
            relative = source.relative_to(stage)
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.tmp')
            shutil.copy2(source, temporary)
            if relative == Path('main.py'):
                temporary.chmod(0o755)
            os.replace(temporary, target)
            if sha256(source) != sha256(target):
                raise OSError('hash mismatch: %s' % relative)
        update_app_info(stage, backup)
        print('updated', len(files), 'files; backup', backup)
    except Exception as exc:
        shutil.rmtree(dest, ignore_errors=True)
        shutil.copytree(backup, dest)
        info = backup / 'app.info.before'
        if info.exists():
            shutil.copy2(info, APPS / 'app.info')
        raise SystemExit('update failed, restored backup: %s' % exc)


if __name__ == '__main__':
    main()
