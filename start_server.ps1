# Khoi dong Cabin Translate Backend + Web Tester (http://localhost:8000)
# Tu dong chon .venv\Scripts\uvicorn.exe de chay on dinh trong ca IDE lan Terminal ngoai
$BackendDir = Join-Path $PSScriptRoot "backend"
Set-Location $BackendDir

$VenvUvicorn = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
if (Test-Path $VenvUvicorn) {
    & $VenvUvicorn app.main:app --host 0.0.0.0 --port 8000
} else {
    $UvExe = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $UvExe) {
        & $UvExe run uvicorn app.main:app --host 0.0.0.0 --port 8000
    } else {
        uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
    }
}
