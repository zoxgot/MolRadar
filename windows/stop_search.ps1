# Полная остановка поиска молекул. Работает, даже если файлы программы уже удалены.
# 1) удаляет задачу планировщика Windows «Радар молекул - поиск» (она запускала поиск каждый час);
# 2) завершает процессы поиска (Радар молекул.exe / RadarMolekul.exe / python -m molradar);
# 3) выключает расписание в «Документы\Радар молекул\schedule.json» и убирает scan.lock.
# Отчёты, срезы и допущения не удаляются.
$ErrorActionPreference = 'Continue'
$task = 'Радар молекул - поиск'
Write-Host '1. Задача планировщика Windows'
$found = $false
try {
    $t = Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -like 'Радар молекул*' }
    foreach ($x in $t) {
        $found = $true
        Stop-ScheduledTask -TaskName $x.TaskName -TaskPath $x.TaskPath -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $x.TaskName -TaskPath $x.TaskPath -Confirm:$false -ErrorAction Stop
        Write-Host "   удалена: $($x.TaskPath)$($x.TaskName)"
    }
} catch {
    schtasks /End /TN "$task" 2>$null | Out-Null
    schtasks /Delete /TN "$task" /F 2>$null
    if ($LASTEXITCODE -eq 0) { $found = $true; Write-Host "   удалена: $task" }
}
if (-not $found) { Write-Host '   задачи нет (уже удалена)' }

Write-Host '2. Процессы поиска'
$docs = [Environment]::GetFolderPath('MyDocuments')
$data = if ($env:MOLRADAR_DATA) { $env:MOLRADAR_DATA } else { Join-Path $docs 'Радар молекул' }
if (Test-Path $data) { Set-Content -Path (Join-Path $data 'scan.stop') -Value (Get-Date -Format s) -Encoding UTF8 }
Start-Sleep -Seconds 3
$killed = 0
$procs = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -in @('Радар молекул.exe', 'RadarMolekul.exe') -or
    ($_.Name -match '^(pythonw?|py)\.exe$' -and $_.CommandLine -and $_.CommandLine -match 'molradar')
}
foreach ($p in $procs) {
    if ($p.ProcessId -eq $PID) { continue }
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    Write-Host "   завершён: $($p.Name) (PID $($p.ProcessId))"
    $killed++
}
if ($killed -eq 0) { Write-Host '   процессов поиска нет' }

Write-Host '3. Настройки расписания'
if (Test-Path $data) {
    $sch = Join-Path $data 'schedule.json'
    if (Test-Path $sch) {
        try {
            $cfg = Get-Content $sch -Raw -Encoding UTF8 | ConvertFrom-Json
            $cfg.enabled = $false
            $json = $cfg | ConvertTo-Json
            [IO.File]::WriteAllText($sch, $json, (New-Object Text.UTF8Encoding $false))
            Write-Host "   расписание выключено: $sch"
        } catch { Write-Host "   не удалось изменить $sch : $_" }
    } else { Write-Host '   расписание не было включено' }
    Remove-Item (Join-Path $data 'scan.lock') -Force -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $data 'scan.stop') -Force -ErrorAction SilentlyContinue
    Write-Host "   папка данных (отчёты сохранены): $data"
} else { Write-Host "   папки данных нет: $data" }
Write-Host ''
Write-Host 'Готово: поиск остановлен и больше не запустится сам.'
Write-Host 'Включить снова: в программе «Найти молекулы» → «искать автоматически» и «Включить еженедельный поиск.bat».'
