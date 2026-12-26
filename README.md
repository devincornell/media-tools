# MediaTools

Tools for working with video, audio, and image files: an ffmpeg wrapper, image processing, a scanned media-directory model, a MongoDB-backed media index with background jobs, a gallery web server, and optional AI components (transcription, object tracking).

## Prerequisites

- Python 3.11 or newer.
- `ffmpeg` and `ffprobe` on `PATH` for the video features (for example `apt install ffmpeg`).
- MongoDB, only for the media index, jobs, and gallery server.

## Install

```bash
pip install "git+ssh://git@github.com/devincornell/media-tools.git@main"
```

From a local checkout, use `uv sync` (or `uv pip install -e .`).

```python
import mediatools
```

### Optional components

Components with heavy dependencies are optional extras. They are not imported by `import mediatools`; importing one without its extra raises an `ImportError` that names the extra to install.

| Extra | Installs | Enables |
|---|---|---|
| `transcribe` | `openai-whisper` | `mediatools.ai.transcribe_video_openai` |
| `vision` | `ultralytics`, `opencv-python-headless`, `torch`, `torchvision` | `mediatools.vision` (object tracking, optical flow) |

```bash
# from git
pip install "mediatools[vision] @ git+ssh://git@github.com/devincornell/media-tools.git@main"

# from a checkout
uv sync --extra vision
uv sync --extra transcribe --extra vision   # several extras
```

The `transcribe` extra is also required by workers that run UI transcription jobs. It installs Whisper and PyTorch, so it is substantially larger than the base installation. Whisper downloads the selected model on first use and needs network access for that initial download.

Notes on `vision`:

- It pulls in PyTorch, so the install is large. A CUDA GPU is used automatically when PyTorch can see one.
- `ultralytics` itself depends on `opencv-python` (the GUI build), which needs the system library `libGL`. In this repo a `[tool.uv]` override replaces it with `opencv-python-headless`, so `uv sync` in a checkout needs no extra system packages. A plain `pip install` of the extra does not get that override: if `import cv2` fails with `libGL.so.1: cannot open shared object file`, either `apt install libgl1`, or run `pip uninstall opencv-python` followed by `pip install --force-reinstall opencv-python-headless`.

The gallery server's dependencies are a dependency group, not an extra, and are available only from a checkout (`uv sync --group api`); see [Gallery server](#gallery-server).

## Package overview

| Module | Purpose | Needs |
|---|---|---|
| `mediatools` | `VideoFile`, `ImageFile`, `MediaDir`, `scan_directory`, and file helpers | |
| `mediatools.ffmpeg` | ffmpeg/ffprobe wrapper: probe, compress, splice, crop, thumbnails, compilations | `ffmpeg` |
| `mediatools.ai` | `transcribe_video_openai` (Whisper), `run_upscale` (video2x upscaling in Docker), and subprocess helpers | `transcribe` extra for transcription; Docker with the NVIDIA runtime for upscaling |
| `mediatools.vision` | Typed object tracking on `ultralytics` (`ObjectTracker`, `TrackedFrame`, `TrackedObject`, `BoundingBox`) and dense optical flow (`FarnebackFlow`, `DisFlow`, `RaftFlow`, `FlowField`) | `vision` extra |
| `mediatools.index_db` | MongoDB index of a media directory: directories, videos, favorites, job records | MongoDB |
| `mediatools.jobs` | Generic job system: `JobManager`, `JobWorker`, repository, and log store | MongoDB |
| `mediatools.application` | Services behind the gallery server: browsing, favorites, uploads, folder picker, media job handlers | MongoDB |
| `mediatools.contracts` | Pydantic request and response models shared by the server and client | |
| `mediatools.client` | Typed HTTP client for the gallery API (`GalleryClient`) | |

### Examples

Notebooks in [examples/](examples/):

| Notebook | Topic |
|---|---|
| [0-managing_media_files.ipynb](examples/0-managing_media_files.ipynb) | Working with media files and directories |
| [1-image_processing.ipynb](examples/1-image_processing.ipynb) | Loading, transforming, and comparing images |
| [3-ffmpeg_interface.ipynb](examples/3-ffmpeg_interface.ipynb) | Probing and processing video with ffmpeg |
| [4_media_index_database.ipynb](examples/4_media_index_database.ipynb) | Indexing media into MongoDB |
| [5-object_tracking.ipynb](examples/5-object_tracking.ipynb) | Object tracking with `mediatools.vision` (needs the `vision` extra) |

Notebooks that download sample videos read the archive URL from the `TEST_ZIP_FILE_URL` environment variable (or a `.env` file).


## Gallery server

`apps/api/` is a FastAPI app that serves one or more indexed media libraries (see [Libraries](#libraries)). It is not part of the installed package.

It only needs to be told which MongoDB database to open. All other settings are stored in that database and changed in the app, in the [Admin workspace](#admin). The startup options are environment variables, or lines of a `.env` file in the repo root; [`.env.example`](.env.example) documents them in full.

| Variable | Required | Description |
|---|---|---|
| `SITE_MONGODB_URL` | yes | MongoDB connection URL. |
| `SITE_DATABASE_NAME` | yes | MongoDB database. Each database is a separate site with its own settings, libraries and jobs. |
| `SITE_PORT` | no | Port for `python -m apps.api` and the Compose host port (default 8000). |
| `SITE_RUN_WORKER` | no | Run the job worker inside the server process (default `true`). |
| `SITE_ALLOWED_ROOTS` | no | JSON list of directories that libraries and folder settings are limited to, e.g. `'["/mnt/media"]'`. Empty (default) allows any folder the server user can read; see the warning under [Settings](#admin). |
| `GEMINI_API_KEY` | no | Gemini API key for the ffstudio AI assistant, used when none is stored in the Admin workspace. |

Run locally from the repo root:

```bash
uv run --group api --extra transcribe --extra vision uvicorn apps.api.main:app --reload
# or, with command line options instead of SITE_* variables:
uv run --group api --extra transcribe --extra vision python -m apps.api -d mediatools -p 8000
```

Then open `/admin` and add a library.

Run a generic single-gallery deployment in Docker (reads the documented variables from `.env` and mounts `SITE_MEDIA_DIR`; a container only sees mounted folders, so mount every folder you want to use in the settings; runs as UID/GID 1000 by default, set `UID`/`GID` to match the owner of your media):

```bash
docker compose up -d --build
```

The host-specific Compose files reproduce the three gallery targets in the `Makefile`. They do not start MongoDB; set `SITE_MONGODB_URL` in `.env` or the shell to the externally managed MongoDB endpoint. Use a URL whose hostname is reachable from the container. On Linux, `host.docker.internal` is made available explicitly, so a MongoDB process listening on the Docker host can use `mongodb://host.docker.internal:27017`. Do not use `127.0.0.1`: inside a container, that address refers to the API container itself.

```bash
make docker_osiris
make docker_dwhost
make docker_gopro
```

The corresponding files are [`compose.osiris.yaml`](compose.osiris.yaml), [`compose.dwhost.yaml`](compose.dwhost.yaml), and [`compose.gopro.yaml`](compose.gopro.yaml). Their databases are `mediatools`, `dwhost`, and `gopro`, respectively. Osiris and GoPro both expose host port 8000 and therefore cannot run on the same host without changing one port; DWHOST exposes port 6969. The API runs as UID/GID 1000 by default and the writable media mounts keep the same absolute paths used by the MongoDB indexes.

The Make Docker targets build with a dedicated Docker-container BuildKit builder. That worker runs without an AppArmor profile, avoiding the broken default `docker-default` profile on affected Linux 6.19 hosts. Runtime containers use `apparmor=unconfined`.

Browse `/page/` or `/reel/`, run and monitor work at `/jobs`, open the Admin workspace at `/admin` (or the old `/settings` URL), or use the JSON API under `/api` (docs at `/docs`). Admin has a sidebar for libraries, the file browser, uploads, telemetry, gallery and worker settings, the AI key, and read-only database inspection. The `/browse`, `/upload`, and `/telemetry` URLs remain available as standalone pages. Gallery pages can rescan while indexing subtitle metadata and generating thumbnails, upload into the current folder, and play videos with continuous, loop, or shuffled ordering. Embedded subtitle tracks can be extracted on demand or, optionally, during reindexing and stored in MongoDB with their full timed WebVTT and cue data. A video's player has separate Transcript and CC controls, so stored subtitles can be read without modifying the source file. A video's options dialog shows copyable file details and links to optical flow and the saved ffstudio graphs in the user's library; linked graphs open with the current video assigned to their first input. A typed client is included in the package:

```python
from mediatools.client import GalleryClient

with GalleryClient("http://localhost:8000") as client:
    page = client.get_directory("Movies/some/subdir")
    client.add_library("/mnt/media/Shows")
```

### Admin

`/admin` is the whole-site administration workspace. Its left sidebar brings together utilities for the library manager, file browser, and uploader, plus telemetry and site settings; `/settings` remains an alias. Background job creation and history live on the separate `/jobs` page. Changes are stored in MongoDB, are shared by every server and worker using the same database, and apply immediately without a restart. Settings are also available with `GET`/`PATCH /api/settings` and `GalleryClient.get_settings()` / `update_settings()`; sending `null` restores a default.

| Section | Setting | Default |
|---|---|---|
| Libraries | The folders the gallery shows; see [Libraries](#libraries) | none |
| Gallery | Thumbnail folder (`<hash>.gif` files, shared by all libraries) | `~/.cache/mediatools/thumbnails` |
| | Thumbnail width (the height follows from the video), length and frame rate | 400 px, 10 seconds, 3 fps |
| | Videos a thumbnails job processes at once, unless the job sets `workers` | 2 |
| | Longest clip: shorter videos are listed as clips | 0 seconds |
| Jobs | Folders to move files from (the "copy source roots"); empty disables move jobs | none |
| | Optical flow cache folder, about 1 MB per frame at the default 360 rows. `scripts/optical_flow_video.py` has the same default, so cached flow is shared | `~/.cache/mediatools/optical_flow` |
| | Jobs one worker runs at once | 4 |
| | Seconds without a heartbeat before another worker may resume a job | 60 |
| AI assistant | Gemini API key; takes precedence over `GEMINI_API_KEY` | none |
| Database | Read-only: the connection, startup options, and the documents of every collection | |

- The default folders are in `$XDG_CACHE_HOME` instead of `~/.cache` if that is set, as in the Docker image (`/cache`).
- Changing a folder doesn't move what is in the old one. Move the files yourself, or run a thumbnails job.
- A new thumbnail width, length or frame rate only affects thumbnails made from then on. After saving, the page offers to regenerate all of them.
- A chosen thumbnail folder that is missing (for example on an unplugged drive) is reported on the page and makes thumbnails jobs fail; it is not created again, since that could put it on another disk.
- The Gemini key is stored unencrypted in the database and never returned by the server.

**The server has no login, and that includes this page.** Anyone who can reach it can change these settings, browse the server's folder names, and add any folder the server user can read as a library, which makes its files downloadable, movable and deletable. Run it only on a network you trust, and set `SITE_ALLOWED_ROOTS` to limit which folders can be used. That limit can deliberately not be changed on the page.

**Upgrading from settings in environment variables:** the first start with this version imports `SITE_ROOT_PATH` (as a library), `SITE_THUMB_PATH`, `SITE_MAX_CLIP_DURATION`, `SITE_COPY_SOURCE_ROOTS`, `SITE_WORKER_CONCURRENCY`, `SITE_JOB_LEASE_SECONDS` and `SITE_FLOW_CACHE_PATH` into the database if they are set. This happens once per database. Afterwards they are ignored, with a warning in the log, and can be deleted. The matching command line options are gone, so set the variables for that first start. The `make serve_*` targets and host-specific Compose files already do. A `.env` file applies to every database you start: delete these variables from it before starting a new one. `SITE_LIBRARY_ROOTS` still works as another name for `SITE_ALLOWED_ROOTS`.

### Libraries

A library is a named folder on the server. The gallery's top level lists the libraries, and every path in the pages and the API starts with a library name: `Movies/trips/clip.mp4` is `trips/clip.mp4` in the library `Movies`. All features work the same in every library and between them, so files can be moved from one library to another and a compilation can combine clips from several. Rescan, thumbnails, cleanup and MP4 conversion can target one folder, one library, or all libraries (`.`).

Manage them under **Admin → Libraries**, with `GET`/`POST /api/libraries` and `DELETE /api/libraries/{name}`, or with `GalleryClient`:

- **Adding** a folder registers it and queues a scan. If `SITE_ALLOWED_ROOTS` is set, it must be inside one of those. Libraries can't overlap (one inside another). The name is fixed once chosen, because favorites and telemetry refer to it; to change it, remove the library and add the folder again under another name.
- **Removing** a library drops its folders from the index and never touches the files. It is refused while a queued or running job uses the library. Video metadata, stored subtitles, thumbnails, favorites and telemetry are kept, so adding the folder back under the same name restores them after its scan.
- A library whose folder is missing (for example an unplugged drive) stays listed as *not available*. Rescanning all libraries skips it and keeps its index, and nothing can be written to it.
- A library's own folder can't be moved or deleted by a job.

In Docker, every library folder must be mounted, at the same path as on the host if the index was made there.

**Upgrading from a single root:** the first start needs `SITE_ROOT_PATH`. It turns that folder into a library named after its folder and converts folder favorites, telemetry, saved ffstudio sample files and job history to the new paths. The media index is reused, so no rescan is needed. Back up the database first, since older versions can't read the converted paths, and stop any old server or worker using it. Old bookmarks such as `/page/trips` become `/page/<library>/trips`, and API clients need the library name in their paths.

### Playback telemetry

The gallery and reel players record playback starts, active watch time, completions, seeks, rate and volume changes, fullscreen changes, and media errors. The random clip player records the same events. Events include the video's gallery path, an anonymous per-browser ID, viewport dimensions, and playback state. They do not include IP addresses, accounts, or file contents.

Browser events are queued locally and sent to `POST /api/telemetry/events`; event IDs are idempotent so page-close `sendBeacon` attempts can be replayed safely. Watch time is sent in 15-second heartbeats and flushed on pause, completion, player close, source change, and page exit. Open **Admin → Telemetry** (`/admin#telemetry`) to review totals and daily activity, grouped by video or directory. The JSON response is available at `GET /api/telemetry/summary?days=30`.

Tests: `uv run --group api pytest tests/test_api.py tests/test_fileops.py tests/test_libraries.py tests/test_site_settings.py`.

### Uploading

**Admin → Upload** (`/admin#upload`) sends files or whole folders from your browser into a library. Choose or drop one or more folders (or individual files); each file is stored at `<destination>/<its relative path>`, so folder structure is preserved exactly. Folders are created as needed, but empty folders are not (browsers don't expose them).

- **Large batches:** files are sent one request each with a few in parallel, streamed straight to disk under a temporary name and renamed into place only when complete, so a cancelled or dropped upload never leaves a partial file. Modification times are kept.
- **Resuming:** before uploading, the page asks the server which files already exist. Files with the same size are skipped, so repeating an interrupted upload picks up where it stopped. Files that exist with a different size are skipped or replaced, as you choose.
- **After uploading:** optionally queues a rescan (and thumbnail generation) of the destination.
- Paths are validated on the server (no absolute paths, `..`, or control characters) and can only land inside a library. API: `POST /api/uploads/check` and `PUT /api/uploads/file?dest=…&path=…`.
- Like everything else, uploads are unauthenticated: anyone who can reach the server can write files into the gallery.

### ffstudio

The `/studio` node editor builds, imports, compiles, saves, and runs ffmpeg filtergraphs. When a Gemini API key is set in the [settings](#admin) (or as `GEMINI_API_KEY`), the **AI assistant** tab can explain the loaded workflow, update it from a prompt, or replace it with a newly generated graph. The server exposes the exact validated graph, filter catalog, and compiler as AI tools, and only accepts graph replacements that pass the normal ffstudio compiler. AI changes stay in the unsaved editor and can be reversed with Undo.

Graph parameters may replace a whole option value or appear inside an expression as `{parameter_name}`. This lets one shared value, such as playback speed, drive several filters that transform that value differently. The library also generates a plain-language summary for each saved graph, aimed at people who do not know ffmpeg. Summaries are cached in memory by graph revision; changing and saving the graph produces a fresh summary. The API key remains server-side and is never returned to the browser.

ffstudio AI endpoints are unauthenticated like the rest of the gallery server. Keep the server on a trusted network because AI requests use the configured Gemini quota.

### Jobs

Long-running maintenance runs as background jobs, tracked in MongoDB, listed at `/jobs` (the sync icon in the gallery sidebar opens it for the current folder). The page shows current and past jobs; **+ New job** opens a dialog to start one. Each job targets one directory, so subdirectories can be processed independently:

| Task | What it does |
|---|---|
| Rescan | Re-indexes a directory tree: updates changed folders, removes deleted ones, probes new videos. Optionally extracts every text subtitle track with FFmpeg and stores its metadata, timed cues, and WebVTT in the video's MongoDB document. Existing extracted data is skipped unless re-extraction is selected. |
| Thumbnails | Creates missing animated GIF thumbnails (optionally regenerates all). In the dialog this is the **Also generate thumbnails** box of **Rescan index**, which queues a rescan and a thumbnails job. |
| Cleanup | Finds empty, unprobable, or same-folder duplicate videos. **Dry run by default**; turn it off to delete, after which the folder is rescanned. |
| Convert to MP4 | Converts other video formats to MP4 next to the originals, then rescans. Only available through `POST /api/jobs/convert-mp4`; in the UI, run an ffstudio graph instead. |
| ffstudio graph | Runs a saved ffstudio graph or an example once per input file (one job each), as the **Run…** dialog in ffstudio (`/studio`) does. Choose **ffstudio graph** in the dialog, pick the graph, then the input files, output folders and name templates, and any graph parameters. |
| Move + rescan | Moves a directory (from one of the folders to move files from in the [settings](#admin), the copy source roots) into the gallery in parallel, then rescans the destination. **The source folder is guaranteed to be gone afterwards**, or the job fails and says what is left. A file already at the destination with the same size is treated as the same file and just removed from the source; a file whose name clashes with a *different* file is kept under a numbered name (`clip (1).mp4`) rather than skipped. Symlinks and special files are moved as themselves, never followed (a relative link may then point elsewhere). Empty subfolders and the source folder itself are removed (for a symlinked source, the link and the folder behind it). The transfer is done by `mv` (a rename on the same filesystem) or, across filesystems, `cp -p --reflink=auto` to a temporary name, a size check, `mv` into place and `rm` of the source; commands run without a shell, so file names are never interpreted. If something cannot be moved (for example, a file sits where a destination folder must go, or the disk fills up), the job is retried and then fails, leaving only those entries. The server user must be able to delete files in every source folder; if it can't, the move is refused before anything is copied, with the `chown` command to fix it. A copy source root itself can't be a source, since removing it would stop the server from starting. |
| Compilation | Joins whole videos end to end, in an order you choose, into one MP4, then rescans its folder. Nothing is cut or cropped, and a clip that can't be read fails the job instead of being left out. In the gallery, choose **Select**, pick two or more videos and choose **Compile clips...** (also in the Browse toolbar, or **Compile clips in order** on the jobs page). The dialog lists the clips in the order you selected them; drag them, use the arrow keys or buttons, or sort by name or date, and add videos from other folders. The output size is that of the first video by default, or of the largest video, or a fixed size; clips of another shape get black bars. The frame rate defaults to the highest among the clips. Clips that all share exactly the same format are joined without re-encoding, so with no quality loss; otherwise they are re-encoded to H.264, which needs free space next to the output for about twice its size, plus uncompressed audio. Only the first audio track is kept, subtitles are not, and re-encoded 10-bit or HDR video becomes 8-bit; the job notes when this applies. The result's frame count, length and size are checked before it is saved. API: `POST /api/jobs/compilation`. |
| Optical flow | Estimates dense optical flow for one video (a path inside a library or a copy source root) and optionally renders an **overlay** video (flow color wheel and arrows over the source) and/or a **particle** video (particles drifting with the flow). Each output is independently enabled and has its own overwrite setting. The particle video keeps the source audio by default and can place the particles on the source video instead of a black background. Start it from the jobs page (choose **Optical flow** and pick a video from the gallery or a copy source root; output names are suggested next to the video, or under `optical_flow/` for videos outside the gallery), from **Optical flow...** in a gallery video's menu (opens the form with the video filled in), or with `POST /api/jobs/optical-flow`, which takes the flow settings (`algorithm`, `step`, `raft_*`, `cache_height`, `max_frames`), an optional `cache_dir` (an absolute folder inside the flow cache folder in the settings, a library or a copy source root; defaults to the former; also settable in the dialog) and the optional `overlay_output` / `particles_output` paths with their look settings. With no output it only fills the cache. Flow is cached per frame pair (see below), so a repeated or longer request only computes the missing pairs, and a retried or resumed job continues where it stopped. Estimation needs the `vision` extra on the worker (without it the job fails with `missing_dependency`; the Docker image does not include it) and runs one at a time per worker process, since RAFT on a shared GPU would run out of memory. Outputs are H.264 MP4 and are rescanned into the index. |
| Transcribe + embed subtitles | Runs OpenAI's local Whisper model on one MP4, MOV, or MKV inside the gallery, or on every supported video in a selected gallery directory, then uses FFmpeg to embed timed soft subtitles in each source file without re-encoding its video or audio. Directory jobs can include subdirectories and load the selected model once for the whole batch. They process files sequentially, checkpoint completed files, skip and report unreadable or speechless files without blocking the rest, and rescan the selected directory when finished. Choose a model and optionally a language; leaving language blank enables automatic detection. Existing subtitle tracks are preserved, and a previous **MediaTools Whisper transcription** track is replaced instead of duplicated. Start it from the jobs page, from **Transcribe + embed subtitles…** in a gallery video's menu, or with `POST /api/jobs/transcribe`. Use either `video` or `directory` plus `recursive` in the API request. The worker needs the `transcribe` extra, and the standard Docker image includes it. The model downloads on its first use. |

Every path field on the jobs page has a **Browse…** button that opens a folder picker. It lists folders live from disk, but only inside the libraries (for targets and destinations) or the copy source roots (for move sources), and marks folders the server can't write to. Symbolic links to folders are followed and shown with a link icon, even when they point outside those roots, so a symlink you place inside a copy source root makes its target movable. Links inside a move source are still skipped, never followed.

Jobs survive restarts: an interrupted job is resumed by the next worker once its lease expires, and every handler skips work that is already done. Cancelling stops a running job at its next checkpoint.

Jobs run in parallel (4 at once by default, see [Settings](#admin)). Jobs that change the index or files (rescan, convert, move, compilation, and cleanup with deletes) wait for any other job in the same worker that touches an overlapping folder (the same folder, a parent, or a child). Thumbnails and dry-run cleanups only read, so they run alongside each other. Each job writes a live log (the per-directory output of a rescan, every file moved, and so on), shown under **Details** and available at `GET /v1/jobs/{id}/logs`. Logs are kept for 30 days.

To run jobs outside the web server, start the server with `--no-worker` (or `SITE_RUN_WORKER=false`) and run `make worker` / `uv run --group api --extra transcribe --extra vision python -m apps.worker`. The standalone worker finds its database through `SITE_MONGODB_URL` and `SITE_DATABASE_NAME` and takes the settings from there. The regular Makefile commands enable both transcription and optical-flow extras. HTTP API: `POST /api/jobs/{reindex,thumbnails,cleanup,convert-mp4,move,move-item,delete-item,montage,compilation,optical-flow,transcribe}` returns `202` with a job ID; poll `GET /v1/jobs/{id}`; list with `GET /v1/jobs` or `GET /api/media-jobs`; cancel with `POST /v1/jobs/{id}/cancel`.

The server has no authentication. Anyone who can reach it can start jobs, including deletes. Keep it on a trusted network.

Job tests need a disposable MongoDB (never a real one): `make test_mongo_up && make test_jobs && make test_mongo_down`.


## Usage

### Working with Videos

First create a `VideoFile` object from a file path.

```python
import datetime
import mediatools

vf = mediatools.VideoFile.from_path('my_video.mp4')
```

Compress the video using the `compress` method.

```python
vf.ffmpeg.compress('totk_compressed.mp4', crf=30, overwrite=True)
```


Splice the video using the `splice` method.

```python
result = vf.ffmpeg.splice(
    output_fname='totk_spliced.mp4', 
    start_time=datetime.timedelta(seconds=0), 
    end_time=datetime.timedelta(seconds=5),
    overwrite=True
)
```

Crop the video using the `crop` method.
```python
result = vf.ffmpeg.crop(
    output_fname='totk_cropped.mp4', 
    topleft_point=(0,0),
    size=(vf.probe().video.width//2, vf.probe().video.height//2),
    overwrite=True
)
```

Make a thumbnail using the `make_thumb` method.
```python
result = vf.ffmpeg.make_thumb(
    output_fname='totk_thumb.jpg', 
    time_point=0.5,
    height=100,
    overwrite=True
)
```

### Working with Images

First create an `ImageFile` object from a file path.

```python
imf = mediatools.ImageFile.from_path('my_image.jpg')
```

You can read the image file using the `read` method. This will allow you to manipulate the data itself.

```python
im = imf.read()
```

You can also use the `transform` attribute on the loaded image to manipulate it. For example, you can convert the image to RGB using the `to_rgb` method.

```python
im.transform.to_rgb()
```

Resize the image.

```python
im.transform.resize((100,100))
```

Apply a filter to the image.

```python
im.filter.sobel()
```

Compute the distance between two images.

```python
im.dist.composit(im)
im.dist.euclid(im)
im.dist.sobel(im)
```

### Object Tracking

Requires the `vision` extra (see [Optional components](#optional-components)). `ObjectTracker` wraps a YOLO model and a tracker; results are immutable, typed objects rather than raw `ultralytics` output.

```python
from mediatools.vision import ObjectTracker

tracker = ObjectTracker(
    model="yolo11m.pt",        # weights are downloaded on first use
    tracker="botsort.yaml",    # compensates for camera motion; "bytetrack.yaml" is the default
    imgsz=1280,                # detector input size; larger finds smaller objects
    classes=[0],               # optional filter; COCO class 0 is person
)
for frame in tracker.track_video("my_video.mp4"):   # one TrackedFrame per video frame
    for obj in frame:
        print(obj.track_id, obj.class_name, obj.confidence, obj.bounding_box)
```

`track_frame` tracks frames you read yourself. Create one `ObjectTracker` per video or stream, because track identities persist between calls. Tracking errors raise subclasses of `TrackingDomainError`. See [5-object_tracking.ipynb](examples/5-object_tracking.ipynb) for tuning tracks, custom tracker configurations, GPU use, and visualization.

### Optical Flow

Requires the `vision` extra. Every algorithm implements the `OpticalFlowEstimator` strategy interface (`estimate(frame1, frame2) -> FlowField`), so they are interchangeable. Frames are BGR `uint8` arrays of identical shape, as returned by OpenCV.

| Strategy | Kind | Notes |
|---|---|---|
| `FarnebackFlow` | OpenCV, classical | CPU, no downloads |
| `DisFlow` | OpenCV, classical | CPU, much faster than Farneback; presets `ultrafast`, `fast`, `medium` |
| `RaftFlow` | RAFT (torchvision), deep learning | Automatically uses CUDA, Apple MPS, or CPU; weights download on first use |

```python
from mediatools.vision import RaftFlow, estimate_video_flow

estimator = RaftFlow(max_height=360)    # or FarnebackFlow() / DisFlow()
for flow in estimate_video_flow("my_video.mp4", estimator):   # one FlowField per frame pair
    dx, dy = flow.vectors                                      # (2, H, W) float32, in pixels
    preview = flow.to_bgr()                                    # HSV color-wheel visualization
```

`FlowField.vectors` is read-only, with channel 0 the horizontal and channel 1 the vertical displacement from frame 1 to frame 2. `RaftFlow` automatically prefers CUDA, then Apple's Metal Performance Shaders (MPS), then CPU; pass `device="cpu"` or `device="mps"` to override selection. On Apple Silicon, MPS uses the GPU and unified memory but runs in float32. `RaftFlow` is memory-safe for ~8GB GPUs: RAFT's memory use grows with the square of the pixel count (all-pairs correlation volume), so it downscales frames to at most `max_height` rows, runs in fp16 on CUDA, then upscales the flow to the input resolution and rescales the vectors to match. Raise `max_height` for more detail if memory allows, or use `variant="large"` for accuracy. Running out of memory raises `DeviceMemoryError`; other errors derive from `OpticalFlowError`.

For a whole video, `FlowVideo` estimates flow per frame pair, caches it on disk, and renders it as an overlay video and/or a particle video. Particle output can treat the flow as direct velocity (the default) or as acceleration so particles retain momentum. The same code backs the app's [optical flow job](#jobs) and the command-line script `scripts/optical_flow_video.py`:

```python
from pathlib import Path
from mediatools.vision import DEFAULT_CACHE_DIR, FlowSettings, FlowVideo, OverlayOptions, ParticleOptions

settings = FlowSettings(algorithm="raft", raft_variant="large", raft_max_height=720, cache_height=720)
flow = FlowVideo(Path("my_video.mp4"), settings, DEFAULT_CACHE_DIR, max_frames=1000)   # first 1000 frame pairs
for _ in flow.compute(flow.missing()):       # yields after each newly cached pair; resumable
    pass
for frames_written in flow.render(OverlayOptions(Path("overlay.mp4")), ParticleOptions(Path("particles.mp4"))):
    pass                                      # outputs are H.264 MP4 (needs ffmpeg)
```

The cache folder is named after the video and a hash of its path, size, modification time and the flow settings (`algorithm`, its parameters, `step`, `cache_height`), with one `.npy` file per frame pair. Extending `max_frames`, or shrinking it again, never recomputes a cached pair; changing a setting selects a different folder, and nothing is deleted automatically. Flow is stored downscaled to `cache_height` rows as float16 (about 1 MB per frame at 360 rows, 3.7 MB at 720); `FlowSettings.cache_height = 0` stores full resolution. `compute` and `render` are generators, so a caller can report progress or stop between frame pairs. Rendered H.264 output automatically uses ffmpeg's VideoToolbox hardware encoder on macOS when available and falls back to libx264 on other platforms.

## Development

```bash
uv sync --extra vision --group api   # dev group is included by default
make test                                           # video, image, media, and API tests (needs ffmpeg)
```

Job tests need a disposable MongoDB; see [Jobs](#jobs).


