; BBS-Cam installer (NSIS 3, Modern UI 2). Built by build.ps1:
;   makensis /DVERSION=1.0.0 /DSOURCE=..\build\dist\BBS-Cam /DBUILD=..\build installer\bbs-cam.nsi

Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
!ifdef UNELEVATED
  ; Test builds only: the wizard runs without a UAC prompt and registers per user.
  RequestExecutionLevel user
  !define REG_ROOT HKCU
!else
  RequestExecutionLevel admin      ; Program Files + firewall rule
  !define REG_ROOT HKLM
!endif

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "WordFunc.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"

!ifndef VERSION
  !error "Pass /DVERSION=x.y.z"
!endif

!define APP        "BBS-Cam"
!define PUBLISHER  "BaconBitsStudio"
!define HOMEPAGE   "https://github.com/NBacon659/bbs-cam"
!define EXE        "BBS-Cam.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\BBS-Cam"
!define FW_RULE    "BBS-Cam"
; The running app holds this mutex (see already_running in bbs_cam/app.py).
!define APP_MUTEX  "BBS-Cam-8443"

Name "${APP}"
!ifdef OUTFILE
  OutFile "${OUTFILE}"
!else
  OutFile "..\dist\BBS-Cam-Setup-${VERSION}.exe"
!endif
InstallDir "$PROGRAMFILES64\${APP}"
BrandingText "${PUBLISHER} - ${APP} ${VERSION}"

VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName"     "${APP}"
VIAddVersionKey "CompanyName"     "${PUBLISHER}"
VIAddVersionKey "FileDescription" "${APP} Setup"
VIAddVersionKey "FileVersion"     "${VERSION}"
VIAddVersionKey "ProductVersion"  "${VERSION}"
VIAddVersionKey "LegalCopyright"  "${PUBLISHER}. Licensed under the GNU GPL v2."

Var WelcomeText
Var Updating      ; 1 when started by the app's "Update now" (/UPDATE)

; ------------------------------------------------------------------ look
!define MUI_ICON   "..\bbs_cam\assets\logo.ico"
!define MUI_UNICON "..\bbs_cam\assets\logo.ico"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_BITMAP "header.bmp"
!define MUI_HEADERIMAGE_UNBITMAP "header.bmp"
!define MUI_WELCOMEFINISHPAGE_BITMAP "welcome.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "welcome.bmp"
!define MUI_ABORTWARNING

; ----------------------------------------------------------------- pages
!define MUI_WELCOMEPAGE_TITLE "Set up ${APP} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "$WelcomeText"
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipWhenUpdating
!insertmacro MUI_PAGE_WELCOME

!define MUI_LICENSEPAGE_CHECKBOX
!define MUI_LICENSEPAGE_CHECKBOX_TEXT "I have read and accept the license agreement and camera notice"
!define MUI_PAGE_HEADER_TEXT "License agreement and camera notice"
!define MUI_PAGE_HEADER_SUBTEXT "${APP} sends live video from your phone to this PC. Please read before installing."
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipWhenUpdating
!insertmacro MUI_PAGE_LICENSE "${BUILD}\license.txt"

!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipWhenUpdating
!insertmacro MUI_PAGE_COMPONENTS
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipWhenUpdating
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES

!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Start ${APP}"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!define MUI_FINISHPAGE_LINK "${APP} updates and help"
!define MUI_FINISHPAGE_LINK_LOCATION "${HOMEPAGE}"
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipWhenUpdating
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

; ------------------------------------------------------------- helpers

; Leaves 1 in $R0 if BBS-Cam is running, else 0.
!macro CheckRunning
  System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "${APP_MUTEX}") p .R1'
  ${If} $R1 P<> 0
    System::Call 'kernel32::CloseHandle(p R1)'
    StrCpy $R0 1
  ${Else}
    StrCpy $R0 0
  ${EndIf}
!macroend

!macro WaitForAppToClose
  ${Do}
    !insertmacro CheckRunning
    ${If} $R0 == 0
      ${ExitDo}
    ${EndIf}
    MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "${APP} is running.$\n$\nClose it, then choose Retry." /SD IDCANCEL IDRETRY +2
    Abort "${APP} is still running."
  ${Loop}
!macroend

; Update mode shows only the progress page: the license was accepted when
; BBS-Cam was first installed, and the choices made then are kept.
Function SkipWhenUpdating
  ${If} $Updating == 1
    Abort
  ${EndIf}
FunctionEnd

Function LaunchApp
  ; Setup runs as administrator; start the app through Explorer so it runs
  ; as the normal signed-in user instead.
  Exec '"$WINDIR\explorer.exe" "$INSTDIR\${EXE}"'
FunctionEnd

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "${APP} needs 64-bit Windows 10 or 11." /SD IDOK
    Abort
  ${EndIf}
  SetRegView 64

  StrCpy $WelcomeText "${APP} turns your iPhone into a webcam for this PC. No app is needed on the phone.$\r$\n$\r$\nSetup installs ${APP} for everyone who uses this PC. You will be asked to accept the license agreement and camera notice first.$\r$\n$\r$\nClose other programs that are using the camera before you continue."

  ; Tell people where they stand if a copy is already installed.
  ReadRegStr $0 ${REG_ROOT} "${UNINST_KEY}" "DisplayVersion"
  ReadRegStr $1 ${REG_ROOT} "${UNINST_KEY}" "InstallLocation"
  ${If} $0 != ""
    ${If} $1 != ""
      StrCpy $INSTDIR $1
    ${EndIf}
    ${VersionCompare} "${VERSION}" "$0" $2      ; 0 same, 1 this one is newer, 2 this one is older
    ${If} $2 == 1
      StrCpy $WelcomeText "${APP} $0 is installed on this PC.$\r$\n$\r$\nSetup will update it to version ${VERSION}. Your pairing code and settings are kept, so your phone stays paired.$\r$\n$\r$\nClose ${APP} before you continue."
    ${ElseIf} $2 == 0
      StrCpy $WelcomeText "${APP} ${VERSION} is already installed on this PC.$\r$\n$\r$\nYou are up to date. Continue only if you want to repair the installation.$\r$\n$\r$\nClose ${APP} before you continue."
    ${Else}
      MessageBox MB_YESNO|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "A newer ${APP} ($0) is already installed.$\n$\nThis installer is for the older version ${VERSION}. Replace the newer version with it?" /SD IDNO IDYES +2
      Abort
      StrCpy $WelcomeText "Setup will replace ${APP} $0 with the older version ${VERSION}.$\r$\n$\r$\nClose ${APP} before you continue."
    ${EndIf}

    ; /UPDATE (from the app's "Update now"): no wizard, just progress, then
    ; reopen the app. Only for an existing install that isn't being downgraded.
    ${GetParameters} $R0
    ClearErrors
    ${GetOptions} $R0 "/UPDATE" $R1
    ${IfNot} ${Errors}
    ${AndIf} $2 != 2
      StrCpy $Updating 1
      SetAutoClose true
    ${EndIf}
  ${EndIf}
FunctionEnd

Function .onInstSuccess
  ${If} $Updating == 1
    Call LaunchApp
  ${EndIf}
FunctionEnd

Function un.onInit
  SetRegView 64
FunctionEnd

; -------------------------------------------------------------- sections

Section "${APP} (required)" SecApp
  SectionIn RO
  ${If} $Updating == 1
    ; The app closes itself right after starting Setup: give it a moment.
    StrCpy $R2 0
    ${Do}
      !insertmacro CheckRunning
      ${If} $R0 == 0
      ${OrIf} $R2 >= 40
        ${ExitDo}
      ${EndIf}
      Sleep 500
      IntOp $R2 $R2 + 1
    ${Loop}
  ${EndIf}
  !insertmacro WaitForAppToClose

  ; Program files from an earlier version: remove before copying the new ones.
  RMDir /r "$INSTDIR\_internal"

  SetOutPath "$INSTDIR"
  File /r "${SOURCE}\*.*"
  File "/oname=COPYING.txt" "licenses\GPL-2.0.txt"
  File "${BUILD}\THIRD-PARTY-NOTICES.txt"
  File "/oname=LICENSE-AND-CAMERA-NOTICE.txt" "${BUILD}\license.txt"
  WriteUninstaller "$INSTDIR\Uninstall.exe"

  SetShellVarContext all
  CreateShortcut "$SMPROGRAMS\${APP}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0

  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "DisplayName"          "${APP}"
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "DisplayVersion"       "${VERSION}"
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "Publisher"            "${PUBLISHER}"
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "DisplayIcon"          "$INSTDIR\${EXE}"
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "InstallLocation"      "$INSTDIR"
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "UninstallString"      '"$INSTDIR\Uninstall.exe"'
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegStr   ${REG_ROOT} "${UNINST_KEY}" "URLInfoAbout"         "${HOMEPAGE}"
  WriteRegDWORD ${REG_ROOT} "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD ${REG_ROOT} "${UNINST_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD ${REG_ROOT} "${UNINST_KEY}" "EstimatedSize" "$0"
SectionEnd

Section "Allow my phone through Windows Firewall" SecFirewall
  ; Private networks only, and only devices on the same local network.
  ${If} $Updating == 1
    ; Keep the choice made at install time: refresh the rule only if it is there.
    nsExec::Exec '"$SYSDIR\netsh.exe" advfirewall firewall show rule name="${FW_RULE}"'
    Pop $0
    ${If} $0 != 0
      Return
    ${EndIf}
  ${EndIf}
  nsExec::Exec '"$SYSDIR\netsh.exe" advfirewall firewall delete rule name="${FW_RULE}"'
  Pop $0
  nsExec::Exec '"$SYSDIR\netsh.exe" advfirewall firewall add rule name="${FW_RULE}" dir=in action=allow program="$INSTDIR\${EXE}" profile=private remoteip=localsubnet enable=yes description="Lets a phone on your home network send video to BBS-Cam."'
  Pop $0
  ${If} $0 != 0
    DetailPrint "Could not add the firewall rule (netsh returned $0). Windows may ask when ${APP} starts."
  ${EndIf}
SectionEnd

Section "Desktop shortcut" SecDesktop
  SetShellVarContext all
  ${If} $Updating != 1
  ${OrIf} ${FileExists} "$DESKTOP\${APP}.lnk"      ; an update doesn't bring back a removed shortcut
    CreateShortcut "$DESKTOP\${APP}.lnk" "$INSTDIR\${EXE}" "" "$INSTDIR\${EXE}" 0
  ${EndIf}
SectionEnd

!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecApp} "The ${APP} program."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecFirewall} "Lets devices on your own network reach ${APP} while this PC is on a Private network. Nothing is opened on Public networks or to the internet. Without it, Windows asks the first time ${APP} runs."
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} "Adds a ${APP} icon to the desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  !insertmacro WaitForAppToClose

  nsExec::Exec '"$SYSDIR\netsh.exe" advfirewall firewall delete rule name="${FW_RULE}"'
  Pop $0

  SetShellVarContext all
  Delete "$SMPROGRAMS\${APP}.lnk"
  Delete "$DESKTOP\${APP}.lnk"

  ; Only what Setup put there: never a recursive delete of the folder itself.
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\${EXE}"
  Delete "$INSTDIR\COPYING.txt"
  Delete "$INSTDIR\THIRD-PARTY-NOTICES.txt"
  Delete "$INSTDIR\LICENSE-AND-CAMERA-NOTICE.txt"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  DeleteRegKey ${REG_ROOT} "${UNINST_KEY}"

  SetShellVarContext current
  ${If} ${FileExists} "$LOCALAPPDATA\${APP}\token"
    MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also remove your pairing code, security certificate and settings?$\n$\nChoose No if you plan to install ${APP} again and want your phone to stay paired." /SD IDNO IDNO +2
    RMDir /r "$LOCALAPPDATA\${APP}"
  ${EndIf}
SectionEnd
