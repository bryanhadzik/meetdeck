# Changelog

## Unreleased

- **Videos on the TVs.** Settings > Screens > Videos takes MP4 uploads; each gets a button under Screens in the tab
  bar that plays it full screen on every meet board TV (over go-black too) and goes back to the board when it ends.
  Click it again to stop early. Sound where the TV's browser allows it, otherwise muted. `?novideo` keeps a TV off it.
- **Videos on the TVs: TV browsers.** Each board reports how the video went (GET /api/screen_video, "reports"); a TV browser that won't start it hands it to Fully Kiosk's own player where Fully's JavaScript interface is on.
- **Slideshows on the TVs.** Settings > Screens > Videos also takes a .zip of pictures plus show.json; it plays as an HTML slideshow (slow zooms, crossfades, banner) for TVs whose browser won't draw video.
- **Slideshows loop until the meet starts.** A slideshow plays over and over and fades back to the board 5 minutes before the next session that day (MeetDeck now sends its session start times with the start lists; the warm-up slide's start time wins on the first day). The Screens button shows "loops until 2:55 PM". With nothing starting later that day it loops until Stop. A TV that reloads joins in.
- **TV videos and slideshows show over Go black.** They sat under the Go black cover, so with Go black on the TVs stayed black while the video played.
- **Underwater camera timed to its delay.** The camera runs about 2 s behind, so the stream cut at the start showed
  swimmers still on the blocks. The cut now goes in at start + camera delay + in-the-water time (defaults 2.0 + 0.6 s,
  the start taken from the console clock) and holds 2 s (was 5). If the operator switches scenes while it waits,
  it doesn't cut.
- **Dive clip on the meet board.** With "Meet board: show a dive clip" on (Stream page), the underwater camera is
  kept in a 1-second-piece rolling buffer; after each start the 2 s around the entry is joined into an MP4 (stream
  copy, no re-encode) and the spectator board plays it full screen at half speed, then closes by itself.
  "Test the board clip now" treats now as a start, for setting the delays with a stopwatch. Skips the test race.
  `/uw/clip/<name>`, `POST /api/uw/test`, `GET /api/uw/status`; `?nouwclip` turns it off on a board page.

- **Pink noise level** slider beside the Pink noise button (-50 to -10 dBFS, default -20), separate from the
  music and announcement volumes; it changes the noise while it plays and is saved.

- **Pink noise** (Music page audio tests): steady looped pink noise on the pool speakers at -20 dBFS RMS
  (a standard reference level) for setting mixer/amp gain and checking each speaker zone. The music dips
  under it; press again to stop. Stops if the speaker tab closes. `POST /api/announce {action: noise, on}`.

- **Play one announcement** (Music page, next to Test audio system / Test on this device): says one
  announcement once on the pool speakers - the meet's first heat, or a sound-check line with no meet loaded.
  Nothing is marked announced and the heat queue doesn't move. `POST /api/announce {action: test_one}`.

- **Video touch detection rebuilt from hand marks.** The old rule took the first burst of motion near the wall,
  which is the swimmer's last strokes - about 2.5 s early on every lane. A touch is now the sharp rise in
  near-wall motion right after the glide into the wall (lull, then rise). Against 18 hand-marked touches:
  median miss 0.19 s, 17 of 18 within 0.5 s (was 0 of 18). When the pad and the watches disagree it searches
  near each and keeps the clearer touch, so a bad pad no longer steers it. `tools/touch_eval*.py` re-run
  the comparison against `/api/video/marks`.

- **Play a warm-up song by hand.** Each song on the warm-up list has a ▶ button: it plays now, and the shuffle
  carries on after it.

- **Underwater camera at each start.** Stream page: a switch, a hold time (default 5 s) and the OBS scene name.
  At each race start OBS hard-cuts to the underwater scene, holds, then returns to the scene that was on.
  Skipped for the test race, a missing scene, or an underwater camera with no picture; a scene change by
  the operator during the hold is kept.

- **Stream moved off YouTube.** The YouTube channel setting is gone: `/api/stream_link` now only says
  `live` / `off` (the player's address is a MeetDeck setting, Cloudflare Stream by default). QR and
  warm-up slides say "live stream"; "Copy YouTube chapters" is now "Copy event times"
  (`/api/stream/chapters`, module `stream_chapters.py`).

- **One top bar with MeetDeck** (static/appbar.js, same file in both): Set up meet · Run meet · Music,
  Screens ▾ (meet board and stream pages, warm-up / timers / break / go black / refresh) and
  ⚙ Setup ▾ (settings, team colors, state times, meet files, update, debug when on), plus a status dot.

- **Debug tab hidden** from the top links unless Settings > Troubleshooting tools turns it on.

- **Top links:** "Overlay" is replaced by the two pages that are live in OBS: Lower Lanes
  (/overlay/race?layout=strip) and the lane rail (/overlay/lanes), both over a pool photo.

### Changed (stream)
- **Lane rail (/overlay/lanes):** an event title above the lanes (EVENT 9, the event
  name, Heat 1 of 2). `title=0` turns it off.
- **Lane rail hides during the break** while the results band is up.
- **Event 99 is a test race:** nothing from it reaches the meet board, the overlay,
  announcements or the race history (setting `test_event` changes the number).

### Changed
- **School codes match the state Team Manager list (utahswimcoach.com).**
  Every 5A (regions 4-7) and 2A school is built in with name, colors, logo and
  class: Cyprus, Granger, Hillcrest, Hunter, Kearns, Taylorsville, West, Box
  Elder, Bonneville, Clearfield, Northridge, Roy, Alta, Bountiful, Olympus,
  Skyline, Viewmont, Woods Cross, Maple Mountain, Payson, Pleasant Grove,
  Spanish Fork, Salem Hills, Springville, Timpview, Gunnison Valley, Vanguard
  Academy, Wasatch Academy, Rowland Hall and Havenwood Academy.
- The state list's codes now resolve for schools we already had (TOOE, RIDG,
  EMER, OGDE, SJCH, MANT, NSPH, UNIO, DELT, PHAL, PROV, SA, WASA, DIXI, VS,
  COLT, JOR, JD, JM, MHS).
- **Code fixes:** THS is Timpanogos and TIMP is Timpview; CRIM is Crimson
  Cliffs and CCHS is Cedar City. Saved Team Colors rows and the old built-in
  logos move over on first start (an uploaded logo is never touched).
- A meet file's school name now wins over a code that belongs to another
  school, so a Tooele file using THS still shows Tooele.

### Changed
- Meet board results: a SEASON BEST lane is highlighted - the row glows green with a green edge and the time turns green.

### Changed
- Women / Men instead of Girls / Boys on the meet boards, the stream overlay and State Times, to match the printed meet program.

### Changed
- Break slide on the meet boards: results in bigger type (two columns, scrolling when they don't fit), relays shown as "Grantsville \"A\"", and a larger Still to come list.

### Added
- Break slide on the stream: the race overlay in OBS shows "Results so far" as a band along the
  bottom during the break - team scores, the events swum so far two at a time with their top three
  (changing every 7 s, looping), and what's still to come. `?nobreak` keeps it off an overlay.

### Changed
- Automatic announcements pause at the break: after the last heat of the break event (Break slide,
  automatic after event N) the next heat isn't announced by itself.
- Meet board: SEASON BEST fits its column (two lines) instead of running over the team name, and the
  state qualifying time line shrinks to fit instead of being cut off.

### Added
- Announcements on the stream: with "Play announcements on the stream" on (Music page > Stream
  audio), the race overlay in OBS plays every announcement into the stream, and the checked OBS
  sources (the camera) are muted while it plays and turned back on a moment after. Shares the music
  mute's bookkeeping, so an announcement ending mid-song never unmutes the camera. In OBS the overlay's
  browser source needs "Control audio via OBS". `?annaudio=0` keeps an overlay silent.

### Added
- Three more one-touch announcements on the Music page: "Clear the pool" (Swimmers, please clear
  the pool), "Quiet for the start", and "Need more timers".

### Changed
- Warm-up slide: after going through every heat it now shows each school's swimmers and the
  events each one is swimming (relays included), then loops back to the first event. On the
  meet boards the schools follow the heats in the scroll.
- Stream warm-up band: long swimmer names wrap to a second line instead of being cut off with
  "...", the band gives the heat more room (the QR caption sentence is dropped there), and a name
  that still won't fit gets slightly smaller type and then a first initial.

### Changed
- Music page: the "Clear the pool" announcement button is now "Close the pool" (same recording).

### Changed
- The meet start time set in MeetDeck (Meets tab or Meet database > Meet) comes over with
  the start lists and sets the warm-up slide's start time.

### Added
- Built-in logos and board colors for West Field (WFHS) and West Jordan (WJHS),
  the two 5A visitors on the 2026-27 Tooele County home-meet schedule. Millard
  now races 2A state cuts instead of the host's class.

### Added
- **Copy YouTube chapters** (Settings > Stream): after a streamed meet, one click copies
  "M:SS Event N Name" lines for the video's description. meet-board now notes when the
  OBS stream starts and when every race starts; each event's chapter begins 30 s before its
  first race. Pick an earlier stream from the list. Kept 45 days in stream_log.json.
- Overlay delay (Settings > Stream): hold the stream overlays' updates N seconds so the
  lanes and times line up with a camera feed that reaches OBS late. Changes reach open
  overlays at once; `?delay=N` on one overlay's URL overrides it. Default 0.

### Changed
- At the meet start time set for the warm-up slide, the slide comes down by itself
  and the boards show the first heat (the console takes over once it sends a heat).
  It fires once per meet day, so putting the slide back up by hand keeps it up.

### Changed
- Fremont's Team Manager code FREMT now gets the Fremont logo and colors. Aliases
  saved on the Team Colors page now add to the built-in ones instead of replacing them.
- Start lists sent from MeetDeck also set the meet name shown on the boards and
  the stream overlay.

### Added
- Announcements: one-off buttons for "Please stand for the national anthem",
  "Coaches and captains meeting under the scoreboard" and "Welcome to our meet"
  (clips x_anthem, x_meeting, x_welcome; the PC voice until they're recorded).

### Changed
- Auto-announce fires as soon as every swimmer in the heat has touched (a final
  time with a place), not only when the clock is reset or the heat changes.
- Debug page: warns when meet-board is replaying a recording, which fights with the
  simulator buttons.

### Changed
- State cuts: teams with no classification (Black vs Blue, clubs, unknown
  visitors) now race **the host team's class** by default instead of a fixed 4A.
  A fixed class or "no cut" can still be picked; a board on the old 4A default
  switches to the host's class.

### Added
- **Announcements** on the music page: one big Announce button calls the next
  event/heat ("Event 4, Women's 200 IM, Heat 1"; later heats just "Heat 2") and
  moves on. Arrows pick a different heat. Optional auto-announce a few seconds
  after the last race of a heat finishes (off by default, with a cancel). The
  speaker tab plays it and dips the music. Uses pre-recorded voice clips
  (`POST /api/announce/clips`, a zip); anything missing is spoken by the PC voice.

### Changed
- meet-board-launcher.exe: double-click it instead of the .cmd - it has the
  meet-board icon and opens the launcher with no PowerShell window. The launcher's
  Update fetches it, and the desktop shortcut points at it.
- The launcher shows the new icon (it was stuck on the old one) and puts a
  meet-board shortcut with that icon on the desktop the first time it opens.
- New, festive icon: a scoreboard with fireworks (exe, tray shortcut, browser tab).
  Source is assets/meet-board.svg.

### Added
- `GET /api/startlists` returns the loaded MeetDeck meet (`meet: {id, name, date}`),
  so MeetDeck can flag a board that still has another meet loaded.
- **This season's state standings** (from utahswimcoach.com, sent with MeetDeck
  start lists). On the blocks each ranked swimmer shows their class rank
  ("4A #12") in a STATE RANK column; a finish faster than their season best
  shows SEASON BEST. The header adds this season's #32 time (#20 relays) next
  to last season's state cut. Toggle on Meet Files -> State qualifying times.
- **Phone results QR code on the meet boards.** Settings -> Phone results takes
  the address of the public results page MeetDeck publishes. The boards show a
  small code in the corner and, every few minutes between races, a full-screen
  slide with a code big enough to scan from the stands. `?noresultsqr` hides it
  on one screen.
- **YouTube channel setting** (Settings -> Phone results). `/api/stream_link`
  gives the channel's `/live` address (always the broadcast that's on now) and
  whether OBS is streaming; MeetDeck puts it on the phone results page.

### Fixed
- A team whose name was left blank on Team Colors showed its code ("MILL") on
  the boards. It now shows the school's name: the built-in one, or the meet
  file's team name without "High School".

### Changed
- **Meet board relays line up as columns.** In the water, every relay name
  gets the width of the widest one in the heat and the leg names sit in two
  aligned columns, so the legs start at the same place on every row; a long
  surname only shortens when there truly isn't room. The lane number sits
  tighter to the colour stripe and the relay name is a touch smaller, which
  gives the names more room.

### Added
- **Use your own CA's certificate for the phone-mic page.** Settings -> Phone
  mic (HTTPS) shows the certificate the https listener serves (who signed it,
  what addresses it covers, expiry) and installs a certificate + key + CA from
  your own CA, so a phone that trusts that CA opens `/listen` with no warning.
  The key is checked against the certificate before anything is replaced, and
  the listener picks up the new certificate without a restart. `/https/ca.crt`
  hands out the CA certificate for installing on a phone. With a CA-signed
  certificate installed, `http://<pc>:5000/listen` goes straight to the https page.

### Added
- **Check the sound from the stands with your phone** (`/listen`, linked on
  the Music page). Open it on a phone in the seats and tap *Start listening*.
  It knows when the announcer is talking (from the pool PC's mic) and measures
  how far the announcer stands above the room - crowd, music - right where
  people sit. It then turns the mic's *level in the mix* up or down (2 dB at a
  time, every 8 s at most) to keep the announcer about 12 dB over the room, and
  says so when the mic is already at 100% and the amp needs turning up. It
  also checks the tone in the stands and, if the pool is booming, suggests a
  low-mid cut you can apply with one tap. Every Music page shows the last
  stands reading. Works alongside mic Auto (that sets the gain at the mic;
  this sets the level the stands hear).
- **HTTPS listener on port 5443** (phones only give a page their microphone
  over https). meet-board makes its own certificate on first start; the phone
  warns once that the connection isn't private - tap through it. Set
  `https_port` to 0 in settings.json to turn it off. Needs the `cryptography`
  package (now a dependency).

### Added
- **Mic Auto mode** (Music page -> Microphone -> Auto). The speaker tab listens
  to the room between words and works out where you are: *Quiet room*, *Busy
  (warm-up, crowd arriving)* or *Loud (racing, cheering)*. It then sets, on its
  own: the mic gain (rides the talker toward a steady level, only while someone
  talks, and never so high the crowd noise comes up with it), the low cut
  (80 / 120 / 150 Hz), when the music counts someone as talking (just above the
  room noise) and how far the music dips (8 / 12 / 15 dB). A howl (feedback)
  pulls the gain down 6 dB at once, then lets it back once it stays quiet.
  Every Music page shows what Auto is doing; *Keep these settings* turns Auto
  off and saves its values as your manual ones. EQ, compressor and the mic's
  level in the mix stay yours.

### Fixed
- **Stansbury no longer splits in two on Team Colors.** Saving the page kept
  a nameless row for SHS (Stansbury's other code) with an auto color, which
  then showed as its own team; codes another school claims are no longer
  saved unless you give them a name. Same for DPHS (Deseret Peak).
- Team Colors shows each school's logo even when it's saved under its other
  code (STAN shows the SHS logo).

### Added
- **Every UHSAA 3A and 4A school built in** (2025-27 alignment, 51 schools):
  name, board colors (from MaxPreps, lifted to read on the dark board), logo
  and classification. 34 schools are new, each with a team code and a few
  other codes; any code is also matched to its school by the school name in
  the meet file. Wasatch is classed 6A (it swims up). Change any of them on
  Team Colors.

### Added
- Built-in team names and colors for Ogden (OGDEN), Logan (LHS), St. Joseph
  (SJCHS), Ben Lomond (BLHS) and Fremont (FREM, also FHS / FREMONT), with
  their classifications.
- **Built-in school logos** (static/logos): the 19 teams' logos now ship
  with meet-board and are copied into the logos folder on first start. A logo
  you uploaded is never replaced, and one you removed stays removed.

### Added
- **Start lists from MeetDeck.** `POST /api/startlists` takes the start lists
  straight from MeetDeck's meet database (Database page -> *Send start lists*,
  or automatically after scratches and lane moves). It loads like a .hy3 does:
  event names, heats and lanes, seed times, ages and team names - plus each
  relay's swimmers' last names in leg order, which .scb start lists can't carry.
  The Meet tab shows where the schedule came from. A bad push leaves the board
  unchanged. Answers CORS so MeetDeck can send from the timing laptop's browser.
  `GET /api/startlists` reports what's loaded. Format: `startlist_json.py`.

### Changed
- **Admin pages reorganized.**
  - *Meet* (was Meet Files) is the one place for the meet: its name, start
    lists (.hy3 / .scb), the CTS watch folder, time standards and records.
    The warm-up slide no longer has its own meet name; it uses this one.
  - *Team Colors* now also holds the team names used for scores.
  - *State Times* is its own tab (was on Meet Files).
  - *Settings* keeps the console, screens, warm-up slide, OBS and board
    display options.
- Lanes are always 8 and the course is always short course yards: both
  settings removed (and set on start).
- Ad display removed (setting, the images, and the ad spot on the scoreboard
  and 1080p overlays).

### Added
- **Microphone, mixed with the music** (Music page -> Microphone). A USB mic
  (or a wireless receiver into line-in) on the pool PC plays through the
  speaker tab's output alongside the music, with its own channel strip:
  on/off, mute, input picker, live level meter, mic gain, level in the mix,
  low cut (rumble/handling noise), bass (120 Hz), mid (adjustable frequency),
  treble (6 kHz), compressor (threshold + ratio), and an optional automatic
  dip of the music while someone talks (how far, and how loud counts as
  talking). Controls work from any Music page (phone, tablet) and apply live;
  settings are saved. The speaker tab must be opened as
  http://localhost:5000/music?speaker=1 on the pool PC (browsers only allow a
  mic on localhost), which is what the launcher already opens.

### Added
- **Music fades:** 2-second fade-in whenever a song starts or resumes, and a
  2-second fade-out on stop, pause and when switching songs (out, then the
  new song fades in). A song that plays to its end fades over its last 2 s.

### Fixed
- **Results stay up until the next race starts - for real this time, and a
  refresh no longer drops them.** Watching the pool console live showed what
  it really sends: no places, a touch may show the running total or only the
  lap time, stray touches happen (an extra 15.54 mid-200), every lane can be
  "stopped" at once on a split (the console's race state then says Finished
  halfway through), and lanes flip back to a running clock ~15 s after each
  touch. The reliable signal is the race clock: the operator resets it to 0.0
  when a heat is over, and it counts up from zero at the next start.
  The new race book (race_book.py) lives on the server, so every screen agrees
  and a refresh, a TV reboot or the reload after an update keeps the results:
  racing runs from the clock starting until it's reset (or the event moves
  on); each lane shows its running total; at the reset each lane's final is
  its largest time (lap times and stray touches are smaller), places come
  from those, and the heat stays up as RESULTS - through the move to the next
  heat, which shows under UP NEXT - until the clock counts up for the next
  start (a single odd clock reading doesn't count). Gives up after 20 minutes
  with no race.

### Changed
- **Meet board keeps the results up until the next race starts.** When the
  computer moves to the next heat right after a finish, the board keeps the
  finished heat (header, names, times, places) on screen and shows the heat
  now on the blocks under UP NEXT. It switches at the gun (or after 20
  minutes with no race).
- **Relays on the meet board:** the four swimmers' last names now sit in the
  space between the relay name and the team column, two over two in a smaller
  font, instead of one long line under the relay name. (Leg names come from
  the .hy3; a meet loaded from .scb start lists only has relay names.)
- Meet board header now reads "LAST SEASON STATE QUALIFYING TIME".
- **State cut is back, at the top of the meet board only**, as "LAST SEASON
  QUALIFYING TIME 4A 24.55 3A 29.17" (one per class in the water). No STATE
  tags on the lanes. Switched on once on every install; the label box on Meet
  Files is gone since the wording is fixed.
- **State cuts dropped from the meet board for now.** The per-class tagging
  wasn't right (e.g. a 3A swimmer tagged well off the 4A pace). Switched off on
  every install once; the times and classifications stay saved on Meet Files
  for a later rework.

### Fixed
- **Wrong team colors on the board (Stansbury pink, Deseret Peak orange).**
  Saving Team Colors also saved the placeholder color of meet codes like SHS
  and DPHS, and those nameless rows then outranked the schools that list them
  as aliases (STAN, DPEAK). A saved row with no school name no longer shadows
  an alias, so SHS/DPHS use Stansbury's and Deseret Peak's colors and logos.
- Timpanogos (TIMP) added to the built-in schools: navy (lifted for the dark
  board), green, grey.

### Added
- **"logo…" / "change" button on every team row** (Team Colors), beside
  remove: pick an image and it becomes that team's logo, whatever the file is
  called - no need to know or type the code.
- **Rename logos as you upload them** (Team Colors -> School logos): picked
  files are listed with a preview and a "Save as team code" box (suggests the
  known codes), so a file can be named anything. Files already named by code
  fill in by themselves.

### Fixed
- **Meet board showed the last race's times against the next heat's names.**
  After an event/heat change the console keeps the old times up until the
  start. The board now hides lane times while the heat is on the blocks (seed
  times show instead) and keeps a lane's old time hidden until that lane has
  started in the new race, so empty lanes that never start stay blank.

### Changed
- **Meet board: no STATE tag or DROP on splits.** The console doesn't flag a
  held time as a split, so a time now counts as final only once the heat is
  finished, or when it has a place and is a realistic full-distance time.
- **Meet board: more room for names.** The team column is narrower (long codes
  shrink to fit), and the STATE / DROP columns only take space when a lane
  actually has one.

### Fixed
- **State cut missing for intra-squad meets.** In the Black and Blue meet the
  teams (BLACK, BLUE) have no classification, so the board had no cut to show.
  Teams with no classification now use a fallback class (4A by default; Meet
  Files -> State qualifying times, or "no cut" to turn that off).

### Added
- **"Meet board right now" line on Meet Files -> State qualifying times**:
  says which cut the board is showing for the event in the water, or exactly
  why it shows none (switched off, event not in the loaded start lists, not a
  high school event, teams with no classification, or no time for that class).
- **State cuts fill themselves in, per classification.** Built in: the 2026
  UHSAA 4A and 3A cuts. UHSAA has no fixed qualifying times (each class takes
  its 32 fastest per event, 20 relays), so a "cut" is the slowest seed that
  made the Feb 2026 state psych sheet. Teams map to their 2025-27 class
  (Tooele, Stansbury, Deseret Peak = 4A Region 11; Grantsville = 3A Region 12),
  changeable on Meet Files. The meet board shows the cut for each class in the
  water ("2026 STATE CUT 4A 1:02.24 3A 1:35.41") and tags each swimmer against
  their own school's cut. Times stay editable per class, with *Reset to the
  state meet times*; anything typed into the old single table moves to 4A.
  Turned on by default when nothing had been entered yet.
- **State qualifying times on the meet board.** Meet Files -> State qualifying
  times: type last season's state cuts for the 11 high school events (girls
  and boys), or fill them from a standard in a loaded .st2, give them a label
  ("2025 4A State") and tick *Show on the meet board*. The board then shows
  the cut beside IN THE WATER for that event, and a gold STATE tag beside
  every finish time at or under it (single-sex events; a mixed event shows
  both cuts without tags).
- **Warm-up scroll speed** on Settings -> Warm-up slide: a Slow-to-Fast slider
  for how fast the heats scroll up the TVs (default 30, the old speed), and how
  long each heat stays on the stream band (default 7 s). Both save at once and
  change the boards live, without restarting the scroll. `?wuspeed=` /
  `?wuhold=` on a page still override it for that screen.

### Fixed
- **The server now starts again after Settings -> Update.** The update swapped
  the exe but the new one exited at once: it inherited the old one-file exe's
  PyInstaller variables (pointing at a temp folder that was already deleted)
  and took itself for the inner half of the old app. The restart now runs with
  `PYINSTALLER_RESET_ENVIRONMENT=1` and those variables removed. (The update
  *to* this version still runs the old updater, so start the server by hand
  once after it.)

### Changed
- **Meet Files tab**: start lists (.hy3 / .scb), the CTS watch folder, time
  standards and records moved off Settings onto their own tab.
- **Warm-up slide lists the meet**: the TVs now show every event and the
  swimmers in each heat, scrolling slowly up like credits and looping (team
  chips and the start-time countdown stay at the top). The stream band steps
  through the heats one at a time. Relay legs show in full. `?wuspeed=` sets
  the TV scroll speed, `?wuhold=` the seconds per heat on the stream.
- **Go black** now waits 4 hours with no meet activity (was 2). An existing
  2-hour setting moves to 4 once; other choices are kept.
- Tab bar: "Software Update" is now "Update", and the board/overlay links hide
  on narrow screens so the bar stays on one line.

### Added
- **Warm-up slide**: the meet name, every team in the start lists (logos and
  colours, each school once), and the start time with a live countdown.
  Full screen on the meet board / scoreboard TVs; a band along the bottom of
  the stream overlay so the camera still shows warm-ups (`?warmup=full` for the
  whole picture, `?warmup=0` to keep it off that source). Toggle it with the
  *Warm-up slide* button in the tab bar or on Settings -> Warm-up slide, where
  the meet name, second line and start time are set. Name and pool fill in
  from the .hy3 when left blank. It comes down by itself when the first race
  starts.

### Changed
- **Settings cleaned up**: a short *Timing console* status (receiving / no
  data, race clock, event) with the serial port and board update rate, then
  cards for Screens, Stream (OBS), Meet settings, Team names, Meet Manager
  files and Ads. The three display checkboxes save as soon as you tick them.
- **New Debug tab** holds the troubleshooting tools that were on Settings:
  serial diagnostics, decoded values, raw bytes, *Find the right format*, raw
  capture, and *Test without the console*.
- Settings and Debug no longer load Bootstrap from the internet, so they look
  right on an offline pool PC. The Software Update tab shows a green dot when a
  newer release is out.

### Added
- **Warm-up music**: a *Start warm-up* button on the Music tab shuffles a
  separate list of songs, kept in a `warmup` folder beside `music`. Every song
  plays once before any repeats and the same song never plays twice in a row.
  Skip moves on; Stop, or tapping a song in the meet playlist, ends the warm-up.
- Warm-up songs upload and remove on the Music tab, and the stream mute treats
  them like meet songs (muted unless marked OK on stream).

### Changed
- **Race overlay keeps the last results up**: after a heat finishes, its
  results stay on the stream through the console clearing and the next heat's
  start list, and switch to the new heat when that race starts (the lane rail
  covers who's on the blocks). `?hold=list` switches at the next start list
  instead; `?hold=0` restores the old fade-out.

### Added
- **Lane rail overlay** (`/overlay/lanes`): a column of lane chips down the
  side of the picture - lane number in team colour, logo, name, and team (or
  the relay's swimmers) - in the same order as the water, lane 8 at the top.
  Shown only while a heat is on the blocks; gone the instant the race starts.
  Add it as its own OBS Browser source above the camera. Options: `side=`,
  `top=`/`bottom=` to line it up with the blocks, `order=down`, `width=`,
  `scale=`, `logos=0`, and `demo` to keep it up while you position it.

### Fixed
- Relay names ("Stansbury B") were cut to the letter in the strip overlay when
  the meet file has no relay swimmers. The server now marks relay events, and
  long relay names shrink to fit.

### Added
- **Relay legs on the stream overlay**: medley and freestyle relays now list
  all four swimmers' last names under the relay name, in every overlay layout.
  The seed time gives way to make room (the relay name already says the team,
  so the team code badge is dropped in the band layouts). Long relay names and
  legs shrink to fit instead of being cut off.

### Fixed
- Strip layout showed only the relay letter ("C") for relays.

### Fixed
- **Overlay band layouts**: lane numbers were hidden under the school logo when
  logos are uploaded. The logo now has its own spot (beside the lane number in
  tiers/race, under it in strip).
- Strip and the race view no longer cut off the place number for long team
  codes (TOOEL, EMERY): the team code gives way first, and is dropped where the
  team's logo is already showing.

### Added
- **Overlay layouts**: `/overlay/race?layout=strip|tiers|race` put the data in
  a full-width band along the bottom instead of a corner panel, so the camera
  can be pushed up and the ceiling cropped out. `?bandh=NNN` sets the band
  height; `?guide` draws the video area and prints the OBS source transform.
- Band layouts keep lanes in pool order with lane 8 on the top row, show names
  at roughly twice the panel's size, and keep clear of the bottom 74px where
  the player controls sit.
- `layout=panel` (the default) is unchanged.

## 0.2.28

### Added
- **Go black**: a *Go black* button in the admin tab bar blanks the meet
  board and scoreboard TVs right away (click *wake* to bring them back).
- **Auto go black**: the TVs also go black by themselves after 2 hours with
  no meet activity (a race starting or finishing, the clock running, lane
  times/places changing, the event or heat changing), and wake on their own
  the moment activity comes back. On/off and the delay (30 min - 8 hours) are
  on Settings -> Serial input -> Go black.
- The OBS overlay is never blacked out. Add `?noblack` to a TV's URL to keep
  that one screen on.

## 0.2.27

### Added
- **Song details**: Music tab -> *Edit songs...* -> tap a song to edit its
  title and artist (saved in `music/songs.json` and written into the file's
  own tags) and mark it **OK on stream**.
- **OK on stream**: the stream isn't muted while that song plays - for
  recordings you know are public domain or licensed (e.g. a U.S. military
  band recording of the national anthem). Shown as a green tag on the song
  and "STREAM LIVE - SONG OK ON STREAM" while it plays.
- **Song length** on every song (read from the file; learned from the player
  the first time a file without a readable length is played).

## 0.2.26

### Added
- **Mute the stream while music plays** (Music tab -> Stream audio (OBS)).
  Tick the OBS audio sources that would carry the music (the pool mic, desktop
  audio...). When a song starts meet-board mutes them in OBS; when it stops or
  pauses they're unmuted after a short delay (default 2 s). Only sources it
  muted itself are unmuted - anything you'd already muted stays muted. The
  list is saved, so a crash or restart mid-song can't leave the stream silent.
  A badge on Now playing shows STREAM AUDIO MUTED / UNMUTES IN 2 S / LIVE.

## 0.2.25

### Fixed
- **Race overlay blinking off every ~10 s** with the inverted console signal.
  A one-off corrupted record (event/heat or race state) made the overlay think
  there was nothing to show for one update. Now, on inverted signals, a record
  only counts once the console has sent it twice in a row (it repeats every
  line several times a second; the running clock is accepted while it moves
  sensibly), and the overlay only hides after "nothing to show" lasts 1.5 s,
  or 5 s after losing the connection.

## 0.2.24

### Changed
- Seed times are green: on the meet board while a heat is on the blocks (and
  the SEED heading), and in the stream overlay's start list.

## 0.2.23

### Added
- **Board update rate** drop-down on Settings -> Serial input: 1, 2, 4 or 10
  per second, or every console update (~14/s on the Gen7). Saved; takes
  effect immediately. Default stays 1 per second.

## 0.2.22

### Fixed
- **Inverted console signal decoded in software.** The pool's Gen7 console
  (firmware 1.44) reaches COM1 with inverted polarity, so the port frames
  every byte on the wrong bit (each byte shifted, inverted, record-start bit
  lost) and everything decoded as junk. New serial formats `9600-8E1-INV`,
  `9600-8N1-INV`, `9600-8O1-INV` undo it and rebuild the lost bit from the
  record structure (`cts_signal.py`). On the captured feed: 90% clean records
  (same as a clean recording), race time 0.0, event 1 heat 1, lanes clear.
  *Find the right format* now tries the inverted formats too.
- A capture whose name contains `-INV` replays inverted with `--in`.

## 0.2.21

### Added
- **Clean CTS records %** on the Serial input card, and a "garbled" verdict
  when the data arrives but doesn't decode (wrong serial format or inverted
  signal) - so bad decodes are flagged instead of shown as if they were real.
- **Serial format** picker (9600-8N1 default, 8E1, 8O1, 8N2, 7E1, 7O1, 19200,
  4800, 38400) and **Find the right format**: tries each for 5 s with the
  console on and keeps the one that decodes cleanly.
- **Raw capture**: record 30 s of the console feed to a `.bin` file (in a
  `captures` folder next to the exe) to download, send in, or replay with
  `--in`.

### Changed
- Board updates from the console are batched to once per second
  (`update_interval` in settings.json) instead of on every record.

## 0.2.20

### Added
- Serial input card: **Decoded values** table - what meet-board understood
  from the console for each lane (running / finished, place, time) next to
  the start-list swimmer, team and seed, plus team scores.
- Every raw record in *Latest records* is translated, e.g.
  `BE 70 6A 5A 40 30 20  race time 5.5`, `lane 4: place 2, time 1:05.23`.

## 0.2.19

### Changed
- Serial input card moved to the top of Settings, led by a big **race time**
  readout straight from the console clock, with the event, heat and race state
  and how fresh the clock is ("live from the console" / "last race-time record
  12 s ago").

## 0.2.18

### Added
- **Settings -> Serial input**: live check of the CTS console feed. Shows
  whether the port opened, bytes/sec, time since the last byte, totals,
  decoded CTS records by channel (clock, lanes, event/heat, scores), the last
  96 raw bytes (record-start bytes highlighted) and the latest records, plus
  the serial ports Windows can see. A plain-English verdict says what's wrong:
  port won't open, open but silent (console off / cable / pin 2-5 wiring),
  bytes but not CTS data (wrong device or baud), or data stopped.
  Also at `/api/serial`.

## 0.2.17

### Fixed
- School names (SOUTH SUMMIT, CEDAR VALLEY) no longer cut off: wider team
  column, and it shrinks to fit like swimmer names. Fixed an off-by-one that
  left an ellipsis on names that were only a pixel too long.

## 0.2.16

### Added
- **One school, several team codes.** Meet Manager codes change from meet to
  meet (Stansbury is `SHS` in one, `STAN` in another). Each code is linked to
  its school three ways: built-in aliases (STAN = SHS, DPEAK = DPHS), an
  *Also known as* field per school on Team Colors, and the school name in the
  `.hy3` (a new code whose name matches a known school links by itself).
  Linked codes share the school's colors and logo - one `SHS.png` covers STAN.

## 0.2.15

### Added
- **School logos** on the meet board (white tile + school name beside every
  swimmer, and in Up Next) and on the race overlay. Upload on Team Colors
  (`CODE.png` files or a .zip); stored in a `logos` folder next to the exe.
- **Refresh all screens** button in the admin top bar: every meet board,
  scoreboard and overlay page reloads. Pages also reload by themselves after
  meet-board restarts or updates. TVs never need a keyboard.
- Column headings over the lanes: TEAM, **DROP** (seconds under the seed),
  TIME / SEED, PL.

### Changed
- Meet board footer removed; the lanes use the space (bigger names and
  times). Team scores, when the console sends them, sit in the header; the
  meet name shows there between events.
- Up Next drops seed times so swimmer names fit; long names shrink to fit
  instead of being cut off.

## 0.2.14

### Fixed
- Times are zero-filled: `1:05.23`, not `1: 5.23` (CTS blanks that digit).
- A `.scb` reload (watch folder, including at every app start) replaced the
  `.hy3` and dropped seed times, ages and relay swimmers. They're now kept:
  each `.scb` lane is matched to the last `.hy3` upload by event, team and
  swimmer name (or relay letter), so re-seeded heats still match.

### Added
- Seed times in the in-water lanes while a heat is on the blocks.
- Team colors for all 12 Mel Roberts Invitational schools, from the UHSAA
  school directory and the Tooele County SD school sheet.

## 0.2.13

### Added
- **Relay swimmers' last names** under each relay on the meet board (in the
  water and up next), from `.hy3` start lists. `.scb` files don't carry them.
- **Beat-the-seed marker**: when a swimmer touches under their seed time the
  meet board and the stream overlay show the drop (e.g. `-1.29`) beside the
  time. Follows the existing *Show PR tags* setting.
- **Debug -> Seed times**: Mixed / Everyone beats their seed / Nobody beats
  their seed, to test the marker.
- Built-in colors for meet codes `SHS` (Stansbury, blue), `CARB` (Carbon, blue),
  `CDRV` (Cedar Valley, red), `MOR` (Morgan, maroon), `DPHS` (Deseret Peak).

### Changed
- Bigger **UP NEXT** heading and heat line, and a bigger **HEAT x OF y** in
  the board header.

### Fixed
- A meet board or overlay that connects mid-race or during results (TV
  reboot, OBS reloading the source) now shows the times right away.

## 0.2.12

### Fixed
- Seeded **Meet Entries `.hy3`** exports from Meet Manager failed to load: relay
  heat/lane lines have a blank date, which crashed the parser. Fixed for both
  individual and relay entries.
- Relays showed a blank name. They now show school + relay letter
  ("Stansbury A"), with the relay seed time.
- Open events (Meet Manager ages 0-109) no longer read "109 & Under":
  "Women 50 Yard Freestyle".
- Swimmers with no birth date on file no longer show an age code of "0".

## 0.2.11

### Added
- **Music** tab (`/music`): a button per song (anthem pinned first and
  highlighted), pause/resume, stop, volume, progress. Songs are your own audio
  files in the `music` folder next to meet-board.exe - upload them on the tab.
- Sound comes from the **speaker tab** (`/music?speaker=1`) on the streaming PC,
  so it plays through that PC's speakers/PA. Any phone, tablet or PC on the pool
  network can use `/music` as the remote. Click *Enable sound* once on the
  speaker tab (browser rule). The launcher has a *Music Speaker* link.
- Tab bar across the admin pages: Settings | Music | Team Colors | Software Update.

## 0.2.10

### Fixed
- OBS never connected with the default URL `ws://127.0.0.1:4455`: with no path
  the WebSocket request line was malformed ("Illegal target characters"). URLs
  are now normalized (`ws://host:port/`; bare `localhost` or `ip:port` work too).

### Added
- OBS troubleshooting on the Stream card: plain-language error with a hint,
  **Test connection** (URL, resolve, TCP port, WebSocket handshake, obs-websocket
  Hello and version, password, OBS version, stream destination/key, stream
  status - stops at the first failure and says what to fix), and a
  **Connection log** of recent connect/disconnect events.
- `GET /api/obs/diagnostics`, `POST /api/obs/test`.

## 0.2.9

### Added
- OBS stream control on the Settings page (Stream card): start/stop, OBS-connected
  and live pills, uptime, outbound Mbps, dropped-frame percentage.
- `obs_client.py` — obs-websocket v5 client (auth handshake, output events,
  2 s status polling) using `simple-websocket`, already a dependency.
- `GET /api/obs` (read-only status, never includes the password) and
  `POST /api/obs/stream` `{"action": "start" | "stop"}`.
- OBS WebSocket URL and password on the Settings page (default
  `ws://127.0.0.1:4455`); a blank password field keeps the saved one.

### Notes
- Stream control degrades safely: the boards, the overlay and uploads are
  unaffected when OBS is closed, crashed or the password is wrong.
- Reconnects every 5 s forever, including when meet-board starts before OBS
  (the boot-order bug found in the Node draft of this feature).
- Requests time out after 5 s. Stopping a live stream needs a second tap
  within 4 s.
- Ported from the project doc written for the retired Node/Docker board;
  there is no admin token here because authentication was removed in 0.2.4.

## 0.2.8
- Settings: debug simulator to drive the boards and overlay without a console.

## 0.2.7
- OBS race overlay at `/overlay/race`; `.bin` replay speed fix.

## 0.2.6
- Launcher reads the installed version reliably; meet-board icon.

## 0.2.5
- Meet board 75/25 split and four styles.

## 0.2.4
- Authentication removed from admin pages.

## 0.2.3
- 8 lanes by default.

## 0.2.2
- Per-install session secret; repo made public.

## 0.2.1
- First Windows exe release.
