; Compiled in an isolated staging directory by tools/build_setup.py.
Unicode true
Target amd64-unicode
RequestExecutionLevel user
CRCCheck force
; Each member has its own stream. Startup never inflates the worker, other
; seasons, nested uninstaller or game payload. Keep the mandatory outer CRC.
SetCompressor lzma
SetCompressorDictSize 4
ManifestDPIAware true
!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"
!include "version.nsh"

!define NAME "BlockHarbor"
!define OLDNAME "BlockHarbor 4"
!define APP "BlockHarbor.exe"
!define ARP "Software\Microsoft\Windows\CurrentVersion\Uninstall\DedTimon.BlockHarbor.V4"
!define WV "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
Name "${NAME}"
OutFile "BlockHarbor-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\${NAME}"
BrandingText " "
SetFont "Segoe UI" 10
VIProductVersion "${FILEVER}"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "FileDescription" "${NAME} Setup"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "DedTimon"
!define MUI_ICON "icon.ico"
!define MUI_UNICON "icon.ico"

; Development uses the same native 3.0.1 theme. File operations and trust
; checks remain in the Rust worker, outside of the presentation DLL.
!define THEME_DLL "BlockHarborTheme.dll"
!define PRODUCT_DIRECTORY "${NAME}"
!define MUI_LANGDLL_ALLLANGUAGES

Var Existing
Var LegacyDir
Var SetupGuard
Var DesktopShortcut
Var Row1
Var Row2
Var Row3
Var DesktopCheckbox
Var StartPin
Var StartPinCheckbox
Var TaskbarPin
Var PinPath
Var TaskbarPinCheckbox
Var Elevated
Var RemoveData
Var RemoveAppRadio
Var RemoveDataRadio
Var UninstallFinishText
Var ThemeModule
Var ThemeInitProc
Var ThemeCompactProc
Var ThemeLinkProc
Var ThemeIdentifyProc
Var ThemeIconProc
Var LinkIcon
Var ThemeFoldersProc
Var ThemeMessageProc
Var ThemeLanguageProc
Var ThemeCloseProc
; Compile-time fallback for MUI. The theme selects the native palette, icons
; and corresponding window chrome on every wizard launch.
!include "wizard_palette.nsh"
!define MUI_BGCOLOR "${BH_BACKGROUND}"
!define MUI_TEXTCOLOR "${BH_TEXT}"
!define MUI_DIRECTORYPAGE_BGCOLOR "${BH_PANEL}"
!define MUI_INSTFILESPAGE_COLORS "${BH_TEXT} ${BH_BACKGROUND}"
!define MUI_INSTFILESPAGE_PROGRESSBAR colored
!define MUI_CUSTOMFUNCTION_GUIINIT ThemeInit
!define MUI_CUSTOMFUNCTION_UNGUIINIT un.ThemeInit
!define MUI_CUSTOMFUNCTION_ABORT ConfirmSetupAbort
!define MUI_CUSTOMFUNCTION_UNABORT un.ConfirmRemoveAbort
!define MUI_DIRECTORYPAGE_TEXT_TOP "$(DirectoryBody)"

Page custom WelcomeStep
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyDirectoryTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE ValidateFolder
!insertmacro MUI_PAGE_DIRECTORY
Page custom ShortcutPage ShortcutLeave
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_INSTFILES
Page custom FinishStep FinishLeave
UninstPage custom un.RemoveDataPage un.RemoveDataLeave
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.FreeThemeButtons
!insertmacro MUI_UNPAGE_INSTFILES
UninstPage custom un.FinishStep
!include "languages.nsh"
!insertmacro MUI_RESERVEFILE_LANGDLL

; Paint the actual native controls, including check/radio states, focus, hover
; and modal warnings. Keep exactly one explicit DLL reference. Direct function
; pointers prevent System.dll from keeping additional LoadLibrary references.
!macro BrandTheme PREFIX
Function ${PREFIX}LoadTheme
    StrCpy $LinkIcon "BlockHarbor-4.ico"
    Push $0
    InitPluginsDir
    File "/oname=$PLUGINSDIR\BlockHarborTheme.dll" "${THEME_DLL}"
    ; Keep a reference for the lifetime of subclass callbacks. Restrict any DLL
    ; dependencies to this private directory and system32.
    System::Call 'kernel32::LoadLibraryExW(w "$PLUGINSDIR\BlockHarborTheme.dll", p 0, i 0x900) p .r0'
    StrCpy $ThemeModule $0
    ${If} $ThemeModule != 0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeInit") p .r0'
        StrCpy $ThemeInitProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeIcon") p .r0'
        StrCpy $ThemeIconProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeCompact") p .r0'
        StrCpy $ThemeCompactProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeOwnLink") p .r0'
        StrCpy $ThemeLinkProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeIdentifyLink") p .r0'
        StrCpy $ThemeIdentifyProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemePrepareMessage") p .r0'
        StrCpy $ThemeMessageProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemePrepareLanguage") p .r0'
        StrCpy $ThemeLanguageProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeShutdown") p .r0'
        StrCpy $ThemeCloseProc $0
        ${If} $ThemeInitProc == 0
        ${OrIf} $ThemeIconProc == 0
        ${OrIf} $ThemeCompactProc == 0
        ${OrIf} $ThemeLinkProc == 0
        ${OrIf} $ThemeIdentifyProc == 0
        ${OrIf} $ThemeMessageProc == 0
        ${OrIf} $ThemeLanguageProc == 0
        ${OrIf} $ThemeCloseProc == 0
            System::Call 'kernel32::FreeLibrary(p $ThemeModule)'
            StrCpy $ThemeModule 0
        ${Else}
            ; Read a numeric colour choice locally. Do not start a child
            ; process before either wizard has shown its first page.
            System::Call '::$ThemeInitProc(p 0, i -1) i .r0'
            ${If} $0 == 1
                File "/oname=$PLUGINSDIR\blockharbor.ico" "spring.ico"
                File "/oname=$PLUGINSDIR\harbor.bmp" "spring.bmp"
                StrCpy $LinkIcon "BlockHarbor-4.spring.ico"
            ${ElseIf} $0 == 2
                File "/oname=$PLUGINSDIR\blockharbor.ico" "summer.ico"
                File "/oname=$PLUGINSDIR\harbor.bmp" "summer.bmp"
                StrCpy $LinkIcon "BlockHarbor-4.summer.ico"
            ${ElseIf} $0 == 3
                File "/oname=$PLUGINSDIR\blockharbor.ico" "autumn.ico"
                File "/oname=$PLUGINSDIR\harbor.bmp" "autumn.bmp"
                StrCpy $LinkIcon "BlockHarbor-4.autumn.ico"
            ${Else}
                File "/oname=$PLUGINSDIR\blockharbor.ico" "winter.ico"
                File "/oname=$PLUGINSDIR\harbor.bmp" "winter.bmp"
                StrCpy $LinkIcon "BlockHarbor-4.winter.ico"
            ${EndIf}
            System::Call '::$ThemeIconProc(w "$PLUGINSDIR\blockharbor.ico", w "$PLUGINSDIR\harbor.bmp")'
        ${EndIf}
    ${EndIf}
    Pop $0
FunctionEnd

Function ${PREFIX}ThemeInit
    Call ${PREFIX}ApplyTheme
FunctionEnd

Function ${PREFIX}ApplyTheme
    Push $0
    ${If} $ThemeModule != 0
        System::Call '::$ThemeInitProc(p $HWNDPARENT, i 0)'
    ${EndIf}
    Pop $0
FunctionEnd

Function ${PREFIX}FreeThemeButtons
    ; Kept as the page leave callback: native child destruction now owns cleanup.
    Return
FunctionEnd

Function ${PREFIX}CloseTheme
    ${If} $ThemeModule != 0
        ; Detach every live HWND and thread hook before dropping the final DLL
        ; reference, so NSIS can remove its private temporary directory safely.
        System::Call '::$ThemeCloseProc(p $HWNDPARENT)'
        System::Call 'kernel32::FreeLibrary(p $ThemeModule)'
        StrCpy $ThemeModule 0
    ${EndIf}
FunctionEnd
!macroend
!insertmacro BrandTheme ""
!insertmacro BrandTheme "un."

; Sections run on NSIS's worker thread. Attach its own native dialog theme
; before showing a warning while preserving MessageBox's /SD and jump logic.
!macro BHMessageBox FLAGS TEXT OPTIONS
    ${If} $ThemeModule != 0
        ; /SD can skip creation completely: never arm a later unrelated dialog.
        ${IfNot} ${Silent}
            System::Call '::$ThemeMessageProc(p $HWNDPARENT, i 1)'
        ${EndIf}
    ${EndIf}
    MessageBox ${FLAGS} "${TEXT}" ${OPTIONS}
    ${If} $ThemeModule != 0
        ; A visible dialog consumes the mark before any result jump; clear it
        ; here as well if MessageBox failed to create a window.
        System::Call '::$ThemeMessageProc(p 0, i 0)'
    ${EndIf}
!macroend

Function ConfirmSetupAbort
    ; MUI owns .onUserAbort. Abort from its custom callback cancels closing
    ; and returns to the current page; only an explicit Yes allows exit.
    !insertmacro BHMessageBox MB_YESNO|MB_ICONEXCLAMATION "$(CancelSetup)" "/SD IDNO IDYES confirmed"
    Abort
    confirmed:
FunctionEnd


Function un.ConfirmRemoveAbort
    !insertmacro BHMessageBox MB_YESNO|MB_ICONEXCLAMATION "$(CancelRemove)" "/SD IDNO IDYES cancel_ok"
    Abort
    cancel_ok:
FunctionEnd

; A second wizard cannot overwrite the first one's rollback state.
!macro BeginWizard PREFIX
Function ${PREFIX}BeginWizard
!if "${PREFIX}" != ""
    ; Never infer removal consent from the installer's automatic mode.
    IfSilent 0 +2
        Abort
!endif
    SetShellVarContext current
    SetRegView 64
    Call ${PREFIX}LoadTheme
    System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\DedTimon.BlockHarbor.V4.Setup") p .r0 ?e'
    Pop $1
    StrCpy $SetupGuard $0
    ${If} $SetupGuard == 0
    ${OrIf} $1 == 183
        !insertmacro BHMessageBox MB_OK|MB_ICONEXCLAMATION "$(SetupBusy)" "/SD IDOK"
        Call ${PREFIX}CloseTheme
        Abort
    ${EndIf}
    ReadRegStr $Existing HKCU "${ARP}" "InstallLocation"
FunctionEnd
!if "${PREFIX}" == ""
Function .onGUIEnd
!else
Function un.onGUIEnd
!endif
    Call ${PREFIX}CloseTheme
    System::Call 'kernel32::CloseHandle(p $SetupGuard)'
FunctionEnd
!macroend
!insertmacro BeginWizard ""
!insertmacro BeginWizard "un."

Function .onInit
    StrCpy $LegacyDir ""
    ${If} ${Silent}
        ; This is the exact handoff used by launcher/update_helper.py v3.0.1.
        ; /D=... contains the original Program Files path, NOT the v4 target.
        ; Return failure unless the last atomic handoff has also succeeded.
        SetErrorLevel 1
        ${GetParameters} $0
        ClearErrors
        ${GetOptions} $0 "/AUTOUPDATE" $1
        ${If} ${Errors}
        ${OrIf} $1 != ""
        ${OrIfNot} ${FileExists} "$INSTDIR\${APP}"
            Abort
        ${EndIf}
        StrCpy $LegacyDir "$INSTDIR"
        StrCpy $INSTDIR "$LOCALAPPDATA\Programs\${NAME}"
    ${EndIf}
    Call BeginWizard
    ${If} $Existing == ""
    ${AndIf} $INSTDIR == "$LOCALAPPDATA\Programs\${NAME}"
    ${AndIf} ${FileExists} "$INSTDIR\*.*"
        ; A 3.x installation can already own this folder. Leave it intact,
        ; including the executable that its update helper will relaunch.
        StrCpy $INSTDIR "$LOCALAPPDATA\Programs\DedTimon\${NAME}"
    ${EndIf}
    ${If} $Existing != ""
        StrCpy $INSTDIR "$Existing"
        ReadRegStr $0 HKCU "${ARP}" "Language"
        ${If} $0 != ""
            StrCpy $LANGUAGE "$0"
        ${EndIf}
    ${EndIf}
    ${If} ${Silent}
        ; No GUI, shortcut changes, or extra process launch. The 3.x helper
        ; restarts exactly once after releasing its session gate.
        Return
    ${EndIf}
    ; LangDLL still owns IDs, selection, Enter/Escape and cancellation. Arm
    ; only this visible dialog: the private theme retains a real Unicode
    ; ComboBox with accessible strings and paints its expanded list as well.
    ${If} $ThemeModule != 0
        System::Call '::$ThemeLanguageProc(i 1)'
    ${EndIf}
    LangDLL::LangDialog "${NAME}" "$(LanguagePrompt)" AF ${MUI_LANGDLL_LANGUAGES} "" 10 "Segoe UI"
    Pop $LANGUAGE
    ${If} $ThemeModule != 0
        System::Call '::$ThemeLanguageProc(i 0)'
    ${EndIf}
    ${If} $LANGUAGE == "cancel"
        SetErrorLevel 1
        Call CloseTheme
        Abort
    ${EndIf}
    StrCpy $DesktopShortcut 1
    StrCpy $StartPin 0
    StrCpy $TaskbarPin 0
    StrCpy $PinPath ""
    ${If} $Existing != ""
        ClearErrors
        ReadRegDWORD $0 HKCU "${ARP}" "BHDesktop"
        ${IfNot} ${Errors}
            StrCpy $DesktopShortcut $0
        ${EndIf}
    ${EndIf}
    ; A manually elevated shell must not start the game with elevated rights.
    StrCpy $Elevated 1
    System::Call 'kernel32::GetCurrentProcess() p .r0'
    System::Call 'advapi32::OpenProcessToken(p r0, i 0x0008, *p .r1) i .r2'
    ${If} $2 != 0
        System::Call 'advapi32::GetTokenInformation(p r1, i 20, *i .r2, i 4, *i .r3) i .r0'
        ${If} $0 != 0
            StrCpy $Elevated $2
        ${EndIf}
        System::Call 'kernel32::CloseHandle(p r1)'
    ${EndIf}
FunctionEnd

Function un.onInit
    Call un.BeginWizard
    ReadRegStr $0 HKCU "${ARP}" "Language"
    ${If} $0 != ""
        StrCpy $LANGUAGE "$0"
    ${EndIf}
    ${If} $Existing != $INSTDIR
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Path)" "/SD IDOK"
        Call un.CloseTheme
        Abort
    ${EndIf}
    StrCpy $RemoveData 0
FunctionEnd

Function WelcomeStep
    !insertmacro MUI_HEADER_TEXT "$(WelcomeTitle)" ""
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    ${NSD_CreateLabel} 4u 3u 96% 120u "$(WelcomeBody)"
    Pop $Row1
    Call ApplyTheme
    ${If} $ThemeModule != 0
        System::Call '::$ThemeCompactProc(i 1, p $Row1, p 0, p 0, p 0, p 0)'
    ${EndIf}
    nsDialogs::Show
FunctionEnd

; A successful operation has already completed. Do not return to a live
; destructive page with Back, even when the user has pinned no shortcuts.
!macro FinishControls
    GetDlgItem $0 $HWNDPARENT 3
    EnableWindow $0 0
    GetDlgItem $0 $HWNDPARENT 2
    EnableWindow $0 0
    GetDlgItem $0 $HWNDPARENT 1
    SendMessage $0 ${WM_SETTEXT} 0 "STR:$(FinishLabel)"
!macroend

Function FinishStep
    !insertmacro MUI_HEADER_TEXT "$(InstalledTitle)" ""
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    !insertmacro FinishControls
    StrCpy $1 "$(InstalledBody)"
    ${If} $StartPin == 1
    ${OrIf} $TaskbarPin == 1
        StrCpy $1 "$(PinBody)"
        ${If} $StartPin == 1
            StrCpy $1 "$1$\r$\n• $(StartPin)"
        ${EndIf}
        ${If} $TaskbarPin == 1
            StrCpy $1 "$1$\r$\n• $(TaskbarPin)"
        ${EndIf}
    ${EndIf}
    ${NSD_CreateLabel} 4u 3u 96% 94u "$1"
    Pop $Row1
    ${NSD_CreateCheckbox} 4u 104u 96% 25u "$(Launch)"
    Pop $Row2
    ${NSD_Check} $Row2
    Call ApplyTheme
    ${If} $ThemeModule != 0
        System::Call '::$ThemeCompactProc(i 1, p $Row1, p $Row2, p 0, p 0, p 0)'
    ${EndIf}
    nsDialogs::Show
FunctionEnd

Function FinishLeave
    ${NSD_GetState} $Row2 $0
    ${If} $0 == 1
        Call LaunchBlockHarbor
    ${EndIf}
    ; Only Windows can pin the item after a user action. Don't call the
    ; restricted taskbar API from an installer or emulate shell clicks.
    ; https://learn.microsoft.com/en-us/windows/apps/develop/windows-integration/pin-to-taskbar
    ${If} $StartPin == 1
    ${OrIf} $TaskbarPin == 1
        ${If} $PinPath == ""
            StrCpy $PinPath "$INSTDIR\${APP}"
        ${EndIf}
        ClearErrors
        ExecShell "open" "$WINDIR\explorer.exe" '/select,"$PinPath"' SW_SHOWNORMAL
        ${If} ${Errors}
            !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(ShortcutError)" "/SD IDOK"
        ${EndIf}
    ${EndIf}
FunctionEnd

Function un.FinishStep
    !insertmacro MUI_HEADER_TEXT "$(RemovedTitle)" ""
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    !insertmacro FinishControls
    ${NSD_CreateLabel} 4u 3u 96% 124u "$UninstallFinishText"
    Pop $Row1
    Call un.ApplyTheme
    ${If} $ThemeModule != 0
        System::Call '::$ThemeCompactProc(i 1, p $Row1, p 0, p 0, p 0, p 0)'
    ${EndIf}
    nsDialogs::Show
FunctionEnd

Function ApplyDirectoryTheme
    Call ApplyTheme
    ${If} $ThemeModule != 0
        Push $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeFolders") p .r0'
        StrCpy $ThemeFoldersProc $0
        ${If} $ThemeFoldersProc != 0
            ; Locale strings are values only. Never interpolate them into the
            ; System plug-in signature, including names with quotation marks.
            StrCpy $0 "${PRODUCT_DIRECTORY}"
            Push $1
            StrCpy $1 "$(FolderTitle)"
            Push $2
            StrCpy $2 "$(FolderSearch)"
            Push $3
            StrCpy $3 "$(FolderDrives)"
            Push $4
            StrCpy $4 "$(FolderUp)"
            Push $5
            StrCpy $5 "$(FolderChoose)"
            Push $6
            StrCpy $6 "$(^CancelBtn)"
            Push $7
            StrCpy $7 "$(FolderEmpty)"
            Push $8
            StrCpy $8 "$(FolderUnavailable)"
            System::Call '::$ThemeFoldersProc(p $HWNDPARENT, w r0, w r1, w r2, w r3, w r4, w r5, w r6, w r7, w r8)'
            Pop $8
            Pop $7
            Pop $6
            Pop $5
            Pop $4
            Pop $3
            Pop $2
            Pop $1
        ${EndIf}
        Pop $0
    ${EndIf}
FunctionEnd

Function ShortcutPage
    !insertmacro MUI_HEADER_TEXT "$(ShortcutTitle)" ""
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    ; Commit the visible choices on Back too. A later return to this
    ; page should keep the user's selection throughout the wizard.
    GetFunctionAddress $0 ShortcutLeave
    nsDialogs::OnBack $0
    ${NSD_CreateCheckbox} 6u 8u 95% 17u "$(DesktopShortcut)"
    Pop $DesktopCheckbox
    ${NSD_SetState} $DesktopCheckbox $DesktopShortcut
    ${NSD_CreateCheckbox} 6u 31u 95% 17u "$(StartPin)"
    Pop $StartPinCheckbox
    ${NSD_SetState} $StartPinCheckbox $StartPin
    ${NSD_CreateCheckbox} 6u 54u 95% 17u "$(TaskbarPin)"
    Pop $TaskbarPinCheckbox
    ${NSD_SetState} $TaskbarPinCheckbox $TaskbarPin
    Call ApplyTheme
    ${If} $ThemeModule != 0
        System::Call '::$ThemeCompactProc(i 2, p $DesktopCheckbox, p $StartPinCheckbox, p $TaskbarPinCheckbox, p 0, p 0)'
    ${EndIf}
    nsDialogs::Show
FunctionEnd

Function ShortcutLeave
    ${NSD_GetState} $DesktopCheckbox $DesktopShortcut
    ${NSD_GetState} $StartPinCheckbox $StartPin
    ${NSD_GetState} $TaskbarPinCheckbox $TaskbarPin
    Call FreeThemeButtons
FunctionEnd

Function LaunchBlockHarbor
    ${If} $Elevated == 0
        SetOutPath "$INSTDIR"
        Exec '"$INSTDIR\${APP}"'
    ${Else}
        !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(ElevatedFinish)" "/SD IDOK"
    ${EndIf}
FunctionEnd

Function ValidateFolder
  ${GetFileName} "$INSTDIR" $0
  ; Repair earlier installations in place. Do not silently nest a new
  ; install directory under an earlier registered program directory.
  ${If} $0 S!= "${NAME}"
  ${AndIf} $INSTDIR != $Existing
    StrCpy $INSTDIR "$INSTDIR\${NAME}"
    !insertmacro BHMessageBox MB_ICONINFORMATION|MB_OKCANCEL "$INSTDIR" "IDOK valid_folder"
    Abort
    valid_folder:
  ${EndIf}
  ${If} $Existing != ""
  ${AndIf} $Existing != $INSTDIR
  ${AndIf} ${FileExists} "$Existing\Uninstall.exe"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Existing)" "/SD IDOK"
    Abort
  ${EndIf}
FunctionEnd

Function WebViewAvailable
  SetRegView 64
  ReadRegStr $0 HKCU "${WV}" "pv"
  ${If} $0 == ""
  ${OrIf} $0 == "0.0.0.0"
    SetRegView 32
    ReadRegStr $0 HKLM "${WV}" "pv"
    SetRegView 64
  ${EndIf}
  ${If} $0 == "0.0.0.0"
    StrCpy $0 ""
  ${EndIf}
FunctionEnd

!macro Result
  ${If} $0 == "10"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Path)" "/SD IDOK"
    Abort
  ${ElseIf} $0 == "11"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Busy)" "/SD IDOK"
    Abort
  ${ElseIf} $0 == "12"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Signature)" "/SD IDOK"
    Abort
  ${ElseIf} $0 != "0"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Error)" "/SD IDOK"
    Abort
  ${EndIf}
!macroend

!macro CheckLink Location Flag Base
    ; A stale registry value alone is not proof of shortcut ownership.
    ; $0 is set only for a link pointing at this installation with no arguments.
    StrCpy $0 0
    StrCpy $1 0
    ReadRegDWORD $1 HKCU "${ARP}" "${Flag}"
    ${If} $1 == 1
    ${AndIf} $ThemeModule != 0
    ${AndIf} ${FileExists} "${Location}\${Base}.lnk"
        System::Call '::$ThemeLinkProc(w "${Location}\${Base}.lnk", w "$INSTDIR\${APP}") i .r0'
    ${EndIf}
!macroend

!macro CheckShortcut Location Flag
    !insertmacro CheckLink "${Location}" "${Flag}" "${NAME}"
!macroend

!macro CleanupOldLink Location Flag
    !insertmacro CheckLink "${Location}" "${Flag}" "${OLDNAME}"
    ${If} $0 == 1
        Delete "${Location}\${OLDNAME}.lnk"
    ${EndIf}
!macroend

!macro CleanupShortcut Location Flag
    !insertmacro CleanupOldLink "${Location}" "${Flag}"
    !insertmacro CheckShortcut "${Location}" "${Flag}"
    ${If} $0 == 1
        Delete "${Location}\${NAME}.lnk"
    ${EndIf}
    ${IfNot} ${FileExists} "${Location}\${NAME}.lnk"
    ${AndIfNot} ${FileExists} "${Location}\${OLDNAME}.lnk"
        DeleteRegValue HKCU "${ARP}" "${Flag}"
    ${EndIf}
!macroend

; Only a confirmed operation needs the Rust worker. Extraction is part of
; that section on NSIS's worker thread. Both wizards have their own copy.
!macro ExtractWorker
  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File "/oname=$PLUGINSDIR\bh-setup.exe" "worker.exe"
!macroend

Section "Development"
  AddSize 41000
  !insertmacro ExtractWorker
  ${If} ${Silent}
    StrCpy $0 "13"
    ExecWait '"$PLUGINSDIR\bh-setup.exe" check-301 "$LegacyDir" "$INSTDIR"' $0
    !insertmacro Result
  ${EndIf}
  Call WebViewAvailable
  ${If} $0 == ""
    ; The automatic helper must never wait for an invisible consent dialog.
    ; Install WebView2 through the normal wizard only with user consent.
    !insertmacro BHMessageBox MB_ICONQUESTION|MB_YESNO|MB_DEFBUTTON2 "$(Web)" "/SD IDNO IDYES web_ok"
    Abort
    web_ok:
    File "MicrosoftEdgeWebview2Setup.exe"
    StrCpy $0 "13"
    ExecWait '"$PLUGINSDIR\bh-setup.exe" webview' $0
    ${If} $0 != "0"
      !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(WebError)" "/SD IDOK"
      Abort
    ${EndIf}
    Call WebViewAvailable
    ${If} $0 == ""
      !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(WebError)" "/SD IDOK"
      Abort
    ${EndIf}
  ${EndIf}
  File "LICENSE"
  File "THIRD_PARTY.txt"
  File "development.bhupdate"
  WriteUninstaller "$PLUGINSDIR\Uninstall.exe"
  StrCpy $0 "13"
  ExecWait '"$PLUGINSDIR\bh-setup.exe" install "$INSTDIR"' $0
  !insertmacro Result
  ClearErrors
  WriteRegStr HKCU "${ARP}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${ARP}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${ARP}" "Publisher" "DedTimon"
  WriteRegStr HKCU "${ARP}" "DisplayIcon" '"$INSTDIR\BlockHarbor-4.ico",0'
  WriteRegStr HKCU "${ARP}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${ARP}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${ARP}" "Language" "$LANGUAGE"
  WriteRegDWORD HKCU "${ARP}" "NoModify" 1
  WriteRegDWORD HKCU "${ARP}" "NoRepair" 1
  ${If} ${Errors}
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Error)" "/SD IDOK"
    Abort
  ${EndIf}
  ${If} ${Silent}
    StrCpy $0 "13"
    ExecWait '"$PLUGINSDIR\bh-setup.exe" activate-301 "$LegacyDir" "$INSTDIR"' $0
    !insertmacro Result
    SetErrorLevel 0
    Goto installed
  ${EndIf}
  SetOutPath "$INSTDIR"
  ; Add an entry to All apps only for a requested pin. Refresh an existing
  ; owned shortcut on repair so the seasonal icon remains current.
  !insertmacro CheckLink "$SMPROGRAMS" "BHMenu" "${OLDNAME}"
  StrCpy $2 $0
  !insertmacro CheckShortcut "$SMPROGRAMS" "BHMenu"
  ${If} $StartPin == 1
  ${OrIf} $TaskbarPin == 1
  ${OrIf} $2 == 1
  ${OrIf} $0 == 1
    ${If} $0 == 1
    ${OrIfNot} ${FileExists} "$SMPROGRAMS\${NAME}.lnk"
      ClearErrors
      CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\${APP}" "" "$INSTDIR\$LinkIcon" 0
      ${IfNot} ${Errors}
        ${If} $ThemeModule != 0
            System::Call '::$ThemeIdentifyProc(w "$SMPROGRAMS\${NAME}.lnk", w "$INSTDIR\${APP}") i .r0'
        ${EndIf}
        !insertmacro CleanupOldLink "$SMPROGRAMS" "BHMenu"
        WriteRegDWORD HKCU "${ARP}" "BHMenu" 1
        StrCpy $PinPath "$SMPROGRAMS\${NAME}.lnk"
      ${EndIf}
    ${EndIf}
  ${EndIf}
  ${If} $DesktopShortcut == 1
    !insertmacro CheckShortcut "$DESKTOP" "BHDesktop"
    ${If} $0 == 1
    ${OrIfNot} ${FileExists} "$DESKTOP\${NAME}.lnk"
      ClearErrors
      CreateShortcut "$DESKTOP\${NAME}.lnk" "$INSTDIR\${APP}" "" "$INSTDIR\$LinkIcon" 0
      ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(ShortcutError)" "/SD IDOK"
      ${Else}
        ${If} $ThemeModule != 0
            System::Call '::$ThemeIdentifyProc(w "$DESKTOP\${NAME}.lnk", w "$INSTDIR\${APP}") i .r0'
        ${EndIf}
        !insertmacro CleanupOldLink "$DESKTOP" "BHDesktop"
        WriteRegDWORD HKCU "${ARP}" "BHDesktop" 1
      ${EndIf}
    ${Else}
      !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(ShortcutError)" "/SD IDOK"
    ${EndIf}
  ${Else}
    !insertmacro CleanupShortcut "$DESKTOP" "BHDesktop"
    ; A repair should remember the opt-out. Retain the ownership bit only
    ; if deleting a verified desktop link failed and needs retrying.
    ${IfNot} ${FileExists} "$DESKTOP\${NAME}.lnk"
    ${OrIf} $0 != 1
      WriteRegDWORD HKCU "${ARP}" "BHDesktop" 0
    ${EndIf}
  ${EndIf}
  installed:
SectionEnd

Function un.RemoveDataPage
    IfSilent 0 show_options
    StrCpy $RemoveData 0
    Abort
    show_options:
    !insertmacro MUI_HEADER_TEXT "$(RemoveTitle)" "$(RemoveSubtitle)"
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        ; No visible scope choice means no removal.
        SetErrorLevel 1
        Quit
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    GetDlgItem $0 $HWNDPARENT 1
    SendMessage $0 ${WM_SETTEXT} 0 "STR:$(^UninstallBtn)"
    ; Native dialog navigation follows creation order. Keep the two radios
    ; contiguous: an enabled Static between them consumes the arrow key.
    ${NSD_CreateFirstRadioButton} 4u 3u 96% 17u "$(RemoveApp)"
    Pop $RemoveAppRadio
    ${NSD_CreateAdditionalRadioButton} 4u 43u 96% 17u "$(RemoveAll)"
    Pop $RemoveDataRadio
    ${NSD_CreateLabel} 19u 20u 91% 22u "$(KeepDataBody)"
    Pop $Row1
    ; End the radio group here so Up/Down wrap between the two choices.
    ${NSD_AddStyle} $Row1 ${WS_GROUP}
    ${NSD_CreateLabel} 19u 60u 91% 43u "$(RemoveDataBody)"
    Pop $Row2
    ${NSD_CreateLabel} 4u 107u 96% 32u "$(DataLocation)"
    Pop $Row3
    ${If} $RemoveData == 1
        ${NSD_Check} $RemoveDataRadio
    ${Else}
        ${NSD_Check} $RemoveAppRadio
    ${EndIf}
    Call un.ApplyTheme
    ${If} $ThemeModule != 0
        System::Call '::$ThemeCompactProc(i 4, p $RemoveAppRadio, p $Row1, p $RemoveDataRadio, p $Row2, p $Row3)'
    ${EndIf}
    nsDialogs::Show
FunctionEnd

Function un.RemoveDataLeave
    ${NSD_GetState} $RemoveDataRadio $RemoveData
    ${If} $RemoveData == 1
        StrCpy $UninstallFinishText "$(RemovedAllBody)"
    ${Else}
        StrCpy $UninstallFinishText "$(RemovedAppBody)"
    ${EndIf}
    Call un.FreeThemeButtons
FunctionEnd

Section "Uninstall"
  ; Recheck ownership after the choices, even if the registry changed.
  ReadRegStr $0 HKCU "${ARP}" "InstallLocation"
  ${If} $0 != $INSTDIR
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(Path)" "/SD IDOK"
    Abort
  ${EndIf}
  !insertmacro ExtractWorker
  StrCpy $0 "13"
  ${If} $RemoveData == 1
    ExecWait '"$PLUGINSDIR\bh-setup.exe" purge-selected "$INSTDIR"' $0
  ${Else}
    ExecWait '"$PLUGINSDIR\bh-setup.exe" remove "$INSTDIR"' $0
  ${EndIf}
  !insertmacro Result
  !insertmacro CleanupShortcut "$DESKTOP" "BHDesktop"
  !insertmacro CleanupShortcut "$SMPROGRAMS" "BHMenu"
  DeleteRegKey HKCU "${ARP}"
SectionEnd
