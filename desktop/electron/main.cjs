const { app, BrowserWindow, ipcMain, Menu, session, screen, safeStorage } = require('electron')
const fs = require('node:fs')
const path = require('node:path')
const { startBackend } = require('./backend.cjs')

const root = path.resolve(__dirname, '..')
const demo = process.argv.includes('--demo')
app.setName('艾米')
app.setAppUserModelId('Liminal.Amy.Desktop')
// One consumer owns the CAM queue. A separate preview can run alongside it.
if (!demo && !app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.whenReady().then(openWindow)
}

async function openWindow() {
  Menu.setApplicationMenu(null)
  const partition = 'amy-local'
  const isolated = session.fromPartition(partition)
  isolated.setPermissionRequestHandler((_web, _permission, reply) => reply(false))
  const { width, height } = screen.getPrimaryDisplay().workAreaSize
  const win = new BrowserWindow({
    icon: path.join(root, 'dist', 'amy.ico'),
    frame: false, show: false, backgroundColor: '#f6f8fa',
    width: Math.min(width, 1392), height: Math.min(height, 980),
    minWidth: 780, minHeight: 540,
    title: '艾米 · 办公助手',
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true,
      contextIsolation: true, nodeIntegration: false, partition },
  })
  const web = win.webContents
  app.on('second-instance', () => {
    if (win.isDestroyed()) return
    if (win.isMinimized()) win.restore()
    win.focus()
  })
  web.setWindowOpenHandler(() => ({action: 'deny'}))
  web.on('will-navigate', event => event.preventDefault())
  const project = app.isPackaged ? path.resolve(process.resourcesPath, '../../..') : path.resolve(root, '..')
  const folder = path.join(app.getPath('appData'), 'Liminal Desk', 'Amy')
  const keyFile = path.join(folder,'modelbest.bin')
  let key = ''
  if (!demo && fs.existsSync(keyFile)) {
    try { key = safeStorage.decryptString(fs.readFileSync(keyFile)) }
    catch { /* The user can replace a key from another Windows profile. */ }
  }
  const args = ['--root', project, '--data', folder]
  if (demo) args.push('--demo')
  const host = process.argv.find(arg => arg.startsWith('--host='))
  if (host) args.push('--host', host.slice(7))
  const backend = app.isPackaged
    ? startBackend(path.join(process.resourcesPath, 'AmyBackend.exe'), args)
    : startBackend(path.resolve(root, '../.venv/Scripts/python.exe'),
        ['-Bu', path.join(root, 'python/server.py'), ...args])
  win.once('closed', () => backend.close())
  ipcMain.handle('amy:request', async (event, command) => {
    if (event.sender !== web || event.senderFrame !== web.mainFrame) return {error:'无效窗口'}
    if (command.action === 'modelKey') {
      if (demo) return {error:'离线演示不使用密钥'}
      const value = command.value
      if (typeof value !== 'string' || (value && !/^[!-~]{12,512}$/.test(value))) return {error:'请检查密钥格式'}
      try {
        if (value) {
          if (!safeStorage.isEncryptionAvailable()) return {error:'系统加密不可用，未保存密钥'}
          const check = await backend.request({action:'verifyModel',key:value})
          if (!check.verified) return {error:check.error || '模型验证失败，密钥未保存。'}
          fs.mkdirSync(folder,{recursive:true})
          fs.writeFileSync(keyFile+'.tmp',safeStorage.encryptString(value))
          fs.renameSync(keyFile+'.tmp',keyFile)
        } else {
          fs.rmSync(keyFile,{force:true})
        }
        key = value
        command = {action:'snapshot'}
      } catch { return {error:'本机密钥保存失败，请检查系统账户和目录权限'} }
    }
    if (command.action === 'chat' && !demo && !key) return {error:'请先配置 MiniCPM 密钥。消息未发送。'}
    const result = await backend.request(command.action === 'chat' ? {...command, modelKey:key} : command)
    return {...result, configured:!!key}
  })
  ipcMain.on('amy:window', (event, action) => {
    if (event.sender !== web) return
    if (action === 'minimize') win.minimize()
    if (action === 'maximize') win.isMaximized() ? win.unmaximize() : win.maximize()
    if (action === 'close') win.close()
  })
  const action = (label, name, accelerator) => ({
    label, accelerator, click: () => web.send('amy:action', name),
  })
  const menus = {
    文件: [action('新聊天', 'new', 'Ctrl+N'), action('备忘录', 'memos', 'Ctrl+M'),
      {type:'separator'}, {label:'关闭窗口', role:'close'}],
    编辑: [['撤销','undo'], ['重做','redo'], ['剪切','cut'], ['复制','copy'], ['粘贴','paste'], ['全选','selectAll']]
      .map(([label,role]) => ({label,role})),
    视图: [action('展开或收起侧边栏', 'sidebar', 'Ctrl+B'), {type:'separator'},
      {label:'放大',role:'zoomIn'}, {label:'缩小',role:'zoomOut'}, {label:'实际大小',role:'resetZoom'}],
    帮助: [action('关于艾米', 'about')],
  }
  ipcMain.on('amy:menu', (event, key) => {
    if (event.sender !== web || !Object.hasOwn(menus, key)) return
    Menu.buildFromTemplate(menus[key]).popup({window: win})
  })
  win.once('ready-to-show', () => win.show())
  await win.loadFile(path.join(root, 'dist/index.html'))
}
app.on('window-all-closed', () => app.quit())
