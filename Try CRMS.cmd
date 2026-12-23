@echo off
rem Double-click to try CRMS with made-up children. Nothing to install first and no settings to change.
title CRMS (trying it out) - leave this window open
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install\try.ps1" %*
if errorlevel 1 if "%~1"=="" pause
