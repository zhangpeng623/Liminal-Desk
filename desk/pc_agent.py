"""Personal PC tool agent. Only the paired CAM loopback receives a listener."""
import datetime
import json
import platform
import shlex
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
CAM_MEMO = '/maixapp/apps/liminal_desk/memo.py'
APPS = {
    '记事本': 'notepad.exe',
    '计算器': 'calc.exe',
    '文件资源管理器': 'explorer.exe',
    '资源管理器': 'explorer.exe',
    '画图': 'mspaint.exe',
    '浏览器': 'browser',
}


def _cam(client, command):
    if client is None:
        raise ValueError('电脑助手未连接 CAM')
    _, stdout, stderr = client.exec_command(command, timeout=8)
    output = stdout.read(65536).decode('utf8', 'replace').strip()
    error = stderr.read(4096).decode('utf8', 'replace').strip()
    if error:
        raise ValueError(error[:100])
    return output


def tool(name, args=None, client=None):
    args = args or {}
    if not isinstance(args, dict):
        raise ValueError('参数格式不正确')
    if name == 'time':
        if args:
            raise ValueError('不需要参数')
        return datetime.datetime.now().astimezone().strftime('%Y年%m月%d日 %H:%M:%S %Z')
    if name == 'status':
        if args:
            raise ValueError('不需要参数')
        disk = shutil.disk_usage(ROOT)
        return f'电脑在线，{platform.system()} {platform.release()}，项目所在磁盘剩余 {disk.free // 2**30} GB'
    if name == 'ping':
        if args:
            raise ValueError('不需要参数')
        return 'online'
    if name == 'open':
        if set(args) != {'app'}:
            raise ValueError('需要应用名称')
        app = args.get('app')
        if not isinstance(app, str) or not app.strip():
            raise ValueError('需要应用名称')
        app = app.strip()
        executable = APPS.get(app)
        if executable is None:
            raise ValueError('只支持记事本、计算器、文件资源管理器、画图和浏览器')
        try:
            if executable == 'browser':
                if not webbrowser.open('https://www.baidu.com'):
                    raise OSError()
            else:
                subprocess.Popen([executable], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        except OSError:
            raise ValueError('打开%s失败' % app)
        return '已打开%s' % app
    if name == 'memo_read':
        if args:
            raise ValueError('不需要参数')
        output = _cam(client, 'python3 -B %s list --json' % CAM_MEMO)
        notes = json.loads(output or '[]')
        if not notes:
            return '没有备忘'
        return '最近的备忘（从新到旧）：' + ' / '.join(
            note['text'] + ('（' + note['remind_at'][5:16].replace('T', ' ') + '）' if note.get('remind_at') else '')
            for note in reversed(notes))
    if name == 'memo_add':
        if set(args) - {'task', 'remind_at'} or 'task' not in args:
            raise ValueError('需要一条备忘内容')
        task = args['task']
        if not isinstance(task, str) or not 1 <= len(task.strip()) <= 100:
            raise ValueError('请用一到一百字记录')
        command = 'python3 -B %s add %s' % (CAM_MEMO, shlex.quote(task.strip()))
        if args.get('remind_at'):
            if not isinstance(args['remind_at'], str):
                raise ValueError('时间格式不正确')
            command += ' --remind-at ' + shlex.quote(args['remind_at'])
        command += ' --json'
        result = json.loads(_cam(client, command) or '{}')
        if result.get('error'):
            raise ValueError(result['error'])
        return '已保存到 CAM 的共享备忘录：' + result.get('text', task)
    raise ValueError('unsupported')


def connect(host):
    client = paramiko.SSHClient()
    client.load_host_keys(str(ROOT / '.local/known_hosts'))
    client.connect(host, username='root', key_filename=str(Path.home() / '.ssh/liminal_cam_ed25519'),
                   look_for_keys=False, allow_agent=False, timeout=5, banner_timeout=6, auth_timeout=6)
    transport = client.get_transport()
    transport.set_keepalive(10)
    try:
        stdin, stdout, _ = client.exec_command('python -u /maixapp/apps/liminal_desk/bridge.py')
        if stdout.readline().strip() != 'ready':
            raise OSError()
        print('ready', flush=True)
        while transport.is_active():
            line = stdout.readline(512)
            if not line:
                return
            try:
                request = json.loads(line)
                result = {'message': tool(request.get('tool'), request.get('args') or {}, client)}
            except (ValueError, TypeError, KeyError, OSError, json.JSONDecodeError):
                result = {'error': '不支持该操作或 CAM 共享备忘不可用'}
            stdin.write(json.dumps(result, ensure_ascii=False) + '\n')
            stdin.flush()
    finally:
        client.close()


if __name__ == '__main__':
    import msvcrt
    lock = (ROOT / '.local/desk-agent.lock').open('a+b')
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit(0)
    while True:
        try:
            connect(sys.argv[1] if len(sys.argv) > 1 else 'maixcam2.local')
        except (OSError, EOFError, paramiko.SSHException) as exc:
            print('offline', type(exc).__name__, flush=True)
        time.sleep(5)
