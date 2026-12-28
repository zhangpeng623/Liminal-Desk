import { create } from 'zustand'
import type { Thread, Command, Snapshot } from './types'

interface State extends Snapshot {
  history: string[]
  index: number
  busy: string | null
  warning: string
  drafts: Record<string, string>
  draft: (id:string,text:string)=>void
  visit: (id:string)=>void
  move: (by:number)=>void
  request: (cmd:Command)=>Promise<boolean>
}

export const useDesk = create<State>((set,get)=>({
  threads:[], history:['home'], index:0, notes:[], busy:null, warning:'', mode:'connecting',
  drafts:{},
  draft(id,text) {
    set({drafts:{...get().drafts,[id]:text}})
  },
  visit(id) {
    const {history,index} = get()
    if (history[index] === id) return
    set({history:[...history.slice(0,index+1),id],index:index+1})
  },
  move(by) {
    const {history,index} = get()
    if (history[index+by]) set({index:index+by})
  },
  async request(cmd) {
    if (cmd.action === 'snapshot' && get().busy) return false
    if (cmd.action === 'chat') {
      if (get().busy || !cmd.text.trim()) return false
      const state = get()
      const previous = state.history[state.index]
      if(/sk-[A-Za-z0-9_-]{12,}/.test(cmd.text)){
        state.draft(previous,'')
        set({warning:'检测到密钥，未发送。请点输入框下方的 MiniCPM 配置。'})
        return false
      }
      const existing = state.threads.find(t=>t.id===cmd.thread)
      const thread:Thread = {
        id:cmd.thread, title:existing?.title ?? cmd.text.slice(0,50),
        source:existing?.source ?? 'pc',
        messages:[...existing?.messages ?? [],{id:crypto.randomUUID(),role:'user',text:cmd.text}],
      }
      state.draft(previous,'')
      set({busy:cmd.thread,threads:[thread,...state.threads.filter(t=>t.id!==cmd.thread)]})
      state.visit(cmd.thread)
    }
    try {
      const data = await window.amy.request(cmd)
      if ('error' in data) throw new Error(data.error)
      if (cmd.action === 'snapshot' && get().busy) {
        if (data.focus) {
          const current = get().threads.find(t=>t.id===get().busy)
          set({threads:current ? [current,...data.threads.filter(t=>t.id!==current.id)] : data.threads})
          get().visit(data.focus)
        }
        return true
      }
      set({notes:data.notes,threads:data.threads,mode:data.mode,detail:data.detail,configured:data.configured})
      if (data.focus) get().visit(data.focus)
      if (cmd.action === 'remove') {
        const {history,drafts} = get()
        const next = {...drafts}
        delete next[cmd.thread]
        set({history:history.map(i=>i===cmd.thread?'home':i),drafts:next})
      }
      return true
    } catch (e) {
      if (cmd.action === 'chat') get().draft(cmd.thread,cmd.text)
      set({warning:e instanceof Error ? e.message : '操作未完成，请重新打开艾米。'})
      return false
    } finally {
      if (cmd.action === 'chat') set({busy:null})
    }
  },
}))
