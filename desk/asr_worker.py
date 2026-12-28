"""Local Maix-Speech LVCSR worker: transcribe raw float32 user audio."""
import json
import shutil
import signal
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from asr import audio_directory, clean_text, pick_text, speech_windows

MODEL = '/root/models/am_3332_192_int8.mud'
LM = '/root/models/lmS/'
RATE = 16000


def write_wav(path, samples):
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())


def phrases(samples):
    frame, hop = 320, 160
    if len(samples) < frame:
        return
    count = 1 + (len(samples) - frame) // hop
    rms = np.array([np.sqrt(np.mean(samples[i * hop:i * hop + frame] ** 2)) for i in range(count)])
    if 0.006 <= rms.max() < 0.03:
        rms *= 2
    for start, end in speech_windows(rms.tolist(), hop, frame, len(samples), RATE):
        phrase = samples[start:end]
        peak = float(np.max(np.abs(phrase)))
        gain = max(1.0, 0.25 / max(peak, 0.04))
        pcm = (np.clip(phrase * gain, -1, 1) * 32767).astype(np.int16)
        lead = RATE // 5 if start == 0 else 0
        yield np.pad(pcm, (lead, RATE // 2))


def main():
    try:
        from maix import nn
    except Exception as exc:
        print('ERROR maix ' + type(exc).__name__, flush=True)
        return 1
    folder = Path(tempfile.mkdtemp(prefix='liminal-asr-', dir=audio_directory()))
    try:
        silent = folder / 'silent.wav'
        write_wav(silent, np.zeros(RATE, dtype=np.int16))
        speech = nn.Speech(MODEL)
        result = speech.init(nn.SpeechDevice.DEVICE_WAV, str(silent))
        if not str(result).endswith('ERR_NONE'):
            print('ERROR init', flush=True)
            return 1
        pieces = []

        def callback(data, count):
            if isinstance(data, (tuple, list)) and data:
                pieces.append(str(data[0]))

        result = speech.lvcsr(LM + 'lg_6m.sfst', LM + 'lg_6m.sym', LM + 'phones.bin',
                              LM + 'words_utf.bin', callback)
        if not str(result).endswith('ERR_NONE'):
            print('ERROR lvcsr', flush=True)
            return 1
        print('READY', flush=True)
        for line in sys.stdin:
            path = line.strip()
            if not path:
                continue
            if path == 'QUIT':
                break
            text = ''
            try:
                raw = Path(path).read_bytes()
                Path(path).unlink(missing_ok=True)
                samples = np.frombuffer(raw[:len(raw) // 4 * 4], dtype=np.float32)
                samples = samples - float(np.mean(samples)) if len(samples) else samples
                transcripts = []
                for pcm in phrases(samples):
                    wav = folder / 'input.wav'
                    write_wav(wav, pcm)
                    speech.clear()
                    result = speech.devive(nn.SpeechDevice.DEVICE_WAV, str(wav))
                    pieces.clear()
                    if str(result).endswith('ERR_NONE'):
                        for _ in range(len(pcm) // 160 + 100):
                            if speech.run(1) < 1:
                                break
                        if pieces:
                            transcripts.append(pick_text(pieces))
                text = clean_text(' '.join(transcripts))
            except Exception:
                text = ''
            finally:
                (folder / 'input.wav').unlink(missing_ok=True)
                raw = samples = pcm = None
                pieces.clear()
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass
            print('TEXT ' + json.dumps(text, ensure_ascii=False), flush=True)
        return 0
    except SystemExit:
        raise
    except Exception as exc:
        print('ERROR ' + type(exc).__name__, flush=True)
        return 1
    finally:
        shutil.rmtree(folder, ignore_errors=True)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    sys.exit(main())
