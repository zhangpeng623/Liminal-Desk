"""Online speech synthesis with a fixed-phrase cache and transient private audio."""
import math
import hashlib
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
from array import array
from contextlib import ExitStack
from pathlib import Path

try:
    from voice_runtime import mixer
except ImportError:
    from .voice_runtime import mixer

VOICE_DIR = Path('/root/.config/liminal-desk/voice')
VOX_APP = Path('/maixapp/apps/map_voxcpm_cam2')
FEMALE_VOICES = (
    Path('/maixapp/apps/liminal_voice/map_omni_cam2/assets/ref_minicpm_signature_fix.wav'),
    Path('/maixapp/apps/liminal_voice/map_omni_cam2/assets/zh-female-calm.wav'),
    Path('/maixapp/apps/liminal_voice/map_omni_cam2/assets/zh-female-bright.wav'),
)
WAKE_REPLY = '在呢，有什么可以帮助你'
WAKE_SPEED = 1.25
PRECACHE = (WAKE_REPLY, '你好，我是艾米，你的办公助手。',
            '摄像头已打开，请坐直，正在校准坐姿', '检测到机位变化，请坐直，正在重新校准',
            '校准完成，已恢复坐姿监测', '休息一下，喝口水吧', '到活动时间了，起来走走吧', '注意坐姿，试着坐直、放松肩膀',
            '今天有雨，出门记得带伞', '天气偏冷，注意添衣',
            '时间到了', '该喝水了', '注意坐姿', '备忘录时间到了', '电脑已连接', '有新的提醒', '休息一下',
            '倒计时到了', '会议提醒，请查看备忘录')
_lock = threading.Lock()
_synth_lock = threading.Lock()


def reference_wav():
    for path in FEMALE_VOICES:
        if path.is_file():
            return path
    return None


def _synthesize(text, output, runtime=None, reference=None):
    runtime = Path(runtime or VOX_APP)
    if str(runtime) not in sys.path:
        sys.path.insert(0, str(runtime))
    from map_demos import config, speech
    credentials = config.credentials()
    path = reference or reference_wav()
    ref = path.read_bytes() if path and path.is_file() else None
    speech.synthesize_wav(credentials.api_key, text, Path(output), reference_wav=ref,
                          signer=credentials.signer)
    return Path(output).is_file() and Path(output).stat().st_size > 44


def cache_key(text):
    voice = reference_wav()
    name = voice.name if voice else 'default'
    return hashlib.sha256((text + '|' + name).encode('utf8')).hexdigest()[:32]


def trim_wav(path, threshold=300, pad=0.15):
    """Fix streaming WAV size fields and trim leading/trailing silence."""
    path = Path(path)
    if not path.is_file():
        return
    data = path.read_bytes()
    if data[:4] != b'RIFF' or data[8:12] != b'WAVE':
        return
    pos = 12
    fmt = pcm = None
    while pos + 8 <= len(data):
        chunk_id = data[pos:pos + 4]
        size = struct.unpack('<I', data[pos + 4:pos + 8])[0]
        start = pos + 8
        if chunk_id == b'data':
            actual = len(data) - start
            if size not in (0, 0xFFFFFFFF) and size < actual:
                actual = size
            pcm = data[start:start + actual]
            break
        if chunk_id == b'fmt ' and size <= len(data) - start:
            fmt = data[start:start + size]
        pos = start + size + (size & 1)
    if fmt is None or pcm is None or len(fmt) < 16:
        return
    audio_format, channels, rate, _, _, bits = struct.unpack('<HHIIHH', fmt[:16])
    if audio_format != 1 or channels != 1 or bits != 16 or not rate:
        return
    samples = array('h')
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    if sys.byteorder != 'little':
        samples.byteswap()
    frame = max(1, int(rate * 0.02))
    active = []
    for index, start in enumerate(range(0, len(samples) - frame + 1, frame)):
        window = samples[start:start + frame]
        if math.sqrt(sum(value * value for value in window) / frame) > threshold:
            active.append(index)
    if active:
        margin = max(1, int(pad * rate / frame))
        begin = max(0, (active[0] - margin) * frame)
        end = min(len(samples), (active[-1] + 1 + margin) * frame)
        samples = samples[begin:end]
    if sys.byteorder != 'little':
        samples.byteswap()
    pcm = samples.tobytes()
    out = bytearray()
    out += b'RIFF' + struct.pack('<I', 4 + 8 + len(fmt) + 8 + len(pcm)) + b'WAVE'
    out += b'fmt ' + struct.pack('<I', len(fmt)) + fmt
    out += b'data' + struct.pack('<I', len(pcm)) + pcm
    temporary = path.with_suffix('.trim.wav')
    temporary.write_bytes(bytes(out))
    os.replace(temporary, path)


def _streaming_wav(path):
    try:
        head = Path(path).read_bytes()[:44]
    except OSError:
        return False
    pos = head.find(b'data')
    return pos >= 0 and head[pos + 4:pos + 8] == b'\xff\xff\xff\xff'


def _cached(output):
    if not (output.is_file() and output.stat().st_size > 44):
        return None
    if _streaming_wav(output):
        try:
            trim_wav(output)
        except (OSError, ValueError, struct.error):
            pass
    return output


def synthesize(text, folder=None, runtime=None, reference=None):
    """Only fixed application phrases are eligible for persistent storage."""
    if text not in PRECACHE:
        return None
    folder = Path(folder or VOICE_DIR)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = cache_key(text) if reference is None else hashlib.sha256(
        (text + '|' + Path(reference).name).encode('utf8')).hexdigest()[:32]
    output = folder / (key + '.wav')
    cached = _cached(output)
    if cached is not None:
        return cached
    with _synth_lock:
        cached = _cached(output)
        if cached is not None:
            return cached
        return _render(text, output, runtime, reference)


def _render(text, output, runtime, reference=None):
    temporary = output.with_suffix('.tmp.wav')
    try:
        _synthesize(text, temporary, runtime, reference=reference)
        if temporary.stat().st_size <= 44:
            return None
        try:
            trim_wav(temporary)
        except (OSError, ValueError, struct.error):
            pass
        os.replace(temporary, output)
        return output
    except Exception:
        return None
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def clear_dynamic_cache(folder=None):
    """Explicitly remove older versions' dynamic audio, preserving fixed prompts."""
    folder = Path(folder or VOICE_DIR)
    if not folder.is_dir() or folder.is_symlink():
        return 0
    voices = ['default'] + [v.name for v in FEMALE_VOICES]
    fixed = {hashlib.sha256((text + '|' + name).encode('utf8')).hexdigest()[:32]
             for name in voices for text in PRECACHE}
    deleted = 0
    with _synth_lock:
        for path in folder.glob('*.wav'):
            match = re.fullmatch(r'([0-9a-f]{32})(?:\.tmp)?(?:\.trim)?\.wav', path.name)
            if (match and match[1] not in fixed and not path.is_symlink()
                    and path.is_file()):
                path.unlink()
                deleted += 1
    return deleted


def wake_audio(original):
    original = Path(original)
    target = original.with_suffix('.%g.wav' % WAKE_SPEED)
    try:
        if target.is_file() and target.stat().st_mtime >= original.stat().st_mtime and target.stat().st_size > 44:
            return target
        with tempfile.TemporaryDirectory(dir=original.parent) as folder:
            output = Path(folder) / 'wake.wav'
            subprocess.run(['ffmpeg', '-nostdin', '-loglevel', 'error', '-i', str(original),
                            '-af', 'atempo=%g' % WAKE_SPEED, str(output)],
                           check=True, timeout=2)
            if output.stat().st_size > 44:
                os.replace(output, target)
                return target
    except (OSError, subprocess.SubprocessError):
        pass
    return original


def play_wav(path, volume=14):
    saved = mixer.snapshot(('DAC MUTE',))
    if not saved:
        return False
    try:
        with tempfile.TemporaryDirectory() as folder:
            mixer.prepare_playback(Path(folder))
            mixer.playback_level(max(0, min(100, int(volume))))
            subprocess.run(['amixer', '-q', 'sset', 'DAC MUTE', 'off'], check=True, timeout=2)
            subprocess.run(['aplay', '-q', '-D', 'plughw:0,1', str(path)],
                           env=dict(os.environ, ALSA_CONFIG_PATH=folder + '/playback.conf'),
                           check=True, timeout=20)
            return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        mixer.restore(saved)


def _call_synth(stack, synth, text, folder, runtime):
    if synth is None:
        if text in PRECACHE:
            return synthesize(text, folder=folder, runtime=runtime)
        # Never consult the old persistent cache for dynamic text. Remove both
        # the WAV and any partial/trim files even if playback raises.
        temporary = stack.enter_context(tempfile.TemporaryDirectory())
        with _synth_lock:
            return _render(text, Path(temporary) / 'announcement.wav', runtime)
    try:
        return synth(text, folder=folder, runtime=runtime)
    except TypeError:
        return synth(text)


def speak(text, volume=14, silent=False, folder=None, runtime=None, synth=None, play=None, fallback=None):
    if silent or not isinstance(text, str) or not text.strip():
        return False
    play = play or play_wav
    with _lock, ExitStack() as stack:
        wav = _call_synth(stack, synth, text, folder, runtime)
        if wav and text == WAKE_REPLY:
            wav = wake_audio(wav)
        if not wav:
            if not isinstance(fallback, str) or not fallback.strip():
                return False
            wav = _call_synth(stack, synth, fallback, folder, runtime)
            if not wav:
                return False
        return bool(play(wav, volume))


def precache(folder=None, runtime=None):
    folder = Path(folder or VOICE_DIR)
    for text in PRECACHE:
        key = cache_key(text)
        path = folder / (key + '.wav')
        if not path.is_file():
            path = synthesize(text, folder=folder, runtime=runtime)
        if text == WAKE_REPLY and path:
            wake_audio(path)
