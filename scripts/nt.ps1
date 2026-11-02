# NumberTrace developer launcher for Windows PowerShell 5.1+.   Run `nt help` for the command reference.
#
# Design in short:
#   * Servers are started DETACHED (via WMI, hidden, stdout/stderr redirected to files), so closing the terminal that
#     started them does not stop them.
#   * Every process we start is recorded in .nt\state.json together with its creation time. A PID is only ever acted
#     on when the creation time still matches, so a recycled PID can never be mistaken for ours.
#   * `nt stop` only touches recorded processes (and their descendants). Anything else, including a NumberTrace you
#     started by hand, is reported and left alone.
#   * Nothing here reads, writes or deletes application data (backend\.data).
#
# Environment overrides (mainly for tests): NT_STATE_DIR, NT_BACKEND_PORT, NT_FRONTEND_PORT, NT_NO_BROWSER=1, NO_COLOR.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
try { [System.Net.WebRequest]::DefaultWebProxy = $null } catch { }   # never route localhost through a proxy

# --- locations and configuration -------------------------------------------------------------------------------------
$Root        = Split-Path -Parent $PSScriptRoot
$BackendDir  = Join-Path $Root 'backend'
$FrontendDir = Join-Path $Root 'frontend'
$Python      = Join-Path $BackendDir '.venv\Scripts\python.exe'
$StateDir    = if ($env:NT_STATE_DIR) { $env:NT_STATE_DIR } else { Join-Path $Root '.nt' }
$StateFile   = Join-Path $StateDir 'state.json'

function Get-Port([string]$specific, [string]$fallbackEnv, [int]$default) {
    foreach ($v in @($specific, $fallbackEnv)) {
        $value = [Environment]::GetEnvironmentVariable($v)
        if ($value) { $n = 0; if ([int]::TryParse($value, [ref]$n) -and $n -gt 0 -and $n -lt 65536) { return $n } throw "Invalid port in $v : '$value'" }
    }
    return $default
}
$BackendPort  = Get-Port 'NT_BACKEND_PORT' 'NUMBERTRACE_PORT' 8000
$FrontendPort = Get-Port 'NT_FRONTEND_PORT' $null 5173

$Services = @(
    @{ Name = 'backend';  Label = 'Backend ';  Port = $BackendPort;  Host = '127.0.0.1'; Url = "http://127.0.0.1:$BackendPort";  Probe = "http://127.0.0.1:$BackendPort/api/health"; Wait = 40 },
    @{ Name = 'frontend'; Label = 'Frontend';  Port = $FrontendPort; Host = 'localhost'; Url = "http://localhost:$FrontendPort"; Probe = "http://localhost:$FrontendPort/";            Wait = 90 }
)
function Get-Service-Def([string]$name) { $Services | Where-Object { $_.Name -eq $name } }

# --- the single source of truth for the command list (help text and dispatch are both generated from it) --------------
$Commands = @(
    @{ Name = 'start';   Usage = 'nt start';   Short = 'Start backend and frontend';
       Long = @('Starts both servers hidden in the background, waits until both answer over HTTP, then opens your browser.',
                'Safe to run twice: servers that are already running are not started again.',
                'Refuses to start (and starts nothing) if a port is held by an unrelated program.',
                'Option: --no-browser   do not open the browser.') },
    @{ Name = 'stop';    Usage = 'nt stop';    Short = 'Stop both NumberTrace servers';
       Long = @('Stops only the servers that nt started (recorded in .nt\state.json). A NumberTrace you started by hand,',
                'or any other Python/Node process, is never touched.') },
    @{ Name = 'restart'; Usage = 'nt restart'; Short = 'Restart both servers';
       Long = @('Stop (managed servers only), then start both again and verify them. Option: --no-browser.') },
    @{ Name = 'status';  Usage = 'nt status';  Short = 'Check if NumberTrace is running';
       Long = @('Shows each server, its URL and whether it really answers over HTTP (not just whether a PID exists).',
                'Exit code 0 = both running, 1 = something is down. Stale records are detected and cleaned up.') },
    @{ Name = 'logs';    Usage = 'nt logs';    Short = 'Show recent backend and frontend logs';
       Long = @('Prints the end of each log (stdout and stderr). Options: backend | frontend   only that server',
                '                                                    -n 100                 number of lines (default 30)',
                'Log files live in .nt\ (backend.out.log, backend.err.log, frontend.out.log, frontend.err.log).') },
    @{ Name = 'help';    Usage = 'nt help';    Short = 'Show this help message';
       Long = @('Also: nt --help, nt -h. Never starts or stops anything.') }
)
$HelpAliases = @('help', '--help', '-h', '/?', '-?')

# --- output helpers --------------------------------------------------------------------------------------------------------
$UseColor = (-not $env:NO_COLOR) -and (-not [Console]::IsOutputRedirected)
function Say([string]$text = '', [string]$color = '') {
    if ($UseColor -and $color) { Write-Host $text -ForegroundColor $color } else { Write-Host $text }
}
function Rule([int]$n = 44) { [string][char]0x2500 * $n }
function Fail([string]$text) { Say "Error: $text" 'Red' }

function Show-Help {
    $dash = [string][char]0x2014
    Say "NumberTrace CLI $dash Command Reference" 'Cyan'
    Say (Rule)
    Say ''
    Say ('{0,-16}{1}' -f 'nt', 'Start NumberTrace and open the browser')
    foreach ($c in $Commands) { Say ('{0,-16}{1}' -f $c.Usage, $c.Short) }
    Say ''
    Say (Rule)
    Say 'Details' 'Cyan'
    foreach ($c in $Commands) {
        Say ''
        Say $c.Usage 'Yellow'
        foreach ($line in $c.Long) { Say "    $line" }
    }
    Say ''
    Say 'Common workflows' 'Cyan'
    Say '    nt                 first start of the day: starts everything and opens the browser'
    Say '    nt status          is it up?  (works from any directory)'
    Say '    nt logs backend    something looks wrong in the API: read its log'
    Say '    nt restart         after pulling changes, or when a server hangs'
    Say '    nt stop            done for today (servers keep running after you close the terminal until you do this)'
    Say ''
    Say (Rule)
    Say "Local app: http://localhost:$FrontendPort"
    Say "Backend:   http://127.0.0.1:$BackendPort"
    Say "State and logs: $StateDir"
    Say (Rule)
}

# --- process and network primitives -----------------------------------------------------------------------------------------
function Get-Cim([int]$procId) { Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue }
function Get-Stamp($cim) { if ($cim) { $cim.CreationDate.ToUniversalTime().ToString('o') } else { $null } }

function Get-Listeners([int]$port) {
    @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}
function Describe-Pid([int]$procId) {
    $c = Get-Cim $procId
    if ($c) { "$($c.Name) (pid $procId)" } else { "pid $procId" }
}

function Invoke-Probe([string]$url, [int]$timeoutSec = 2) {
    $r = @{ Code = 0; Body = '' }
    $resp = $null
    try {
        $req = [System.Net.HttpWebRequest]::Create($url)
        $req.Timeout = $timeoutSec * 1000; $req.ReadWriteTimeout = $timeoutSec * 1000; $req.Proxy = $null; $req.AllowAutoRedirect = $false
        $resp = $req.GetResponse()
    } catch [System.Net.WebException] {
        $resp = $_.Exception.Response
        if (-not $resp) { return $r }
    } catch { return $r }
    try {
        $r.Code = [int]$resp.StatusCode
        $reader = New-Object System.IO.StreamReader($resp.GetResponseStream())
        $buf = New-Object char[] 8192
        $n = $reader.Read($buf, 0, $buf.Length)
        if ($n -gt 0) { $r.Body = New-Object string ($buf, 0, $n) }
        $reader.Close()
    } catch { } finally { if ($resp) { $resp.Close() } }
    return $r
}

function Get-ProcessMap { # pid -> @{ Parent; Stamp; Name }
    $map = @{}
    foreach ($p in Get-CimInstance Win32_Process) { $map[[int]$p.ProcessId] = @{ Parent = [int]$p.ParentProcessId; Stamp = (Get-Stamp $p); Name = $p.Name; Created = $p.CreationDate } }
    return $map
}
function Test-Descendant($map, [int]$procId, [int]$ancestor) {
    $cur = $procId
    for ($i = 0; $i -lt 32 -and $map.ContainsKey($cur); $i++) {
        if ($cur -eq $ancestor) { return $true }
        $parent = $map[$cur].Parent
        if (-not $map.ContainsKey($parent) -or $map[$parent].Created -gt $map[$cur].Created) { return $false }   # recycled parent id
        $cur = $parent
    }
    return ($cur -eq $ancestor)
}
function Get-Descendants($map, [int]$rootPid) {
    $out = New-Object System.Collections.ArrayList
    foreach ($k in $map.Keys) { if ($k -ne $rootPid -and (Test-Descendant $map $k $rootPid)) { [void]$out.Add([int]$k) } }
    return $out
}

# --- state -------------------------------------------------------------------------------------------------------------------
function Load-State {
    $state = @{ backend = $null; frontend = $null }
    if (-not (Test-Path $StateFile)) { return $state }
    try {
        $raw = Get-Content -Raw -Path $StateFile | ConvertFrom-Json
        foreach ($n in 'backend', 'frontend') {
            $rec = $raw.PSObject.Properties[$n]
            if ($rec -and $rec.Value) {
                $v = $rec.Value
                $state[$n] = @{ pid = [int]$v.pid; stamp = [string]$v.stamp; listenPid = [int]$v.listenPid; listenStamp = [string]$v.listenStamp; port = [int]$v.port; started = [string]$v.started }
            }
        }
    } catch {
        Say "Note: .nt\state.json was unreadable and has been ignored." 'Yellow'
        Remove-Item -Force $StateFile -ErrorAction SilentlyContinue
    }
    return $state
}
function Save-State($state) {
    New-Item -ItemType Directory -Force $StateDir | Out-Null
    $json = ($state | ConvertTo-Json -Depth 5)
    [System.IO.File]::WriteAllText($StateFile, $json, (New-Object System.Text.UTF8Encoding($false)))
}

function Test-RecordAlive($rec, [string]$which = 'root') {
    if (-not $rec) { return $false }
    $id = if ($which -eq 'root') { $rec.pid } else { $rec.listenPid }
    $stamp = if ($which -eq 'root') { $rec.stamp } else { $rec.listenStamp }
    if (-not $id -or -not $stamp) { return $false }
    $c = Get-Cim $id
    return [bool]($c -and (Get-Stamp $c) -eq $stamp)
}
function Test-Managed($rec) { (Test-RecordAlive $rec 'root') -or (Test-RecordAlive $rec 'listen') }

# Summarise one service: running | unhealthy | external | conflict | stopped | stale
function Get-Info($svc, $state) {
    $rec = $state[$svc.Name]
    $probe = Invoke-Probe $svc.Probe
    $listeners = @(Get-Listeners $svc.Port)   # @() matters: a single listener would otherwise be a bare object without .Count
    $info = @{ Svc = $svc; Rec = $rec; Http = $probe.Code; Listeners = $listeners; State = 'stopped'; Detail = '' }
    if (Test-Managed $rec) {
        $info.State = if ($probe.Code -eq 200) { 'running' } else { 'unhealthy' }
        return $info
    }
    if ($rec) { $info.Detail = 'stale record'; $info.Stale = $true }
    if ($listeners.Count -gt 0) {
        $owner = Describe-Pid $listeners[0].OwningProcess
        $looksLikeUs = ($probe.Code -eq 200) -and ($probe.Body -match 'NumberTrace|"status"\s*:\s*"ok"')
        $info.State = if ($looksLikeUs) { 'external' } else { 'conflict' }
        $info.Detail = $owner
    }
    return $info
}

# --- starting ----------------------------------------------------------------------------------------------------------------
function Esc-Batch([string]$s) { $s.Replace('%', '%%') }

function New-RunScript($svc) {
    New-Item -ItemType Directory -Force $StateDir | Out-Null
    $out = Join-Path $StateDir "$($svc.Name).out.log"; $err = Join-Path $StateDir "$($svc.Name).err.log"
    foreach ($f in @($out, $err)) { if (Test-Path $f) { Move-Item -Force $f "$f.prev" } }
    $lines = New-Object System.Collections.ArrayList
    [void]$lines.Add('@echo off')
    # A detached process does not inherit our environment, so pass the variables the servers need (never everything).
    $names = 'PATH','PATHEXT','SystemRoot','SystemDrive','ComSpec','windir','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA',
             'HOMEDRIVE','HOMEPATH','USERNAME','USERDOMAIN','COMPUTERNAME','ProgramFiles','ProgramFiles(x86)','ProgramData',
             'ProgramW6432','CommonProgramFiles','ALLUSERSPROFILE','OS','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS'
    $passed = @{}
    foreach ($e in Get-ChildItem Env:) {
        if (($names -contains $e.Name -or $e.Name -match '^(NUMBERTRACE_|VITE_|NODE_|NPM_|npm_config_|PYTHON)') -and
            $e.Name -match '^[A-Za-z0-9_()]+$' -and $e.Value -notmatch '["\r\n]') { $passed[$e.Name] = $e.Value }
    }
    # Non-default ports: keep the pair consistent (CORS origin, API base URL). Defaults are left alone = identical to a manual start.
    if ($BackendPort -ne 8000) { $passed['NUMBERTRACE_PORT'] = "$BackendPort" }
    if ($FrontendPort -ne 5173 -and -not $passed.ContainsKey('NUMBERTRACE_FRONTEND_URL')) { $passed['NUMBERTRACE_FRONTEND_URL'] = "http://localhost:$FrontendPort" }
    if ($BackendPort -ne 8000 -and -not $passed.ContainsKey('VITE_API_BASE_URL')) { $passed['VITE_API_BASE_URL'] = "http://127.0.0.1:$BackendPort" }
    $passed['PYTHONUNBUFFERED'] = '1'
    foreach ($k in $passed.Keys) { [void]$lines.Add("set ""$k=$(Esc-Batch $passed[$k])""") }
    if ($svc.Name -eq 'backend') {
        [void]$lines.Add("cd /d ""$(Esc-Batch $BackendDir)""")
        [void]$lines.Add("""$(Esc-Batch $Python)"" -m app 1>""$(Esc-Batch $out)"" 2>""$(Esc-Batch $err)""")
    } else {
        $npm = (Get-Command npm.cmd -ErrorAction Stop).Source
        $extra = if ($FrontendPort -ne 5173) { " -- --port $FrontendPort" } else { '' }
        [void]$lines.Add("cd /d ""$(Esc-Batch $FrontendDir)""")
        [void]$lines.Add("call ""$(Esc-Batch $npm)"" run dev$extra 1>""$(Esc-Batch $out)"" 2>""$(Esc-Batch $err)""")
    }
    $path = Join-Path $StateDir "run-$($svc.Name).cmd"
    [System.IO.File]::WriteAllText($path, (($lines -join "`r`n") + "`r`n"), [System.Text.Encoding]::ASCII)
    return $path
}

function Start-Detached($svc) {
    $script = New-RunScript $svc
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }   # SW_HIDE
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = "cmd.exe /d /c call ""$script"""; CurrentDirectory = $StateDir; ProcessStartupInformation = $startup }
    if ($r.ReturnValue -ne 0) { throw "Windows could not start the $($svc.Name) process (code $($r.ReturnValue))." }
    $c = Get-Cim ([int]$r.ProcessId)
    return @{ pid = [int]$r.ProcessId; stamp = (Get-Stamp $c); listenPid = 0; listenStamp = ''; port = $svc.Port; started = (Get-Date).ToUniversalTime().ToString('o') }
}

function Show-LogTail([string]$name, [int]$lines = 12) {
    foreach ($kind in 'err', 'out') {
        $f = Join-Path $StateDir "$name.$kind.log"
        if ((Test-Path $f) -and (Get-Item $f).Length -gt 0) {
            Say "  --- $name $kind (last $lines lines) ---" 'DarkGray'
            Get-Content -Path $f -Tail $lines | ForEach-Object { Say "  $_" 'DarkGray' }
        }
    }
}

function Stop-Record($rec, [string]$label) {
    # Stops exactly what we recorded: the root process, its descendants and the recorded listener, each only if its
    # creation time still matches. Returns the number of processes stopped.
    $stopped = 0
    if (-not $rec) { return 0 }
    $map = Get-ProcessMap
    $targets = New-Object System.Collections.ArrayList
    if (Test-RecordAlive $rec 'root') {
        foreach ($d in (Get-Descendants $map $rec.pid)) { [void]$targets.Add($d) }
        [void]$targets.Add([int]$rec.pid)
    }
    if ((Test-RecordAlive $rec 'listen') -and -not $targets.Contains([int]$rec.listenPid)) {
        foreach ($d in (Get-Descendants $map $rec.listenPid)) { if (-not $targets.Contains($d)) { [void]$targets.Add($d) } }
        [void]$targets.Add([int]$rec.listenPid)
    }
    foreach ($t in $targets) {   # descendants first, root last
        try { Stop-Process -Id $t -Force -ErrorAction Stop; $stopped++ } catch { }
    }
    $deadline = (Get-Date).AddSeconds(10)
    while ((Get-Date) -lt $deadline -and ((Test-RecordAlive $rec 'root') -or (Test-RecordAlive $rec 'listen'))) { Start-Sleep -Milliseconds 200 }
    return $stopped
}

function Invoke-Start([bool]$openBrowser) {
    if (-not (Test-Path $Python)) { Fail "Python virtual environment not found: $Python"; Say '  Create it first (see README: backend setup).'; return 1 }
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { Fail 'npm.cmd was not found on PATH (is Node.js installed?).'; return 1 }
    if (-not (Test-Path (Join-Path $FrontendDir 'node_modules'))) { Fail 'frontend\node_modules is missing. Run:  cd frontend; npm.cmd install'; return 1 }

    $state = Load-State
    $infos = @{}
    foreach ($svc in $Services) { $infos[$svc.Name] = Get-Info $svc $state }

    foreach ($svc in $Services) { if ($infos[$svc.Name].Stale) { Say "Cleared a stale $($svc.Name) record (that process is gone)." 'DarkGray'; $state[$svc.Name] = $null } }

    $conflicts = @($Services | Where-Object { $infos[$_.Name].State -eq 'conflict' })
    if ($conflicts.Count -gt 0) {
        foreach ($svc in $conflicts) {
            Fail "port $($svc.Port) ($($svc.Name)) is already in use by $($infos[$svc.Name].Detail), which is not NumberTrace."
        }
        Say 'Nothing was started and nothing was stopped. Free the port or pick another one (NT_BACKEND_PORT / NT_FRONTEND_PORT).'
        Save-State $state
        return 1
    }

    $startedNow = @{}
    $notes = @{}
    foreach ($svc in $Services) {
        $i = $infos[$svc.Name]
        switch ($i.State) {
            'running'   { $notes[$svc.Name] = 'already running' }
            'unhealthy' { $notes[$svc.Name] = 'running but not answering (try: nt restart)' }
            'external'  { $notes[$svc.Name] = "already running, started outside nt ($($i.Detail)); left alone" }
            default {
                $startedNow[$svc.Name] = Start-Detached $svc
                $state[$svc.Name] = $startedNow[$svc.Name]
            }
        }
    }
    if ($startedNow.Count -gt 0) {
        Save-State $state   # record immediately so even an interrupted start can be cleaned up by `nt stop`
        Say 'Starting NumberTrace...' 'DarkGray'
        $ready = @{}
        $failure = $null
        $maxWait = 0
        foreach ($name in $startedNow.Keys) { $w = (Get-Service-Def $name).Wait; if ($w -gt $maxWait) { $maxWait = $w } }
        $deadline = (Get-Date).AddSeconds($maxWait)
        try {
        while (-not $failure) {
            foreach ($name in @($startedNow.Keys)) {
                if ($ready[$name]) { continue }
                $svc = Get-Service-Def $name
                if (-not (Test-RecordAlive $startedNow[$name] 'root')) { $failure = "$name exited during startup."; break }
                if ((Invoke-Probe $svc.Probe).Code -eq 200) { $ready[$name] = $true }
            }
            if ($failure -or $ready.Count -eq $startedNow.Count) { break }
            if ((Get-Date) -gt $deadline) {
                $late = @($startedNow.Keys | Where-Object { -not $ready[$_] })
                $failure = "$($late -join ' and ') did not become ready in time."
                break
            }
            Start-Sleep -Milliseconds 400
        }
        if (-not $failure) {   # confirm the process answering is ours, and that the API is loopback-only
            $map = Get-ProcessMap
            foreach ($name in $startedNow.Keys) {
                $svc = Get-Service-Def $name
                $rec = $startedNow[$name]
                $own = @(Get-Listeners $svc.Port | Where-Object { Test-Descendant $map ([int]$_.OwningProcess) ([int]$rec.pid) })
                if ($own.Count -eq 0) { $failure = "port $($svc.Port) is answered by a different program than the $name we started."; break }
                if ($name -eq 'backend' -and @($own | Where-Object { $_.LocalAddress -notin @('127.0.0.1', '::1') }).Count -gt 0) {
                    $failure = "the backend is listening on $($own[0].LocalAddress), not only on localhost. Refusing to keep it running."; break
                }
                $rec.listenPid = [int]$own[0].OwningProcess
                $rec.listenStamp = (Get-Stamp (Get-Cim $rec.listenPid))
            }
        }
        } catch {   # anything unexpected while waiting: treat like a failed start so nothing is left half-started
            $failure = "unexpected error while starting: $($_.Exception.Message)"
        }
        if ($failure) {
            Fail $failure
            foreach ($name in $startedNow.Keys) { Show-LogTail $name }
            foreach ($name in $startedNow.Keys) { [void](Stop-Record $startedNow[$name] $name); $state[$name] = $null }
            Save-State $state
            Say 'The servers started by this command were stopped again. Details: nt logs' 'Yellow'
            return 1
        }
        Save-State $state
    }

    Say ''
    Say 'NumberTrace' 'Cyan'
    Say (Rule 29)
    foreach ($svc in $Services) {
        $n = $svc.Name
        $extra = if ($notes[$n]) { " - $($notes[$n])" } else { '' }
        $color = if ($notes[$n] -match 'not answering') { 'Yellow' } else { 'Green' }
        $hostPort = "$($svc.Host):$($svc.Port)"
        Say ("{0}: Running ({1}){2}" -f $svc.Label.Trim().PadRight(9), $hostPort, $extra) $color
    }
    $bad = @($Services | Where-Object { $notes[$_.Name] -match 'not answering' })
    if ($bad.Count -gt 0) { return 1 }
    if ($openBrowser -and -not $env:NT_NO_BROWSER) {
        Say ''
        Say 'Opening NumberTrace...'
        try { Start-Process "http://localhost:$FrontendPort" } catch { Say "Could not open the browser: open http://localhost:$FrontendPort yourself." 'Yellow' }
    }
    return 0
}

function Invoke-Stop {
    $state = Load-State
    $any = $false
    foreach ($svc in $Services) {
        $rec = $state[$svc.Name]
        if ($rec -and (Test-Managed $rec)) {
            $n = Stop-Record $rec $svc.Name
            $still = (Test-RecordAlive $rec 'root') -or (Test-RecordAlive $rec 'listen')
            if ($still) { Fail "could not stop the $($svc.Name) (pid $($rec.pid))." } else { Say "Stopped $($svc.Name) (pid $($rec.pid))." 'Green' }
            $state[$svc.Name] = $null; $any = $true
        } elseif ($rec) {
            Say "Cleared a stale $($svc.Name) record (that process was already gone)." 'DarkGray'
            $state[$svc.Name] = $null; $any = $true
        } else {
            $i = Get-Info $svc $state
            if ($i.State -eq 'external') { Say "The $($svc.Name) on port $($svc.Port) was not started by nt ($($i.Detail)); left running." 'Yellow' }
            elseif ($i.State -eq 'conflict') { Say "Port $($svc.Port) is used by $($i.Detail), which is not part of NumberTrace; left alone." 'Yellow' }
            else { Say "The $($svc.Name) is not running." 'DarkGray' }
        }
    }
    if ($any) { Save-State $state }
    return 0
}

function Invoke-Status {
    $state = Load-State
    $down = 0
    $dirty = $false
    Say 'NumberTrace' 'Cyan'
    Say (Rule 29)
    foreach ($svc in $Services) {
        $i = Get-Info $svc $state
        $rec = $i.Rec
        $where = "$($svc.Host):$($svc.Port)"
        switch ($i.State) {
            'running'   { Say ("{0}: Running ({1})  pid {2}, HTTP 200" -f $svc.Label.Trim().PadRight(9), $where, $rec.pid) 'Green' }
            'unhealthy' { Say ("{0}: Process is up but NOT answering ({1}, HTTP {2})  pid {3}  -> nt logs / nt restart" -f $svc.Label.Trim().PadRight(9), $where, $i.Http, $rec.pid) 'Yellow'; $down++ }
            'external'  { Say ("{0}: Running ({1}), started outside nt: {2}. nt will not stop it." -f $svc.Label.Trim().PadRight(9), $where, $i.Detail) 'Green' }
            'conflict'  { Say ("{0}: Port {1} is used by {2}, which is not NumberTrace" -f $svc.Label.Trim().PadRight(9), $svc.Port, $i.Detail) 'Red'; $down++ }
            default {
                $stale = if ($i.Stale) { ' (cleared a stale record)' } else { '' }
                Say ("{0}: Stopped ({1}){2}" -f $svc.Label.Trim().PadRight(9), $where, $stale) 'DarkGray'; $down++
            }
        }
        if ($i.Stale) { $state[$svc.Name] = $null; $dirty = $true }
    }
    if ($dirty) { Save-State $state }   # status writes nothing unless it cleared a stale record
    Say ''
    Say "App: http://localhost:$FrontendPort   Logs: $StateDir"
    return $(if ($down -eq 0) { 0 } else { 1 })
}

function Invoke-Logs([string[]]$rest) {
    $which = @('backend', 'frontend'); $lines = 30
    for ($k = 0; $k -lt $rest.Count; $k++) {
        $a = $rest[$k].ToLower()
        if ($a -in @('backend', 'frontend')) { $which = @($a) }
        elseif ($a -in @('-n', '--lines') -and $k + 1 -lt $rest.Count -and ($rest[$k + 1] -as [int]) -gt 0) { $lines = [int]$rest[$k + 1]; $k++ }
        else { Fail "unknown option for 'nt logs': $($rest[$k])"; Say 'Usage: nt logs [backend|frontend] [-n LINES]'; return 1 }
    }
    foreach ($name in $which) {
        foreach ($kind in 'out', 'err') {
            $f = Join-Path $StateDir "$name.$kind.log"
            Say ("== {0} {1}  ({2})" -f $name, $(if ($kind -eq 'out') { 'stdout' } else { 'stderr' }), $f) 'Cyan'
            if (-not (Test-Path $f)) { Say '   (no log yet - has NumberTrace been started with nt?)' 'DarkGray' }
            elseif ((Get-Item $f).Length -eq 0) { Say '   (empty)' 'DarkGray' }
            else { Get-Content -Path $f -Tail $lines | ForEach-Object { Write-Host $_ } }
        }
    }
    return 0
}

# --- dispatch -----------------------------------------------------------------------------------------------------------------
$argv = @($args)
$cmd = if ($argv.Count -gt 0) { ([string]$argv[0]).ToLower() } else { 'start' }
$rest = if ($argv.Count -gt 1) { @($argv[1..($argv.Count - 1)] | ForEach-Object { [string]$_ }) } else { @() }

if ($cmd -in $HelpAliases) { Show-Help; exit 0 }

$known = @($Commands | ForEach-Object { $_.Name })
if ($cmd -notin $known) {
    Fail "unknown command '$($argv[0])'."
    Say ''
    Show-Help
    exit 1
}

$noBrowser = $false
if ($cmd -in @('start', 'restart')) {
    foreach ($a in $rest) {
        if ($a -eq '--no-browser') { $noBrowser = $true }
        else { Fail "unknown option '$a' for 'nt $cmd'. Supported: --no-browser"; exit 1 }
    }
} elseif ($cmd -in @('stop', 'status') -and $rest.Count -gt 0) {
    Fail "'nt $cmd' takes no arguments."; exit 1
}

# One launcher command at a time (prevents two simultaneous `nt start` from racing into duplicates).
$mutexName = 'Local\NumberTraceLauncher-' + ([System.BitConverter]::ToString((New-Object System.Security.Cryptography.SHA1Managed).ComputeHash([System.Text.Encoding]::UTF8.GetBytes($StateDir.ToLower()))) -replace '-', '').Substring(0, 12)
$mutex = New-Object System.Threading.Mutex($false, $mutexName)
$locked = $false
try {
    try { $locked = $mutex.WaitOne(15000) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { Fail 'another nt command is still running. Try again in a moment.'; exit 1 }
    $code = 0
    switch ($cmd) {
        'start'   { $code = Invoke-Start (-not $noBrowser) }
        'stop'    { $code = Invoke-Stop }
        'restart' { [void](Invoke-Stop); $code = Invoke-Start (-not $noBrowser) }
        'status'  { $code = Invoke-Status }
        'logs'    { $code = Invoke-Logs $rest }
        'help'    { Show-Help }
    }
} catch {
    Fail $_.Exception.Message
    $code = 1
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
exit $code
