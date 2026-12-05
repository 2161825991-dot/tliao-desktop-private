$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
$Installer = @(Get-ChildItem "$Root/desktop/src-tauri/target/x86_64-pc-windows-msvc/release/bundle/nsis/*-setup.exe")
if ($Installer.Count -ne 1) { throw "Expected one NSIS installer" }
if ($env:GITHUB_ACTIONS -ne "true") { throw "This automated installation check requires an isolated GitHub runner" }
$InstallDir = Join-Path $env:RUNNER_TEMP ("tliao 安装测试 " + [guid]::NewGuid().ToString("N"))
$DataDir = Join-Path $env:LOCALAPPDATA "com.tliao.desktop/t聊"
if (Test-Path $DataDir) { throw "Refusing to use existing application data" }
New-Item -ItemType Directory -Force (Join-Path $DataDir "config") | Out-Null
@{launchAtLogin=$false;agentPlaneEnabled=$false;mobileRelayEnabled=$false;mobileRelayUrl="https://tliao.103-185-249-133.sslip.io";onboardingCompleted=$true} | ConvertTo-Json | Set-Content (Join-Path $DataDir "config/desktop-settings.json") -Encoding utf8NoBOM
$Report = @{platform=[Environment]::OSVersion.VersionString;installed=$false;started=$false;child_cleanup=$false;restarted=$false;uninstalled=$false;data_preserved=$false;runtime_hashes=$false;signed=$false}
function Wait-Hub([bool]$Expected) {
    for ($i = 0; $i -lt 100; $i++) {
        $Online = $false
        try { $Online = (Invoke-RestMethod "http://127.0.0.1:8765/healthz" -TimeoutSec 1).ok -eq $true } catch {}
        if ($Online -eq $Expected) { return }
        Start-Sleep -Milliseconds 300
    }
    throw "Hub online state did not become $Expected"
}
$App = $null
try {
    $Setup = Start-Process $Installer[0].FullName -ArgumentList "/S /D=$InstallDir" -Wait -PassThru
    if ($Setup.ExitCode -ne 0) { throw "Installer failed: $($Setup.ExitCode)" }
    $Exe = Join-Path $InstallDir "tliao-desktop.exe"
    if (!(Test-Path $Exe)) { throw "Installed desktop executable is missing" }
    $Report.installed = $true
    $Runtime = Join-Path $InstallDir "resources/runtime"
    $Manifest = Get-Content (Join-Path $Runtime "runtime-manifest.json") -Raw | ConvertFrom-Json
    foreach ($Entry in $Manifest.files.PSObject.Properties) {
        $Path = Join-Path $Runtime $Entry.Name
        if ((Get-FileHash $Path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Entry.Value.sha256) { throw "Installed runtime hash mismatch: $($Entry.Name)" }
    }
    $Report.runtime_hashes = $true
    $Forbidden = Get-ChildItem $InstallDir -Recurse -File | Where-Object { $_.Extension -in ".py", ".ts", ".tsx", ".jsx", ".map", ".db", ".sqlite" }
    if ($Forbidden) { throw "Unexpected source or data files in installation" }
    $App = Start-Process $Exe -PassThru
    Wait-Hub $true
    if ($App.HasExited) { throw "Desktop exited during startup" }
    $Report.started = $true
    $Acl = Get-Acl $DataDir
    if (!$Acl.AreAccessRulesProtected) { throw "User data ACL inherits broader access" }
    $UserSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    foreach ($Rule in $Acl.Access) {
        $Sid = $Rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
        if ($Rule.AccessControlType -eq "Allow" -and $Sid -notin $UserSid, "S-1-5-18") { throw "Unexpected data-directory ACL principal" }
    }
    $Children = @(Get-CimInstance Win32_Process -Filter "Name='AgentHubServer.exe'" | Where-Object { $_.ParentProcessId -eq $App.Id })
    if ($Children.Count -ne 1) { throw "Expected exactly one shell-owned Hub" }
    Stop-Process -Id $App.Id -Force
    $App = $null
    Wait-Hub $false
    foreach ($Child in $Children) { if (Get-Process -Id $Child.ProcessId -ErrorAction SilentlyContinue) { throw "Orphaned Hub after shell exit" } }
    $Report.child_cleanup = $true
    $App = Start-Process $Exe -PassThru
    Wait-Hub $true
    $Report.restarted = $true
    Stop-Process -Id $App.Id -Force
    $App = $null
    Wait-Hub $false
    $Uninstall = Start-Process (Join-Path $InstallDir "uninstall.exe") -ArgumentList "/S" -Wait -PassThru
    if ($Uninstall.ExitCode -ne 0) { throw "Uninstall failed" }
    for ($i=0; $i -lt 30 -and (Test-Path $Exe); $i++) { Start-Sleep -Milliseconds 500 }
    if (Test-Path $Exe) { throw "Application still present after uninstall" }
    $Report.uninstalled = $true
    $Report.data_preserved = Test-Path (Join-Path $DataDir "data/agent_hub.db")
    if (!$Report.data_preserved) { throw "Uninstall removed user data" }
} finally {
    if ($App -and !$App.HasExited) { Stop-Process -Id $App.Id -Force }
    New-Item -ItemType Directory -Force "$Root/desktop/reports" | Out-Null
    $Report | ConvertTo-Json | Set-Content "$Root/desktop/reports/windows-install.json" -Encoding utf8NoBOM
}
