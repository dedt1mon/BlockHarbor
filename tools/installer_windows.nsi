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

!define APP_REG "Software\BlockHarbor"
!define UNINSTALL_REG "Software\Microsoft\Windows\CurrentVersion\Uninstall\BlockHarbor"

Name "BlockHarbor"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\BlockHarbor"
InstallDirRegKey HKCU "${APP_REG}" "InstallLocation"
BrandingText " "
SetFont "Segoe UI" 9
Icon "${ICON_FILE}"
UninstallIcon "${ICON_FILE}"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=1049 "ProductName" "BlockHarbor"
VIAddVersionKey /LANG=1049 "FileDescription" "Установщик BlockHarbor"
VIAddVersionKey /LANG=1049 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1049 "ProductVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=1049 "LegalCopyright" "BlockHarbor"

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
Var ThemeModule
Var ThemeInitProc
Var ThemeImageProc
Var ThemeMessageProc
Var ThemeWaitProc
Var ThemeCloseProc
Var PrivacySkinDisabled
Var PrivacyUpdatesDisabled
Var PrivacySkinInitial
Var PrivacyUpdatesInitial
Var PrivacySkinCheckbox
Var PrivacyUpdatesCheckbox
Var PrivacySkinOverride
Var PrivacyUpdatesOverride
Var PrivacyTemp

!define MUI_ICON "${ICON_FILE}"
!define MUI_UNICON "${ICON_FILE}"
; Shared with the app's default dark/green appearance. High-resolution BMPs
; are generated from the existing cube geometry in the builder's temp folder.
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
!define MUI_WELCOMEPAGE_TITLE "Установка BlockHarbor"
!define MUI_WELCOMEPAGE_TEXT "Мастер установит BlockHarbor для текущего пользователя Windows и добавит его в меню «Пуск».$\r$\n$\r$\nПеред обновлением закрой Minecraft и прежний BlockHarbor. Сборки и миры хранятся в твоём профиле Windows."
!define MUI_DIRECTORYPAGE_TEXT_TOP "Выбери папку для приложения BlockHarbor. Сборки, моды и миры находятся в данных пользователя."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Запустить BlockHarbor"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchBlockHarbor
!define MUI_FINISHPAGE_TITLE "BlockHarbor установлен"
!define MUI_FINISHPAGE_TEXT_LARGE
!define MUI_FINISHPAGE_TEXT "Открой BlockHarbor через меню «Пуск» или ярлык на рабочем столе.$\r$\n$\r$\nПри первом запуске лаунчер подготовит свои компоненты. После выбора сборки и нажатия «Играть» он загрузит подходящую Java и файлы Minecraft."

!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE FreeThemeButtons
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_SHOW ApplyTheme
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
!define MUI_FINISHPAGE_TITLE "BlockHarbor удалён"
!define MUI_FINISHPAGE_TEXT "$UninstallFinishText"
!define MUI_FINISHPAGE_NOREBOOTSUPPORT
!define MUI_PAGE_CUSTOMFUNCTION_SHOW un.ApplyTheme
!define MUI_PAGE_CUSTOMFUNCTION_LEAVE un.FreeThemeButtons
!insertmacro MUI_UNPAGE_FINISH
!insertmacro MUI_LANGUAGE "Russian"

; Paint the actual native controls, including check/radio states, focus, hover
; and modal warnings. Keep exactly one explicit DLL reference. Direct function
; pointers prevent System.dll from keeping additional LoadLibrary references.
!macro BrandTheme PREFIX
Function ${PREFIX}LoadTheme
    Push $0
    InitPluginsDir
    File "/oname=$PLUGINSDIR\BlockHarborTheme.dll" "${THEME_DLL}"
    File "/oname=$PLUGINSDIR\blockharbor-header.bmp" "${HEADER_BITMAP}"
    !if "${PREFIX}" == ""
        File "/oname=$PLUGINSDIR\blockharbor-portrait.bmp" "${WELCOME_BITMAP}"
    !else
        File "/oname=$PLUGINSDIR\blockharbor-portrait.bmp" "${UNINSTALL_BITMAP}"
    !endif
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
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborWaitForExit") p .r0'
        StrCpy $ThemeWaitProc $0
        System::Call 'kernel32::GetProcAddress(p $ThemeModule, m "BlockHarborThemeShutdown") p .r0'
        StrCpy $ThemeCloseProc $0
        ${If} $ThemeInitProc == 0
        ${OrIf} $ThemeImageProc == 0
        ${OrIf} $ThemeMessageProc == 0
        ${OrIf} $ThemeWaitProc == 0
        ${OrIf} $ThemeCloseProc == 0
            System::Call 'kernel32::FreeLibrary(p $ThemeModule)'
            StrCpy $ThemeModule 0
        ${Else}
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
    !insertmacro BHMessageBox MB_YESNO|MB_ICONEXCLAMATION "Отменить установку BlockHarbor?$\r$\nНажми «Нет», чтобы вернуться к мастеру установки." "/SD IDNO IDYES confirmed"
    Abort
    confirmed:
FunctionEnd

!macro SetupLock PREFIX
Function ${PREFIX}AcquireSetupLock
    System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\BlockHarbor.Installer") p .r0 ?e'
    Pop $1
    StrCpy $SetupMutex $0
    ${If} $0 == 0
    ${OrIf} $1 == 183
        !insertmacro BHMessageBox MB_OK|MB_ICONEXCLAMATION "Установка или удаление BlockHarbor уже выполняется. Дождись завершения этого окна." "/SD IDOK"
        SetErrorLevel 2
        Call ${PREFIX}CloseTheme
        Abort
    ${EndIf}
FunctionEnd
!macroend
!insertmacro SetupLock ""
!insertmacro SetupLock "un."

!macro RequireClosed PREFIX
Function ${PREFIX}RequireClosed
    retry:
    IfFileExists "$INSTDIR\BlockHarbor.exe" 0 check_sessions
    System::Call 'kernel32::CreateFileW(w "$INSTDIR\BlockHarbor.exe", i 0x80000000, i 0, p 0, i 3, i 0, p 0) p .r0'
    ; INVALID_HANDLE_VALUE also denotes the current-process pseudo handle.
    ; CloseHandle can succeed on that value without an open file: check the
    ; pointer-sized CreateFile result before closing any real handle.
    IntPtrCmp $0 -1 busy
    System::Call 'kernel32::CloseHandle(p r0) i .r1'
    StrCmp $1 0 busy
    check_sessions:
    !if "${PREFIX}" == ""
        ; Portable releases use the same data directory. Catch their live owner
        ; handles as well, so the finish page cannot launch a competing upgrade.
        FindFirst $2 $3 "$LOCALAPPDATA\BlockHarbor\activation-*"
        loop:
        StrCmp $3 "" sessions_done
        IfFileExists "$LOCALAPPDATA\BlockHarbor\$3\.session\owner.lock" 0 next_session
        System::Call 'kernel32::CreateFileW(w "$LOCALAPPDATA\BlockHarbor\$3\.session\owner.lock", i 0x80000000, i 0, p 0, i 3, i 0, p 0) p .r0'
        IntPtrCmp $0 -1 session_busy
        System::Call 'kernel32::CloseHandle(p r0) i .r1'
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
    !insertmacro BHMessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "BlockHarbor сейчас запущен или его файл используется. Закрой лаунчер и Minecraft, затем нажми «Повторить». Если окно уже закрыто, дождись завершения фонового процесса." "/SD IDCANCEL IDRETRY retry"
    SetErrorLevel 2
    Abort
FunctionEnd
!macroend
!insertmacro RequireClosed ""
!insertmacro RequireClosed "un."

Function .onInit
    SetShellVarContext current
    SetRegView 64
    Call LoadTheme
    Call AcquireSetupLock
    StrCpy $AutoUpdate 0
    ${GetParameters} $0
    ClearErrors
    ${GetOptions} $0 "/AUTOUPDATE" $1
    ${IfNot} ${Errors}
        StrCpy $AutoUpdate 1
        SetSilent silent
        IfFileExists "$INSTDIR\BlockHarbor.exe" automatic_target_ready
        SetErrorLevel 2
        Call CloseTheme
        Abort
        automatic_target_ready:
    ${EndIf}
    StrCpy $DesktopShortcut 1
    StrCpy $PrivacySkinDisabled 0
    StrCpy $PrivacyUpdatesDisabled 0
    StrCpy $PrivacySkinOverride "null"
    StrCpy $PrivacyUpdatesOverride "null"
    ; A snapshot is written by the launcher after settings change. A legacy
    ; installation may not have one: untouched choices never overwrite its DB.
    ReadINIStr $0 "$LOCALAPPDATA\BlockHarbor\privacy-preferences.ini" "privacy" "skinSharingEnabled"
    ${If} $0 == "0"
        StrCpy $PrivacySkinDisabled 1
    ${EndIf}
    ReadINIStr $0 "$LOCALAPPDATA\BlockHarbor\privacy-preferences.ini" "privacy" "autoUpdate"
    ${If} $0 == "0"
        StrCpy $PrivacyUpdatesDisabled 1
    ${EndIf}
    StrCpy $PrivacySkinInitial $PrivacySkinDisabled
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

Function PrivacyPage
    !insertmacro MUI_HEADER_TEXT "Приватность" "Необязательные сетевые функции можно отключить."
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    ${NSD_CreateLabel} 0 0 100% 68u "При обмене общими скинами сервис BlockHarbor получает и публикует ник, изображение и модель скина. GitHub получает запросы проверки обновлений, IP-адрес и версию лаунчера.$\r$\nВход Microsoft и загрузка компонентов обращаются к выбранным службам. Сборка публикуется только по команде игрока.$\r$\nСохранённые настройки останутся прежними, если не менять выбор."
    Pop $0
    ${NSD_CreateCheckbox} 0 75u 100% 20u "Отключить обмен общими никами и скинами"
    Pop $PrivacySkinCheckbox
    ${NSD_SetState} $PrivacySkinCheckbox $PrivacySkinDisabled
    ${NSD_CreateCheckbox} 0 100u 100% 20u "Отключить автоматические проверки и обновления"
    Pop $PrivacyUpdatesCheckbox
    ${NSD_SetState} $PrivacyUpdatesCheckbox $PrivacyUpdatesDisabled
    ${NSD_CreateLink} 0 122u 100% 16u "Полная политика приватности"
    Pop $0
    ${NSD_OnClick} $0 OpenPrivacyPolicy
    Call ApplyTheme
    nsDialogs::Show
FunctionEnd

Function OpenPrivacyPolicy
    Pop $0
    ExecShell "open" "https://github.com/dedt1mon/BlockHarbor/blob/main/PRIVACY.md"
FunctionEnd

Function PrivacyLeave
    ${NSD_GetState} $PrivacySkinCheckbox $PrivacySkinDisabled
    ${NSD_GetState} $PrivacyUpdatesCheckbox $PrivacyUpdatesDisabled
    StrCpy $PrivacySkinOverride "null"
    StrCpy $PrivacyUpdatesOverride "null"
    ${If} $PrivacySkinDisabled != $PrivacySkinInitial
        IntOp $PrivacySkinOverride 1 - $PrivacySkinDisabled
    ${EndIf}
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
    CreateDirectory "$LOCALAPPDATA\BlockHarbor"
    GetTempFileName $PrivacyTemp "$LOCALAPPDATA\BlockHarbor"
    FileOpen $0 "$PrivacyTemp" w
    ${If} ${Errors}
        Goto privacy_choices_failed
    ${EndIf}
    FileWrite $0 '{$\"format$\":1,$\"skinSharingEnabled$\":$PrivacySkinOverride,$\"autoUpdate$\":$PrivacyUpdatesOverride}'
    FileClose $0
    ${If} ${Errors}
        Goto privacy_choices_failed
    ${EndIf}
    System::Call 'kernel32::MoveFileExW(w "$PrivacyTemp", w "$LOCALAPPDATA\BlockHarbor\installer-privacy.json", i 9) i .r0'
    ${If} $0 == 0
        Goto privacy_choices_failed
    ${EndIf}
    StrCpy $PrivacyTemp ""
    Return
    privacy_choices_failed:
    Delete "$PrivacyTemp"
    !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось сохранить выбор приватности. Проверь доступ к папке данных и повтори установку. Автоматический запуск BlockHarbor отменён." "/SD IDOK"
    SetErrorLevel 2
    Abort
    privacy_choices_done:
FunctionEnd

Function ShortcutPage
    !insertmacro MUI_HEADER_TEXT "Ярлыки и закрепление" "BlockHarbor появится в списке приложений меню «Пуск»."
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    ${NSD_CreateCheckbox} 0 10u 100% 16u "Создать ярлык на рабочем столе"
    Pop $DesktopCheckbox
    ${NSD_SetState} $DesktopCheckbox $DesktopShortcut
    ${NSD_CreateCheckbox} 0 39u 100% 16u "Помочь закрепить на панели задач"
    Pop $TaskbarPinCheckbox
    ${NSD_SetState} $TaskbarPinCheckbox $TaskbarPinHelp
    ${NSD_CreateCheckbox} 0 65u 100% 16u "Помочь закрепить в меню «Пуск» (начальный экран)"
    Pop $StartPinCheckbox
    ${NSD_SetState} $StartPinCheckbox $StartPinHelp
    ${NSD_CreateLabel} 0 96u 100% 35u "Если выбрать помощь, после установки появятся короткая инструкция и кнопка открытия ярлыка. Само закрепление выбирается в меню Windows."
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
    !insertmacro MUI_HEADER_TEXT "Закрепление в Windows" "BlockHarbor установлен. Выбери закрепление в меню Windows."
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        Abort
    ${EndIf}
    ${NSD_CreateLabel} 0 2u 100% 30u "Нажми клавишу Win, введи BlockHarbor и щёлкни по найденному приложению правой кнопкой мыши. Затем выбери:"
    Pop $0
    StrCpy $PinActions ""
    ${If} $TaskbarPinHelp == 1
        StrCpy $PinActions "• «Закрепить на панели задач»"
    ${EndIf}
    ${If} $StartPinHelp == 1
        ${If} $PinActions != ""
            StrCpy $PinActions "$PinActions$\r$\n$\r$\n"
        ${EndIf}
        StrCpy $PinActions "$PinActions• «Закрепить на начальном экране» — меню «Пуск»"
    ${EndIf}
    ${NSD_CreateLabel} 0 40u 100% 42u "$PinActions"
    Pop $0
    ${NSD_CreateButton} 0 88u 100% 18u "Показать ярлык BlockHarbor в Проводнике"
    Pop $0
    ${NSD_OnClick} $0 OpenInstalledShortcut
    ${NSD_CreateLabel} 0 114u 100% 26u "После закрепления вернись сюда и нажми «Далее». Этот шаг можно пропустить и завершить установку."
    Pop $0
    ; Installation is already complete. Leave only the forward route to Finish.
    GetDlgItem $0 $HWNDPARENT 2
    EnableWindow $0 0
    Call ApplyTheme
    nsDialogs::Show
FunctionEnd

Function OpenInstalledShortcut
    Pop $0
    IfFileExists "$SMPROGRAMS\BlockHarbor\BlockHarbor.lnk" 0 shortcut_missing
    ClearErrors
    ExecShell "open" "$WINDIR\explorer.exe" '/select,"$SMPROGRAMS\BlockHarbor\BlockHarbor.lnk"' SW_SHOWNORMAL
    ${IfNot} ${Errors}
        Return
    ${EndIf}
    shortcut_missing:
    !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "Не удалось показать ярлык. Нажми Win, введи BlockHarbor и выбери закрепление в контекстном меню найденного приложения." "/SD IDOK"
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
        !insertmacro BHMessageBox MB_OK|MB_ICONINFORMATION "Установка завершена. Открой BlockHarbor обычным щелчком по ярлыку в меню «Пуск», чтобы игра работала с твоим Steam." "/SD IDOK"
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

Section "BlockHarbor" SEC_APP
    SectionIn RO
    Call RequireClosed
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    File /oname=BlockHarbor.exe "${LAUNCHER_EXE}"
    ClearErrors
    CreateDirectory "$INSTDIR"
    StrCpy $PendingFile "$INSTDIR\BlockHarbor.pending.exe"
    CopyFiles /SILENT "$PLUGINSDIR\BlockHarbor.exe" "$PendingFile"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось записать приложение в выбранную папку. Проверь свободное место и доступ к папке, затем повтори установку." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    commit:
    ; Same-volume replacement keeps the old executable intact if Windows refuses.
    System::Call 'kernel32::MoveFileExW(w "$PendingFile", w "$INSTDIR\BlockHarbor.exe", i 9) i .r0'
    ${If} $0 == 0
        !insertmacro BHMessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "Не удалось обновить файл BlockHarbor. Закрой запущенное приложение и проверь доступ к папке установки." "/SD IDCANCEL IDRETRY commit"
        SetErrorLevel 2
        Abort
    ${EndIf}
    StrCpy $PendingFile ""
    ClearErrors
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось создать программу удаления. Повтори установку в доступную для записи папку." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}

    SetOutPath "$INSTDIR"
    ClearErrors
    ${If} $AutoUpdate != 1
        ReadRegDWORD $4 HKCU "${APP_REG}" "DesktopShortcut"
        ClearErrors
        CreateDirectory "$SMPROGRAMS\BlockHarbor"
        CreateShortcut "$SMPROGRAMS\BlockHarbor\BlockHarbor.lnk" "$INSTDIR\BlockHarbor.exe" "" "$INSTDIR\BlockHarbor.exe" 0
        CreateShortcut "$SMPROGRAMS\BlockHarbor\Удалить BlockHarbor.lnk" "$INSTDIR\Uninstall.exe" "" "$INSTDIR\Uninstall.exe" 0
        ${If} $DesktopShortcut == 1
            CreateShortcut "$DESKTOP\BlockHarbor.lnk" "$INSTDIR\BlockHarbor.exe" "" "$INSTDIR\BlockHarbor.exe" 0
        ${Else}
            ${If} $4 == 1
                Delete "$DESKTOP\BlockHarbor.lnk"
            ${EndIf}
        ${EndIf}
        WriteRegDWORD HKCU "${APP_REG}" "DesktopShortcut" $DesktopShortcut
    ${EndIf}

    WriteRegStr HKCU "${APP_REG}" "InstallLocation" "$INSTDIR"
    WriteRegDWORD HKCU "${APP_REG}" "UninstallWaitProtocol" 1
    WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayName" "BlockHarbor"
    WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_REG}" "Publisher" "BlockHarbor"
    WriteRegStr HKCU "${UNINSTALL_REG}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_REG}" "DisplayIcon" '"$INSTDIR\BlockHarbor.exe",0'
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
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось завершить создание ярлыков или регистрацию приложения. Повтори установку под своей учётной записью Windows." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    SetErrorLevel 0
SectionEnd

Function un.onInit
    SetShellVarContext current
    SetRegView 64
    Call un.LoadTheme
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
        !insertmacro BHMessageBox MB_OK|MB_ICONEXCLAMATION "BlockHarbor ещё не завершил работу или Windows не разрешила проверить его завершение. Удаление не начато. Закрой лаунчер и Minecraft, затем открой программу удаления снова." "/SD IDOK"
        SetErrorLevel 2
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
        StrCpy $UninstallSummary "Удаляются BlockHarbor и ВСЕ локальные данные из %LOCALAPPDATA%\BlockHarbor. Отменить удаление нельзя.$\r$\nКлючи общих скинов в Windows тоже будут удалены.$\r$\nБез связи с сервисом или прежнего ключа общая запись может остаться."
        StrCpy $UninstallFinishText "Приложение, ярлыки, локальные данные и ключи общих скинов BlockHarbor удалены.$\r$\n$\r$\nТвои учётные записи Microsoft и Steam сохранены."
    ${Else}
        StrCpy $UninstallSummary "Будут удалены приложение BlockHarbor и его ярлыки. Сборки, миры, настройки и остальные данные останутся в %LOCALAPPDATA%\BlockHarbor."
        StrCpy $UninstallFinishText "Приложение BlockHarbor и его ярлыки удалены.$\r$\n$\r$\nСборки, миры, настройки и загруженные компоненты сохранены в %LOCALAPPDATA%\BlockHarbor. Они будут доступны после повторной установки."
    ${EndIf}
FunctionEnd

Function un.RemoveDataPage
    IfSilent 0 show_options
    StrCpy $RemoveData 0
    Abort
    show_options:
    !insertmacro MUI_HEADER_TEXT "Удаление BlockHarbor" "Выбери, что удалить. По умолчанию данные сохраняются."
    nsDialogs::Create 1018
    Pop $0
    ${If} $0 == error
        StrCpy $RemoveData 0
        Call un.UpdateUninstallSummary
        Abort
    ${EndIf}
    ; Native dialog navigation follows creation order. Keep the two radios
    ; contiguous: an enabled Static between them consumes the arrow key.
    ${NSD_CreateFirstRadioButton} 0 0 100% 18u "Удалить только приложение"
    Pop $RemoveAppRadio
    ${NSD_CreateAdditionalRadioButton} 0 48u 100% 18u "Удалить приложение и все локальные данные"
    Pop $RemoveDataRadio
    ${NSD_CreateLabel} 12u 21u 94% 24u "Сборки, миры, настройки и загруженные компоненты останутся на компьютере."
    Pop $0
    ; End the radio group here so Up/Down wrap between the two choices.
    ${NSD_AddStyle} $0 ${WS_GROUP}
    ${NSD_CreateLabel} 12u 69u 94% 48u "Безвозвратно: сборки, миры, резервные копии, скриншоты, скины, настройки, компоненты и локальные данные входа.$\r$\nКлючи общих скинов в Windows тоже будут удалены.$\r$\nБез связи с сервисом или прежнего ключа общая запись может остаться."
    Pop $0
    Call un.CheckRegisteredInstall
    ${If} $RegisteredUninstall == 1
        ${NSD_CreateLabel} 0 121u 100% 19u "Папка данных: %LOCALAPPDATA%\BlockHarbor.$\r$\nУчётные записи Microsoft и Steam сохранятся."
        Pop $0
    ${Else}
        StrCpy $RemoveData 0
        EnableWindow $RemoveDataRadio 0
        ${NSD_CreateLabel} 0 121u 100% 19u "Полная очистка недоступна: эта папка не совпадает с зарегистрированной установкой BlockHarbor."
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
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Удаление остановлено: папка приложения не совпадает с текущей зарегистрированной установкой. Запусти удаление BlockHarbor через «Параметры → Приложения» Windows." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ClearErrors
    InitPluginsDir
    SetOutPath "$PLUGINSDIR"
    ${If} ${Errors}
    ${OrIf} $PLUGINSDIR == ""
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось подготовить временную папку для очистки данных. Удаление остановлено. Проверь свободное место и доступ к временной папке Windows." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ; This executable and the uninstaller run outside the data being removed.
    ; INSTDIR itself may be inside the data root, so do not use it as the cwd.
    ClearErrors
    File /oname=BlockHarborDataCleanup.exe "${CLEANUP_EXE}"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось извлечь компонент очистки данных. Удаление остановлено. Проверь свободное место и повтори попытку." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ClearErrors
    ExecWait '"$PLUGINSDIR\BlockHarborDataCleanup.exe" --remove-data --install-dir "$INSTDIR" --owner-window "$HWNDPARENT"' $0
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось запустить компонент очистки данных. Удаление остановлено; ярлыки и регистрация приложения сохранены." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    ${If} $0 == 3
        ; Local full cleanup succeeded, but the authenticated remote DELETE
        ; was not confirmed. Complete application removal and disclose that
        ; outcome on the finish page; do not claim the nickname was released.
        StrCpy $UninstallFinishText "Приложение, локальные данные и ключи общих скинов в Windows удалены.$\r$\n$\r$\nУдаление общей записи на сервере не подтверждено: сервис недоступен или нет прежнего ключа. Ник может оставаться занят для общего скина.$\r$\n$\r$\nУчётные записи Microsoft и Steam сохранены."
    ${ElseIf} $0 != 0
        ; The helper has already displayed the specific error. Do not report a
        ; successful uninstall or unregister an installation after partial work.
        DetailPrint "Очистка данных не завершена. Удаление остановлено; ярлыки и регистрация приложения сохранены."
        SetErrorLevel 2
        Abort
    ${EndIf}
FunctionEnd

Section "Uninstall"
    IfSilent 0 preserve_selection
    StrCpy $RemoveData 0
    preserve_selection:
    Call un.RequireClosed
    ${If} $RemoveData == 1
        Call un.RemoveLocalData
    ${EndIf}
    IfFileExists "$INSTDIR\BlockHarbor.exe" 0 app_removed
    ClearErrors
    Delete "$INSTDIR\BlockHarbor.exe"
    ${If} ${Errors}
        !insertmacro BHMessageBox MB_OK|MB_ICONSTOP "Не удалось удалить файл BlockHarbor. Закрой приложение и повтори удаление." "/SD IDOK"
        SetErrorLevel 2
        Abort
    ${EndIf}
    app_removed:
    ReadRegStr $0 HKCU "${APP_REG}" "InstallLocation"
    ${If} $0 == $INSTDIR
        ReadRegDWORD $1 HKCU "${APP_REG}" "DesktopShortcut"
        ${If} $1 == 1
            Delete "$DESKTOP\BlockHarbor.lnk"
        ${EndIf}
        Delete "$SMPROGRAMS\BlockHarbor\BlockHarbor.lnk"
        Delete "$SMPROGRAMS\BlockHarbor\Удалить BlockHarbor.lnk"
        RMDir "$SMPROGRAMS\BlockHarbor"
        DeleteRegKey HKCU "${UNINSTALL_REG}"
        DeleteRegKey HKCU "${APP_REG}"
    ${EndIf}
    Delete "$INSTDIR\Uninstall.exe"
    ; The helper may already have removed this folder if it was inside the data
    ; root. For application-only removal, never recurse into unrelated files.
    RMDir "$INSTDIR"
    SetErrorLevel 0
SectionEnd
