# 26. Using with NVIDIA Spark Laptops with Webcams under Windows and WSL

**Who:** whoever sets up the laptop, signed in to Windows as the account that owns the WSL distribution. In the Portal, the camera source and the deployment need Operator, UseCaseAdmin or PortalAdmin, and the workflow needs DataScientist, UseCaseAdmin or PortalAdmin. **Reference:** README [7.7 ARM64 NVIDIA Devices](../../README.md#77-arm64-nvidia-devices); the bridge's files and their readme in [assets/dda-webcam-bridge](../../assets/dda-webcam-bridge/README.md).

On a Windows laptop with an NVIDIA Spark GPU, DDA runs inside WSL2, in Ubuntu 24.04, as a device with the **Target Architecture (DDA)** `arm64_nvidia`. The laptop's built-in webcam belongs to Windows: the WSL distribution has no camera device, so DDA cannot open the webcam itself. A small RTSP server on the Windows side, the **webcam bridge**, publishes the webcam at `rtsp://127.0.0.1:8554/webcam`, and DDA reads that stream as an RTSP camera. This section sets up the bridge, adds the camera to the device and uses it in a workflow.

**Tested on an ASUS ProArt P14 Spark laptop** (ProArt P14 H7407BA, Windows 11 Pro on Arm, NVIDIA RTX Spark N1X GPU, WSL 3.0.5.0 with Ubuntu 24.04), with LocalServer `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0, on 2026-12-24 and 2026-12-25. [26.7](#267-what-was-tested) says what the test covered. The bridge is not a part of DDA, and DDA installs nothing on Windows.

## 26.1 What you need

- **The laptop as a DDA device.** It is registered with **Add Device** from its Ubuntu 24.04 distribution ([15.2](15-devices.md#152-register-a-device-add-device)), shows the **Target Architecture (DDA)** `arm64_nvidia`, and runs `aws.edgeml.dda.LocalServer.arm64Nvidia` 1.0.0 or later with a model ([13.2](13-deployments.md#132-create-the-first-deployment-of-a-device)). README [7.7](../../README.md#77-arm64-nvidia-devices) has the prerequisites and the WSL settings such a device needs.
- **Mirrored networking in WSL.** `%UserProfile%\.wslconfig` on Windows holds the two lines below. With them, `127.0.0.1` on Windows is `127.0.0.1` in the distribution, so DDA reaches the bridge and the stream does not leave the laptop. After a change, run `wsl --shutdown` in Windows and start the distribution again. That stops everything in the distribution, DDA included, until it is back.
  ```ini
  [wsl2]
  networkingMode=mirrored
  ```
- **Two programs for the Windows side.** MediaMTX, an RTSP server, and FFmpeg, which captures the webcam and encodes it. Neither is a part of DDA or in the DDA repository ([26.2](#262-set-up-the-webcam-bridge-on-windows)).
- **A clock that is not stepped.** This is needed for a LocalServer build without the fix for clock steps; README [7.7](../../README.md#77-arm64-nvidia-devices) says how to tell whether a build has it. Such a build restarts its backend when the distribution's clock is set forward by a second or more during a model call. On the test laptop the distribution's time service, `systemd-timesyncd`, did that about every 33 seconds, and a workflow that ran continuously took the backend down after 2 minutes and again after 6 more. This counts the steps of the last ten minutes:
  ```bash
  sudo journalctl -u systemd-resolved --since "10 minutes ago" | grep -c "Clock change detected"
  ```
  On the test laptop it printed 18. There the service was switched off with `sudo systemctl disable --now systemd-timesyncd`, and the count is 0 while it is off (`sudo systemctl enable --now systemd-timesyncd` undoes it). The same workflow then ran for twenty minutes without a failed run. README [7.7](../../README.md#77-arm64-nvidia-devices) describes the fault and the fix.

## 26.2 Set up the webcam bridge on Windows

The bridge is one folder with two files of the DDA repository and the two programs.

| File | Where it comes from | Purpose |
|------|---------------------|---------|
| `start-webcam-bridge.cmd` | [assets/dda-webcam-bridge](../../assets/dda-webcam-bridge/README.md) | Starts the camera bridge. |
| `mediamtx.yml` | [assets/dda-webcam-bridge](../../assets/dda-webcam-bridge/README.md) | The bridge's settings: the address, the camera's name, the picture size and the frame rate. |
| `mediamtx.exe` | MediaMTX for Windows | The RTSP server. |
| `ffmpeg.exe` | FFmpeg for Windows on Arm | Captures the webcam and encodes it as H.264. |

1. Create a folder in your Windows profile, for example `C:\Users\<you>\dda-webcam-bridge`, and copy `start-webcam-bridge.cmd` and `mediamtx.yml` into it.
2. Download the two programs and copy `mediamtx.exe` and `ffmpeg.exe` into the folder. The [readme](../../assets/dda-webcam-bridge/README.md) names the tested versions, their archives and the archives' checksums. The MediaMTX archive brings a `mediamtx.yml` of its own: leave it out.
3. Find the webcam's name. In a terminal in the folder, this lists the cameras Windows has:
   ```
   ffmpeg.exe -f dshow -list_devices true -i dummy
   ```
4. Open `mediamtx.yml` in an editor. The line `-i "video=ASUS FHD webcam"` names the webcam of the ProArt P14: put your camera's name there.

Nothing is installed. There is no service, no startup entry and no `PATH` change, and deleting the folder removes the bridge.

## 26.3 Start and stop the camera

1. Run `start-webcam-bridge.cmd`, for example with a double-click in File Explorer, and leave its window open. The window shows `DDA webcam RTSP bridge: rtsp://127.0.0.1:8554/webcam`.
2. To stop, close the window or press Ctrl+C in it. The webcam is released.

Nothing starts the bridge by itself, so start it before you use the camera. The bridge switches the webcam on only while DDA is connected ([26.6](#266-how-the-camera-behaves)).

## 26.4 Add the camera to the device

In the Portal open **Devices**, the laptop's device and its **Cameras** tab, and click **Create camera source** ([15.6](15-devices.md#156-cameras-tab)):

| Field | What to enter |
|-------|---------------|
| **Name** | A name for the camera, for example `Built-in webcam`. |
| **Type** | **RTSP** |
| **Stream URL** | `rtsp://127.0.0.1:8554/webcam` |
| **Transport** | `tcp`, the default. The bridge serves RTSP over TCP only. |
| **Username**, **Password** | Leave empty. The bridge asks for none. |

Leave the other fields at their defaults. The camera shows **Sync status** `synced` once the device has applied it, which took 20 seconds on the test laptop. On the device it is listed under **Image sources** in the device web UI ([22.5](22-device-web-ui.md#225-image-sources)). Its page there has **Test connection** and a live preview. Both connect to the camera, so with the bridge running they switch the webcam on.

## 26.5 Use the camera in a workflow

1. In the **Workflow Builder** add an **RTSP Camera** node as the workflow's input ([8.4](08-workflows.md#84-node-reference)) and set its `url` to `rtsp://127.0.0.1:8554/webcam`. With `processing_mode` `on_trigger` the workflow analyzes the camera's latest frame each time it is triggered. With `continuous` it takes frames by itself, `frames_per_second` times a second.
2. Connect the model and the output nodes, then **Save**, **Validate** and **Package** with the target **ARM64 · NVIDIA GPU** ([8.5](08-workflows.md#85-validate-and-package)).
3. Revise the laptop's deployment and add the workflow component ([13.4](13-deployments.md#134-revise-a-deployment)). The form shows a **Camera bindings** table with a row for the **RTSP Camera** node. In the laptop's column choose the camera of [26.4](#264-add-the-camera-to-the-device), then click **Update Deployment**.
4. Start the bridge ([26.3](#263-start-and-stop-the-camera)). In a browser on the laptop open the device web UI at `http://localhost:3000`, go to **Deployed workflows** and click **Run** on the workflow ([22.7](22-device-web-ui.md#227-deployed-workflows-and-deployed-models)). **View results** shows the frame with the model's result.

- If **Package** refuses `arm64_nvidia` with `STREAM_CAMERAS_UNSUPPORTED_ARCH`, the Portal is older than stream camera support for this architecture. Update the Portal.
- A workflow created on the device itself ([22.6](22-device-web-ui.md#226-workflows-local)) cannot use the camera. Stream cameras work in deployed workflows, in the live preview and in image capture.

## 26.6 How the camera behaves

Measured on the test laptop.

- **When the webcam is on.** The bridge opens the webcam when DDA connects, and the first frame arrives after about 2 seconds. It releases the webcam 10 seconds after DDA has disconnected. After a connection test or a live preview DDA stays connected for about 30 seconds, so the webcam is then on for about 45 seconds.
- **A deployed workflow keeps the webcam on.** A deployed workflow that uses the camera stays connected all the time, not only during a run, whether its runs are triggered or continuous. While such a workflow is deployed, the webcam is on for as long as the bridge runs. To switch the webcam off, stop the bridge.
- **While the bridge is stopped.** DDA keeps trying to connect, and the camera's stream reads `reconnecting`. A triggered run fails on the camera node after about 2 seconds, and a continuous workflow waits and starts no run. After a start of the bridge the stream was `streaming` again after 17 seconds at one start and after 41 at another, because DDA waits up to 30 seconds between its attempts to connect.
- **Speed and cost.** A triggered run on a 1920x1080 frame with a small test detector took 0.5 to 0.6 seconds. DDA decodes the stream on the GPU. On the Windows side `ffmpeg.exe` used about one of the laptop's 20 logical processors while DDA was connected, and none otherwise.
- **The bridge keeps the stream on the laptop.** It listens on `127.0.0.1` only, so the network cannot reach the stream. Every program on the laptop can: the bridge asks for no password. Each run keeps its frame and its result on the device, and frames of a webcam show the room. DDA itself can send a run's frame to AWS, for example through an **S3 Upload** or **Bedrock Inference** node ([8.4](08-workflows.md#84-node-reference)), in a debug session with images ([16.2](16-debug-log.md#162-start-a-session)) or as the **Live** frame of a workflow dashboard ([14.4](14-workflow-dashboards.md#144-reading-a-dashboard)).

## 26.7 What was tested

On the ASUS ProArt P14, on 2026-12-24 and 2026-12-25, with MediaMTX v1.23.0 and FFmpeg n9.1:

- **The bridge.** Started with the `start-webcam-bridge.cmd` and the `mediamtx.yml` of the DDA repository, it served the webcam as H.264 at 1920x1080 and 15 frames a second, on `127.0.0.1:8554` and on no other address. It was started with `cmd.exe` from the WSL distribution and stopped by ending its programs from there: a double-click, closing the window and Ctrl+C were not tried.
- **The camera.** A camera source with the values of [26.4](#264-add-the-camera-to-the-device) synced to the device, and the connection test answered "Connected: the camera is streaming", decoded on the GPU.
- **A triggered workflow on the webcam.** A deployed workflow with an **RTSP Camera** node in `on_trigger` mode, a detector and a capture node completed six runs on webcam frames, each with the model's result and an output picture.
- **A continuous workflow.** Tested with a synthetic stream from the same bridge program, not with the webcam: with the time service switched off ([26.1](#261-what-you-need)) it made 2 runs a second for twenty minutes, 2,401 runs, without a failed run and without a restart of the backend.

Not tested: another laptop or camera, other versions or builds of the two programs, a continuous workflow on the webcam, the clock after the laptop sleeps or the distribution restarts with the time service off, WSL's default NAT networking, USB passthrough of the webcam into WSL, and starting the bridge with Windows. On the test laptop the Portal steps of 26.4 and 26.5 were made through the Portal's API as a PortalAdmin, and the runs were started through the device's API. The Portal's pages and the device web UI were not clicked through there.
