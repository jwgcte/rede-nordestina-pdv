# Rede Nordestina PDV — Cafeteria • Açaiteria

Sistema local-first completo de **Mesas, Comandas por Código de Barras, App Garçom, Cozinha (KDS), Frente de Caixa, Clientes & Fiado, Cardápio Digital QR, Estoque & Ficha Técnica, Relatórios Contábeis (Excel/CSV/ZIP), TV Corporativa (SSE) e Fila Fiscal NFC-e**, empacotado com instalador tradicional para Windows (`RedeNordestina-Setup.exe`).

## Como gerar o instalador `RedeNordestina-Setup.exe` (2 opções)

### Opção 1 — Automático pela nuvem (ideal se você está no celular)
1. Suba esta pasta para um repositório no **GitHub**.
2. A cada push na branch `main` (ou clicando em **Actions → Build Windows Installer → Run workflow**), o GitHub Actions (`windows-latest`):
   - roda todos os testes (`pytest`),
   - gera o ícone `assets\app.ico`,
   - empacota o executável com **PyInstaller (`--onedir`)**,
   - compila o instalador **`RedeNordestina-Setup.exe`** com **Inno Setup 6**.
3. Baixe o arquivo em **Artifacts → `RedeNordestina-Windows-Installer`**.

### Opção 2 — Em qualquer PC com Windows 10/11
1. Instale **Python 3.12** (marque *Add Python to PATH*) e **Inno Setup 6** (`winget install JRSoftware.InnoSetup`).
2. Abra o PowerShell dentro desta pasta e execute:
   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\windows\build_windows.ps1
   ```
3. O instalador ficará pronto em:
   `dist_installer\RedeNordestina-Setup.exe`

## Onde os dados ficam salvos no Windows
- **Programa:** `C:\Program Files\Rede Nordestina PDV\`
- **Dados, banco SQLite, fotos, mídias da TV, XMLs fiscais, logs e backups:** `C:\ProgramData\RedeNordestina\`

Assim, **atualizar ou reinstalar o programa nunca apaga suas vendas ou cadastros**.

## Acessos iniciais (altere após instalar!)
| Usuário | Senha | Perfil |
|---|---|---|
| `admin` | `admin123` | Administrador (acesso total) |
| `caixa1` | `123` | Frente de Caixa |
| `garcom1` | `123` | Garçom |
| `cozinha1` | `123` | Cozinha / Copa (KDS) |

## Acesso na rede Wi-Fi local
Ao abrir o **Rede Nordestina PDV**, o endereço da rede local aparece no rodapé do menu lateral (ex.: `192.168.1.100:8080`):
- **Garçom (celular):** `http://IP:8080/garcom`
- **Cozinha (tablet/monitor):** `http://IP:8080/cozinha`
- **Cardápio QR (clientes na mesa):** `http://IP:8080/cardapio?mesa=1`
- **TV Corporativa:** `http://IP:8080/tv?tela=salao`
- **Central de Comando da TV:** `http://IP:8080/tv-comando`
- **Configuração da Comanda:** `http://IP:8080/comanda-config`

## Rodar em modo desenvolvimento
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python desktop_launcher.py
```

## Testes automatizados
```bash
pytest -v
```
