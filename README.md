<p align="center"><img src="assets/png/islet-128.png" width="96" alt="Islet logo"></p>

# Islet

*A little island for the top of your Windows screen.* (An islet is a small island.)

The logo is in `assets/`: `islet.svg` (the logo), `islet.ico` (Windows icon, 16–256 px), `islet.png`, and PNGs in `assets/png/`. `islet-detailed.svg` is an alternative, more detailed version.

**Start it:** double-click **Islet** (the shortcut with the logo) in this folder. You can copy that shortcut to your desktop, or right-click it → *Pin to Start* / *Pin to taskbar*.

## What it does
- **Compact:** shows the time and battery (with a charging bolt).
- **Music playing:** shows album art and animated bars tinted with the art's colour. Works with anything that shows up in the Windows media flyout: Spotify, YouTube in Chrome or Edge, Media Player, and so on.
- **Hover (or click):** expands.
  - With media: album art, title and artist, a progress bar you can click to seek, and previous / play-pause / next buttons.
  - Without media: a big clock, the date, CPU and RAM use, and a battery ring.
- **Pop-up alerts:** charger plugged in or unplugged, low battery (20/10/5%), Caps Lock on/off, and track changes.
- Hides itself while a fullscreen app (game, video) is in front.
- Clicks pass straight through the empty area around the pill.

## New in v2
- **Pop-ups:** volume and brightness bars, *Copied* with a preview of the text or image, Wi‑Fi connected/disconnected, camera or microphone in use (with the app name), timer done.
- **Privacy dots:** a green dot (camera) or orange dot (microphone) appears next to the island while one is in use.
- **Quick tools** (now on the Home and System pages): a focus timer, stopwatch and mute.
- **Scroll over the island** to change the volume.
- Turn off text previews in pop-ups with right-click → *Show copied text*. Text copied from password managers is never shown.

## Spotify
- Works with the Spotify desktop app (and the web player at open.spotify.com in Chrome or Edge).
- When Spotify is playing, the player shows the Spotify logo, a green progress bar, and **shuffle** and **repeat** buttons. Click repeat to go off → all → one.
- Click the album cover to bring Spotify to the front.
- The **Spotify** button on the dashboard opens the app, or the web player if the app isn't installed.
- **Video:** click the album cover (or the little screen icon) in the player to switch to the video view. It shows a live copy of Spotify's own Now Playing panel, including the looping Canvas video when a song has one.
  - The Spotify window must be open and not minimized. Other windows can cover it.
  - Turn on Spotify's Now Playing view: the button at the bottom right of the Spotify window.
  - If the video sits somewhere else, right-click the island → **Choose Spotify video area…** and drag a box over it. **Reset Spotify video area** goes back to the default.
  - The ♫ button returns to the normal player. The island remembers which view you used last.

## Music videos from YouTube
The video view can show the song's official music video from YouTube, muted, while Spotify (or any other player) plays the sound. This is the default. Switch with right-click → **Music video source**.

**No setup needed:** without a key, the island finds videos with the open-source tool *yt-dlp*. This is unofficial. It can stop working for a short time when YouTube changes something; running `Setup.bat` again updates it. Using it this way isn't allowed by YouTube's terms. If you'd rather use YouTube's official search, add a key (optional):

1. Get a free YouTube API key (takes about 5 minutes):
   1. Go to console.cloud.google.com and create a project.
   2. Open **APIs & Services → Library**, search for **YouTube Data API v3**, and click **Enable**.
   3. Open **APIs & Services → Credentials → Create credentials → API key**, and copy the key.
2. Right-click the island → **Set YouTube API key…** and paste it.
3. Play a song, hover over the island, and click the album cover or the screen icon.

- The video plays and pauses with the music. It jumps along when you skip ahead in the song, but it won't match the beat exactly, because many videos have intros.
- If a video's owner blocks embedding, the island automatically tries the next search result.
- Each new song uses one search. The free limit is about 100 searches a day, and songs you've played before are remembered, so they don't use any.
- Clicking the video plays or pauses the music.

## Look
- **Mac notch** (default): attached to the top edge of the screen, with curved "shoulders" like a MacBook notch.
- **Floating island**: a floating pill like the iPhone's Dynamic Island.
- Switch with right-click → **Look**.
- Mac-style details:
  - Apple-style smooth corners and a soft shadow when it opens
  - Content that fades and zooms between views
  - A waveform in the album's colour, and rounded icons that shrink a little when pressed
  - A dark rounded menu
- While music plays and a timer or stopwatch runs, the timer splits off into its own little bubble next to the island, like iOS does.

## File Shelf
Drag any file onto the island. It opens the **File Shelf** and keeps the file there (only a link, nothing is copied).
- **Shelves:** start with *Desk*. **+ New shelf** adds more; right-click a shelf to rename or delete it.
- **Paste with Ctrl+V:** copied files are added; copied images and text are saved as files on the shelf.
- **Choose files** picks files from a folder. **Recent ▾** sorts by date, name, type or size.
- **Select** lets you pick several files to **Copy** or **Remove**. **Copy all** copies every file, ready to paste into a folder or chat. **Clear** empties the shelf.
- Drag files back out into an email, chat or folder. Double-click to open, right-click for *Show in folder*.
- Files stay on the shelf until you remove them, unless you turn on *Remove after dragging out* in Settings → Shelf.

## Headphones
When Bluetooth headphones or earbuds connect, the island shows their name and battery level, if the device reports it. It also tells you when they disconnect, and warns you at 20% battery.

## The panel (new in 3.3)
Hover over the island and it opens into a wide panel:
- **Header:** the page name, the date or details, battery, a **Settings** button (gear) and a **close** button (×).
- **Dock** at the bottom: one icon per page. Hover over an icon to see its name, and click to switch.
  - **Home:** cards for now playing, CPU/RAM/disk rings, your next event, a focus timer (scroll over the play button to set the minutes) with a stopwatch, your last copied item, and your latest note. Click a card to open its page.
  - **System:** battery (time left or charging), Wi‑Fi with download/upload graphs, CPU/RAM graphs and disk use, and volume with a slider you can drag and a mute button.
  - **Music** (only while something plays), **Clipboard**, **Notes**, **Timers**, **Calendar**, **Shelf**, **Weather**, **Clock**, **Units**, **Links**, **Message**, **Phone Drop** and **Screen Time**.
- **Swipe sideways** with two fingers to switch pages. Over the song title, or on the small pill, a swipe skips tracks instead.
- **Drag the progress bar** to scrub through a song. Long song titles scroll.
- Pop-ups bounce in with a light shimmer, and an RGB glow surrounds the island while music plays.

## Clipboard, Notes and Links (new in 3.4)
These pages are in the dock. Click into them to type. While you're typing, the panel stays open; click anywhere else (or press Esc) to close it.
- **Clipboard:** a history of everything you copy: text, images and links (the last 200 text items and 30 images).
  - Filter by All / Text / Images / Links, or search.
  - **Copy** puts an item back on the clipboard (double-click works too), **Save…** saves an image, and **Pin** keeps an item when you press **Clear**.
  - Text copied from password managers is never saved. The history is stored only on this PC, in `%APPDATA%\WinIsland`, and isn't encrypted.
- **Notes:** a note list with search, plus an editor with bold, italic, underline, strikethrough, headings and bullet lists. Notes save as you type. Pin a note to keep it at the top.
- **Links:** a search box with buttons for Google, YouTube, GitHub, Stack Overflow, ChatGPT and Perplexity. Type an address to open it directly. **+ Add link** saves a bookmark, and links you copy show up below with a **Save** button.
- **Home** now shows your last copied item and your latest note. The note card's **+** button starts a new note.

## Timers, Clock and Units (new in 3.5)
- **Timers** (in the dock) has four modes:
  - **Pomodoro:** focus rounds with short breaks and a long break after the last round. Use − / + to set focus, break, long-break length and the number of rounds. **Auto-start next** runs the next phase on its own. A running session shows in the small pill, and a pop-up and sound mark each change.
  - **Countdown:** preset buttons (5–60 min), scroll over the ring to set minutes, pause/resume, and **+** to add a minute.
  - **Stopwatch:** start/pause, reset and laps.
  - **Water:** tap **+** for each glass. Set a daily goal, and optionally a reminder every so often (a pop-up). A small chart shows this week.
- **Clock:** the local time (digital or analog) and world clocks. **+ Add city** finds any city Windows knows. **Show seconds** and **24-hour** also change the clock on the small pill.
- **Units:** convert length, mass, temperature, data, volume, speed, time and currency. Type a number, pick units, **⇅ Swap**, **Copy**. Currency uses today's European Central Bank rates (fetched over the internet and cached for 12 hours).

## Weather, Screen Time and Message (new in 3.6)
- **Weather:** press **Change city**, type your city, and pick it from the list. You'll see:
  - **Now:** the temperature, conditions, high/low, feels-like, sunrise and sunset
  - **Hourly:** the next 6 hours with a temperature graph, plus humidity, wind and UV
  - **5-Day:** a forecast with temperature ranges

  Switch between °C and °F at the top. Data comes from Open-Meteo (free, no key) and refreshes every 30 minutes while the page is open.
- **Screen Time:** Islet counts how long each app is in front, stored only on this PC (in `screentime.json`). It doesn't count while you're away for 2 minutes or the PC is locked.
  - The page shows today's total, the apps used, a 7-day chart and your top apps.
  - Set a daily limit with − / +; when you reach it, the island tells you.
- **Message:** type up to 60 characters and press **Flash**. The island shows it as a banner.
  - Pick an animation (Slide, Fade, Type-on, Scroll, Pulse) and its speed, a colour (including Rainbow), and how long it stays (3–30 s).
  - **Repeat until taken down** keeps it up until you press **Take down** or click it.

## Phone Drop (new in 3.7)
Send files between this PC and your phone over your Wi-Fi. Nothing goes over the internet.
1. Open **Phone Drop** in the dock and press **Start**.
2. Scan the QR code with your phone's camera and enter the 4-digit PIN shown on the PC.
3. On the phone, tap to choose photos or files. They're saved to `Downloads\Islet Drop` and listed under **Received** (double-click to open).
4. To send files the other way, drop them on the page (or press **+ Add files**). They appear on the phone with a **Download** button.

The session ends after 10 minutes, when you press **Cancel**, or after 5 wrong PINs. The phone and PC must be on the same network. The first time, Windows may ask whether to allow Islet on private networks; allow it, or the phone can't connect.

## Calendar
The **Calendar** page in the dock is a month calendar:
- Today is filled in, and days with events have a dot. Click a day to see its events on the right. Use **‹ ›** (or scroll) to change month, and **Today** to jump back.
- **+ Event** adds your own event to the selected day: a name, a time and length, or *All day*. The trash icon deletes it. Your events get the same reminders as meetings.
- Meetings with a Teams, Meet, Zoom, Webex or Jitsi link get a **Join** button.

## Calendar & meetings
1. Open Settings → **Calendar** and paste your calendar's private iCal link. Settings shows step-by-step help for Google, Outlook and iCloud. You can add several links, one per line.
2. Islet then:
   - shows **Up next** (your next 3 events, with all-day events marked) on the **Calendar** page
   - pops up **10 minutes before** a meeting
   - alerts you with a sound and a **Join** button when a meeting starts. Join links are found automatically for Teams, Google Meet, Zoom, Webex and Jitsi.
3. The calendar refreshes every 10 minutes, or press **Sync now**. Repeating meetings are handled and cancelled ones are hidden. Keep the link private: anyone who has it can read that calendar.

## Installing Islet as a normal Windows app
- **`dist\Islet-Setup.exe`** is a one-file installer (about 200 MB) you can keep or share. It doesn't need Python or admin rights. It installs to `%LOCALAPPDATA%\Programs\Islet` and adds:
  - a Start menu shortcut, plus an optional desktop shortcut
  - optional "Start with Windows"
  - an entry in **Settings → Apps** with an Uninstall button
- Uninstalling closes Islet and removes it. You can choose whether to keep your settings and shelf list. It only removes shortcuts that point to Islet.
- To rebuild after changing the code, double-click **`Build Installer.bat`**, which runs `build.py`. `build.py --setup-only` rebuilds just the installer.
- Silent install, for scripts: `Islet-Setup.exe --silent [--dir PATH] [--desktop] [--startup] [--no-launch]`

## Settings
Click the gear in the panel, the tray icon, or right-click the island → **Settings…**. Sections:
- **General:** start with Windows, 12/24-hour time, seconds, °C/°F
- **Notch:** Mac notch or floating island, and visibility:
  - **Always:** always shown (hidden only behind fullscreen games and videos)
  - **Smart:** also hides behind maximized windows (pop-ups still show)
  - **Minimal:** a thin handle at the top until you hover
- **Appearance:** accent colour (blue, purple, pink, orange, green, teal) and the music glow
- **Modules:** choose which pages appear in the dock
- **Live Activities:** a switch for each pop-up
- **Music & Video**, **Calendar**, **Shelf**
- **Privacy & Backup:** turn the clipboard history off or clear it, and **Export…** / **Import…** a .zip backup of your settings, notes, links, clipboard and screen time (importing restarts Islet)
- **About**

## Use it
- Double-click **`Start Islet.bat`**.
- **Right-click** the pill or the tray icon to turn on *Start with Windows* or to quit.

## First-time setup on another PC
Install Python 3.10 or newer, then double-click `Setup.bat` (or just `Start Islet.bat`, which runs the setup on first launch).
