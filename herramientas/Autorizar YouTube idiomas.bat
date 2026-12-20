@echo off
rem Saca las 4 claves de YouTube de cacharrear-idiomas (una sola vez).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autorizar_idiomas.ps1"
pause
