import { spawn, spawnSync } from 'node:child_process'

const [command, ...args] = process.argv.slice(2)
if (!command) process.exit(2)
const options = { windowsHide: true, stdio: 'inherit' }
if (command === 'ostk' && args.join(' ') === 'kernel serve') {
  spawnSync('ostk', ['work', 'list', '--json'], { ...options, stdio: 'ignore', timeout: 4000 })
}
const parent = process.ppid
const useNpx = process.platform === 'win32' && command === 'npx'
const child = spawn(useNpx ? process.execPath : command, useNpx
  ? [process.execPath.replace(/node\.exe$/i, 'node_modules/npm/bin/npx-cli.js'), ...args] : args, options)
child.on('error', () => { console.error('Cannot launch ' + command); process.exit(127) })
child.on('exit', code => process.exit(code ?? 1))
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, () => child.kill(signal))
const monitor = setInterval(() => {
  try { process.kill(parent, 0) } catch (err) {
    if (err.code !== 'ESRCH') return
    clearInterval(monitor)
    child.kill()
    setTimeout(() => child.kill('SIGKILL'), 3000).unref()
  }
}, 1000)
