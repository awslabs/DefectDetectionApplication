# 22. Device web UI

**Who:** anyone at the station with network access to the device; when local login is enabled, an account synced from the Portal ([20.3](20-user-manager.md#203-edge-account-sync)). **Video:** [Module 12: Edge Software](https://youtu.be/pInKqoADn2c). **Reference:** README [Edge Device Management](../../README.md#edge-device-management).

Each device runs the DDA **LocalServer**, which serves its own web interface, branded **Automated Inspection**. Where the Portal manages the fleet, this interface operates one station: it runs inference on a chosen workflow, shows live and historical results, manages the station's image sources and locally defined workflows, lists the workflows and models the Portal deployed, and reports the device's health. It works without the cloud, over the plant network.

## 22.1 Opening the interface and signing in

In a browser on the same network open `http://<device-ip>:3000` (or `https://<device-ip>:3443` when the LocalServer runs with TLS). The interface talks to the LocalServer API on port 5000 (5443 with TLS) of the same host, so both ports must be reachable from your computer. From elsewhere, use an SSH tunnel (`ssh -L 3000:localhost:3000 -L 5000:localhost:5000 <user>@<device>`) or the Portal's [Remote Access](15-devices.md#158-remote-access-and-debug).

If the device's LocalServer has local login enabled, a sign-in form asks for a username and password; use an account that a PortalAdmin synced to this device. To end the session, open the menu at the top right and choose **Sign out**: the station then refuses that session, and the sign-in form shows again. With local login disabled (the default on a fresh station) the interface opens directly. The station name at the top of the navigation (`DDA_Station_ARM64_JP6` in the screenshots) identifies the device.

## 22.2 Navigation

The side navigation has four groups:

| Group | Pages | Purpose |
|-------|-------|---------|
| **Configure** | **Image sources**, **Workflows**, **Deployed workflows**, **Deployed models** | What the station can capture from and run. |
| **Capture** | **Capture images**, **Image capture results** | Collect images from a camera without running a model, for example to build a training set. |
| **Infer** | **Run inference**, **Inference results** | Run the inspection and review verdicts. |
| **Application health** | **Application health overview** | Resources, installed components, logs and restart. |

## 22.3 Run inference

![Run inference](images/d-01-live-results-selected.png)

1. Choose a **Workflow** (a locally defined workflow, see 22.6; the dropdown notes whether it **Has model** and its source type, for example **Folder image source**).
2. For a folder workflow the panel shows the **Folder path** and the **Next image**; click **Start processing images** to run the model over the folder. For a camera workflow the live camera view appears and runs are triggered by the workflow's trigger (an operator click, a digital input, or an API call).
3. The result of each run is shown with its **Prediction** (`Normal` or `Anomaly`, or the objects detected), the **Processing time**, the **Model** and, when the model is unsure, a **Feedback required** flag asking the operator to confirm.
4. **Results analytics** keeps an **Active counter** of **Total inferences**, **Anomalous results** and **Normal results** since the **Last reset date**; **Reset active counter** starts a new shift count, and **View all workflow results** opens the history.

## 22.4 Inference results

![Inference results](images/d-02-inference-results-selected.png)

Select the workflow to see its stored results as cards: the captured image with an **Anomaly labels** overlay toggle, the **Result date**, the **Prediction**, whether **Feedback required** was raised, and **Notes**. Tools above the grid:

- **Find results** filters by file name; the page size is **12**, **24** or **48 results**.
- **Actions** on selected cards, **Feedback** to record the operator's **Human feedback** (confirm or correct the prediction, which can be used to improve the model later), **Edit notes** to annotate a result, and **Download results** to export the selected images and metadata. **Download status** on each card shows whether it has been exported.

Click a file name to open the result's detail page with the full image and metadata.

## 22.5 Image sources

![Image sources](images/d-03-image-sources.png)

An **image source** is a camera or an image folder the station can capture from. The list shows **Name**, **Path**, **Description**, **Camera name**, **Type** and **Date modified**. **Add image source** opens the form:

![Add image source](images/d-03-image-sources-add.png)

| Field | What to enter |
|-------|---------------|
| **Type** | **GigEVision/USBVision Camera** (GenICam cameras such as Basler, discovered automatically), **ICAM 520/540**, **Nvidia CSI** (Jetson camera module), **RTSP camera**, **RTMP stream** or **Folder** (images already on the device). |
| **Cameras discovered** | For camera types: pick the camera from the list; **Rediscover cameras** scans again. |
| **Stream URL**, **Transport**, **Codec**, **Credentials** | For RTSP/RTMP: the stream address, **TCP** (most reliable) or **UDP**/**Auto** transport, **Auto** / **Hardware only** / **Software only** decoding, and optional credentials (the camera then connects without them in the URL). |
| **Capture path** | For a folder source: the path where the source images are stored, for example `/aws_dda/cookies`. |
| **Image source name** | Shown in the results view; letters, digits, underscore, space and hyphen. |
| **Description** | Optional. |

Click **Save**. The source's detail page shows **Camera details** and **Connection status** (a camera connects when a workflow, preview or capture uses it; **Connect** forces a connection), **Image settings** (**Gain**, the primary brightness control, and **Exposure**, the secondary control, plus the read-only **Gstreamer pipeline**), and a **Region of interest** editor to crop what the model sees. **Edit** changes the name and description; **Delete image source** removes it.

## 22.6 Workflows (local)

![Local workflow](images/d-04-workflow-detail.png)

Besides workflows deployed from the Portal, a station can hold simple local workflows that pair an image source with a deployed model. The list shows **Name**, **Description**, **Image source**, **Model**, **ID** and **Date modified**; **Add workflow** and **Edit workflow** open the form:

| Field | What to enter |
|-------|---------------|
| **Name**, **Description** | Identify the workflow in the Run inference dropdown. |
| **Image source** | One of the station's image sources. |
| **Model** | One of the deployed models; it runs on every captured image. |
| **Workflow trigger** | **Line operator or API call** (a button in the UI or a REST call) or **Digital input** (a GPIO pin with **Rising edge** / **Falling edge** and a **Debounce time** in milliseconds). |
| **Outputs** | Optional GPIO outputs: **Signal type**, **Pin value**, **Pulse width** (ms) and the **Rule** that fires it (**Anomaly**, **Normal**, **All results**). |

The detail page also shows the **Output path** where results are stored (`/aws_dda/inference-results/<id>`) and **Download result images**, which exports images for a **Time range** and **Image classification** (**Normal and anomaly results**, **Normal results**, **Anomaly results**) in a chosen **Image quantity**, a quick way to collect new training data.

## 22.7 Deployed workflows and deployed models

![Deployed workflows](images/d-05-deployed-workflows.png)

**Deployed workflows** lists the Portal-packaged workflows registered on the device with **Workflow**, **Version**, **Architecture**, **Status** (**Registered**, or **invalid** when the device cannot load it) and **Registered** time. **Run** starts one run by hand. Click a workflow for its **Registration details** and its **Executions**: every run with **Status**, **Started** and **Finished**, and per run **View results** (the output images and verdict), **View run log** (the engine log of that run) and **Run status** (the workflow graph with each node coloured by its run status).

**Triggers** switches off the **MQTT Subscribe** and **OPC UA Subscribe** triggers of a deployed workflow without a deployment, and back on. Use it, for example, when two workflows under test subscribe to the same topic and only one of them should run. The column shows the switch for each workflow whose triggers are subscribed on the device, and the workflow's details page shows it in its **Triggers** panel, with when and by whom the triggers were switched off.

- **While the triggers are off**, every trigger message of the workflow is discarded before it starts a run, and so is a message still waiting in the trigger's queue. A run in progress finishes. **Run** still starts a run by hand.
- **Switching them on** takes effect with the next message, because the workflow stays subscribed. Messages discarded while the triggers were off are not replayed.
- **The switch belongs to the workflow, not to one version.** It stays off across LocalServer restarts and for new versions of the workflow until someone switches it on.
- **Disabled in the component configuration** means that `WorkflowDisabled` in the LocalServer component configuration disables the workflow ([Configuration overrides](08-workflows.md#configuration-overrides-localserver-102-or-later)). Its triggers then start no runs, whatever the switch shows.
- **API.** `POST /workflows/registrations/<registration id>/triggers/disable` and `.../triggers/enable` return the switch: `enabled`, `disabledAt` (epoch milliseconds), `disabledBy` and `configurationDisabled`. `GET /workflows/registrations` and `GET /workflows/registrations/<registration id>` include it as `triggerSwitch`.

**Clips** lists and plays the video clips that a clip producer on the device published for the workflow ([Clips of deployed workflows](../workflow-clips.md)). The section appears on the workflow's details page, above **Executions**, as soon as the workflow has a clip, and not before. LocalServer makes no clips itself.

- **The list** shows the newest clip first, ten to a page, with **Started**, **Clip** (the clip's title, or its id), **Kind**, **Length**, **Flagged** (how many intervals the producer flagged, and their labels), **Faces**, **Version** (the workflow version that made the clip), **Size** and **Actions**, which holds the clip's **Download** link. It can be sorted by **Started**, **Length** and **Size**, and filtered by text, by kind and by the faces mark. A value the producer did not record shows as `-`. The list refreshes every 10 seconds, so a clip appears when it is finished. In a window too narrow for all columns the list scrolls sideways, and **Actions** stays in view.
- **The player.** Click a row to play its clip above the list, in the browser's own player: seek, change the speed, or go full screen with its controls. The page moves so that the picture is in view. **Download** saves the clip, and **Close** removes the player. If the clip can no longer be played, the player says why: the browser cannot decode it, or the device removed it.
- **Kind** names the sort of clip. **Every frame** is a clip with every frame of the source video, and **Analyzed frames** a clip of only the frames the workflow analyzed. **Flagged moment, every frame** and **Flagged moment, analyzed frames** are short clips around one flagged interval, cut from the one or the other. A kind the interface has no name for shows as the producer recorded it ([Kinds](../workflow-clips.md#kinds)).
- **Faces** is **Blurred**, **Not blurred** or **Not stated**: what the clip's producer recorded about its face blur. The device does not check the picture. The pictures of the workflow's runs under **View results** are not blurred, whatever a clip's mark says.
- **Every version of a workflow lists the same clips,** and the clips stay when a version is replaced.
- **The bound.** The device keeps the clips of all workflows within 8 GiB by default and removes the oldest clip first. The section states the bound in force and the space in use. Change it with `workflowClips.retentionBytes` in the LocalServer component configuration ([The bound and how to change it](../workflow-clips.md#the-bound-and-how-to-change-it)).
- **Cloud.** While the device uploads clips, the list has a **Cloud** column: **Uploaded**, **Pending**, **Failed** or **Skipped**, with the reason when the device recorded one, such as *not marked as blurred*. The upload is off until it is configured ([Uploading clips](../workflow-clips.md#uploading-clips)), and the column is not there while it is off.
- **Access.** Clips are behind the same sign-in as the rest of the interface. On a device without sign-in, anyone who can reach the device can play them, as they can view the pictures of the runs.
- **API.** `GET /workflows/registrations/<registration id>/clips` returns the clips of the registration's workflow and the bound, and `GET /workflows/registrations/<registration id>/clips/<clip id>/media` serves one clip as `video/mp4` with byte ranges (`download=true` saves it).

![Execution results](images/d-05-execution-results.png)

**Deployed models** lists the model components on the device with **Name**, **Status** (`READY` when loaded in the inference server), **Type (target)**, **Input shape** and **ID**. A model that stays in `LOADING` for long shows up as a warning here and in the Portal.

![Deployed models](images/d-06-deployed-models.png)

## 22.8 Capture images and capture results

![Capture images](images/d-07-capture-images-selected.png)

**Capture images** takes pictures from a workflow's image source without running inference: choose the **Workflow**, watch the **Capture preview**, and capture single images or let the auto-capture run at the configured interval; the **Last 12 captured images** appear below. **Image capture results** lists everything captured per workflow, with the same filtering, notes and **Download results** tools as the inference results. Use it to gather normal and defective examples for labeling in the Portal.

## 22.9 Application health

![Application health overview](images/d-09-application-health.png)

- **Overview**: **Station disk space** (used of the mounted disk), **Device CPU**, **Device memory**, the **Nvidia CUDA Version**, **Nvidia TensorRT Version**, **OpenCV Version** and the **LocalServer Component Version**.
- **Greengrass components**: every component on the device with **Version** and **State** (`RUNNING` for services, `FINISHED` for one-shot installers such as model and workflow components). This is the same list the Portal shows on the device's Components tab, read locally.
- **Application logs and restart**: **Download full logs** saves the LocalServer's application log; **Restart application** restarts the LocalServer containers (inference stops for a minute).
