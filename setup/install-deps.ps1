# ldc1.0 依赖安装脚本
# 作用：安装本地模型服务（Ollama）并拉取默认模型，让 ldc1.0 装好后即可对话。
# 用法：右键本文件 ->「使用 PowerShell 运行」

$ErrorActionPreference = "Stop"
$model = "qwen3:8b"

function Test-Ollama {
    try { return (ollama --version 2>$null) -ne $null } catch { return $false }
}

Write-Host "==> 检查 Ollama" -ForegroundColor Cyan
if (-not (Test-Ollama)) {
    Write-Host "未检测到 Ollama，开始下载安装包..." -ForegroundColor Yellow
    $setup = Join-Path $env:TEMP "OllamaSetup.exe"
    Invoke-WebRequest -Uri "https://ollama.com/download/OllamaSetup.exe" -OutFile $setup -UseBasicParsing
    Write-Host "开始静默安装..." -ForegroundColor Yellow
    Start-Process -FilePath $setup -ArgumentList "/SILENT" -Wait
    $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
    Start-Sleep -Seconds 5
} else {
    Write-Host "已安装 Ollama" -ForegroundColor Green
}

Write-Host "==> 确认服务在线" -ForegroundColor Cyan
$ok = $false
foreach ($i in 1..20) {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 3 | Out-Null
        $ok = $true; break
    } catch {
        Start-Sleep -Seconds 3
    }
}
if (-not $ok) {
    Write-Host "服务未自动启动，尝试手动拉起..." -ForegroundColor Yellow
    Start-Process -FilePath "ollama" -ArgumentList "serve" -WindowStyle Hidden
    Start-Sleep -Seconds 8
}

Write-Host "==> 拉取模型 $model（约 5GB，请耐心等待）" -ForegroundColor Cyan
ollama pull $model

Write-Host ""
Write-Host "完成！现在可以打开 ldc1.0 使用了。" -ForegroundColor Green
Write-Host "模型服务地址：http://127.0.0.1:11434   模型：$model"
Write-Host ""
Write-Host "提示：如需本地生图，请另行安装 ComfyUI（可选），并在设置页确认模型目录。" -ForegroundColor DarkGray
Read-Host "按回车退出"
