# Build automatizado do instalador Windows — Rede Nordestina PDV
# Uso (PowerShell no Windows 10/11):
#   Set-ExecutionPolicy -Scope Process Bypass
#   .\windows\build_windows.ps1

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Rede Nordestina PDV — Build Windows ===" -ForegroundColor Yellow

# 1. Ambiente virtual
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "[1/6] Criando ambiente virtual..."
    python -m venv .venv
}
$Py = ".\.venv\Scripts\python.exe"
$Pip = ".\.venv\Scripts\pip.exe"

# 2. Dependências
Write-Host "[2/6] Instalando dependências..."
& $Py -m pip install --upgrade pip
& $Pip install -r requirements.txt pyinstaller

# 3. Testes automatizados (não empacota se houver falha!)
Write-Host "[3/6] Executando testes automatizados..."
& $Py -m pytest -q
if ($LASTEXITCODE -ne 0) {
    throw "Testes falharam! Build abortado para evitar instalador com erro."
}

# 4. Ícone multi-tamanho
Write-Host "[4/6] Gerando ícone assets\app.ico..."
& $Py windows\generate_icon.py

# 5. PyInstaller (--onedir)
Write-Host "[5/6] Empacotando executável com PyInstaller..."
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" }
if (Test-Path "build") { Remove-Item -Recurse -Force "build" }
& $Py -m PyInstaller --noconfirm windows\RedeNordestinaPDV.spec
if ($LASTEXITCODE -ne 0) {
    throw "Falha no PyInstaller."
}

# 6. Inno Setup (Setup.exe)
Write-Host "[6/6] Gerando instalador RedeNordestina-Setup.exe..."
$Iscc = (Get-Command iscc -ErrorAction SilentlyContinue).Source
if (-not $Iscc) {
    $Candidates = @(
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    foreach ($c in $Candidates) {
        if (Test-Path $c) { $Iscc = $c; break }
    }
}
if (-not $Iscc) {
    Write-Warning "Inno Setup 6 não encontrado! Instale via 'winget install JRSoftware.InnoSetup' e rode novamente."
    Write-Host "Pasta portátil pronta em: dist\RedeNordestinaPDV\RedeNordestinaPDV.exe" -ForegroundColor Green
    exit 0
}

& $Iscc "windows\installer.iss"
if ($LASTEXITCODE -ne 0) {
    throw "Falha ao compilar instalador com Inno Setup."
}

Write-Host ""
Write-Host "CONCLUIDO! Instalador pronto em:" -ForegroundColor Green
Write-Host "  $Root\dist_installer\RedeNordestina-Setup.exe" -ForegroundColor Cyan
