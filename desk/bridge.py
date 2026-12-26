"""Paired PC stdio bridge. Only a private local Unix socket, no network listener."""
import json
import select
import socket
import sys
from pathlib import Path

PATH = Path('/root/.config/liminal-desk/pc.sock')


def ask(tool, **args):
    try:
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(3)
            channel.connect(str(PATH))
            channel.sendall(json.dumps({'tool': tool, 'args': args}).encode() + b'\n')
            return json.loads(channel.makefile('rb').readline(4096))
    except (OSError, ValueError):
        return dict(error='电脑助手离线，请打开 Liminal Desk Agent')


def serve():
    PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with socket.socket(socket.AF_UNIX) as listener:
        PATH.unlink(missing_ok=True)
        listener.bind(str(PATH))
        PATH.chmod(0o600)
        listener.listen(3)
        print('ready', flush=True)
        while True:
            ready = select.select([listener, sys.stdin], [], [], 20)[0]
            if sys.stdin in ready:
                return
            if not ready:
                continue
            channel, _ = listener.accept()
            with channel:
                channel.settimeout(2)
                try:
                    data = json.loads(channel.makefile('rb').readline(512))
                    print(json.dumps(data), flush=True)
                    if not select.select([sys.stdin], [], [], 4)[0]:
                        return
                    answer = sys.stdin.buffer.readline(4096)
                    if not answer:
                        return
                    channel.sendall(answer)
                except (ValueError, OSError):
                    continue


if __name__ == '__main__':
    serve()
