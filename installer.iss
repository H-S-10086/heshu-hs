; 合枢 HS - Inno Setup 安装脚本
; 品牌：显示名 / Publisher / URL 使用「合枢 HS」与 H-S-10086；
; 3.0 起 PC 端彻底改名：exe、安装目录、AppId 全部换新；
; 安装开始时自动检测并静默卸载旧版（C盘清理大师），再安装新版。
; 安装界面：简体中文（默认）+ English，任务与提示走 [CustomMessages] 双语。

#define MyAppName "合枢 HS"
#define MyAppVersion "3.0.0"
#define MyAppPublisher "H-S-10086"
#define MyAppURL "https://github.com/H-S-10086/heshu-hs"
#define MyAppExeName "合枢HS.exe"

; 简体中文语言包探测（Inno Setup 官方包不附带 ChineseSimplified.isl，属社区翻译）。
; 三级回落，避免在缺少该文件的机器上直接编译失败：
;   1) 编译器 Languages 目录里的简体中文
;   2) 仓库内随源码分发的 installer/Languages/ChineseSimplified.isl
;   3) 都没有时只保留英文，并给出编译期提示
#define ZhISL AddBackslash(CompilerPath) + "Languages\ChineseSimplified.isl"
#define ZhISLRepo AddBackslash(SourcePath) + "installer\Languages\ChineseSimplified.isl"
#if FileExists(ZhISL)
  #define ZhMessages "compiler:Languages\ChineseSimplified.isl"
#elif FileExists(ZhISLRepo)
  #define ZhMessages "installer\Languages\ChineseSimplified.isl"
#endif

[Setup]
; 新产品标识：PC 端改名后不再复用旧 AppId；旧版由 InitializeSetup 自动卸载。
AppId={{9F2C4E6A-7B1D-4C3E-A5F8-2D6B9E0C1A73}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
AppCopyright=Copyright (C) 2026 H-S-10086. Licensed under Apache-2.0.
; 安装目录与 exe 名统一为新品牌；旧目录由旧版卸载器清理。
DefaultDirName={autopf}\合枢HS
DefaultGroupName={#MyAppName}
; 升级时不沿用旧开始菜单目录名，改用新品牌名
UsePreviousGroup=no
DisableProgramGroupPage=yes
LicenseFile=LICENSE
OutputDir=installer_output
OutputBaseFilename=合枢HS_安装包
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64
ArchitecturesAllowed=x64
; 程序启动即通过 UAC 获取管理员权限（合枢HS.spec 已设置 uac_admin）。
; 安装器同样要求 admin：老版本是 HKLM/Program Files 机器级安装，
; 改为 lowest 会装到当前用户目录，无法原地升级并产生双份安装。
PrivilegesRequired=admin
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
DisableDirPage=no
DisableReadyPage=no

[Languages]
; 安装界面默认简体中文，保留英文以便国际用户选择
#if Defined(ZhMessages)
Name: "chinesesimplified"; MessagesFile: "{#ZhMessages}"
#else
#pragma message "未找到 ChineseSimplified.isl，安装界面将只有英文。把该文件放到 installer\\Languages\\ 即可恢复中文。"
#endif
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
; 任务与提示的双语文案，运行时按当前语言取 {cm:Key}
#if Defined(ZhMessages)
chinesesimplified.CreateDesktopIcon=创建桌面快捷方式
chinesesimplified.AdditionalIcons=附加选项：
chinesesimplified.LaunchApp=立即启动 合枢 HS
chinesesimplified.UninstallKeepData=卸载不会删除你的配置、历史与清理备份（%LOCALAPPDATA%\HeShuHS、%USERPROFILE%\CleanMasterBackup）。详见安装目录下的 README 与 PRIVACY.md。
#endif
english.CreateDesktopIcon=Create a desktop shortcut
english.AdditionalIcons=Additional options:
english.LaunchApp=Launch HeShu HS now
english.UninstallKeepData=Uninstall keeps your config, history and cleanup backups (%LOCALAPPDATA%\HeShuHS). See README and PRIVACY.md in the install folder.

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\合枢HS\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; 官方包必须带 APK；开发构建（io.heshu.hs.dev）不冒充官方包，允许不带 APK 做烟测
#if FileExists(AddBackslash(SourcePath) + "android\合枢HS.apk")
Source: "android\合枢HS.apk"; DestDir: "{app}"; DestName: "合枢HS.apk"; Flags: ignoreversion
#endif
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "PRIVACY.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "TRADEMARK.md"; DestDir: "{app}"; Flags: ignoreversion

; 旧品牌留下的快捷方式、程序与 APK：装新版时顺手清掉，避免出现两个入口/两份安装包
[InstallDelete]
Type: files; Name: "{commondesktop}\C盘清理大师.lnk"
Type: filesandordirs; Name: "{commonprograms}\C盘清理大师"
Type: files; Name: "{app}\CleanMasterLink.apk"
Type: files; Name: "{autopf}\C盘清理大师\C盘清理大师.exe"
Type: files; Name: "{autopf}\C盘清理大师\合枢HS.apk"
Type: files; Name: "{autopf}\C盘清理大师\CleanMasterLink.apk"

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载{#MyAppName}"; Filename: "{uninstallexe}"
Name: "{group}\使用说明"; Filename: "{app}\README.md"
Name: "{group}\隐私政策"; Filename: "{app}\PRIVACY.md"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; 右键菜单「发送到手机」由程序在设置里安装；卸载时整棵删除，避免残留死链。
; dontcreatekey：安装阶段不创建，只在卸载阶段按 uninsdeletekey 清理（若存在）。
Root: HKCU; Subkey: "Software\Classes\*\shell\HeShuSendToPhone"; \
    Flags: dontcreatekey uninsdeletekey

[Run]
; 防火墙放行：只针对本程序，TCP/UDP 入站都需要（8080 传输 + 47777 自动发现）。
; 先删同名旧规则再添加，覆盖升级时自动更新程序路径。
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""合枢HS 局域网互传"""; Flags: runhidden waituntilterminated
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""合枢HS 局域网互传"" dir=in action=allow program=""{app}\{#MyAppExeName}"" enable=yes profile=any"; Flags: runhidden waituntilterminated
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""合枢HS 局域网互传"""; Flags: runhidden waituntilterminated

[UninstallDelete]
; E3 按已知清单删除，不再整目录删除：避免误删用户放在安装目录里的自定义文件。
; %LOCALAPPDATA%\HeShuHS、%USERPROFILE%\CleanMasterBackup 与计划任务
; 「合枢HS-自动清理」的保留/清理方式见 README「升级与兼容性」与 PRIVACY.md。
Type: files; Name: "{app}\{#MyAppExeName}"
Type: filesandordirs; Name: "{app}\_internal"
Type: files; Name: "{app}\合枢HS.apk"
Type: files; Name: "{app}\rules\builtin_apps.json"
Type: filesandordirs; Name: "{app}\rules"
Type: files; Name: "{app}\README.md"
Type: files; Name: "{app}\LICENSE"
Type: files; Name: "{app}\PRIVACY.md"
Type: files; Name: "{app}\TRADEMARK.md"

[Code]
{ 3.0 起 PC 端改名：安装前自动卸载旧品牌版本，避免出现两份安装。 }
function RemoveLegacyInstall(): Boolean;
var
  UninstallString: String;
  UninstallExe: String;
  ResultCode: Integer;
  Key: String;
begin
  Result := True;
  Key := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{B5C7E8A2-1F3D-4E6B-9C2A-7D8E1F3B5C7A}_is1';
  if not (RegQueryStringValue(HKLM64, Key, 'UninstallString', UninstallString)
          or RegQueryStringValue(HKLM32, Key, 'UninstallString', UninstallString)
          or RegQueryStringValue(HKCU, Key, 'UninstallString', UninstallString)) then
    Exit;

  UninstallExe := RemoveQuotes(UninstallString);
  if not FileExists(UninstallExe) then
    Exit;

  { 先结束旧进程，避免卸载器因文件占用失败；失败不影响后续 }
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM "C盘清理大师.exe"',
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  if not Exec(UninstallExe, '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART',
              '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := False;
end;

procedure DeleteLegacyTask();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\schtasks.exe'),
       '/Delete /TN "C盘清理大师-自动清理" /F',
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

function InitializeSetup(): Boolean;
begin
  Result := True;
  if not RemoveLegacyInstall() then
  begin
    if not WizardSilent then
      MsgBox('检测到旧版卸载程序无法自动运行，请先手动卸载旧版「C盘清理大师」后再安装。',
             mbError, MB_OK);
  end;
  DeleteLegacyTask();
end;

{ 卸载完成后提示：数据目录不在安装目录内，不会被自动删除 }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
  begin
    { 静默卸载不弹窗，避免阻塞批量部署 }
    if not UninstallSilent then
      MsgBox(ExpandConstant('{cm:UninstallKeepData}'), mbInformation, MB_OK);
  end;
end;
