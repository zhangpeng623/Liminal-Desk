"""Windows companion for Liminal Desk. Data stays in memory on the PC."""
from datetime import datetime, timedelta, timezone
from functools import partial
import queue
import threading
import tkinter as tk
from tkinter import font, messagebox, simpledialog, ttk


TZ = timezone(timedelta(hours=8))
INK, SUB, LINE = '#202120', '#666965', '#e7e8e6'
WHITE, SIDEBAR, HOVER = '#ffffff', '#f7f7f6', '#edeeec'
GREEN, RED = '#167657', '#b4382e'
PAGES = ('备忘录', '今日总结', '隐私与权限')


def reminder(value, now):
    value = value.strip()
    if not value:
        return None
    try:
        when = datetime.strptime(value, '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
    except ValueError:
        raise ValueError('请按 2027-01-15 09:30 的格式填写北京时间')
    if when <= now:
        raise ValueError('请选择未来的提醒时间')
    return when.isoformat()


def select_notes(notes, status, query):
    query = query.strip().casefold()
    return [n for n in notes if n['status'] != 'cancelled'
            and (status == 'all' or n['status'] == status)
            and query in n['text'].casefold()]


def report_groups(report, masked):
    for key, label in (('completed_titles', '今天完成'), ('pending_titles', '今天待办')):
        titles = report[key]
        if titles:
            yield label, (['内容已隐藏'] if masked else titles)


def report_text(report, masked):
    lines = [report['date'] + '  今日总结', report['summary']]
    for label, titles in report_groups(report, masked):
        lines += ['', label] + ['· ' + title for title in titles]
    return '\n'.join(lines)


def _worker(session, commands, result):
    # FIFO makes a pause take effect after any in-flight operation. A stale
    # request can never reconnect the session after a disconnect.
    while True:
        version, action, args = commands.get()
        if action == 'close':
            session.close()
            return
        try:
            if action == 'disconnect':
                session.disconnect()
                data = None
            else:
                data = session.request(action, **args)
        except ValueError as exc:
            result.put((version, action, None, str(exc)))
        except Exception:
            result.put((version, action, None, '同步失败，请检查连接后刷新'))
        else:
            result.put((version, action, data, ''))


def face(size=14, bold=False):
    return ('Microsoft YaHei UI', -size, 'bold' if bold else 'normal')


def panel(parent, **kwargs):
    kwargs.setdefault('bg', parent['bg'])
    return tk.Frame(parent, **kwargs)


def label(parent, text, size=14, color=INK, bold=False, **kwargs):
    return tk.Label(parent, text=text, fg=color, bg=parent['bg'], font=face(size, bold),
                    justify='left', anchor='w', bd=0, padx=0, pady=0, **kwargs)


def rule(parent):
    panel(parent, bg=LINE, height=1).pack(fill='x')


def rounded(canvas, w, h, fill, r=9, offset=0):
    x, y = w-offset-1, h-offset-1
    canvas.create_polygon(offset+r, offset, x-r, offset, x, offset, x, offset+r,
                          x, y-r, x, y, x-r, y, offset+r, y, offset, y,
                          offset, y-r, offset, offset+r, offset, offset,
                          smooth=True, fill=fill, splinesteps=24)


class Button(tk.Canvas):
    """Small fluent-icon button, with hover and keyboard focus."""
    def __init__(self, parent, text, command, icon='', *, width=None, height=34,
                 color=INK, fill=None, hover=HOVER, left=False, bold=False):
        f = font.Font(root=parent, font=face(14, bold))
        natural = f.measure(text) + (25 if icon and text else 17 if icon else 0)
        super().__init__(parent, width=width or natural+22, height=height,
                         bg=parent['bg'], highlightthickness=0, bd=0,
                         takefocus=1, cursor='hand2')
        self.command = command
        self._over = False
        self._focused = False

        def draw(event=None):
            if event:
                if event.type in (tk.EventType.Enter, tk.EventType.Leave):
                    self._over = event.type == tk.EventType.Enter
                if event.type in (tk.EventType.FocusIn, tk.EventType.FocusOut):
                    self._focused = event.type == tk.EventType.FocusIn
            w, h = self.winfo_width(), self.winfo_height()
            self.delete('all')
            if self._focused:
                rounded(self, w, h, SUB)
            rounded(self, w, h, hover if self._over else fill or self['bg'],
                    offset=2 if self._focused else 0)
            x = 14 if left else (w-natural)//2
            if icon:
                self.create_text(x+8, h//2, text=icon, fill=color,
                                 font=('Segoe MDL2 Assets', -16))
                x += 25
            if text:
                self.create_text(x, h//2-1, text=text, anchor='w', fill=color, font=f)

        for event in ('<Enter>', '<Leave>', '<FocusIn>', '<FocusOut>', '<Configure>'):
            self.bind(event, draw)
        self.bind('<ButtonRelease-1>', lambda e: self.command()
                  if 0 <= e.x < self.winfo_width() and 0 <= e.y < self.winfo_height() else None)
        for key in ('<Return>', '<space>'):
            self.bind(key, lambda e: self.command())


class Field(tk.Entry):
    def __init__(self, parent, variable, hint):
        super().__init__(parent, textvariable=variable, font=face(14), fg=INK, bg=parent['bg'],
                         relief='flat', bd=0, highlightthickness=0, insertbackground=INK,
                         selectbackground='#d3e8f9', selectforeground=INK, width=10)
        placeholder = label(self, hint, color='#797b79')
        placeholder.bind('<Button-1>', lambda e: self.focus_set())

        def show(*_):
            if self.get() or self.focus_get() == self:
                placeholder.place_forget()
            else:
                placeholder.place(x=1, rely=0.5, anchor='w')

        callback = variable.trace_add('write', show)
        self.bind('<Destroy>', lambda e: variable.trace_remove('write', callback))
        self.bind('<FocusIn>', show)
        self.bind('<FocusOut>', show)
        show()


class Desktop:
    def __init__(self, root, session):
        self.root, self.session = root, session
        root.title('艾米  ·  Liminal Desk')
        root.configure(bg=WHITE)
        root.geometry('1000x710')
        root.minsize(800, 570)
        self.commands, self.result = queue.SimpleQueue(), queue.SimpleQueue()
        self.worker = threading.Thread(target=_worker, args=(session, self.commands, self.result), daemon=True)
        self.worker.start()
        self.version = 0
        self.data = None
        self.paused = False
        self.masked = getattr(session, 'start_masked', False)
        self.busy = None
        self.submitted = None
        self.page = 0
        self.status = 'pending'
        self.query, self.task, self.when = [tk.StringVar(root) for _ in range(3)]
        self.search_event = None
        self.side = panel(root, width=206, bg=SIDEBAR)
        self.side.pack(side='left', fill='y')
        self.side.pack_propagate(False)
        panel(root, width=1, bg=LINE).pack(side='left', fill='y')
        main = panel(root)
        main.pack(expand=True, fill='both', padx=34, pady=(26, 20))

        brand = panel(self.side)
        brand.pack(fill='x', padx=22, pady=(28, 30))
        logo = tk.Canvas(brand, width=34, height=34, bg=SIDEBAR, highlightthickness=0)
        logo.pack(side='left', padx=(0, 10))
        rounded(logo, 34, 34, INK)
        for i, h in enumerate([4, 10, 6, 13, 4]):
            x = 9+i*4
            logo.create_line(x, 17-h/2, x, 17+h/2, width=2, capstyle='round', fill=WHITE)
        label(brand, 'Liminal Desk', 17, bold=True).pack(side='left')
        self.nav = panel(self.side)
        self.nav.pack(fill='x', padx=11)
        self.device = panel(self.side)
        self.device.pack(side='bottom', fill='x', padx=14, pady=18)
        self.title = panel(main)
        self.title.pack(fill='x')
        self.feedback = label(main, '', 12, color=SUB)
        self.feedback.pack(fill='x', pady=(7, 8))
        self.tools = panel(main)
        self.tools.pack(fill='x')
        self.footer = panel(main)
        self.footer.pack(side='bottom', fill='x')
        self.canvas = tk.Canvas(main, bg=WHITE, highlightthickness=0)
        self.scroll = ttk.Scrollbar(main, command=self.canvas.yview)
        self.canvas.pack(fill='both', expand=True)
        self.body = panel(self.canvas)
        window = self.canvas.create_window(0, 0, anchor='nw', window=self.body)
        self.canvas.configure(yscrollcommand=self._scroll)
        self.canvas.bind('<Configure>', lambda e: self.canvas.itemconfigure(window, width=e.width))
        self.body.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        root.bind('<MouseWheel>', self._wheel)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.query.trace_add('write', self._search)
        self.render()
        self.request('snapshot')
        self.poll_id = root.after(80, self._poll)
        self.refresh_id = root.after(20000, self._refresh)

    def _wheel(self, event):
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta / 120), 'units')

    def _scroll(self, first, last):
        self.scroll.set(first, last)
        if float(first) <= 0 and float(last) >= 1:
            self.scroll.pack_forget()
        elif not self.scroll.winfo_manager():
            self.scroll.pack(side='right', fill='y', before=self.canvas)

    def _refresh(self):
        if not self.busy and not self.paused:
            self.request('snapshot', automatic=True)
        self.refresh_id = self.root.after(20000, self._refresh)

    def request(self, action, automatic=False, **kwargs):
        if self.paused and action != 'disconnect':
            return
        if self.busy:
            self.notify('正在同步，请稍后再试')
            return
        self.busy = action
        if not automatic:
            self.notify('正在断开…' if action == 'disconnect' else '正在同步…')
        if action == 'add':
            self.submitted = (self.task.get(), self.when.get())
        self.commands.put((self.version, action, kwargs))

    def _poll(self):
        while not self.result.empty():
            version, action, data, error = self.result.get_nowait()
            if version != self.version:
                continue
            self.busy = None
            submitted = self.submitted
            self.submitted = None
            if self.paused:
                self.notify(error or '已断开连接', bool(error))
                continue
            if error:
                self.notify(error, True)
                if action == 'snapshot':
                    self.data = None
                    if getattr(self.session, 'start_masked', False):
                        self.masked = True
                    self.render()
                continue
            changed = not self.data or any(
                data.get(k) != self.data.get(k)
                for k in (('notes',), ('report', 'privacy'), ('privacy', 'apps_enabled'))[self.page])
            self.data = data
            if action == 'add':
                if (self.task.get(), self.when.get()) == submitted:
                    self.task.set('')
                    self.when.set('')
                self.status = 'pending'
                self.query.set('')
                self.canvas.yview_moveto(0)
            if changed and self.page == 0 and action == 'snapshot' and self.footer.winfo_children():
                self._list()  # Keep the user's draft, focus and insertion point.
            elif changed or action != 'snapshot':
                self.render()
            if getattr(self.session, 'preview', False):
                self.notify('离线体验  ·  示例数据随窗口关闭清除，不会同步或触发真实提醒')
            else:
                self.notify('已同步  ·  ' + datetime.now().strftime('%H:%M'))
        self.poll_id = self.root.after(80, self._poll)

    def notify(self, text, error=False):
        self.feedback.configure(text=text, fg=RED if error else SUB, wraplength=max(490, self.title.winfo_width()))

    def pause(self):
        if self.paused:
            if self.busy:
                return
            self.paused = False
            self.render()
            self.request('snapshot')
            return
        self.paused = self.masked = True
        self.data = self.submitted = self.busy = None
        self.version += 1
        self.task.set('')
        self.when.set('')
        self.query.set('')
        self.render()
        self.request('disconnect')

    def close(self):
        for event in (self.poll_id, self.refresh_id, self.search_event):
            if event:
                self.root.after_cancel(event)
        self.commands.put((self.version, 'close', {}))
        self.root.destroy()

    def mask(self):
        self.masked = not self.masked
        self.query.set('')
        self.render()

    def navigate(self, page):
        self.page = page
        self.canvas.yview_moveto(0)
        self.render()

    @staticmethod
    def _clear(*frames):
        for frame in frames:
            for child in frame.winfo_children():
                child.destroy()

    def render(self):
        self._clear(self.nav, self.device, self.title, self.tools, self.footer, self.body)
        for empty in (self.tools, self.footer):
            empty.configure(height=1)
        for index, (text, icon) in enumerate(zip(PAGES, ('\ue70b', '\ue9d2', '\ue72e'))):
            active = index == self.page
            Button(self.nav, text, partial(self.navigate, index), icon, height=41, left=True,
                   fill='#e6e7e5' if active else SIDEBAR, bold=active).pack(fill='x', pady=2)
        rule(self.device)
        state = '已暂停' if self.paused else '在线' if self.data else '未连接'
        if getattr(self.session, 'preview', False):
            state = '体验已暂停' if self.paused else '离线体验'
        label(self.device, '●   松果 CAM  ·  ' + state, 13, GREEN if self.data else SUB).pack(
            anchor='w', padx=14, pady=(17, 5))
        Button(self.device, '恢复连接' if self.paused else '暂停连接', self.pause,
               '\ue768' if self.paused else '\ue769', left=True).pack(fill='x')
        label(self.title, PAGES[self.page], 24, bold=True).pack(side='left')
        if not self.paused:
            Button(self.title, '刷新', lambda: self.request('snapshot'), '\ue72c').pack(side='right')
            if self.data:
                Button(self.title, '显示内容' if self.masked else '隐藏内容', self.mask,
                       '\ue7b3' if self.masked else '\ued1a',
                       fill=INK if self.masked else WHITE, color=WHITE if self.masked else INK,
                       hover='#383a38' if self.masked else HOVER).pack(side='right')
        if not self.data:
            if self.paused:
                self._empty('连接已暂停', '电脑已清除本次显示的记录，松果 CAM 仍可独立工作。')
            else:
                self._empty('等待松果 CAM', '请确认设备已开机，电脑和设备在同一网络。连接会自动重试。')
            return
        (self._memos, self._report, self._privacy)[self.page]()

    def _empty(self, title, text):
        label(self.body, title, 18, bold=True).pack(pady=(80, 9))
        label(self.body, text, color=SUB, wraplength=420).pack()

    def _memos(self):
        filters = panel(self.tools)
        filters.pack(fill='x', pady=(4, 13))
        for name, status in [('待办', 'pending'), ('已完成', 'done'), ('全部', 'all')]:
            active = status == self.status
            Button(filters, name, partial(self._filter, status),
                   fill=INK if active else WHITE, hover='#383a38' if active else HOVER,
                   color=WHITE if active else SUB).pack(side='left', padx=(0, 3))
        if not self.masked:
            search = panel(filters, bg=SIDEBAR)
            search.pack(side='right')
            tk.Label(search, text='\ue721', bg=SIDEBAR, fg=SUB,
                     font=('Segoe MDL2 Assets', -14)).pack(side='left', padx=7)
            Field(search, self.query, '搜索备忘录').pack(side='left', pady=7, padx=(1, 12))
            self._composer()
        rule(self.tools)
        self._list()

    def _filter(self, status):
        self.status = status
        self.canvas.yview_moveto(0)
        self.render()

    def _search(self, *_):
        if self.search_event:
            self.root.after_cancel(self.search_event)
        self.search_event = self.root.after(160, self._update_search)

    def _update_search(self):
        self.search_event = None
        if self.page == 0 and self.data:
            self.canvas.yview_moveto(0)
            self._list()

    def _list(self):
        self._clear(self.body)
        notes = select_notes(self.data['notes'], self.status, self.query.get())
        if self.masked:
            self._empty('备忘录已隐藏', '点击右上角「显示内容」查看和编辑备忘录。')
            return
        if not notes:
            self._empty('没有匹配的备忘录' if self.query.get() else '这里还没有记录',
                        '试试其他关键词' if self.query.get() else '在下方输入备忘录，或请艾米帮你记下。')
        for item in notes:
            row = panel(self.body)
            row.pack(fill='x', pady=12)
            active = item['status'] == 'pending'
            if not self.masked:
                if active:
                    Button(row, '', partial(self._done, item), '\uecca', color=SUB,
                           width=30).pack(side='left', padx=(0, 8))
                Button(row, '', partial(self._delete, item), '\ue74d', color=SUB,
                       width=34).pack(side='right', padx=(6, 0))
                if active and item.get('repeat', 'none') == 'none':
                    Button(row, '稍后 10 分钟', partial(self.request, 'snooze', id=item['id'], minutes=10),
                           color=SUB).pack(side='right')
            content = panel(row)
            content.pack(fill='x', expand=True, side='left')
            self._paragraph(content, '内容已隐藏' if self.masked else item['text'],
                            size=15, color=INK if active else SUB)
            parts = []
            if not active:
                parts.append('已完成' if item['status'] == 'done' else '已过期')
            if item.get('kind') == 'timer':
                parts.append('倒计时')
            if item.get('remind_at'):
                parts.append(('已提醒 ' if item.get('fired_at') else '提醒 ') +
                             item['remind_at'][:16].replace('T', ' '))
            if item.get('repeat', 'none') != 'none':
                parts.append('重复')
            if parts:
                label(content, '  ·  '.join(parts), 12, SUB).pack(anchor='w', pady=(5, 0))
            rule(self.body)

    @staticmethod
    def _paragraph(parent, text, size=14, color=INK):
        widget = label(parent, text, size, color, wraplength=300)
        widget.pack(fill='x')
        widget.bind('<Configure>', lambda e: widget.configure(wraplength=e.width-4)
                    if e.width > 15 and int(widget['wraplength']) != e.width-4 else None)

    def _done(self, note):
        message = '完成后将停止重复提醒，确定完成整条备忘录吗？' if note.get('repeat', 'none') != 'none' else '将这条备忘录标记为完成吗？'
        if messagebox.askyesno('完成备忘录', message, parent=self.root):
            self.request('done', id=note['id'])

    def _delete(self, note):
        if messagebox.askyesno('删除备忘录', '从松果 CAM 永久删除此条备忘录和提醒？此操作不可撤销。',
                               parent=self.root, default='no'):
            self.request('delete', id=note['id'])

    def _composer(self):
        box = tk.Canvas(self.footer, height=105, bg=WHITE, highlightthickness=0)
        box.pack(fill='x', pady=(15, 0))

        def draw(e):
            box.delete('all')
            rounded(box, e.width, e.height, '#d5d7d4', 18)
            rounded(box, e.width, e.height, WHITE, 18, 1)

        box.bind('<Configure>', draw)
        field = Field(box, self.task, '记一条备忘录，按 Enter 保存')
        field.place(x=18, y=16, relwidth=1, width=-36)
        timing = panel(box)
        timing.place(x=18, rely=1, y=-29, anchor='w')
        label(timing, '提醒时间（北京时间）', 12, SUB).pack(side='left')
        time_field = Field(timing, self.when, '可选  YYYY-MM-DD HH:MM')
        time_field.configure(width=27)
        time_field.pack(side='left', padx=6)
        for entry in (field, time_field):
            entry.bind('<Return>', lambda e: self._add())
        Button(box, '保存', self._add, '\ue710', fill=INK, color=WHITE,
               hover='#383a38').place(relx=1, rely=1, x=-12, y=-12, anchor='se')

    def _add(self):
        task = self.task.get().strip()
        if not 1 <= len(task) <= 100:
            self.notify('请输入 1 到 100 个字', True)
            return
        try:
            when = reminder(self.when.get(), datetime.now(TZ))
        except ValueError as exc:
            self.notify(str(exc), True)
            return
        self.request('add', task=task, remind_at=when)

    def _report(self):
        report = self.data['report']
        label(self.tools, report['date'] + '  ·  北京时间', 13, SUB).pack(side='left')
        Button(self.tools, '复制总结', self._copy, '\ue8c8').pack(side='right')
        if not self.masked:
            Button(self.tools, '补记成果', self._log_work, '\ue710',
                   fill=INK, color=WHITE, hover='#383a38').pack(side='right', padx=8)
        metrics = panel(self.body, bg=SIDEBAR)
        metrics.pack(fill='x', pady=16)
        for name, key in [('今日新增', 'created'), ('今日完成', 'completed'),
                          ('今日待办', 'pending_today'), ('全部待办', 'pending')]:
            cell = panel(metrics)
            cell.pack(side='left', fill='x', expand=True, padx=16, pady=17)
            label(cell, name, 13, SUB).pack(anchor='w')
            label(cell, str(report[key]), 24, bold=True).pack(anchor='w')
        self._paragraph(self.body, report['summary'], 15)
        for name, titles in report_groups(report, self.masked):
            label(self.body, name, 16, bold=True).pack(anchor='w', pady=(23, 9))
            rule(self.body)
            for title in titles:
                row = panel(self.body)
                row.pack(fill='x', pady=5)
                self._paragraph(row, '·  ' + title)
        label(self.body, '统计来自设备备忘录，不含倒计时。今日待办仅统计今天到期的事项。', 12,
              SUB, wraplength=480).pack(anchor='w', pady=(22, 7))
        if not self.data['privacy']['stats_enabled']:
            Button(self.body, '在隐私设置中开启在座与动作统计', partial(self.navigate, 2),
                   '\ue72e', fill=SIDEBAR).pack(anchor='w')

    def _log_work(self):
        task = simpledialog.askstring('补记成果', '今天还完成了什么？将保存为已完成的备忘录。', parent=self.root)
        if task is not None:
            if not 1 <= len(task.strip()) <= 100:
                self.notify('请输入 1 到 100 个字', True)
                return
            self.request('log_work', task=task.strip())

    def _copy(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(report_text(self.data['report'], self.masked))
        self.notify('已复制到系统剪贴板')

    def _privacy(self):
        privacy = self.data['privacy']
        for title, detail, on, callback in (
            ('隐藏电脑端内容', '本次运行期间隐藏任务名称，连接仍保留。', self.masked, self.mask),
            ('在座与动作统计', '设备汇总在座时间、饮水动作与坐姿提醒。关闭会清除统计。', privacy['stats_enabled'],
             partial(self._stats, not privacy['stats_enabled'])),
            ('允许艾米打开电脑应用', '仅限预设应用，断开后权限自动关闭。', self.data.get('apps_enabled', False),
             partial(self.request, 'apps', enabled=not self.data.get('apps_enabled', False))),
        ):
            row = panel(self.body)
            row.pack(fill='x', pady=16)
            Button(row, '已开启' if on else '已关闭', callback, color=WHITE if on else SUB,
                   fill=GREEN if on else HOVER, hover='#115f46' if on else LINE).pack(side='right')
            label(row, title, 15, bold=True).pack(anchor='w')
            label(row, detail, 13, SUB, wraplength=390).pack(anchor='w', pady=(6, 0))
            rule(self.body)
        info = panel(self.body)
        info.pack(fill='x', pady=18)
        self._paragraph(info, '语音对话和朗读备忘录会使用云端服务。', 13, SUB)
        actions = panel(self.body)
        actions.pack(fill='x')
        Button(actions, '清除在座与动作统计', self._clear_stats, '\ue74d',
               fill='#fff4f2', color=RED, hover='#ffe7e2').pack(side='left')
        Button(actions, '清理旧语音缓存', self._clear_cache, '\ue74d',
               fill='#fff4f2', color=RED, hover='#ffe7e2').pack(side='left', padx=10)

    def _stats(self, enabled):
        if enabled or messagebox.askyesno('关闭统计', '关闭后会清除在座与动作统计，确定继续？',
                                           parent=self.root, default='no'):
            self.request('privacy', stats_enabled=enabled)

    def _clear_cache(self):
        if messagebox.askyesno('清理旧语音缓存', '清理设备上的旧动态语音缓存？备忘录仍保留。',
                               parent=self.root, default='no'):
            self.request('clear_cache')

    def _clear_stats(self):
        if messagebox.askyesno('清除统计', '清除松果 CAM 的在座与动作统计？备忘录仍保留。',
                               parent=self.root, default='no'):
            self.request('clear_stats')


def run(host):
    if __package__:
        from .pc_sync import DesktopSession
    else:
        from pc_sync import DesktopSession
    root = tk.Tk()
    Desktop(root, DesktopSession(host))
    root.mainloop()
