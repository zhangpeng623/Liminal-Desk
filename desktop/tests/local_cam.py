"""Exercise the real CAM outbox, notes, desktop history and RPC without SSH."""
from pathlib import Path
import queue
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from desktop.python.server import Service, serve
from desktop.python import modelbest
from desk import desktop_api, memo, voice_archive

folder = Path(sys.argv[1])
board = folder / 'cam'
recorder = voice_archive.Recorder(board)


class LocalCam:
    def request(self, action, **params):
        if (folder / 'offline').exists():
            raise OSError()
        trigger = folder / 'session'
        if trigger.exists():
            trigger.unlink()
            events = queue.Queue()
            events.put(('start',))
            events.put(('user', '语音消息', 1))
            events.put(('assistant', '已设置明天八点的闹钟。'))
            events.put(('user_text', '设置明天8点闹钟', 1))
            recorder.drain(events)
            memo.add(board / 'notes.json', '闹钟', memo.parse_time('明天8点'))
        return desktop_api.handle(board, dict(action=action, **params))

    def close(self):
        pass


def fake_post(key, payload):
    if key != 'test-only-local-no-network':
        return 401, None
    text = payload['messages'][-1]['content']
    if '闹钟' in text:
        return 200, dict(tool_calls=[dict(function=dict(name='set_alarm',arguments='{}'))])
    return 200, dict(content='模型响应 ' + text)


modelbest.post = fake_post
service = Service(folder / 'pc', LocalCam())
try:
    serve(service, sys.stdin.buffer, sys.stdout.buffer)
finally:
    service.close()
