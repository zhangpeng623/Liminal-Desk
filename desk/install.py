from pathlib import Path
import os

stage = Path.cwd()
apps = Path('/maixapp/apps')
assert stage.parent == apps and stage.name.startswith('.desk-')
dest = apps/'liminal_desk'
info = apps/'app.info'
before = info.read_bytes()
assert not dest.exists() and b'[liminal_desk]' not in before


def meta(key, default):
    for line in (stage/'app.yaml').read_text('utf8').splitlines():
        if line.startswith(key + ':'):
            return line.split(':', 1)[1].strip()
    return default


entry = ("""
[liminal_desk]
name=%s
icon=/maixapp/share/icon/icon.json
version=%s
exec=main.py
author=%s
desc=%s
""" % (meta('name', 'Liminal Desk'), meta('version', '0.0.0'),
       meta('author', 'Liminal'), meta('desc', ''))).encode()
(stage/'main.py').chmod(0o755)
(stage/'app.info.bak').write_bytes(before)
update = stage/'app.info.new'
update.write_bytes(before.rstrip(b'\n') + entry)
stage.chmod(0o755)
assert info.read_bytes() == before
stage.rename(dest)
try:
    os.replace(dest/update.name, info)
except Exception:
    dest.rename(stage)
    raise
print('Installed Liminal Desk')
