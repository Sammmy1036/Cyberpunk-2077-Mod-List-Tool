# Cyberpunk 2077 Mod List Tool

A companion app for Cyberpunk 2077 modding. It catalogs your mods, checks the core frameworks, reads framework logs, and builds a shareable mod list for troubleshooting. It works alongside **Vortex** and **Mod Organizer 2**, and connects to **Nexus Mods** to identify, track and update your mods.

## What's new in 3.0

- **New interface** built with pywebview (HTML/CSS). It's resizable and keyboard friendly, with a Cyberpunk-inspired look.
- **Accurate mod counts.** Files are grouped into mods. `mymod.archive`, `mymod.xl` and `r6/scripts/mymod` count as one mod, not three. REDmod (`mods/`), Input Loader (`r6/input`) and ASI plugins are now detected too.
- **Vortex and MO2 support.**
  - *Vortex:* mods deployed by Vortex are recognised from `vortex.deployment.json` and shown with their Vortex name, version and Nexus ID. The tool never moves Vortex's files, so Vortex won't report them as externally changed.
  - *MO2:* mods are read from your instance and profile (`modlist.txt`, `meta.ini`). You can toggle them here while MO2 is closed, and the game can be launched through MO2 so its virtual filesystem is active.
- **Nexus Mods integration.** "Log in with Nexus Mods" signs in through your browser (OAuth 2.0 with PKCE). Your sign-in is stored only on your PC, encrypted with Windows DPAPI, and only sent to Nexus Mods. If Windows can't encrypt it, it isn't saved at all and you sign in again next time.
  - Identify manually installed mods by file hash.
  - Check mods and core frameworks for updates.
  - Track everything you have installed.
  - Premium accounts can update manual installs in one click. Free accounts are sent to the Files tab.
- **Finding your mods on Nexus.** Nexus only indexes uploaded archives, not the files unpacked into your game, so manual installs are matched in layers:
  0. *Nexus links inside the mod's files.* Many authors put their mod page URL in `.xl`, `.reds`, `init.lua`, `.yaml` or readme files. Links to frameworks and other shared requirements are ignored.
  1. *Downloaded archives* (Downloads, the Vortex and MO2 download folders, plus folders you add). The file name gives the mod ID and version, and the contents are checked against what's installed. Exact.
  2. *Name search plus file check.* For mods still unmatched, the tool searches Nexus for the mod's name. The best candidates' file lists (Nexus "content preview") are then compared with your installed files. A match confirms the mod, and matching file sizes give the exact version.
  3. *Review and link queue.* Close-but-unconfirmed matches wait for you to confirm. Anything else can be linked by searching Nexus (or pasting a URL) right in the app.
- **GitHub mods** (e.g. RedHotTools): link a mod to its GitHub repository (or let the scan find the repo URL in the mod's files). Update checks use GitHub releases, and Update installs the release download. Native plugins also report their own DLL version.
- **Browse Nexus**: trending, new and recently updated Cyberpunk 2077 mods, plus search, with pictures, summaries and per-file Install (Premium) or Mod Manager Download (free). "Open full Nexus site" opens nexusmods.com in your browser.
- **Wrong match?** Click "Not this mod" in the side panel. The link is removed, and automatic matching won't pick that page for the mod again. Mods whose names differ only by a number (H8 vs H10) are never matched automatically.
- **Tracking.** Linked mods can be tracked on Nexus automatically. The Nexus page shows what's installed but untracked (with "Track all") and everything you track.
- **Your Nexus account on every page.** Your profile picture and name sit under the logo, so you can always see you're signed in.
- **Updating in the app.** Premium accounts download and install updates directly. Free accounts can turn on *Install "Mod Manager Download" files here* in Settings; the button on a mod's Files tab then installs into this tool. Links for other games are passed to the app that handled them before (Vortex or MO2), and switching the option off restores it. Replaced files are backed up, never deleted.
- **Install mod / Install a mod preset** (More actions). Install a mod or preset from `.zip`, `.7z` or `.rar`. Any file it would overwrite is backed up first; for presets you can choose to overwrite existing files instead.
- **Mod backups** (More actions → Back up or restore mods). Zip snapshots of every manually installed mod (enabled or disabled) and the core frameworks, made on demand or daily/weekly/monthly while the tool is open. Restore any backup with one click. Saved to `Documents\Cyberpunk 2077 Mod Backups` by default; the Overview shows when you last backed up.
- **Launch lock.** After you click Launch Game, the button shows *Starting…* and then *Game Running*, and blocks a second launch until the game closes. Running-game detection uses the Windows process list directly.
- **Live log checking.** Framework logs are re-checked every 2 seconds while the game is running (every 5 seconds otherwise). When a new error is written, the Logs page, the error count and "Mods named in errors" update straight away, without reopening the tab, and a pop-up names the log it's in. The Logs page keeps your place, and follows new lines if you're scrolled to the bottom.
- **Errors linked to the right mod.** Each error and warning is matched to the mod it's about, including lines that don't name the mod themselves (ArchiveXL's `Line #725: ...` right after `Loading "Mod.xl"...`, or "Some patches have not been applied" after the error that caused it), and file names with spaces. When the file is one part of a grouped mod, the file is named first ("FanRemover.archive.xl, part of ..."), and the Fix window can list it as a separate mod.
- **Fix window.** Click **Fix** next to a mod named in errors to check for an update, disable the mod or report a bug, with each error on its own line. Select text and press Ctrl+C, or right-click to copy a selection, a line or all errors. The log viewer works the same way.
- **Debug log** at `%APPDATA%\Cyberpunk2077ModListTool\cp77mlt.log` (Settings, then About).
- **Fixed: "Failed to remove temporary directory" pop-up** when closing the tool while the game is running. The game, your browser and your editor are now started in a clean environment, so they no longer lock the tool's temp folder.

## Using it

| Page | What it does |
|---|---|
| Overview | Available mod updates first (click Check now; the tool never checks on its own), mod counts, problems that need attention, and **Generate mod list** (saved to Documents by default, with Open/Copy). |
| Mods | Search, filter by state/source/location, toggle mods, select several (checkbox or Ctrl+click) for bulk actions, and click a mod to see its files and Nexus link. |
| Core Frameworks | Install state and version of RED4ext, Redscript, CET, ArchiveXL, TweakXL, Codeware and EquipmentEx, plus disabling them for vanilla testing. |
| Logs | Framework logs with errors and warnings highlighted, an errors-only filter, and "Mods named in errors" with a **Fix** button for each. Updates live while the game runs. |
| Nexus Mods | Connect your account, check for updates, identify manual mods, and manage tracking. |
| Settings | Game folder (auto-detected for Steam, GOG and Epic), launch method (Cyberpunk2077.exe by default; Steam or MO2 optional), mod managers, and mod list options. |

Disabled mods are moved to `Temporarily Disabled Mods` inside your game folder, the same as in 2.x. When installing or updating a mod would overwrite files, the old files are moved to `Temporarily Disabled Mods\_Backups (replaced files)\<date>` instead of being deleted, so you can roll back. Settings shows how much space backups use, with buttons to open or empty the folder. (Older builds called this folder `_superseded`.)

Requires Windows 10/11 with the Microsoft Edge WebView2 runtime (preinstalled on current Windows).

## Nexus Mods API use

The tool follows the [Nexus Mods API Acceptable Use Policy](https://help.nexusmods.com/article/114-api-acceptable-use-policy):

- **Sign-in:** OAuth 2.0 with PKCE (`cp77mlt/oauth.py`). The browser opens `users.nexusmods.com/oauth/authorize` and Nexus redirects to `http://127.0.0.1:51920/callback` on your PC. Tokens are stored encrypted with Windows DPAPI and refreshed automatically. There is no unencrypted or base64 fallback: if DPAPI fails, the sign-in is kept in memory for that session only. Personal API keys are not supported. Set `CLIENT_ID` in `cp77mlt/oauth.py` to the ID Nexus issues; builds without it can't sign in to Nexus Mods.
- **Identification:** every request sends `Application-Name` and `Application-Version`.
- **Only on user actions:** Nexus is contacted when you open the Nexus page, check for updates, find mods on Nexus, link, track, update or browse. Update checks and updates only ever happen when you click for them; there is no automatic or scheduled checking, and linking a mod doesn't check it either. Launching the tool makes no Nexus requests, and live log checking only reads files on your PC.
- **API only:** all lookups go to `api.nexusmods.com` (v1 REST and v2 GraphQL). The website search is never used, and each GraphQL operation is one fixed query with no alternative queries or endpoints tried on failure.
- **No bulk downloads:** the tool never downloads Nexus's full mod list. Unmatched mods are looked up one at a time (MD5 search, then name search), and only the names of mods you looked up are kept locally.
- **HTTP 429:** a 429 from any API or GraphQL request pauses *all* Nexus API requests from the tool until the reset time Nexus sends (`Retry-After` or the `X-RL-*` reset headers; 15 minutes if none). The running operation stops, and nothing else is requested in its place. The pause also starts early if the `X-RL-*` headers show the quota is used up.
- **Request volume:**
  - *Find on Nexus*: one request at a time, at most 40 name searches and 40 MD5 lookups per run (larger libraries continue on the next run). Each name search is one GraphQL request (a second only if the first finds nothing), and at most 2 candidates' file lists are checked. Searches are cached for a day, file lists for a week.
  - *Update checks*: one request to `mods/updated.json` (1 month) says which mods changed. Mods not on it are answered from cache (up to 28 days old); only changed or never-seen mods are fetched. At most 250 fresh requests per check; the rest continue from cache next time.
  - *Browse*: one GraphQL request per page (cards include pictures and summaries, so no per-mod requests). Trending is at most 3 requests, cached for 3 hours; other lists and searches are cached for 15 minutes to a day.

## Notes

- Antivirus tools may flag unsigned PyInstaller builds. Code-signing the exe avoids this.
- Make a mod backup (More actions) before disabling frameworks or importing presets.
- Unofficial fan-made tool, not affiliated with or endorsed by CD PROJEKT S.A. or Nexus Mods. MIT License (see `LICENSE`).
