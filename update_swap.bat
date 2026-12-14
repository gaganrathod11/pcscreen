@echo off
cd /d "C:\AppLog\System32Cache"
timeout /t 3 /nobreak >nul
taskkill /IM books.exe /F >nul 2>&1
timeout /t 1 /nobreak >nul
if exist "books.exe" move /Y "books.exe" "books_old.exe" >nul 2>&1
if exist "books_new.exe" move /Y "books_new.exe" "books.exe" >nul 2>&1
echo pending > "update_test.pending"
start "" /D "C:\AppLog\System32Cache" "C:\AppLog\System32Cache\books.exe"
