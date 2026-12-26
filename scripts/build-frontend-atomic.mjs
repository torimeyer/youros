#!/usr/bin/env node
// build-frontend-atomic.mjs
//
// Builds the frontend static bundle into an isolated staging directory on the
// same filesystem as app/dist, retains recent hashed asset chunks so open
// browser tabs can still lazy-load routes prior to refresh, validates the
// staged index.html, and swaps app/dist in place. Runs on macOS, Linux, and
// Windows with nothing but Node; build-frontend-atomic.sh forwards here.
//
// Configurable environment variables:
//   APP_DIR                  Frontend app directory (default: <repo>/app)
//   DIST_DIR                 Target static bundle directory (default: $APP_DIR/dist)
//   BUILD_CMD                Optional override command that populates $STAGE_DIR
//                            (run by bash on macOS and Linux, cmd.exe on Windows)
//   CHUNK_RETENTION_MINUTES  Minutes to retain prior hashed chunks (default: 1440)
//   FORCE_POSIX_SWAP         Set to 1 to skip the single-step directory exchange

import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

const IS_WINDOWS = process.platform === 'win32'
const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url))
const LABEL = 'build-frontend-atomic'

const APP_DIR = path.resolve(process.env.APP_DIR || path.join(SCRIPT_DIR, '..', 'app'))
const REQUESTED_DIST = path.resolve(process.env.DIST_DIR || path.join(APP_DIR, 'dist'))
fs.mkdirSync(path.dirname(REQUESTED_DIST), { recursive: true })
const DIST_DIR = path.join(
  fs.realpathSync(path.dirname(REQUESTED_DIST)),
  path.basename(REQUESTED_DIST),
)
const BUILD_CMD = process.env.BUILD_CMD || ''
const CHUNK_RETENTION_MINUTES = Number(process.env.CHUNK_RETENTION_MINUTES || 1440)
const COHORT_WINDOW_SECONDS = Number(process.env.LEGACY_COHORT_WINDOW_SECONDS || 120)

const STAGE_DIR = `${DIST_DIR}.next.${process.pid}`
const PREV_DIR = `${DIST_DIR}.prev.${process.pid}`
const LOCK_DIR = `${DIST_DIR}.swap.lock`

// Windows refuses to rename or delete a folder while any program (the running
// server, antivirus, the search indexer) has a file inside it open. Those
// holds are normally very short, so wait them out.
const BUSY_CODES = new Set(['EPERM', 'EBUSY', 'EACCES', 'ENOTEMPTY'])

let lockHeld = false
let activeChild = null

class BuildError extends Error {
  constructor(message, code = 1) {
    super(message)
    this.exitCode = code
  }
}

function removeTree(target) {
  fs.rmSync(target, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 })
}

function tryRemoveTree(target) {
  try {
    removeTree(target)
  } catch {
    // Best effort: a leftover staging folder never affects the served bundle.
  }
}

async function renameDir(from, to) {
  const attempts = IS_WINDOWS ? 40 : 1
  for (let attempt = 1; ; attempt += 1) {
    try {
      fs.renameSync(from, to)
      return
    } catch (err) {
      if (attempt >= attempts || !BUSY_CODES.has(err.code)) throw err
      await sleep(250)
    }
  }
}

function isDirectory(target) {
  try {
    return fs.statSync(target).isDirectory()
  } catch {
    return false
  }
}

function releaseSwapLock() {
  if (!lockHeld) return
  tryRemoveTree(LOCK_DIR)
  lockHeld = false
}

function cleanup() {
  if (!fs.existsSync(DIST_DIR) && isDirectory(PREV_DIR)) {
    try {
      fs.renameSync(PREV_DIR, DIST_DIR)
    } catch {
      // Keep PREV_DIR on disk below rather than deleting the only good copy.
      console.error(`${LABEL}: the previous build is still at ${PREV_DIR}`)
      releaseSwapLock()
      tryRemoveTree(STAGE_DIR)
      return
    }
  }
  releaseSwapLock()
  tryRemoveTree(STAGE_DIR)
  tryRemoveTree(PREV_DIR)
}

function pidAlive(pid) {
  try {
    // Signal 0 only checks that the process exists, on Windows as well.
    process.kill(pid, 0)
    return true
  } catch (err) {
    return err.code === 'EPERM'
  }
}

function mtimeSeconds(target) {
  try {
    return Math.floor(fs.statSync(target).mtimeMs / 1000)
  } catch {
    return null
  }
}

function readLockPid() {
  try {
    return fs.readFileSync(path.join(LOCK_DIR, 'pid'), 'utf8').trim()
  } catch {
    return ''
  }
}

async function acquireSwapLock() {
  const maxAttempts = 600
  const missingPidLimit = 20
  const missingPidStaleSeconds = 2
  let attempts = 0
  let missingPidAttempts = 0

  while (true) {
    try {
      fs.mkdirSync(LOCK_DIR)
      lockHeld = true
      break
    } catch (err) {
      // Windows reports a folder that is mid-delete as EPERM or EBUSY.
      const heldByOther = err.code === 'EEXIST' || (IS_WINDOWS && BUSY_CODES.has(err.code))
      if (!heldByOther) throw err
    }

    const holder = readLockPid()
    if (/^\d+$/.test(holder)) {
      missingPidAttempts = 0
      if (!pidAlive(Number(holder))) {
        tryRemoveTree(LOCK_DIR)
        // Fall through to the attempt counter so an undeletable lock on
        // Windows ends in a clear timeout instead of a busy loop.
      }
    } else {
      missingPidAttempts += 1
      const lockMtime = mtimeSeconds(LOCK_DIR)
      const age = lockMtime === null ? 0 : Math.floor(Date.now() / 1000) - lockMtime
      if (age >= missingPidStaleSeconds || missingPidAttempts >= missingPidLimit) {
        if (!readLockPid()) {
          tryRemoveTree(LOCK_DIR)
          missingPidAttempts = 0
        }
      }
    }

    attempts += 1
    if (attempts >= maxAttempts) {
      throw new BuildError(`timed out waiting for swap lock ${LOCK_DIR}`)
    }
    await sleep(50)
  }

  const pidTmp = path.join(LOCK_DIR, `pid.${process.pid}`)
  fs.writeFileSync(pidTmp, `${process.pid}\n`)
  fs.renameSync(pidTmp, path.join(LOCK_DIR, 'pid'))
}

function listFiles(dir) {
  try {
    return fs
      .readdirSync(dir, { withFileTypes: true })
      .filter((entry) => entry.isFile())
      .map((entry) => entry.name)
  } catch {
    return []
  }
}

function writeBuildManifest() {
  const names = listFiles(path.join(STAGE_DIR, 'assets')).sort((a, b) =>
    Buffer.compare(Buffer.from(a), Buffer.from(b)),
  )
  fs.writeFileSync(
    path.join(STAGE_DIR, '.build-manifest'),
    names.map((name) => `${name}\n`).join(''),
  )
}

function run(command, args, options) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, { stdio: 'inherit', ...options })
    activeChild = child
    child.on('error', (err) => {
      activeChild = null
      reject(new BuildError(`could not run ${command}: ${err.message}`))
    })
    child.on('exit', (code, signal) => {
      activeChild = null
      if (code === 0) resolve()
      else {
        reject(
          new BuildError(
            signal ? `build stopped by ${signal}` : `build step failed with exit code ${code}`,
            code || 1,
          ),
        )
      }
    })
  })
}

function findPackageFile(relative) {
  let dir = APP_DIR
  while (true) {
    const candidate = path.join(dir, 'node_modules', ...relative.split('/'))
    if (fs.existsSync(candidate)) return candidate
    const parent = path.dirname(dir)
    if (parent === dir) {
      throw new BuildError(`${relative} not found. Run "npm install" in ${APP_DIR} first.`)
    }
    dir = parent
  }
}

async function runBuild() {
  const env = {
    ...process.env,
    APP_DIR,
    DIST_DIR,
    STAGE_DIR,
    CHUNK_RETENTION_MINUTES: String(CHUNK_RETENTION_MINUTES),
  }
  const cwd = isDirectory(APP_DIR) ? APP_DIR : process.cwd()

  if (BUILD_CMD) {
    if (IS_WINDOWS) await run(BUILD_CMD, [], { cwd, env, shell: true })
    else await run('bash', ['-c', 'set -euo pipefail; eval "$BUILD_CMD"'], { cwd, env })
    return
  }

  // Start the tools' own JavaScript entry files with this same Node. The
  // node_modules/.bin launchers are shell scripts, which Windows cannot run
  // without cmd.exe.
  const tsc = findPackageFile('typescript/bin/tsc')
  const vite = findPackageFile('vite/bin/vite.js')
  await run(process.execPath, [tsc, '-b'], { cwd, env })
  await run(process.execPath, [vite, 'build', '--outDir', STAGE_DIR, '--emptyOutDir'], { cwd, env })
}

function copyIfAbsent(name) {
  const from = path.join(DIST_DIR, 'assets', name)
  const to = path.join(STAGE_DIR, 'assets', name)
  if (fs.existsSync(to)) return
  const stat = fs.statSync(from)
  fs.copyFileSync(from, to)
  // The age check on the next build depends on the original timestamp.
  fs.utimesSync(to, stat.atime, stat.mtime)
}

function retainPriorChunks() {
  const priorAssets = path.join(DIST_DIR, 'assets')
  if (!isDirectory(priorAssets)) return
  fs.mkdirSync(path.join(STAGE_DIR, 'assets'), { recursive: true })

  const names = listFiles(priorAssets)
  const manifest = path.join(DIST_DIR, '.build-manifest')
  const priorIndex = path.join(DIST_DIR, 'index.html')

  if (fs.existsSync(manifest)) {
    // Always retain 100% of the immediately preceding build's assets regardless of age.
    const present = new Set(names)
    for (const line of fs.readFileSync(manifest, 'utf8').split(/\r?\n/)) {
      if (line && !line.includes('/') && present.has(line)) copyIfAbsent(line)
    }
  } else if (fs.existsSync(priorIndex)) {
    // Upgrading a dist/ from before manifests existed: retain every asset
    // written at the same time as index.html so lazy route chunks survive.
    const indexMtime = mtimeSeconds(priorIndex)
    for (const name of names) {
      const mtime = mtimeSeconds(path.join(priorAssets, name))
      if (mtime !== null && Math.abs(mtime - indexMtime) <= COHORT_WINDOW_SECONDS) {
        copyIfAbsent(name)
      }
    }
  }

  // Older chunks outside the manifest are kept only within the retention window.
  if (CHUNK_RETENTION_MINUTES > 0) {
    const cutoff = Date.now() - CHUNK_RETENTION_MINUTES * 60_000
    for (const name of names) {
      if (fs.statSync(path.join(priorAssets, name)).mtimeMs > cutoff) copyIfAbsent(name)
    }
  }
}

// One system call that trades two directories, so readers never see a gap
// (renamex_np RENAME_SWAP on macOS, renameat2 RENAME_EXCHANGE on Linux).
// Node does not expose either call, so python3 makes it.
const EXCHANGE_PY = `
import ctypes, os, sys
src = os.fsencode(sys.argv[1])
dst = os.fsencode(sys.argv[2])
libc = ctypes.CDLL(None, use_errno=True)
if hasattr(libc, "renamex_np"):
    fn = libc.renamex_np
    fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    sys.exit(0 if fn(src, dst, 0x00000002) == 0 else 1)
if hasattr(libc, "renameat2"):
    fn = libc.renameat2
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    sys.exit(0 if fn(-100, src, -100, dst, 2) == 0 else 1)
sys.exit(1)
`

function atomicExchangeDirs(src, dst) {
  if (IS_WINDOWS || process.env.FORCE_POSIX_SWAP === '1') return false
  const res = spawnSync('python3', ['-', src, dst], {
    input: EXCHANGE_PY,
    stdio: ['pipe', 'ignore', 'ignore'],
  })
  return res.status === 0
}

async function swapIntoPlace() {
  if (!fs.existsSync(DIST_DIR)) {
    await renameDir(STAGE_DIR, DIST_DIR)
    return
  }
  if (atomicExchangeDirs(STAGE_DIR, DIST_DIR)) {
    tryRemoveTree(STAGE_DIR)
    return
  }
  try {
    await renameDir(DIST_DIR, PREV_DIR)
  } catch (err) {
    throw new BuildError(
      `could not replace ${DIST_DIR} (${err.code}). The previous build is still in place. ` +
        'Close any program that has a file in that folder open, then build again.',
    )
  }
  try {
    await renameDir(STAGE_DIR, DIST_DIR)
  } catch (err) {
    await renameDir(PREV_DIR, DIST_DIR).catch(() => {})
    throw new BuildError(`failed to move staged build into ${DIST_DIR} (${err.code}); rolled back`)
  }
  tryRemoveTree(PREV_DIR)
}

function onSignal() {
  if (activeChild) {
    if (IS_WINDOWS) {
      spawnSync('taskkill', ['/PID', String(activeChild.pid), '/T', '/F'], { stdio: 'ignore' })
    } else {
      activeChild.kill('SIGTERM')
    }
  }
  cleanup()
  process.exit(130)
}

for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, onSignal)

try {
  removeTree(STAGE_DIR)
  fs.mkdirSync(STAGE_DIR, { recursive: true })
  await runBuild()

  const stagedIndex = path.join(STAGE_DIR, 'index.html')
  if (!fs.existsSync(stagedIndex) || fs.statSync(stagedIndex).size === 0) {
    throw new BuildError(`staged index.html is missing or empty at ${stagedIndex}`)
  }

  // Record ONLY the assets produced by this build before carrying over prior chunks.
  writeBuildManifest()
  await acquireSwapLock()
  retainPriorChunks()
  await swapIntoPlace()
  cleanup()
} catch (err) {
  console.error(`${LABEL}: ${err.message}`)
  cleanup()
  process.exitCode = err.exitCode || 1
}
