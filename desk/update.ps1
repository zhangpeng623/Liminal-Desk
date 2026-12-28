param([string]$CamAddress='maixcam2.local', [switch]$IncludeMaixVision)
$ErrorActionPreference='Stop'
Set-Location "$PSScriptRoot/.."
$options=@('-o','BatchMode=yes','-o','ConnectTimeout=6','-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile=.local/known_hosts','-i',"$HOME/.ssh/liminal_cam_ed25519")
$target="root@$CamAddress"
$files=@('desk/main.py','desk/chat.py','desk/chatlog.py','desk/asr.py','desk/asr_worker.py','desk/weather.py','desk/china_cities.py','desk/china_cities.json','desk/activity.py','desk/bridge.py','desk/core.py','desk/location.py','desk/memo.py','desk/privacy.py','desk/daily.py','desk/desktop_api.py','desk/voice_archive.py','desk/calendar_sync.py','desk/speech.py','desk/reminders.py','desk/wake.py','desk/wake_worker.py','desk/tap.wav','desk/app.yaml','desk/smoke.py','desk/install.py','desk/update_remote.py')
$stage=ssh @options $target 'mktemp -d /maixapp/apps/.desk-update-XXXXXXXX'
if ($LASTEXITCODE -ne 0 -or $stage -isnot [string] -or $stage -notmatch '^/maixapp/apps/\.desk-update-[A-Za-z0-9]{8}$') {throw 'Cannot stage Desk update'}
scp @options $files "${target}:$stage/"
if ($LASTEXITCODE -ne 0) {throw 'Upload failed'}
scp @options -r desk/voice_runtime "${target}:$stage/voice_runtime"
if ($LASTEXITCODE -ne 0) {throw 'Upload failed'}
$extra = if ($IncludeMaixVision) { ' --include-maixvision' } else { '' }
ssh @options $target "python3 -B $stage/update_remote.py $stage /maixapp/apps/liminal_desk$extra && rm -rf $stage"
if ($LASTEXITCODE -ne 0) {throw 'Desk update failed'}
