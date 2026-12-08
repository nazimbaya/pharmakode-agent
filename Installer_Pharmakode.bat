@echo off
chcp 65001 >nul
title Installation Pharmakode Agent

if not exist "%~dp0install.ps1" (
    echo [ERREUR] Fichier install.ps1 introuvable.
    echo Veuillez d'abord extraire tout le dossier ZIP avant de lancer l'installation.
    pause
    exit /b 1
)

net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath \"%~f0\" -Verb RunAs"
    exit /b
)

cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
echo.
pause
