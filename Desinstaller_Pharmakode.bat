@echo off
chcp 65001 >nul
title Désinstallation Pharmakode Agent

if not exist "%~dp0uninstall.ps1" (
    echo [ERREUR] Fichier uninstall.ps1 introuvable.
    echo Veuillez d'abord extraire tout le dossier ZIP avant de lancer la désinstallation.
    pause
    exit /b 1
)

net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath \"%~f0\" -Verb RunAs"
    exit /b
)

cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1"
echo.
pause
