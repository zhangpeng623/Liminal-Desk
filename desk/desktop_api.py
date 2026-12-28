"""Board side of the paired desktop connection. Requests travel over SSH stdin."""
import json
import sys
import time
from pathlib import Path

if __package__:
    from . import daily, memo, privacy
else:
    import daily, memo, privacy


def snapshot(directory):
    prefs = privacy.read(directory)
    notes = [n for n in memo.load(directory / 'notes.json') if n['status'] != 'cancelled']
    stats = daily.read_stats(directory) if prefs['stats_enabled'] else None
    report = daily.report(notes, stats)
    # No calendar identifiers, source paths or user settings leave the board.
    keys = ('id', 'text', 'created_at', 'completed_at', 'kind', 'status',
            'repeat', 'remind_at', 'early_minutes', 'fired_at')
    # Older Windows clients expect this response field. It is no longer a preference.
    return dict(privacy=dict(prefs, private_reminders=False), report=report,
                notes=[{key: n.get(key) for key in keys} for n in reversed(notes)])


def handle(directory, request):
    directory = Path(directory)
    path = directory / 'notes.json'
    if not isinstance(request, dict):
        raise ValueError('请求格式不正确')
    args = request.copy()
    action = args.pop('action', None)
    if action == 'snapshot' and not args:
        pass
    elif action == 'sync' and set(args) == {'ack'}:
        if __package__:
            from . import voice_archive
        else:
            import voice_archive
        ids = args['ack']
        if (not isinstance(ids, list) or len(ids) > 80
                or any(not isinstance(i, str) or not 1 <= len(i) <= 40 for i in ids)):
            raise ValueError('会话确认格式不正确')
        if ids:
            voice_archive.ack(directory, ids)
        return dict(snapshot(directory), events=voice_archive.pending(directory))
    elif action == 'add' and set(args) in ({'task'}, {'task', 'remind_at'}):
        remind = memo.parse_time(args.get('remind_at'))
        if remind and memo.stamp_of(remind) <= time.time():
            raise ValueError('提醒时间已经过去，请选择未来的时间')
        memo.add(path, args['task'], remind)
    elif action == 'log_work' and set(args) == {'task'}:
        memo.add(path, args['task'], completed=True)
    elif action in ('done', 'delete', 'snooze'):
        if set(args) != ({'id', 'minutes'} if action == 'snooze' else {'id'}):
            raise ValueError('备忘录参数不正确')
        if action == 'snooze':
            changed, _ = memo.snooze(path, args['id'], args['minutes'])
        elif action == 'done':
            changed, _ = memo.done(path, args['id'])
        else:
            changed, _ = memo.delete(path, args['id'])
        if changed is None:
            raise ValueError('备忘录已变化，请刷新后重试')
    elif action == 'privacy':
        privacy.update(directory, **args)
        if args.get('stats_enabled') is False:
            daily.clear_stats(directory)
    elif action == 'clear_stats' and not args:
        daily.clear_stats(directory)
    elif action == 'clear_cache' and not args:
        if __package__:
            from .speech import clear_dynamic_cache
        else:
            from speech import clear_dynamic_cache
        clear_dynamic_cache(directory / 'voice')
    else:
        raise ValueError('不支持的操作或参数')
    return snapshot(directory)


def serve(directory, reader, writer):
    writer.write(b'liminal-desktop/1\n')
    writer.flush()
    while True:
        line = reader.readline(4097)
        if not line or len(line) > 4096 or not line.endswith(b'\n'):
            return
        try:
            result = handle(directory, json.loads(line))
        except (json.JSONDecodeError, UnicodeError, TypeError, OverflowError, RecursionError):
            result = dict(error='请求格式不正确')
        except ValueError as exc:
            result = dict(error=str(exc))
        except OSError:
            result = dict(error='设备存储不可用，请刷新确认')
        writer.write(json.dumps(result, ensure_ascii=False).encode('utf8') + b'\n')
        writer.flush()


if __name__ == '__main__':
    serve(memo.DEFAULT_PATH.parent, sys.stdin.buffer, sys.stdout.buffer)
