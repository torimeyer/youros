#!/usr/bin/env node
// yourOS vitest runner for Windows (also works on macOS and Linux).
//
// Same guarantees as scripts/run-vitest.sh, which explains why each exists:
//   1. Always one-shot `vitest run`. Watch mode is not possible.
//   2. One run at a time (exit 9 on conflict). On macOS and Linux the lock and
//      log paths are the ones run-vitest.sh uses, so the two exclude each other.
//   3. Per-test and hook timeouts.
//   4. Hard wall-clock cap (VITEST_WALL_SECS, default 300, exit 124).
//   5. No orphans. A separate reaper process outlives this one, so vitest and
//      its workers are ended even if this runner is force-killed.
//
// USAGE:
//   node scripts/run-vitest.mjs                               # full suite
//   node scripts/run-vitest.mjs src/components/Foo.test.tsx   # one file
//
// EXIT CODES: 0 passed, 1+ vitest failed, 9 already running, 124 wall-clock cap.

import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

const IS_WINDOWS = process.platform === 'win32'
const SELF = fileURLToPath(import.meta.url)
const REPO_DIR = path.resolve(path.dirname(SELF), '..')
const APP_DIR = path.resolve(process.env.VITEST_APP_DIR || path.join(REPO_DIR, 'app'))

// YOUROS_VITEST_STATE_DIR exists so tests of this runner never touch the
// machine-wide lock another session may be holding.
const STATE_DIR = process.env.YOUROS_VITEST_STATE_DIR || (IS_WINDOWS ? os.tmpdir() : '/tmp')
const LOCK_DIR = path.join(STATE_DIR, 'youros-vitest.lock')
const LOG_FILE = path.join(STATE_DIR, 'youros-vitest.log')
const TIMEOUT_MARKER = path.join(LOCK_DIR, 'wall_clock_timeout')

const WALL_SECS = Number(process.env.VITEST_WALL_SECS || 300)
const TEST_TIMEOUT_MS = 10000
const HOOK_TIMEOUT_MS = 15000

function pidAlive(pid) {
  try {
    process.kill(pid, 0)
    return true
  } catch (err) {
    return err.code === 'EPERM'
  }
}

function readLockFile(name) {
  try {
    return fs.readFileSync(path.join(LOCK_DIR, name), 'utf8').trim()
  } catch {
    return ''
  }
}

function removeLock(ownerPid) {
  // A newer run may already own the lock; only ever remove our own.
  const holder = readLockFile('pid')
  if (holder && holder !== String(ownerPid)) return
  try {
    fs.rmSync(LOCK_DIR, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 })
  } catch {
    // Nothing useful to do; the next run reports the leftover lock.
  }
}

function signalGroup(pid, signal) {
  try {
    process.kill(-pid, signal)
    return true
  } catch {
    return false
  }
}

async function killTree(pid, graceMs) {
  if (IS_WINDOWS) {
    spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore', windowsHide: true })
    return
  }
  if (!signalGroup(pid, 'SIGTERM')) return
  const deadline = Date.now() + graceMs
  while (Date.now() < deadline) {
    await sleep(100)
    if (!signalGroup(pid, 0)) return
  }
  signalGroup(pid, 'SIGKILL')
}

// Runs in its own detached process. Ends vitest if the runner disappears
// without cleaning up. The runner enforces the cap itself; the extra 30 s here
// only matters if the runner is alive but stuck.
async function reaper(runnerPid, vitestPid, deadline) {
  while (pidAlive(vitestPid)) {
    if (!pidAlive(runnerPid) || Date.now() > deadline + 30_000) {
      await killTree(vitestPid, 5000)
      break
    }
    await sleep(1000)
  }
  if (!pidAlive(runnerPid)) removeLock(runnerPid)
}

function acquireLock() {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    try {
      fs.mkdirSync(LOCK_DIR)
      return true
    } catch (err) {
      if (err.code !== 'EEXIST') throw err
    }
    const holder = readLockFile('pid')
    // Windows never clears its temp folder on restart, so a lock left by a
    // power cut would block every later run. On macOS and Linux the lock is
    // shared with run-vitest.sh, whose vitest can outlive the recorded pid.
    if (IS_WINDOWS && /^\d+$/.test(holder) && !pidAlive(Number(holder))) {
      removeLock(holder)
      continue
    }
    console.error(
      `Another vitest run is already in progress (PID ${holder || 'unknown'}, started ` +
        `${readLockFile('started_at') || 'unknown'}, log at ${LOG_FILE}). Exiting. ` +
        'Tail the log to follow progress.',
    )
    return false
  }
  return false
}

// A git worktree has no app/node_modules of its own. Link the main checkout's.
function linkNodeModules() {
  const appModules = path.join(APP_DIR, 'node_modules')
  if (fs.existsSync(appModules)) return
  const git = spawnSync('git', ['rev-parse', '--absolute-git-dir'], {
    cwd: REPO_DIR,
    encoding: 'utf8',
    windowsHide: true,
  })
  const gitDir = (git.stdout || '').trim()
  if (git.status !== 0 || !gitDir) return
  const mainRoot = path.dirname(gitDir.split(/[\\/]worktrees[\\/]/)[0])
  const mainModules = path.join(mainRoot, 'app', 'node_modules')
  if (!fs.existsSync(mainModules)) return
  try {
    // existsSync above is false for a link whose target is gone.
    if (fs.lstatSync(appModules).isSymbolicLink()) fs.unlinkSync(appModules)
  } catch {
    // No leftover link to replace.
  }
  // A junction needs no Administrator or Developer Mode rights on Windows.
  fs.symlinkSync(mainModules, appModules, IS_WINDOWS ? 'junction' : 'dir')
}

async function main() {
  if (!acquireLock()) return 9
  fs.writeFileSync(path.join(LOCK_DIR, 'pid'), `${process.pid}\n`)
  fs.writeFileSync(
    path.join(LOCK_DIR, 'started_at'),
    `${new Date().toTimeString().slice(0, 8)}\n`,
  )

  let vitestPid = null
  let finished = false
  const abort = async (code) => {
    if (finished) return
    finished = true
    if (vitestPid) await killTree(vitestPid, 2000)
    removeLock(process.pid)
    process.exit(code)
  }
  const signals = { SIGINT: 130, SIGTERM: 143, SIGHUP: 129 }
  if (IS_WINDOWS) signals.SIGBREAK = 149
  for (const [name, code] of Object.entries(signals)) process.on(name, () => abort(code))

  try {
    linkNodeModules()
    const vitestEntry = path.join(APP_DIR, 'node_modules', 'vitest', 'vitest.mjs')
    if (!fs.existsSync(vitestEntry)) {
      console.error(`vitest not found. Run "npm install" in ${APP_DIR} first.`)
      finished = true
      return 1
    }

    // Vitest writes straight to a file, never to a pipe: a worker that escapes
    // cleanup would hold a pipe open and hang whoever is reading it.
    const logFd = fs.openSync(LOG_FILE, 'w')
    const child = spawn(
      process.execPath,
      [
        vitestEntry,
        'run',
        '--testTimeout',
        String(TEST_TIMEOUT_MS),
        '--hookTimeout',
        String(HOOK_TIMEOUT_MS),
        ...process.argv.slice(2),
      ],
      {
        cwd: APP_DIR,
        stdio: ['ignore', logFd, logFd],
        // Own process group on macOS and Linux so the whole tree can be ended.
        detached: !IS_WINDOWS,
        windowsHide: true,
      },
    )
    fs.closeSync(logFd)
    const exited = new Promise((resolve) => {
      child.on('error', (err) => {
        fs.appendFileSync(LOG_FILE, `could not start vitest: ${err.message}\n`)
        resolve(1)
      })
      child.on('exit', (code, signal) =>
        resolve(code ?? 128 + (os.constants.signals[signal] || 0)),
      )
    })
    vitestPid = child.pid

    const deadline = Date.now() + WALL_SECS * 1000
    if (vitestPid) {
      spawn(
        process.execPath,
        [SELF, '--reaper', String(process.pid), String(vitestPid), String(deadline)],
        { detached: true, stdio: 'ignore', windowsHide: true },
      ).unref()
    }

    let timedOut = false
    const wallTimer = setTimeout(async () => {
      timedOut = true
      fs.writeFileSync(TIMEOUT_MARKER, '')
      fs.appendFileSync(
        LOG_FILE,
        `\n=== VITEST WALL-CLOCK LIMIT ${WALL_SECS}s REACHED, ending process ${vitestPid} ===\n`,
      )
      await killTree(vitestPid, 5000)
    }, WALL_SECS * 1000)

    // If whoever started us dies, nobody is waiting for the result.
    const initialParent = process.ppid
    const parentTimer = setInterval(() => {
      const gone = IS_WINDOWS ? !pidAlive(initialParent) : process.ppid !== initialParent
      if (gone) abort(143)
    }, 2000)

    let status = await exited
    clearTimeout(wallTimer)
    clearInterval(parentTimer)
    if (finished) return status
    finished = true
    if (!IS_WINDOWS && vitestPid) await killTree(vitestPid, 2000)

    if (timedOut) {
      fs.appendFileSync(
        LOG_FILE,
        `\n=== VITEST ENDED BY WALL-CLOCK LIMIT AFTER ${WALL_SECS}s ===\n`,
      )
      status = 124
    }
    fs.appendFileSync(LOG_FILE, `=== EXIT ${status} ===\n`)
    process.stdout.write(fs.readFileSync(LOG_FILE))
    return status
  } finally {
    removeLock(process.pid)
  }
}

if (process.argv[2] === '--reaper') {
  const [runnerPid, vitestPid, deadline] = process.argv.slice(3).map(Number)
  await reaper(runnerPid, vitestPid, deadline)
} else {
  process.exitCode = await main()
}
