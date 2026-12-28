// Test-only Electron entry point. Keep both ends in a disposable directory.
const { app } = require('electron')
const path = require('node:path')
const backend = require('../electron/backend.cjs')
const start = backend.startBackend
const folder = process.env.AMY_FIXTURE
if (!folder) throw new Error('Missing temporary directory')
app.setPath('appData', folder)
backend.startBackend = executable =>
  start(executable, ['-Bu', path.join(__dirname,'local_cam.py'),folder])
require('../electron/main.cjs')
