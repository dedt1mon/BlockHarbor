; Build with build_installer.py and NSIS 3.13 or newer.
Unicode true
Target amd64-unicode
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 32
CRCCheck force
ManifestDPIAware true

!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "nsDialogs.nsh"
!include "FileFunc.nsh"

; Product identity defines are generated from the fixed build profile.

; Only build_installer.py --diagnostic-failure-codes opts an audit build in.
; Ordinary builds emit exactly the historical exit 2 at every failure guard.
; Success/cancel codes, guard conditions, Abort and cleanup remain unchanged.
!ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES
    !if ${BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES} != 1
        !error "BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES must be 1 when explicitly enabled"
    !endif
!endif
!macro BHFailureExit CODE
    !ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES
        SetErrorLevel ${CODE}
    !else
        SetErrorLevel 2
    !endif
!macroend

Name "${PRODUCT_NAME}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\${PRODUCT_DIRECTORY}"
InstallDirRegKey HKCU "${APP_REG}" "InstallLocation"
BrandingText " "
SetFont "Segoe UI" 9
Icon "${ICON_FILE}"
UninstallIcon "${ICON_FILE}"
VIProductVersion "${APP_VERSION}.0"

; Sign the generated uninstaller before NSIS embeds it in setup. The builder
; supplies only the fixed Python helper, never a publisher-defined shell command.
!ifdef BLOCKHARBOR_SIGN_PYTHON
  !ifndef BLOCKHARBOR_SIGN_SCRIPT
    !error "BLOCKHARBOR_SIGN_SCRIPT is required for uninstaller signing"
  !endif
  !uninstfinalize '"${BLOCKHARBOR_SIGN_PYTHON}" "${BLOCKHARBOR_SIGN_SCRIPT}" sign "%1"' = 0
!endif

Var DesktopShortcut
Var DesktopCheckbox
Var TaskbarPinHelp
Var TaskbarPinCheckbox
Var StartPinHelp
Var StartPinCheckbox
Var PinActions
Var SetupMutex
Var PendingFile
Var Elevated
Var AutoUpdate
Var RemoveData
Var RemoveAppRadio
Var RemoveDataRadio
Var RegisteredUninstall
Var UninstallSummary
Var UninstallFinishText
!ifdef BH_SEASONAL_SETUP
Var ThemeSeason
Var ShortcutIconIndex
!endif
Var ThemeModule
Var ThemeInitProc
Var ThemeImageProc
Var ThemeFoldersProc
Var ThemeMessageProc
Var ThemeLanguageProc
Var ThemeWaitProc
Var ThemeCloseProc
!ifndef BH_FIXED_SHARED_SKINS
Var PrivacySkinDisabled
!endif
Var PrivacyUpdatesDisabled
!ifndef BH_FIXED_SHARED_SKINS
Var PrivacySkinInitial
!endif
Var PrivacyUpdatesInitial
!ifndef BH_FIXED_SHARED_SKINS
Var PrivacySkinCheckbox
!endif
Var PrivacyUpdatesCheckbox
Var PrivacySkinOverride
Var PrivacyUpdatesOverride
Var PrivacyTemp
Var InterfaceLanguage
Var LanguageValid
Var LanguageFallback
Var LanguageExplicit
Var LanguageTemp

!define MUI_ICON "${ICON_FILE}"
!define MUI_UNICON "${ICON_FILE}"
; Safe MUI fallback. The native painter selects the matching seasonal
; palette and artwork before the first dialog when built for Development.
!define BH_BACKGROUND "101516"
!define BH_PANEL "192021"
!define BH_TEXT "F1F3EC"
!define BH_MUTED "9BA9A5"
!define BH_ACCENT "C5F478"
!define MUI_BGCOLOR "${BH_BACKGROUND}"
!define MUI_TEXTCOLOR "${BH_TEXT}"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "${HEADER_BITMAP}"
!define MUI_HEADERIMAGE_UNBITMAP "${HEADER_BITMAP}"
!define MUI_HEADERIMAGE_BITMAP_STRETCH AspectFitHeight
!define MUI_HEADERIMAGE_UNBITMAP_STRETCH AspectFitHeight
!define MUI_WELCOMEFINISHPAGE_BITMAP "${WELCOME_BITMAP}"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "${UNINSTALL_BITMAP}"
!define MUI_DIRECTORYPAGE_BGCOLOR "${BH_PANEL}"
!define MUI_INSTFILESPAGE_COLORS "${BH_TEXT} ${BH_BACKGROUND}"
!define MUI_INSTFILESPAGE_PROGRESSBAR colored
!define MUI_CUSTOMFUNCTION_GUIINIT ThemeInit
!define MUI_CUSTOMFUNCTION_UNGUIINIT un.ThemeInit
!define MUI_CUSTOMFUNCTION_ABORT ConfirmSetupAbort
!define MUI_WELCOMEPAGE_TITLE "$(BH_WelcomeTitle)"
!define MUI_WELCOMEPAGE_TEXT "$(BH_WelcomeBody)"
!define MUI_DIRECTORYPAGE_TEXT_TOP "$(BH_DirectoryBody)"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "$(BH_Launch)"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchBlockHarbor
!define MUI_FINISHPAGE_TITLE "$(BH_InstalledTitle)"
!define MUI_FINISHPAGE_TEXT_LARGE
!define MUI_FINISHPAGE_TEXT "$(BH_InstalledBody)"

!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyDirectoryTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_DIRECTORY
Page custom PrivacyPage PrivacyLeave
Page custom ShortcutPage ShortcutLeave
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_INSTFILES
Page custom PinHelpPage FreeThemeButtons
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_FINISH
UninstPage custom un.RemoveDataPage un.RemoveDataLeave
!define MUI_UNCONFIRMPAGE_TEXT_TOP "$UninstallSummary"
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.FreeThemeButtons
!insertmacro MUI_UNPAGE_CONFIRM
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.FreeThemeButtons
!insertmacro MUI_UNPAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "$(BH_RemovedTitle)"
!define MUI_FINISHPAGE_TEXT "$UninstallFinishText"
!define MUI_FINISHPAGE_NOREBOOTSUPPORT
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.FreeThemeButtons
!insertmacro MUI_UNPAGE_FINISH
; The builder validates all ten catalogs and writes this include as UTF-8
; with BOM. Standard NSIS/MUI pages and our own pages share the same language.
!include "${LOCALE_INCLUDE}"

; Paint the actual native controls, including check/radio states, focus, hover
; and modal warnings. Keep exactly one explicit DLL reference. Direct function
; pointers prevent System.dll from keeping additional LoadLibrary references.
!macro WizardArt WHICH WHEAD WWELCOME WUNINST
    File "/oname=$PLUGINSDIR\blockharbor-header.bmp" "${WHEAD}"
    !if "${WHICH}" == ""
        File "/oname=$PLUGINSDIR\blockharbor-portrait.bmp" "${WWELCOME}"
    !else
        File "/oname=$PLUGINSDIR\blockharbor-portrait.bmp" "${WUNINST}"
    !endif
!macroend

; Each shortcut references the installed EXE's immutable RT_GROUP_ICON
; resources. NSIS requires literal indices at compile time.
!macro BHCreateShortcut LINK TARGET
    !ifdef BH_SEASONAL_SETUP
        ${If} $ShortcutIconIndex == 1
            CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\BlockHarbor.exe" 1
        ${ElseIf} $ShortcutIconIndex == 2
            CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\BlockHarbor.exe" 2
        ${ElseIf} $ShortcutIconIndex == 3
            CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\BlockHarbor.exe" 3
        ${ElseIf} $ShortcutIconIndex == 4
            CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\BlockHarbor.exe" 4
        ${Else}
            CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\${TARGET}" 0
        ${EndIf}
    !else
        CreateShortcut "${LINK}" "$INSTDIR\${TARGET}" "" "$INSTDIR\${TARGET}" 0
    !endif
!macroend

!macro BrandTheme PREFIX
Function ${PREFIX}LoadTheme
    Push $0
    !ifdef BH_SEASONAL_SETUP
        StrCpy $ShortcutIconIndex 0
    !endif
    InitPluginsDir
    File "/oname=$PLUGINSDIR\BlockHarborTheme.dll" "${THEME_DLL}"
    ; Keep a reference for the lifetime of subclass callbacks. Restrict any DLL
    ; dependencies to this private directory and system32.
    System::Call 'kernel32::LoadLibraryExW(w "$PLUGINSDIR\BlockHarborTheme.dll", p 0, i 0x900) p .r0'
    StrCpy $ThemeModule $0
    ${If} $ThemeModule != 0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeInit") p .r0'
        StrCpy $ThemeInitProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeImage") p .r0'
        StrCpy $ThemeImageProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemePrepareMessage") p .r0'
        StrCpy $ThemeMessageProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemePrepareLanguage") p .r0'
        StrCpy $ThemeLanguageProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborWaitForExit") p .r0'
        StrCpy $ThemeWaitProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeShutdown") p .r0'
        StrCpy $ThemeCloseProc $0
        ${If} $ThemeInitProc == 0
        ${OrIf} $ThemeImageProc == 0
        ${OrIf} $ThemeMessageProc == 0
        ${OrIf} $ThemeLanguageProc == 0
        ${OrIf} $ThemeWaitProc == 0
        ${OrIf} $ThemeCloseProc == 0
            System::Call 'kernel32::FreeLibrary(p $ThemeModule)'
            StrCpy $ThemeModule 0
        ${Else}
            !ifdef BH_SEASONAL_SETUP
                ; Silent installation needs the same shortcut index, without
                ; extracting wizard art or opening any dialogs.
                StrCpy $ThemeSeason 0
                ${If} ${FileExists} "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\settings.sqlite3"
                    ClearErrors
                    File "/oname=$PLUGINSDIR\BlockHarborDataCleanup.exe" "${CLEANUP_EXE}"
                    ${IfNot} ${Errors}
                        ExecWait '"$PLUGINSDIR\BlockHarborDataCleanup.exe" --read-season' $ThemeSeason
                    ${EndIf}
                    ClearErrors
                ${EndIf}
                System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeSeason") p .r0'
                ${If} $0 != 0
                    System::Call '::$0(i $ThemeSeason) i .r0'
                    StrCpy $ThemeSeason $0
                ${EndIf}
                ${If} $ThemeSeason == 81
                    StrCpy $ShortcutIconIndex 2
                    ${IfNot} ${Silent}
                        File "/oname=$PLUGINSDIR\blockharbor.ico" "${WINTER_ICON}"
                        !insertmacro WizardArt "${PREFIX}" "${WINTER_HEADER_BITMAP}" "${WINTER_WELCOME_BITMAP}" "${WINTER_UNINSTALL_BITMAP}"
                    ${EndIf}
                ${ElseIf} $ThemeSeason == 82
                    StrCpy $ShortcutIconIndex 3
                    ${IfNot} ${Silent}
                        File "/oname=$PLUGINSDIR\blockharbor.ico" "${SPRING_ICON}"
                        !insertmacro WizardArt "${PREFIX}" "${SPRING_HEADER_BITMAP}" "${SPRING_WELCOME_BITMAP}" "${SPRING_UNINSTALL_BITMAP}"
                    ${EndIf}
                ${ElseIf} $ThemeSeason == 84
                    StrCpy $ShortcutIconIndex 4
                    ${IfNot} ${Silent}
                        File "/oname=$PLUGINSDIR\blockharbor.ico" "${AUTUMN_ICON}"
                        !insertmacro WizardArt "${PREFIX}" "${AUTUMN_HEADER_BITMAP}" "${AUTUMN_WELCOME_BITMAP}" "${AUTUMN_UNINSTALL_BITMAP}"
                    ${EndIf}
                ${Else}
                    StrCpy $ShortcutIconIndex 1
                    ${IfNot} ${Silent}
                        File "/oname=$PLUGINSDIR\blockharbor.ico" "${SUMMER_ICON}"
                        !insertmacro WizardArt "${PREFIX}" "${HEADER_BITMAP}" "${WELCOME_BITMAP}" "${UNINSTALL_BITMAP}"
                    ${EndIf}
                ${EndIf}
                ${IfNot} ${Silent}
                    System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeIcons") p .r0'
                    ${If} $0 != 0
                        System::Call '::$0(w "$PLUGINSDIR\blockharbor.ico")'
                    ${EndIf}
                ${EndIf}
            !else
                ${IfNot} ${Silent}
                    !insertmacro WizardArt "${PREFIX}" "${HEADER_BITMAP}" "${WELCOME_BITMAP}" "${UNINSTALL_BITMAP}"
                ${EndIf}
            !endif
            System::Call '::$ThemeInitProc(p 0)'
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
        System::Call '::$ThemeInitProc(p $HWNDPARENT)'
        GetDlgItem $0 $HWNDPARENT 1046
        System::Call '::$ThemeImageProc(p r0, w "$PLUGINSDIR\blockharbor-header.bmp")'
        System::Call '::$ThemeImageProc(p $mui.WelcomePage.Image, w "$PLUGINSDIR\blockharbor-portrait.bmp")'
        System::Call '::$ThemeImageProc(p $mui.FinishPage.Image, w "$PLUGINSDIR\blockharbor-portrait.bmp")'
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
    !insertmacro BHMessageBox MB_YESNO|MB_ICONEXCLAMATION "$(BH_CancelSetup)" "/SD IDNO IDYES confirmed"
    Abort
    confirmed:
FunctionEnd

!macro SetupLock PREFIX
Function ${PREFIX}AcquireSetupLock
    System::Call 'kernel32::CreateMutexW(p 0, i 0, w "${PRODUCT_INSTALLER_MUTEX}") p .r0 ?e'
    Pop $1
    StrCpy $SetupMutex $0
    ${If} $0 == 0
    ${OrIf} $1 == 183
        !insertmacro BHMessageBox MB_OK|MB_ICONEXCLAMATION "$(BH_SetupBusy)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_SETUP_LOCK}
        Call ${PREFIX}CloseTheme
        Abort
    ${EndIf}
FunctionEnd
!macroend
!insertmacro SetupLock ""
!insertmacro SetupLock "un."

; A distinct registry key alone does not protect a user-selected /D path.
; This fixed-product helper is read-only in this mode. It rejects overlap with
; the other product's install/data roots and classifies an existing portable.
!macro RequireOwnInstallTarget PREFIX
Function ${PREFIX}RequireOwnInstallTarget
    ClearErrors
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    ${If} ${Errors}
    ${OrIf} $PLUGINSDIR == ""
        Goto target_refused
    ${EndIf}
    File /oname=BlockHarborDataCleanup.exe "${CLEANUP_EXE}"
    ${If} ${Errors}
        Goto target_refused
    ${EndIf}
    ExecWait '"$PLUGINSDIR\BlockHarborDataCleanup.exe" --check-install-target --install-dir "$INSTDIR"' $0
    ${If} ${Errors}
    ${OrIf} $0 != 0
        Goto target_refused
    ${EndIf}
    Return
    target_refused:
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_InstallTargetError)" "/SD IDOK"
    !insertmacro BHFailureExit ${BH_FAILURE_INSTALL_TARGET}
    Abort
FunctionEnd
!macroend
!insertmacro RequireOwnInstallTarget ""
!insertmacro RequireOwnInstallTarget "un."

!ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES
Var BusyDiagnosticGuard
Var BusyDiagnosticError
!endif

; Audit builds preserve the native error at the actual failing API call.
; Ordinary builds expand to the historical System::Call unchanged.
!macro BHBusySystemCall GUARD APICALL
    !ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES
        StrCpy $BusyDiagnosticGuard "${GUARD}"
        System::Call '${APICALL} ?e'
        Pop $BusyDiagnosticError
    !else
        System::Call '${APICALL}'
    !endif
!macroend

; The smoke runner supplies an explicit stderr pipe. Emit only a fixed guard
; name and uint32 error; no paths, process IDs, or runtime data are included.
; stderr is borrowed: never close it or let a missing pipe change the guard.
!macro BHBusyDiagnostic
    !ifdef BLOCKHARBOR_DIAGNOSTIC_FAILURE_CODES
        Push $0
        Push $1
        Push $4
        Push $5
        IntFmt $5 "%u" $BusyDiagnosticError
        StrCpy $4 "BH_INSTALLER_GUARD/1|$BusyDiagnosticGuard|$5$\r$\n"
        StrLen $5 $4
        System::Call 'kernel32::GetStdHandle(i -12) p .r0'
        IntPtrCmp $0 -1 diagnostic_done
        IntPtrCmp $0 0 diagnostic_done
        System::Call 'kernel32::WriteFile(p r0, m r4, i r5, *i .r1, p 0) i .r0'
        diagnostic_done:
        Pop $5
        Pop $4
        Pop $1
        Pop $0
    !endif
!macroend

!macro RequireClosed PREFIX
Function ${PREFIX}RequireClosed
    retry:
    IfFileExists "$INSTDIR\BlockHarbor.exe" 0 check_sessions
    !insertmacro BHBusySystemCall "launcher-open" 'kernel32::CreateFileW(w "$INSTDIR\BlockHarbor.exe", i 0x80000000, i 0, p 0, i 3, i 0, p 0) p .r0'
    ; INVALID_HANDLE_VALUE also denotes the current-process pseudo handle.
    ; CloseHandle can succeed on that value without an open file: check the
    ; pointer-sized CreateFile result before closing any real handle.
    IntPtrCmp $0 -1 busy
    !insertmacro BHBusySystemCall "launcher-close" 'kernel32::CloseHandle(p r0) i .r1'
    StrCmp $1 0 busy
    check_sessions:
    !if "${PREFIX}" == ""
        ; Portable releases use the same data directory. Catch their live owner
        ; handles as well, so the finish page cannot launch a competing upgrade.
        FindFirst $2 $3 "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\activation-*"
        loop:
        StrCmp $3 "" sessions_done
        IfFileExists "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\$3\.session\owner.lock" 0 next_session
        !insertmacro BHBusySystemCall "activation-open" 'kernel32::CreateFileW(w "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\$3\.session\owner.lock", i 0x80000000, i 0, p 0, i 3, i 0, p 0) p .r0'
        IntPtrCmp $0 -1 session_busy
        !insertmacro BHBusySystemCall "activation-close" 'kernel32::CloseHandle(p r0) i .r1'
        StrCmp $1 0 session_busy next_session
        session_busy:
        FindClose $2
        Goto busy
        next_session:
        FindNext $2 $3
        Goto loop
        sessions_done:
        FindClose $2
    !endif
    Return
    busy:
    !insertmacro BHBusyDiagnostic
    !insertmacro BHMessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(BH_LauncherBusy)" "/SD IDCANCEL IDRETRY retry"
    !insertmacro BHFailureExit ${BH_FAILURE_LAUNCHER_BUSY}
    Abort
FunctionEnd
!macroend
!insertmacro RequireClosed ""
!insertmacro RequireClosed "un."

; The launcher writes a UTF-16LE BOM INI snapshot after saving its own setting.
; ReadINIStr uses the Unicode Windows INI API; an uninstaller or upgrade must
; follow this snapshot before falling back to the previous installer's choice.
!macro InterfaceLanguageFunctions PREFIX
Function ${PREFIX}LanguageCodeToID
    StrCpy $LanguageValid 1
    ${Switch} $InterfaceLanguage
        ${Case} "ru"
            StrCpy $LANGUAGE 1049
            ${Break}
        ${Case} "en"
            StrCpy $LANGUAGE 1033
            ${Break}
        ${Case} "de"
            StrCpy $LANGUAGE 1031
            ${Break}
        ${Case} "es"
            StrCpy $LANGUAGE 1034
            ${Break}
        ${Case} "fr"
            StrCpy $LANGUAGE 1036
            ${Break}
        ${Case} "pt-BR"
            StrCpy $LANGUAGE 1046
            ${Break}
        ${Case} "pl"
            StrCpy $LANGUAGE 1045
            ${Break}
        ${Case} "zh-CN"
            StrCpy $LANGUAGE 2052
            ${Break}
        ${Case} "ja"
            StrCpy $LANGUAGE 1041
            ${Break}
        ${Case} "ar"
            StrCpy $LANGUAGE 1025
            ${Break}
        ${Default}
            StrCpy $LanguageValid 0
    ${EndSwitch}
FunctionEnd

Function ${PREFIX}LanguageIDToCode
    StrCpy $LanguageValid 1
    ${Switch} $LANGUAGE
        ${Case} 1049
            StrCpy $InterfaceLanguage "ru"
            ${Break}
        ${Case} 1033
            StrCpy $InterfaceLanguage "en"
            ${Break}
        ${Case} 1031
            StrCpy $InterfaceLanguage "de"
            ${Break}
        ${Case} 1034
            StrCpy $InterfaceLanguage "es"
            ${Break}
        ${Case} 1036
            StrCpy $InterfaceLanguage "fr"
            ${Break}
        ${Case} 1046
            StrCpy $InterfaceLanguage "pt-BR"
            ${Break}
        ${Case} 1045
            StrCpy $InterfaceLanguage "pl"
            ${Break}
        ${Case} 2052
            StrCpy $InterfaceLanguage "zh-CN"
            ${Break}
        ${Case} 1041
            StrCpy $InterfaceLanguage "ja"
            ${Break}
        ${Case} 1025
            StrCpy $InterfaceLanguage "ar"
            ${Break}
        ${Default}
            StrCpy $LANGUAGE 1033
            StrCpy $InterfaceLanguage "en"
            StrCpy $LanguageValid 0
    ${EndSwitch}
FunctionEnd

Function ${PREFIX}LoadLanguage
    StrCpy $LanguageFallback $LANGUAGE
    ClearErrors
    ReadRegDWORD $0 HKCU "${APP_REG}" "InstallerLanguage"
    ${IfNot} ${Errors}
        StrCpy $LANGUAGE $0
        Call ${PREFIX}LanguageIDToCode
        ${If} $LanguageValid != 1
            StrCpy $LANGUAGE $LanguageFallback
        ${EndIf}
    ${EndIf}
    ReadINIStr $InterfaceLanguage "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\language-preferences.ini" "interface" "language"
    Call ${PREFIX}LanguageCodeToID
    Call ${PREFIX}LanguageIDToCode
    ClearErrors
FunctionEnd
!macroend
!insertmacro InterfaceLanguageFunctions ""
!insertmacro InterfaceLanguageFunctions "un."

Function ChooseLanguage
    Call LoadLanguage
    ${If} $AutoUpdate == 1
        Return
    ${EndIf}
    StrCpy $LanguageExplicit 0
    ${GetParameters} $0
    ClearErrors
    ${GetOptions} $0 "/LANG=" $InterfaceLanguage
    ${IfNot} ${Errors}
        Call LanguageCodeToID
        ${If} $LanguageValid != 1
            !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_InvalidLanguage)" "/SD IDOK"
            !insertmacro BHFailureExit ${BH_FAILURE_INVALID_LANGUAGE}
            Call CloseTheme
            Abort
        ${EndIf}
        StrCpy $LanguageExplicit 1
    ${EndIf}
    Call LanguageIDToCode
    ${If} $LanguageExplicit == 1
        Return
    ${EndIf}
    IfSilent language_done
    ; LangDLL still owns IDs, selection, Enter/Escape and cancellation. Arm
    ; only this visible dialog: the private theme retains a real Unicode
    ; ComboBox with accessible strings and paints its expanded list as well.
    ${If} $ThemeModule != 0
        System::Call '::$ThemeLanguageProc(i 1)'
    ${EndIf}
    LangDLL::LangDialog "${PRODUCT_NAME}" "$(BH_LanguagePrompt)" AF ${MUI_LANGDLL_LANGUAGES} "" 9 "Segoe UI"
    Pop $LANGUAGE
    ${If} $ThemeModule != 0
        System::Call '::$ThemeLanguageProc(i 0)'
    ${EndIf}
    ${If} $LANGUAGE == "cancel"
        SetErrorLevel 1
        Call CloseTheme
        Abort
    ${EndIf}
    Call LanguageIDToCode
    language_done:
FunctionEnd

Function SaveLanguageChoice
    Call LanguageIDToCode
    ClearErrors
    WriteRegDWORD HKCU "${APP_REG}" "InstallerLanguage" $LANGUAGE
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_LanguageSaveError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_LANGUAGE_REGISTRY}
        Abort
    ${EndIf}
    ; A launcher that already has a saved language keeps it. It consumes this
    ; literal-only seed once for a fresh profile. Updates never create a seed.
    ${If} $AutoUpdate == 1
        Return
    ${EndIf}
    IfSilent language_saved
    CreateDirectory "$LOCALAPPDATA\${PRODUCT_DIRECTORY}"
    GetTempFileName $LanguageTemp "$LOCALAPPDATA\${PRODUCT_DIRECTORY}"
    FileOpen $0 "$LanguageTemp" w
    ${If} ${Errors}
        Goto language_save_failed
    ${EndIf}
    FileWrite $0 '{$\"format$\":1,$\"language$\":$\"$InterfaceLanguage$\"}'
    FileClose $0
    ${If} ${Errors}
        Goto language_save_failed
    ${EndIf}
    System::Call 'kernel32::MoveFileExW(w "$LanguageTemp", w "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\installer-language.json", i 9) i .r0'
    ${If} $0 == 0
        Goto language_save_failed
    ${EndIf}
    StrCpy $LanguageTemp ""
    Return
    language_save_failed:
    Delete "$LanguageTemp"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_LanguageSaveError)" "/SD IDOK"
    !insertmacro BHFailureExit ${BH_FAILURE_LANGUAGE_HANDOFF}
    Abort
    language_saved:
FunctionEnd

Function .onInit
    SetShellVarContext current
    SetRegView 64
    Call LoadTheme
    StrCpy $AutoUpdate 0
    ${GetParameters} $0
    ClearErrors
    ${GetOptions} $0 "/AUTOUPDATE" $1
    ${IfNot} ${Errors}
        StrCpy $AutoUpdate 1
        SetSilent silent
        IfFileExists "$INSTDIR\BlockHarbor.exe" automatic_target_ready
        !insertmacro BHFailureExit ${BH_FAILURE_AUTOUPDATE_TARGET_MISSING}
        Call CloseTheme
        Abort
        automatic_target_ready:
    ${EndIf}
    Call ChooseLanguage
    Call AcquireSetupLock
    StrCpy $DesktopShortcut 1
!ifndef BH_FIXED_SHARED_SKINS
    StrCpy $PrivacySkinDisabled 0
!endif
    StrCpy $PrivacyUpdatesDisabled 0
    StrCpy $PrivacySkinOverride "null"
    StrCpy $PrivacyUpdatesOverride "null"
    ; A snapshot is written by the launcher after settings change. A legacy
    ; installation may not have one: untouched choices never overwrite its DB.
!ifndef BH_FIXED_SHARED_SKINS
    ReadINIStr $0 "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\privacy-preferences.ini" "privacy" "skinSharingEnabled"
    ${If} $0 == "0"
        StrCpy $PrivacySkinDisabled 1
    ${EndIf}
!endif
    ReadINIStr $0 "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\privacy-preferences.ini" "privacy" "autoUpdate"
    ${If} $0 == "0"
        StrCpy $PrivacyUpdatesDisabled 1
    ${EndIf}
!ifndef BH_FIXED_SHARED_SKINS
    StrCpy $PrivacySkinInitial $PrivacySkinDisabled
!endif
    StrCpy $PrivacyUpdatesInitial $PrivacyUpdatesDisabled
    StrCpy $TaskbarPinHelp 0
    StrCpy $StartPinHelp 0
    ClearErrors
    ReadRegDWORD $0 HKCU "${APP_REG}" "DesktopShortcut"
    ${IfNot} ${Errors}
        StrCpy $DesktopShortcut $0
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
            StrCpy $1 "$(BH_FolderTitle)"
            Push $2
            StrCpy $2 "$(BH_FolderSearch)"
            Push $3
            StrCpy $3 "$(BH_FolderDrives)"
            Push $4
            StrCpy $4 "$(BH_FolderUp)"
            Push $5
            StrCpy $5 "$(BH_FolderChoose)"
            Push $6
            StrCpy $6 "$(^CancelBtn)"
            Push $7
            StrCpy $7 "$(BH_FolderEmpty)"
            Push $8
            StrCpy $8 "$(BH_FolderUnavailable)"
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

Function PrivacyPage
!ifndef BH_FIXED_SHARED_SKINS
    !insertmacro MUI_HEADER_TEXT "$(BH_PrivacyTitle)" "$(BH_PrivacySubtitle)"
!else
    !insertmacro MUI_HEADER_TEXT "$(BH_PrivacyTitle)" "$(BH_DevelopmentPrivacySubtitle)"
!endif
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
!ifndef BH_FIXED_SHARED_SKINS
    ${NSD_CreateLabel} 0 0 100% 68u "$(BH_PrivacyBody)"
    Pop $0
    ${NSD_CreateCheckbox} 0 75u 100% 20u "$(BH_DisableSkinSharing)"
    Pop $PrivacySkinCheckbox
    ${NSD_SetState} $PrivacySkinCheckbox $PrivacySkinDisabled
!else
    ${NSD_CreateLabel} 0 0 100% 98u "$(BH_DevelopmentPrivacyBody)"
    Pop $0
!endif
    ${NSD_CreateCheckbox} 0 100u 100% 20u "$(BH_DisableAutomaticUpdates)"
    Pop $PrivacyUpdatesCheckbox
    ${NSD_SetState} $PrivacyUpdatesCheckbox $PrivacyUpdatesDisabled
    ${NSD_CreateLink} 0 122u 100% 16u "$(BH_PrivacyPolicy)"
    Pop $0
    ${NSD_OnClick} $0 OpenPrivacyPolicy
    Call ApplyTheme
    nsDialogs::Show
FunctionEnd

Function OpenPrivacyPolicy
    Pop $0
!ifdef BH_SEASONAL_SETUP
    ExecShell "open" "https://github.com/dedt1mon/BlockHarbor/blob/development/friend-mod-sync/PRIVACY.md"
!else
    ExecShell "open" "https://github.com/dedt1mon/BlockHarbor/blob/main/PRIVACY.md"
!endif
FunctionEnd

Function PrivacyLeave
!ifndef BH_FIXED_SHARED_SKINS
    ${NSD_GetState} $PrivacySkinCheckbox $PrivacySkinDisabled
!endif
    ${NSD_GetState} $PrivacyUpdatesCheckbox $PrivacyUpdatesDisabled
    StrCpy $PrivacySkinOverride "null"
    StrCpy $PrivacyUpdatesOverride "null"
!ifndef BH_FIXED_SHARED_SKINS
    ${If} $PrivacySkinDisabled != $PrivacySkinInitial
        IntOp $PrivacySkinOverride 1 - $PrivacySkinDisabled
    ${EndIf}
!endif
    ${If} $PrivacyUpdatesDisabled != $PrivacyUpdatesInitial
        IntOp $PrivacyUpdatesOverride 1 - $PrivacyUpdatesDisabled
    ${EndIf}
    Call FreeThemeButtons
FunctionEnd

Function SavePrivacyChoices
    ; Silent installation / AUTOUPDATE never creates privacy changes. The
    ; variables are set only by leaving the interactive disclosure page.
    ${If} $AutoUpdate == 1
        Return
    ${EndIf}
    IfSilent privacy_choices_done
    ${If} $PrivacySkinOverride == "null"
    ${AndIf} $PrivacyUpdatesOverride == "null"
        Return
    ${EndIf}
    ClearErrors
    CreateDirectory "$LOCALAPPDATA\${PRODUCT_DIRECTORY}"
    GetTempFileName $PrivacyTemp "$LOCALAPPDATA\${PRODUCT_DIRECTORY}"
    FileOpen $0 "$PrivacyTemp" w
    ${If} ${Errors}
        Goto privacy_choices_failed
    ${EndIf}
    FileWrite $0 '{$\"format$\":1,$\"skinSharingEnabled$\":$PrivacySkinOverride,$\"autoUpdate$\":$PrivacyUpdatesOverride}'
    FileClose $0
    ${If} ${Errors}
        Goto privacy_choices_failed
    ${EndIf}
    System::Call 'kernel32::MoveFileExW(w "$PrivacyTemp", w "$LOCALAPPDATA\${PRODUCT_DIRECTORY}\installer-privacy.json", i 9) i .r0'
    ${If} $0 == 0
        Goto privacy_choices_failed
    ${EndIf}
    StrCpy $PrivacyTemp ""
    Return
    privacy_choices_failed:
    Delete "$PrivacyTemp"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_PrivacySaveError)" "/SD IDOK"
    !insertmacro BHFailureExit ${BH_FAILURE_PRIVACY_HANDOFF}
    Abort
    privacy_choices_done:
FunctionEnd

Function ShortcutPage
    !insertmacro MUI_HEADER_TEXT "$(BH_ShortcutTitle)" "$(BH_ShortcutSubtitle)"
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    ; Commit the three visible choices on Back too. A later return to this
    ; page should keep the user's selection throughout the wizard.
    GetFunctionAddress $0 ShortcutLeave
    nsDialogs::OnBack $0
    ${NSD_CreateCheckbox} 0 0u 100% 26u "$(BH_DesktopShortcut)"
    Pop $DesktopCheckbox
    ${NSD_SetState} $DesktopCheckbox $DesktopShortcut
    ${NSD_CreateCheckbox} 0 30u 100% 26u "$(BH_TaskbarPin)"
    Pop $TaskbarPinCheckbox
    ${NSD_SetState} $TaskbarPinCheckbox $TaskbarPinHelp
    ${NSD_CreateCheckbox} 0 60u 100% 26u "$(BH_StartPin)"
    Pop $StartPinCheckbox
    ${NSD_SetState} $StartPinCheckbox $StartPinHelp
    ${NSD_CreateLabel} 0 94u 100% 42u "$(BH_ShortcutBody)"
    Pop $0
    Call ApplyTheme
    nsDialogs::Show
FunctionEnd

Function ShortcutLeave
    ${NSD_GetState} $DesktopCheckbox $DesktopShortcut
    ${NSD_GetState} $TaskbarPinCheckbox $TaskbarPinHelp
    ${NSD_GetState} $StartPinCheckbox $StartPinHelp
    Call FreeThemeButtons
FunctionEnd

; Microsoft does not support calling the taskbar pin-request API from an
; installer. These opt-in helpers open the installed shortcut and explain the
; user's own Windows commands; they never alter taskbar/Start pin state.
; https://learn.microsoft.com/en-us/windows/apps/develop/windows-integration/pin-to-taskbar
Function PinHelpPage
    ${If} $TaskbarPinHelp != 1
    ${AndIf} $StartPinHelp != 1
        Abort
    ${EndIf}
    !insertmacro MUI_HEADER_TEXT "$(BH_PinTitle)" "$(BH_PinSubtitle)"
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    ${NSD_CreateLabel} 0 2u 100% 30u "$(BH_PinBody)"
    Pop $0
    StrCpy $PinActions ""
    ${If} $TaskbarPinHelp == 1
        StrCpy $PinActions "$(BH_PinTaskbarAction)"
    ${EndIf}
    ${If} $StartPinHelp == 1
        ${If} $PinActions != ""
            StrCpy $PinActions "$PinActions$\r$\n$\r$\n"
        ${EndIf}
        StrCpy $PinActions "$PinActions$(BH_PinStartAction)"
    ${EndIf}
    ${NSD_CreateLabel} 0 40u 100% 42u "$PinActions"
    Pop $0
    ${NSD_CreateButton} 0 88u 100% 18u "$(BH_ShowShortcut)"
    Pop $0
    ${NSD_OnClick} $0 OpenInstalledShortcut
    ${NSD_CreateLabel} 0 114u 100% 26u "$(BH_PinFinishBody)"
    Pop $0
    ; Installation is already complete. Leave only the forward route to Finish.
    GetDlgItem $0 $HWNDPARENT 2
    EnableWindow $0 0
    Call ApplyTheme
    nsDialogs::Show
FunctionEnd

Function OpenInstalledShortcut
    Pop $0
    Call RevealInstalledShortcut
FunctionEnd

Function RevealInstalledShortcut
    IfSilent shortcut_done
    IfFileExists "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}\${PRODUCT_SHORTCUT}.lnk" 0 shortcut_missing
    ClearErrors
    ExecShell "open" "$WINDIR\explorer.exe" '/select,"$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}\${PRODUCT_SHORTCUT}.lnk"' SW_SHOWNORMAL
    ${IfNot} ${Errors}
        Return
    ${EndIf}
    shortcut_missing:
    !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(BH_ShortcutError)" "/SD IDOK"
    shortcut_done:
FunctionEnd

Function LaunchBlockHarbor
    ; In automatic mode the helper owns the one restart after setup has exited.
    ${If} $AutoUpdate == 1
        Return
    ${EndIf}
    ${If} $Elevated == 0
        SetOutPath "$INSTDIR"
        Exec '"$INSTDIR\BlockHarbor.exe"'
    ${Else}
        !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "$(BH_ElevatedFinish)" "/SD IDOK"
    ${EndIf}
FunctionEnd

Function .onInstFailed
    ${If} $PendingFile != ""
        Delete "$PendingFile"
    ${EndIf}
    IfSilent 0 done
    Call CloseTheme
    done:
FunctionEnd

Function .onGUIEnd
    Call CloseTheme
FunctionEnd

Function .onInstSuccess
    IfSilent 0 done
    Call CloseTheme
    done:
FunctionEnd

Function un.onGUIEnd
    Call un.CloseTheme
FunctionEnd

Function un.onUninstSuccess
    IfSilent 0 done
    Call un.CloseTheme
    done:
FunctionEnd

Function un.onUninstFailed
    IfSilent 0 done
    Call un.CloseTheme
    done:
FunctionEnd

Section "${PRODUCT_NAME}" SEC_APP
    SectionIn RO
    Call RequireOwnInstallTarget
    Call RequireClosed
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=BlockHarbor.exe "${LAUNCHER_EXE}"
    ClearErrors
    CreateDirectory "$INSTDIR"
    StrCpy $PendingFile "$INSTDIR\BlockHarbor.pending.exe"
    CopyFiles /SILENT "$PLUGINSDIR\BlockHarbor.exe" "$PendingFile"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_WriteAppError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_APPLICATION_COPY}
        Abort
    ${EndIf}
    commit:
    ; Same-volume replacement keeps the old executable intact if Windows refuses.
    System::Call 'kernel32::MoveFileExW(w "$PendingFile", w "$INSTDIR\BlockHarbor.exe", i 9) i .r0'
    ${If} $0 == 0
        !insertmacro BHMessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(BH_ReplaceAppError)" "/SD IDCANCEL IDRETRY commit"
        !insertmacro BHFailureExit ${BH_FAILURE_APPLICATION_REPLACE}
        Abort
    ${EndIf}
    StrCpy $PendingFile ""
    ClearErrors
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_WriteUninstallerError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_UNINSTALLER_WRITE}
        Abort
    ${EndIf}

    SetOutPath "$INSTDIR"
    ClearErrors
    ${If} $AutoUpdate != 1
        ReadRegDWORD $4 HKCU "${APP_REG}" "DesktopShortcut"
        ClearErrors
        CreateDirectory "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}"
        !insertmacro BHCreateShortcut "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}\${PRODUCT_SHORTCUT}.lnk" "BlockHarbor.exe"
        !insertmacro BHDeleteUninstallShortcuts
        !insertmacro BHCreateShortcut "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}\$(BH_UninstallShortcut).lnk" "Uninstall.exe"
        ${If} $DesktopShortcut == 1
            !insertmacro BHCreateShortcut "$DESKTOP\${PRODUCT_SHORTCUT}.lnk" "BlockHarbor.exe"
        ${Else}
            ${If} $4 == 1
                Delete "$DESKTOP\${PRODUCT_SHORTCUT}.lnk"
            ${EndIf}
        ${EndIf}
        WriteRegDWORD HKCU "${APP_REG}" "DesktopShortcut" $DesktopShortcut
    ${EndIf}

    WriteRegStr HKCU "${APP_REG}" "InstallLocation" "$INSTDIR"
    WriteRegDWORD HKCU "${APP_REG}" "UninstallWaitProtocol" 1
    WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayName" "${PRODUCT_NAME}"
    WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_REG}" "Publisher" "BlockHarbor"
    WriteRegStr HKCU "${UNINSTALL_REG}" "InstallLocation" "$INSTDIR"
    !ifdef BH_SEASONAL_SETUP
        WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayIcon" '"$INSTDIR\BlockHarbor.exe",$ShortcutIconIndex'
    !else
        WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayIcon" '"$INSTDIR\BlockHarbor.exe",0'
    !endif
    WriteRegStr HKCU "${UNINSTALL_REG}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${UNINSTALL_REG}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${UNINSTALL_REG}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_REG}" "NoRepair" 1
    WriteRegDWORD HKCU "${UNINSTALL_REG}" "EstimatedSize" ${APP_SIZE}
    Call SavePrivacyChoices
    !if "${PROJECT_URL}" != ""
        WriteRegStr HKCU "${UNINSTALL_REG}" "URLInfoAbout" "${PROJECT_URL}"
    !endif
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_RegistrationError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_INSTALL_REGISTRATION}
        Abort
    ${EndIf}
    Call SaveLanguageChoice
    SetErrorLevel 0
SectionEnd

Function un.onInit
    SetShellVarContext current
    SetRegView 64
    Call un.LoadTheme
    Call un.LoadLanguage
    Call un.AcquireSetupLock
    Call un.WaitForLauncherExit
    ; There is deliberately no command-line switch for deleting personal data.
    ; Silent removal (including any upgrade tooling) always preserves it.
    StrCpy $RemoveData 0
    Call un.UpdateUninstallSummary
FunctionEnd

Function un.WaitForLauncherExit
    ${GetParameters} $0
    StrCpy $1 ""
    StrCpy $2 ""
    ClearErrors
    ${GetOptions} $0 "/WAITPID=" $1
    ClearErrors
    ${GetOptions} $0 "/WAITBOOTSTRAP=" $2
    ClearErrors
    ${If} $1 == ""
    ${AndIf} $2 == ""
        Return
    ${EndIf}
    StrCpy $3 2
    ${If} $ThemeModule != 0
        System::Call '::$ThemeWaitProc(w r1, w r2) i .r3'
    ${EndIf}
    ${If} $3 != 0
        !insertmacro BHMessageBox MB_OK|MB_ICONEXCLAMATION "$(BH_WaitError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_UNINSTALL_OWNER_WAIT}
        Call un.CloseTheme
        Abort
    ${EndIf}
FunctionEnd

Function un.CheckRegisteredInstall
    ; The helper repeats this check against canonical directory handles. This
    ; early check also keeps a copied/old uninstaller from offering full cleanup.
    StrCpy $RegisteredUninstall 0
    ClearErrors
    ReadRegStr $0 HKCU "${APP_REG}" "InstallLocation"
    ${If} ${Errors}
    ${OrIf} $0 == ""
        Return
    ${EndIf}
    ReadRegStr $1 HKCU "${UNINSTALL_REG}" "InstallLocation"
    ${If} ${Errors}
    ${OrIf} $1 == ""
        Return
    ${EndIf}
    GetFullPathName $2 "$INSTDIR"
    GetFullPathName $0 "$0"
    GetFullPathName $1 "$1"
    ${If} ${Errors}
        Return
    ${EndIf}
    StrCmp $0 $2 0 not_registered
    StrCmp $1 $2 0 not_registered
    StrCpy $RegisteredUninstall 1
    not_registered:
FunctionEnd

Function un.UpdateUninstallSummary
    ${If} $RemoveData == 1
        StrCpy $UninstallSummary "$(BH_RemoveAllSummary)"
        StrCpy $UninstallFinishText "$(BH_RemovedAllBody)"
    ${Else}
        StrCpy $UninstallSummary "$(BH_RemoveAppSummary)"
        StrCpy $UninstallFinishText "$(BH_RemovedAppBody)"
    ${EndIf}
FunctionEnd

Function un.RemoveDataPage
    IfSilent 0 show_options
    StrCpy $RemoveData 0
    Abort
    show_options:
    !insertmacro MUI_HEADER_TEXT "$(BH_RemoveTitle)" "$(BH_RemoveSubtitle)"
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        StrCpy $RemoveData 0
        Call un.UpdateUninstallSummary
        Abort
    ${EndIf}
    nsDialogs::SetRTL $(^RTL)
    ; Native dialog navigation follows creation order. Keep the two radios
    ; contiguous: an enabled Static between them consumes the arrow key.
    ${NSD_CreateFirstRadioButton} 0 0 100% 18u "$(BH_RemoveApp)"
    Pop $RemoveAppRadio
    ${NSD_CreateAdditionalRadioButton} 0 48u 100% 18u "$(BH_RemoveAll)"
    Pop $RemoveDataRadio
    ${NSD_CreateLabel} 12u 21u 94% 24u "$(BH_KeepDataBody)"
    Pop $0
    ; End the radio group here so Up/Down wrap between the two choices.
    ${NSD_AddStyle} $0 ${WS_GROUP}
    ${NSD_CreateLabel} 12u 69u 94% 48u "$(BH_RemoveDataBody)"
    Pop $0
    Call un.CheckRegisteredInstall
    ${If} $RegisteredUninstall == 1
        ${NSD_CreateLabel} 0 121u 100% 19u "$(BH_DataLocation)"
        Pop $0
    ${Else}
        StrCpy $RemoveData 0
        EnableWindow $RemoveDataRadio 0
        ${NSD_CreateLabel} 0 121u 100% 19u "$(BH_WrongInstallBody)"
        Pop $0
    ${EndIf}
    ${If} $RemoveData == 1
        ${NSD_Check} $RemoveDataRadio
    ${Else}
        ${NSD_Check} $RemoveAppRadio
    ${EndIf}
    Call un.ApplyTheme
    nsDialogs::Show
FunctionEnd

Function un.RemoveDataLeave
    ${NSD_GetState} $RemoveDataRadio $RemoveData
    Call un.UpdateUninstallSummary
    Call un.FreeThemeButtons
FunctionEnd

Function un.RemoveLocalData
    ; Validate again immediately before extraction/launch, not just on the page.
    Call un.CheckRegisteredInstall
    ${If} $RegisteredUninstall != 1
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_WrongInstallError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_UNREGISTERED_DATA_REMOVAL}
        Abort
    ${EndIf}
    ClearErrors
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    ${If} ${Errors}
    ${OrIf} $PLUGINSDIR == ""
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_CleanupTempError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_CLEANUP_TEMP}
        Abort
    ${EndIf}
    ; This executable and the uninstaller run outside the data being removed.
    ; INSTDIR itself may be inside the data root, so do not use it as the cwd.
    ClearErrors
    File /oname=BlockHarborDataCleanup.exe "${CLEANUP_EXE}"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_CleanupExtractError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_CLEANUP_EXTRACT}
        Abort
    ${EndIf}
    ClearErrors
    ExecWait '"$PLUGINSDIR\BlockHarborDataCleanup.exe" --remove-data --install-dir "$INSTDIR" --owner-window "$HWNDPARENT" --language "$InterfaceLanguage"' $0
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_CleanupRunError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_CLEANUP_START}
        Abort
    ${EndIf}
    ${If} $0 == 3
        ; Local full cleanup succeeded, but the authenticated remote DELETE
        ; was not confirmed. Complete application removal and disclose that
        ; outcome on the finish page; do not claim the nickname was released.
        StrCpy $UninstallFinishText "$(BH_RemoteRetainedBody)"
    ${ElseIf} $0 != 0
        ; The helper has already displayed the specific error. Do not report a
        ; successful uninstall or unregister an installation after partial work.
        DetailPrint "$(BH_CleanupFailed)"
        !insertmacro BHFailureExit ${BH_FAILURE_CLEANUP_FAILED}
        Abort
    ${EndIf}
FunctionEnd

Section "Uninstall"
    IfSilent 0 preserve_selection
    StrCpy $RemoveData 0
    preserve_selection:
    Call un.RequireOwnInstallTarget
    Call un.RequireClosed
    ${If} $RemoveData == 1
        Call un.RemoveLocalData
    ${EndIf}
    IfFileExists "$INSTDIR\BlockHarbor.exe" 0 app_removed
    ClearErrors
    Delete "$INSTDIR\BlockHarbor.exe"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "$(BH_RemoveAppError)" "/SD IDOK"
        !insertmacro BHFailureExit ${BH_FAILURE_APPLICATION_REMOVE}
        Abort
    ${EndIf}
    app_removed:
    ReadRegStr $0 HKCU "${APP_REG}" "InstallLocation"
    ${If} $0 == $INSTDIR
        ReadRegDWORD $1 HKCU "${APP_REG}" "DesktopShortcut"
        ${If} $1 == 1
            Delete "$DESKTOP\${PRODUCT_SHORTCUT}.lnk"
        ${EndIf}
        Delete "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}\${PRODUCT_SHORTCUT}.lnk"
        !insertmacro BHDeleteUninstallShortcuts
        RMDir "$SMPROGRAMS\${PRODUCT_SHORTCUT_GROUP}"
        DeleteRegKey HKCU "${UNINSTALL_REG}"
        DeleteRegKey HKCU "${APP_REG}"
    ${EndIf}
    Delete "$INSTDIR\Uninstall.exe"
    ; The helper may already have removed this folder if it was inside the data
    ; root. For application-only removal, never recurse into unrelated files.
    RMDir "$INSTDIR"
    SetErrorLevel 0
SectionEnd
