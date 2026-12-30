$ErrorActionPreference = 'Stop'
$version = '1.1.0'
$release = Join-Path $PSScriptRoot '..\release'
$exe = Join-Path $release "DiskTrace-v$version-Windows-x64-Portable\DiskTrace.exe"
$setup = Join-Path $release "DiskTrace-v$version-Windows-x64-Setup.exe"
$work = Join-Path $env:RUNNER_TEMP ("disktrace-smoke-" + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
function Wait-Window($process) {
  $until = (Get-Date).AddSeconds(45)
  while ((Get-Date) -lt $until) {
    Start-Sleep -Milliseconds 500
    $process.Refresh()
    if ($process.HasExited) { throw "GUI exited prematurely: $($process.ExitCode)" }
    if ($process.MainWindowHandle -ne 0 -and $process.MainWindowTitle -like '*DiskTrace*') { return }
  }
  throw 'Native desktop window not observed'
}
$listener = [System.Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback,0)
$listener.Start()
$port = $listener.LocalEndpoint.Port
$listener.Stop()
$state = Join-Path $work 'headless'
$p = Start-Process -FilePath $exe -ArgumentList @('--headless','--mode','sandbox','--state-dir',"`"$state`"",'--port',"$port",'--exit-after','12') -PassThru
try {
  $healthy = $false
  for ($i=0; $i -lt 45; $i++) {
    if ($p.HasExited) { throw "Headless executable failed: $($p.ExitCode)" }
    try {
      $r = Invoke-RestMethod "http://127.0.0.1:$port/api/overview" -TimeoutSec 2
      if ($r.mode -eq 'sandbox') { $healthy = $true; break }
    } catch { Start-Sleep -Seconds 1 }
  }
  if (-not $healthy) { throw 'Sandbox local service did not return a healthy overview' }
  if (-not $p.WaitForExit(20000) -or $p.ExitCode -ne 0) { throw 'Headless executable did not exit cleanly' }
  Write-Host 'Packaged EXE sandbox local HTTP and graceful exit: PASS'
} finally {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force; $p.WaitForExit() }
}
$state = Join-Path $work 'native'
$p = Start-Process -FilePath $exe -ArgumentList @('--mode','sandbox','--gui-smoke','--state-dir',"`"$state`"") -PassThru
try {
  Wait-Window $p
  # The readiness marker is written only when the real WebView2 document
  # has mounted the sandbox UI, not when a blank HWND merely exists.
  $readyMarker = Join-Path $state 'gui-smoke-ready.txt'
  $until = (Get-Date).AddSeconds(35)
  while (-not (Test-Path $readyMarker)) {
    $p.Refresh()
    if ($p.HasExited) { throw "Native GUI failed before rendering: $($p.ExitCode)" }
    if ((Get-Date) -ge $until) { throw 'WebView2 did not render actual sandbox UI' }
    Start-Sleep -Milliseconds 250
  }
  if ((Get-Content $readyMarker -Raw).Trim() -ne 'edgechromium + sandbox UI') {
    throw 'Unexpected native readiness marker'
  }
  if (-not $p.CloseMainWindow()) { throw 'Native window could not be closed normally' }
  if (-not $p.WaitForExit(15000)) { throw 'Native desktop did not exit' }
  if ($p.ExitCode -ne 0) { throw "Native desktop exit code $($p.ExitCode)" }
  Write-Host 'Native WebView2 UI rendering and graceful close: PASS'
} finally {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
}
$install = Join-Path $work 'installed'
# /D= is deliberately the last parameter and points only to this disposable CI directory.
$p = Start-Process -FilePath $setup -ArgumentList "/S /D=$install" -Wait -PassThru
if ($p.ExitCode -ne 0 -or -not (Test-Path (Join-Path $install 'DiskTrace.exe'))) { throw 'Installer failed' }
# Ensure reinstall does not remove other user-created data in the application directory.
$preserved = Join-Path $install 'unrelated-fixture.txt'
'isolated sentinel' | Set-Content $preserved
$p = Start-Process -FilePath $setup -ArgumentList "/S /D=$install" -Wait -PassThru
if ($p.ExitCode -ne 0 -or -not (Test-Path $preserved)) { throw 'Reinstall failed to retain unrelated fixture' }
$p = Start-Process -FilePath (Join-Path $install 'Uninstall.exe') -ArgumentList '/S' -Wait -PassThru
Start-Sleep -Seconds 2
if ($p.ExitCode -ne 0 -or (Test-Path (Join-Path $install 'DiskTrace.exe')) -or -not (Test-Path $preserved)) { throw 'Uninstall failed or removed an unrelated file' }
Write-Host 'Isolated installer, same-version reinstall and uninstall: PASS'
