# 松果 CAM 安装与排查

[返回项目首页](README.md)

## 先核对设备环境

应用面向具备 MaixPy、音频与触屏驱动、systemd、ALSA、NumPy 和适配版 websockets 的松果 CAM。请先通过设备官方流程完成绑定并确认 MiniCPM-o5 实时语音和 VoxCPM2 服务可用。电脑上的 requirements-dev.txt 仅用于本地开发。

| 用途 | 当前版本使用的资源 |
| --- | --- |
| 实时语音 | `/maixapp/apps/liminal_voice/map_omni_cam2/` 下的 `config.example.json`、`map_demos`、`o5-harness-rs` 等，需支持官方直连及设备签名 |
| 主动播报 | `/maixapp/apps/map_voxcpm_cam2/`，参考音频路径见 [speech.py](desk/speech.py) |
| 离线唤醒 | `/root/models/am_3332_192_int8.mud` 和 `/root/models/lmS/` |
| 姿态与饮水 | `/root/models/yolo11n_pose.mud` 及 `yolo11s.mud` 或 `yolo11n.mud` 和对应权重 |
| 中文显示 | `/maixapp/share/font/SourceHanSansCN-Regular.otf` |

其中 `liminal_voice` 是开发时已有的目录，新设备未必具备。若厂商运行时安装位置不同，请先核对 [chat.py](desk/chat.py) 的 VOICE 和 [speech.py](desk/speech.py) 的 VOX_APP、FEMALE_VOICES，按实际路径调整。仓库不分发厂商程序和绑定凭据。

## 部署

可以用 MaixVision 打开完整的 [desk](desk/) 应用目录调试。运行正式安装版前先停止调试实例，避免音视频设备被同时占用。

Windows 自动部署依赖 OpenSSH 和已配对的开发板。脚本使用本机 `~/.ssh/liminal_cam_ed25519` 与仓库根目录的 `.local/known_hosts`，请先通过可信渠道核对设备主机指纹并完成配对。使用实际设备地址替换示例主机名。

```powershell
# 首次安装
.\desk\deploy.ps1 -CamAddress maixcam2.local
```

已安装时先退出 Liminal Desk，再单独执行更新命令。

```powershell
.\desk\update.ps1 -CamAddress maixcam2.local
```

首次安装脚本会在设备暂存目录运行 [smoke.py](desk/smoke.py) 并注册应用。离线检查覆盖界面绘制、工具定义、备忘写入与姿态模型加载，不能证明网络语音和现场收音已正常。正式运行请从 CAM 应用列表打开 Liminal Desk。

## 可选电脑端

完成首页的虚拟环境安装并配对 SSH 后，以下命令分别用于启动电脑 Agent 和发起单次坐姿校准。

```powershell
.\.venv\Scripts\python.exe -u desk\pc_agent.py maixcam2.local
.\.venv\Scripts\python.exe -u calibrate.py maixcam2.local
```

## 常见问题

| 现象 | 检查方法 |
| --- | --- |
| 唤醒没有回应 | 确认麦克风未关闭，点「聊天」区分唤醒问题与会话连接问题 |
| 聊天无法连接 | 检查运行时目录、设备绑定、直连模式、网络和设备时间 |
| 语音答复正常但没看到倒计时 | 核对备忘页是否出现倒计时标签，口令中明确给出时长和任务 |
| 记录存在但没听到提醒 | 核对免打扰、外放音量、语音设置，检查屏幕是否已显示通知 |
| 视觉检测不稳定 | 将设备移近，露出鼻尖和双肩，等待校准完成。测试饮水时让手腕和杯子同时入镜 |
