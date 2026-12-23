; 调试工具 v1.1.15 安装包脚本（Inno Setup 6）
; 与原版 v1.1.9 安装程序保持一致的 AppId、安装目录、快捷方式与卸载项名称（当前构建版本 v1.1.15）。
; 用法：ISCC.exe scripts\installer.iss   产物：dist\UltimateToolWeb-Setup.exe

#define MyAppName "调试工具"
#ifndef MyAppVersion
  #define MyAppVersion "1.1.15"
#endif
#define MyAppPublisher "ooohhhxxx"
#define MyAppURL "https://ooohhhxxx.github.io/tool-site-web/"
#define MyAppExeName "UltimateToolWeb.exe"
#define MyAppId "{{C7E91A24-3B58-4D16-9F02-8A6D5E4B1C33}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoProductName=调试工具
VersionInfoDescription=调试工具 安装程序
VersionInfoCompany={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\UltimateToolWeb
DefaultGroupName=调试工具
UsePreviousGroup=no
AllowNoIcons=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesInstallIn64BitMode=x64
OutputDir=..\dist
OutputBaseFilename=UltimateToolWeb-Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName=调试工具
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimp"; MessagesFile: "installer\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式(&D)"; GroupDescription: "附加任务："; Flags: checkedonce

[Files]
Source: "..\dist\UltimateToolWeb\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\调试工具"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{group}\卸载"; Filename: "{uninstallexe}"
Name: "{autodesktop}\调试工具"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "运行 调试工具(&R)"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent
; 静默升级（/SILENT）：安装完成后自动启动应用（/RELAUNCH 在 Inno Setup 6.0.5 中不可用）
Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Flags: nowait; Check: IsSilentInstall

[Code]
function IsSilentInstall(): Boolean;
begin
  Result := WizardSilent;
end;

// 升级旧版时清理旧的开始菜单组（旧版名为「调试工具 桌面版」），只保留「调试工具」
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    DelTree(ExpandConstant('{userprograms}\调试工具 桌面版'), True, True, True);
end;
