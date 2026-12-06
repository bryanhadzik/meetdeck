MeetDeck for Windows
====================

Install (no administrator rights needed)
----------------------------------------
1. Run MeetDeck-Setup.exe (from the GitHub release). It installs MeetDeck for you only, in
   %LOCALAPPDATA%\Programs\MeetDeck, and puts MeetDeck on the desktop and in the Start menu.
   If Windows says "Windows protected your PC", click More info > Run anyway (MeetDeck isn't signed
   by a paid certificate yet). If your school's IT blocks programs it hasn't approved, ask them to
   allow that folder.
   (MeetDeck-Windows.zip is the same program to unzip by hand; the first start after an update
   moves it into that folder by itself.)
2. Windows Firewall may ask about Python. Allow it on private networks if you can. Without an
   administrator you can't - that's fine: MeetDeck still works on this PC, only phones and other
   laptops can't open it. The tray icon says "Only this PC can open MeetDeck" when that's the case.
3. Timing console: the USB-to-serial cable needs its driver. Most get it from Windows Update by
   themselves; if Windows says the device has no driver, the cable maker's installer needs an
   administrator.

Start:   MeetDeck on the desktop or Start menu (MeetDeck.exe) - the one program to start.
         MeetDeck opens in your web browser. A blue "MD" icon sits in the tray (bottom-right, by the
         clock): Open MeetDeck / Open data folder / Quit MeetDeck.

Updates: Setup > Updates in MeetDeck installs new versions from GitHub with one click.

Experimental: Setup > Experimental turns on parts still being tried out at one pool - Meet-board
         (spectator TVs, scoreboard overlay, screens, video check), and with it Streaming and Music.
         meet-board is part of MeetDeck (and updates with it): MeetDeck starts it and stops it on Quit.
         Its files (settings, music, video clips) are in Documents\MeetDeck\meet-board.
         Off (the default), they're hidden everywhere.

Remove:  Settings > Apps > MeetDeck > Uninstall (or "Uninstall MeetDeck.exe" in the program folder).
         Your meets and settings in Documents\MeetDeck are kept.

Network: MeetDeck also listens on this PC's network address, so a phone or another laptop on the
         same Wi-Fi can open it: the tray menu shows the address (http://<this PC's IP>:8001).
         The first start may ask to let Python through Windows Firewall - allow it on private
         networks. To keep MeetDeck to this PC only, put MEETDECK_HOST=127.0.0.1 in
         Documents\MeetDeck\meetdeck.env.

Data:    Documents\MeetDeck  (meets, host schools' master meets, rules library, settings).
         Back up that folder; the app folder can be replaced with a newer version any time.

Needs:   Windows 10 or 11. Nothing to install - Python is inside this folder, and Meet Manager
         files are opened with Windows' own Microsoft Access driver (the one Meet Manager uses).

Timing:  plug the CTS console into this laptop; the Timing console panel on the Run the meet page
         finds it (the bridge runs inside MeetDeck).

Trouble: "MeetDeck (show log).bat" runs it with a window showing what happens; the log is also in
         Documents\MeetDeck\meetdeck.log.
