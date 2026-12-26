# PCBSim.app (macOS)

App para uso interno: abre-se com duplo clique, sem venv nem Terminal.

## Descarregar do GitHub

O workflow `dmg` (`.github/workflows/dmg.yml`) constrói a app num Mac Apple Silicon
do GitHub Actions e põe o `.dmg` numa Release:

- **Release `mais-recente`** (aparece em "Releases" na página do repositório): corre-se à mão em
  Actions → dmg → Run workflow; cada corrida substitui a anterior.
- **Release `v<versão>`**: ao fazer push de uma tag igual à versão do
  `pyproject.toml` (ex.: `git tag v0.0.1 && git push origin v0.0.1`).
- Num PR que mexa no empacotamento, no patch do QEMU ou no `app_mac.py`, o `.dmg`
  fica só como artefacto da corrida (30 dias), sem Release.

O QEMU com o patch fica em cache no GitHub; só se recompila quando o patch, a versão
do QEMU da Espressif ou a imagem do runner mudam.

Instalar a partir da Release (o `.dmg` fica em `~/Downloads`):

```sh
hdiutil attach ~/Downloads/PCBSim-*.dmg
```

```sh
rm -rf /Applications/PCBSim.app && ditto --noqtn "/Volumes/PCBSim "*/PCBSim.app /Applications/PCBSim.app && hdiutil detach "/Volumes/PCBSim "*
```

```sh
xattr -dr com.apple.quarantine /Applications/PCBSim.app && open /Applications/PCBSim.app
```

O `--noqtn` e o `xattr` tiram a marca de quarentena que o Safari põe no .dmg. Sem
eles, o macOS segura a app antes de ela correr qualquer código (só tem assinatura
ad hoc): fica a saltar na Dock, não abre janela e não escreve nada em
`~/Library/Logs/pcbsim/pcbsim.log`.

Se a app já foi aberta com a quarentena (por exemplo, arrastada no Finder e aberta
com duplo clique), tirar a quarentena depois não chega. No macOS 27.2.1 o bloqueio
ficou preso ao caminho `/Applications/PCBSim.app`: o processo ficava parado no
`_dyld_start`, a 0 % de CPU, mesmo com uma cópia nova e sem quarentena nesse sítio,
e os mesmos ficheiros arrancavam noutra pasta, com o mesmo nome. Nesse caso,
instala-a na pasta Aplicações do utilizador e apaga a de `/Applications`:

```sh
pkill -x PCBSim
```

```sh
mkdir -p ~/Applications && ditto --noqtn "/Volumes/PCBSim "*/PCBSim.app ~/Applications/PCBSim.app && open ~/Applications/PCBSim.app
```

```sh
rm -rf /Applications/PCBSim.app
```

Por confirmar: se reiniciar o Mac limpa o bloqueio de `/Applications/PCBSim.app`.

Num .dmg anterior a 5 dez 2026, o `xattr` dá `Permission denied` no arduino-cli e
nos modelos do ngspice (vinham só de leitura) e deixa-os em quarentena, bloqueados
quando forem usados; aí tira-a com `sudo`:

```sh
sudo xattr -dr com.apple.quarantine /Applications/PCBSim.app
```

O .dmg traz estes passos no `LEIA-ME antes de abrir.txt`, ao lado da app.

## Construir no Mac

Na pasta do repositório:

```sh
empacotar/mac/construir.sh ~/Downloads/PCB_SIM
```

Dá `PCBSim.app` e `PCBSim-<versão>.dmg` (Apple Silicon) nessa pasta. Sem pasta, a
saída vai para `dist/` dentro do repositório; fora de `~/Documents` é melhor, por
causa do iCloud. Precisa de `uv`, das Xcode Command Line Tools, do `arduino-cli`, da `libngspice` (`brew install libngspice`) e
do QEMU com o patch já compilado (`pcbsim instalar-qemu --compilar`). Demora cerca
de um minuto. Pode correr-se com o venv do pcbsim ativo: o Python que vai para
dentro da app é sempre o do uv.

## Instalar

Só depois de o `construir.sh` acabar em `Pronto: …` (substitui a versão que
estiver em Aplicações):

```sh
rm -rf /Applications/PCBSim.app && mv ~/Downloads/PCB_SIM/PCBSim.app /Applications/ && open /Applications/PCBSim.app
```

O `.dmg` serve para instalar noutro Mac: abre-se e arrasta-se a app para
Aplicações (ver "Assinatura" abaixo). Depois de um `git pull` que mude o patch do
QEMU, recompila-o (`pcbsim instalar-qemu --compilar`) e repete a construção e a
instalação.

### Ligar a app ao Claude Desktop (MCP)

A app traz o servidor MCP (`pcbsim mcp`) dentro, mas não mexe sozinha no Claude
Desktop. No Início, em **IA (Claude Desktop)**, o botão **Ligar ao Claude Desktop**
escreve a entrada `pcbsim` em
`~/Library/Application Support/Claude/claude_desktop_config.json` com o Python da
app (`…/PCBSim.app/Contents/Resources/python/bin/python3 -m pcbsim mcp`). O resto da
configuração fica igual, e antes de escrever guarda uma cópia ao lado
(`….antes-do-pcbsim` da primeira vez e `….<data-hora>` de cada vez). Depois, fecha
o Claude Desktop (⌘Q) e volta a abri-lo. O Início mostra se o Claude Desktop já usa
esta app, outro pcbsim (por exemplo o do venv) ou um Python que já não existe. Se a
app estiver a correr numa cópia temporária do macOS (App Translocation, quando é aberta
fora de Aplicações com quarentena), o botão recusa: move-a para Aplicações primeiro.

## O que vai dentro e o que fica fora

| Dentro do .app | Fora (descarregado na primeira vez, partilhado com o pcbsim da linha de comandos) |
|---|---|
| Python 3.14 (python-build-standalone) | Toolchain e plataforma ESP32 do PlatformIO (`~/.platformio`, ~2,5 GB) |
| pcbsim, pywebview, PlatformIO (o programa) | Core esp32 do arduino-cli (`~/Library/Arduino15`); a app instala-o sozinha se faltar |
| QEMU da Espressif com o patch do pcbsim e as bibliotecas do Homebrew | Modelos 3D (`~/.pcbsim/modelos3d`) e os do KiCad instalado |
| arduino-cli | KiCad (opcional: sem ele usa-se o leitor próprio) |
| ngspice como biblioteca (`libngspice`, com os modelos XSPICE), carregado no mesmo processo | |

A toolchain fica fora porque é enorme, muda com a versão da placa e o PlatformIO
e o arduino-cli já a gerem sozinhos.

## Como funciona

- `Contents/MacOS/PCBSim` é um lançador em C (`empacotar/mac/lancador.c`) que
  carrega o Python do .app e corre `pcbsim.app_mac`.
- `src/pcbsim/app_mac.py`: recebe o `.pcb_sim` do Finder e abre a janela única
  (`src/pcbsim/janela.py`) no Preparar desse projeto; sem ficheiro, no Início (lista
  de projetos, ver `docs/app-projetos.md`). Um `.pcb_sim` aberto no Finder com a
  janela aberta abre-se nela. A compilação corre quando se carrega em **Simular**, com
  a saída no Monitor série da janela; um projeto que não abre volta ao Início com o
  erro. Tudo o que o pcbsim escreve fica em `~/Library/Logs/pcbsim/pcbsim.log`.
- O `Info.plist` regista a extensão `.pcb_sim` (duplo clique abre a app; também
  se pode arrastar uma pasta de projeto para o ícone).

## Assinatura

Só ad hoc (sem conta de programador da Apple). No Mac onde foi construída abre
logo. Noutro Mac, depois de copiar do .dmg, o macOS bloqueia-a da primeira vez:
Definições do Sistema → Privacidade e segurança → "Abrir mesmo assim", ou
`xattr -dr com.apple.quarantine /Applications/PCBSim.app`.
