"""Offline wake-word worker using the on-board Maix-Speech keyword spotter.

The microphone is read with maix.audio.Recorder (which works on this firmware)
and fed to nn.Speech in short sliding WAV windows. A second LVCSR pass catches
noisy or softly spoken wake phrases that the keyword spotter misses. Runs in its
own process so the microphone is released immediately when a chat starts.
"""
import os
import shutil
import signal
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

MODEL = '/root/models/am_3332_192_int8.mud'
LM = '/root/models/lmS/'
DEFAULT_KEYWORD = 'ni3 hao3 ai4 mi3'
KEYWORD = (os.environ.get('LIMINAL_WAKE_KEYWORD') or '').strip() or DEFAULT_KEYWORD
GATE = float(os.environ.get('LIMINAL_WAKE_GATE', '0.035'))
HIGH_GATE = float(os.environ.get('LIMINAL_WAKE_HIGH_GATE', '0.08'))
MIN_RMS = float(os.environ.get('LIMINAL_WAKE_RMS', '0.0012'))
NOISE_RATIO = float(os.environ.get('LIMINAL_WAKE_NOISE', '1.10'))
RECORD_VOLUME = int(os.environ.get('LIMINAL_WAKE_RECORD_VOLUME', '82'))
RATE = 16000
WINDOW = int(2.048 * RATE)
STEP = int(0.256 * RATE)
TARGET_RMS = 0.065
FRAME = RATE * 32 // 1000


def has_activity(samples):
    """Check short frames so quiet syllables survive long surrounding pauses."""
    length = len(samples) // FRAME * FRAME
    if length < 4 * FRAME:
        return False
    frames = samples[-length:].astype(np.float32).reshape(-1, FRAME)
    levels = np.sort(frames.std(axis=1) / 32768.0)
    floor = levels[len(levels) // 5]
    return levels[-4] >= max(MIN_RMS, floor * NOISE_RATIO)


def focus_speech(samples):
    """Centre the active syllable span and discard surrounding near-silence."""
    data = np.asarray(samples, dtype=np.float32)
    if len(data) < 4 * FRAME:
        result = np.zeros(WINDOW, dtype=np.float32)
        result[:min(WINDOW, len(data))] = data[:WINDOW]
        return result
    hop = FRAME // 2
    usable = len(data) // hop * hop
    frames = data[:usable].reshape(-1, hop)
    levels = frames.std(axis=1)
    floor = float(np.percentile(levels, 20))
    threshold = max(MIN_RMS * 0.65, floor * 1.12)
    active = np.where(levels >= threshold)[0]
    if len(active) == 0:
        result = np.zeros(WINDOW, dtype=np.float32)
        result[:min(WINDOW, len(data))] = data[:WINDOW]
        return result
    first = max(0, int(active[0]) * hop - int(0.24 * RATE))
    last = min(len(data), (int(active[-1]) + 1) * hop + FRAME + int(0.24 * RATE))
    if last - first > WINDOW:
        centre = (first + last) // 2
        first = max(0, centre - WINDOW // 2)
        last = min(len(data), first + WINDOW)
        first = max(0, last - WINDOW)
    segment = data[first:last]
    result = np.zeros(WINDOW, dtype=np.float32)
    start = max(0, (WINDOW - len(segment)) // 2)
    result[start:start + len(segment)] = segment[:WINDOW - start]
    return result


def should_wake(score, asr_hit, weak_streak, gate=None, high=None):
    """High KWS accepts at once; weaker hits need ASR or two windows."""
    gate = GATE if gate is None else gate
    high = HIGH_GATE if high is None else high
    if asr_hit or score >= high:
        return True
    return score >= gate and weak_streak >= 2


def next_weak_streak(streak, score, active=True, gate=None):
    gate = GATE if gate is None else gate
    if not active or score < gate:
        return 0
    return streak + 1


def write_wav(path, samples):
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())


def preprocess(samples):
    """Estimate stationary noise per frequency and reconstruct overlapping frames."""
    data = samples.astype(np.float32) / 32768.0
    if len(data):
        data -= data.mean()
    if len(data) >= 4 * FRAME:
        hop = FRAME // 2
        taper = np.hanning(FRAME)
        padded = np.pad(data, (hop, hop + (-len(data)) % hop))
        starts = range(0, len(padded) - FRAME + 1, hop)
        frames = np.stack([padded[start:start + FRAME] * taper for start in starts])
        spectrum = np.fft.rfft(frames)
        magnitude = np.abs(spectrum)
        background = np.percentile(magnitude, 20, axis=0)
        # Keep at least a third of every bin. Close-talk speech can fill almost
        # the entire window, so treating its 20th percentile as noise used to
        # erase the wake phrase just when the speaker was nearest the CAM.
        spectrum *= np.maximum(0.32, 1 - 1.6 * background / (magnitude + 1e-8))
        padded.fill(0)
        for start, frame in zip(starts, np.fft.irfft(spectrum)):
            padded[start:start + FRAME] += frame
        data = padded[hop:hop + len(data)]
    rms = float(np.sqrt(np.mean(data * data))) if len(data) else 0.0
    return data, rms


def normalize_for_model(samples):
    """Normalize loudness while reserving headroom so close speech never clips."""
    data = np.asarray(samples, dtype=np.float32)
    if not len(data):
        return data
    rms = float(np.sqrt(np.mean(data * data)))
    peak = float(np.max(np.abs(data)))
    if rms <= 1e-5:
        return data
    gain = TARGET_RMS / rms
    if peak > 0:
        gain = min(gain, 0.94 / peak)
    return data * gain


def main():
    try:
        from maix import audio, nn, time as maix_time
    except Exception as exc:
        print('ERROR maix ' + type(exc).__name__, flush=True)
        return 1
    parent = str(Path(__file__).resolve().parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)
    from wake import matches_wake_pieces

    mixer = saved = None
    recorder = None
    folder = None
    try:
        try:
            from voice_runtime import mixer as voice_mixer
            mixer = voice_mixer
            saved = mixer.snapshot(('ADC MUTE',))
            mixer.open_microphone()
        except Exception:
            mixer = saved = None
        folder = Path(tempfile.mkdtemp(prefix='liminal-wake-', dir='/tmp'))
        silent = np.zeros(WINDOW, dtype=np.int16)
        first = folder / 'w0.wav'
        write_wav(first, silent)
        speech = nn.Speech(MODEL)
        result = speech.init(nn.SpeechDevice.DEVICE_WAV, str(first))
        if not str(result).endswith('ERR_NONE'):
            print('ERROR init', flush=True)
            return 1
        kws_probs = []

        def kws_callback(probabilities, count):
            if probabilities:
                kws_probs.append(max(float(value) for value in probabilities))

        result = speech.kws([KEYWORD], [min(GATE, 0.035)], kws_callback, True)
        if not str(result).endswith('ERR_NONE'):
            print('ERROR kws', flush=True)
            return 1
        asr_pieces = []
        asr_ready = False
        if KEYWORD.replace(' ', '') == DEFAULT_KEYWORD.replace(' ', ''):
            def asr_callback(data, count):
                if isinstance(data, (tuple, list)) and data:
                    asr_pieces.append(str(data[0]))

            try:
                result = speech.lvcsr(LM + 'lg_6m.sfst', LM + 'lg_6m.sym', LM + 'phones.bin',
                                      LM + 'words_utf.bin', asr_callback)
                asr_ready = str(result).endswith('ERR_NONE')
            except Exception:
                asr_ready = False
        recorder = audio.Recorder(sample_rate=RATE, channel=1, block=False)
        recorder.volume(max(0, min(100, RECORD_VOLUME)))
        print('READY', flush=True)
        buffer = np.zeros(0, dtype=np.int16)
        pending = 0
        weak_streak = 0
        index = 1
        while True:
            raw = recorder.record(-1)
            if raw:
                chunk = np.frombuffer(bytes(raw), dtype=np.int16)
                buffer = np.concatenate((buffer, chunk))[-WINDOW:]
                pending += len(chunk)
            else:
                maix_time.sleep_ms(20)
            if pending < STEP:
                continue
            pending = 0
            if not has_activity(buffer):
                # A weak KWS hit must be confirmed by overlapping windows of
                # the same phrase. It must never carry over across silence,
                # otherwise the first phrase is ignored and only the second
                # phrase completes the stale streak.
                weak_streak = next_weak_streak(weak_streak, 0.0, active=False)
                continue
            samples, rms = preprocess(buffer)
            samples = focus_speech(samples)
            samples = normalize_for_model(samples)
            wav_samples = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
            path = folder / ('w%d.wav' % index)
            index += 1
            write_wav(path, wav_samples)
            try:
                kws_probs.clear()
                asr_pieces.clear()
                speech.clear()
                result = speech.devive(nn.SpeechDevice.DEVICE_WAV, str(path))
                if not str(result).endswith('ERR_NONE'):
                    continue
                for _ in range(100):
                    if speech.run(1) < 1:
                        break
                kws_score = max(kws_probs) if kws_probs else 0.0
                asr_hit = asr_ready and matches_wake_pieces(asr_pieces)
                weak_streak = next_weak_streak(weak_streak, kws_score)
                if should_wake(kws_score, asr_hit, weak_streak):
                    print('WAKE', flush=True)
                    return 0
            finally:
                try:
                    path.unlink()
                except OSError:
                    pass
    except SystemExit:
        raise
    except Exception as exc:
        print('ERROR ' + type(exc).__name__, flush=True)
        return 1
    finally:
        if recorder is not None:
            try:
                del recorder
            except Exception:
                pass
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        if mixer is not None and saved:
            mixer.restore(saved)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main())
