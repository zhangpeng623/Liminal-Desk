// Windows portable build. The project pairing files and all user data stay outside dist.
import { execFileSync } from 'node:child_process'
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import assert from 'node:assert/strict'

if (process.platform !== 'win32') throw new Error('请在 Windows 上打包桌面端')
const desktop = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const root = dirname(desktop)
const runtime = join(desktop, 'node_modules/electron/dist')
const output = join(root, 'dist/Amy-S2')
const build = join(root, '.local/amy-build')
const deps = join(root, '.local/desk070-builddeps')
mkdirSync(build, {recursive: true})
const stage = mkdtempSync(join(build, 'stage-'))
const resources = join(stage, 'resources')
const app = join(resources, 'app')
const pkg = JSON.parse(readFileSync(join(desktop, 'package.json'), 'utf8'))

// Use a console bootloader for the JSON-RPC pipes. Electron hides its window.
execFileSync(join(root, '.venv/Scripts/python.exe'), [
  '-m', 'PyInstaller', '--noconfirm', '--onedir', '--console', '--name', 'AmyBackend',
  '--specpath', build, '--workpath', join(build, 'work'), '--distpath', join(build, 'bin'),
  '--paths', root, '--exclude-module', 'tkinter', '--exclude-module', 'desk.pc_ui',
  '--exclude-module', 'desk.pc_demo', join(desktop, 'python/server.py'),
], {
  cwd: root, stdio: 'inherit', windowsHide: true,
  env: existsSync(join(deps, 'PyInstaller')) ? {...process.env, PYTHONPATH: deps} : process.env,
})

cpSync(runtime, stage, {recursive: true, filter: src => src !== join(runtime, 'resources/default_app.asar')})
renameSync(join(stage, 'electron.exe'), join(stage, 'Amy.exe'))
execFileSync(join(root, '.venv/Scripts/python.exe'), [
  join(desktop, 'scripts/embed_icon.py'),
  join(stage, 'Amy.exe'), join(desktop, 'dist/amy.ico'), pkg.version,
], { cwd: root, windowsHide: true, env: existsSync(join(deps, 'PyInstaller')) ? {...process.env, PYTHONPATH: deps} : process.env })
cpSync(join(build, 'bin/AmyBackend'), resources, {recursive: true})
mkdirSync(join(app, 'electron'), {recursive: true})
for (const name of ['main.cjs', 'preload.cjs', 'backend.cjs']) {
  cpSync(join(desktop, 'electron', name), join(app, 'electron', name))
}
cpSync(join(desktop, 'dist'), join(app, 'dist'), {recursive: true})
writeFileSync(join(app, 'package.json'), JSON.stringify({
  name: pkg.name, version: pkg.version, main: pkg.main, description: pkg.description,
}))

// Exercise the bundled interpreter and the real protocol without any pairing or network access.
for (const demo of [true, false]) {
  const args = ['--root', build, '--data', join(build, 'smoke')]
  if (demo) args.push('--demo')
  const result = execFileSync(join(resources, 'AmyBackend.exe'), args, {
    cwd: resources, encoding: 'utf8', windowsHide: true, timeout: 20000,
    input: JSON.stringify({jsonrpc:'2.0', id:1, method:'desk', params:{action:'snapshot'}}) + '\n',
  })
  const snapshot = JSON.parse(result).result
  assert.ok(Array.isArray(snapshot.threads))
  assert.equal(snapshot.mode === 'demo', demo)
  if (demo) assert.ok(snapshot.notes.length)
}

// Leave the previous version intact if validation fails or the running app locks its files.
mkdirSync(dirname(output), {recursive: true})
const backup = join(build, 'previous-' + Date.now())
if (existsSync(output)) renameSync(output, backup)
try {
  renameSync(stage, output)
} catch (error) {
  if (existsSync(backup)) renameSync(backup, output)
  throw error
}
console.log('已生成并验证后端', join(output, 'Amy.exe'))
