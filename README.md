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
| `mediatools.index_db` | MongoDB index of a media directory: directories, videos, favorites, playlists, video projects, job records | MongoDB |
| `mediatools.jobs` | Generic job system: `JobManager`, `JobWorker`, repository, and log store | MongoDB |
| `mediatools.application` | Services behind the gallery server: browsing, favorites, playlists, video editor, uploads, folder picker, media job handlers | MongoDB |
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

Run a generic single-gallery deployment in Docker (reads the documented variables from `.env` and mounts `SITE_MEDIA_DIR`; a container only sees mounted folders, so mount every folder you want to use in the settings). The API always runs as non-root UID/GID 1000:

```bash
docker compose up -d --build
```

The host-specific Compose files reproduce the three gallery targets in the `Makefile`. They do not start MongoDB; set `SITE_MONGODB_URL` in `.env` or the shell to the externally managed MongoDB endpoint. Use a URL whose hostname is reachable from the container. On Linux, `host.docker.internal` is made available explicitly, so a MongoDB process listening on the Docker host can use `mongodb://host.docker.internal:27017`. Do not use `127.0.0.1`: inside a container, that address refers to the API container itself.

```bash
make docker_osiris
make docker_dwhost
make docker_gopro
```

The corresponding files are [`compose.osiris.yaml`](compose.osiris.yaml), [`compose.dwhost.yaml`](compose.dwhost.yaml), and [`compose.gopro.yaml`](compose.gopro.yaml). Their databases are `mediatools`, `dwhost`, and `gopro`, respectively. Osiris and GoPro both expose host port 8000 and therefore cannot run on the same host without changing one port; DWHOST exposes port 6969. The API always runs as UID/GID 1000 and the writable media mounts keep the same absolute paths used by the MongoDB indexes. Give that user access to the mounted folders.

The Make Docker targets build with a dedicated Docker-container BuildKit builder. That worker runs without an AppArmor profile, avoiding the broken default `docker-default` profile on affected Linux 6.19 hosts. Runtime containers use `apparmor=unconfined`.

Browse `/page/`, open the Admin workspace at `/admin` (or the old `/settings` URL), see every background job at `/jobs`, or use the JSON API under `/api` (docs at `/docs`). Admin has a sidebar for libraries, storage health and conflicts, gallery history, the file browser, uploads, telemetry, users, gallery and worker settings, the AI key, and read-only database inspection. The `/browse`, `/upload`, `/insights`, `/security`, and `/telemetry` URLs remain available as standalone pages. Gallery pages can open the reels player for the current folder, rescan with options for thumbnails and Whisper transcripts, read and copy a video's transcript (with or without timestamps) in the player, copy the transcripts of many videos at once (see below), upload into the current folder, and play videos with continuous, loop, or shuffled ordering. Folder cards show recursive totals for videos, images, and other files. Embedded subtitle tracks can be extracted on demand or, optionally, during reindexing and stored in MongoDB with their full timed WebVTT and cue data. A video's player has separate Transcript and CC controls, so stored subtitles can be read without modifying the source file. Notes, tags, ratings, custom fields, chapters, and resume position are stored by content hash, so they follow the media when it is moved in the gallery. A video's options dialog shows copyable file details and starts metadata editing, particle simulation, transcripts, and the saved ffstudio graphs in the user's library. Each opens as a dialog over the gallery with the video already filled in, so an open player keeps playing. A typed client is included in the package:

```python
from mediatools.client import GalleryClient

with GalleryClient("http://localhost:8000") as client:
    page = client.get_directory("Movies/some/subdir")
    client.add_library("/mnt/media/Shows")
```

**Timeline view.** The third layout button of the gallery places every video by the `creation_time` in its container tags, as stored in MongoDB at indexing, and draws it as long as it lasts. Use it with **All subfolders** to see how cameras overlap; each subfolder gets a color and overlapping videos get their own lane.

- **Stage:** thumbnails hang from the exact start of their video. Videos too close together form a stack; click it to zoom in until it splits, or to list its videos if they share one moment. Point at a video to see how long after the previous and before the next one it was filmed. The background is tinted by time of day.
- **Elastic gaps** (on by default) squeezes long quiet periods and labels them with their real length. Footage is always to scale. Turn it off for a true scale everywhere.
- **Overview:** the strip on top is always at true scale. Drag its window to move, its edges to resize, or drag across another period to zoom to it.
- **Keys and gestures:** drag to move, pinch or Ctrl + scroll to zoom, `←` `→` to step through videos, Enter to play, `+` `-` to zoom, `0` to show everything.
- **Times** are shown as tagged, which is UTC by the standard, and can be switched to the browser's local time. Many action cameras store their own clock time as if it were UTC; leave the switch on UTC for those.
- **Videos without a creation time**, or with the 1904/1970 date of a camera whose clock was never set, are listed below the timeline. They are never placed by their file date.

**Copying many transcripts.** The gallery copies the stored transcripts of several videos to the clipboard as one text, each below a `=== Library/folder/video.mp4 ===` heading. Choose **Select**, pick videos or folders and choose **Copy transcripts**; or use **Copy all transcripts** in a folder's menu, or **Copy transcripts** at the top of a folder's page. Folders include every video in them and their subfolders, sorted by path; selected items stay in the order they were selected. If a video has several tracks, the Whisper transcript is used, else the default track. Videos without a stored transcript are listed in the dialog. API: `POST /api/transcripts` with `{"paths": [...]}`.

### Admin

`/admin` is the whole-site administration workspace. Its left sidebar brings together utilities for the library manager, the gallery's structure, the files on disk, uploads, health/conflicts, telemetry, users, and site settings; `/settings` remains an alias. Background job history lives on the separate `/jobs` page. Changes are stored in MongoDB, are shared by every server and worker using the same database, and apply immediately without a restart. Settings are also available with `GET`/`PATCH /api/settings` and `GalleryClient.get_settings()` / `update_settings()`; sending `null` restores a default.

| Section | Setting | Default |
|---|---|---|
| Libraries | The folders the gallery shows; see [Libraries](#libraries) | none |
| Gallery | Thumbnail folder (`<hash>.gif` files, shared by all libraries) | `~/.cache/mediatools/thumbnails` |
| | Thumbnail width (the height follows from the video), length and frame rate | 400 px, 10 seconds, 3 fps |
| | Videos a thumbnails job processes at once, unless the job sets `workers` | 2 |
| | Longest clip: shorter videos are listed as clips | 0 seconds |
| Jobs | Folders to move files from (the "copy source roots"); empty disables move jobs | none |
| | Particle simulation cache folder, about 1 MB per frame at the default 360 rows. Web jobs only use it when **Keep flow cache after the job** is enabled. It can be cleared from Admin. `scripts/optical_flow_video.py` has the same default, so cached flow is shared | `~/.cache/mediatools/optical_flow` |
| | Jobs one worker runs at once | 4 |
| | Seconds without a heartbeat before another worker may resume a job | 60 |
| Security | Require local-user sessions for the site | off |
| AI assistant | Gemini API key; takes precedence over `GEMINI_API_KEY` | none |
| Database | Read-only: the connection, startup options, and the documents of every collection | |

- The default folders are in `$XDG_CACHE_HOME` instead of `~/.cache` if that is set, as in the Docker image (`/cache`).
- Changing a folder doesn't move what is in the old one. Move the files yourself, or run a thumbnails job.
- A new thumbnail width, length or frame rate only affects thumbnails made from then on. After saving, the page offers to regenerate all of them.
- A chosen thumbnail folder that is missing (for example on an unplugged drive) is reported on the page and makes thumbnails jobs fail; it is not created again, since that could put it on another disk.
- The Gemini key is stored unencrypted in the database and never returned by the server.

**Local access control is optional for backward compatibility.** By default the original single-user mode remains active. Under **Admin → Users & access**, create an administrator first, then enable **Require sign-in**. That uses an opaque HttpOnly session cookie backed by a hashed MongoDB session record. Viewer, organizer, and administrator roles limit viewing, gallery changes/content jobs, and storage/user/settings operations respectively. Passwords are stored with salted PBKDF2-SHA256, never in plaintext. The read-only database viewer redacts password verifiers and session-token hashes. When sign-in is disabled, run the server only on a trusted network and set `SITE_ALLOWED_ROOTS` to limit which folders can be added as libraries.

New databases start with default settings and no libraries. Configure libraries and all site settings in the Admin workspace. The former one-time `SITE_*` import variables are not read. `SITE_LIBRARY_ROOTS` still works as another name for `SITE_ALLOWED_ROOTS`.

### Organizing the gallery

What the gallery shows is independent of the folders on disk. **Moving, renaming and removing items in the gallery only changes the database**: it is instant, and no file is touched. Use a card's menu, or **Select** for several items; **New folder** makes a folder that exists only in the gallery. A library starts out looking exactly like its folder.

- **Name clashes:** a folder moved to where one with the same name exists is merged with it, and a file gets a number, as in `clip (1).mp4`. Files keep their extension.
- **Removing** hides an item, also after rescans. It can be undone right away, or later under **Admin → Gallery & disk**, where every removed item can be restored.
- **New files** found by a rescan appear in the gallery folder that their folder on disk belongs to, wherever that was moved. New files in a removed folder are shown, so that nothing you have never seen stays hidden.
- **Changes on disk:** when files are moved or renamed outside the gallery, a rescan recognizes them by content. Items you placed somewhere stay there; the others follow the disk. Files that are missing (for example because a drive is not mounted) keep their place for 30 days.
- Jobs, uploads, folder pickers, ffstudio and **Admin → Files on disk** work with the real files. They show paths on disk, which start with the library name too. A video's menu shows both its gallery path and its file on disk. Moving or deleting under **Files on disk** changes the disk immediately.

**Apply to disk.** Under **Admin → Gallery & disk**, **Review changes** lists what it would take to make the folders on disk look like the gallery; nothing happens until you start it. It can be limited to one library.

- It moves and renames files, makes new folders and removes the ones it has emptied. Existing files are never overwritten. A file whose place is taken, that was changed in the meantime, or that is reached through a symbolic link is left as it is and listed with the reason.
- **Removed items are kept on disk** unless you also select **Also delete the removed files from disk** and type the number of files. They are deleted permanently. Exactly the files in the review can be deleted: anything removed, restored or changed after it is kept, and so are files the gallery also shows through a symbolic link.
- If the gallery or the disk changed after the review, the job is refused and you have to review again. It can be canceled at any time; applying again does the rest.

API: `/api/gallery/move`, `rename`, `folders`, `remove`, `removed` and `restore`; `GET /api/layout` for the plan and `POST /api/jobs/apply-layout` with its `fingerprint` to carry it out. `GalleryClient` has `move_items`, `rename_item`, `remove_items` and `restore_items`. Media is served by gallery path from `/video/` and `/file/`, and by path on disk from `/disk/`.

**Upgrading:** the first start with this version builds the gallery's structure from the existing index, without a rescan. Restart all servers and workers that share the database. `POST /api/jobs/move-item` and `delete-item` still change the files on disk.

### Gallery history, conflicts, and health

Every virtual move, rename, folder creation, removal, restore, and duplicate-resolution operation records an exact before/after gallery snapshot. **Admin → Health & conflicts** lists the actor and timestamp. Rollback is allowed only if the complete current tree still matches the exact state after that event; otherwise it fails instead of overwriting a later change. Rollback changes only the MongoDB gallery and never moves files on disk.

The conflict center persists missing entries, unavailable libraries, symbolic-link hazards, and same-content duplicate groups until they disappear or are ignored/resolved. A duplicate-resolution action asks which gallery entry to keep and removes the others only from the gallery; their files remain on disk and can be recovered from removed items. Health snapshots report per-filesystem capacity and per-library availability, indexed bytes, missing/removed counts, and active issue counts.

API: `GET/POST /api/gallery/history`, `/api/gallery/issues`, `/api/gallery/duplicates/.../resolve`, and `GET /api/health?refresh=true`. The typed client exposes `gallery_history`, `rollback_gallery`, `gallery_issues`, `scan_gallery_issues`, `resolve_duplicate`, and `health`.

### Notes, chapters, and resume state

Use **Notes, tags & chapters...** in a video's menu to store a rating, comma-separated tags, free-form notes, arbitrary JSON fields, and chapter markers. Chapters are shown in the player and seek to their recorded offset. The gallery stores playback progress by content hash and resumes a video when it opens; completed playback clears the resume offset and increments the completion count. This metadata survives gallery moves, renames, and physical Apply-to-disk moves because it is keyed by the indexed media content rather than a path.

API: `GET/PATCH /api/media-metadata/{hash}` and `POST /api/media-metadata/{hash}/watch`; the typed client provides `get_content_metadata`, `update_content_metadata`, and `update_watch_state`.

### Libraries

A library is a named folder on the server. The gallery's top level lists the libraries, and every path in the pages and the API starts with a library name: `Movies/trips/clip.mp4` is `trips/clip.mp4` in the library `Movies`. All features work the same in every library and between them, so items can be moved from one library to another and a compilation can combine clips from several. Rescan, thumbnails, cleanup and MP4 conversion can target one folder, one library, or all libraries (`.`).

Manage them under **Admin → Libraries**, with `GET`/`POST /api/libraries` and `DELETE /api/libraries/{name}`, or with `GalleryClient`:

- **Adding** a folder registers it and queues a scan. If `SITE_ALLOWED_ROOTS` is set, it must be inside one of those. Libraries can't overlap (one inside another). The name is fixed once chosen, because favorites and telemetry refer to it; to change it, remove the library and add the folder again under another name.
- **Removing** a library drops its folders from the index and never touches the files. It is refused while a queued or running job uses the library. Video metadata, stored subtitles, thumbnails, favorites, playlists, telemetry and the way you arranged the gallery are kept, so adding the folder back under the same name restores them after its scan. It is also refused while the gallery shows files from other libraries in this one.
- A library whose folder is missing (for example an unplugged drive) stays listed as *not available*. Rescanning all libraries skips it and keeps its index, and nothing can be written to it.
- A library's own folder can't be moved or deleted by a job.

In Docker, every library folder must be mounted, at the same path as on the host if the index was made there.

**Upgrading from a single root:** add the original media folder as the first library in Admin. The server then converts folder favorites, telemetry, saved ffstudio sample files and job history to the library-based paths. The media index is reused, so no rescan is needed. Back up the database first, since older versions can't read the converted paths, and stop any old server or worker using it. Old bookmarks such as `/page/trips` become `/page/<library>/trips`, and API clients need the library name in their paths.

### Playlists

A playlist is an ordered list of videos from any library. Add to one with **Add to playlist...** in a card's menu, the **+** button of the player, or the bar of a multi-selection, which adds videos in the order they were selected. Adding a folder adds every video in it and its subfolders at that moment; the playlist doesn't follow the folder afterwards. A video is in a playlist at most once, and a playlist holds up to 10,000 videos.

`/playlists` lists the playlists. On a playlist's page:

- **Order:** drag a row by its handle, focus the handle and use the arrow keys, or choose an order under **Rearrange**. Rearranging and removing can be undone.
- **Playback:** the next video starts by itself, with shuffle, repeat (all or one), speed and subtitles. `N`, `P`, `F` and Space control the player. **Resume** continues where this browser stopped. Videos the browser can't play are skipped.
- **Other actions:** edit the name and description, duplicate or delete the playlist, compile its videos into one file, or export it as M3U for a player such as VLC. The M3U holds addresses on this server, so it only works where the server can be reached.

Playlists refer to videos by content hash and last known path, so they keep working when videos are moved, renamed or changed in place. A video that was deleted or removed from the gallery, or whose library was removed, stays listed as *unavailable* and works again if it comes back. Deleting a playlist never touches its videos. Playlists are shared by everyone who uses the server.

API: `/api/playlists` (see `/docs`), or `list_playlists`, `get_playlist`, `create_playlist` and `add_to_playlist` of `GalleryClient`.

### Video editor

`/editor` lists your video projects. A project is a row of clips cut from gallery videos, with music if you like, that is rendered into one MP4. Start with **New project**, or from the gallery (**Edit in a project...** in a card's menu or the bar of a multi-selection) or a playlist. Everything is saved in the database as you edit, and nothing changes the source files.

**Cutting.** Click a video in the library on the left (moving the mouse across it skims through it). Mark the part you want with `I` and `O`, or by dragging the white handles, and press `Enter` to add it to the timeline; the rest of the video stays marked, so you can cut the next part straight away. The **+** on a video, or dragging it to the timeline, adds all of it. Click a clip in the timeline to change it later. Drag clips to reorder them and their ends to trim them, `S` splits at the playhead, and `Ctrl+Z` undoes. `?` lists all keys.

**Speed.** The yellow line below the pictures is the clip's speed, from 0.02× (1/50×) to 50×. Drag it up or down to change the speed, click it to add a point, and drag points to bend it; double-click a point to remove it. The speed changes smoothly between points unless you select a point and choose *Straight* or *Jump*. **Ramp** has ready-made curves, such as slow motion at the playhead. Points belong to a moment of the source video, so trimming a clip doesn't move them. Sound follows the speed without changing pitch. Browsers cannot play outside 1/16×–16×, so the preview shows sampled frames without clip sound at the more extreme speeds; exports retain the full range and sound. Slow motion repeats frames by default; under **Picture**, choose blended or motion-compensated frames instead (the latter renders slowly).

**Effects.** Each clip can have color, zoom, rotation, text, blur and other effects, and any graph you saved in [ffstudio](#ffstudio) that has one input file and one output file. Graph parameters can be set per clip. A clip keeps its length, so graphs that change timing don't work well here; use the speed line. The preview imitates effects while playing. Graphs, sharpening and noise reduction only show when paused, as a still rendered by ffmpeg.

**Music.** The **Music** tab lists the audio files in all libraries and can upload more. Drag music in the timeline to move it (it snaps to cuts; hold `Alt` to prevent that) and its ends to cut it. **Clips' sound** turns down the sound of all clips at once.

**Export.** The project's size and frame rate are those of its first video until you change them. The job encodes each clip to H.264, joins them, mixes the music, checks the length of the result and rescans the folder. It needs free space next to the output for about twice its size, plus uncompressed audio. Later changes to the project or to a graph don't affect a job that was already started. **Quick draft** makes a small video quickly to check the edit.

Clips follow their videos by content hash, as playlists do, and music follows its file when it is moved in the gallery or on disk. Media that can't be found is marked in the timeline and has to be removed, or brought back, before exporting. If a project is changed in two windows, the second one to save is asked which version to keep. Formats the browser can't play are previewed as pictures; they export normally.

API: `/api/editor` (see `/docs`).

### Playback telemetry

The gallery and reel players record playback starts, active watch time, completions, seeks, rate and volume changes, fullscreen changes, and media errors. The playlist and random clip players record the same events. Events include the video's gallery path, an anonymous per-browser ID, viewport dimensions, and playback state. They do not include IP addresses, accounts, or file contents.

Browser events are queued locally and sent to `POST /api/telemetry/events`; event IDs are idempotent so page-close `sendBeacon` attempts can be replayed safely. Watch time is sent in 15-second heartbeats and flushed on pause, completion, player close, source change, and page exit. Open **Admin → Telemetry** (`/admin#telemetry`) to review totals and daily activity, grouped by video or directory. The JSON response is available at `GET /api/telemetry/summary?days=30`.

Tests: `uv run --group api pytest tests/test_api.py tests/test_playlists.py tests/test_fileops.py tests/test_libraries.py tests/test_site_settings.py`.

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

Long-running maintenance runs as background jobs, tracked in MongoDB. They are normally started where the media is: from a card's menu, the selection bar, or **Rescan** in the gallery, or from **Files on disk**, Upload, and Admin. Those pages have a **Background jobs** button in the corner that shows running jobs, their progress, and the outcome of jobs started there, without leaving the page. `/jobs` is the server-side view: every current and past job with its parameters, log, and result, plus **New job** and **Run again** for starting any task by hand with the same dialog the gallery uses. Each job targets one directory, so subdirectories can be processed independently:

| Task | What it does |
|---|---|
| Rescan | Re-indexes a directory tree: updates changed folders, removes deleted ones, probes new videos. Always reads the text subtitle tracks embedded in the videos with FFmpeg and stores their metadata, timed cues, and WebVTT in the video's MongoDB document, as do the rescans at the end of other jobs. Videos whose subtitles are already stored are skipped unless they changed or re-reading is selected. |
| Thumbnails | Creates missing animated GIF thumbnails (optionally regenerates all). In the dialog this is the **Also generate thumbnails** box of **Rescan index**, which queues a rescan and a thumbnails job. |
| Cleanup | Finds empty, unprobable, or same-folder duplicate videos. **Dry run by default**; turn it off to delete, after which the folder is rescanned. |
| Convert to MP4 | Converts other video formats to MP4 next to the originals, then rescans. Only available through `POST /api/jobs/convert-mp4`; in the UI, run an ffstudio graph instead. |
| ffstudio graph | Runs a saved ffstudio graph or an example once per input file (one job each), as the **Run…** dialog in ffstudio (`/studio`) does. Choose **ffstudio graph** in the dialog, pick the graph, then the input files, output folders and name templates, and any graph parameters. |
| Move + rescan | Moves a directory (from one of the folders to move files from in the [settings](#admin), the copy source roots) into the gallery in parallel, then rescans the destination. **The source folder is guaranteed to be gone afterwards**, or the job fails and says what is left. A file already at the destination with the same size is treated as the same file and just removed from the source; a file whose name clashes with a *different* file is kept under a numbered name (`clip (1).mp4`) rather than skipped. Symlinks and special files are moved as themselves, never followed (a relative link may then point elsewhere). Empty subfolders and the source folder itself are removed (for a symlinked source, the link and the folder behind it). The transfer is done by `mv` (a rename on the same filesystem) or, across filesystems, `cp -p --reflink=auto` to a temporary name, a size check, `mv` into place and `rm` of the source; commands run without a shell, so file names are never interpreted. If something cannot be moved (for example, a file sits where a destination folder must go, or the disk fills up), the job is retried and then fails, leaving only those entries. The server user must be able to delete files in every source folder; if it can't, the move is refused before anything is copied, with the `chown` command to fix it. A copy source root itself can't be a source, since removing it would stop the server from starting. |
| Apply to disk | Moves the files on disk to where they are in the gallery, and deletes removed ones if you confirm that. Started from **Admin → Gallery & disk** after a review; see [Organizing the gallery](#organizing-the-gallery). |
| Video project | Renders a project of the [video editor](#video-editor). Started from the editor; **Open project** in the job list leads back to it. |
| Compilation | Joins whole videos end to end, in an order you choose, into one MP4, then rescans its folder. Nothing is cut or cropped, and a clip that can't be read fails the job instead of being left out. In the gallery, choose **Select**, pick two or more videos and choose **Compile clips...** (also in the toolbar of **Files on disk**, or **Compile clips in order** in the New job dialog). The dialog lists the clips in the order you selected them; drag them, use the arrow keys or buttons, or sort by name or date, and add videos from other folders. The output size is that of the first video by default, or of the largest video, or a fixed size; clips of another shape get black bars. The frame rate defaults to the highest among the clips. Clips that all share exactly the same format are joined without re-encoding, so with no quality loss; otherwise they are re-encoded to H.264, which needs free space next to the output for about twice its size, plus uncompressed audio. Only the first audio track is kept, subtitles are not, and re-encoded 10-bit or HDR video becomes 8-bit; the job notes when this applies. The result's frame count, length and size are checked before it is saved. API: `POST /api/jobs/compilation`. |
| Particle simulation | Estimates dense optical flow for one video (a path inside a library or a copy source root), then renders particles drifting with that flow. An optional flow-overlay video can be enabled too. The particle video keeps the source audio by default and can place particles on the source instead of a black background. Start it from **Particle simulation…** in a gallery video's menu, from the New job dialog, or with `POST /api/jobs/optical-flow`. By default, intermediate flow files use a temporary workspace and are deleted when the job finishes. Enable **Keep flow cache after the job** or send `cache_flow: true` to retain and reuse per-frame flow; `cache_dir` selects a custom absolute folder inside an allowed root. Recompute/retry reuse is available only with that option. The configured cache can be cleared from Admin without deleting generated videos. Estimation needs the `vision` extra on the worker (without it the job fails with `missing_dependency`; the Docker image does not include it) and runs one at a time per worker process; RAFT also takes turns with Whisper, since both on one GPU could run out of memory. Outputs are H.264 MP4 and are rescanned into the index. |
| Transcribe with Whisper | Runs OpenAI's local Whisper model on one video, or on every video in a gallery directory (optionally with subdirectories), and stores the timed transcript in the video's MongoDB document, where the gallery player reads it. **Video files are not changed** unless **Also embed the transcript in the video files** (`embed`) is selected. The folder is rescanned first; videos that already have embedded text subtitles or a stored transcript, or that have no audio, are then skipped without running Whisper (`overwrite` runs it anyway). Videos are processed one at a time; unreadable ones are skipped and reported. Transcribe jobs that run at the same time share one loaded model and take turns on the GPU after each video, so a small job doesn't wait for a large one to finish; jobs with different models swap them each turn. Embedding works on MP4, MOV and MKV: it reuses a stored transcript made with the same model or runs Whisper, then adds a subtitle track without re-encoding audio or video. Other subtitle tracks are preserved and a previous **MediaTools Whisper transcription** track is replaced. Choose a model and optionally a language; leaving language blank enables automatic detection. Start it from **Generate transcript…** or **Embed transcript in file…** in a gallery video's menu, from the gallery's **Rescan** dialog (never embeds), from the New job dialog, or with `POST /api/jobs/transcribe` and either `video` or `directory` plus `recursive`. The worker needs the `transcribe` extra, and the standard Docker image includes it. The model downloads on its first use. |

Every path field in the job dialog has a **Browse…** button that opens a folder picker. It lists folders live from disk, but only inside the libraries (for targets and destinations) or the copy source roots (for move sources), and marks folders the server can't write to. Symbolic links to folders are followed and shown with a link icon, even when they point outside those roots, so a symlink you place inside a copy source root makes its target movable. Links inside a move source are still skipped, never followed.

Jobs survive restarts: an interrupted job is resumed by the next worker once its lease expires, and every handler skips work that is already done. Cancelling stops a running job at its next checkpoint.

Jobs run in parallel (4 at once by default, see [Settings](#admin)). Jobs that change the index or files (rescan, convert, move, compilation, and cleanup with deletes) wait for any other job in the same worker that touches an overlapping folder (the same folder, a parent, or a child). Thumbnails and dry-run cleanups only read, so they run alongside each other. Each job writes a live log (the per-directory output of a rescan, every file moved, and so on), shown under **Details** and available at `GET /v1/jobs/{id}/logs`. Logs are kept for 30 days.

To run jobs outside the web server, start the server with `--no-worker` (or `SITE_RUN_WORKER=false`) and run `make worker` / `uv run --group api --extra transcribe --extra vision python -m apps.worker`. The standalone worker finds its database through `SITE_MONGODB_URL` and `SITE_DATABASE_NAME` and takes the settings from there. The regular Makefile commands enable both transcription and optical-flow extras. HTTP API: `POST /api/jobs/{reindex,thumbnails,cleanup,convert-mp4,move,move-item,delete-item,montage,compilation,optical-flow,transcribe}` and `POST /api/editor/projects/{id}/render` return `202` with a job ID; poll `GET /v1/jobs/{id}`; list with `GET /v1/jobs` or `GET /api/media-jobs`; cancel with `POST /v1/jobs/{id}/cancel`.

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

Compress the video using the `compress` function.

```python
mediatools.ffmpeg.compress(vf.path, 'totk_compressed.mp4', crf=30, overwrite=True)
```


Splice the video using the `splice` function.

```python
result = mediatools.ffmpeg.splice(
    input_fname=vf.path,
    output_fname='totk_spliced.mp4', 
    start_time=datetime.timedelta(seconds=0), 
    end_time=datetime.timedelta(seconds=5),
    overwrite=True
)
```

Crop the video using the `crop` function.
```python
result = mediatools.ffmpeg.crop(
    input_fname=vf.path,
    output_fname='totk_cropped.mp4', 
    topleft_point=(0,0),
    size=(vf.probe().video.width//2, vf.probe().video.height//2),
    overwrite=True
)
```

Make a thumbnail using the `make_thumb` function.
```python
result = mediatools.ffmpeg.make_thumb(
    input_fname=vf.path,
    output_fname='totk_thumb.jpg', 
    time_point_sec=0.5,
    height=100,
    overwrite=True
)
```

For anything else, call `vf.ffmpeg()` with your own output options.
```python
from mediatools.ffmpeg import ffoutput

result = vf.ffmpeg(output=ffoutput('small.mp4', v_f='scale=-2:480', c_v='libx264', y=True)).run()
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


