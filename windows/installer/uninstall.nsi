; "Uninstall MeetDeck.exe": removes the MeetDeck program for this Windows user. Keeps Documents\MeetDeck (meets,
; settings). It sits in the folder it deletes, so it first runs a copy of itself from the temp folder.
; Ships in the program folder and in app\tools (so copies that moved in by themselves have it too).
Unicode true
SetCompressor /SOLID lzma
RequestExecutionLevel user
SilentInstall normal
Name "Uninstall MeetDeck"
OutFile "${OUT}"
Icon "${SRC}\app\static\meetdeck.ico"
ShowInstDetails show
!include "FileFunc.nsh"

Var Dir

Function .onInit
  SetShellVarContext current
  ReadRegStr $Dir HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck" "InstallLocation"
  StrCmp $Dir "" 0 +2
    StrCpy $Dir "$LOCALAPPDATA\Programs\MeetDeck"
  ${GetParameters} $0
  ${GetOptions} $0 "/fromtemp" $1
  IfErrors 0 go
    ; run from a temp copy so this folder can be deleted
    CopyFiles /SILENT "$EXEPATH" "$TEMP\MeetDeck-uninstall.exe"
    IfSilent 0 +3
      Exec '"$TEMP\MeetDeck-uninstall.exe" /fromtemp /S'
      Quit
    Exec '"$TEMP\MeetDeck-uninstall.exe" /fromtemp'
    Quit
  go:
  ; only ever a MeetDeck program folder - never one that holds meets (an old unzipped copy in Documents\MeetDeck)
  IfFileExists "$Dir\start.py" 0 notmd
  IfFileExists "$Dir\settings.json" notmd 0
  IfFileExists "$Dir\meets\*.*" notmd 0
  Goto ask
  notmd:
    MessageBox MB_ICONEXCLAMATION "MeetDeck isn't installed in $Dir - nothing removed."
    Quit
  ask:
  IfSilent 0 +2
    Return
  MessageBox MB_YESNO|MB_ICONQUESTION "Remove MeetDeck from this computer?$\r$\n$\r$\n$Dir$\r$\n$\r$\nYour meets and settings in Documents\MeetDeck are kept. (If meet-board was turned on, its own settings and video clips in that folder go too.)" IDYES +2
    Quit
FunctionEnd

Section
  DetailPrint "Closing MeetDeck..."
  nsExec::Exec `powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath -like '$Dir\*' } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"`
  Pop $0
  Sleep 1000
  RMDir /r "$Dir"
  Delete "$DESKTOP\MeetDeck.lnk"
  Delete "$SMPROGRAMS\MeetDeck.lnk"
  Delete "$DESKTOP\MeetDeck Launcher.lnk"
  Delete "$SMPROGRAMS\MeetDeck Launcher.lnk"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\MeetDeck"
  IfFileExists "$Dir\*.*" 0 +2
    DetailPrint "Some files in $Dir were in use - delete the folder after restarting Windows."
  DetailPrint "MeetDeck is removed. Your meets are still in Documents\MeetDeck."
SectionEnd
