"""CAM offline smoke. Never opens a microphone, camera or cloud session."""
import json
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

from maix import image, nn
from main import Desk, draw, Agenda, PALETTE, pose_people
from chat import Notes, config, realtime, PROMPT

with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(1) as pool:
    folder = Path(tmp)
    (folder / 'settings.json').write_text(json.dumps(
        dict(quiet_start='00:00', quiet_end='00:00', voice_enabled=False)), 'utf8')
    image.load_font('desk', '/maixapp/share/font/SourceHanSansCN-Regular.otf', size=23)
    image.set_default_font('desk')
    colors = [image.Color.from_rgb(*c) for c in PALETTE]
    frame = image.Image(640, 480, bg=colors[0])
    ui = Desk(Agenda(folder / 'notes.json', 0), colors, pool)
    draw(frame, ui, 0)
    with wave.open('tap.wav') as wav:
        assert wav.getnframes() > 0
    srv = Notes(ui.chat)
    try:
        data = config(ui.chat.runtime, srv)
        data['foreground']['taskPrompt'] = PROMPT
        assert not data['video']['enabled']
        tools = data['tools']['custom']['http']
        names = {t['name'] for t in tools}
        assert names == {'desk_note', 'desk_read', 'desk_note_done', 'desk_note_delete', 'desk_snooze', 'desk_timer',
                         'desk_settings', 'desk_clear_memos', 'desk_open',
                         'desk_camera', 'desk_microphone', 'desk_volume',
                         'desk_status', 'desk_pose', 'pc_time', 'pc_status', 'pc_open',
                         'desk_weather', 'desk_location', 'desk_calendar', 'desk_daily', 'desk_log_work',
                         'desk_new_session'}, names
        note_tool = next(t for t in tools if t['name'] == 'desk_note')
        req = Request(note_tool['url'], data=json.dumps({'task': 'hello'}).encode())
        assert 'message' in json.load(urlopen(req, timeout=3))
        assert ui.agenda.notes[0]['text'] == 'hello'
        assert 'hello' in ui.chat.invoke('desk_read', {})['message']
        assert 'message' in ui.chat.invoke('desk_log_work', {'task': 'finished test'})
        assert '完成了1项' in ui.chat.invoke('desk_daily', {})['message']
        ui.tick(0, None, fresh_pose=False)
        draw(frame, ui, 0)
        ui.apply_ui_action('home', 0)
        timer = next(tool for tool in tools if tool['name'] == 'desk_timer')
        req = Request(timer['url'], data=json.dumps({'seconds': 30, 'label': '喝水'}).encode())
        assert json.load(urlopen(req, timeout=3)) == {'message': '好的，30秒后提醒你喝水'}
        payload = dict(fc_duplex=True, protocol_version='5',
                       system=dict(segments=[], tools=[dict(function=t) for t in tools]))
        assert realtime.text_init(dict(type='session.init', payload=payload), True)['payload']['generate_audio']
    finally:
        srv.close()
    ui.tap(580, 131, 0)   # 备忘录按钮命中区 (528..632, 112..156)
    ui.chat.silent = True
    ui.tick(0, None)
    ui.tap(220, 20, 1)    # 喝水试响胶囊命中区 (76..236, 4..44)
    ui.tick(10, None)
    assert '喝' not in ui.notice
    ui.tick(11, None)
    assert '喝' in ui.notice
    assert ui.agenda.water == 2711
    draw(frame, ui, 11)
    changed = ui.chat.invoke('desk_settings', {'water_minutes': 1})
    assert '1 分钟' in changed.get('message', ''), changed
    assert ui.agenda.interval == 60
    assert ui.settings.data['water_minutes'] == 1
    ui.chat.invoke('desk_note', {'task': 'smoke memo'})
    cleared = ui.chat.invoke('desk_clear_memos', {})
    assert '已清空' in cleared.get('message', ''), cleared
    assert ui.agenda.notes == []
    closed = ui.chat.invoke('desk_camera', {'action': 'close'})
    assert '关闭' in closed.get('message', ''), closed
    ui.tick(12, None, fresh_pose=False)
    assert ui.camera_disabled and not ui.camera_page
    assert '已关闭' in ui.chat.invoke('desk_camera', {'action': 'status'})['message']
    opened = ui.chat.invoke('desk_camera', {'action': 'open'})
    assert '打开' in opened.get('message', ''), opened
    ui.tick(13, None, fresh_pose=False)
    assert not ui.camera_disabled
    mic_closed = ui.chat.invoke('desk_microphone', {'action': 'close'})
    assert '关闭麦克风' in mic_closed.get('message', ''), mic_closed
    ui.tick(14, None, fresh_pose=False)
    assert ui.microphone_disabled and ui.chat.mic_muted
    assert '已关闭' in ui.chat.invoke('desk_microphone', {'action': 'status'})['message']
    mic_opened = ui.chat.invoke('desk_microphone', {'action': 'open'})
    assert '打开麦克风' in mic_opened.get('message', ''), mic_opened
    ui.tick(15, None, fresh_pose=False)
    assert not ui.microphone_disabled and not ui.chat.mic_muted
    volume = ui.chat.invoke('desk_volume', {'action': 'set', 'value': 33})
    assert '33%' in volume.get('message', ''), volume
    assert ui.chat.volume == 33
    print('UI, voice setup, memo HTTP, water OK', flush=True)
    model = nn.YOLO11(model='/root/models/yolo11n_pose.mud')
    assert (model.input_width(), model.input_height()) == (640, 480)
    frame.draw_circle(60, 60, 5, colors[1], thickness=-1)
    raw = model.detect(frame, conf_th=.5, keypoint_th=.5)
    people = pose_people(raw)
    print('Pose container:', type(raw).__name__, 'parsed:', len(people), flush=True)
    print('POSE inference OK', flush=True)
