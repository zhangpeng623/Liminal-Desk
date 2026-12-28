import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ArrowLeft, Bell, Check, Circle, CircleCheck, Clock3, NotebookPen, Plus, Search, Trash2, X } from 'lucide-react'
import { Button } from './components/ui/button'
import type { Note, MemoCommand } from './types'
import './memos.css'

interface MemosProps {
  mode: 'demo' | 'online' | 'offline' | 'connecting'
  notes: Note[]
  onBack: () => void
  onAction: (cmd: MemoCommand) => Promise<boolean>
}

const statusLabels = {
  demo: '离线演示',
  online: '松果 CAM · 已同步',
  offline: '设备离线 · 上次同步',
  connecting: '连接中',
}

const filters = [
  ['pending', '待办'],
  ['done', '已完成'],
  ['all', '全部'],
] as const

type Filter = typeof filters[number][0]
type Confirmation = { id: string; action: 'delete' | 'done' }

// datetime-local has no timezone. Match the CAM's calendar even on a travelling PC.
function beijingTime(ms: number) {
  return new Date(ms + 8 * 3_600_000).toISOString().slice(0, 16)
}

function displayReminder(value: string) {
  const instant = Date.parse(value)
  if (!Number.isFinite(instant)) return '提醒时间无效'
  const when = beijingTime(instant)
  const today = beijingTime(Date.now()).slice(0, 10)
  const tomorrow = beijingTime(Date.now() + 86_400_000).slice(0, 10)
  const date = when.slice(0, 10)
  const label = date === today ? '今天' : date === tomorrow ? '明天' : date
  return label + ' ' + when.slice(11)
}

export function Memos({ notes, mode, onBack, onAction }: MemosProps) {
  const [filter, setFilter] = useState<Filter>('pending')
  const [search, setSearch] = useState('')
  const [text, setText] = useState('')
  const [reminder, setReminder] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const input = useRef<HTMLInputElement>(null)
  const readOnly = mode !== 'online' && mode !== 'demo'
  const keyword = search.trim().toLowerCase()
  const matched = notes.filter(note => note.text.toLowerCase().includes(keyword))
  const visible = matched.filter(n => filter === 'all' || n.status === filter)
  const noSnapshot = readOnly && notes.length === 0
  const emptyText = noSnapshot
    ? (mode === 'connecting' ? '正在连接松果 CAM…' : '暂时没有可查看的同步记录')
    : keyword ? '找不到匹配的备忘录'
    : readOnly ? '上次同步的记录中没有此类事项'
    : filter === 'done' ? '还没有完成的事项' : filter === 'pending' ? '暂无待办事项' : '暂无备忘录'

  useEffect(() => {
    setConfirmation(null)
    setError('')
  }, [mode])

  async function submit(command: MemoCommand) {
    if (busy || readOnly) return
    setBusy(true)
    setError('')
    try {
      if (!await onAction(command)) return
      setConfirmation(null)
      if (command.action === 'add') {
        setText('')
        setSearch('')
        setReminder(null)
        setFilter('pending')
        input.current?.focus()
      }
    } catch {
      setError('操作未完成，请稍后重试。')
    } finally {
      setBusy(false)
    }
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const task = text.trim()
    if (!task) return
    if (reminder === null) {
      void submit({ action: 'add', task })
      return
    }
    const when = reminder + '+08:00'
    if (!(Date.parse(when) > Date.now())) {
      setError('请选择未来的提醒时间。')
      return
    }
    void submit({ action: 'add', task, remind_at: when })
  }

  return (
    <section className="amy-memos" aria-label="备忘录" onKeyDown={event => {
      if (event.key === 'Escape') setConfirmation(null)
    }}>
      <header>
        <Button variant="ghost" size="icon" onClick={onBack} aria-label="返回聊天" title="返回聊天">
          <ArrowLeft size={18} />
        </Button>
        <h1>备忘录</h1>
        <span className="memo-connection" role="status" data-mode={mode}>{statusLabels[mode]}</span>
      </header>
      <div className="memo-scroll">
        <div className="memo-sheet">
          {readOnly ? (
            <p className="memo-readonly">当前仅可查看，连接松果 CAM 后可编辑备忘录。</p>
          ) : <form onSubmit={add} className="memo-composer">
            <div className="memo-compose-row">
              <input ref={input} aria-label="备忘录内容" type="text" maxLength={100}
                placeholder="记下待办事项…" value={text} readOnly={busy}
                onChange={e => setText(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && e.nativeEvent.isComposing) e.preventDefault()
                }} />
              <Button type="button" variant="ghost" size="icon" aria-pressed={reminder !== null}
                title="设置提醒" aria-label="设置提醒" disabled={busy}
                onClick={() => {
                  setError('')
                  setReminder(reminder === null ? beijingTime(Date.now() + 60 * 60_000) : null)
                }}>
                <Bell size={17} />
              </Button>
              <Button type="submit" disabled={busy || !text.trim()} size="sm" className="memo-save">
                <Plus size={16} />添加
              </Button>
            </div>
            {reminder !== null && (
              <div className="memo-time-row">
                <label htmlFor="memo-time">北京时间</label>
                <input type="datetime-local" id="memo-time" value={reminder} disabled={busy}
                  onChange={e => { setError(''); setReminder(e.target.value) }} />
                <Button type="button" variant="ghost" size="icon" disabled={busy}
                  aria-label="取消提醒" title="取消提醒"
                  onClick={() => { setError(''); setReminder(null) }}>
                  <X size={15} />
                </Button>
                {mode === 'demo' && <span>演示仅记录时间，不触发提醒</span>}
              </div>
            )}
          </form>}
          {!readOnly && error && <p role="alert" className="memo-error">{error}</p>}
          <div role="group" aria-label="筛选备忘录" className="memo-filters">
            {filters.map(([value, title]) => (
              <button key={value} aria-pressed={filter === value}
                onClick={() => { setFilter(value); setConfirmation(null) }}>
                {title}
                {!noSnapshot && <span>{value === 'all' ? matched.length : matched.filter(n => n.status === value).length}</span>}
              </button>
            ))}
            <label className="memo-search">
              <Search size={15} />
              <input type="search" placeholder="搜索备忘录" aria-label="搜索备忘录" value={search}
                onChange={e => { setSearch(e.target.value); setConfirmation(null) }} />
            </label>
          </div>
          {!visible.length && (
            <div className="memo-empty">
              <NotebookPen size={29} strokeWidth={1.5} />
              {emptyText}
            </div>
          )}
          <ul className="memo-list">
            {visible.map(note => {
              const pending = note.status === 'pending'
              const repeat = note.repeat && note.repeat !== 'none'
              const confirm = confirmation?.id === note.id ? confirmation : null
              return (
                <li key={note.id} data-status={note.status}>
                  <div className="memo-entry">
                    {pending && !readOnly ? (
                      <button className="memo-complete" disabled={busy}
                        aria-label={'标记完成 ' + note.text} title="标记完成"
                        onClick={() => {
                          const command = { action: 'done', id: note.id } as const
                          if (repeat) setConfirmation(command)
                          else void submit(command)
                        }}>
                        <Circle size={19} />
                        <Check size={12} strokeWidth={2.4} />
                      </button>
                    ) : (
                      <span className="memo-status">{pending
                        ? <Circle size={19} aria-label="待办" />
                        : note.status === 'done'
                        ? <CircleCheck size={19} aria-label="已完成" />
                        : <Clock3 size={18} aria-label="已过期" />}</span>
                    )}
                    <div className="memo-content">
                      <p>{note.text}</p>
                      {note.remind_at && pending && <small><Bell size={13} />
                        <time dateTime={note.remind_at}>{displayReminder(note.remind_at)}</time>
                        {repeat && ' · 重复'}
                      </small>}
                      {note.status === 'expired' && <small>已过期</small>}
                    </div>
                    {!readOnly && <Button size="icon" variant="ghost" title="删除" aria-label={'删除 ' + note.text}
                      className="memo-delete" disabled={busy}
                      onClick={() => setConfirmation({ id: note.id, action: 'delete' })}>
                      <Trash2 size={16} />
                    </Button>}
                  </div>
                  {!readOnly && confirm && (
                    <div className="memo-confirm" role="group" aria-label="确认操作">
                      <span>{confirm.action === 'delete' ? '删除这条备忘录及其提醒？' : '完成并停止重复提醒？'}</span>
                      <Button variant="ghost" size="sm" disabled={busy}
                        onClick={() => setConfirmation(null)}>取消</Button>
                      <Button variant="outline" size="sm" disabled={busy}
                        onClick={() => void submit(confirm)}>
                        {confirm.action === 'delete' ? '确认删除' : '确认完成'}
                      </Button>
                    </div>
                  )}
                </li>
              )
            })}
          </ul>
        </div>
      </div>
    </section>
  )
}
