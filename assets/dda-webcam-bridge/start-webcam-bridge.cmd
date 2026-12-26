@echo off
rem Starts the DDA webcam RTSP bridge (MediaMTX, which starts ffmpeg on demand).
rem The stream is served on this machine only: rtsp://127.0.0.1:8554/webcam
rem The camera is opened only while a reader such as DDA is connected.
rem To stop the bridge and release the camera: close this window or press Ctrl+C.
title DDA webcam RTSP bridge
cd /d "%~dp0"
echo DDA webcam RTSP bridge: rtsp://127.0.0.1:8554/webcam
echo Close this window or press Ctrl+C to stop it and release the camera.
echo.
mediamtx.exe mediamtx.yml
echo.
echo The bridge has stopped.
pause
