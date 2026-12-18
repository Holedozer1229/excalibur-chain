@echo off
setlocal
echo Building AetherionEXCAL and EXCAL-Wallet Windows release installers...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_all_release_binaries.ps1"
exit /b %errorlevel%
