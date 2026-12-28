param([string]$CamAddress='maixcam2.local')
$ErrorActionPreference='Stop'
Set-Location "$PSScriptRoot/.."
$options=@('-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile=.local/known_hosts','-i',"$HOME/.ssh/liminal_cam_ed25519")
$target="root@$CamAddress"
$stage=ssh @options $target 'mktemp -d /maixapp/apps/.desk-XXXXXXXX'
if ($LASTEXITCODE -ne 0 -or $stage -notmatch '^/maixapp/apps/\.desk-[A-Za-z0-9]{8}$') {throw 'Cannot stage Desk'}
scp @options desk/main.py desk/bridge.py desk/activity.py desk/chat.py desk/chatlog.py desk/asr.py desk/asr_worker.py desk/weather.py desk/china_cities.py desk/china_cities.json desk/location.py desk/memo.py desk/privacy.py desk/daily.py desk/desktop_api.py desk/voice_archive.py desk/calendar_sync.py desk/speech.py desk/reminders.py desk/wake.py desk/wake_worker.py desk/core.py desk/app.yaml desk/tap.wav desk/smoke.py desk/install.py "${target}:$stage/"
if ($LASTEXITCODE -ne 0) {throw 'Upload failed'}
scp @options -r desk/voice_runtime "${target}:$stage/voice_runtime"
if ($LASTEXITCODE -ne 0) {throw 'Upload failed'}
ssh @options $target "cd $stage && python -B smoke.py && python -B install.py"
if ($LASTEXITCODE -ne 0) {throw 'Desk not installed'}
