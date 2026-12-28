"""Desktop commands backed by the paired CAM or the isolated demo store."""
import re
from datetime import datetime

from desk import desktop_api, memo


_SEPARATORS = ' \t\r\n，,、:：'
_TRIM = ' \t\r\n，。！？、,.:：!?~～'
_ALARM = re.compile(r'^(?:(?:设置|设|定|添加|新建)(?:一个|个)?)?\s*(.*?)\s*的?闹钟$')
_ITEM = r'\s*(?:一?[条个])?(?:备忘录|待办(?:事项)?)'
_ADD = re.compile(rf'^(?:(?:记一下|记下来|记下|记住|记一[条个]|记录(?:一下)?)(?:{_ITEM})?'
                  rf'|(?:新增|添加|新建|加入|写入){_ITEM})')
_ORDINAL = r'第\s*([一二两三四五六七八九十\d]{1,3})\s*[条项个](?:备忘录|待办(?:事项)?|任务)?'
_DONE = re.compile(rf'(?:把|将)?{_ORDINAL}(?:标记为|设为|已)?完成(?:了)?')
_COMPLETE = re.compile(rf'(?:已)?完成(?:了)?\s*{_ORDINAL}')
_DURATION = re.compile(r'([零一二两三四五六七八九十\d]{1,3}|半)\s*(分钟|个?小时|秒)(?:以|之)?后')
DATE_WORD = re.compile(r'(?:今天|今日|明天|后天|大后天|明早|明晚|今晚|[下本这]?(?:周|星期)[一二三四五六日天]|'
                       r'(?:\d{4}年)?\d{1,2}月\d{1,2}[号日]?)')
_DAY = re.compile(DATE_WORD.pattern + r'?\s*')


def _reply(text, show_memo=False):
    return {'text': text, 'memo': show_memo}


def _plain(text):
    # A memo must stay plain text even when included in a Markdown answer.
    return re.sub(r'([\\`*_\[\]<>~|])', r'\\\1', ' '.join(text.split()))


def _appointment(text):
    """Consume only a leading time so incidental numbers inside a title stay intact."""
    duration = _DURATION.match(text)
    if duration:
        amount, unit = duration.groups()
        seconds = (0.5 if amount == '半' else memo._number(amount)) * {
            '秒': 1, '分钟': 60, '小时': 3600, '个小时': 3600}[unit]
        if not 1 <= seconds <= 86400:
            raise ValueError('请选 1 秒至 24 小时内的时间')
        return memo.after(seconds), text[duration.end():].lstrip(_SEPARATORS)
    clock = memo._TIME.match(text, _DAY.match(text).end())
    if clock:
        return memo.parse_time(text[:clock.end()]), text[clock.end():].lstrip(_SEPARATORS)
    return None, text


def explicit_add(text):
    """Extract a complete, single create request without relying on model arguments."""
    raw = text.strip(_TRIM)
    if re.search(r'不要|不用|不必|别再|取消|删除|假如|如果|怎么|如何|是否|或者|还是|过了吗|了吗|'
                 r'每天|每周|工作日|左右|大概|差不多|提前|改成|改到|延后|有没有|有啥|哪些|'
                 r'什么意思|能不能不|是不是|几点|什么时候|什么时间|提醒功能|功能吗|能用吗|支持吗|[；;\n]', raw):
        return
    raw = re.sub(r'^(?:你好[，, ]*)?(?:艾米[，, ]*)?(?:麻烦你?|请你?)?'
                 r'(?:(?:你)?(?:能不能|可不可以|可以|能否|能)(?=帮我|给我|替我))?'
                 r'(?:帮我|给我|替我)?\s*', '', raw)
    raw = re.sub(r'(?:可以吗|好吗|吗|吧|嘛)$', '', raw).strip(_TRIM)
    if len(list(memo._TIME.finditer(raw))) + len(list(_DURATION.finditer(raw))) > 1 or len(DATE_WORD.findall(raw)) > 1:
        return
    set_match = re.match(r'^(?:设置|设|定|添加|新建)(?:一个|个|一条|条)?\s*', raw)
    add = _ADD.match(raw)
    if add:
        body = raw[add.end():].lstrip(_SEPARATORS)
    else:
        body = raw[set_match.end():] if set_match else raw
        if not re.search(r'提醒|提示|通知|闹钟', body):
            return
    leading = re.match(r'^(?:提醒|提示|通知)我', body)
    if leading:
        body = body[leading.end():].lstrip(_SEPARATORS)
    when, tail = _appointment(body)
    if when and set_match and re.fullmatch(r'的?(?:一个|个|一条|条)?(?:提醒|闹钟)', tail):
        return ('闹钟' if '闹钟' in tail else '定时提醒'), when
    cue = re.match(r'^(?:提醒|提示|通知)我(?:一下)?[，, ]*', tail)
    if cue:
        tail = tail[cue.end():]
    if not when and (leading or cue or DATE_WORD.search(body) or memo._TIME.search(body) or _DURATION.search(body)):
        return
    if not add and not (when and (leading or cue)):
        return
    if not tail or re.search(r'提醒|闹钟|备忘录|待办|帮我|设置|记一下|能不能|[？?]|^(?:的|吗|可以|一下|我)$', tail):
        return
    return tail, when


def _save(request, text, adding, demo):
    when, task = _appointment(text)
    if task.startswith('提醒我'):
        task = task[3:].lstrip(_SEPARATORS)
        if not when:
            when, task = _appointment(task)
        if not when:
            return _reply('想在什么时候提醒你？可以说“明天下午三点提醒我交报告”。')
    elif not adding:
        return None
    if not task:
        return _reply('想记下什么？比如“帮我记一下，整理演示材料”。')
    return save_task(request, task, when, demo)


def save_task(request, task, when, demo):
    request('add', task=task, remind_at=when)
    answer = '已记入备忘录。\n\n- ' + _plain(task)
    if when:
        stamp = datetime.fromisoformat(when).strftime('%m 月 %d 日 %H:%M')
        answer += f'\n\n提醒时间为 **{stamp}**（北京时间）。'
        answer += '演示模式仅保存时间，不会响铃。' if demo else '已写入松果 CAM，请保持艾米运行。'
    return _reply(answer, True)


def _pending(request):
    notes = request('snapshot')['notes']
    return [note for note in notes if note['status'] == 'pending']


def _summary(request):
    report = request('snapshot')['report']
    parts = ['**今日工作总结**', report['summary']]
    for key, title in [('completed_titles', '今天完成'), ('pending_titles', '今天到期')]:
        if report[key]:
            parts.append('**' + title + '**\n\n' +
                         '\n'.join('- ' + _plain(task) for task in report[key]))
    return _reply('\n\n'.join(parts), True)


def chat(directory, text: str, *, demo=True) -> dict:
    """Accept a local directory or an injected request(action, **kwargs)."""
    def request(action, **kwargs):
        if callable(directory):
            return directory(action, **kwargs)
        return desktop_api.handle(directory, dict(action=action, **kwargs))

    text = re.sub(r'^(?:你好[，, ]*)?艾米[，, ]*', '', text.lstrip(_SEPARATORS).rstrip(_TRIM))
    text = re.sub(r'^请?\s*(?:帮我|给我|替我)?\s*', '', text)
    try:
        explicit = explicit_add(text)
        if explicit:
            return save_task(request, *explicit, demo)
        if text.startswith('补记成果'):
            task = text[4:].lstrip(_SEPARATORS)
            if not task:
                return _reply('想补记哪项成果？比如“补记成果，录制演示视频”。')
            request('log_work', task=task)
            return _reply('今天的完成清单里已经加上了这项工作。\n\n- ' + _plain(task), True)
        alarm = _ALARM.fullmatch(text)
        if alarm:
            when, rest = _appointment(alarm[1].strip())
            if not when or rest:
                return _reply('想在什么时候响铃？可以说“设置明天早上八点的闹钟”。')
            return _save(request, alarm[1].strip() + '闹钟', True, demo)
        add = _ADD.match(text)
        if add or '提醒我' in text:
            answer = _save(request, text[add.end():].lstrip(_SEPARATORS) if add else text, bool(add), demo)
            if answer:
                return answer
        done = _DONE.fullmatch(text) or _COMPLETE.fullmatch(text)
        if done:
            index = memo._number(done.group(1)) - 1
            pending = _pending(request)
            if not 0 <= index < len(pending):
                return _reply('待办中找不到这一条。可以先说“查看备忘录”。', True)
            item = pending[index]
            request('done', id=item['id'])
            return _reply('已标记完成。\n\n- ' + _plain(item['text']), True)
        if re.search('删除|清空|移除', text) and re.search('备忘|待办|任务|第.+条', text):
            return _reply('请在备忘录里选中要删除的条目，再确认删除。', True)
        if re.search('总结|复盘|日报|今天.*(?:做了|完成了)', text):
            return _summary(request)
        if re.search('备忘录|待办|有什么安排|还有什么事|看看提醒', text):
            pending = _pending(request)
            if not pending:
                return _reply('目前没有待办。可以说“帮我记一下，整理资料”。', True)
            rows = []
            for i, item in enumerate(pending[:8], 1):
                stamp = item.get('remind_at')
                when = f"（{stamp[5:16].replace('T', ' ')}）" if stamp else ''
                rows.append(f"{i}. {_plain(item['text'])}{when}")
            return _reply(f'还有 **{len(pending)} 项待办**。\n\n' + '\n'.join(rows), True)
    except ValueError as exc:
        return _reply(str(exc))
    if text.lower() in ('', '你好', '您好', '嗨', 'hi', 'hello', '在吗', '你是谁', '早上好'):
        return _reply('你好，我是艾米，你的办公助手。今天有什么想记下来的吗？')
    if text in ('谢谢', '谢谢你', '好的', '辛苦了'):
        return _reply('不客气，随时找我。')
    if re.search('几点|什么时间|几月几号|今天几号', text):
        return _reply(datetime.now(memo.TZ).strftime('现在是北京时间 **%m 月 %d 日 %H:%M**。'))
    intro = '这里是本地演示。' if demo else '电脑端当前使用本地指令。'
    return _reply(intro + '我可以帮你管理备忘录、整理今天的工作。你可以试试下面几句话。\n\n'
                  '- 帮我记一下，明天下午三点开会\n- 查看备忘录\n- 总结今天的工作')
