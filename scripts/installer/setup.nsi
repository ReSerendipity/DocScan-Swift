; DocScan-Swift 桌面版 NSIS 当前用户安装器（多卷数据）
; 编译：makensis /DAPP_VERSION=... /DSRC_DIR=... /DOUT_DIR=... /DSRC_DATA_DIR=... /DSRC_SHELL=... /DSRC_7Z=... /DSRC_7ZDLL=... /DAPP_ICON=... /DAPP_SIZE_KB=... setup.nsi
; 必须用 UTF-8 BOM 保存（含中文 DetailPrint / MessageBox）。
Unicode true
SetCompressor lzma
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "StrFunc.nsh"
; CLI 全局命令：PATH 增删需要字符串搜索/替换。安装段与卸载段分别 Using，
; 卸载函数必须单独写 UnStrStr / UnStrRep，不能与安装版混用（NSIS 编译错误）。
${Using:StrFunc} StrStrAdv
${Using:StrFunc} UnStrStrAdv
${Using:StrFunc} UnStrRep

!define APP_NAME "DocScan-Swift"
!define APP_DISPLAY_NAME "DocScan-Swift 文档识别工作台"
!define APP_EXE "DocScan-Swift.exe"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\DocScan-Swift"
!define APP_REG_KEY "Software\DocScan-Swift"
!define USER_DATA_DIR "$LOCALAPPDATA\DocScan-Swift"
!define DATA_PREFIX "DocScan-Swift-Data.7z"

!ifndef APP_VERSION
  !define APP_VERSION "0.1.0"
!endif
!ifndef OUT_DIR
  !define OUT_DIR "."
!endif
!ifndef SRC_DIR
  !define SRC_DIR "..\..\dist\desktop-staging"
!endif
!ifndef SRC_DATA_DIR
  !error "缺少 -DSRC_DATA_DIR=<DocScan-Swift-Data.7z.001..NNN 所在目录>"
!endif
!ifndef SRC_SHELL
  !error "缺少 -DSRC_SHELL=<DocScan-Swift.exe 路径>"
!endif
!ifndef SRC_7Z
  !error "缺少 -DSRC_7Z=<7z.exe 路径>"
!endif
!ifndef SRC_7ZDLL
  !error "缺少 -DSRC_7ZDLL=<7z.dll 路径>"
!endif
!ifndef APP_ICON
  !define APP_ICON "..\..\desktop\src-tauri\icons\icon.ico"
!endif
!ifndef APP_SIZE_KB
  !define APP_SIZE_KB 0
!endif

Name "${APP_DISPLAY_NAME}"
OutFile "${OUT_DIR}\${APP_NAME}-Setup-v${APP_VERSION}.exe"
InstallDir "$LOCALAPPDATA\Programs\${APP_NAME}"
InstallDirRegKey HKCU "${APP_REG_KEY}" "InstallDir"
RequestExecutionLevel user
CRCCheck on
BrandingText "${APP_NAME}"

Var StartMenuFolder
Var KEEP_DATA
Var SRCDATA

; ---------- CLI 全局命令：把 $INSTDIR 追加到当前用户 PATH（幂等）----------
Function AddToUserPath
  Push $0
  Push $1
  Push $2
  Push $3
  ReadRegStr $1 HKCU "Environment" "Path"
  ${StrStrAdv} $2 "$1" "$INSTDIR" ">" ">" 1 0 0
  ${If} $2 == ""
    ${If} $1 == ""
      StrCpy $1 "$INSTDIR"
    ${Else}
      StrCpy $3 "$1" 1 -1
      ${If} $3 == ";"
        StrCpy $1 "$1$INSTDIR"
      ${Else}
        StrCpy $1 "$1;$INSTDIR"
      ${EndIf}
    ${EndIf}
    WriteRegExpandStr HKCU "Environment" "Path" "$1"
    SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
    DetailPrint "已将 CLI 命令目录加入当前用户 PATH: $INSTDIR"
  ${Else}
    DetailPrint "CLI 命令目录已在当前用户 PATH 中，跳过"
  ${EndIf}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; ---------- 卸载：从当前用户 PATH 精确移除 $INSTDIR 条目 ----------
Function un.RemoveFromUserPath
  Push $0
  Push $1
  Push $2
  Push $3
  ReadRegStr $1 HKCU "Environment" "Path"
  ${UnStrStrAdv} $2 "$1" "$INSTDIR" ">" ">" 1 0 0
  ${IfNot} $2 == ""
    ${UnStrRep} $1 "$1" ";$INSTDIR" ""
    ${UnStrRep} $1 "$1" "$INSTDIR;" ""
    ${UnStrRep} $1 "$1" "$INSTDIR" ""
    ${UnStrRep} $1 "$1" ";;" ";"
    ${UnStrRep} $1 "$1" ";;" ";"
    StrCpy $3 "$1" 1
    ${If} $3 == ";"
      StrCpy $1 "$1" "" 1
    ${EndIf}
    StrCpy $3 "$1" 1 -1
    ${If} $3 == ";"
      StrCpy $1 "$1" -1
    ${EndIf}
    WriteRegExpandStr HKCU "Environment" "Path" "$1"
    SendMessage ${HWND_BROADCAST} ${WM_WININICHANGE} 0 "STR:Environment" /TIMEOUT=5000
    DetailPrint "已从当前用户 PATH 移除 CLI 命令目录: $INSTDIR"
  ${EndIf}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

; ---------- 终止运行中的壳与 Python 子进程 ----------
!macro KillRunning
  DetailPrint "检测到 ${APP_NAME} 可能正在运行，正在终止..."
  nsExec::ExecToLog 'taskkill /f /im ${APP_EXE} /T'
  Pop $0
  Sleep 1500
!macroend

; ---------- MUI 页面 ----------
!define MUI_ABORTWARNING
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${SRC_DIR}\app\LICENSE"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_STARTMENU "Application" $StartMenuFolder
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_EXE}"
!define MUI_FINISHPAGE_RUN_TEXT "立即运行 ${APP_DISPLAY_NAME}"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

; ---------- 安装 ----------
Section "${APP_DISPLAY_NAME}" SEC_APP
  !insertmacro KillRunning

  ; 多卷数据必须与 Setup 同目录分发：先找同目录，再找 data 子目录。
  StrCpy $SRCDATA "$EXEDIR\${DATA_PREFIX}.001"
  ${IfNot} ${FileExists} "$SRCDATA"
    StrCpy $SRCDATA "$EXEDIR\data\${DATA_PREFIX}.001"
  ${EndIf}
  ${IfNot} ${FileExists} "$SRCDATA"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "缺少数据卷 ${DATA_PREFIX}.001。$\r$\n请把 Setup 与 DocScan-Swift-Data.7z.001..NNN 放在同一目录后再运行。"
    ${EndIf}
    Abort
  ${EndIf}

  InitPluginsDir
  SetOutPath "$PLUGINSDIR"
  File /oname=7z.exe "${SRC_7Z}"
  File /oname=7z.dll "${SRC_7ZDLL}"

  CreateDirectory "$INSTDIR"
  DetailPrint "正在解压应用与 Paddle GPU 运行时（约 5 GB，视磁盘速度约需 3-8 分钟）..."
  ExecWait '"$PLUGINSDIR\7z.exe" x "$SRCDATA" -o"$INSTDIR" -y -bso0 -bsp0' $0
  ${If} $0 != 0
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "数据解压失败（7z 错误码 $0）。请检查磁盘空间与数据卷完整性（SHA256SUMS）。"
    ${EndIf}
    Abort
  ${EndIf}

  ; 壳 exe（数据卷只含 app/，不含壳）
  SetOutPath "$INSTDIR"
  File /oname=${APP_EXE} "${SRC_SHELL}"
  ${IfNot} ${FileExists} "$INSTDIR\${APP_EXE}"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "安装异常：未找到 ${APP_EXE}。"
    ${EndIf}
    Abort
  ${EndIf}
  ; ---------- CLI 全局命令：内嵌 shim + 注册当前用户 PATH ----------
  ; shim 放在安装根目录（PATH 加入的是这一层），运行时定位 app\runtime\python.exe
  SetOutPath "$INSTDIR"
  File "docscan.cmd"
  Call AddToUserPath

  ${IfNot} ${FileExists} "$INSTDIR\app\scripts\desktop_launch.py"
    ${IfNot} ${Silent}
      MessageBox MB_ICONSTOP "安装异常：缺少 app\scripts\desktop_launch.py，数据卷可能不完整。"
    ${EndIf}
    Abort
  ${EndIf}

  ; 用户数据目录（模型/数据/日志）安装期创建，覆盖安装保留
  CreateDirectory "${USER_DATA_DIR}"
  CreateDirectory "${USER_DATA_DIR}\models"
  CreateDirectory "${USER_DATA_DIR}\models\PaddleOCR-VL-1.6"
  CreateDirectory "${USER_DATA_DIR}\models\PP-DocLayoutV2"
  CreateDirectory "${USER_DATA_DIR}\data"
  CreateDirectory "${USER_DATA_DIR}\logs"

  ; 快捷方式（桌面 + 开始菜单）
  !insertmacro MUI_STARTMENU_WRITE_BEGIN Application
    CreateDirectory "$SMPROGRAMS\$StartMenuFolder"
    CreateShortcut "$SMPROGRAMS\$StartMenuFolder\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"
    ; CLI 快捷方式：打开命令行窗口并运行 shim，方便发现全局命令
    CreateShortcut "$SMPROGRAMS\$StartMenuFolder\DocScan CLI.lnk" "$SYSDIR\cmd.exe" '/k "$INSTDIR\docscan.cmd" --help'
  !insertmacro MUI_STARTMENU_WRITE_END
  CreateShortcut "$DESKTOP\${APP_DISPLAY_NAME}.lnk" "$INSTDIR\${APP_EXE}"

  ; HKCU 注册
  WriteRegStr HKCU "${APP_REG_KEY}" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "${APP_DISPLAY_NAME}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "ReSerendipity"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\${APP_EXE}"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "EstimatedSize" "${APP_SIZE_KB}"

  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; ---------- 自更新七步的第 7 步：装完自动重启 ----------
  ; 更新器下载单一完整包后以 `/S /RELAUNCH` 启动本安装器；普通安装不带标志，不受影响。
  ${StrStrAdv} $0 "$CMDLINE" "/RELAUNCH" ">" ">" 1 0 0
  ${If} $0 != ""
    DetailPrint "更新安装完成，正在重新启动 ${APP_NAME}…"
    Exec '"$INSTDIR\${APP_EXE}"'
  ${EndIf}
SectionEnd

; ---------- 版本信息 ----------
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey "ProductName" "${APP_DISPLAY_NAME}"
VIAddVersionKey "ProductVersion" "${APP_VERSION}"
VIAddVersionKey "FileDescription" "${APP_DISPLAY_NAME} 安装程序"
VIAddVersionKey "FileVersion" "${APP_VERSION}"
VIAddVersionKey "CompanyName" "ReSerendipity"
VIAddVersionKey "LegalCopyright" "Copyright (C) 2026 ReSerendipity"

; ---------- 卸载 ----------
Section "Uninstall"
  !insertmacro KillRunning

  Delete "$DESKTOP\${APP_DISPLAY_NAME}.lnk"
  !insertmacro MUI_STARTMENU_GETFOLDER Application $StartMenuFolder
  Delete "$SMPROGRAMS\$StartMenuFolder\${APP_DISPLAY_NAME}.lnk"
  Delete "$SMPROGRAMS\$StartMenuFolder\DocScan CLI.lnk"
  RMDir "$SMPROGRAMS\$StartMenuFolder"

  ; CLI 全局命令：从当前用户 PATH 精确移除安装目录
  Call un.RemoveFromUserPath
  Delete "$INSTDIR\docscan.cmd"

  DeleteRegKey HKCU "${APP_REG_KEY}"
  DeleteRegKey HKCU "${UNINST_KEY}"

  ; 保留用户数据：静默卸载默认保留（/SD IDYES），交互卸载默认答「是」
  StrCpy $KEEP_DATA "1"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON1 \
    "是否保留用户数据（模型权重、数据与日志）？$\r$\n选择「是」保留，选择「否」一并删除 ${USER_DATA_DIR}。" \
    /SD IDYES IDYES docscan_keep_data
  StrCpy $KEEP_DATA "0"
  docscan_keep_data:

  ; 只删程序：app/ 代码与 runtime、壳 exe、卸载器
  RMDir /r "$INSTDIR\app"
  Delete "$INSTDIR\${APP_EXE}"
  Delete "$INSTDIR\uninstall.exe"
  RMDir /r "$INSTDIR"
  StrCpy $R0 0
  ${DoWhile} ${FileExists} "$INSTDIR\${APP_EXE}"
    IntOp $R0 $R0 + 1
    ${If} $R0 >= 15
      ${Break}
    ${EndIf}
    Sleep 1000
    Delete "$INSTDIR\${APP_EXE}"
  ${Loop}

  ${If} $KEEP_DATA == "0"
    DetailPrint "按用户选择删除用户数据：${USER_DATA_DIR}"
    RMDir /r "${USER_DATA_DIR}"
  ${Else}
    DetailPrint "已保留用户数据：${USER_DATA_DIR}"
  ${EndIf}

  ; 兜底：卸载器退出后延迟清理仍被句柄占用的安装目录
  nsExec::Exec 'cmd /c ping -n 4 127.0.0.1 >nul & rd /s /q "$INSTDIR"'
  Pop $0
SectionEnd
