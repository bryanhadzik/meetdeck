; MeetDeck-Setup.exe: installs MeetDeck for the signed-in Windows user - no administrator needed.
;   Program: %LOCALAPPDATA%\Programs\MeetDeck   (MeetDeck updates itself there from GitHub releases)
;   Data:    Documents\MeetDeck                 (meets, settings - never touched by Setup or Uninstall)
; Built by windows/build.sh with makensis:  makensis -DSRC=<build\MeetDeck> -DVER=<version> -DOUT=<exe> meetdeck.nsi
Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
!include "MUI2.nsh"

Name "MeetDeck"
OutFile "${OUT}"
InstallDir "$LOCALAPPDATA\Programs\MeetDeck"
BrandingText "MeetDeck ${VER}"
VIProductVersion "0.0.0.0"
VIAddVersionKey "ProductName" "MeetDeck"
VIAddVersionKey "FileDescription" "MeetDeck Setup"
VIAddVersionKey "ProductVersion" "${VER}"
VIAddVersionKey "FileVersion" "${VER}"
VIAddVersionKey "LegalCopyright" "MeetDeck"

!define MUI_ICON "${SRC}\app\static\meetdeck.ico"
!define MUI_UNICON "${SRC}\app\static\meetdeck.ico"
!define MUI_WELCOMEPAGE_TITLE "MeetDeck ${VER}"
!define MUI_WELCOMEPAGE_TEXT "MeetDeck runs high school swim meets: entries, seeding, the meet database, results.$\r$\n$\r$\nIt installs for you only, in your own AppData folder - no administrator needed. Your meets and settings live in Documents\MeetDeck; installing, updating and uninstalling never touch them.$\r$\n$\r$\nIf MeetDeck is running, Setup closes it first."
!define MUI_FINISHPAGE_RUN "$INSTDIR\MeetDeck.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Start MeetDeck"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_LANGUAGE "English"

Section "MeetDeck"
  SetShellVarContext current
  DetailPrint "Closing MeetDeck if it's running..."
  ; MeetDeck's own Python, and meet-board when MeetDeck runs it from here
  nsExec::Exec `powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath -like '$INSTDIR\*' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"`
  Pop $0
  Sleep 1000
  ; a fresh program folder (meet-board, which keeps its own settings and clips, stays)
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\app.old"
  RMDir /r "$INSTDIR\app.new"
  RMDir /r "$INSTDIR\python"
  SetOutPath "$INSTDIR"
  File /r /x "__pycache__" /x "MeetDeck Launcher.exe" /x "MeetDeck Launcher.cmd" "${SRC}\*.*"
  ; shortcuts: MeetDeck.exe is the one program to start
  Delete "$DESKTOP\MeetDeck Launcher.lnk"
  Delete "$SMPROGRAMS\MeetDeck Launcher.lnk"
  CreateShortCut "$DESKTOP\MeetDeck.lnk" "$INSTDIR\MeetDeck.exe" "" "$INSTDIR\MeetDeck.exe" 0
  CreateShortCut "$SMPROGRAMS\MeetDeck.lnk" "$INSTDIR\MeetDeck.exe" "" "$INSTDIR\MeetDeck.exe" 0
  ; Apps & features (per user)
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "DisplayName" "MeetDeck"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "DisplayVersion" "${VER}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "Publisher" "MeetDeck"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "DisplayIcon" "$INSTDIR\MeetDeck.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "UninstallString" '"$INSTDIR\Uninstall MeetDeck.exe"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "NoRepair" 1
  ; No Windows Firewall step: MeetDeck listens on this PC only until Setup > Other devices is turned on, which
  ; asks for an administrator itself.
SectionEnd

; StrContains: Push haystack, Push needle, Call, Pop result (the needle when found, "" when not). Case-insensitive.
Function StrContains
  Exch $R1   ; needle
  Exch
  Exch $R2   ; haystack
  Push $R3
  Push $R4
  Push $R5
  StrLen $R3 $R1
  StrCpy $R4 0
  loop:
    StrCpy $R5 $R2 $R3 $R4
    StrCmp $R5 $R1 found
    StrCmp $R5 "" notfound
    IntOp $R4 $R4 + 1
    Goto loop
  found:
    StrCpy $R1 $R1
    Goto done
  notfound:
    StrCpy $R1 ""
  done:
  Pop $R5
  Pop $R4
  Pop $R3
  Pop $R2
  Exch $R1
FunctionEnd
