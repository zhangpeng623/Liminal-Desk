"""Local preferences for optional activity statistics."""
import json
import os
import tempfile
from pathlib import Path

try:
    from .memo import _locked
except ImportError:
    from memo import _locked


DEFAULTS = dict(stats_enabled=False, cloud_asr=False)


def read(directory):
    """Use protective defaults until a valid preference is explicitly saved."""
    try:
        value = json.loads((Path(directory) / 'privacy.json').read_text('utf8'))
    except (OSError, ValueError):
        return DEFAULTS.copy()
    if not isinstance(value, dict):
        return DEFAULTS.copy()
    return {k: value[k] if type(value.get(k)) is bool else default
            for k, default in DEFAULTS.items()}


def update(directory, **changes):
    if (not changes or not changes.keys() <= DEFAULTS.keys()
            or any(type(v) is not bool for v in changes.values())):
        raise ValueError('隐私设置仅支持开关值')
    path = Path(directory) / 'privacy.json'
    with _locked(path):
        settings = read(directory)
        settings.update(changes)
        # mkstemp creates a private file on the same filesystem for atomic replace.
        fd, name = tempfile.mkstemp(prefix='.privacy-', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'w', encoding='utf8') as handle:
                json.dump(settings, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
        return settings
