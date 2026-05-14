@echo off
REM Deploy the latest code to Fly.io.
REM Prereqs (one-time): fly auth login, fly launch (or `fly apps create prompt-to-step`),
REM and `fly secrets set ANTHROPIC_API_KEY=sk-ant-...`

where fly >nul 2>nul
if errorlevel 1 (
    echo ERROR: 'fly' CLI not found on PATH.
    echo Install it from https://fly.io/docs/hands-on/install-flyctl/
    exit /b 1
)

fly deploy
