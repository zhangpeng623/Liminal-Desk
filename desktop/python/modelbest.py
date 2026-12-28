"""One model turn, at most one validated action. Tool results stay on the PC."""
import http.client
import json
import re
import ssl
import socket
from collections import OrderedDict

if __package__:
    from . import assistant
else:
    import assistant

MODEL = 'MiniCPM5-2B'
DESCRIPTIONS = {
    'add_memo': '用户明确要求记下备忘录，含定时提醒。按原话执行。',
    'set_alarm': '用户明确要求设置闹钟。按原话提取北京时间。',
    'list_memos': '查看待办或备忘录。',
    'daily_summary': '基于本地数据总结今日工作。',
    'complete_memo': '按用户明确给出的待办序号标记完成。',
    'log_work': '用户要求补记已完成的成果。',
}
FIELDS = {
    'task': dict(type='string',description='从本条原话逐字摘录要做的事，不含时间和提醒指令。纯闹钟可省略。'),
    'when': dict(type='string',description='原话中的完整时间，如明天早上8点、半小时后。不自行推算。无时间省略。'),
}
TOOLS = [dict(type='function', function=dict(name=name, description=desc,
         parameters=dict(type='object', properties=FIELDS if name in ('add_memo','set_alarm') else {},
                         additionalProperties=False)))
         for name, desc in DESCRIPTIONS.items()]
SYSTEM = ('你叫艾米，是中文办公助手。日常问题简洁直接回答。仅在用户本条消息明确要求时调用一个工具，'
          '提醒、提示、到点叫我、别让我忘了等都是设置提醒。用add_memo，按原文提取task和when，不管语序。'
          '如“明天早上8点提示我做早餐”应调用add_memo，task为做早餐，when为明天早上8点。'
          '“能帮我设置明天早上八点的提醒吗”是明确请求，明天早上八点是完整时间，调用set_alarm，when填明天早上八点。'
          '只给时间的定时提醒、闹钟或叫醒用set_alarm。添加备忘录无需时间。其他工具参数为空对象。缺少信息先追问。禁止声称已经执行操作或访问了用户记录。'
          '不能控制电脑、操作文件、删除数据。没有实时天气接口，询问天气时不要编造实况。')


class ModelError(Exception):
    pass


def status_error(status):
    hint = {401:'密钥无效，请重新配置', 403:'请检查模型访问权限', 402:'请检查比赛额度',
            429:'请检查额度或稍后重试', 404:'请确认账号已开放 MiniCPM5-2B',
            400:'请检查账号可用模型是否包含 MiniCPM5-2B'}.get(status, '请稍后重试')
    return f'面壁接口返回 {status}，{hint}。'


def post(key, payload):
    conn = http.client.HTTPSConnection('api.modelbest.cn', timeout=14)
    try:
        conn.request('POST', '/v1/chat/completions', json.dumps(payload).encode(),
                     {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            return response.status, None
        return 200, json.loads(response.read(1048576))['choices'][0]['message']
    finally:
        conn.close()


def decode_message(message):
    calls = message.get('tool_calls') or []
    content = (message.get('content') or '').strip()
    if calls:
        if len(calls) != 1:
            raise ModelError('一次只执行一件事，请分开说。本次未执行。')
        fn = calls[0]['function']
        args = fn.get('arguments')
        if args is None or (isinstance(args, str) and not args.strip()):
            args = {}
        elif isinstance(args, str):
            args = json.loads(args)
        return fn['name'], args, None
    if content.startswith('{') and '"tool"' in content:
        obj = json.loads(content)
        return obj.pop('tool'), obj, None
    if not content:
        raise ValueError('empty model response')
    return None, None, content


_CUE = re.compile(r'提醒|提示|通知|叫我|喊我|叫醒|闹钟|叮嘱|记得叫|别忘了|别让我忘|给我提个醒|跟我说一声')
_NEGATIVE = re.compile(r'取消|删除|假如|如果|怎么|如何|例如|假设|是否|或者|还是|能不能不|有没有|为什么|为什么要|提醒过|设过|设置了|设了|提醒了吗')
_DATE = assistant.DATE_WORD
_NOT_REQUEST = re.compile(r'不要|不用|不必|别(?:再|给我|帮我)?(?:提醒|提示|叫|设|记|通知)|不想|无需|不需要')


def reminder(name, args, text, request):
    # The model can extract in either order. Only the actual utterance supplies
    # the clock and date, so a fabricated timestamp cannot schedule a task.
    raw = text.strip(assistant._TRIM)
    if re.fullmatch(r'(?:请)?(?:帮我|给我)?(?:添加|新建|新增)(?:一条|一个|条|个)?(?:备忘录|待办)', raw):
        return assistant._reply('想记下什么？可以直接说“帮我记一下取快递”。')
    cue = _CUE.search(raw)
    if not cue and not re.search(r'记下|记一下|记住|记一条|记录|备忘|待办|加个提醒|定个闹|提个醒|敲我|喊一声|叫一下我|帮我记|记到|记进',raw):
        return assistant._reply('你想把这件事记到备忘录里吗？')
    if re.search(r'每天|每周|工作日|每隔|左右|大概|差不多|下个月|下月|下下周',raw):
        return assistant._reply('请指定一个明确的单次提醒时间。重复提醒请在 CAM 上设置。')
    clocks = list(assistant.memo._TIME.finditer(raw))
    dates = list(_DATE.finditer(raw))
    durations = list(assistant._DURATION.finditer(raw))
    if len(clocks)+len(durations)>1 or len(dates)>1 or (dates and durations):
        return assistant._reply('我看到了多个时间。你希望按哪个时间提醒？')
    explicit = assistant.explicit_add(raw)
    if explicit and (explicit[0] == '定时提醒' or not args.get('task')):
        return assistant.save_task(request, *explicit, False)
    when = None
    rest = raw
    if clocks:
        stamp = clocks[0]
        day = dates[0].group().strip() if dates else ''
        when = assistant.memo.parse_time(day+stamp.group())
        rest = _DATE.sub('',raw[:stamp.start()]+raw[stamp.end():],count=1)
    elif durations:
        when,_ = assistant._appointment(durations[0].group())
        rest = assistant._DURATION.sub('',raw,count=1)
    elif cue or name=='set_alarm' or args.get('when'):
        return assistant._reply('你希望几点提醒？请把时间和事项一起告诉我。')
    task = args.get('task','').strip(assistant._TRIM)
    pure_alarm = bool(re.search(r'闹钟|叫醒|起床',raw))
    if task and task not in raw and not (pure_alarm and task=='闹钟'):
        raise ModelError('没能核对提醒内容，请再说一次时间和要做的事。')
    task = re.sub(r'^(?:提醒|提示|通知|叮嘱|喊|叫)(?:一下)?我(?:一下|一声)?[，, ]*','',task)
    if not task or task not in rest or _CUE.search(task):
        # Older tool responses can omit parameters altogether.
        rest = re.sub(r'^(?:你好)?(?:艾米)?[，, ]*(?:麻烦你?|请你?)?(?:帮我|给我|替我)?(?:在|到)?', '', rest)
        rest = assistant._ADD.sub('',rest).strip(assistant._TRIM)
        task = _CUE.sub('',rest).strip(assistant._TRIM)
        task = re.sub(r'(?:这件事)?[，, ]*(?:一下|一声)$','',task)
        task = re.sub(r'^(?:一下|一声|我|到点|记得|要|在|，|,|\s)+','',task)
        if pure_alarm and (not task or re.fullmatch(r'(?:设置?|定|添加|新建)?(?:一个|个)?的?',task)):
            task='闹钟'
    task = task.removesuffix('这件事').strip(assistant._TRIM)
    if not task or task in ('我','一下','提醒','事情'):
        return assistant._reply('到时要提醒你做什么？')
    return assistant.save_task(request, task, when, False)


def local_tool(name, args, text, request):
    if (not isinstance(name,str) or name not in DESCRIPTIONS or not isinstance(args,dict)
            or (args and name not in ('set_alarm','add_memo')) or args.keys()-FIELDS.keys()
            or any(not isinstance(value,str) for value in args.values())):
        raise ModelError('模型返回了未知操作或额外参数，本次未执行。')
    if _NOT_REQUEST.search(text):
        return assistant._reply('没有新增或修改提醒。')
    if name == 'daily_summary':
        return assistant.chat(request, '总结今天的工作', demo=False)
    if name == 'list_memos':
        return assistant.chat(request, '查看备忘录', demo=False)
    refusal = assistant._reply('没有执行操作。请明确要记录的内容或时间，例如“帮我记一下，整理材料”或“设置明天8点闹钟”。')
    if _NEGATIVE.search(text):
        return refusal
    if name in ('add_memo','set_alarm'):
        if name=='add_memo' and '闹钟' in text and not args:
            return refusal
        try:
            return reminder(name,args,text,request)
        except ValueError as exc:
            return assistant._reply(str(exc))
    allowed = {'complete_memo':'done','log_work':'log_work'}
    def checked(action, **params):
        if action == 'snapshot' and name == 'complete_memo':
            return request(action)
        if action != allowed[name]:
            raise ValueError('操作与原话不一致，未写入。请再说一次。')
        return request(action, **params)
    reply = assistant.chat(checked, text, demo=False)
    if '本地指令' in reply['text']:
        return refusal
    return reply


class MiniCPM:
    def __init__(self):
        self.recent = OrderedDict()
        self.native = True

    def verify(self, key):
        try:
            status, message = post(key, dict(model=MODEL, max_tokens=128, stream=False,
                messages=[dict(role='user',content='你好，请只回复“你好”。')]))
            if status != 200:
                raise ModelError(status_error(status))
            if not (message.get('content') or '').strip():
                raise ModelError('模型没有返回文字，请检查账号的模型权限。')
        except ModelError as exc:
            raise ValueError(str(exc)) from None
        except (ValueError, OSError, http.client.HTTPException, TypeError, KeyError, IndexError, AttributeError, RecursionError):
            raise ValueError('无法验证 MiniCPM，请检查网络与模型响应。') from None
        self.native = True
        self.recent.clear()

    def _predict(self, key, thread, text):
        messages = [dict(role='system', content=SYSTEM), *self.recent.get(thread, []),
                    dict(role='user', content=text)]
        payload = dict(model=MODEL, messages=messages, max_tokens=900, stream=False)
        # Only retry prediction. No tool or CAM operation has run yet.
        for attempt in range(2):
            try:
                if self.native:
                    status, message = post(key, dict(payload, tools=TOOLS))
                # Some accounts expose chat completions without native tool calls.
                if not self.native or status in (400, 422):
                    messages[0]['content'] = SYSTEM + ('工具选择时只输出 {"tool":"工具名"}，普通聊天直接回答。工具列表'
                                                + json.dumps(DESCRIPTIONS, ensure_ascii=False))
                    status, message = post(key, payload)
                    if status == 200:
                        self.native = False
                if status in (502,503,504) and not attempt:
                    continue
                if status != 200:
                    raise ModelError(status_error(status)+'本次未执行工具。')
                return decode_message(message), messages
            except ssl.SSLError:
                raise ModelError('无法建立安全连接，请检查系统时间和网络证书。未执行工具。') from None
            except (OSError, http.client.HTTPException) as exc:
                reason = ('请求超时' if isinstance(exc,TimeoutError) else
                          '无法解析面壁服务地址' if isinstance(exc,socket.gaierror) else '网络连接中断')
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
                reason = '模型返回的文字或工具参数格式异常'
        raise ModelError('MiniCPM '+reason+'，已重试一次。未执行工具。')

    def answer(self, key, thread, text, request):
        try:
            (name,args,content), messages = self._predict(key,thread,text)
            if content is None:
                return local_tool(name,args,text,request)
            if re.search(r'已(?:经)?(?:为你|帮你|给你)?(?:成功)?(?:设置|设好|添加|记下|保存|写入|完成|删除|记录|创建|标记)|<tool_call>',content):
                raise ModelError('未收到可验证的工具调用，本次未执行。请再说一次。')
            # The model may reply with prose instead of invoking a tool.
            # Recover only explicit, complete creates from this turn, never history.
            if not (_NEGATIVE.search(text) or _NOT_REQUEST.search(text)):
                try:
                    explicit = assistant.explicit_add(text)
                    if explicit:
                        return assistant.save_task(request, *explicit, False)
                except ValueError as exc:
                    return assistant._reply(str(exc))
            if not re.search(r'备忘|待办|闹钟|提醒|记一下|记下|补记|总结|日报',text):
                self.recent[thread] = messages[1:][-5:] + [dict(role='assistant',content=content)]
                self.recent.move_to_end(thread)
                if len(self.recent) > 16:
                    self.recent.popitem(last=False)
            return assistant._reply(content)
        except ModelError as exc:
            return assistant._reply(str(exc))
