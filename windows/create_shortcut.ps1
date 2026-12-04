# Создаёт ярлык «Радар молекул» на рабочем столе.
# Если рядом собран «Радар молекул.exe», ярлык ведёт на него, иначе на запуск через Python.
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut((Join-Path $desktop 'Радар молекул.lnk'))
$exe = Join-Path $root 'Радар молекул.exe'
if (Test-Path $exe) {
    $lnk.TargetPath = $exe
    $lnk.IconLocation = $exe + ',0'
    $lnk.WindowStyle = 1
} else {
    $lnk.TargetPath = Join-Path $root 'Запустить радар.bat'
    $lnk.IconLocation = (Join-Path $root 'molradar\app\static\icon.ico') + ',0'
    $lnk.WindowStyle = 7
}
$lnk.WorkingDirectory = $root
$lnk.Description = 'Радар молекул: рейтинг молекул по клиническим таблицам'
$lnk.Save()
Write-Host 'Готово: ярлык «Радар молекул» на рабочем столе.'
