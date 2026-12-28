# 艾米 · Liminal Desk

**松果 CAM 与 Windows 协同的桌面助手** · [v0.8.2](desk/app.yaml) · MiniCPM-o5-realtime · MiniCPM5-2B · VoxCPM2 · MaixPy

写代码时说一句「30 秒后提醒我检查训练结果」，随后结束聊天，继续工作。艾米把任务保存在开发板上，到点在触摸屏显示内容并通过扬声器提醒。摄像头还能在本地检测头肩位置变化，持续低头时提醒调整坐姿。

[离线验证](#离线验证) · [真机复现](#真机复现) · [安装说明](SETUP.md) · [测试代码](tests/)

## 一条任务，两端可见

在 CAM 上说「帮我记下整理测试报告」，打开 Windows 端的备忘录核对内容。也可以在电脑上设置两分钟后的提醒，确认 CAM 已收到，再退出电脑客户端。保持 CAM 应用运行，观察设备到点提示。完成任务后，在电脑上勾选，回到 CAM 核对状态。

[松果 CAM × MiniCPM 项目说明与复现步骤](docs/艾米-S2项目说明与复现.md) · [Windows 桌面端源码](desktop/)

![艾米 Windows 桌面端 · 离线演示界面](docs/amy-home.png)

## Windows 桌面端

先按下方「离线验证」创建 Python 3.10 虚拟环境并安装依赖。使用 Node.js 22.12+ 和 npm，在项目根目录运行以下 PowerShell 命令。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller
Set-Location desktop
npm.cmd ci
npm.cmd run pack
Set-Location ..
.\Amy-Demo.cmd
```

- 离线演示使用临时示例数据和本地指令，无需设备或密钥。
- 正式使用前按 [SETUP.md](SETUP.md) 配对设备。用实际主机名替换示例，运行 `.\Amy-Desktop.cmd --host=maixcam2.local`。请保留整个 `dist/Amy-S2` 目录。在输入框下方点击 MiniCPM 配置自己的 API 密钥。
- 正式版电脑文字对话使用在线模型。备忘录由 CAM 保存，断开连接后电脑仅显示上次同步的清单。CAM 暂存未同步的会话文字，重连后电脑补录历史。语音识别可能有误，请核对任务内容和时间。

## 从一句话到一次提醒

```mermaid
flowchart LR
  A[板载麦克风] --> B[MiniCPM-o5 实时会话]
  B -->|desk_timer| C[板端校验时长与内容]
  C --> D[本地备忘文件]
  C -->|执行结果| B
  D --> E[到期检查]
  E --> F[屏幕通知]
  E --> G[VoxCPM2 播报或降级提示]
```

| 用户说的话 | 模型选择的工具 | 可以观察的结果 |
| --- | --- | --- |
| 帮我记下检查训练结果 | `desk_note` | 备忘页新增一条普通记录 |
| 30 秒后提醒我检查训练结果 | `desk_timer` | 新增倒计时，结束聊天后仍能提醒 |
| 把音量调到百分之四十 | `desk_volume` | 本机外放音量变化 |
| 我现在是什么姿势 | `desk_pose` | 读取最近两秒内的本地姿态描述，过期时报告画面不可用 |

[语音工具定义](desk/chat.py) 将任务交给 [Agenda](desk/core.py)。倒计时接受 1 秒到 24 小时的时长。记录由 [memo.py](desk/memo.py) 保存，[主循环](desk/main.py) 负责到期检查，[speech.py](desk/speech.py) 负责提醒语音与降级播放。

## 离线验证

在仓库根目录，用 Python 3.10 运行下面的例子。无需开发板、网络或 API 密钥。

```bash
python -m examples.timer
```

[示例](examples/timer.py) 直接传入工具参数 `{"seconds": 30, "label": "检查训练结果"}`。它在临时目录创建记录，重新加载，再模拟到期前一秒、到期和到期后一秒。预期只出现一次「倒计时到了：检查训练结果」。这个例子验证任务存储和调度，不调用语音模型或扬声器。

完整测试使用独立虚拟环境，Windows PowerShell 示例见下方。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

桌面后端测试可用 `.\.venv\Scripts\python.exe -m unittest discover -s desktop/python` 运行。完成前端构建后可在 desktop 目录运行 `npm.cmd test`。NumPy 用于唤醒信号测试，Paramiko 用于配对电脑端。语音理解、回声和视觉效果还需在真实设备上检验。

## 真机复现

1. 按[安装说明](SETUP.md)准备已绑定并联网的松果 CAM。打开 Liminal Desk，确认时间正确、外放开启、当前处于免打扰时段以外。以当前设备设置为准。
2. 说「你好艾米」或点「聊天」，等屏幕提示可以说话，再说「30 秒后提醒我检查训练结果」。
3. 听到创建确认后，点「关麦」结束本轮对话，保留外放。打开「备忘」查看倒计时记录，等待屏幕和扬声器提醒。
4. 把口令改成「20 秒后提醒我保存代码」，对照两次记录和通知内容。保持应用运行。
5. 可选视觉验证：打开摄像头预览，让鼻尖和双肩清晰入镜，坐直完成校准。持续低头超过默认的 12 秒，观察关键点和提醒。机位、遮挡和是否完成校准都会影响结果。

## 功能与边界

- **本地感知**　Maix-Speech 负责唤醒，YOLO11n Pose 提取人体关键点，目标检测结合杯瓶、手腕和口部相对位置估计饮水动作。无法确认吞咽或测量脊柱弯曲。
- **日程**　支持重复会议、提前提醒、稍后提醒及本地 ICS 导入。对话期间也检查普通定时备忘、会议和倒计时。免打扰期间暂停到期检查。
- **网络与数据**　实时语音通过网络发送至模型服务，在线合成会提交待播文本。当前会话关闭视频输入，姿态查询只提供本地识别的文字描述。天气定位可能请求第三方服务。备忘、位置和语音缓存保存在板端 `/root/.config/liminal-desk/`。
- **可选电脑协作**　配对后可查询时间、磁盘状态及启动白名单应用。核心演示无需运行电脑 Agent。

本仓库提供应用代码、测试与部署脚本。模型权重、厂商运行时、设备绑定信息和个人数据需在设备侧单独准备。
