# DDA webcam bridge for Windows and WSL

On a Windows laptop DDA runs inside WSL2, and a camera of the Windows machine, such as the built-in webcam, belongs to Windows: the WSL distribution has no `/dev/video*`. The files in this folder publish the webcam on the Windows side as an RTSP stream that DDA reads as an RTSP camera:

```
rtsp://127.0.0.1:8554/webcam      H.264, 1920x1080, 15 frames a second, no audio
```

Tested on an ASUS ProArt P14 Spark laptop (ProArt P14 H7407BA, Windows 11 Pro on Arm, NVIDIA RTX Spark N1X GPU, Ubuntu 24.04 under WSL2). The user guide has the whole setup, with the DDA side: [26. Using with NVIDIA Spark Laptops with Webcams under Windows and WSL](../../docs/user-guide/26-nvidia-spark-laptop-webcams.md). What was measured on that laptop, and what was not tried, is in the README, [7.7 ARM64 NVIDIA Devices](../../README.md#77-arm64-nvidia-devices).

## Files

| File | What it is |
|------|------------|
| `start-webcam-bridge.cmd` | Starts the camera bridge. It runs `mediamtx.exe` with `mediamtx.yml` from its own folder. |
| `mediamtx.yml` | The bridge's settings: the address, the camera's name, the picture size and the frame rate. |
| `README.md` | This file. |

The bridge is two programs that are not part of DDA and not in this repository. Download them and put them beside the two files:

| Program | Tested version | Archive | SHA-256 of the archive |
|---------|----------------|---------|------------------------|
| `mediamtx.exe`, the RTSP server | [MediaMTX v1.23.0](https://github.com/bluenviron/mediamtx/releases/tag/v1.23.0) | `mediamtx_v1.23.0_windows_amd64.zip` | `4bd2a2d5347c9644faa1479aacfb6bd7d376870f4b27a60de829ac8d3c5a1534` |
| `ffmpeg.exe`, which captures the webcam and encodes it | FFmpeg n9.1 for Windows on Arm, from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-11-30-12-45) | `ffmpeg-n9.1-7-gb19b76de55-winarm64-gpl-9.1.zip` | `aacf1a4bb73a3da118361d0a7e02dc9a3ebbd805b9218994b1a1cfad2579b73f` |

- The MediaMTX program is an x64 program and runs emulated on Windows on Arm.
- Each program comes under its own license, which is in its archive (`LICENSE`, `LICENSE.txt`).
- Other versions of the two programs have not been tried. `mediamtx.yml` is written for MediaMTX v1.23.0.

**The FFmpeg archive in the table is the last build of November 2026.** FFmpeg-Builds keeps the last build of each month for two years ([its retention policy](https://github.com/FFmpeg-Builds/FFmpeg-Builds#release-retention-policy)), so the release the table links to, and with it the archive with that checksum, stays until about November 2028. On the test laptop the bridge ran with this build once, on 2026-12-25: started with this folder's `start-webcam-bridge.cmd` and `mediamtx.yml`, it gave DDA the webcam's stream at 1920x1080, and a triggered run of a deployed workflow completed on a webcam frame.

- **Every other check and every measurement was made with a newer build of the same release line, 9.1:** `ffmpeg-n9.1-58-gdc3fa0e87b-winarm64-gpl-9.1.zip` (SHA-256 `27337db6a18fbf7dcada89ae31ee513b1729ad04c4f3aaf6728183e14db5625d`) of the release [`autobuild-2026-12-24-14-01`](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-24-14-01). That one is a daily build. FFmpeg-Builds keeps a daily build only until 14 newer ones exist, so its release is removed about 2027-01-07.
- **No other build has been tried with the bridge.** The project's [`latest` release](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/latest) has the newest build of the release line as `ffmpeg-n9.1-latest-winarm64-gpl-9.1.zip` and replaces it with every build, and the last release of a later month has another ([all releases](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases)). Each release lists the checksums of its archives in its `checksums.sha256` file.
- The bridge needs two things from an FFmpeg build: the DirectShow input (`dshow`), which reads the webcam, and the `libx264` encoder. The `gpl` builds have both.

## Set up

1. Create a folder in your Windows profile, for example `C:\Users\<you>\dda-webcam-bridge`, and copy `start-webcam-bridge.cmd` and `mediamtx.yml` into it.
2. Unpack the MediaMTX archive and copy `mediamtx.exe` into the folder. Leave the archive's own `mediamtx.yml` out: the folder's `mediamtx.yml` is the one from this repository.
3. Unpack the FFmpeg archive and copy `ffmpeg.exe` from its `bin` folder into the folder.
4. Set the camera's name. In a terminal in the folder, this lists the cameras Windows has:
   ```
   ffmpeg.exe -f dshow -list_devices true -i dummy
   ```
   `mediamtx.yml` names the webcam of the ProArt P14 in the line `-i "video=ASUS FHD webcam"`. Put your camera's name there.
5. In `%UserProfile%\.wslconfig`, WSL needs mirrored networking, so that `127.0.0.1` on Windows is `127.0.0.1` in the distribution:
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
   After a change, `wsl --shutdown` in Windows and a new start of the distribution apply it. That stops everything that runs in the distribution, DDA included.

Nothing is installed. There is no service, no startup entry and no `PATH` change.

## Start and stop the camera

- **Start:** run `start-webcam-bridge.cmd`, for example with a double-click, and leave its window open.
- **Stop:** close that window, or press Ctrl+C in it. The webcam is released.

On the test laptop the bridge was started with `cmd.exe` from the WSL distribution and stopped by ending its programs from there. A double-click, closing the window and Ctrl+C were not tried.

The bridge switches the webcam on only while a reader is connected. MediaMTX starts `ffmpeg.exe` when the first reader connects and stops it 10 seconds after the last reader has left. DDA connects for a connection test or a live preview and stays connected for about 30 seconds afterwards, so the webcam is then on for about 45 seconds. A deployed workflow that uses the camera stays connected all the time, so while such a workflow is deployed the webcam is on for as long as the bridge runs. To switch the webcam off, stop the bridge.

While the bridge has the webcam open, another Windows program, such as a video call, may not get it, and the other way round.

## Change the picture size, the frame rate or the camera

Edit the `ffmpeg.exe` line in `mediamtx.yml` and start the bridge again. This lists the sizes and frame rates a camera offers:

```
ffmpeg.exe -f dshow -list_options true -i "video=ASUS FHD webcam"
```

The settings ask for 1920x1080 at 15 frames a second with a key frame every second. DDA analyzes at most 10 frames a second, and a higher capture rate only costs processor time. On the ProArt P14, `ffmpeg.exe` used 1.1 of the 20 logical processors at 15 frames a second and 2 at 30, and none while no reader was connected.

## Who can reach the stream

- **Not the network.** With these settings MediaMTX listens on `127.0.0.1:8554` only and accepts `127.0.0.1` and `::1` as clients. Every other server MediaMTX has is switched off. If `rtspAddress` is changed to another address, the network can reach the stream.
- **Every program on the laptop.** The settings ask for no user name and no password. A program on the Windows side or in the WSL distribution can read the stream, which switches the webcam on, and can publish to `webcam` in place of `ffmpeg.exe`. Neither was tried: in the tests every reader was DDA, inside the distribution.
- **Start MediaMTX with this `mediamtx.yml` only.** With its default settings MediaMTX v1.23.0 starts its RTSP, RTMP, HLS, WebRTC, SRT and MoQ servers on all network interfaces. `start-webcam-bridge.cmd` names the settings file.

## Remove

Stop the bridge and delete the folder.
