"""Personal PC tool agent. Only the paired CAM loopback receives a listener."""
import datetime
import json
import platform
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import paramiko

ROOT = Path(sys.executable if getattr(sys, 'frozen', False) else __file__).resolve().parent.parent
APPS = {
    '记事本': 'notepad.exe',
    '计算器': 'calc.exe',
    '文件资源管理器': 'explorer.exe',
    '资源管理器': 'explorer.exe',
    '画图': 'mspaint.exe',
    '浏览器': 'browser',
}


def tool(name, args=None):
    args = {} if args is None else args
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
    raise ValueError('unsupported')


def paired_client(host):
    client = paramiko.SSHClient()
    try:
        client.load_host_keys(str(ROOT / '.local/known_hosts'))
        client.connect(host, username='root', key_filename=str(Path.home() / '.ssh/liminal_cam_ed25519'),
                       look_for_keys=False, allow_agent=False, timeout=5, banner_timeout=6, auth_timeout=6)
        client.get_transport().set_keepalive(10)
        return client
    except Exception:
        client.close()
        raise


def start_bridge(client):
    stdin, stdout, _ = client.exec_command('python3 -Bu /maixapp/apps/liminal_desk/bridge.py', timeout=7)
    if stdout.readline(32).strip() != 'ready':
        raise OSError()
    stdout.channel.settimeout(None)
    return stdin, stdout


def bridge_loop(stdin, stdout, apps_enabled):
    while True:
        line = stdout.readline(1024)
        if not line:
            return
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError()
            name = request.get('tool')
            if name == 'open' and not apps_enabled():
                result = {'error': '请先在电脑端隐私设置中允许打开应用'}
            else:
                result = {'message': tool(name, request.get('args'))}
        except (ValueError, TypeError, KeyError, OSError):
            result = {'error': '不支持该操作或参数无效'}
        stdin.write(json.dumps(result, ensure_ascii=False) + '\n')
        stdin.flush()


def connect(host):
    with paired_client(host) as client:
        stdin, stdout = start_bridge(client)
        print('ready', flush=True)
        bridge_loop(stdin, stdout, lambda: False)


def main():
    import msvcrt
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('host', nargs='?', default='maixcam2.local')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--demo', action='store_true')
    args = parser.parse_args()
    if args.demo:
        if __package__:
            from .pc_demo import preview
        else:
            from pc_demo import preview
        preview()
        return
    (ROOT / '.local').mkdir(exist_ok=True)
    lock = (ROOT / '.local/desk-agent.lock').open('a+b')
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        if not args.headless:
            from tkinter import messagebox
            messagebox.showinfo('艾米', '电脑助手已在运行，请先关闭旧窗口或后台助手。')
        return
    if not args.headless:
        if __package__:
            from .pc_ui import run
        else:
            from pc_ui import run
        run(args.host)
        return
    while True:
        try:
            connect(args.host)
        except (OSError, EOFError, paramiko.SSHException) as exc:
            print('offline', type(exc).__name__, flush=True)
        time.sleep(5)


if __name__ == '__main__':
    main()
