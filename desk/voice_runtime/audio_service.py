"""One foreground audio process, owned by the UI via a pipe.

The vendor program shuts down launcher_daemon if started as a child of
launcher.service. Run it in a short-lived service and keep the UI under
the normal desktop launcher. No permanent service or boot change.
"""
import os
import select
import subprocess
import sys
from pathlib import Path

if __package__:
    from . import mixer
else:
    import mixer


def command(runtime, folder, seconds=120):
    return [
        "/usr/bin/systemd-run", "--quiet", "--collect", "--wait", "--pipe",
        f"--property=RuntimeMaxSec={seconds}", "--property=TimeoutStopSec=1",
        "--property=KillMode=control-group", "--property=UMask=0077",
        "--working-directory=" + str(runtime),
        "--setenv=LD_LIBRARY_PATH=" + os.environ.get("LD_LIBRARY_PATH", ""),
        sys.executable, "-B", str(Path(__file__).resolve()), str(folder),
    ]


def serve(folder):
    config = folder / "config.json"
    if not config.is_file() or select.select([sys.stdin], [], [], 0)[0]:
        return 0
    saved_mixer = mixer.snapshot()
    env = dict(os.environ, O5_HARNESS_CONFIG=str(config))
    if (folder / "playback.conf").is_file():
        env["ALSA_CONFIG_PATH"] = str(folder / "playback.conf")
    env.pop("MODELBEST_API_KEY", None)
    child = None
    try:
        mixer.open_microphone()
        child = subprocess.Popen(
            ["./o5-harness-rs", "--headless", "--mode", "audio",
             "--config", str(config), "--log-file", str(folder / "session.log")],
            env=env, stdin=subprocess.DEVNULL)
        while child.poll() is None:
            # EOF also arrives on a UI crash, without waiting for a timeout.
            if select.select([sys.stdin], [], [], .1)[0]:
                return 0
        return child.returncode
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=.8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        if saved_mixer:
            mixer.restore(saved_mixer)


if __name__ == "__main__":
    sys.exit(serve(Path(sys.argv[1])))
