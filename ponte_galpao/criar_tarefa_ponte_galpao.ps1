# criar_tarefa_ponte_galpao.ps1
#
# Registra a tarefa StokkiEventos_PonteGalpao: sobe a ponte do galpao (impressao direta da etiqueta
# na Elgin) quando este usuario entra no Windows. Roda no PC do recebimento, NAO na VPS.
#
# Antes: instalar o SumatraPDF (winget install --id SumatraPDF.SumatraPDF -e) e criar o config.yaml
# a partir do config.yaml.exemplo (token + nome exato da impressora).
#
# Roda SEM administrador (schtasks /Create; Register-ScheduledTask com S4U da acesso negado).
# Arquivo so com ASCII de proposito (.ps1 sem BOM corrompe acento).
#   .\criar_tarefa_ponte_galpao.ps1
# Teste sem imprimir de verdade: py -3.11 servidor.py --modo-teste

$ErrorActionPreference = "Stop"

$TaskName = "StokkiEventos_PonteGalpao"
$Pasta    = $PSScriptRoot
# Caminho COMPLETO do py.exe (o "py" solto cai em stub da Microsoft Store).
$Python   = "C:\Windows\py.exe"

New-Item -ItemType Directory -Force -Path (Join-Path $Pasta "dados") | Out-Null

$comando = "cmd.exe /c `"`"$Python`" -3.11 `"$Pasta\servidor.py`" >> `"$Pasta\dados\ponte_task.log`" 2>&1`""
schtasks /Create /TN $TaskName /SC ONLOGON /TR $comando /RL LIMITED /F
if ($LASTEXITCODE -ne 0) { throw "schtasks falhou (codigo $LASTEXITCODE)." }

Write-Host ""
Write-Host "Tarefa '$TaskName' registrada (inicia no logon)." -ForegroundColor Green
Write-Host "Iniciar agora: schtasks /Run /TN $TaskName"
Write-Host "Ver se esta no ar: curl http://127.0.0.1:8765/saude"
Write-Host "Log: $Pasta\dados\ponte_galpao.log"
