; Instalador Oficial — Rede Nordestina PDV (Inno Setup 6)
; Compilar com: iscc windows\installer.iss

#define MyAppName "Rede Nordestina PDV"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Rede Nordestina Cafeteria e Acaiteria"
#define MyAppExeName "RedeNordestinaPDV.exe"

[Setup]
AppId={{8F3D4B7A-9E2C-4A11-B6D1-202612250001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\dist_installer
OutputBaseFilename=RedeNordestina-Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
CloseApplications=yes
RestartApplications=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "brazilianportuguese"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos adicionais:"; Flags: checked
Name: "startupicon"; Description: "Iniciar automaticamente com o Windows"; GroupDescription: "Opções:"; Flags: unchecked
Name: "firewallrule"; Description: "Liberar porta 8080 no Firewall do Windows (garçons, cozinha e TV no Wi-Fi)"; GroupDescription: "Rede Local:"; Flags: checked

[Dirs]
; Dados e banco SQLite ficam separados da instalação para nunca perder vendas em atualizações
Name: "{commonappdata}\RedeNordestina"; Permissions: users-full
Name: "{commonappdata}\RedeNordestina\data"; Permissions: users-full
Name: "{commonappdata}\RedeNordestina\media"; Permissions: users-full
Name: "{commonappdata}\RedeNordestina\backups"; Permissions: users-full
Name: "{commonappdata}\RedeNordestina\logs"; Permissions: users-full
Name: "{commonappdata}\RedeNordestina\fiscal"; Permissions: users-full

[Files]
Source: "..\dist\RedeNordestinaPDV\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Desinstalar {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{commonstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startupicon

[Run]
Filename: "netsh"; Parameters: "advfirewall firewall add rule name=""Rede Nordestina PDV (8080)"" dir=in action=allow protocol=TCP localport=8080 profile=private"; Flags: runhidden waituntilterminated; Tasks: firewallrule
Filename: "{app}\{#MyAppExeName}"; Description: "Iniciar {#MyAppName} agora"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "netsh"; Parameters: "advfirewall firewall delete rule name=""Rede Nordestina PDV (8080)"""; Flags: runhidden; RunOnceId: "RemoveFirewallRule"
