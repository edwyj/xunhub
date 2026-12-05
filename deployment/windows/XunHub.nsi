Unicode True
RequestExecutionLevel user
ManifestDPIAware True
SetCompressor zlib

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"
!include "WinVer.nsh"
!include "nsDialogs.nsh"
!include "x64.nsh"
!include "${BYTECODE_CLEANUP}"
!include "${INSTALL_GUARD}"

!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\XunHub"
!define START_MENU "$SMPROGRAMS\XunHub"
!define WEBVIEW2_KEY "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "XunHub ${APP_VERSION}"
OutFile "${SETUP_FILE}"
InstallDir "$LOCALAPPDATA\Programs\XunHub"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "XunHub"
VIAddVersionKey /LANG=2052 "FileDescription" "XunHub Windows 安装程序"
VIAddVersionKey /LANG=2052 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "XunHub contributors"

!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_FINISHPAGE_RUN "$INSTDIR\XunHub.exe"
!define MUI_FINISHPAGE_RUN_TEXT "打开 XunHub"
!insertmacro MUI_PAGE_DIRECTORY
Page custom ShortcutsPageCreate ShortcutsPageLeave
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
UninstPage custom un.DataPageCreate un.DataPageLeave
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Var NoIntegration
Var CreateDesktopShortcut
Var CreateStartMenuShortcut
Var DesktopShortcutCheckbox
Var StartMenuShortcutCheckbox
Var DeleteUserData
Var DataCheckbox
Var DataCheckboxLabel

Function .onInit
  ${IfNot} ${AtLeastWin10}
  ${OrIfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "XunHub 需要 64 位 Windows 10 或更高版本。" /SD IDOK
    Abort
  ${EndIf}
  StrCpy $CreateDesktopShortcut 1
  StrCpy $CreateStartMenuShortcut 1
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/NOINTEGRATION" $1
  ${IfNot} ${Errors}
    StrCpy $NoIntegration 1
  ${EndIf}
FunctionEnd

Function un.onInit
  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/NOINTEGRATION" $1
  ${IfNot} ${Errors}
    StrCpy $NoIntegration 1
  ${EndIf}
  ; Silent uninstall keeps user data unless /DELETEUSERDATA is passed explicitly.
  ClearErrors
  ${GetOptions} $0 "/DELETEUSERDATA" $1
  ${IfNot} ${Errors}
    StrCpy $DeleteUserData 1
  ${EndIf}
FunctionEnd

Function ShortcutsPageCreate
  ${If} $NoIntegration == 1
    Abort
  ${EndIf}
  !insertmacro MUI_HEADER_TEXT "选择快捷方式" "选择安装完成后在哪里创建 XunHub 的入口。"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateCheckbox} 0 0u 100% 12u "创建桌面快捷方式"
  Pop $DesktopShortcutCheckbox
  ${NSD_SetState} $DesktopShortcutCheckbox $CreateDesktopShortcut
  ${NSD_CreateCheckbox} 0 20u 100% 12u "创建开始菜单快捷方式"
  Pop $StartMenuShortcutCheckbox
  ${NSD_SetState} $StartMenuShortcutCheckbox $CreateStartMenuShortcut
  ${NSD_CreateLabel} 0 44u 100% 36u "快捷方式指向 $INSTDIR\XunHub.exe；卸载时会一并移除。"
  Pop $0
  nsDialogs::Show
FunctionEnd

Function ShortcutsPageLeave
  ${NSD_GetState} $DesktopShortcutCheckbox $CreateDesktopShortcut
  ${NSD_GetState} $StartMenuShortcutCheckbox $CreateStartMenuShortcut
FunctionEnd

Function un.DataPageCreate
  !insertmacro MUI_HEADER_TEXT "本机数据" "卸载会删除 XunHub 程序和快捷方式，个人数据可以单独保留。"
  nsDialogs::Create 1018
  Pop $0
  ${If} $0 == error
    Abort
  ${EndIf}
  ${NSD_CreateCheckbox} 0 0u 100% 12u "同时删除本机的个人数据与配置"
  Pop $DataCheckbox
  ${NSD_SetState} $DataCheckbox $DeleteUserData
  ${NSD_CreateLabel} 0 24u 100% 52u "包括消息记录、摘要、账号接入和界面设置，位于 $LOCALAPPDATA\XunHub。删除后无法恢复。$\r$\n不勾选时会保留这些数据，重新安装后可以继续使用。"
  Pop $DataCheckboxLabel
  nsDialogs::Show
FunctionEnd

Function un.DataPageLeave
  ${NSD_GetState} $DataCheckbox $DeleteUserData
FunctionEnd

Function .onVerifyInstDir
  IfFileExists "$INSTDIR\XunHub.install" okay
  ; A finished uninstall removes the marker but can leave bytecode caches behind.
  ; The generated guard walks every existing entry and accepts the directory
  ; only when it consists solely of bundle directories plus __pycache__ folders
  ; holding .pyc/.pyo files. Any unrelated file or directory aborts here, before
  ; SetOutPath/File/CleanupBytecodeCaches can overwrite or delete anything.
  ; This marker-specific check only covers directories left by an uninstall.
  ; The reparse-point check in the install and uninstall sections below covers
  ; new installs and upgrades of a marked installation as well.
  Call VerifyLegacyCacheOnly
  okay:
FunctionEnd

; VerifyNoReparsePoints sets $R8 before aborting so only the reparse-point
; failure shows this message; other failures keep their own diagnostics.
Function .onInstFailed
  ${If} $R8 == 1
    MessageBox MB_ICONSTOP "安装目录里存在目录联接或符号链接，或无法确认实际位置，为避免改写安装目录以外的文件已停止，未删除任何文件；请手动移走该链接后重试。" /SD IDOK
  ${EndIf}
FunctionEnd

Function un.onUninstFailed
  ${If} $R8 == 1
    MessageBox MB_ICONSTOP "安装目录里存在目录联接或符号链接，或无法确认实际位置，为避免改写安装目录以外的文件已停止，未删除任何文件；请手动移走该链接后重试。" /SD IDOK
  ${EndIf}
FunctionEnd

!macro VerifyFileIsIdle relativePath
  ${If} ${FileExists} "$INSTDIR\${relativePath}"
    ClearErrors
    FileOpen $0 "$INSTDIR\${relativePath}" a
    ${If} ${Errors}
      MessageBox MB_ICONSTOP "XunHub 正在运行，或安装文件被占用。请从系统托盘退出 XunHub 后重试。" /SD IDOK
      SetErrorLevel 2
      Abort
    ${EndIf}
    FileClose $0
  ${EndIf}
!macroend

Function WebView2Version
  SetRegView 32
  ReadRegStr $2 HKCU "${WEBVIEW2_KEY}" "pv"
  ${If} $2 == ""
  ${OrIf} $2 == "0.0.0.0"
    ReadRegStr $2 HKLM "${WEBVIEW2_KEY}" "pv"
  ${EndIf}
FunctionEnd

Function EnsureWebView2
  Call WebView2Version
  ${If} $2 != ""
  ${AndIf} $2 != "0.0.0.0"
    Return
  ${EndIf}
  ${If} $NoIntegration == 1
    SetErrorLevel 3
    Abort
  ${EndIf}

  IfSilent webview2_start
  MessageBox MB_OKCANCEL|MB_ICONINFORMATION "XunHub 需要 Microsoft Edge WebView2 运行时。继续后，Microsoft 安装程序会联网安装这个组件。" IDOK webview2_start
  SetErrorLevel 3
  Abort

  webview2_start:
  InitPluginsDir
  File /oname=$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe "${WEBVIEW2_SETUP}"
  ExecWait '"$PLUGINSDIR\MicrosoftEdgeWebview2Setup.exe" /silent /install' $1
  Call WebView2Version
  ${If} $2 == ""
  ${OrIf} $2 == "0.0.0.0"
    MessageBox MB_ICONSTOP "未能安装 Microsoft Edge WebView2 运行时。请检查网络，或从微软官方下载 Evergreen WebView2 运行时后重试。" /SD IDOK
    SetErrorLevel 3
    Abort
  ${EndIf}
FunctionEnd

Section "XunHub"
  ; Runs first, before .onVerifyInstDir and its legacy content walk, so a
  ; reparse point is reported as such with error level 4 instead of being
  ; caught later as an unexpected directory entry.
  Call VerifyNoReparsePoints
  Call .onVerifyInstDir
  !insertmacro VerifyFileIsIdle "XunHub.exe"
  !insertmacro VerifyFileIsIdle "runtime\python\python.exe"
  !insertmacro VerifyFileIsIdle "runtime\llama\llama-server.exe"
  Call EnsureWebView2
  SetOutPath "$INSTDIR"
  SetOverwrite on
  ; Clear bytecode left by a previous install before extracting the bundle.
  !insertmacro CleanupBytecodeCaches
  File /r /x "*.gguf" "${BUNDLE_DIR}\*"

  ; GGUF is already quantized. Store it without a second compression pass.
  SetOutPath "$INSTDIR\models"
  SetCompress off
  File "${BUNDLE_DIR}\models\Qwen3.5-2B-Q4_K_M.gguf"
  SetCompress auto

  SetOutPath "$INSTDIR"
  SetShellVarContext current
  ${If} $NoIntegration != 1
    ; Installs from before the message-source dialog added a separate settings entry.
    Delete "${START_MENU}\XunHub 设置.lnk"
    Delete "$INSTDIR\XunHub.isolated"
  ${Else}
    ; An isolated install must not create or remove host shortcuts. The marker
    ; lets its uninstaller leave the host's integration alone as well.
    FileOpen $0 "$INSTDIR\XunHub.isolated" w
    ${IfNot} ${Errors}
      FileWrite $0 "isolated"
      FileClose $0
    ${EndIf}
  ${EndIf}
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  ${If} $NoIntegration != 1
    ${If} $CreateStartMenuShortcut == 1
      CreateDirectory "${START_MENU}"
      CreateShortcut "${START_MENU}\XunHub.lnk" "$INSTDIR\XunHub.exe"
    ${EndIf}
    ${If} $CreateDesktopShortcut == 1
      CreateShortcut "$DESKTOP\XunHub.lnk" "$INSTDIR\XunHub.exe"
    ${EndIf}
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "XunHub"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\XunHub.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "EstimatedSize" ${INSTALLED_SIZE_KIB}
  ${EndIf}
SectionEnd

Section "Uninstall"
  ; Runs first: when the path is unsafe, do not open files to uninstall, do not
  ; clear caches, and do not remove the registration. The uninstall section
  ; cannot call plain functions, hence the un. variant.
  Call un.VerifyNoReparsePoints
  !insertmacro VerifyFileIsIdle "XunHub.exe"
  !insertmacro VerifyFileIsIdle "runtime\python\python.exe"
  !insertmacro VerifyFileIsIdle "runtime\llama\llama-server.exe"
  ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
  ${If} $NoIntegration != 1
  ${AndIf} $0 == $INSTDIR
  ${AndIfNot} ${FileExists} "$INSTDIR\XunHub.isolated"
    SetShellVarContext current
    Delete "${START_MENU}\XunHub.lnk"
    Delete "${START_MENU}\XunHub 设置.lnk"
    RMDir "${START_MENU}"
    Delete "$DESKTOP\XunHub.lnk"
    DeleteRegKey HKCU "${UNINSTALL_KEY}"
  ${EndIf}

  ; Delete packaged files plus application-generated bytecode caches.
  ; User profiles remain in place unless the user explicitly chose to remove
  ; them on the uninstall page (or passed /DELETEUSERDATA for a silent run).
  !insertmacro CleanupBytecodeCaches
  !include "${UNINSTALL_MANIFEST}"
  Delete "$INSTDIR\XunHub.isolated"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"

  ${If} $DeleteUserData == 1
    ClearErrors
    ${un.GetFileAttributes} "$LOCALAPPDATA\XunHub" "REPARSE_POINT" $6
    ${If} ${Errors}
      ; The profile directory does not exist; nothing to delete.
    ${ElseIf} $6 == "1"
      MessageBox MB_ICONINFORMATION "检测到 $LOCALAPPDATA\XunHub 是目录联接或符号链接。为避免删除链接指向的其他位置，已跳过个人数据删除。" /SD IDOK
    ${Else}
      RMDir /r "$LOCALAPPDATA\XunHub"
      ClearErrors
      ${un.GetFileAttributes} "$LOCALAPPDATA\XunHub" "DIRECTORY" $6
      ${If} $6 == "1"
        MessageBox MB_ICONINFORMATION "部分个人数据未能删除（可能仍被其他程序占用）：$LOCALAPPDATA\XunHub。请关闭 XunHub 相关进程后手动删除。" /SD IDOK
      ${EndIf}
    ${EndIf}
  ${EndIf}
SectionEnd
