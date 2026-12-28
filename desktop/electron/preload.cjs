const { contextBridge, ipcRenderer } = require('electron')
contextBridge.exposeInMainWorld('amy', {
  request: (command) => ipcRenderer.invoke('amy:request', command),
  control: (action) => ipcRenderer.send('amy:window', action),
  menu: (name) => ipcRenderer.send('amy:menu', name),
  onAction: (fn) => {
    const listen = (_e, action) => fn(action)
    ipcRenderer.on('amy:action', listen)
    return () => ipcRenderer.removeListener('amy:action', listen)
  },
})
