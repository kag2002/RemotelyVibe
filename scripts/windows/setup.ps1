$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = (Resolve-Path (Join-Path $ScriptDir "..\..")).Path
Set-Location $RepoDir

function Test-Python311($Exe, $ExtraArgs = @()) {
    try {
        & $Exe @ExtraArgs -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

$CreatedWithUv = $false
if ((Get-Command python -ErrorAction SilentlyContinue) -and (Test-Python311 "python")) {
    Write-Host "==> Using system python (>= 3.11) to create .venv"
    python -m venv .venv
} elseif ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-Python311 "py" @("-3.12"))) {
    Write-Host "==> Using py -3.12 to create .venv"
    py -3.12 -m venv .venv
} elseif ((Get-Command py -ErrorAction SilentlyContinue) -and (Test-Python311 "py" @("-3.11"))) {
    Write-Host "==> Using py -3.11 to create .venv"
    py -3.11 -m venv .venv
} elseif (Get-Command uv -ErrorAction SilentlyContinue) {
    Write-Host "==> Using uv to provision Python 3.12 in .venv"
    uv venv --python 3.12 --seed .venv
    uv pip install --python .venv\Scripts\python.exe -r requirements.txt
    $CreatedWithUv = $true
} else {
    Write-Error "Cần Python 3.11+ (hoặc uv). Hãy cài Python 3.12+ từ https://www.python.org/downloads/ hoặc cài uv: irm https://astral.sh/uv/install.ps1 | iex"
    exit 1
}

if (-not $CreatedWithUv) {
    $VenvPip = Join-Path $RepoDir ".venv\Scripts\pip.exe"
    $VenvPython = Join-Path $RepoDir ".venv\Scripts\python.exe"
    Write-Host "==> Upgrading pip and installing dependencies"
    & $VenvPython -m pip install --upgrade pip
    & $VenvPip install -r requirements.txt
}

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "==> Created .env from .env.example"
    Write-Host "    Hãy mở .env để điền TELEGRAM_BOT_TOKEN và ALLOWED_TELEGRAM_USER_IDS!"
} else {
    Write-Host "==> .env already exists, keeping existing file."
}

New-Item -ItemType Directory -Force -Path "logs" | Out-Null

if (-not (Get-Command gemini -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "Gợi ý (tuỳ chọn): chưa thấy Gemini CLI trên PATH."
    Write-Host "Nếu muốn dùng backend gemini_cli, cài bằng: npm install -g @google/gemini-cli"
}

Write-Host ""
Write-Host "Setup Windows hoàn tất!"
Write-Host "  - Chạy thử: .\scripts\windows\start.ps1"
Write-Host "  - Cài chạy ngầm tự động: .\scripts\windows\install_autostart.ps1"
