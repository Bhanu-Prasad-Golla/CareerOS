@echo off
rem CareerPilot AI - fresh-jobs scan (reads job postings only; never applies).
rem Designed for every 4 hours. Not scheduled automatically. See README.
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m careerpilot scan
