"""Electron's JSON-RPC sidecar. Only the background worker initiates CAM sync."""
import argparse
import json
import os
import queue
import re
import sqlite3
import sys
import tempfile
import threading
from pathlib import Path

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from desk import daily, desktop_api, memo, voice_archive
if __package__:
    from .assistant import chat
    from .history import History
    from .modelbest import MiniCPM
else:
    from assistant import chat
    from history import History
    from modelbest import MiniCPM


def seed(directory, history):
    path = directory / 'notes.json'
    memo.add(path, '整理本周试用反馈，发给项目组')
    memo.add(path, '确认明天的演示流程', memo.after(3600))
    memo.add(path, '完成桌面助手的界面原型', completed=True)
    memo.add(path, '检查投影和麦克风')
    examples = [
        ('整理本周的试用反馈', '怎样整理试用反馈？',
         '先按 **使用场景** 分组，保留用户的原话。\n\n'
         '1. 哪一步让人犹豫了？\n2. 实际发生了什么？\n3. 下一版要优先解决什么？'),
        ('产品演示前的准备清单', '帮我列一份演示前的准备清单。',
         '建议按实际演示的顺序检查。\n\n'
         '| 环节 | 要准备的内容 |\n| --- | --- |\n'
         '| 开场 | 检查投影和麦克风 |\n| 演示 | 试一次新增和完成备忘录 |\n'
         '| 收尾 | 打开今日总结，确认任务状态 |\n\n'
         '记得留两分钟给现场提问。'),
        ('查看今天的备忘录', '查看我的备忘录', chat(directory, '查看我的备忘录')['text']),
    ]
    for index, (title, question, answer) in enumerate(examples):
        tid = f'demo-{index}'
        history.append(tid, 'user', question)
        history.append(tid, 'assistant', answer, memo=index == 2)
        history.rename(tid, title)


class Service:
    def __init__(self, directory, session=None, *, demo=False):
        if not demo and session is None:
            raise ValueError('未指定松果 CAM 连接')
        self.directory = Path(directory)
        self.history = History(self.directory)
        self.session = session
        self.demo = demo
        self.model = MiniCPM()
        self.mode = 'demo' if demo else 'connecting'
        self.detail = ''
        self.focus = None
        self.ack = []
        self._state = threading.RLock()
        self._wire = threading.Lock()
        self._stop = threading.Event()
        self._worker = None
        if demo:
            self.preview = voice_archive.Recorder(self.directory)
            seed(self.directory, self.history)
            self.notes = desktop_api.handle(self.directory, {'action': 'snapshot'})['notes']
        else:
            self.notes = self.history.cached_notes()

    def start(self):
        if not self.demo and not self._worker:
            self._worker = threading.Thread(target=self._poll, daemon=True)
            self._worker.start()

    def close(self):
        self._stop.set()
        if self._worker:
            self._worker.join(timeout=.25)
        with self._state:
            self.history.close()
        # A connection attempt may still be blocked inside SSH. Do not make
        # shutting down the sidecar wait on a network timeout.
        if self.session and (not self._worker or not self._worker.is_alive()):
            self.session.close()

    def _poll(self):
        while not self._stop.is_set():
            self.sync()
            self._stop.wait(2)

    def _offline(self, detail):
        with self._state:
            self.mode = 'offline'
            self.detail = detail

    def _save(self, data):
        if not isinstance(data.get('notes'), list):
            raise ValueError('设备备忘录格式不正确')
        if not self.demo and self.notes != data['notes']:
            self.history.save_notes(data['notes'])
        self.notes = data['notes']
        self.mode, self.detail = ('demo' if self.demo else 'online'), ''

    def _commit(self, data):
        events = data['events']
        created = self.history.ingest(events)
        if created:
            self.focus = created
        self.ack = self.history.committed(events)[:80]
        self._save(data)

    def _preview_voice(self, intent):
        # Same outbox, merge and acknowledgement as a paired CAM, temporary files only.
        events = queue.Queue()
        if intent == 'new':
            events.put(('start',))
        elif intent == 'alarm':
            prompt = '设置明天8点闹钟'
            reply = chat(self._memo, prompt, demo=True)
            events.put(('user', '语音消息', 1))
            events.put(('user_text', prompt, 1))
            events.put(('assistant', reply['text']))
        else:
            raise ValueError('未知的语音演示')
        self.preview.drain(events, final=True)
        if self.preview.batch:
            raise ValueError('模拟会话暂存失败')
        self._commit(desktop_api.handle(self.directory, dict(action='sync', ack=[])))
        voice_archive.ack(self.directory, self.ack)
        self.focus = self.preview.thread

    def sync(self):
        if self.demo:
            return
        with self._wire:
            try:
                data = self.session.request('sync', ack=self.ack)
                with self._state:
                    if self._stop.is_set():
                        return
                    self._commit(data)
            except sqlite3.Error:
                self._offline('本地记录保存失败，请检查磁盘空间')
            except (ValueError, OSError, EOFError, KeyError, TypeError):
                self._offline('请确认松果 CAM 已连接并已更新，正在自动重试')
            except Exception:
                # The transport can also raise platform-specific SSH errors.
                self._offline('松果 CAM 暂不可用，正在自动重试')

    def _memo(self, action, **kwargs):
        if self.demo:
            data = desktop_api.handle(self.directory, dict(action=action, **kwargs))
            self._save(data)
            return data
        with self._state:
            if action == 'snapshot':
                if self.notes is None:
                    raise ValueError('尚未同步到备忘录，请连接松果 CAM 后重试。')
                return dict(notes=self.notes, report=daily.report(self.notes))
            if self.mode != 'online':
                raise ValueError('松果 CAM 尚未连接，暂时无法修改备忘录。')
        if not self._wire.acquire(timeout=.35):
            raise ValueError('正在同步设备，请稍后重试。')
        try:
            if self.mode != 'online':
                raise ValueError('松果 CAM 尚未连接，暂时无法修改备忘录。')
            try:
                data = self.session.request(action, **kwargs)
            except ValueError as exc:
                if '连接' in str(exc) or '配对' in str(exc):
                    self._offline('连接中断，请重新连接后核对备忘录')
                raise
            except Exception:
                self._offline('连接中断，请重新连接后核对备忘录')
                raise ValueError('连接中断，请重新连接后核对备忘录。') from None
            with self._state:
                self._save(data)
            return data
        finally:
            self._wire.release()

    def snapshot(self):
        with self._state:
            threads = self.history.threads()
            focus, self.focus = self.focus, None
            return dict(mode=self.mode, notes=self.notes or [], threads=threads,
                        focus=focus, detail=self.detail)

    def dispatch(self, params):
        if not isinstance(params, dict):
            raise ValueError('无效的请求')
        args = params.copy()
        action = args.pop('action', None)
        key = args.pop('modelKey', '') if action == 'chat' else ''
        if action == 'verifyModel' and not self.demo and set(args) == {'key'}:
            self.model.verify(args['key'])
            return {'verified': True}
        if action == 'chat' and set(args) == {'text', 'thread'}:
            text, thread = args['text'], args['thread']
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 3000:
                raise ValueError('请输入 1 至 3000 个字')
            if re.search(r'sk-[A-Za-z0-9_-]{12,}', text) or (key and key in text):
                raise ValueError('请在 MiniCPM 配置中填写密钥，不要发到聊天中。')
            if not self.demo and (not isinstance(key, str) or not key.strip()):
                raise ValueError('请先配置 MiniCPM 密钥。消息未发送。')
            self.history.append(thread, 'user', text)
            if not self.demo:
                reply = self.model.answer(key, thread, text, self._memo)
            else:
                reply = chat(self._memo, text, demo=True)
            if reply['memo'] and self.mode in ('connecting', 'offline'):
                reply['text'] = '以下是上次同步的记录。' + '\n\n' + reply['text']
            self.history.append(thread, 'assistant', reply['text'], reply['memo'])
        elif self.demo and action == 'preview_voice' and set(args) == {'intent'}:
            self._preview_voice(args['intent'])
        elif action == 'rename' and set(args) == {'thread', 'title'}:
            self.history.rename(args['thread'], args['title'])
        elif action == 'remove' and set(args) == {'thread'}:
            with self._state:
                self.history.remove(args['thread'])
                self.model.recent.pop(args['thread'], None)
                if self.focus == args['thread']:
                    self.focus = None
                if self.demo and self.preview.thread == args['thread']:
                    self.preview = voice_archive.Recorder(self.directory)
        elif action in ('add', 'done', 'delete', 'snooze'):
            self._memo(action, **args)
        elif action != 'snapshot' or args:
            raise ValueError('不支持的操作')
        return self.snapshot()


def serve(service, reader, writer):
    service.start()
    for raw in reader:
        response = dict(jsonrpc='2.0', id=None)
        try:
            request = json.loads(raw)
            if not isinstance(request, dict) or request.get('method') != 'desk':
                raise ValueError('无效的请求')
            response['id'] = request.get('id')
            response['result'] = service.dispatch(request.get('params'))
        except (ValueError, TypeError, OSError, OverflowError, RecursionError, sqlite3.Error) as exc:
            response['error'] = dict(code=-32602, message=str(exc) if type(exc) is ValueError else '操作未完成')
        writer.write(json.dumps(response, ensure_ascii=False).encode('utf8') + b'\n')
        writer.flush()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--demo', action='store_true')
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument('--host', default='maixcam2.local')
    parser.add_argument('--data', type=Path,
                        default=Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'LiminalDesk')
    options = parser.parse_args()
    if options.demo:
        with tempfile.TemporaryDirectory(prefix='amy-preview-') as folder:
            service = Service(folder, demo=True)
            try:
                serve(service, sys.stdin.buffer, sys.stdout.buffer)
            finally:
                service.close()
        return
    from desk import pc_agent, pc_sync
    pc_agent.ROOT = options.root.resolve()
    service = Service(options.data, pc_sync.DesktopSession(options.host))
    try:
        serve(service, sys.stdin.buffer, sys.stdout.buffer)
    finally:
        service.close()


if __name__ == '__main__':
    main()
