import tempfile
import unittest
import wave
import struct
from array import array
from pathlib import Path
from unittest.mock import patch

from desk import speech


class SpeechTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def test_synthesize_caches_and_handles_failure(self):
        calls = []

        def fake(text, output, runtime=None, reference=None):
            calls.append(text)
            Path(output).write_bytes(b'RIFF' + b'0' * 80)

        with patch.object(speech, '_synthesize', side_effect=fake):
            first = speech.synthesize('该喝水了', folder=self.folder)
            second = speech.synthesize('该喝水了', folder=self.folder)
        self.assertEqual(first, second)
        self.assertEqual(calls, ['该喝水了'])
        self.assertTrue(first.is_file())
        with patch.object(speech, '_synthesize', side_effect=OSError('offline')):
            self.assertIsNone(speech.synthesize('没有网络', folder=self.folder))

    def test_speak_respects_silent_and_falls_back(self):
        played = []
        wav = self.folder / 'a.wav'
        wav.write_bytes(b'RIFF' + b'0' * 80)
        synth = lambda text, folder=None, runtime=None: wav
        play = lambda path, volume: played.append((Path(path), volume)) or True
        self.assertTrue(speech.speak('该喝水了', volume=24, synth=synth, play=play))
        self.assertEqual(played, [(wav, 24)])
        self.assertFalse(speech.speak('该喝水了', silent=True, synth=synth, play=play))
        self.assertFalse(speech.speak('', synth=synth, play=play))
        self.assertFalse(speech.speak('失败', synth=lambda *a, **k: None, play=play))
        self.assertFalse(speech.speak('播放失败', synth=synth, play=lambda *a: False))
        self.assertEqual(len(played), 1)

    def test_trim_wav_fixes_header_and_silence(self):
        rate = 48000
        samples = array('h', [0] * int(rate * 0.2) + [1000] * int(rate * 0.5) +
                         [0] * int(rate * 1.0))
        pcm = samples.tobytes()
        fmt = struct.pack('<HHIIHH', 1, 1, rate, rate * 2, 2, 16)
        data = (b'RIFF' + struct.pack('<I', 0) + b'WAVE' +
                b'fmt ' + struct.pack('<I', 16) + fmt +
                b'data' + struct.pack('<I', 0xFFFFFFFF) + pcm)
        path = self.folder / 'stream.wav'
        path.write_bytes(data)
        speech.trim_wav(path)
        with wave.open(str(path)) as wav:
            self.assertEqual(wav.getframerate(), rate)
            self.assertEqual(wav.getnchannels(), 1)
            duration = wav.getnframes() / rate
            self.assertGreater(duration, 0.7)
            self.assertLess(duration, 0.95)

    def test_wake_speed_cached_with_original_as_fallback(self):
        original = self.folder / 'reply.wav'
        original.write_bytes(bytes(120))

        def speed_up(args, **kwargs):
            self.assertIn('atempo=1.25', args)
            Path(args[-1]).write_bytes(bytes(96))

        with patch.object(speech.subprocess, 'run', side_effect=OSError):
            self.assertEqual(speech.wake_audio(original), original)
        with patch.object(speech.subprocess, 'run', side_effect=speed_up) as convert:
            fast = speech.wake_audio(original)
            self.assertNotEqual(fast, original)
            self.assertEqual(fast, speech.wake_audio(original))
            convert.assert_called_once()
            self.assertEqual(original.stat().st_size, 120)

    def test_play_wav_restores_mixer(self):
        calls = []
        with patch.object(speech.mixer, 'snapshot', return_value={'DAC MUTE': True}) as snap, \
                patch.object(speech.mixer, 'prepare_playback', side_effect=lambda f: calls.append(('prepare', f))), \
                patch.object(speech.mixer, 'playback_level', side_effect=lambda v: calls.append(('level', v))), \
                patch.object(speech.mixer, 'restore', side_effect=lambda s: calls.append(('restore', s))), \
                patch.object(speech.subprocess, 'run', side_effect=lambda *a, **k: calls.append(('run', a[0][:3]))):
            self.assertTrue(speech.play_wav(Path('a.wav'), volume=24))
        self.assertEqual(calls[0][0], 'prepare')
        self.assertIn(('level', 24), calls)
        self.assertEqual(calls[-1], ('restore', {'DAC MUTE': True}))
        with patch.object(speech.mixer, 'snapshot', return_value={}):
            self.assertFalse(speech.play_wav(Path('a.wav'), volume=24))

    def test_speak_uses_fallback_when_synthesis_fails(self):
        played = []
        synthesized = []
        wav = self.folder / 'fallback.wav'
        wav.write_bytes(b'RIFF' + b'0' * 80)

        def synth(text, folder=None, runtime=None):
            synthesized.append(text)
            return wav if text == '时间到了' else None

        play = lambda path, volume: played.append((Path(path), volume)) or True
        self.assertTrue(speech.speak('主文本', volume=20, synth=synth, play=play,
                                    fallback='时间到了'))
        self.assertEqual(synthesized, ['主文本', '时间到了'])
        self.assertEqual(played, [(wav, 20)])

    def test_speak_returns_false_when_primary_and_fallback_fail(self):
        played = []
        synthesized = []

        def synth(text, folder=None, runtime=None):
            synthesized.append(text)
            return None

        play = lambda path, volume: played.append((Path(path), volume)) or True
        self.assertFalse(speech.speak('主文本', synth=synth, play=play,
                                      fallback='时间到了'))
        self.assertEqual(synthesized, ['主文本', '时间到了'])
        self.assertEqual(played, [])

    def test_speak_skips_empty_fallback(self):
        synthesized = []
        played = []

        def synth(text, folder=None, runtime=None):
            synthesized.append(text)
            return None

        play = lambda path, volume: played.append((Path(path), volume)) or True
        for fallback in (None, '', '   '):
            self.assertFalse(speech.speak('主文本', synth=synth, play=play,
                                          fallback=fallback))
        self.assertEqual(synthesized, ['主文本', '主文本', '主文本'])
        self.assertEqual(played, [])


if __name__ == '__main__':
    unittest.main()
