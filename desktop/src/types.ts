export interface Note {
  id: string
  text: string
  status: 'pending' | 'done' | 'expired'
  remind_at: string | null
  created_at: string
  kind: string
  repeat: string
}

export type MemoCommand =
  | {action: 'add'; task: string; remind_at?: string}
  | {action: 'done' | 'delete'; id: string}
  | {action: 'snooze'; id: string; minutes: number}

export interface Snapshot {
  configured?:boolean
  notes: Note[]
  mode:'demo'|'online'|'offline'|'connecting'
  threads:Thread[]
  detail?:string
  focus?:string|null
}

export interface Message {
  id: string
  role: 'user' | 'assistant'
  text: string
  memo?: boolean
}

export interface Thread {
  id: string
  source: 'pc' | 'cam'
  title: string
  messages: Message[]
}

export type Command = MemoCommand | {action:'snapshot'} | {action:'chat';thread:string;text:string}
  | {action:'modelKey';value:string}
  | {action:'preview_voice';intent:'new'|'alarm'}
  | {action:'rename';thread:string;title:string} | {action:'remove';thread:string}
export type MenuAction = 'new' | 'memos' | 'sidebar' | 'about'

declare global {
  interface Window {
    amy: {
      request(command:Command):Promise<Snapshot | {error:string}>
      control(action:'minimize'|'maximize'|'close'):void
      menu(name:string):void
      onAction(cb:(action:MenuAction)=>void):()=>void
    }
  }
}
