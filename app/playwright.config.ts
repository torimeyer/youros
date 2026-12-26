import { defineConfig, devices } from '@playwright/test'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const configDir = path.dirname(fileURLToPath(import.meta.url))
const externalBaseUrl = process.env.E2E_BASE_URL?.trim() || ''
const apiPort = Number(process.env.E2E_API_PORT || 18000)
const vitePort = Number(process.env.E2E_VITE_PORT || 13010)

const inheritedEnv: Record<string, string> = Object.fromEntries(
  Object.entries(process.env).filter(
    (entry): entry is [string, string] => typeof entry[1] === 'string',
  ),
)

let yourosHome = process.env.YOUROS_HOME || ''
let workspaceDir = process.env.OSTK_PROJECT_ROOT || ''

if (!externalBaseUrl) {
  let sandboxRoot = process.env.E2E_SANDBOX_ROOT?.trim() || ''
  let createdInThisProcess = false

  if (!sandboxRoot) {
    sandboxRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'youros-pw-'))
    process.env.E2E_SANDBOX_ROOT = sandboxRoot
    createdInThisProcess = true
  }

  yourosHome = path.join(sandboxRoot, 'youros-home')
  workspaceDir = path.join(sandboxRoot, 'workspace')

  if (createdInThisProcess) {
    fs.mkdirSync(yourosHome, { recursive: true })
    // viteProxyTarget.ts reads ${YOUROS_HOME}/active_backend_port to target the backend port.
    fs.writeFileSync(path.join(yourosHome, 'active_backend_port'), `${apiPort}\n`, 'utf8')

    fs.mkdirSync(path.join(workspaceDir, '.ostk', 'needles'), { recursive: true })
    fs.writeFileSync(path.join(workspaceDir, '.ostk', 'needles', 'issues.jsonl'), '', 'utf8')
    execFileSync('git', ['init', '-q'], { cwd: workspaceDir })
    fs.writeFileSync(
      path.join(workspaceDir, 'README.md'),
      '# Isolated Playwright Workspace\n',
      'utf8',
    )
    execFileSync('git', ['add', 'README.md'], { cwd: workspaceDir })
    execFileSync(
      'git',
      [
        '-c',
        'user.name=Playwright Sandbox',
        '-c',
        'user.email=playwright@example.local',
        '-c',
        'commit.gpgsign=false',
        'commit',
        '-q',
        '-m',
        'Initial sandbox commit',
      ],
      { cwd: workspaceDir },
    )

    if (process.env.KEEP_E2E_SANDBOX !== '1') {
      process.on('exit', () => {
        try {
          fs.rmSync(sandboxRoot, { recursive: true, force: true })
        } catch {
          // Ignore cleanup errors after child processes exit.
        }
      })
    }
  }

  process.env.YOUROS_HOME = yourosHome
  process.env.OSTK_PROJECT_ROOT = workspaceDir
  process.env.E2E_API_PORT = String(apiPort)
  process.env.E2E_VITE_PORT = String(vitePort)
  process.env.E2E_API_BASE_URL = `http://127.0.0.1:${apiPort}`
} else if (!process.env.E2E_API_BASE_URL) {
  const parsed = new URL(externalBaseUrl)
  process.env.E2E_API_BASE_URL = process.env.E2E_API_PORT
    ? `${parsed.protocol}//${parsed.hostname}:${process.env.E2E_API_PORT}`
    : parsed.origin
}

const venvPython = path.resolve(configDir, '../api/.venv/bin/python3.13')
const pythonBin = fs.existsSync(venvPython) ? venvPython : 'python3'

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: process.env.CI ? 'github' : 'list',
  timeout: 60_000,
  use: {
    baseURL: externalBaseUrl || `http://127.0.0.1:${vitePort}`,
    ignoreHTTPSErrors: true,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: externalBaseUrl
    ? undefined
    : [
        {
          command: `"${pythonBin}" -m uvicorn main:app --host 127.0.0.1 --port ${apiPort} --no-access-log`,
          cwd: '../api',
          port: apiPort,
          reuseExistingServer: false,
          timeout: 45_000,
          env: {
            ...inheritedEnv,
            YOUROS_HOME: yourosHome,
            MYOS_DIR: yourosHome,
            OSTK_PROJECT_ROOT: workspaceDir,
            PORT: String(apiPort),
            YOUROS_PORT: String(apiPort),
            UVICORN_PORT: String(apiPort),
            VITE_PORT: String(vitePort),
            MYOS_NO_SWEEP: '1',
            MYOS_REAPER_ENABLED: '0',
            CORS_ALLOWED_ORIGINS: [
              `http://127.0.0.1:${vitePort}`,
              `http://localhost:${vitePort}`,
              `http://127.0.0.1:${apiPort}`,
              `http://localhost:${apiPort}`,
            ].join(','),
          },
        },
        {
          command: `npx vite --port ${vitePort} --host 127.0.0.1`,
          port: vitePort,
          reuseExistingServer: false,
          timeout: 30_000,
          env: {
            ...inheritedEnv,
            YOUROS_HOME: yourosHome,
            MYOS_DIR: yourosHome,
            OSTK_PROJECT_ROOT: workspaceDir,
            VITE_PORT: String(vitePort),
            BACKEND_PORT: String(apiPort),
            YOUROS_BACKEND_PORT: String(apiPort),
          },
        },
      ],
})
