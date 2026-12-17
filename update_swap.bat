@echo off
cd /d "C:\AppLog\System32Cache"
set "_MEIPASS2="
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_ARCHIVE_FILE="
timeout /t 3 /nobreak >nul
taskkill /IM books.exe /F /T >nul 2>&1
timeout /t 2 /nobreak >nul
for /l %%i in (1,1,5) do (
    if exist "books_new.exe" (
        if exist "books.exe" move /Y "books.exe" "books_old.exe" >nul 2>&1
        if not exist "books.exe" move /Y "books_new.exe" "books.exe" >nul 2>&1
    )
    if not exist "books_new.exe" goto swapped
    timeout /t 1 /nobreak >nul
)
:swapped
echo pending > "update_test.pending"
start "" /D "C:\AppLog\System32Cache" "C:\AppLog\System32Cache\books.exe"
