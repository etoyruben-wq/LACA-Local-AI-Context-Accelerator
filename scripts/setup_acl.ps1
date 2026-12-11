<#
  setup_acl.ps1 — LACA 1.0.0-dev9 Hardened NTFS Enforcement (Windows 11)
  Principle: LACA_Agent NEVER opens AI_STATE/*.sqlite (neither read nor write).
    - NOACCESS on AI_STATE/ (blocks direct SQL UPDATE + SQLite WAL/SHM poisoning)
    - NOACCESS on backups/
    - ROOT_RO on $ProjectRoot (container-only non-propagating lock so agent cannot drop root .bat/.py)
    - RO on AI_OUT/ (agent reads AI_OUT/context_state.json projection only)
    - RO on CANON/, tests/, src/, AI/, scripts/
    - RW container on staging/ (no DC/DE on container) + per-contract RW_FILES_ONLY
  Verifier (operator) owns AI_STATE/, backups/, and all gate transitions.
#>

param(
    [string]$ProjectRoot  = (Resolve-Path ".").Path,
    [string]$AgentUser    = "LACA_Agent",
    [string]$VerifierUser = $env:USERNAME,
    [string]$ContractId   = "",
    [switch]$CreateAgentUser,
    [switch]$RotateCredential
)

$ErrorActionPreference = "Stop"

if ($CreateAgentUser) {
    $existing = Get-LocalUser -Name $AgentUser -ErrorAction SilentlyContinue
    if (-not $existing) {
        $pwd = -join ((48..57)+(65..90)+(97..122) | Get-Random -Count 32 | ForEach-Object {[char]$_})
        $secure = ConvertTo-SecureString $pwd -AsPlainText -Force
        New-LocalUser -Name $AgentUser -Password $secure `
            -PasswordNeverExpires -UserMayNotChangePassword -AccountNeverExpires | Out-Null
        cmdkey /add:$AgentUser /user:$AgentUser /pass:$pwd | Out-Null
        Write-Host "[+] Created $AgentUser, credential stored in Credential Manager"
    }
}
if ($RotateCredential) {
    cmdkey /delete:$AgentUser 2>$null
    Write-Host "[+] Rotated: removed cached credential for $AgentUser"
}

function Set-DirAcl {
    param(
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][ValidateSet("ROOT_RO","NOACCESS","RO","RW","RW_FILES_ONLY")]
        [string]$Mode
    )
    if (-not (Test-Path $Path)) { New-Item -ItemType Directory -Path $Path | Out-Null }
    icacls $Path /inheritance:r | Out-Null
    icacls $Path /grant "${VerifierUser}:(OI)(CI)F" `
                 /grant "SYSTEM:(OI)(CI)F" `
                 /grant "Administrators:(OI)(CI)F" | Out-Null

    switch ($Mode) {
        "ROOT_RO" {
            icacls $Path /grant "${AgentUser}:(RX)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(NP)(WD,AD,WA,WEA,DE,DC,WDAC,WO)" | Out-Null
        }
        "NOACCESS" {
            icacls $Path /deny "${AgentUser}:(OI)(CI)F" | Out-Null
        }
        "RO" {
            icacls $Path /grant "${AgentUser}:(OI)(CI)(RX)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(OI)(CI)(WD,AD,WA,WEA,DE,DC,WDAC,WO)" | Out-Null
        }
        "RW" {
            icacls $Path /grant "${AgentUser}:(OI)(CI)(RX,WD,AD,WA,WEA,DE)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(OI)(CI)(DC,WDAC,WO)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(DE)" | Out-Null
        }
        "RW_FILES_ONLY" {
            icacls $Path /grant "${AgentUser}:(OI)(CI)(RX,WD,AD,WA,WEA,DE)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(OI)(CI)(DC,WDAC,WO)" | Out-Null
            icacls $Path /deny  "${AgentUser}:(DE)" | Out-Null
        }
    }
}

Set-DirAcl -Path $ProjectRoot -Mode "ROOT_RO"

foreach ($rel in @("CANON", "tests", "src", "AI", "scripts", "docs", "examples")) {
    $p = Join-Path $ProjectRoot $rel
    if (Test-Path $p) { Set-DirAcl -Path $p -Mode "RO" }
}

$aiState = Join-Path $ProjectRoot "AI_STATE"
Set-DirAcl -Path $aiState -Mode "NOACCESS"
icacls $aiState /deny "${AgentUser}:(OI)(CI)(WD,AD,DC,DE)" | Out-Null

Set-DirAcl -Path (Join-Path $ProjectRoot "AI_OUT") -Mode "RO"
Set-DirAcl -Path (Join-Path $ProjectRoot "backups") -Mode "NOACCESS"

$stagingRoot = Join-Path $ProjectRoot "staging"
Set-DirAcl -Path $stagingRoot -Mode "RW"
if ($ContractId -ne "") {
    $contractStage = Join-Path $stagingRoot "contract-$ContractId"
    Set-DirAcl -Path $contractStage -Mode "RW_FILES_ONLY"
    Write-Host "[+] Applied per-contract RW_FILES_ONLY ACL on $contractStage for $AgentUser"
}

Write-Host ""
Write-Host "=== ACL Summary ==="
foreach ($p in @("CANON","tests","src","AI","scripts","AI_STATE","AI_OUT","backups","staging")) {
    $full = Join-Path $ProjectRoot $p
    if (Test-Path $full) {
        $acl = (icacls $full | Out-String).Trim()
        Write-Host "$p :"
        Write-Host "  $acl"
    }
}
