"""Run from the paired Windows PC. The small client executes on CAM over SSH."""
import sys
from pathlib import Path

import paramiko

CLIENT = r"""
import socket, time, sys
with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
    s.bind('')
    try:
        s.connect(b'\0liminal.desk.calibrate')
    except ConnectionRefusedError:
        sys.exit('未找到校准服务，请在 MaixVision 停止旧程序并重新运行更新后的 desk 项目。')
    s.settimeout(3)
    s.send(b'calibrate')
    deadline = time.monotonic() + 22
    while True:
        try:
            data = s.recv(512).decode()
        except socket.timeout:
            sys.exit('未收到校准结果，请检查板端程序是否仍在运行。')
        state, msg = data.split(' ', 1)
        print(msg, flush=True)
        if state != 'RUN':
            sys.exit(0 if state == 'OK' else 1)
        s.settimeout(max(.1, deadline - time.monotonic()))
"""


def run(host):
    print('正在连接 CAM，请按平时的方向自然坐直，露出鼻尖和双肩。')
    with paramiko.SSHClient() as ssh:
        ssh.load_host_keys(str(Path(__file__).parent / '.local/known_hosts'))
        ssh.connect(host, username='root',
                    key_filename=str(Path.home() / '.ssh/liminal_cam_ed25519'),
                    look_for_keys=False, allow_agent=False, timeout=5,
                    banner_timeout=6, auth_timeout=6)
        stdin, stdout, stderr = ssh.exec_command('python3 -u -', timeout=28)
        stdin.write(CLIENT.encode())
        stdin.channel.shutdown_write()
        for line in stdout:
            print(line.strip())
        error = stderr.read().decode().strip()
        if error:
            print(error)
        return stdout.channel.recv_exit_status()


if __name__ == '__main__':
    try:
        sys.exit(run(sys.argv[1] if len(sys.argv) > 1 else 'maixcam2.local'))
    except (OSError, EOFError, paramiko.SSHException) as exc:
        sys.exit(f'连接失败，请检查 CAM 网络和 SSH 配对。{exc}')
