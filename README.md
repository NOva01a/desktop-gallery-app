# Desktop Gallery

A Windows desktop gallery modelled on Samsung Gallery: browse a folder of photos, videos and music grouped by date, view them full screen, scrub through videos with live frame preview, do quick photo and video edits, and put together videos for YouTube, Instagram or TikTok on a simple multi-track timeline.

The window has three tabs at the top (switch with Ctrl+1 / 2 / 3):
- **Gallery**: browse and view.
- **Edit**: the photo editor, the simple video editor, or a video project (advanced editor). Press **Edit** in the viewer to jump here. You can go back to the Gallery and return to your edit.
- **Export**: save what you're editing as a video file, with presets and a queue.

## Download
**[⬇ Go to the Releases page](https://github.com/NOva01a/desktop-gallery-app/releases)**

1. Pick the newest release marked **Latest**. Releases marked **Pre-release** (named *test build*) are for trying out new features and can have bugs.
2. Under **Assets**, download the zip whose name starts with **Desktop-Gallery-Setup** (for example `Desktop-Gallery-Setup-v0.7.2.zip`). That's the full installer, the one you want the first time.
   - Skip `app-update.zip` and `update.json`: the app uses those to update itself.
   - Skip "Source code (zip)" and "Source code (tar.gz)": they're only the source code, for developers.
3. Unzip it and follow **Installing** below.

## Installing
**You don't need to install Python.** Unzip the download and run **`Install Desktop Gallery.bat`**:
1. Pick a folder. A **`Desktop Gallery`** folder is made inside it (the suggestion is your user's Programs folder; no admin rights are needed).
2. The installer downloads a small installer tool (uv), the **official Python from python.org** and the libraries. This is about 400 MB and takes a few minutes. The python.org Python is signed by the Python Software Foundation, so Windows Smart App Control lets it run.
3. Optionally it puts a shortcut on the Desktop.

The installed **`Desktop Gallery`** folder contains only what's needed to run the app:
```
Desktop Gallery\
  Desktop Gallery.bat     starts the app (you can drag a file, folder or .dgproj onto it)
  Create shortcuts.bat    puts a shortcut on the Desktop (run again after moving the folder)
  app\                    the program
  python\                 Python and the libraries
  README.md
```
- **Another PC, or sharing:** copy (or zip) the whole `Desktop Gallery` folder. It runs straight away on any 64-bit Windows 10/11 PC; nothing needs installing. Run `Create shortcuts.bat` there if you want shortcuts.
- **Updating:** run a newer installer and pick the same place (or the `Desktop Gallery` folder itself). The app is replaced; Python and the libraries are only downloaded again if they changed. Your settings, favourites and projects are kept.
- **The setup folder** keeps its downloads in a hidden `.cache` folder, so installing again is quick. You can delete the whole setup folder after installing.
- **Uninstall:** delete the `Desktop Gallery` folder and the shortcuts. Settings are stored per Windows user; the cache folder is set in Settings.

If something goes wrong while the app is running, a message box appears and the details are written to `%LOCALAPPDATA%\DesktopGallery\error.log`.

**Tooltips:** hover over any button, slider or control to see what it does and its keyboard shortcut.

## Gallery
- **Add folder…** (Ctrl+O) or drag folders onto the window. Add as many folders as you like, from any drive; nothing is copied or moved. Each one appears on the left (click the arrow to see its subfolders). Select folders and press **Remove** (or Delete, or right-click) to take them off the list; the files stay on disk. Ctrl+click or Shift+click selects several folders, to show or remove them together. A folder on a drive that isn't plugged in stays on the list, marked *not found*. Subfolders can be removed from the list the same way (only that subfolder's own files are hidden; its subfolders stay). To bring removed subfolders back, right-click the folder they belong to and choose **Show removed subfolders again**, or add the subfolder with **Add folder…**.
- Items are grouped by **day / month / year**, using the photo's EXIF date (or the file date for videos).
- Filter by **All media / Photos / Videos / Audio**. Ctrl + mouse wheel or the Size slider changes thumbnail size. F5 rescans.
- **Favourites:** click the star on a thumbnail (it appears when you hover), use the star in the viewer (Ctrl+D) or the right-click menu. **Favourites** in the left panel shows them all. They're stored in a small hidden file (`.gallery_favourites.json`) in each folder, so they stay with the files when you move or copy the folder.
- **Audio** (MP3, WAV, M4A, AAC, FLAC, OGG, Opus, WMA) shows as a waveform tile with its length. Opening one plays it with a large waveform you can click or drag to jump around.
- A yellow dot on a thumbnail means it was edited and the original is still kept.
- Thumbnails and timeline strips are cached on disk (folder and size limit in **Settings**).

## Viewer
| Action | Photos | Videos |
|---|---|---|
| Previous / next item | ← / →, PgUp / PgDn, side arrows | PgUp / PgDn, side arrows |
| Zoom / pan | Mouse wheel, drag, double-click; 0 = fit, 1 = 100 % | – |
| Play / pause | – | Space or click the video |
| Seek | – | ← / → (5 s), J (−10 s), Home / End |
| Frame by frame | – | , and . |
| Slow motion | – | **Press and hold** on the video (¼ speed until you let go) |
| Scrub | – | Drag along the thumbnail strip; the picture follows your finger and playback resumes where you let go |
| Save frame as photo | – | 📷 button or C |
| Loop / mute / volume | – | L / M / ↑ ↓ |
| Full screen | F or F11 (Esc to leave) | same |
| Details panel | I | I |
| Edit | E | E |
| Favourite on / off | Ctrl+D | Ctrl+D |
| Back to gallery | Esc | Esc |

Videos and music start playing when opened in the viewer. You can turn this off in **Settings > Appearance**. In the Edit tab nothing plays until you press play.

## Photo editor
- **Transform:** rotate 90°, flip, crop (free or 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, original), and **free rotation**. For free rotation, use the Angle slider or drag just outside a corner of the crop frame. The cursor becomes a curved arrow, and holding Shift snaps to 15° steps. *Corners after rotating* controls what happens to the empty corners:
  - **Zoom in** (no corners, ±45°)
  - **Blurred picture**
  - **Black**
  - **Colour…** (colour picker)
  - **Transparent** (saved as PNG)

  With the fill options you can rotate up to ±180°, and **Original size** / **Whole picture** set the output frame.
- **Adjust:** Auto enhance, exposure, brightness, contrast, highlights, shadows, saturation, temperature, tint, sharpness.
- **Filters:** Vivid, Warm, Cool, Fade, Vintage, Dramatic, Mono, Noir, Sepia, with a strength slider.
- **Undo / Redo** (Ctrl+Z / Ctrl+Y). Hold **Compare** (or the `\` key) to see the original.
- Double-click any slider to reset it.

## Video editor (simple)
- **Trim (Keep a part):** drag the yellow handles on the timeline, or press **I** / **O** to set the start / end at the playhead.
- **Cut out (Remove parts):** switch the Trim tab to *Remove parts*. Drag the red handles over a section you don't want, then press **Remove selected part** (or Delete). Repeat as often as you like. The removed part disappears from the timeline and the pieces close up. Each join gets a pair of **cyan handles**: drag them to bring back some of what was removed, or to remove a little more. Dragging all the way restores the whole part. Removed parts are also listed, so you can restore them from there.
- **Advanced** (top bar) switches to the advanced editor and carries your trim, cuts, speed, sound and colour edits over as clips on the tracks.
- **Speed:** 0.25× – 4× (audio pitch is preserved).
- **Transform, Adjust and Filters:** same as photos (including free rotation with blurred / black / colour / **transparent** corners), previewed live while the video plays. Transparent corners show as a checkerboard. They stay transparent when you export as WebM or MOV in the Export tab; MP4 can't store transparency, so they become black.
- **Audio:** remove the sound, or set the volume from 0–200 %.
- **Save** / **Save as copy** make a high-quality MP4 (or keep the original container). For GIF, WebM / MOV with transparency, smaller sizes and presets, use the **Export** tab. You can also save the current frame as a JPG.
- **HDR videos** (HDR10/HDR10+/HLG, common on recent phones) are detected automatically. The preview is tone-mapped so it looks right on a normal screen. When saving you can choose **Convert to standard range (SDR)**, which looks correct everywhere, or **Keep HDR**, saved as 10-bit HEVC with the HDR colour information. Colour adjustments and filters aren't applied when keeping HDR, and HDR10+'s scene-by-scene brightness data is not carried over.

## Advanced video editor (video projects)
Start one with **New video project** in the Edit tab, the **Advanced** button in the simple video editor, or **Edit** on a music file. It's meant for short and long videos for YouTube, Instagram and TikTok: record, clip, arrange, add titles and music, export.

**Layout**
- **Left:** your media. Choose *Gallery folder*, *This project's media* or *Favourites*, filter by type, and drag items onto the tracks (or double-click to add at the playhead). **Add files…** adds media from anywhere; **Image sequence…** adds a numbered series of images (`frame_0001.png …`) as one clip, with transparency.
- **Middle:** the live preview with a transform box on the selected picture:
  - **Drag inside** to move it.
  - **Drag a corner** to resize it: from its centre, or from the opposite corner with *Resize from the opposite corner*. It keeps its shape unless *Stretch freely* is ticked, which also shows Width / Height sliders.
  - **Drag the middle of a side** (cyan square) to crop that side.
  - **Drag just outside a corner** (rotate cursor) to rotate it; hold **Shift** for 45° steps.
  - It **snaps** (pink lines) to the canvas edges and centre, to the edges and middle of other pictures showing at that moment, and to the guides. Each can be switched on or off on the Transform tab, and holding **Alt** while dragging turns snapping off. *Lock on the canvas* stops a clip being changed with the mouse.
  - **Zoom the view** with the mouse wheel, toward the mouse pointer. The zoom slider under the preview and Ctrl+= / Ctrl+- / Ctrl+0 (fit) also work.
  - **Pan the view:** drag with the **right mouse button** (or the middle button, or hold Space and drag). A quick tap of Space still plays and pauses.
  - **Several pictures at once:** Ctrl+click or Shift+click more pictures (in the preview or on the timeline). The transform box then goes around all of them, and moving, resizing, rotating and cropping work on the whole selection as one item.
    - Cropping a side of the group crops the pictures that form that side.
    - Rotated pictures aren't cropped by the group box.
  - Zoomed out, the parts of the selected clip outside the canvas are shown faintly.
  - The speaker and slider under the preview set the **preview volume** (the video itself isn't changed).
- **Right:** the inspector for the selected clip (**Clip, Transform, Adjust, Filters**) and the **Canvas** (the size and shape of the finished video).
- **Bottom:** the tracks. Two video tracks above two audio tracks. Video 1 is the main track; Video 2 goes on top of it (titles, logos, picture-in-picture). **+ Track** adds up to 4 of each.

**On the tracks**
- Drop a video and its sound lands on an audio track underneath, **linked** (🔗). They move, trim and split together. Unlink from the Clip tab or the right-click menu to edit the sound on its own.
- **Move:** drag a clip. With **Magnetic** on (default), the gap closes behind it and dropping it on another clip makes room (before it if you drop on its first half, after it otherwise). Turn Magnetic off to place clips freely. **Snap** makes edges stick to other clips, the playhead and the marks.
- **Trim:** select a clip and drag its end handles. Handles are **yellow** for a whole clip and **cyan** when the clip is a slice of its source. Drag a cyan handle outwards to bring back footage that was cut away.
- **Selecting several clips:**
  - Ctrl+click or Shift+click clips to add them to the selection.
  - Drag on empty track space to draw a box: every clip it touches is selected (hold Ctrl or Shift to add to the selection).
  - Ctrl+A selects everything.
  - Drag any selected clip to move them all along the timeline, or up and down between tracks. Their sound stays in sync, and clips in the way are pushed to the right.
  - Delete, Split (S), Copy / Cut / Paste and Duplicate work on the whole selection too.
  - The inspector shows the settings of the clip you clicked last (outlined thicker).
- **Copy, cut, paste, duplicate:** **Ctrl+C / Ctrl+X / Ctrl+V / Ctrl+D**, or the right-click menu.
  - A clip is copied with its linked sound and every setting: transform, crop, colour, filters, fades, speed and transitions.
  - Ctrl+V pastes at the playhead. Right-click an empty spot on a track and choose *Paste here* to put it there. Duplicate puts the copy right after the original.
  - Copies can be pasted into another project too, while the app stays open.
- **Split:** **S** splits the selected clip at the playhead (or every clip there if none is selected). **Delete** removes a clip and closes the gap; **Shift+Delete** leaves the gap.
- **Remove a part from everything:** set **Mark in (I)** and **Mark out (O)**, then **Remove marked part** (Ctrl+Delete). It's cut from every track at once, so picture and sound stay in sync.
- **Fades:** drag the small white circles at a selected clip's top corners, or set them on the Clip tab. Pictures fade from / to transparent (black on the main track); sound fades from / to silence.
- **Transitions** (crossfade, fade through black / white, wipe left / right / up / down, swipe left / right / up / down, circle) work on any clip on any track. Use the Clip tab (*In* and *Out*), the right-click menu, or the diamonds on the timeline.
  - **Between two clips that touch** (diamond at the join): they overlap for the length of the transition and blend into each other. Their linked sound crossfades too.
  - **At a free end** (diamonds at the start and end of the selected clip): the clip blends in or out over whatever is below it, which is the other tracks or, if there's nothing, the background. For example, a title on Video 2 can wipe in over your footage and swipe away. The sound fades along with it. On the timeline these show as a blue shading; transitions between two clips show as white shading.
- **Speed:** 0.25× to 4× per clip (Clip tab or right-click). Sound keeps its pitch.
- **Blend modes:** each video track above the main one has a **Blend** menu: Normal, Multiply, Screen, Overlay, Add, Lighten, Darken, Difference.
- Track headers: the eye hides a video track; the speaker mutes an audio track. Right-click to rename or remove an empty track.
- Ctrl + mouse wheel zooms the timeline (or + / −, **Fit**); the mouse wheel scrolls.

**Transform vs Canvas (crop)**
- **Canvas tab:** the shape and size of the whole video (YouTube 16:9, Shorts / Reels / TikTok 9:16, Instagram 1:1 and 4:5, 4K, custom), the frame rate, and the background: **black, a colour, a blurred copy of the main track, or transparent**. *Blurred* fills the space around your main footage with an enlarged, blurred copy of it, which is ideal for a landscape clip made smaller in a vertical Short. The canvas is set automatically from the first clip you add. When you switch the canvas shape (e.g. a 16:9 video to a 9:16 Short), clips keep their size relative to the canvas **height**, so a landscape clip that filled the frame still fills the height of the vertical one and you just pick the part to show. With **Custom size**, tick **Lock aspect ratio** to keep the shape while you type a new width or height (2560×1300 with the width set to 1920 becomes 1920×976). **Output size** renders the finished video at a percentage of the canvas (200% turns a 1920×1080 canvas into a 3840×2160 video, 50% into 960×540) without changing how you edit.
- **Guides** (Canvas tab; never exported):
  - A **grid** that divides the canvas into 2–12 parts (3 = rule of thirds).
  - **Safe areas** at 90% / 93% (title and action safe).
  - **Phone app zones** for 9:16 videos.
  - Pictures snap to the guides when *Snap to guides* is ticked.
- **Transform tab:** where the selected clip sits on the canvas: position, size (it can extend past the edges), rotation, flips, width / height stretch, and cropping of that clip. Cropping only hides part of the picture; it doesn't make it bigger. **Fit** shows the whole visible part; **Fill** covers the canvas. Also here: lock, resize options and snapping options.
- **Blurred background** (Clip tab) fills the empty space around a clip with a blurred copy of it. Handy for vertical phone video in a landscape video.
- Photos and PNGs with transparency (titles, logos) can go on any video track to make text overlays, intros and outros.

**Saving projects**
- **Save** (Ctrl+S) writes a `.dgproj` file (plain JSON). It links to your media where it is; nothing is copied. File locations are stored relative to the project file as well as in full, so a project folder that's moved together with its media still opens.
- **Migrate…** copies the project and every file it uses into one new folder, sorted into `Videos`, `Images`, `Audio` and `Image sequences`, and saves the project there. Use it to move a project to another drive or computer. Your original files aren't touched. Afterwards you can open the migrated copy straight away.
- If files are missing when a project opens, their clips turn red and the app offers to look for them in a folder you choose (by file name, including subfolders).
- Undo / Redo (Ctrl+Z / Ctrl+Y) work for every change. Opening a `.dgproj` file (or dragging it onto the window) opens the project.

## Export tab
- Shows what's open in the Edit tab (a video project or a simple video edit).
- **Presets:** YouTube 1080p and 4K, Shorts / Reels / TikTok (1080×1920), Instagram square and portrait, a small file for sharing, an animated GIF, and a transparent overlay (WebM). Pick one, then change anything you like.
- **Formats:** MP4 (H.264, plays everywhere), **WebM (VP9) or MOV (ProRes 4444) with transparency**, animated GIF.
- **Size:** same as the project, or 2160p / 1440p / 1080p / 720p / 480p. **Part:** the whole video, or only the marked part of a project.
- **Even out the loudness:** levels the overall volume to −14 LUFS, the level YouTube, TikTok and Instagram use.
- **Queue:** *Add to queue* collects several exports (for example a YouTube and a TikTok version) and runs them one after another. Double-click a finished one to show it in File Explorer. GPU encoding falls back to the CPU automatically if it fails.

## Saving and reverting
- **Save** overwrites the file. The first time a file is overwritten, the untouched original is copied to a hidden `.gallery_originals` folder next to it. **Revert to original** (in the viewer or the right-click menu) puts it back.
- **Save as copy** writes `name_edited.ext` next to the original. Saving a video as a GIF always creates a copy.
- Edited files keep their original date, so they stay in the same place in the timeline.
- Photos keep their EXIF data. The orientation is baked in and the tag is reset.

## Settings (⚙ button or Ctrl+,)
**Updates**
- Shows the installed version and opens the updates window. See [Updates](#updates).

**AI control**
- Allow AI apps to connect, the port, the access key, and the setup to copy into an AI app. See [AI control (MCP)](#ai-control-mcp).

**Appearance**
- **Theme:** Follow Windows, Dark or Light. All icons are recoloured to stay visible in both themes.
- Start videos and music automatically in the viewer (on / off).

**Shortcuts**
- A list of every keyboard and mouse shortcut.

**Storage**
- Choose the cache folder.
- See how much space photo and video thumbnails use, and clear each one separately.
- Set a maximum cache size. The oldest-used files are removed automatically when the app starts.

**Performance**
| Option | What it does | When to turn it off |
|---|---|---|
| GPU video decoding (playback) | Decodes video on the graphics chip, including laptop integrated graphics. Much less CPU and battery use. | Green or corrupted frames, or videos that won't play |
| GPU drawing (OpenGL) | Scales and draws pictures and video frames on the graphics chip. Keeps 4K smooth. | The picture stays black or flickers (some remote desktops and old drivers) |
| Video edit preview | Fast (480p) / Balanced (720p) / Best (1080p) resolution for the live edit preview. Saved videos are always full resolution. | – |
| Thumbnail workers | How many thumbnails are made at once. | – |

Both GPU options take effect after restarting the app. If OpenGL doesn't work on a PC, the app detects it and draws with the CPU automatically. The **Slower PC preset** picks the fast preview and 2 workers.

**Export**
- **Encoder:**
  - **Automatic** uses a GPU encoder when one works on this PC: NVIDIA NVENC, Intel Quick Sync or AMD AMF. If none works, it uses the CPU. GPU encoding is several times faster, and the files are slightly bigger for the same quality.
  - **CPU only** gives the best quality per MB.
  - If a GPU encoder fails on a particular video, that export is redone on the CPU automatically.
- **GPU decoding during export:** on by default, and falls back automatically if it doesn't work.
- **HDR default:** convert to SDR, or keep HDR.

## Updates
Desktop Gallery can update itself from its GitHub page: **Settings > Updates > Check for updates…**

- **Stable releases** or **Test builds** (the newest build of the branch you installed from, for trying changes before they're released).
- **Check now** asks GitHub whether there's a newer version and shows what's new. **Update and restart** downloads it, checks it, closes the app, swaps in the new files and starts it again. If you have unsaved work, you're asked first.
- Only the app's own files (the `app` folder) are replaced. Python, the libraries, your settings, projects, photos and cache aren't touched.
- The version you had is kept, so **Go back to the previous version** works after an update (and you can go forward again).
- If a new version needs different libraries, the window says so and links to the full setup instead. Run it and pick the same folder to update in place.
- **Check for updates when the app starts** is off by default. **Never connect to the internet** turns update checks off completely.

**How it's kept safe**
- The app only connects to GitHub, over HTTPS with normal certificate checks, and only when you check (or turned on checking at start-up). Nothing about you or your files is sent.
- The repository is fixed in the app's code. Downloads that come from anywhere else, are bigger than expected, don't match the release's checksum, belong to a different app, or contain files that would land outside the app folder are refused, and nothing changes.
- The new files are checked before the app closes. If swapping them in fails, the old folder is put back.
- Older builds are never installed by an update, only by **Go back to the previous version**.
- Updates are published only by the build on GitHub, from this repository, so the GitHub account's two-factor authentication protects them.

## AI control (MCP)
AI apps on your PC, such as Claude Desktop, can connect to Desktop Gallery through MCP (Model Context Protocol). In this version they can only **look**: the app state, the video project with its tracks and clips, the media in your gallery folder, and a preview image of the current frame. They **can't** change, save, export or delete anything. Editing tools will come later, with undo and your approval for anything that writes files.

**Turning it on:** **Settings > AI control > Allow AI apps to connect**. It's off until you turn it on.

**Connecting Claude Desktop:**
1. In Desktop Gallery: **Settings > AI control > Copy setup for Claude Desktop**.
2. In Claude Desktop: **Settings > Developer > Edit Config**. Paste into `claude_desktop_config.json`. If the file already has `"mcpServers"`, add only the `"desktop-gallery"` entry inside it.
3. Save and restart Claude Desktop. Desktop Gallery must be running with AI control on.

Other AI apps that connect to MCP servers over HTTP: use **Copy setup for other AI apps** (address `http://127.0.0.1:47615/mcp` plus an `Authorization` header with the access key).

**While it's on**, the top bar shows **AI control on**, **AI connected** or **AI paused**. Click it to pause AI control (connected apps can't use any tools), open the **activity log** (every tool used and every refused request), or turn it off.

**How it's kept safe**
- Only programs on this PC can connect. The server listens on `127.0.0.1` only, so other devices on your network can't reach it.
- Every request needs the **access key**. Treat it like a password. **New key** makes a new one and disconnects every app using the old one. Ten wrong keys in a minute lock AI control for a minute.
- Web pages open in your browser can't talk to it. Requests from web pages, and tricks that make a web address point at your PC, are refused.
- The AI sees paths **relative to your gallery folder** and only the folder's own name, not your Windows user name or the rest of your disk.
- File and clip names are sent to the AI as plain data. There's no tool that could act on hidden instructions in them.
- Every tool runs inside the app, one at a time, alongside your own work, never in the background.

## Performance notes
- Folder scans, thumbnails, full-size photo decoding, edit previews and exports all run in the background, so the window stays responsive.
- Photo thumbnails use a fast reduced-size JPEG decode. Neighbouring photos are loaded ahead of time in the viewer.
- Timeline strips are saved, so a video you've opened before shows its strip instantly.
- Edit previews work on a reduced copy. The live video preview uses a colour lookup table, and its resolution is set in Settings. Saving always uses the full-resolution original.
- **Without a dedicated GPU:** integrated graphics (Intel/AMD laptops) are used for decoding, drawing and encoding when available. With no usable GPU at all, everything still works on the CPU, just with more CPU load.

## Windows Smart App Control
The app is built so it can run with Smart App Control **on**. It only uses widely used libraries: Qt, NumPy and Pillow. Video playback, scrubbing and thumbnails all go through Qt.

The one exception is saving edited videos and GIFs, which uses `ffmpeg.exe` from the imageio-ffmpeg package. If Windows blocks it, the app tells you so. Viewing, scrubbing, photo editing and saving video frames as photos keep working either way.

## Supported formats
Photos: JPG, PNG, WEBP, TIFF, BMP, GIF. (HEIC isn't supported. The libraries that read it are blocked by Smart App Control.)
Videos: MP4, MOV, M4V, MKV, AVI, WEBM, 3GP, WMV, MTS.
Audio: MP3, WAV, M4A, AAC, FLAC, OGG, Opus, WMA.
Projects: `.dgproj`.

Phone videos with rotation metadata are shown and exported upright.

## How the scrubbing works
All video handling uses Qt Multimedia, which ships with Qt's own signed video libraries. While you drag the timeline, the player is paused and seeked, and Qt renders the frame at that point. If the mouse has moved on by the time the frame arrives, it immediately seeks to the newest position. That way the picture keeps up as fast as your PC can decode. The timeline thumbnails and the gallery's video thumbnails come from a hidden, silent player in the same way (`dgallery/qtgrab.py`).

The colour adjustments are a single per-pixel function. On export it is baked into a 3D LUT (`.cube`) for ffmpeg, so the exported video matches the preview.

## Project layout
```
main.py                 entry point
dgallery/app.py         main window: Gallery / Edit / Export tabs, gallery page, navigation
dgallery/theme.py       dark / light / system colours; themed style sheets (@tokens)
dgallery/icons.py       SVG line icons recoloured for the theme
dgallery/favourites.py  favourites (hidden .gallery_favourites.json per folder)
dgallery/audio_view.py  audio player with waveform for the viewer
dgallery/waveform.py    audio peak envelopes via QAudioDecoder (cached in cache/waves)
dgallery/mcp_server.py  AI control: the local MCP server (safety checks, sessions, activity log)
dgallery/mcp_tools.py   AI control: the tools AI apps can use (read-only)
dgallery/mcp_ui.py      AI control: top-bar button, activity log window, client setup text
mcp_bridge.py           lets Claude Desktop (stdio) talk to the running app
app_updater.py          in-app updates: GitHub release lookup, download checks, staging (shared with other apps)
update_dialog.py        the Updates window and start-up hooks (shared)
update_helper.py        swaps the app folder after the app closes; also rolls back (shared)
dgallery/updates.py     Desktop Gallery's update settings (repository, launch command)
dgallery/gallery_view.py date-grouped thumbnail grid
dgallery/library.py     folder scanning / EXIF dates
dgallery/thumbs.py      thumbnail cache + image helpers
dgallery/viewer.py      photo / video viewer
dgallery/video_player.py player, controls, hold-for-slow-mo
dgallery/timeline.py    thumbnail-strip timeline with trim / cut-out handles
dgallery/qtgrab.py      grabs video frames with Qt (thumbnails, timeline strip)
dgallery/canvas.py      zoom/pan canvas (OpenGL or CPU) with crop overlay and rotate handles
dgallery/hdrconv.py     HDR frame tone-mapping for preview / thumbnails
dgallery/encoders.py    GPU encoder detection, encoder settings, HDR detection
dgallery/cache.py       cache folder, sizes, clearing, size limit
dgallery/settings.py    stored settings
dgallery/settings_dialog.py  the Settings window
dgallery/editing.py     edit model, colour pipeline, photo save, ffmpeg export
dgallery/edit_panels.py Transform / Adjust / Filters panels
dgallery/editors.py     photo and simple video editors
dgallery/project.py     video project model: tracks, clips, ripple edits, transitions, save / load, migrate
dgallery/project_editor.py  the advanced editor: media panel, preview, inspector, tool bar
dgallery/tracks_view.py the multi-track timeline widget
dgallery/compositor.py  draws a project frame for the preview (QPainter)
dgallery/preview_engine.py  synced Qt players per clip for live project playback
dgallery/project_export.py  builds the ffmpeg command for a project
dgallery/media_probe.py file facts via Qt; simple edit -> project conversion
dgallery/export_page.py the Export tab (presets, formats, queue)
```
