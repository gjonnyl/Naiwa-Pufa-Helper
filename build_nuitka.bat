@echo off
setlocal
cd /d "%~dp0" || exit /b 1
python config.py icon || exit /b 1
python scripts\embed_signing_key.py || exit /b 1
set "ICON_ARG="
if exist "assets\app.ico" set "ICON_ARG=--windows-icon-from-ico=assets/app.ico"
python config.py compile --standalone --msvc=latest --enable-plugin=pyside6 --windows-console-mode=disable --include-data-dir=assets=assets --nofollow-import-to=tkinter,unittest,pytest,test --output-dir=dist --remove-output --assume-yes-for-downloads %ICON_ARG% main.py
set "BUILD_STATUS=%ERRORLEVEL%"
if exist "core\_build_signing.py" del /q "core\_build_signing.py"
exit /b %BUILD_STATUS%
