"""Disposable desktop preview. Does not open SSH or use real device files."""
import tempfile
from pathlib import Path

if __package__:
    from . import desktop_api, memo, pc_ui
else:
    import desktop_api, memo, pc_ui


class PreviewSession:
    preview = True

    def __init__(self, directory):
        self.directory = Path(directory)
        path = self.directory / 'notes.json'
        memo.add(path, '和同事核对明天的演示流程', memo.after(3600))
        memo.add(path, '整理试用反馈，列出需要改进的地方')
        memo.add(path, '完成桌面助手的交互原型', completed=True)
        memo.add(path, '检查备忘录同步', completed=True)
        memo.add(path, '录制艾米的工作总结演示')
        self.apps = False

    def request(self, action, **args):
        if action == 'apps':
            self.apps = args['enabled']
            action, args = 'snapshot', {}
        value = desktop_api.handle(self.directory, dict(action=action, **args))
        return dict(value, apps_enabled=self.apps)

    def disconnect(self):
        self.apps = False

    close = disconnect


def preview():
    with tempfile.TemporaryDirectory(prefix='liminal-preview-') as folder:
        root = pc_ui.tk.Tk()
        window = pc_ui.Desktop(root, PreviewSession(folder))
        root.title('艾米  ·  离线体验  ·  示例数据，关闭后清除')
        root.mainloop()
        window.worker.join(timeout=3)


if __name__ == '__main__':
    preview()
