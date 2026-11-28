@echo off
rem Builds "JM Download Manager.exe" (folder build) and installs it to D:\JM-Download-Manager
cd /d "%~dp0"
echo Installing build tools...
python -m pip install --upgrade pyinstaller yt-dlp certifi sv-ttk pillow || goto :nopython
python -m PyInstaller --noconfirm --onedir --windowed --name "JM Download Manager" ^
  --icon jmdm.ico --collect-submodules yt_dlp --collect-data sv_ttk --add-data "jmdm_app/icons;jmdm_app/icons" jmdm.py || goto :fail
python -m PyInstaller --noconfirm --onedir --windowed --contents-directory _host --name jmdm-host native_host.py || goto :fail
set DEST=D:\JM-Download-Manager
if not exist D:\ set DEST=%USERPROFILE%\JM-Download-Manager
if not exist "%DEST%" mkdir "%DEST%"
rem folder build: each .exe with its parts folder (_internal, _host)
xcopy /e /i /y "dist\JM Download Manager" "%DEST%" >nul
xcopy /e /i /y "dist\jmdm-host" "%DEST%" >nul
xcopy /e /i /y extension "%DEST%\extension" >nul
echo.
echo Done! App installed to %DEST%
echo For HD YouTube/Facebook video, put ffmpeg.exe in that folder (see README).
start "" "%DEST%"
pause
exit /b 0
:nopython
echo Python is not installed. Get it from https://www.python.org/downloads/ (tick "Add to PATH").
pause
exit /b 1
:fail
echo Build failed - see the messages above.
pause
exit /b 1
