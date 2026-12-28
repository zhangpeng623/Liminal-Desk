const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')
const path = require('node:path')

function startBackend(executable, args) {
  const process = spawn(executable, args, {
    stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true,
    cwd: path.dirname(executable),
  })
  const pending = new Map()
  let seq = 0
  let unavailable = false
  const finish = (id, result) => {
    const waiter = pending.get(id)
    if (!waiter) return
    clearTimeout(waiter.timer)
    pending.delete(id)
    waiter.resolve(result)
  }
  function fail() {
    unavailable = true
    for (const id of pending.keys()) finish(id, {error: '本地助手已停止，请重新打开应用。'})
  }
  process.on('error', fail)
  process.on('exit', fail)
  process.stdin.on('error', fail)
  createInterface({input: process.stdout}).on('line', line => {
    try {
      const response = JSON.parse(line)
      finish(response.id, response.error ? {error: response.error.message} : response.result)
    } catch {
      fail()
    }
  })
  return {
    request(command) {
      if (unavailable) return Promise.resolve({error: '无法连接本地助手，请重新打开应用。'})
      const id = ++seq
      const line = JSON.stringify({jsonrpc: '2.0', id, method: 'desk', params: command})
      if (Buffer.byteLength(line) > 16384) return Promise.resolve({error: '本次输入太长，请分次发送。'})
      return new Promise(resolve => {
        const timer = setTimeout(() => finish(id, {error: '助手响应超时，请核对会话和备忘录后再试。'}), 45000)
        pending.set(id, {resolve, timer})
        process.stdin.write(line + '\n')
      })
    },
    close() {
      process.stdin.end()
      fail()
    },
  }
}
module.exports = { startBackend }
