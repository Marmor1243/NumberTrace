# Tests scripts\install-nt.ps1 against a THROWAWAY registry key (HKCU\Software\NumberTraceInstallerTest), never your real PATH.
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\test-installer.ps1
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Install = Join-Path $PSScriptRoot 'install-nt.ps1'
$sub = 'Software\NumberTraceInstallerTest'
$bin = Join-Path $Root 'bin'
$results = New-Object System.Collections.ArrayList
function Check([string]$name, [bool]$ok, [string]$detail = '') { [void]$results.Add($ok); if ($ok) { Write-Host "PASS  $name" -ForegroundColor Green } else { Write-Host "FAIL  $name -> $detail" -ForegroundColor Red } }

$realBefore = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment').GetValue('Path', '', 'DoNotExpandEnvironmentNames')
$tmp = Join-Path $env:TEMP ('nt-installer-test-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
$env:NT_STATE_DIR = $tmp      # backups go here, not into the repository
try {
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($sub, $false)
    $k = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey($sub)
    $original = '%USERPROFILE%\bin;C:\Tools;D:\Other Stuff\bin'
    $k.SetValue('Path', $original, [Microsoft.Win32.RegistryValueKind]::ExpandString); $k.Close()
    function Raw { $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($sub); $v = $k.GetValue('Path', '', 'DoNotExpandEnvironmentNames'); $kind = $k.GetValueKind('Path'); $k.Close(); @{ Value = $v; Kind = "$kind" } }

    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub | Out-String
    Check 'preview: changes nothing and says so' ((Raw).Value -eq $original -and $o -match 'Preview only')

    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub -Apply | Out-String
    $r = Raw
    Check 'apply: appends the folder and keeps every existing entry in order' ($r.Value -eq "$original;$bin")
    Check 'apply: keeps %VARIABLES% unexpanded and the value type (REG_EXPAND_SZ)' ($r.Value -match '%USERPROFILE%' -and $r.Kind -eq 'ExpandString')
    $backups = @(Get-ChildItem $tmp -Filter 'user-path.backup-*.txt' -ErrorAction SilentlyContinue)
    Check 'apply: writes a backup containing the previous value' ($backups.Count -eq 1 -and ((Get-Content $backups[0].FullName -Raw) -match [regex]::Escape($original)))

    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub -Apply | Out-String
    Check 'apply twice: idempotent (no duplicate entry)' ((Raw).Value -eq "$original;$bin" -and $o -match 'already installed')

    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub -Uninstall | Out-String
    Check 'uninstall preview: changes nothing' ((Raw).Value -eq "$original;$bin")
    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub -Uninstall -Apply | Out-String
    Check 'uninstall: removes exactly our entry and restores the original value' ((Raw).Value -eq $original -and (Raw).Kind -eq 'ExpandString')

    # a trailing-slash / different-case spelling of our folder counts as installed
    $k = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey($sub, $true); $k.SetValue('Path', "C:\Tools;" + $bin.ToUpper() + '\', [Microsoft.Win32.RegistryValueKind]::ExpandString); $k.Close()
    $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $Install -RegistrySubKey $sub -Apply | Out-String
    Check 'recognises the folder regardless of case or a trailing backslash' ($o -match 'already installed')
}
finally {
    [Microsoft.Win32.Registry]::CurrentUser.DeleteSubKeyTree($sub, $false)
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
$realAfter = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment').GetValue('Path', '', 'DoNotExpandEnvironmentNames')
Check 'your real user PATH was not touched by this test' ($realAfter -eq $realBefore)
$bad = @($results | Where-Object { -not $_ }).Count
Write-Host "`n$($results.Count - $bad)/$($results.Count) installer checks passed" -ForegroundColor $(if ($bad) { 'Red' } else { 'Green' })
exit $(if ($bad) { 1 } else { 0 })
