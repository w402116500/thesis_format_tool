@echo off
setlocal EnableExtensions
chcp 65001 >nul

rem Start Thesis Format Tool desktop client from this repository.
rem Usage:
rem   double-click this file to open the desktop GUI
rem   start_project.bat smoke
rem   start_project.bat phase110 "template.docx" "thesis.docx" "output_dir"

cd /d "%~dp0"

echo [ThesisFormatTool] Project root: %CD%

set "PYTHON_EXE="
set "PYTHON_ARGS="
if exist "%CD%\.venv\Scripts\python.exe" set "PYTHON_EXE=%CD%\.venv\Scripts\python.exe"
if not defined PYTHON_EXE if exist "%CD%\.venv-package\Scripts\python.exe" set "PYTHON_EXE=%CD%\.venv-package\Scripts\python.exe"
if not defined PYTHON_EXE (
  where py >nul 2>nul
  if not errorlevel 1 (
    set "PYTHON_EXE=py"
    set "PYTHON_ARGS=-3"
  )
)
if not defined PYTHON_EXE (
  where python >nul 2>nul
  if not errorlevel 1 set "PYTHON_EXE=python"
)
if not defined PYTHON_EXE (
  echo [ERROR] Python was not found. Please install Python 3.11+ or create .venv first.
  pause
  exit /b 1
)

echo [ThesisFormatTool] Python: %PYTHON_EXE%

if not exist "%CD%\client\desktop\__main__.py" (
  echo [ERROR] client\desktop\__main__.py not found. Please run this script from the project root.
  pause
  exit /b 1
)

if not exist "%CD%\.env" (
  echo [WARN] .env not found. The app can still start, but model/visual QA features may degrade to rule/manual mode.
)

if /I "%~1"=="smoke" (
  echo [ThesisFormatTool] Running desktop smoke check...
  set "THESIS_FORMAT_TOOL_SMOKE=1"
  "%PYTHON_EXE%" %PYTHON_ARGS% -m client.desktop --smoke
  set "EXIT_CODE=%ERRORLEVEL%"
  if not "%EXIT_CODE%"=="0" pause
  exit /b %EXIT_CODE%
)

if /I "%~1"=="phase110" (
  if "%~4"=="" (
    echo [ERROR] Usage: start_project.bat phase110 "template.docx" "thesis.docx" "output_dir"
    pause
    exit /b 1
  )
  echo [ThesisFormatTool] Running Phase110 template-skeleton rebuild...
  "%PYTHON_EXE%" %PYTHON_ARGS% -m tools.cli workflow-check --phase110 --template "%~2" --input "%~3" --output-dir "%~4" --db "%CD%\data\cli.sqlite"
  set "EXIT_CODE=%ERRORLEVEL%"
  echo.
  if exist "%~4\latest-output.json" (
    echo [ThesisFormatTool] Latest output manifest: %~4\latest-output.json
  )
  if not "%EXIT_CODE%"=="0" pause
  exit /b %EXIT_CODE%
)

"%PYTHON_EXE%" %PYTHON_ARGS% -c "import PySide6" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] PySide6 is not installed in the selected Python environment.
  echo Install dependencies first, for example:
  echo   python -m venv .venv
  echo   .venv\Scripts\python.exe -m pip install -r requirements.txt
  pause
  exit /b 1
)

echo [ThesisFormatTool] Starting desktop client...
"%PYTHON_EXE%" %PYTHON_ARGS% -m client.desktop %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
  echo.
  echo [ERROR] Application exited with code %EXIT_CODE%.
  pause
)

exit /b %EXIT_CODE%
