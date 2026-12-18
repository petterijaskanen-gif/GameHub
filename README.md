# GameHub v0.41 — GOATED EDITION

A dark desktop game launcher built with Python, CustomTkinter and Pillow.

## Included
- Steam and Epic installed-game discovery (local manifests)
- Add, edit and remove custom games
- Custom covers, genre, description, working directory and launch arguments
- Game details window with playtime, launch count, last played and launch target
- Favorites, search, source filters and sorting
- Home dashboard and recently played list
- Gaming statistics page
- Live featured Steam discounts for the Finnish store
- Five accent colors, fullscreen (F11), saved settings
- Local JSON statistics and cached cover images
- Optional Steam playtime import through Steam Web API

## Run
1. Install Python 3.10 or newer.
2. Double-click `install_and_run.bat`, or run:
   `py -m pip install -r requirements.txt`
   `py gamehub.py`

## Optional Steam playtime sync
In GameHub > Settings, enter your Steam Web API key and SteamID64, save, then select Sync Steam Playtime. Steam profile game details must be public for the API to return owned-game playtime.

## Important limitations
- Steam/Epic discovery reads local launcher manifests; it does not install games or bypass either launcher.
- Steam playtime import is optional and requires the user's API credentials and a public game-details profile.
- Epic does not expose a supported public endpoint for third-party per-game playtime, so GameHub does not fabricate Epic playtime.
- GameHub can track elapsed time reliably for directly launched executable processes. Launcher-URL games can record launch events, but their process lifetime is not reliably attributable without deeper platform integration.
- Achievements are not yet integrated; the details page reports this honestly.
- Store deals come from Steam's featured specials endpoint and require an internet connection. Prices/discounts may change at any time.

## Build an executable
Run `setup.bat`. PyInstaller output is placed in `dist\GameHub\`. Test the generated build on your PC before sharing it.

GameHub stores settings and statistics in `%APPDATA%\GameHub` and custom game definitions in `mdt\data\games` beside the application.
