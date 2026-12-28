"""Windows client. One paired SSH connection, two independent stdio streams."""
import json
import threading

import paramiko

if __package__:
    from . import pc_agent
else:
    import pc_agent


class DesktopSession:
    start_masked = False

    def __init__(self, host):
        self.host = host
        self._lock = threading.Lock()
        self._client = None
        self._closed = False
        self._apps = False
        self._bridge = None

    def _connect(self):
        transport = self._client.get_transport() if self._client else None
        if transport and transport.is_active() and self._bridge and self._bridge.is_alive():
            return
        self._drop()
        client = pc_agent.paired_client(self.host)
        self._client = client
        self._input, self._output, _ = client.exec_command(
            'python3 -Bu /maixapp/apps/liminal_desk/desktop_api.py', timeout=10)
        if self._output.readline(64).strip() != 'liminal-desktop/1':
            self._drop()
            raise ValueError('请先将松果 CAM 上的 Liminal Desk 更新至 0.7.0 或更高版本')
        streams = pc_agent.start_bridge(client)

        def run_bridge():
            try:
                pc_agent.bridge_loop(*streams, lambda: client is self._client and self._apps)
            except (OSError, EOFError, paramiko.SSHException):
                pass

        self._bridge = threading.Thread(target=run_bridge, daemon=True)
        self._bridge.start()

    def request(self, action, **kwargs):
        """Mutations are never replayed, even when a response is lost."""
        with self._lock:
            if self._closed:
                raise ValueError('电脑助手已关闭')
            local = action == 'apps'
            if local and (set(kwargs) != {'enabled'} or type(kwargs['enabled']) is not bool):
                raise ValueError('请选择是否允许打开应用')
            command = dict(action='snapshot') if local else dict(action=action, **kwargs)
            data = json.dumps(command, ensure_ascii=False).encode('utf8') + b'\n'
            if len(data) > 4096:
                raise ValueError('内容过长')
            try:
                self._connect()
                if local:
                    self._apps = kwargs['enabled']
                self._input.write(data)
                self._input.flush()
                line = self._output.readline(2 * 1024 * 1024)
                if not line.endswith('\n'):
                    raise EOFError()
                value = json.loads(line)
                if not isinstance(value, dict) or not (
                        'error' in value or {'report', 'notes', 'privacy'} <= value.keys()):
                    raise EOFError()
            except FileNotFoundError:
                self._drop()
                raise ValueError('未找到配对文件，请先配对松果 CAM') from None
            except (OSError, EOFError, paramiko.SSHException, json.JSONDecodeError, UnicodeError):
                self._drop()
                message = ('连接中断，请先刷新核对操作结果' if action != 'snapshot' else
                           '未能连接松果 CAM，请检查网络、设备地址及配对')
                raise ValueError(message) from None
            if 'error' in value:
                raise ValueError(value['error'])
            return dict(value, apps_enabled=self._apps)

    def _drop(self):
        client, self._client = self._client, None
        self._apps = False
        self._input = self._output = self._bridge = None
        if client is not None:
            client.close()

    def disconnect(self):
        with self._lock:
            self._drop()

    def close(self):
        with self._lock:
            self._closed = True
            self._drop()
