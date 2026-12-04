# DR3 client update log

What changed in each version of the DR3 client, newest first.

**v0.1.103**
- Setup now retries longer if Windows security software briefly locks the hosts file, so a fresh install is much less likely to need a manual restart of the setup step.

**v0.1.102**
- If DR3 is installed on a removable drive that blocks its port permission, the startup error now explains how to fix it (move DR3 to your main disk).

**v0.1.101**
- Improved the Linux port-443 permission setup so the local server starts more reliably, with a clearer message if it still can't.

**v0.1.100**
- The Linux download is now a compressed archive — extract it first, then run DR3 from the folder inside.

**v0.1.99**
- Fixed a Linux issue where the local server could not start when Easy Setup was off (port 443 permission is now granted automatically).

**v0.1.98**
- Fixed a Windows issue where starting or stopping DR3 could fail to update the hosts file (the game would not connect).

**v0.1.97**
- DR3 now runs on Linux as well — download it from the install page and run it next to your Proton game.

**v0.1.96**
- Fixed the manual setup scripts so the manual install option on the website works as described.

**v0.1.95**
- The overlay text files now update sooner after an event starts and clear automatically when the event ends or is aborted.
- Telemetry setup now recovers automatically on fresh installs, with a hint to restart the game if needed.

**v0.1.94**
- Security and stability improvements to the updater and the local server.

**v0.1.93**
- Your completed split times now show on the website even when a stage ends in terminal damage.

**v0.1.92**
- Fixed a rare case where a car's livery selection could be reset after visiting the garage with a damaged car.

**v0.1.91**
- Reverted the rallycross rejoin changes from the recent versions — behavior is back to how it was before them.

**v0.1.90**
- Fixed a crash that could happen when rejoining an event at a rallycross stage while driving a rally car (supersedes the 0.1.88/0.1.89 attempts — update to this version).

**v0.1.89**
- Improved how saved progress is restored for rallycross stages (further fix in 0.1.90).

**v0.1.88**
- Improved how saved progress is restored for rallycross stages (further fix in 0.1.89).

**v0.1.87**
- The website leaderboard now shows penalties for official dailies, weeklies, monthlies and time trials too.

**v0.1.86**
- The tyre damage popup on the website now shows real data for official dailies, weeklies and monthlies too.

**v0.1.85**
- Fixed the spelling of the Seat Ibiza RX.

**v0.1.84**
- Fixed a bug where DR3 could not connect after you approved the Windows security prompt.

**v0.1.83**
- Rallycross stages no longer record a huge fake penalty after finishing, and their lap times are now correct.

**v0.1.82**
- Opening DR3 while it's already running now just brings the open window to the front. Updates install themselves: DR3 closes briefly, updates, and reopens on its own.

**v0.1.81**
- Simplified telemetry setup — DR3 always uses its own dedicated data connection, so there is nothing to configure.

**v0.1.80**
- DR3 now sets up its own telemetry connection automatically, so it works alongside SimHub and other telemetry apps with no extra setup.

**v0.1.79**
- Fixed a bug where time trial results could be recorded twice or lose their tyre compound.

**v0.1.78**
- Fixed penalty detection showing tiny false penalties (like +0.6s) on clean stages.

**v0.1.77**
- Stage penalties are now shown on your club event results.

**v0.1.76**
- The streaming overlay now shows your club and stage number as soon as an event starts, with the correct total for multi-location rallies.

**v0.1.75**
- Fixed the token prefix shown in the command line help (dr3_ instead of df_).

**v0.1.74**
- The number of spare tyres you carry is now shown on the club event boards.

**v0.1.73**
- Fixed a setup failure on some PCs where the Windows hosts file was missing; DR3 now recreates it automatically.

**v0.1.72**
- Setup errors are now clearer: if Windows can't launch the admin helper, the log tells you what to do instead of a confusing code.

**v0.1.71**
- Fixed time trial distance recording on rallycross tracks (multi-lap runs).

**v0.1.70**
- Time trial distances are now recorded per run instead of adding up across repeated attempts on the same stage.

**v0.1.69**
- Fixed a crash that could happen when rejoining a club event at a rallycross stage you had already started.

**v0.1.68**
- Streaming overlay text files now work for all race types, and telemetry setup is more reliable.

**v0.1.67**
- Fixed a "Sign up to Racenet" prompt that could appear on the clubs screen for players without an old RaceNet account.

**v0.1.66**
- The telemetry status line now wraps instead of getting cut off, and the window is slightly taller so the Overlay page fits without a scrollbar.

**v0.1.65**
- Telemetry now works out of the box — DR3 sets up the game's data feed for you and shows its status on the Main tab.

**v0.1.64**
- The "Start automatically when DR3 opens" option is now off by default and can only be enabled once you've saved your game token.

**v0.1.63**
- Wheel wear now carries over between locations in multi-location rallies instead of resetting to a fresh set of wheels.

**v0.1.62**
- Your car setup is no longer reset after a terminal damage — it carries over to the next service area.

**v0.1.61**
- Fixed multi-location rallies: after terminal damage, the championship now only continues if a service area is actually ahead — otherwise it ends here.

**v0.1.60**
- Club events now show as completed on the clubs screen once you finish the current rally, and DR3 no longer flashes a console window at startup.

**v0.1.59**
- Fixed a rare connection problem where clubs would not load on PCs with certain old certificates installed.

**v0.1.58**
- Your best stage times are now tracked across club events, official dailies and time trials.

**v0.1.57**
- Club stage runs now record per-segment split times, so your best runs can be broken down section by section.

**v0.1.56**
- Fixed official stage times being recorded as Time Trial personal bests.

**v0.1.55**
- Your profile page now shows your driving stats — favorite car and location, most driven car and location, stages completed, distance, and input device — and you can pick on the account page which of those to show.

## 0.1.54
The window is a little taller so the update notice never forces scrolling, Uninstall DR3 moved to the bottom of the Logs tab, and closing while the server is running now offers Stop and Close.

## 0.1.53
After an automatic update installs when you close DR3, the install folder now opens so you can restart the app right away.

## 0.1.52
The server now starts automatically when you open DR3 — you can switch this off with the new option in the Main tab.

## 0.1.51
Fixed a bug where the automatic update was not installed when closing DR3.

## 0.1.50
When Verbose logging is on, closing DR3 now saves that session's debug log to a logs folder so it can be shared when reporting an issue.

## 0.1.49
DR3 now updates itself automatically — new versions download in the background and install when you close the app.

## 0.1.48
The main window now shows a small telemetry status line while the server is running, so you can see at a glance whether stage splits are being recorded.

## 0.1.47
Fixed an issue where split times were missing after finishing a club rally stage.

## 0.1.46
Fixed an issue where finishing a club stage could wrongly create or overwrite your time trial record.

## 0.1.45
Time trial results are now also recorded on the website, as personal bests per car and track.

## 0.1.44
Fixed a conflict with SimHub over a shared network port so both can run at the same time.

## 0.1.43
Stage results now include per-segment split times, and your total distance and stages driven are tracked on the website.

## 0.1.42
Test build for a championship layout experiment — no changes to normal play.

## 0.1.41
Added an experimental option to run a whole multi-leg championship as one event (off by default).

## 0.1.40
Fixed resuming after a wreck or retirement on longer legs so you continue from the correct stage.

## 0.1.39
Fixed missing car, class and flag on the leaderboard after retiring before a stage had started.

## 0.1.38
Fixed a game crash when starting the next rally after a wrecked stage.

## 0.1.37
Fixed retiring on the final stage of a rallycross round being recorded incorrectly.

## 0.1.36
Fixed a game crash when finishing a rallycross heat.

## 0.1.35
Wrecking a stage now correctly skips to the next service area, or straight to the next rally if there is no service left.

## 0.1.34
Wrecking your car now automatically advances you to the next service area, with skipped stages marked as not finished.

## 0.1.33
Fixed a game crash when continuing after wrecking your car mid-rally.

## 0.1.32
Fixed the wrong car class being shown in-game for Rally GT clubs.

## 0.1.31
Not-finished stages now show your car, class and flag on the leaderboard instead of a blank row.

## 0.1.30
Wrecking your car no longer records the stage as completed with a full time limit.

## 0.1.29
Driver flags now appear on in-game leaderboards, multi-location rallies show your total championship time, and the app tells you when a new version is available.

## 0.1.28
Added an in-app uninstall option.

## 0.1.27
Internal housekeeping — no changes to how the app works.

## 0.1.26
Fixed a startup error when pressing Start.

## 0.1.25
Improved the "Verbose logging" option and cleaned up unused settings automatically.

## 0.1.24
Improved the app window layout and removed the built-in overlay windows.

## 0.1.23
Renamed the "Streaming" tab to "Overlay" and fixed scrolling over its sections.

## 0.1.22
Fixed clipped text in the Overlay tab; scrollbars now only appear when needed.

## 0.1.21
Fixed the Streaming tab so all of its options are reachable.

## 0.1.20
Final test of per-car event restrictions — confirmed not possible, feature rolled back; no changes to normal play.

## 0.1.19
Further testing of per-car event restrictions — still crashed in the test clubs using them.

## 0.1.18
Experimental per-car event restrictions — crashed the game in the test clubs using them.

## 0.1.17
Added streaming overlays: text files for OBS/SimHub, a web overlay page, and a transparent in-game window.

## 0.1.16
Finished club events now show their results correctly in the Event Progress tab instead of a blank screen.

## 0.1.15
Fixed tyres carrying over incorrectly from rallycross to rally stages, and finished club event legs can no longer be restarted.

## 0.1.14
Fixed club leaderboards occasionally showing another club's results.

## 0.1.13
In-game club leaderboards now show your club's own results instead of official event data.

## 0.1.12
Rallycross cars can now be used in clubs, and your chosen car carries over between rallies in multi-location championships.

## 0.1.11
Added a per-event lap option for rallycross rounds.

## 0.1.10
Fixed wrong times shown on in-game leaderboards for later rounds of a championship.

## 0.1.9 and earlier
Initial development builds: connecting DiRT Rally 2.0 to the DR3 website, club browsing and stage submission, and the two championship types (Multi-Location Rally and Rally Season).
