@echo off
REM Prompt to STEP — environment setup
REM Requires: conda on PATH (install Miniconda from https://docs.conda.io/en/latest/miniconda.html)

where conda >nul 2>nul
if errorlevel 1 (
    echo ERROR: 'conda' is not on PATH.
    echo Install Miniconda from https://docs.conda.io/en/latest/miniconda.html,
    echo then re-open your shell and run this script again.
    exit /b 1
)

echo Installing pythonocc-core from conda-forge...
call conda install -c conda-forge pythonocc-core -y || exit /b 1

echo Installing anthropic SDK...
pip install anthropic || exit /b 1

echo.
echo Setup complete.
echo Set ANTHROPIC_API_KEY in your environment, then run:
echo   python generate.py "your part description here"
