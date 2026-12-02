@echo off
title Meta AI Tool Launcher
cd /d "%~dp0"

if not exist "MetaAITool.exe" (
    echo [ERROR] MetaAITool.exe not found in "%~dp0"
    pause
    exit /b 1
)

start "" "%~dp0MetaAITool.exe"
