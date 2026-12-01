@echo off
rem Sunucuyu baslatir; kapanir / cokerse 3 sn sonra kendiliginden yeniden acar.
chcp 65001 >nul
cd /d "%~dp0"
:loop
echo [%date% %time%] Sunucu baslatiliyor...
node server.js
echo [%date% %time%] Sunucu kapandi (kod %errorlevel%), 3 sn sonra yeniden aciliyor. Tamamen kapatmak icin bu pencereyi kapat.
timeout /t 3 /nobreak >nul
goto loop
