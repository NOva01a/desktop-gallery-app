# Developer notes (read this first when continuing work)

Desktop Gallery is a Windows photo/video gallery and editor modelled on Samsung Gallery. It's written in Python with PySide6 (Qt 6). The user-facing features are described in README.md.

## Hard constraints
- **Windows Smart App Control stays ON.** Don't add Python packages that ship their own unsigned native DLLs. PyAV (`av`) and `pillow-heif` were removed for this reason: their bundled `libstdc++-6-*.dll` was blocked. The current dependencies (PySide6, numpy, Pillow, imageio-ffmpeg) are known to load. Any new native dependency needs testing on the user's PC first.
- **All decoding goes through Qt Multimedia:** playback, scrubbing, thumbnails, timeline strips and frame capture (`qtgrab.py`, `video_player.py`). `ffmpeg.exe` (from imageio-ffmpeg) is only used for **exports** and for HDR/colour probing (`encoders.probe_color`). If Windows blocks it, only video saving should fail, with a clear message (`editors.export_error_text`).
- **It must run on weak hardware and without a GPU.** Every GPU path needs a CPU fallback:
  - OpenGL canvas → CPU canvas (`canvas.gpu_drawing_available`)
  - GPU encoder → libx264 (automatic retry in `VideoEditor._export`)
  - `-hwaccel auto` → software decoding
- **No Python install needed by the user.** The release is a *setup folder*: `Install Desktop Gallery.bat`, `requirements.txt`, the docs, and `files\` (`app\` = `main.py` + `dgallery\`, plus the two launcher .bat files for the installed folder). The installer:
  - downloads uv and the **python.org embeddable Python** (pinned: 3.12.10, the last 3.12 with Windows binaries) into the setup folder's `.cache`;
  - makes `<chosen>\Desktop Gallery\` with `python\` (embeddable Python, `python312._pth` rewritten to add `Lib\site-packages` + `import site`, libraries installed with `uv pip install --python … --target …`), `app\` (robocopy /MIR), `Desktop Gallery.bat` and `Create shortcuts.bat`.
  - `python\.installed` holds `<PYVER>-<sha1 of requirements.txt>`; libraries are only reinstalled when that changes. The installed folder has no uv, cache or setup files and is relocatable.
  - For development, run `python main.py` with any Python that has the requirements; `main.py` puts its own folder on `sys.path`.
  - **Why not uv's own Python / a venv:** uv's managed Python (python-build-standalone) and the `.venv\Scripts\python.exe` launcher are unsigned. Smart App Control blocked them on the user's PC (os error 4551, Nov 2026). python.org's `python.exe` / `pythonw.exe` are Authenticode-signed by the PSF; setup prints the signature status.
  - With a `._pth` file the script's folder isn't put on `sys.path`, so `main.py` adds its own folder.
  - **No PyInstaller exe:** it would be an unsigned new binary and be blocked as well. `Create shortcuts.bat` (in the installed folder) makes `.lnk` shortcuts to the signed `pythonw.exe` with `app\dgallery\app.ico` instead. The folder is relocatable, so copying it is the "portable app".
- **Every interactive control has a tooltip.** Explain what it does and include its shortcut.
- **Shortcuts are listed in `shortcuts.py`** (shown in Settings > Shortcuts). Add new ones there too.
- **Space in the advanced editor** is handled by `ProjectEditor.eventFilter` (an app-wide event filter), not a QShortcut, so that a tap plays / pauses while hold + drag pans the preview (`space_held()` / `space_used()`).
- **Selection:** `ProjectEditor.selected` is the primary clip (its settings show in the inspector, and only it gets trim / fade handles); `multi` holds every selected id. Use `selected_clips()` and `select(id, mode)` / `select_many()`. Group timeline moves go through `P.move_group` → `P.insert_group`, which temporarily gives the group one link id so `resolve_overlaps` pushes only *other* clips out of the way (it never pushes the clip it's making room for). Group transforms in the preview (`PreviewCanvas._group_move`) work on the axis-aligned box around the members.
- **Clip clipboard:** `project_editor.CLIPBOARD`, a module-level list of deep copies with their track ids and offsets, so it works across projects in one session. Paste uses `place()` for the main clip and `place_exact()` for linked clips, gives them new ids and a new link id, and keeps their transitions.
- **Colours only come from `theme.py`.** Style sheets use `@token` templates applied with `theme.style(widget, css)` (restyled automatically on theme change); painted widgets read `theme.qc("key")` at paint time. Icons come from `icons.py` (`icons.set_icon(button, name, size)`), never from `QStyle.standardIcon` or emoji: those don't follow the theme (the old black play button).

## Architecture
| Module | Role |
|---|---|
| `app.py` | Main window: Gallery / Edit / Export tabs (`pages` stack → `gallery_stack` [grid, viewer], `edit_stack` [empty, photo, simple video, project], export page). `edit_target()` tells the Export tab what to export |
| `theme.py`, `icons.py` | Palettes (dark / light, "system" follows Windows via `styleHints().colorScheme()`), `@token` style sheets, SVG icons rendered in the theme's colours |
| `favourites.py` | Favourites stored per folder in a hidden `.gallery_favourites.json` |
| `waveform.py`, `audio_view.py` | Audio peaks from `QAudioDecoder` (decoded in the file's own format; asking Qt to convert stalls the decoder), cached as `.npz` in `cache/waves`. Used for gallery tiles, the audio viewer and audio clips |
| `library.py`, `gallery_view.py` | Folder scan (EXIF dates), date-grouped grid (header rows span the full width in a wrapping QListView). The gallery is a **list of added folders** (`MainWindow.roots`, saved as JSON in `library/folders`; the old single `library/root` is migrated). `scan_folders` scans them all (a file is listed once), `MediaItem.root` / `.album` say where an item lives, `root_of` finds a path's folder, `folder_labels` gives each folder a unique short name. Subfolders taken off the list are in `MainWindow.hidden` ({root: {relative path, "" = top level}}, saved as `library/hidden_subfolders`); `scan_folder(hidden=…)` skips their own files but still walks into their subfolders, so hidden files never reach `all_items` (nor the AI tools). The left panel is a QTreeWidget: All, Favourites, one row per folder with its subfolders as children; multi-select shows the union |
| `thumbs.py`, `qtgrab.py`, `cache.py` | Thumbnails: photos via Pillow on a thread pool; videos via a hidden QMediaPlayer (`VideoGrabber`). Disk cache in `cache/{photos,videos,strips}` with an LRU size limit |
| `viewer.py`, `video_player.py`, `timeline.py` | Viewer. Scrubbing = pause + seek, "chasing" the newest mouse position. Timeline has trim mode (yellow) and cut mode (red, multiple removed sections) |
| `canvas.py` | `ImageCanvas()` is a **factory** that returns a QOpenGLWidget- or QWidget-based class. Zoom/pan, crop overlay, rotate-by-dragging-outside-corners |
| `hdrconv.py` | HDR (PQ/HLG, 10-bit) frames are tone-mapped on the CPU, because Qt shows them washed out or black. Keep consistent with `encoders.TONEMAP_TO_SDR` |
| `editing.py` | `EditState` (undoable). Pipeline: rot90/flip → rotate (zoom-to-fill or free with blur/black/colour/transparent fill) → crop → colour (pure per-pixel; baked into a `.cube` 3D LUT for ffmpeg so preview = export) → sharpen. `build_export_cmd` builds one `-filter_complex` (segments/concat for cuts, tone-map, geometry, LUT, speed, encoder args) |
| `encoders.py` | GPU encoder detection (test encodes, cached in settings), encoder args, HDR probe |
| `edit_panels.py`, `editors.py` | Transform / Adjust / Filters panels; PhotoEditor and VideoEditor (trim/cut, speed, audio, HDR, save) |
| `timeline.py` | Simple editor strip. Removed parts are **collapsed**: `t_to_x`/`x_to_t` map source time to the strip with the cuts taken out, and each join has cyan `]` `[` handles (`seamL`/`seamR` drags change the cut's start/end) |
| `project.py` | Project model (dataclasses) + all editing operations (`place`, `place_exact`, `move`, `split`, `delete`, `trim`, `remove_range`, `set_speed`, `set_transition`), JSON save/load, `migrate`, `relink` |
| `project_editor.py`, `tracks_view.py` | Advanced editor UI. Live drags snapshot the project at `begin_drag()` and re-apply the operation to a fresh copy on every mouse move; `end_drag()` records the undo step |
| `compositor.py`, `preview_engine.py`, `preview_canvas.py` | Project preview, playback, and the interactive transform box (see below) |
| `project_export.py` | One ffmpeg `-filter_complex` for a whole project |
| `export_page.py` | Export tab: presets, formats, queue (sequential `ExportThread`s, GPU → CPU retry) |
| `settings.py`, `settings_dialog.py` | QSettings wrapper and Settings window. `apply_startup_environment()` must run before QApplication (Qt hardware-decoding env var) |

## Video projects
- **Model.** A clip shows `src_in..src_out` of its source at `speed`, from `start` on the timeline (`length = (src_out - src_in) / speed`). Photos have `src_dur = None` (any length). Image sequences store a printf pattern (`frame_%04d.png`), `seq_start` and `seq_fps`. `trans_in = {"type", "dur"}` means the clip overlaps the one before it by `dur` and blends in; audio clips use it as a crossfade. `link` groups a video clip with its own sound.
- **Keep links in sync.** Any operation that shifts clips must go through `ripple_shift()` / `resolve_overlaps(track, project)`, which also move everything linked to the shifted clips (and tidy the other tracks). Shifting clips on one track only puts picture and sound out of sync. `place_exact()` puts a linked clip at an exact time (using another free track if something is already playing there).
- **Crop on a clip** is measured on the picture as shown (after flips), matching ffmpeg's `hflip → crop` order. Since project version 2, cropping only hides part of the picture: `project.clip_layout()` sizes the *whole* source (fit × `scale` × `stretch_x/y`), centred at (`x`,`y`) and rotated around that point, and the crop picks the visible sub-rectangle inside it. Version 1 files are converted on load (`_upgrade_v1_crop`). Use `clip_corners` / `visible_centre` / `set_visible_centre` / `fit_clip` rather than doing the maths again; rotating or resizing in the UI keeps the *visible* centre in place.
- **Transitions.** `Track.paired_prev(c)` says whether a clip blends with the one before it: it has `trans_in` and overlaps the previous clip by its duration. Otherwise `trans_in` / `trans_out` are "solo": an `xfade` with a transparent clip of the transition's length at the start / end of the element (preview: `_transition()` against an empty layer). Pair overlap is only allowed for paired clips (`_overlap_allowed`); anything else is pushed apart. Deleting the previous clip leaves the transition as a solo one.
- **Canvas background "blur"**: clips on the main track (bottom video track) get the blurred cover fill, exactly like a clip's own "Blurred background".
- **Preview canvas** (`preview_canvas.py`): handles are hit-tested in widget space; drags are computed in canvas px from a copy of the clip taken at mouse-down and applied through `editor.drag_transform` (snapshot + re-apply, as for the timeline). Snapping uses axis-aligned bounding boxes. Corner and side drags only snap when the clip isn't rotated (multiples of 90°). View options (snapping, grid, safe areas, resize modes) live in `QSettings` under `editor/…`, not in the project.
- **Canvas size changes** go through `ProjectEditor.set_canvas`, which calls `project.rescale_to_canvas`: clips keep their size and centre offset relative to the canvas *height* (so 16:9 → 9:16 keeps a landscape clip filling the height).
- **Slider values** (`edit_panels.SliderRow`) are a `ValueEdit`: double-click to type. The typed number is mapped back to a slider position assuming `fmt` is linear in the slider value (worked out from `fmt(lo)` / `fmt(hi)`), clamped to the range, and applied with `slider.setValue` so it's one undo step like a slider move.
- **Locked clips** (`Clip.locked`, preview only) show a lock badge on the timeline and a coral selection outline (`tracks_view.LOCKED`).
- **Output scale.** `Project.output_scale` (10–400 %, saved in the project) sets the exported size: `Project.output_size()` = canvas × scale, rounded to even numbers. `project_export.build` renders straight at that size (layout is in canvas fractions, so it scales cleanly); the Export tab's size options start from it. The Canvas tab's "Lock aspect ratio" is a view option (`editor/canvas_lock`); the ratio is taken from the canvas when the lock is ticked or the size changes elsewhere, and kept across locked edits so rounding doesn't drift.
- **Canvas vs transform.** The canvas (`Project.width/height/background`) is the frame of the output. A clip's `scale = 1` fits its (cropped) source inside the canvas; `x`/`y` are centre offsets as fractions of the canvas size; `rotation` is clockwise degrees.
- **Export** (`project_export.build`): every video track is flattened into a canvas-sized RGBA stream: elements (clips placed on transparent canvases, plus transparent gaps) joined with `concat`, or `xfade` where there's a transition. Every element is normalised to `fps`, `setsar=1`, `settb=AVTB`, otherwise `xfade`/`concat` refuse. Tracks are stacked bottom-up over the background with `overlay`, or for blend modes `blend` (base first, so Overlay conditions on the base like Photoshop/QPainter) + `alphamerge` with the layer's own alpha. Audio clips: `atrim`/`atempo`/`volume`/`afade`, `adelay` to their start, `amix normalize=0`, optional `loudnorm`. Colour looks reuse `write_cube_lut` per clip (`lut_N.cube` in the work dir; run ffmpeg with that as cwd). Formats: MP4 (GPU or CPU H.264), WebM VP9 `yuva420p`, MOV ProRes 4444 `yuva444p10le`, GIF.
- **Preview** (`compositor.render`): the same rules drawn with QPainter at preview size: each track into its own transparent layer (clips, fades, transitions mirroring `xfade`), layers composited with the matching `QPainter.CompositionMode`. `tests/test_compositor.py`-style side-by-side comparisons against exported frames were used to check them.
- **Playback** (`PreviewEngine`): Qt plays one file per `QMediaPlayer`, so each active clip gets its own hidden player (video: silent, into a `QVideoSink`; audio: with a `QAudioOutput`), up to 6 of each in an LRU pool keyed by clip id. A master clock (`QElapsedTimer`) decides where each clip should be; players drifting more than 0.25 s (video) / 0.12 s (audio) are re-seeked. Clips starting within 1.2 s are loaded and parked on their first frame. Paused: visible clips are seeked exactly and the frame is redrawn when they arrive. Drawing runs on a worker thread from a cached project snapshot (`_snap`, cleared by `refresh()`).
- **Simple → advanced** (`media_probe.project_from_simple`) turns trim/cuts into clips on V1 (+ linked sound on A1) and maps rotate/flip/crop/straighten/colour onto the clip settings and canvas.
- **Project files** are JSON (`.dgproj`, `"version": 1`). Paths are saved both relative to the project file (`rel`) and absolute; loading tries relative first. Unknown fields are ignored, so new clip fields can be added with defaults.

## Vulkan?
The user asked whether Vulkan would help next to OpenGL. Conclusion: not worth adding as a separate path. Drawing a frame (scale + blit) is trivial for any GPU API, and the real costs are decoding (already on the GPU via Qt) and CPU-side effects. Vulkan drivers on older iGPUs are also less reliable than OpenGL / D3D11. If GPU compositing is wanted later (blend modes, transitions and LUT colour for the project preview), use Qt's RHI (`QRhiWidget`, Qt 6.7+) which picks D3D11 on Windows, with Vulkan / OpenGL as alternatives, and keep `compositor.render` as the CPU fallback.

## Conventions
- Crop is stored normalised (0–1) relative to the picture **after** rotation. `EditorBase._guard_geometry` keeps the crop's real size and position when the rotation or fill mode changes.
- **Saving:**
  - "Save" overwrites, keeping the original in `.gallery_originals/` so it can be reverted.
  - "Save as copy" writes `name_edited.ext`.
  - Edited files keep the source's mtime, so they keep their place in the timeline.
- Long work runs in threads. Keep a reference until the thread finishes (`EditorBase._keep_thread`), or Qt crashes.

## Testing approach used so far
- Project export verified for every feature at once (two video tracks, wipe and crossfade transitions, image sequence, PNG title with fades, blur fill, colour look, rotation, linked sound + music) in MP4, WebM and MOV, plus Multiply blending and transparent WebM/MOV (alpha checked). Preview frames compared side by side with exported frames.
- Timeline interactions driven with QTest (trim with ripple, fade handles, magnetic reorder, split, remove marked part, undo/redo) with checks that linked sound stays in sync; save → load, migrate → move the folder → load (no missing files).
Development and testing were done on Linux:
- Headless runs with `QT_QPA_PLATFORM=offscreen` and `QT_AUDIO_BACKEND=alsa` (the latter avoids a PipeWire crash in containers).
- GPU drawing tested under `xvfb-run` with Mesa.
- Scripted QTest clicks and drags, with screenshots via `widget.grab()`.
- Exports compared frame by frame against the in-app render.
- Test media generated with ffmpeg: rotated phone-style clips and an HDR10 HEVC clip.

Not yet verified on real Windows hardware: GPU encoders (NVENC, Quick Sync, AMF), Windows GPU decoding, and whether Smart App Control allows `ffmpeg.exe`.

## Ideas not done yet
- GPU compositing of the project preview (see Vulkan above). The CPU preview manages roughly 30 fps at 1280 px on a desktop CPU with two tracks; on slow laptops use the Fast preview setting.
- Proxy files for 4K clips in projects (low-res copies made with ffmpeg, used only for the preview).
- A built-in text tool (titles without making a PNG first), and keyframed movement.
- Autosave / crash recovery for projects.
- GPU shader-based edit preview (colour LUT as a 3D texture), with a CPU fallback.
- HEIC support that's compatible with Smart App Control.
- Lossless trim (stream copy on keyframes).

## Repository and builds
- The repository root is the setup folder: `Install Desktop Gallery.bat`, `requirements.txt`, the docs and `files\`. The version number is `__version__` in `files/app/dgallery/__init__.py`.
- `tools/smoke_test.py` imports every module and checks the core project operations (place, split, speed, delete with ripple, save → load). `tools/mcp_test.py` runs the main window offscreen and tests AI control end to end through `mcp_bridge.py`, plus hostile requests. Run both before committing.
- `.github/workflows/build.yml` runs the tests on Windows (smoke, MCP, updater), then `tools/make_release.py` packages `dist/`: the setup zip, `app-update.zip` (just the app folder, top-level `app/`), `update.json` (app, repo, version, build = run number, channel, branch, libraries fingerprint, size, SHA-256, notes) and `notes.txt`. Every branch push republishes the rolling pre-release `test-<branch>`; a tag `v<version>` publishes a normal release. Bump `__version__` before tagging. `build_info.json` is written into the packaged app folder only; source checkouts don't have one, so they can't update themselves.
- `.gitattributes` keeps `.bat` files at CRLF line endings.

## AI control (MCP)
- **Files:** `mcp_server.py` (transport, safety checks, sessions, activity log), `mcp_tools.py` (the tools), `mcp_ui.py` (controller, top-bar button, activity log window, client setup text), `settings_dialog._ai_tab`, and `files/app/mcp_bridge.py` (stdio ↔ HTTP for Claude Desktop, run with the bundled `python.exe`). Settings keys: `mcp/enabled` (default off), `mcp/port` (47615), `mcp/token`.
- **No MCP SDK on purpose.** The official `mcp` package needs `pydantic-core` (compiled, possibly blocked by Smart App Control) and a web framework. The server is `http.server` + JSON-RPC: Streamable HTTP with plain JSON replies (no SSE stream, GET → 405). Protocol versions 2024-11-05 … 2025-11-25. Sessions via `Mcp-Session-Id`.
- **Request checks, in order** (`McpHandler._check_request`): loopback client → Host is `127.0.0.1:<port>`/`localhost:<port>` (DNS rebinding) → no foreign `Origin`, no cross-site `Sec-Fetch-Site` → path `/mcp` → not locked → bearer key (`hmac.compare_digest`; 10 failures/min lock for 60 s) → rate limit (240/min) → protocol version. POST bodies: `application/json` only (so plain HTML forms can't post), ≤ 1 MB, one message (no batches). No CORS headers ever.
- **Binding:** `127.0.0.1` only; `allow_reuse_address = False` and `SO_EXCLUSIVEADDRUSE` on Windows so no other program can bind the same port.
- **Threads:** tools never run on the server thread. `_MainThread.call` hands them to the Qt main thread through a queued signal and waits (15 s timeout). Never touch Qt objects in `McpServer` methods that run on the network thread.
- **Access levels:** every `Tool` has a `level`; only levels in `mcp_server.ALLOWED_LEVELS` are listed or callable. Today that's `read` only. Plan for editing (next stage): a `edit` level whose tools call the same `project.py` operations as the UI, each followed by `ProjectEditor.commit()` (one undo step each), a checkpoint at the first AI change with "Undo all AI changes", no tool that deletes or overwrites files, saving/exporting only after an in-app confirmation, and exports only to new file names in an approved folder. Raise or batch the 200-step undo history while an AI is connected. Never expose raw ffmpeg arguments or arbitrary paths.
- **Arguments** are checked by `mcp_server.validate` against each tool's schema (types, enums, ranges, max lengths, unknown keys refused). Keep schemas inside that subset.
- **Privacy:** tools report gallery files as `<folder label>/<path inside it>` (`ToolContext.rel`, labels from `library.folder_labels`, e.g. `Videos (2)` when names repeat), never a drive letter or full path; other files by file name only. No tool can add, remove or browse folders.
- **Preview image:** the last frame from `PreviewEngine.frameReady` (the composited canvas, no guides or handles).

## In-app updates
- **Shared files** (identical in Comfy Cleaner and Audio Converter; change them together): `files/app/app_updater.py` (GitHub lookup, checks, staging, roll back), `update_dialog.py` (Qt window, start-up hooks), `update_helper.py` (runs from `<install>/.update` after the app quits: `app` → `app.previous`, staged → `app`, puts the old one back on failure, writes `update-result.json`, restarts the app), `tools/update_test.py`, `tools/make_release.py`. App glue: `dgallery/updates.py` (repo, launch command, settings keys `update/*`).
- **Channels:** stable = `releases/latest`; test = release tag `test-<branch>` of the branch in `build_info.json`. Updates install only when `build` (the workflow run number) is higher.
- **Libraries:** `libs` is a fingerprint of `requirements.txt`. If it differs from the installed build's, the updater refuses and points to the full setup (the installer then reinstalls the libraries because its own requirements hash changed).
- **Checks** (`app_updater`): HTTPS to `ALLOWED_HOSTS` only, redirects re-checked, asset URLs must be under `github.com/<repo>/releases/download/`, size limits, manifest must name this app and repo, SHA-256 + size must match, zip entries must stay under `app/` (no `..`, absolute paths, drive letters, links), staged `build_info.json` must match, every `.py` must compile. The helper only accepts a staged folder inside `<install>/.update` and only restarts a program inside the install folder.
- **Never** add an MCP tool for updates.
