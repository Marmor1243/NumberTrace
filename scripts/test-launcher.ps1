# Automated test of the launcher (scripts/nt.ps1 via bin\nt.cmd). Run:
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test-launcher.ps1
#
# Safety: uses alternate ports (8770 / 5190), a temporary state folder and a temporary data folder, never opens a browser
# window, never contacts Gmail, and refuses to run on the default ports. It fingerprints backend\.data before and after
# and fails if anything there changed. It only ever stops processes it started itself.

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$NtCmd = Join-Path $Root 'bin\nt.cmd'
$Python = Join-Path $Root 'backend\.venv\Scripts\python.exe'
$BP = 8770; $FP = 5190
if ($BP -in 8000, 5173 -or $FP -in 8000, 5173) { throw 'refusing to run on the default ports' }
foreach ($p in $BP, $FP) { if (Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue) { throw "test port $p is already in use; free it first" } }

$work = Join-Path $env:TEMP ("nt-launcher-test-" + [guid]::NewGuid().ToString('N').Substring(0, 8))
New-Item -ItemType Directory -Force $work | Out-Null
$env:NT_STATE_DIR = Join-Path $work 'state'
$env:NT_BACKEND_PORT = "$BP"; $env:NT_FRONTEND_PORT = "$FP"
$env:NT_NO_BROWSER = '1'
$env:NUMBERTRACE_DATA_DIR = Join-Path $work 'data'     # the launcher passes this through: tests never touch backend\.data
$state = Join-Path $env:NT_STATE_DIR 'state.json'

$results = New-Object System.Collections.ArrayList
function Check([string]$name, [bool]$ok, [string]$detail = '') {
    [void]$results.Add(@{ Name = $name; Ok = $ok })
    if ($ok) { Write-Host "PASS  $name" -ForegroundColor Green }
    else {
        if (-not $detail -and $script:out) { $detail = 'last nt output: ' + (($script:out -replace '\s+', ' ').Trim()); if ($detail.Length -gt 400) { $detail = $detail.Substring(0, 400) } }
        Write-Host "FAIL  $name  -> $detail" -ForegroundColor Red
    }
}
function Nt { $script:out = (& $NtCmd @args 2>&1 | Out-String); $script:code = $LASTEXITCODE; return $script:out }
function Http([string]$url) { try { $r = [System.Net.HttpWebRequest]::Create($url); $r.Timeout = 3000; $r.Proxy = $null; $x = $r.GetResponse(); $c = [int]$x.StatusCode; $x.Close(); $c } catch { 0 } }
function Listening([int]$port) { Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue }   # callers wrap in @() when they need a count
function St { Get-Content -Raw $state | ConvertFrom-Json }
function Alive([int]$id) { [bool](Get-Process -Id $id -ErrorAction SilentlyContinue) }
$decoys = New-Object System.Collections.ArrayList
function New-Decoy([string]$exe, [string[]]$arguments) { $p = Start-Process $exe -ArgumentList $arguments -WindowStyle Hidden -PassThru; [void]$decoys.Add($p); $p }
function Hash-Data {
    $dir = Join-Path $Root 'backend\.data'
    if (-not (Test-Path $dir)) { return 'no data dir' }
    (Get-ChildItem $dir -File -Recurse | Sort-Object FullName | ForEach-Object { "$($_.Name):$($_.Length):$((Get-FileHash $_.FullName).Hash)" }) -join '|'
}
$dataBefore = Hash-Data
$nodeExe = (Get-Command node.exe).Source
$sleeperArgs = @('-e', 'setTimeout(()=>{},600000)')

try {
    # --- help works with nothing running and never starts anything ----------------------------------------------------
    $o = Nt help
    Check 'help: lists every command and works while nothing runs' ($code -eq 0 -and ($o -match 'nt start') -and ($o -match 'nt stop') -and ($o -match 'nt restart') -and ($o -match 'nt status') -and ($o -match 'nt logs') -and ($o -match 'nt help'))
    Check 'help: does not start anything or create state' (-not (Test-Path $state) -and (Listening $BP).Count -eq 0 -and (Listening $FP).Count -eq 0)
    Check '--help and -h are aliases' ((Nt --help) -eq (Nt help) -and (Nt -h) -eq (Nt help))
    $o = Nt frobnicate
    Check 'unknown command: clear error, help shown, exit 1' ($code -eq 1 -and $o -match "unknown command 'frobnicate'" -and $o -match 'Command Reference')

    # --- status when stopped ------------------------------------------------------------------------------------------
    $o = Nt status
    Check 'status (stopped): says stopped and exits 1' ($code -eq 1 -and $o -match 'Backend\s*:\s*Stopped' -and $o -match 'Frontend\s*:\s*Stopped')

    # --- decoy "unrelated" processes that must survive everything ------------------------------------------------------
    $decoyPy = New-Decoy $Python @('-c', '"import time; time.sleep(600)"')   # quoted: Start-Process does not quote arguments for us
    $decoyNode = New-Decoy $nodeExe $sleeperArgs

    # --- 1 + 3: start from a shell that is then killed ("terminal closed") ---------------------------------------------
    $hostShell = Start-Process powershell -WindowStyle Hidden -PassThru -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', "& '$NtCmd' start --no-browser > '$work\start-out.txt' 2>&1; Start-Sleep 300"
    $deadline = (Get-Date).AddSeconds(150)
    while ((Get-Date) -lt $deadline -and -not ((Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (Http "http://localhost:$FP/") -eq 200)) { Start-Sleep -Milliseconds 500 }
    Check '1. start: backend and frontend both answer over HTTP' ((Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (Http "http://localhost:$FP/") -eq 200)
    # the launching command finishes a moment after the servers answer (it still verifies who owns the ports)
    $deadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $deadline -and -not ((Test-Path $state) -and (St).frontend -and (St).frontend.listenPid -gt 0 -and (St).backend.listenPid -gt 0)) { Start-Sleep -Milliseconds 400 }
    Start-Sleep -Seconds 1
    $startOut = Get-Content -Raw "$work\start-out.txt"
    Check '1. start: prints a concise running summary' ($startOut -match "Backend\s*:\s*Running \(127\.0\.0\.1:$BP\)" -and $startOut -match "Frontend\s*:\s*Running \(localhost:$FP\)")
    $s1 = St
    Check '1. state file records both processes with identity' ($s1.backend.pid -gt 0 -and $s1.backend.stamp -and $s1.frontend.pid -gt 0 -and $s1.frontend.stamp -and $s1.backend.listenPid -gt 0)
    $bl = @(Listening $BP)
    Check '1. the API listens on loopback only' (($bl | Where-Object { $_.LocalAddress -notin '127.0.0.1', '::1' }).Count -eq 0 -and $bl.Count -ge 1)
    Check '1. no visible window: processes are hidden/detached (not children of the launching shell)' ((Get-CimInstance Win32_Process -Filter "ProcessId=$($s1.backend.pid)").ParentProcessId -ne $hostShell.Id)

    # --- 2: real Chrome loads the app -----------------------------------------------------------------------------------
    $chrome = & node (Join-Path $PSScriptRoot 'launcher-chrome-check.mjs') "http://localhost:$FP" 2>&1 | Out-String
    Check '2. Chrome opens the app and the UI reports the backend online' ($LASTEXITCODE -eq 0) $chrome

    # --- 3: kill the launching terminal -------------------------------------------------------------------------------
    taskkill /PID $hostShell.Id /T /F | Out-Null
    Start-Sleep -Seconds 2
    Check '3. closing the launching terminal does not stop the servers' ((Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (Http "http://localhost:$FP/") -eq 200 -and (Alive $s1.backend.listenPid))

    # --- 4: nt twice, no duplicates --------------------------------------------------------------------------------------
    $o = Nt start
    $s2 = St
    Check '4. second nt start reports "already running", exit 0' ($code -eq 0 -and ([regex]::Matches($o, 'already running')).Count -eq 2)
    Check '4. ...and creates no duplicates (same PIDs, one listener per port)' ($s2.backend.pid -eq $s1.backend.pid -and $s2.frontend.pid -eq $s1.frontend.pid -and (Listening $BP | Select-Object -ExpandProperty OwningProcess -Unique).Count -eq 1)

    # --- 7: status while running --------------------------------------------------------------------------------------
    $o = Nt status
    Check '7. status (running): HTTP-verified and exit 0' ($code -eq 0 -and $o -match 'Backend\s*:\s*Running' -and $o -match 'HTTP 200' -and $o -match "127\.0\.0\.1:$BP" -and $o -match "localhost:$FP")

    # --- 8: logs ------------------------------------------------------------------------------------------------------
    $o = Nt logs
    Check '8. logs: backend and frontend, stdout and stderr' ($code -eq 0 -and $o -match 'backend stdout' -and $o -match 'backend stderr' -and $o -match 'frontend stdout' -and $o -match 'frontend stderr')
    Check '8. logs: contain real server output' ($o -match 'Uvicorn running|Application startup' -and $o -match 'VITE|ready in|Local:')
    $o = Nt logs backend -n 3
    Check '8. logs: single server and -n work' ($code -eq 0 -and $o -notmatch 'frontend stdout')
    Check '8. logs: bad option is an error' ((Nt logs --bogus) -match 'unknown option' -and $code -eq 1)

    # --- 5: stop only what we manage ---------------------------------------------------------------------------------
    $o = Nt stop
    Start-Sleep -Seconds 1
    Check '5. stop: both servers stopped and ports freed' ($code -eq 0 -and (Listening $BP).Count -eq 0 -and (Listening $FP).Count -eq 0 -and -not (Alive $s1.backend.pid) -and -not (Alive $s1.backend.listenPid) -and -not (Alive $s1.frontend.listenPid))
    Check '5. stop: unrelated Python and Node processes are untouched' ((Alive $decoyPy.Id) -and (Alive $decoyNode.Id))
    Check '5. stop: nothing left in the state file' ((St).backend -eq $null -and (St).frontend -eq $null)
    $o = Nt stop
    Check '5. stop when already stopped is harmless' ($code -eq 0 -and $o -match 'not running')

    # --- 6: restart --------------------------------------------------------------------------------------------------
    $null = Nt start --no-browser
    $a = St
    $o = Nt restart --no-browser
    $b = St
    Check '6. restart: new processes, both healthy' ($code -eq 0 -and $b.backend.pid -ne $a.backend.pid -and $b.frontend.pid -ne $a.frontend.pid -and (Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (Http "http://localhost:$FP/") -eq 200)
    Check '6. restart: the old processes are gone, decoys untouched' (-not (Alive $a.backend.listenPid) -and -not (Alive $a.frontend.listenPid) -and (Alive $decoyPy.Id) -and (Alive $decoyNode.Id))
    $null = Nt stop

    # --- 9: ports occupied by something else ------------------------------------------------------------------------
    $blocker = New-Decoy $Python @('-m', 'http.server', "$BP", '--bind', '127.0.0.1')
    Start-Sleep -Seconds 2
    $o = Nt start
    Check '9. port occupied by an unrelated program: reported, exit 1' ($code -eq 1 -and $o -match "port $BP \(backend\) is already in use" -and $o -match 'not NumberTrace')
    Check '9. ...nothing started, nothing killed' ((Listening $FP).Count -eq 0 -and (Alive $blocker.Id) -and (St).frontend -eq $null)
    $o = Nt status
    Check '9. status shows the conflict' ($o -match "Port $BP is used by" -and $code -eq 1)
    $o = Nt stop
    Check '9. stop leaves the unrelated program alone' ((Alive $blocker.Id))
    Stop-Process -Id $blocker.Id -Force
    Start-Sleep -Seconds 1
    $blocker2 = New-Decoy $Python @('-m', 'http.server', "$FP", '--bind', '127.0.0.1')
    Start-Sleep -Seconds 2
    $o = Nt start
    Check '9. frontend port occupied: reported and the free backend is not started either' ($code -eq 1 -and $o -match "port $FP \(frontend\)" -and (Listening $BP).Count -eq 0)
    Stop-Process -Id $blocker2.Id -Force
    Start-Sleep -Seconds 1

    # --- a NumberTrace started by hand is left alone ------------------------------------------------------------------
    $manualEnv = @{ NUMBERTRACE_PORT = "$BP"; NUMBERTRACE_DATA_DIR = $env:NUMBERTRACE_DATA_DIR; NUMBERTRACE_FRONTEND_URL = "http://localhost:$FP" }
    foreach ($k in $manualEnv.Keys) { Set-Item -Path "Env:$k" -Value $manualEnv[$k] }
    $manual = Start-Process $Python -ArgumentList '-m', 'app' -WorkingDirectory (Join-Path $Root 'backend') -WindowStyle Hidden -PassThru
    [void]$decoys.Add($manual)
    $deadline = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $deadline -and (Http "http://127.0.0.1:$BP/api/health") -ne 200) { Start-Sleep -Milliseconds 400 }
    $o = Nt start
    Check 'external session: a hand-started backend is recognised, not duplicated or replaced' ($code -eq 0 -and $o -match 'started outside nt' -and (Http "http://localhost:$FP/") -eq 200 -and (St).backend -eq $null -and (Alive $manual.Id))
    $o = Nt stop
    Check 'external session: nt stop stops only its own frontend and leaves the manual backend running' ((Alive $manual.Id) -and (Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (Listening $FP).Count -eq 0 -and $o -match 'not started by nt')
    Stop-Process -Id $manual.Id -Force -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "ParentProcessId=$($manual.Id)" -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Check 'external session: cleanup left both ports free' ((Listening $BP).Count -eq 0)

    # --- 10: stale and recycled PIDs -----------------------------------------------------------------------------------
    New-Item -ItemType Directory -Force $env:NT_STATE_DIR | Out-Null
    $bogus = @{ pid = 999999; stamp = '2020-01-01T00:00:00.0000000Z'; listenPid = 999998; listenStamp = '2020-01-01T00:00:00.0000000Z'; port = $BP; started = '2020-01-01T00:00:00Z' }
    @{ backend = $bogus; frontend = $bogus } | ConvertTo-Json -Depth 4 | Set-Content $state
    $o = Nt status
    Check '10. stale records are detected and cleared by status' ($o -match 'stale' -and (St).backend -eq $null)
    @{ backend = $bogus; frontend = $bogus } | ConvertTo-Json -Depth 4 | Set-Content $state
    $o = Nt start
    Check '10. start recovers from stale records' ($code -eq 0 -and (Http "http://127.0.0.1:$BP/api/health") -eq 200 -and (St).backend.pid -ne 999999)
    $null = Nt stop
    $reused = @{ pid = $decoyPy.Id; stamp = '2020-01-01T00:00:00.0000000Z'; listenPid = $decoyNode.Id; listenStamp = '2020-01-01T00:00:00.0000000Z'; port = $BP; started = '2020-01-01T00:00:00Z' }
    @{ backend = $reused; frontend = $null } | ConvertTo-Json -Depth 4 | Set-Content $state
    $o = Nt stop
    Check '10. a recycled PID (a live unrelated process with a different start time) is NOT killed' ((Alive $decoyPy.Id) -and (Alive $decoyNode.Id) -and $o -match 'stale')
    "{ this is not json" | Set-Content $state
    $o = Nt status
    Check '10. a corrupt state file is ignored, not fatal' ($o -match 'unreadable' -and ($o -match 'Stopped'))

    # --- 11: partial startup failure -----------------------------------------------------------------------------------
    $fileNotDir = Join-Path $work 'iam-a-file'; Set-Content $fileNotDir 'x'
    $savedData = $env:NUMBERTRACE_DATA_DIR
    $env:NUMBERTRACE_DATA_DIR = Join-Path $fileNotDir 'sub'      # makes the backend crash on startup; the frontend itself is fine
    $o = Nt start
    Check '11. backend failing at startup: reported with its log, exit 1' ($code -eq 1 -and $o -match 'backend exited during startup' -and $o -match 'backend')
    Start-Sleep -Seconds 2
    Check '11. ...the frontend started by that command is stopped again (no half-started state)' ((Listening $FP).Count -eq 0 -and (Listening $BP).Count -eq 0 -and (St).frontend -eq $null -and (St).backend -eq $null)
    Check '11. ...unrelated processes untouched' ((Alive $decoyPy.Id) -and (Alive $decoyNode.Id))
    $env:NUMBERTRACE_DATA_DIR = $savedData
    $o = Nt start
    Check '11. a normal start works again right after a failed one' ($code -eq 0)
    $null = Nt stop
}
finally {
    foreach ($d in $decoys) { try { if (-not $d.HasExited) { Stop-Process -Id $d.Id -Force } } catch { } }
    $null = & $NtCmd stop 2>&1
    Remove-Item -Recurse -Force $work -ErrorAction SilentlyContinue
}

# --- 12: application data untouched ------------------------------------------------------------------------------------
Check '12. backend\.data (database, tokens, phone number) is byte-for-byte unchanged' ((Hash-Data) -eq $dataBefore)
Check 'cleanup: both test ports are free again' ((Listening $BP).Count -eq 0 -and (Listening $FP).Count -eq 0)

$failed = @($results | Where-Object { -not $_.Ok })
Write-Host ""
Write-Host "$($results.Count - $failed.Count)/$($results.Count) launcher checks passed" -ForegroundColor $(if ($failed.Count) { 'Red' } else { 'Green' })
exit $(if ($failed.Count) { 1 } else { 0 })
