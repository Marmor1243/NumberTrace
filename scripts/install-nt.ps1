# Makes the `nt` command available from any directory, in every future PowerShell/cmd window, by adding this repository's
# `bin` folder to YOUR USER PATH (HKCU\Environment). Nothing else is changed: no PowerShell profile, no execution policy,
# no machine-wide setting, no administrator rights.
#
#   scripts\install-nt.ps1                 preview only (changes nothing)
#   scripts\install-nt.ps1 -Apply          add the folder to your user PATH (existing entries are kept, a backup is written)
#   scripts\install-nt.ps1 -Uninstall      preview the removal;  add -Apply to remove exactly that one entry again
#
# Run it like:  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-nt.ps1 -Apply
param(
    [switch]$Apply,
    [switch]$Uninstall,
    [string]$RegistrySubKey = 'Environment'     # only tests use another key; the default is the real user environment
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Bin = Join-Path $Root 'bin'
if (-not (Test-Path (Join-Path $Bin 'nt.cmd'))) { throw "bin\nt.cmd not found under $Root" }
$isRealEnvironment = ($RegistrySubKey -eq 'Environment')
$backupDir = if ($env:NT_STATE_DIR) { $env:NT_STATE_DIR } else { Join-Path $Root '.nt' }

$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($RegistrySubKey, $true)
if (-not $key) { throw "registry key HKCU\$RegistrySubKey not found" }
try {
    # Read the RAW value: %VARIABLES% must stay unexpanded, and the value type (REG_EXPAND_SZ) must be preserved.
    $raw = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
    $kind = [Microsoft.Win32.RegistryValueKind]::ExpandString
    if ($key.GetValueNames() -contains 'Path') { $kind = $key.GetValueKind('Path') }
    $entries = @($raw -split ';' | Where-Object { $_.Trim() })
    function Norm([string]$p) { [Environment]::ExpandEnvironmentVariables($p.Trim()).TrimEnd('\').ToLowerInvariant() }
    $mine = Norm $Bin
    $present = @($entries | Where-Object { (Norm $_) -eq $mine })

    Write-Host 'NumberTrace launcher setup' -ForegroundColor Cyan
    Write-Host "  folder with the nt command : $Bin"
    Write-Host "  your user PATH             : $($entries.Count) entries, value type $kind"
    if (-not $Uninstall) {
        if ($present.Count -gt 0) { Write-Host '  status                     : already installed, nothing to change' -ForegroundColor Green; return }
        $new = (($entries + $Bin) -join ';')
        Write-Host "  planned change             : append  $Bin  to the end of your user PATH"
    } else {
        if ($present.Count -eq 0) { Write-Host '  status                     : not installed, nothing to remove' -ForegroundColor Green; return }
        $new = (($entries | Where-Object { (Norm $_) -ne $mine }) -join ';')
        Write-Host "  planned change             : remove  $Bin  from your user PATH (all other entries stay)"
    }
    if (-not $Apply) {
        Write-Host ''
        Write-Host 'Preview only - nothing was changed. Run again with -Apply to make the change.' -ForegroundColor Yellow
        return
    }

    New-Item -ItemType Directory -Force $backupDir | Out-Null
    $backup = Join-Path $backupDir ("user-path.backup-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.txt')
    Set-Content -Path $backup -Encoding UTF8 -Value @("# user PATH before nt setup (value type: $kind)", $raw)
    $key.SetValue('Path', $new, $kind)
    Write-Host "  backup of the old value    : $backup"
    Write-Host '  done.' -ForegroundColor Green

    if ($isRealEnvironment) {
        # Tell running programs (Explorer, new terminals) that the environment changed, so new windows pick it up.
        Add-Type -Namespace NtSetup -Name Native -MemberDefinition '[System.Runtime.InteropServices.DllImport("user32.dll", SetLastError=true, CharSet=System.Runtime.InteropServices.CharSet.Auto)] public static extern System.IntPtr SendMessageTimeout(System.IntPtr hWnd, uint Msg, System.UIntPtr wParam, string lParam, uint flags, uint timeout, out System.UIntPtr result);'
        $r = [UIntPtr]::Zero
        [void][NtSetup.Native]::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, 'Environment', 2, 3000, [ref]$r)
        Write-Host ''
        if (-not $Uninstall) {
            Write-Host 'Open a NEW PowerShell window and type:  nt help' -ForegroundColor Cyan
            Write-Host "To use it in THIS window right now:    `$env:Path += ';$Bin'"
        } else {
            Write-Host 'The command disappears from new windows. This window keeps it until it is closed.'
        }
    }
} finally { $key.Close() }
