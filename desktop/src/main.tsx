import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { AnimatePresence, motion, MotionConfig } from 'framer-motion'
import { ArrowDown, ArrowUp, AudioLines, Check, ClipboardList, Copy, Ellipsis, ListTodo, Mic, Monitor, NotebookPen, PanelRight, Plus, X } from 'lucide-react'
import * as Dialog from '@radix-ui/react-dialog'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import './style.css'
import { TitleBar, Sidebar } from './Chrome'
import { Memos } from './Memos'
import { useDesk } from './store'
import type { MenuAction, Thread, Message } from './types'
import { Button } from './components/ui/button'

const statuses = {demo:'离线演示',offline:'CAM 离线',connecting:'正在连接 CAM',online:'松果 CAM 已连接'}
const warn = (warning:string)=>useDesk.setState({warning})

function CopyText({text}:{text:string}) {
  const [done,setDone] = useState(false)
  async function copy(){
    try {
      await navigator.clipboard.writeText(text)
      setDone(true)
      setTimeout(()=>setDone(false),1500)
    } catch {warn('无法访问剪贴板，请选中文本复制。')}
  }
  return <Button size="icon" variant="ghost" onClick={copy} title={done?'已复制':'复制'} aria-label="复制">
    {done?<Check size={16}/>:<Copy size={16}/>}
  </Button>
}

function Bubble({message}:{message:Message}) {
  const visit = useDesk(s=>s.visit)
  const user = message.role==='user'
  return <motion.article initial={{opacity:0,y:4}} animate={{opacity:1,y:0}} transition={{duration:.16}}
    className={user?'question':'answer'}>
    {user?<div>{message.text}</div>:<>
      <div className="prose">
        <Markdown remarkPlugins={[remarkGfm]} skipHtml components={{
          a:({children})=><span>{children}</span>,img:()=>null,
        }}>{message.text}</Markdown>
      </div>
      <div className="reply-tools">
        <CopyText text={message.text}/>
        {message.memo && <Button variant="ghost" size="sm" onClick={()=>visit('memo')}>
          <NotebookPen size={15}/>查看备忘录
        </Button>}
      </div>
    </>}
  </motion.article>
}

function Welcome({voice=false}:{voice?:boolean}) {
  return <motion.div initial={{opacity:0,y:4}} animate={{opacity:1,y:0}} className="welcome">
    <img className="mark" width="66" height="66" src="./welcome.svg" alt="" draggable={false}/>
    <h1>{voice?'已打开新的语音会话':'你好，我是艾米，你的办公助手'}</h1>
  </motion.div>
}

function ModelSettings({open,show}:{open:boolean,show:(value:boolean)=>void}){
  const {configured,mode,busy,request}=useDesk()
  const [checking,setChecking]=useState(false)
  const [error,setError]=useState('')
  const field=useRef<HTMLInputElement>(null)
  if(mode==='demo')return <span className="model">MiniCPM <span>演示</span></span>
  async function change(value:string){
    if(checking)return
    setError('')
    setChecking(true)
    if(await request({action:'modelKey',value})){
      show(false)
      if(value)warn('MiniCPM 已通过在线验证，可以发送消息了。')
    }
    else setError(useDesk.getState().warning)
    setChecking(false)
  }
  return <Dialog.Root open={open} onOpenChange={v=>{show(v);setError('')}}>
    <Dialog.Trigger asChild><button className="model" disabled={!!busy} title="配置面壁智能 API Key">MiniCPM <span>{configured?'5-2B':'未连接 · 配置'}</span></button></Dialog.Trigger>
    <Dialog.Portal><Dialog.Overlay className="overlay"/><Dialog.Content className="about">
      <Dialog.Title className="text-xl font-semibold">连接 MiniCPM</Dialog.Title>
      <Dialog.Description>正式版的每条消息都需要 MiniCPM5-2B。保存时会向面壁发送一句“你好”验证连接，通过后由 Windows 加密保存密钥。</Dialog.Description>
      <p>电脑输入的消息和本次会话最近的普通问答会发送给面壁智能。工具在本机执行，已有备忘录、工具结果和 CAM 语音历史不会自动上传。</p>
      <form onSubmit={e=>{e.preventDefault(); const value=field.current?.value.trim(); if(value)void change(value)}}>
        <input type="password" required autoComplete="off" spellCheck={false} minLength={12} maxLength={512}
          ref={field} aria-label="API Key" className="w-full border border-gray-200 rounded-lg p-2" placeholder={configured?'已保存，输入新密钥可替换':'粘贴 ModelBest API Key'}/>
        {error&&<p role="alert">{error}</p>}
        <div className="flex justify-end gap-2 mt-5">
          {configured&&<Button disabled={checking} variant="ghost" className="mr-auto" onClick={()=>void change('')}>移除密钥</Button>}
          <Dialog.Close asChild><Button variant="outline">取消</Button></Dialog.Close>
          <Button type="submit" disabled={checking}>{checking?'验证中…':'验证并保存'}</Button>
        </div>
      </form>
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>
}

function Composer({thread,openMemo}:{thread?:Thread,openMemo:()=>void}) {
  const {drafts,draft,request,mode,busy,detail} = useDesk()
  const id = thread?.id ?? 'home'
  const text = drafts[id] ?? ''
  const box = useRef<HTMLTextAreaElement>(null)
  const [menu,setMenu] = useState<false|'quick'|'voice'>(false)
  const [settings,showSettings]=useState(false)
  const bar = useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if (!box.current) return
    box.current.style.height='auto'
    box.current.style.height=Math.min(178,box.current.scrollHeight)+'px'
  },[text])
  useEffect(()=>{
    box.current?.focus()
    setMenu(false)
  },[id])
  useEffect(()=>{
    if (!menu) return
    function close(e:PointerEvent) { if (!bar.current?.contains(e.target as Node)) setMenu(false) }
    document.addEventListener('pointerdown',close)
    return ()=>document.removeEventListener('pointerdown',close)
  },[menu])
  function send(){
    if (!text.trim() || busy) return
    setMenu(false)
    if(mode!=='demo'&&!useDesk.getState().configured){
      showSettings(true)
      return
    }
    void request({action:'chat',thread:thread?.id??crypto.randomUUID(),text:text.trim()})
  }
  function insert(value:string){
    draft(id,value)
    setMenu(false)
    box.current?.focus()
  }
  function voiceHint(){
    if(mode==='demo'){
      setMenu(menu==='voice'?false:'voice')
      return
    }
    warn('电脑端使用文字演示。语音对话请在松果 CAM 上说「你好艾米」。')
  }
  function preview(intent:'new'|'alarm'){
    setMenu(false)
    void request({action:'preview_voice',intent})
  }
  const voiceLabel=mode==='demo'?'模拟 CAM 语音':'语音输入说明'
  return <div className="composer-wrap" ref={bar} onKeyDown={e=>{if(e.key==='Escape')setMenu(false)}}>
    {!thread && <div className="context-line">
      <span><Monitor size={18}/>此计算机</span>
      <button onClick={openMemo}><NotebookPen size={17}/>备忘录</button>
    </div>}
    <div className="composer">
      <textarea ref={box} aria-label="输入消息" value={text} rows={1} placeholder="随心输入" maxLength={3000}
        onChange={e=>draft(id,e.target.value)} onKeyDown={e=>{
          if(e.key==='Enter'&&!e.shiftKey&&!e.nativeEvent.isComposing&&e.keyCode!==229){
            e.preventDefault()
            send()
          }
        }}/>
      <div className="composer-tools">
        <Button size="icon" variant="ghost" aria-label="快捷操作" title="快捷操作" onClick={()=>setMenu(menu==='quick'?false:'quick')}><Plus size={21}/></Button>
        <span title={detail||statuses[mode]} className={'mode mode-'+mode}>{statuses[mode]}</span>
        <ModelSettings open={settings} show={showSettings}/>
        <Button size="icon" variant="ghost" disabled={!!busy} onClick={voiceHint} title={voiceLabel} aria-label={voiceLabel}><Mic size={18}/></Button>
        <button type="button" className="send" disabled={!!busy} aria-label={text.trim()?'发送':'语音对话'} title={text.trim()?'发送':voiceLabel}
          onClick={text.trim()?send:voiceHint}>{text.trim()?<ArrowUp size={22}/>:<AudioLines size={19}/>}</button>
      </div>
      {menu==='voice' && mode==='demo' && <div className="quick preview-voice">
        <p>模拟松果 CAM · 不使用麦克风</p>
        <button onClick={()=>preview('new')}>新建会话</button>
        <button onClick={()=>preview('alarm')}>设置明天 8 点闹钟</button>
      </div>}
      {menu==='quick' && <div className="quick">
        <button onClick={()=>insert('帮我记一下，')}><NotebookPen/>记一条备忘录</button>
        <button onClick={()=>insert('查看备忘录')}><ListTodo/>查看待办</button>
        <button onClick={()=>insert('总结今天的工作')}><ClipboardList/>总结今天的工作</button>
      </div>}
    </div>
  </div>
}

function Conversation({thread}:{thread?:Thread}) {
  const {busy,visit,notes,mode}=useDesk()
  const [panel,setPanel]=useState(false)
  const [jump,setJump]=useState(false)
  const scrolling=useRef<HTMLDivElement>(null)
  const openMemo = ()=>visit('memo')
  const messages=thread?.messages??[]
  const last=messages.at(-1)
  useLayoutEffect(()=>{
    const el=scrolling.current
    if(el) {el.scrollTop=el.scrollHeight;setJump(false)}
  },[thread?.id,last?.id,busy])
  return <div className="conversation">
    <div className="conversation-core">
      <header className="thread-header">
        {thread&&<><h2>{thread.title}</h2>
          {thread.source==='cam'&&<span className="cam-source" title="本地语音转写可能存在识别误差">{mode==='demo'?'模拟 CAM 语音':'CAM 语音'}</span>}
          <CopyText text={messages.map(m=>(m.role==='user'?'我':'艾米')+' '+m.text).join('\n\n')}/></>}
        <Button variant="ghost" size="icon" className={thread?'':'ml-auto'} aria-label="备忘录侧栏" title="备忘录侧栏" aria-pressed={panel} onClick={()=>setPanel(!panel)}><PanelRight size={17}/></Button>
      </header>
      <div className="stream" ref={scrolling} onScroll={e=>{
        const el=e.currentTarget
        setJump(el.scrollHeight-el.clientHeight-el.scrollTop>130)
      }}>
        {messages.length===0?<Welcome voice={thread?.source==='cam'}/>:<div className="messages" aria-live="polite">
          {messages.map(message=><Bubble key={message.id} message={message}/>)}
          {busy===thread?.id&&<Ellipsis className="animate-pulse" aria-label="正在回复"/>}
        </div>}
      </div>
      <div className="dock">
        {jump&&<button aria-label="跳至最新" className="jump" onClick={()=>scrolling.current?.scrollTo({top:scrolling.current.scrollHeight,behavior:'smooth'})}><ArrowDown size={19}/></button>}
        <Composer thread={thread} openMemo={openMemo}/>
      </div>
    </div>
    {panel&&<aside className="peek">
      <header>备忘录<Button size="icon" variant="ghost" onClick={()=>setPanel(false)} aria-label="收起备忘录"><X size={16}/></Button></header>
      <p>{statuses[mode]}</p>
      {notes.filter(n=>n.status==='pending').slice(0,8).map(n=><div key={n.id}>{n.text}</div>)}
      <Button size="sm" variant="outline" onClick={openMemo}>打开备忘录</Button>
    </aside>}
  </div>
}

function App(){
  const s=useDesk()
  const {history,index,threads,visit,move,mode,request,warning}=s
  const id=history[index]
  const [collapsed,toggle]=useState(false)
  const [about,setAbout]=useState(false)
  const [concealed,setConcealed]=useState(false)
  function togglePrivacy(){
    setAbout(false)
    setConcealed(hidden=>!hidden)
  }
  function onNew(){
    visit('home')
    document.querySelector('textarea')?.focus()
  }
  useEffect(()=>{
    let closed=false, timer:number
    async function poll(){
      await request({action:'snapshot'})
      if (!closed) timer=window.setTimeout(poll,1300)
    }
    void poll()
    return ()=>{closed=true;clearTimeout(timer)}
  },[request])
  useEffect(()=>{
    function handle(a:MenuAction){
      if(concealed)return
      if (a==='new') onNew()
      if (a==='memos') visit('memo')
      if (a==='sidebar') toggle(c=>!c)
      if (a==='about') setAbout(true)
    }
    const off=window.amy.onAction(handle)
    function key(e:KeyboardEvent) {
      if(e.ctrlKey && e.shiftKey && !e.altKey && e.code==='KeyH' && !e.repeat){
        e.preventDefault()
        togglePrivacy()
        return
      }
      if(e.ctrlKey&&!e.shiftKey&&!e.altKey&&!e.isComposing){
        const action=({n:'new',m:'memos',b:'sidebar'} as const)[e.key.toLowerCase() as 'n'|'m'|'b']
        if(action){e.preventDefault();handle(action)}
      }
    }
    window.addEventListener('keydown',key)
    return ()=>{off();window.removeEventListener('keydown',key)}
  })
  useEffect(()=>{
    if(!warning)return
    const timer=setTimeout(()=>warn(''),3800)
    return ()=>clearTimeout(timer)
  },[warning])
  function back(){if(index>0)move(-1);else visit('home')}
  return <MotionConfig reducedMotion="user">
    <div className="shell" data-concealed={concealed || undefined}>
      <div className="bar"><TitleBar concealed={concealed} onConceal={togglePrivacy} collapsed={collapsed} onToggle={()=>toggle(!collapsed)}
        canBack={index>0} canForward={index+1<history.length} onBack={back} onForward={()=>move(1)}
        onMenu={window.amy.menu} onWindow={window.amy.control}/></div>
      {concealed && <div className="privacy-sheet">
        <h1>内容已隐藏</h1>
        <Button variant="outline" onClick={togglePrivacy}>继续使用艾米</Button>
      </div>}
      <div className={'rail'+(collapsed?' folded':'')} inert={collapsed || concealed}>
        <Sidebar threads={threads} activeId={id} memoOpen={id==='memo'} onNew={onNew}
          onMemo={()=>visit('memo')} onSelect={visit} onAbout={()=>setAbout(true)}
          onRename={(thread,title)=>void request({action:'rename',thread,title})}
          onRemove={thread=>void request({action:'remove',thread})}/>
      </div>
      <main inert={concealed}>
        <div hidden={id!=='memo'} className="h-full"><Memos notes={s.notes} mode={mode} onBack={back} onAction={request}/></div>
        {id!=='memo' && <Conversation thread={threads.find(t=>t.id===id)}/>}
        <AnimatePresence>{warning&&<motion.button className="toast" role="status" onClick={()=>warn('')} initial={{opacity:0,y:-6}} animate={{opacity:1,y:0}} exit={{opacity:0}}>{warning}</motion.button>}</AnimatePresence>
      </main>
    </div>
    <Dialog.Root open={about} onOpenChange={setAbout}>
      <Dialog.Portal><Dialog.Overlay className="overlay"/><Dialog.Content className="about">
        <Dialog.Title className="text-xl font-semibold">艾米 · 办公助手</Dialog.Title>
        <Dialog.Description>{s.detail||statuses[mode]}</Dialog.Description>
        <p>{mode==='demo'?'离线演示使用本地指令。':s.configured?'电脑聊天使用 MiniCPM5-2B，工具由本机执行。':'请先配置 MiniCPM，正式版聊天需要联网。'}语音请在松果 CAM 上进行，识别的文字可能有误。</p>
        <p>按 Ctrl+Shift+H 可在投屏时隐藏窗口内容。后台同步会继续，任何人都能点按恢复显示。</p>
        <p>{mode==='demo'?'当前数据为独立示例，关闭演示窗口后清空。':'对话文字与最近的备忘录保存在此电脑。删除会话不会删除备忘录。CAM 上未同步的文字在电脑确认接收后清除。'}</p>
        <Dialog.Close asChild><Button className="float-right">知道了</Button></Dialog.Close>
      </Dialog.Content></Dialog.Portal>
    </Dialog.Root>
  </MotionConfig>
}
createRoot(document.getElementById('root')!).render(<App/>)
