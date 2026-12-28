import { useEffect, useRef, useState } from 'react'
import {
  Check, ChevronLeft, ChevronRight, CircleHelp, Ellipsis, Eye, EyeOff, Minus,
  NotebookPen, PanelLeft, Pencil, Search, Square, SquarePen, Trash2, X,
} from 'lucide-react'
import './chrome.css'

const menus = ['文件', '编辑', '视图', '帮助'] as const

type TitleBarProps = {
  concealed: boolean
  onConceal: () => void
  collapsed: boolean
  onToggle: () => void
  canBack: boolean
  canForward: boolean
  onBack: () => void
  onForward: () => void
  onMenu: (menu: typeof menus[number]) => void
  onWindow: (action: 'minimize' | 'maximize' | 'close') => void
}

export function TitleBar({
  collapsed, onToggle, canBack, canForward, onBack, onForward, onMenu, onWindow, concealed, onConceal,
}: TitleBarProps) {
  const toggleHint = collapsed ? '展开侧边栏' : '收起侧边栏'
  return (
    <header className="amy-titlebar">
      <button className="amy-title-control" disabled={concealed} onClick={onToggle} title={toggleHint}
        aria-label={toggleHint} aria-expanded={!collapsed}>
        <PanelLeft />
      </button>
      <button className="amy-title-control" onClick={onBack} disabled={concealed || !canBack}
        title="后退" aria-label="后退"><ChevronLeft /></button>
      <button className="amy-title-control" onClick={onForward} disabled={concealed || !canForward}
        title="前进" aria-label="前进"><ChevronRight /></button>
      {menus.map(menu => (
        <button key={menu} className="amy-menu" disabled={concealed} onClick={() => onMenu(menu)}
          aria-haspopup="menu">{menu}</button>
      ))}
      <button className="amy-title-control" style={{marginLeft:'auto'}} onClick={onConceal}
        title={(concealed ? '显示内容' : '隐藏内容') + ' (Ctrl+Shift+H)'}
        aria-label={concealed ? '显示内容' : '隐藏内容'}>
        {concealed ? <Eye /> : <EyeOff />}
      </button>
      <div className="amy-window-actions">
        <button aria-label="最小化" title="最小化" onClick={() => onWindow('minimize')}><Minus /></button>
        <button aria-label="最大化或还原" title="最大化或还原" onClick={() => onWindow('maximize')}><Square /></button>
        <button aria-label="关闭" title="关闭" onClick={() => onWindow('close')}><X /></button>
      </div>
    </header>
  )
}

type SidebarProps = {
  threads: { id: string; title: string }[]
  activeId: string | null
  memoOpen: boolean
  onNew: () => void
  onMemo: () => void
  onSelect: (id: string) => void
  onRename: (id: string, title: string) => void
  onRemove: (id: string) => void
  onAbout: () => void
}

type RowAction = { id: string; mode: 'options' | 'rename' | 'remove' }

export function Sidebar({
  threads, activeId, memoOpen, onNew, onMemo, onSelect, onRename, onRemove, onAbout,
}: SidebarProps) {
  const [search, setSearch] = useState<string | null>(null)
  const [action, setAction] = useState<RowAction | null>(null)
  const actions = useRef<HTMLDivElement>(null)
  const query = search?.trim().toLowerCase() ?? ''
  const visible = query ? threads.filter(t => t.title.toLowerCase().includes(query)) : threads

  useEffect(() => {
    if (!action) return
    function outside(event: PointerEvent) {
      if (!actions.current?.contains(event.target as Node)) setAction(null)
    }
    function cancel(event: KeyboardEvent) {
      if (event.key === 'Escape' && !event.isComposing) setAction(null)
    }
    document.addEventListener('pointerdown', outside)
    document.addEventListener('keydown', cancel)
    return () => {
      document.removeEventListener('pointerdown', outside)
      document.removeEventListener('keydown', cancel)
    }
  }, [action])

  function navigate(callback: () => void) {
    setAction(null)
    setSearch(null)
    callback()
  }

  return (
    <aside className="amy-sidebar" aria-label="艾米侧边栏">
      <div className="amy-brand-row">
        {search === null ? (
          <>
            <strong className="amy-brand">艾米</strong>
            <button className="amy-icon" title="搜索会话" aria-label="搜索会话"
              onClick={() => setSearch('')}><Search /></button>
          </>
        ) : (
          <div className="amy-search">
            <Search />
            <input autoFocus aria-label="搜索会话" placeholder="搜索会话" value={search}
              onChange={event => setSearch(event.target.value)}
              onKeyDown={event => {
                if (event.nativeEvent.isComposing) return
                if (event.key === 'Escape') setSearch(null)
                if (event.key === 'Enter' && visible.length) navigate(() => onSelect(visible[0].id))
              }} />
            <button className="amy-icon" onClick={() => setSearch(null)}
              title="关闭搜索" aria-label="关闭搜索"><X /></button>
          </div>
        )}
      </div>
      <nav className="amy-nav" aria-label="主要功能">
        <button className="amy-link" onClick={() => navigate(onNew)}>
          <SquarePen />新聊天
        </button>
        <button className="amy-link" onClick={() => navigate(onMemo)}
          aria-current={memoOpen ? 'page' : undefined}>
          <NotebookPen />备忘录
        </button>
      </nav>
      <h2 className="amy-threads-label">{query ? '搜索结果' : '会话'}</h2>
      <div className="amy-thread-list">
        {!visible.length && (
          <p className="amy-empty">{query ? '没有匹配的会话' : '暂无会话'}</p>
        )}
        {visible.map(({ id, title }) => {
          const selected = !memoOpen && activeId === id
          const mode = action?.id === id ? action.mode : null
          return (
            <div key={id} className="amy-thread" data-selected={selected || undefined}>
              <button className="amy-thread-title" title={title} tabIndex={mode ? -1 : 0}
                onClick={() => navigate(() => onSelect(id))} aria-current={selected ? 'page' : undefined}>
                <span>{title}</span>
              </button>
              {!mode ? (
                <button className="amy-icon amy-options" title="会话选项" aria-label={title + ' 的选项'}
                  onClick={() => setAction({ id, mode: 'options' })}><Ellipsis /></button>
              ) : (
                <div ref={actions} className="amy-row-actions">
                  {mode === 'options' && (
                    <>
                      <button autoFocus onClick={() => setAction({ id, mode: 'rename' })}>
                        <Pencil />重命名
                      </button>
                      <button className="amy-danger" onClick={() => setAction({ id, mode: 'remove' })}>
                        <Trash2 />删除
                      </button>
                    </>
                  )}
                  {mode === 'rename' && (
                    <form onSubmit={event => {
                      event.preventDefault()
                      const value = String(new FormData(event.currentTarget).get('name') ?? '').trim()
                      if (value && value !== title) onRename(id, value)
                      setAction(null)
                    }}>
                      <input autoFocus name="name" defaultValue={title} aria-label="会话名称"
                        onFocus={event => event.currentTarget.select()} required />
                      <button type="submit" title="保存" aria-label="保存"><Check /></button>
                    </form>
                  )}
                  {mode === 'remove' && (
                    <>
                      <span>删除此会话？</span>
                      <button className="amy-danger" onClick={() => { setAction(null); onRemove(id) }}>
                        确认删除
                      </button>
                    </>
                  )}
                  <button title="取消" aria-label="取消" onClick={() => setAction(null)}><X /></button>
                </div>
              )}
            </div>
          )
        })}
      </div>
      <button className="amy-user" onClick={onAbout} title="关于艾米">
        <span className="amy-avatar" aria-hidden="true">我</span>
        个人工作区
        <CircleHelp />
      </button>
    </aside>
  )
}
