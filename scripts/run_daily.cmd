@echo off
rem CareerPilot AI - one daily discovery run (reads job postings only; never applies).
rem Not scheduled automatically. See README "Coverage report and daily run".
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m careerpilot daily
