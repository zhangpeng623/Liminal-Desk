"""Preserve the CAM hardware mute switches around vendor audio sessions."""
import math
import os
import subprocess

CHANNELS = ("ADC MUTE", "DAC MUTE")


def snapshot(channels=CHANNELS, run=subprocess.run):
    state = {}
    for name in channels:
        try:
            done = run(["amixer", "sget", name], capture_output=True, text=True,
                       check=False, timeout=2)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode:
            continue
        if "[on]" in done.stdout:
            state[name] = True
        elif "[off]" in done.stdout:
            state[name] = False
    return state


def restore(state, run=subprocess.run):
    for name, muted in (state or {}).items():
        try:
            run(["amixer", "sset", name, "on" if muted else "off"],
                capture_output=True, text=True, check=False, timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass


def open_microphone(run=subprocess.run):
    """Unmute the capture switch. The vendor session only opens the DAC path."""
    try:
        run(["amixer", "sset", "ADC MUTE", "off"],
            capture_output=True, text=True, check=False, timeout=2)
    except (OSError, subprocess.SubprocessError):
        pass


# The vendor opens plughw:0,1. Override its playback slave only in the
# foreground service's ALSA environment. Capture keeps its original device.
PLAYBACK_CONFIG = """</usr/share/alsa/alsa.conf>
pcm.plughw.slave.!pcm {
 type asym
 playback.pcm {
  type softvol
  slave.pcm { type hw card $CARD device $DEV subdevice $SUBDEV }
  control { name "Liminal Reply" card 0 }
  min_dB -60.0
  max_dB 0.0
  resolution 601
 }
 capture.pcm { type hw card $CARD device $DEV subdevice $SUBDEV }
}
"""


def prepare_playback(folder):
    path = folder / "playback.conf"
    path.write_text(PLAYBACK_CONFIG, encoding="ascii")
    # Opening an empty stream creates the softvol control before the first reply.
    subprocess.run(["aplay", "-q", "-D", "plughw:0,1", "-t", "raw", "-f",
                    "S16_LE", "-r", "24000", "-c", "1", "/dev/null"],
                   env=dict(os.environ, ALSA_CONFIG_PATH=str(path)), check=True, timeout=3)


def playback_level(percent):
    # ALSA uses steps of 0.1 dB. Reserve the lowest step for digital mute.
    gain = 0 if not percent else round(600 + 200 * math.log10(percent / 100))
    subprocess.run(["amixer", "-q", "cset", "name=Liminal Reply", str(gain)],
                   check=True, timeout=2)
