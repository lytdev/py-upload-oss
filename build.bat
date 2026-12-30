@echo off
setlocal
rem Build from the script directory, including when invoked from another folder.
pushd "%~dp0"
if errorlevel 1 exit /b 1

rem Prefer the project virtual environment; otherwise use Python from PATH.
set "BUILD_PYTHON=python"
if exist "%~dp0.venv\Scripts\python.exe" set "BUILD_PYTHON=%~dp0.venv\Scripts\python.exe"
set "PYINSTALLER_CONFIG_DIR=%~dp0build\pyinstaller-cache"

rem Export Tcl/Tk resources, including Python distributions using embedded zipfs.
"%BUILD_PYTHON%" prepare_tk.py
if errorlevel 1 goto gui_failed

rem Build the GUI as a single executable without a console window.
"%BUILD_PYTHON%" -m PyInstaller --noconfirm --clean --onefile --windowed --name OssUploader --icon "favicon.ico" --add-data "favicon.ico;." --collect-all oss2 --add-data "build\tk-runtime\_tcl_data;_tcl_data" --add-data "build\tk-runtime\_tk_data;_tk_data" main.py
if errorlevel 1 goto gui_failed

rem Keep the console for the configuration tool's output and errors.
"%BUILD_PYTHON%" -m PyInstaller --noconfirm --clean --onefile --name OssConfigTool config_tool.py
if errorlevel 1 goto config_failed

echo Build complete: "%~dp0dist"
popd
exit /b 0

:gui_failed
echo ERROR: GUI build failed. 1>&2
goto build_failed

:config_failed
echo ERROR: Configuration tool build failed. 1>&2

:build_failed
popd
exit /b 1
