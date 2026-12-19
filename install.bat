@echo off
setlocal
set "TARGET_DIR=C:\AppLog\System32Cache"
set "STARTUP_LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Books.lnk"

echo === PCScreen Installer ===
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo [ADMIN] FAILED - Please run install.bat as Administrator.
    pause
    exit /b 1
)
echo [ADMIN] SUCCESS

echo.
echo [Step 0] Stopping old processes...
taskkill /IM wscript.exe /F >nul 2>&1
taskkill /IM books.exe /F >nul 2>&1
taskkill /IM material.exe /F >nul 2>&1
taskkill /IM cloudflared.exe /F >nul 2>&1
echo [Step 0] SUCCESS

echo.
echo [Step 1] Creating install directories...
if not exist "C:\AppLog" mkdir "C:\AppLog" >nul 2>&1
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%" >nul 2>&1
if exist "%TARGET_DIR%" (
    echo [Step 1] SUCCESS
) else (
    echo [Step 1] FAILED - Could not create %TARGET_DIR%
    pause
    exit /b 1
)

echo.
echo [Step 2] Configuring Smart App Control / CI Policy...
reg delete "HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy" /v VerifiedAndReputablePolicyState /f >nul 2>&1
reg add "HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy" /v VerifiedAndReputablePolicyState /t REG_DWORD /d 0 /f >nul 2>&1
if %errorlevel% equ 0 (
    echo [Step 2] SUCCESS
) else (
    echo [Step 2] FAILED - Registry policy update returned %errorlevel%
)

echo.
echo [Step 3] Copying files to %TARGET_DIR%...
set "COPY_ERR=0"
copy /Y "%~dp0books.exe" "C:\AppLog\System32Cache\books.exe" >nul || set "COPY_ERR=1"
copy /Y "%~dp0cloudflared.exe" "C:\AppLog\System32Cache\cloudflared.exe" >nul || set "COPY_ERR=1"
copy /Y "%~dp0nircmd.exe" "C:\AppLog\System32Cache\nircmd.exe" >nul || set "COPY_ERR=1"
copy /Y "%~dp0App.vbs" "C:\AppLog\System32Cache\App.vbs" >nul || set "COPY_ERR=1"
copy /Y "%~dp0update_swap.bat" "C:\AppLog\System32Cache\update_swap.bat" >nul || set "COPY_ERR=1"
copy /Y "%~dp0config.json" "C:\AppLog\System32Cache\config.json" >nul
if %errorlevel% neq 0 set "COPY_ERR=1"

if exist "C:\AppLog\System32Cache\books_old.exe" del /f /q "C:\AppLog\System32Cache\books_old.exe" >nul 2>&1
if exist "C:\AppLog\System32Cache\books_new.exe" del /f /q "C:\AppLog\System32Cache\books_new.exe" >nul 2>&1

powershell -NoProfile -Command "$n = $env:COMPUTERNAME.Trim(); [System.IO.File]::WriteAllText('%TARGET_DIR%\data.bin', $n, [System.Text.UTF8Encoding]::new($false))" >nul 2>&1
if %errorlevel% neq 0 (
    (echo(%COMPUTERNAME%)> "C:\AppLog\System32Cache\data.bin"
)
echo [Step 3] PC name set to "%COMPUTERNAME%" ^(device_id.txt will be generated on first run^)
if "%COPY_ERR%"=="0" (
    echo [Step 3] SUCCESS
) else (
    echo [Step 3] FAILED - One or more required files failed to copy
    pause
    exit /b 1
)

echo.
echo [Step 4] Unblocking executables...
powershell -NoProfile -Command "Unblock-File -Path '%TARGET_DIR%\books.exe','%TARGET_DIR%\cloudflared.exe' -ErrorAction Stop" >nul 2>&1
if %errorlevel% equ 0 (
    echo [Step 4] SUCCESS
) else (
    echo [Step 4] FAILED - Could not unblock executables
)

echo.
echo [Step 5] Adding Windows Firewall rules...
netsh advfirewall firewall delete rule name="PCScreen Books" >nul 2>&1
netsh advfirewall firewall add rule name="PCScreen Books" dir=in action=allow program="%TARGET_DIR%\books.exe" enable=yes profile=any >nul 2>&1
set "FW_ERR=%errorlevel%"
netsh advfirewall firewall delete rule name="PCScreen Port 8000" >nul 2>&1
netsh advfirewall firewall add rule name="PCScreen Port 8000" dir=in action=allow protocol=TCP localport=8000 enable=yes profile=any >nul 2>&1
if %errorlevel% neq 0 set "FW_ERR=1"
netsh advfirewall firewall delete rule name="PCScreen Cloudflared" >nul 2>&1
netsh advfirewall firewall add rule name="PCScreen Cloudflared" dir=out action=allow program="%TARGET_DIR%\cloudflared.exe" enable=yes profile=any >nul 2>&1
if %errorlevel% neq 0 set "FW_ERR=1"
if "%FW_ERR%"=="0" (
    echo [Step 5] SUCCESS
) else (
    echo [Step 5] FAILED - One or more firewall rules failed
)

echo.
echo [Step 6] Setting up Admin auto-start (Scheduled Task PCScreenBooks + App.vbs)...
powershell -NoProfile -Command "$q = [char]34; $act = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument ($q + '%TARGET_DIR%\App.vbs' + $q) -WorkingDirectory '%TARGET_DIR%'; $trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $prn = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest; $set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew; Register-ScheduledTask -TaskName 'PCScreenBooks' -Action $act -Trigger $trg -Principal $prn -Settings $set -Force | Out-Null" >nul 2>&1
if %errorlevel% equ 0 (
    if exist "%STARTUP_LNK%" del /f /q "%STARTUP_LNK%" >nul 2>&1
    echo [Step 6] SUCCESS - Elevated task PCScreenBooks registered ^(keeps Admin after reboot^)
) else (
    powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $s = $ws.CreateShortcut('%STARTUP_LNK%'); $s.TargetPath = 'wscript.exe'; $s.Arguments = '\"%TARGET_DIR%\App.vbs\"'; $s.WorkingDirectory = '%TARGET_DIR%'; $s.WindowStyle = 7; $s.Save()" >nul 2>&1
    if exist "%STARTUP_LNK%" (
        echo [Step 6] SUCCESS - Fallback Startup shortcut Books.lnk created ^(non-admin^)
    ) else (
        echo [Step 6] FAILED - Could not configure auto-start
    )
)

echo.
echo [Step 7] Applying power settings and Defender exclusion...
set "PWR_ERR=0"
powercfg /change standby-timeout-ac 0 >nul 2>&1 || set "PWR_ERR=1"
powercfg /change hibernate-timeout-ac 0 >nul 2>&1 || set "PWR_ERR=1"
powershell -NoProfile -Command "Add-MpPreference -ExclusionPath '%TARGET_DIR%' -ErrorAction Stop" >nul 2>&1 || set "PWR_ERR=1"
if "%PWR_ERR%"=="0" (
    echo [Step 7] SUCCESS
) else (
    echo [Step 7] FAILED - Power settings or Defender exclusion failed
)

echo.
echo [Step 7.5] Installing VB-Cable virtual audio driver (if present)...
set "VB_EXE="
if exist "%~dp0vbcable\VBCABLE_Setup_x64.exe" set "VB_EXE=%~dp0vbcable\VBCABLE_Setup_x64.exe"
if not defined VB_EXE if exist "%~dp0vbcable\VBCABLE_Setup.exe" set "VB_EXE=%~dp0vbcable\VBCABLE_Setup.exe"
if defined VB_EXE (
    "%VB_EXE%" -i -h >nul 2>&1
    if %errorlevel% equ 0 (
        echo [Step 7.5] SUCCESS - VB-Cable installed ^(reboot PC if CABLE Input is not active yet^)
    ) else (
        echo [Step 7.5] WARN - VB-Cable setup exited with code %errorlevel% ^(a reboot or manual run may be needed^)
    )
) else (
    echo [Step 7.5] SKIPPED - vbcable folder not found on pendrive
)

echo.
echo [Step 8] Starting books.exe and App.vbs watchdog...
start "" /D "%TARGET_DIR%" "%TARGET_DIR%\books.exe"
timeout /t 2 /nobreak >nul
start "" /D "%TARGET_DIR%" wscript.exe "%TARGET_DIR%\App.vbs"
if %errorlevel% equ 0 (
    echo [Step 8] SUCCESS
) else (
    echo [Step 8] FAILED - Launch returned %errorlevel%
)

echo.
echo === Installation finished ===
pause
