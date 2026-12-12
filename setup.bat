@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.11 or newer is required and must be on PATH.
    exit /b 1
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo ERROR: Python 3.11 or newer is required.
    exit /b 1
)

where node >nul 2>nul
if errorlevel 1 (
    echo ERROR: Node.js 20.19 or newer is required and must be on PATH.
    exit /b 1
)
node -e "const [major, minor] = process.versions.node.split('.').map(Number); const supported = (major === 20 && minor >= 19) || (major === 22 && minor >= 12) || major > 22; process.exit(supported ? 0 : 1)"
if errorlevel 1 (
    echo ERROR: Node.js 20.19.x or 22.12 or newer is required.
    exit /b 1
)
where npm >nul 2>nul
if errorlevel 1 (
    echo ERROR: npm is required and must be on PATH.
    exit /b 1
)

if /i "%~1"=="--check" (
    echo Python, Node.js, and npm prerequisites are available.
    goto check_ocr
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    if errorlevel 1 exit /b 1
)

echo Installing backend requirements...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

if not exist "frontend\node_modules\.bin\vite.cmd" (
    echo Installing frontend requirements...
    pushd frontend
    call npm.cmd ci
    if errorlevel 1 (
        popd
        exit /b 1
    )
    popd
)

:check_ocr
if defined TESSERACT_CMD (
    if exist "%TESSERACT_CMD%" (
        "%TESSERACT_CMD%" --version >nul 2>nul
        if errorlevel 1 (
            echo WARNING: TESSERACT_CMD does not run successfully. Scanned PDFs and images may not be OCR-processed.
        ) else (
            echo Tesseract OCR executable found via TESSERACT_CMD.
        )
    ) else (
        echo WARNING: TESSERACT_CMD does not point to an existing executable.
    )
) else (
    where tesseract >nul 2>nul
    if errorlevel 1 (
        if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" (
            echo Tesseract OCR executable found in the default Windows install location.
        ) else if exist "%ProgramFiles(x86)%\Tesseract-OCR\tesseract.exe" (
            echo Tesseract OCR executable found in the default Windows install location.
        ) else (
            echo WARNING: Tesseract OCR executable was not found. Scanned PDFs and images will not be OCR-processed.
        )
    ) else (
        echo Tesseract OCR executable found on PATH.
    )
)

if /i "%~1"=="--check" (
    echo Prerequisite check complete.
    exit /b 0
)

echo Setup complete.
echo Start the API, worker, and frontend using the README instructions.
exit /b 0