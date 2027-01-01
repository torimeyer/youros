; Safe upgrade and uninstall hooks for yourOS Windows NSIS installer.
; Checks /api/menubar/lifecycle-check before stopping the local engine, enters
; maintenance mode with the parent NSIS installer PID when idle, pins
; %USERPROFILE%\.youros\localhost.crt for HTTPS, stops direct child engine and
; desktop processes so file locks do not break in-place upgrades, preserves
; %USERPROFILE%\.youros user data, and cleans up release \yourOS\* scheduled
; tasks, the HKCU Run autostart value, and engine_intentional_stop on uninstall
; (leaving \yourOS-Dev\* and yourOS-Dev untouched).

!macro YOUROS_WRITE_HOOK_SCRIPT
  InitPluginsDir
  Push $1
  FileOpen $1 "$PLUGINSDIR\youros_hook.ps1" w
  FileWrite $1 "param([string]$$Action)$\r$\n"
  FileWrite $1 "$$ErrorActionPreference = 'Stop'$\r$\n"
  FileWrite $1 "$$homeDir = Join-Path $$env:USERPROFILE '.youros'$\r$\n"
  FileWrite $1 "$$ownerFile = Join-Path $$homeDir 'engine_owner.json'$\r$\n"
  FileWrite $1 "$$stopMarker = Join-Path $$homeDir 'engine_intentional_stop'$\r$\n"
  FileWrite $1 "$$certPath = Join-Path $$homeDir 'localhost.crt'$\r$\n"
  FileWrite $1 "function Invoke-LocalEngineJson {$\r$\n"
  FileWrite $1 "  param([string]$$Uri, [string]$$Method, [string]$$Body, [string]$$Protocol, [string]$$PinnedCertPath)$\r$\n"
  FileWrite $1 "  $$req = [System.Net.HttpWebRequest]::Create($$Uri)$\r$\n"
  FileWrite $1 "  $$req.Method = $$Method$\r$\n"
  FileWrite $1 "  $$req.Timeout = 3000$\r$\n"
  FileWrite $1 "  $$req.ReadWriteTimeout = 3000$\r$\n"
  FileWrite $1 "  if ($$Protocol -eq 'https') {$\r$\n"
  FileWrite $1 "    if (-not (Test-Path $$PinnedCertPath)) { throw 'Missing pinned localhost.crt' }$\r$\n"
  FileWrite $1 "    $$expectedCert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($$PinnedCertPath)$\r$\n"
  FileWrite $1 "    $$expectedThumb = $$expectedCert.Thumbprint$\r$\n"
  FileWrite $1 "    $$req.ServerCertificateValidationCallback = {$\r$\n"
  FileWrite $1 "      param($$s, $$c, $$ch, $$err)$\r$\n"
  FileWrite $1 "      if ($$null -eq $$c) { return $$false }$\r$\n"
  FileWrite $1 "      $$actual = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($$c)$\r$\n"
  FileWrite $1 "      return ($$actual.Thumbprint -eq $$expectedThumb)$\r$\n"
  FileWrite $1 "    }.GetNewClosure()$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  if ($$Body) {$\r$\n"
  FileWrite $1 "    $$bytes = [System.Text.Encoding]::UTF8.GetBytes($$Body)$\r$\n"
  FileWrite $1 "    $$req.ContentType = 'application/json'$\r$\n"
  FileWrite $1 "    $$req.ContentLength = $$bytes.Length$\r$\n"
  FileWrite $1 "    $$stream = $$req.GetRequestStream()$\r$\n"
  FileWrite $1 "    $$stream.Write($$bytes, 0, $$bytes.Length)$\r$\n"
  FileWrite $1 "    $$stream.Close()$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  $$resp = $$req.GetResponse()$\r$\n"
  FileWrite $1 "  try {$\r$\n"
  FileWrite $1 "    $$reader = New-Object System.IO.StreamReader($$resp.GetResponseStream())$\r$\n"
  FileWrite $1 "    $$raw = $$reader.ReadToEnd()$\r$\n"
  FileWrite $1 "    $$reader.Close()$\r$\n"
  FileWrite $1 "    return ($$raw | ConvertFrom-Json)$\r$\n"
  FileWrite $1 "  } finally {$\r$\n"
  FileWrite $1 "    $$resp.Close()$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "if ($$Action -eq 'postinstall') {$\r$\n"
  FileWrite $1 "  if (Test-Path $$stopMarker) { Remove-Item -Path $$stopMarker -Force -ErrorAction SilentlyContinue }$\r$\n"
  FileWrite $1 "  foreach ($$tn in @('\yourOS\Backend', '\yourOS\Watchdog')) {$\r$\n"
  FileWrite $1 "    $$q = Start-Process -FilePath 'schtasks.exe' -ArgumentList @('/Query', '/TN', $$tn) -WindowStyle Hidden -Wait -PassThru$\r$\n"
  FileWrite $1 "    if ($$q.ExitCode -eq 0) { Start-Process -FilePath 'schtasks.exe' -ArgumentList @('/Run', '/TN', $$tn) -WindowStyle Hidden -Wait | Out-Null }$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  exit 0$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "function Stop-RunningEngineAndDesktop {$\r$\n"
  FileWrite $1 "  param([int]$$EnginePid)$\r$\n"
  FileWrite $1 "  if ($$EnginePid -gt 0) {$\r$\n"
  FileWrite $1 "    if (Get-Process -Id $$EnginePid -ErrorAction SilentlyContinue) {$\r$\n"
  FileWrite $1 "      Stop-Process -Id $$EnginePid -ErrorAction SilentlyContinue$\r$\n"
  FileWrite $1 "      for ($$i = 0; $$i -lt 20; $$i++) {$\r$\n"
  FileWrite $1 "        if (-not (Get-Process -Id $$EnginePid -ErrorAction SilentlyContinue)) { break }$\r$\n"
  FileWrite $1 "        Start-Sleep -Milliseconds 500$\r$\n"
  FileWrite $1 "      }$\r$\n"
  FileWrite $1 "      if (Get-Process -Id $$EnginePid -ErrorAction SilentlyContinue) {$\r$\n"
  FileWrite $1 "        Stop-Process -Id $$EnginePid -Force -ErrorAction SilentlyContinue$\r$\n"
  FileWrite $1 "        for ($$i = 0; $$i -lt 6; $$i++) {$\r$\n"
  FileWrite $1 "          if (-not (Get-Process -Id $$EnginePid -ErrorAction SilentlyContinue)) { break }$\r$\n"
  FileWrite $1 "          Start-Sleep -Milliseconds 500$\r$\n"
  FileWrite $1 "        }$\r$\n"
  FileWrite $1 "      }$\r$\n"
  FileWrite $1 "      if (Get-Process -Id $$EnginePid -ErrorAction SilentlyContinue) { return $$false }$\r$\n"
  FileWrite $1 "    }$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  $$desktopProcs = @(Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue)$\r$\n"
  FileWrite $1 "  if ($$desktopProcs.Count -gt 0) {$\r$\n"
  FileWrite $1 "    foreach ($$dp in $$desktopProcs) {$\r$\n"
  FileWrite $1 "      try { $$dp.CloseMainWindow() | Out-Null } catch {}$\r$\n"
  FileWrite $1 "    }$\r$\n"
  FileWrite $1 "    for ($$i = 0; $$i -lt 10; $$i++) {$\r$\n"
  FileWrite $1 "      if (-not (Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue)) { break }$\r$\n"
  FileWrite $1 "      Start-Sleep -Milliseconds 300$\r$\n"
  FileWrite $1 "    }$\r$\n"
  FileWrite $1 "    if (Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue) {$\r$\n"
  FileWrite $1 "      Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue$\r$\n"
  FileWrite $1 "      for ($$i = 0; $$i -lt 10; $$i++) {$\r$\n"
  FileWrite $1 "        if (-not (Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue)) { break }$\r$\n"
  FileWrite $1 "        Start-Sleep -Milliseconds 300$\r$\n"
  FileWrite $1 "      }$\r$\n"
  FileWrite $1 "    }$\r$\n"
  FileWrite $1 "    if (Get-Process -Name 'youros-desktop' -ErrorAction SilentlyContinue) { return $$false }$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  return $$true$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "$$liveEnginePid = 0$\r$\n"
  FileWrite $1 "if (Test-Path $$ownerFile) {$\r$\n"
  FileWrite $1 "  try { $$owner = Get-Content -Path $$ownerFile -Raw | ConvertFrom-Json } catch { exit 1 }$\r$\n"
  FileWrite $1 "  $$enginePid = 0$\r$\n"
  FileWrite $1 "  if ($$owner.pid) { $$enginePid = [int]$$owner.pid }$\r$\n"
  FileWrite $1 "  if ($$enginePid -gt 0) {$\r$\n"
  FileWrite $1 "    $$proc = Get-Process -Id $$enginePid -ErrorAction SilentlyContinue$\r$\n"
  FileWrite $1 "    if ($$proc) {$\r$\n"
  FileWrite $1 "      $$port = if ($$owner.port) { [int]$$owner.port } else { 8000 }$\r$\n"
  FileWrite $1 "      $$proto = if ($$owner.protocol -eq 'https') { 'https' } else { 'http' }$\r$\n"
  FileWrite $1 "      $$base = '{0}://127.0.0.1:{1}' -f $$proto, $$port$\r$\n"
  FileWrite $1 "      try { $$check = Invoke-LocalEngineJson -Uri ($$base + '/api/menubar/lifecycle-check') -Method 'GET' -Body '' -Protocol $$proto -PinnedCertPath $$certPath } catch { exit 1 }$\r$\n"
  FileWrite $1 "      if (($$check.running_agents -gt 0) -or ($$check.pending_approvals -gt 0) -or ($$check.requires_confirmation -eq $$true) -or ($$check.busy -eq $$true) -or ($$check.ok -eq $$false)) { exit 2 }$\r$\n"
  FileWrite $1 "      $$parentPid = (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $$PID) -ErrorAction SilentlyContinue).ParentProcessId$\r$\n"
  FileWrite $1 "      if (-not $$parentPid) { $$parentPid = $$PID }$\r$\n"
  FileWrite $1 "      $$opId = 'nsis-' + $$Action + '-' + [int]$$parentPid + '-' + [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()$\r$\n"
  FileWrite $1 "      $$body = @{ operation_id = $$opId; owner_pid = [int]$$parentPid; reason = ('nsis_' + $$Action); force = $$false } | ConvertTo-Json -Compress$\r$\n"
  FileWrite $1 "      try { $$enter = Invoke-LocalEngineJson -Uri ($$base + '/api/menubar/maintenance/enter') -Method 'POST' -Body $$body -Protocol $$proto -PinnedCertPath $$certPath } catch { exit 1 }$\r$\n"
  FileWrite $1 "      if (($$enter.busy -eq $$true) -or ($$enter.ok -ne $$true)) { exit 2 }$\r$\n"
  FileWrite $1 "      $$liveEnginePid = $$enginePid$\r$\n"
  FileWrite $1 "    }$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "if (Test-Path $$homeDir) { Set-Content -Path $$stopMarker -Value ('nsis_' + $$Action) -Encoding ASCII }$\r$\n"
  FileWrite $1 "if ($$Action -eq 'preinstall') {$\r$\n"
  FileWrite $1 "  foreach ($$tn in @('\yourOS\Watchdog', '\yourOS\Backend')) {$\r$\n"
  FileWrite $1 "    Start-Process -FilePath 'schtasks.exe' -ArgumentList @('/End', '/TN', $$tn) -WindowStyle Hidden -Wait | Out-Null$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  if (-not (Stop-RunningEngineAndDesktop -EnginePid $$liveEnginePid)) { exit 1 }$\r$\n"
  FileWrite $1 "  exit 0$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "if ($$Action -eq 'preuninstall') {$\r$\n"
  FileWrite $1 "  foreach ($$tn in @('\yourOS\Watchdog', '\yourOS\Backend', '\yourOS\Restart')) {$\r$\n"
  FileWrite $1 "    Start-Process -FilePath 'schtasks.exe' -ArgumentList @('/End', '/TN', $$tn) -WindowStyle Hidden -Wait | Out-Null$\r$\n"
  FileWrite $1 "    Start-Process -FilePath 'schtasks.exe' -ArgumentList @('/Delete', '/TN', $$tn, '/F') -WindowStyle Hidden -Wait | Out-Null$\r$\n"
  FileWrite $1 "  }$\r$\n"
  FileWrite $1 "  if (-not (Stop-RunningEngineAndDesktop -EnginePid $$liveEnginePid)) { exit 1 }$\r$\n"
  FileWrite $1 "  $$runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'$\r$\n"
  FileWrite $1 "  if (Test-Path $$runKey) { Remove-ItemProperty -Path $$runKey -Name 'yourOS' -ErrorAction SilentlyContinue }$\r$\n"
  FileWrite $1 "  if (Test-Path $$stopMarker) { Remove-Item -Path $$stopMarker -Force -ErrorAction SilentlyContinue }$\r$\n"
  FileWrite $1 "  exit 0$\r$\n"
  FileWrite $1 "}$\r$\n"
  FileWrite $1 "exit 1$\r$\n"
  FileClose $1
  Pop $1
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro YOUROS_WRITE_HOOK_SCRIPT
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\youros_hook.ps1" -Action preinstall'
  Pop $0
  Delete "$PLUGINSDIR\youros_hook.ps1"
  ${If} $0 == 2
    MessageBox MB_OK|MB_ICONEXCLAMATION "yourOS cannot upgrade right now because background agents or pending approvals are active. Wait for active work to finish and run the installer again."
    Abort
  ${ElseIf} $0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "yourOS could not verify that the running local engine is idle. Stop active work or stop yourOS from the system tray and run the installer again."
    Abort
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ; Preserve %USERPROFILE%\.youros user data, clear engine_intentional_stop,
  ; and restart the release scheduled tasks if registered.
  !insertmacro YOUROS_WRITE_HOOK_SCRIPT
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\youros_hook.ps1" -Action postinstall'
  Pop $0
  Delete "$PLUGINSDIR\youros_hook.ps1"
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro YOUROS_WRITE_HOOK_SCRIPT
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$PLUGINSDIR\youros_hook.ps1" -Action preuninstall'
  Pop $0
  Delete "$PLUGINSDIR\youros_hook.ps1"
  ${If} $0 == 2
    MessageBox MB_OK|MB_ICONEXCLAMATION "yourOS cannot uninstall while background agents or pending approvals are active. Wait for active work to finish and try again. Your data in %USERPROFILE%\.youros is always preserved."
    Abort
  ${ElseIf} $0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "yourOS could not verify that the running local engine is idle before uninstalling. Stop active work or stop yourOS from the system tray and try again. Your data in %USERPROFILE%\.youros is always preserved."
    Abort
  ${EndIf}
!macroend
