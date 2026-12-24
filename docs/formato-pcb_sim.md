# Formato `.pcb_sim` (versão 1)

Um `.pcb_sim` é o projeto de simulação do pcbsim: diz que placa simular, com que
firmware, e o que está ligado aos conectores. É texto [TOML](https://toml.io), para
poder ser escrito pela IA, editado na janela do pcbsim ou à mão, e lido de volta
por qualquer um deles.

```sh
pcbsim criar pasta_do_projeto          # escreve ~/Documents/pcbsim-placas/<id>/<id>.pcb_sim (-o para outro sítio)
pcbsim validar projeto.pcb_sim         # mostra o ambiente que dá, sem simular
pcbsim simular projeto.pcb_sim         # abre a janela e corre
pcbsim simular pasta_do_projeto        # usa o .pcb_sim da pasta, se houver só um
```

Na janela, **Editar** (painel dos periféricos) abre o editor das entradas e saídas;
**Guardar e aplicar** escreve o ficheiro e muda a simulação sem reiniciar o
firmware. **Abrir…** (no topo) troca de projeto.

## Exemplo

Há ficheiros completos nos exemplos: [`blink.pcb_sim`](../examples/blink/blink.pcb_sim),
[`estacao.pcb_sim`](../examples/estacao/estacao.pcb_sim) (ecrã e sensor I2C) e
[`reles-4-canais.pcb_sim`](../examples/reles-4-canais/reles-4-canais.pcb_sim).

```toml
formato = "pcb_sim"
versao = 1
nome = "reles-4-canais"
notas = "Texto livre (opcional)."

[placa]
esquematico = "reles-4-canais.kicad_sch"   # caminhos relativos a este ficheiro
pcb = "reles-4-canais.kicad_pcb"
ligacoes = "cobre"                         # "cobre" (como vai ser fabricada) ou "esquema"

[firmware]
pasta = "firmware"                         # pasta com o platformio.ini
env = "esp32dev"                           # opcional: ambiente do PlatformIO
flash = ""                                 # opcional: imagem de flash já pronta
# Também pode ser a pasta de um sketch do Arduino (X/X.ino): o pcbsim compila-o com o
# arduino-cli para .pcbsim/arduino, e o "env" passa a ser o FQBN (por omissão, o da
# família do MCU; no ESP32-S3 com o USB CDC on boot ligado, e o Serial sai pelo USB-Serial-JTAG simulado. Com um QEMU sem esse patch, o pcbsim desliga o CDC e o Serial vai para a UART0).

[[externo]]
id = "USB1"
tipo = "fonte"
conector = "USB1.11"
nome = "USB-C"
ligado = true
origem = "auto"

[externo.parametros]
tensao_v = 5.0
corrente_max_a = 1.0

[[externo]]
id = "BOTAO1"
tipo = "botao"
conector = "J5.2"
nome = "Botão de reset externo"
ativo = "baixo"
ligado = true
origem = "manual"

[externo.parametros]
premido = false
```

Uma `pasta` ou uma `flash` que não existem são um **erro**: o pcbsim não corre outro
firmware nem simula a placa sem firmware sem o dizer. Sem a tabela `[firmware]`, procura-o
em `firmware/`, na pasta do projeto e nas pastas dentro dela.

Com o projeto aberto no **Preparar**, o pcbsim volta a ler o `.pcb_sim`, o esquemático e a
PCB quando mudam no disco (gravados no KiCad ou pela IA). A simular só avisa: a versão nova
entra ao voltar ao Preparar ou ao **Reiniciar**.

## `[[externo]]`: o que está ligado aos conectores

Sem nenhum `[[externo]]`, o pcbsim usa o que encontra sozinho na placa. Com eles:

* cada entrada com o `id` de um periférico encontrado **altera-o**, e com
  `ligado = false` **retira-o** da simulação (fica no ficheiro para se poder repor);
* um `id` que o pcbsim não encontrou **acrescenta** um periférico no pino `conector`;
* periféricos encontrados que não estão no ficheiro (ex.: a placa mudou) entram no
  fim e aparecem marcados como novos;
* a **ordem** no ficheiro é a ordem no painel da janela.

| Campo | Para quê |
|---|---|
| `id` | Identificador único. Para os encontrados é a referência (`J1`, `USB1`, `J3.2`). |
| `tipo` | `fonte`, `bateria`, `carga` (num relé), `led`, `sinal` (saída), `botao`, `interruptor`, `entrada`, `analogico`, `ecra`, `sensor`, `can`, `pre_carga` (estes dois só no ESP32-S3). |
| `predefinicao` | Opcional: o `id` de uma ficha do catálogo de periféricos (ver abaixo). O tipo e os parâmetros vêm da ficha. |
| `conector` | Onde liga: um pino (`J3.2`) ou, para a carga de um relé e para o ecrã/sensor I2C, o conector (`J1`). |
| `gpio` | Opcional. Sem ele, o GPIO vem das pistas da placa. Se for diferente do que as pistas dão, a simulação usa-o, mas fica um aviso. |
| `ativo` | Opcional: `alto` ou `baixo`. Sem ele, vem do circuito (botões e interruptores: `baixo`, isto é, ligam a GND). |
| `nome` | Texto que aparece na janela. |
| `ligado` | `false` retira-o da simulação. |
| `origem` | `auto` (encontrado pelo pcbsim) ou `manual` (acrescentado). Só informativo. |

`[externo.parametros]` conforme o tipo:

| Tipo | Parâmetros |
|---|---|
| `fonte`, `bateria` | `tensao_v`, `corrente_max_a`. A tensão entra no modelo elétrico (reguladores, relés, LEDs). |
| `bateria` | também `capacidade_mah` (1000), `carga_pct` (100, ao arrancar) e `resistencia_ohm` (0,15, resistência interna). A tensão segue a curva de uma célula de lítio, escalada pela `tensao_v` nominal. |
| `led` | `cor` (`vermelho`, `verde`, `azul`, `amarelo`, `laranja`, `branco`). |
| `carga` | `rele` (o relé que a comanda), `carga` (texto: o que está ligado). |
| `botao`, `interruptor` | `premido` (estado ao arrancar). |
| `entrada` | `nivel` (0 ou 1 ao arrancar), `tensao_v` (tensão do nível alto; por omissão a do MCU, ou a da alimentação da placa quando o divisor não chega a 1 com a do MCU, e então o pcbsim avisa que a supôs). |
| `analogico` | `tensao_v` (tensão ao arrancar), `tensao_max_v` (máximo do cursor, 3,3 por omissão). |
| `ecra` | `endereco` (0x3C por omissão); `sda`/`scl` (pinos, se o nome do pino ou da net não disser SDA/SCL). |
| `sensor` | `endereco` (0x44), `temperatura_c`, `humidade` (%), `sda`/`scl`. |
| `can` | `periodicos`: mensagens que o nó envia, `["100#01@50"]` (ID e dados em hexadecimal, período em ms; um ID de 29 bits leva um `x` antes: `x1ABCDEF0#01@100`). Uma mensagem mal escrita é um erro e não se envia. Só no ESP32-S3. |
| `pre_carga` | Sistema de tração (ver abaixo). Só no ESP32-S3. |

### Fichas do catálogo (`predefinicao`)

Para não repetir os mesmos valores em cada projeto, um `[[externo]]` pode usar uma
ficha do catálogo de periféricos: uma fonte de bancada de 24 V / 3 A, uma porta
USB, uma célula 18650, um OLED SSD1306 em 0x3D... O tipo e os parâmetros vêm da
ficha; os `parametros` do `[[externo]]` sobrepõem-se aos dela.

```toml
[[externo]]
id = "ALIM"
tipo = "fonte"
conector = "J1.1"
predefinicao = "fonte-bancada-24v"

[externo.parametros]
tensao_v = 23.5   # opcional: o resto vem da ficha
```

Ao guardar, o pcbsim só escreve o que é diferente da ficha, por isso mudar uma
ficha muda todos os projetos que a usam e não a alteraram. Com uma ficha que não
existe, o `[[externo]]` fica com o `tipo` e os valores por omissão desse tipo (sem
`tipo`, sai da simulação) e a validação dá erro.

O catálogo junta as fichas do pcbsim (`src/pcbsim/biblioteca/perifericos/`), as do
utilizador (`~/.pcbsim/biblioteca/perifericos/`) e as do projeto
(`<pasta do .pcb_sim>/pcbsim-biblioteca/perifericos/`); com o mesmo `id`, a do
projeto ganha à do utilizador e esta à do pcbsim. Ver o catálogo: `pcbsim
perifericos [pasta]`, o botão **+ Do catálogo** no editor da janela ou a ferramenta
MCP `listar_perifericos`. Formato das fichas em
`src/pcbsim/biblioteca/perifericos/LEIA-ME.md`.

As entradas chegam ao firmware (GPIO_IN, interrupções e ADC) com o QEMU do pcbsim
(`pcbsim instalar-qemu --compilar`). Um `analogico` tem de estar num GPIO com ADC
(32-39 no ADC1; 0, 2, 4, 12-15, 25-27 no ADC2, que não funciona com o Wi-Fi):
noutro pino, `pcbsim validar` dá erro.

O `ecra` é um OLED SSD1306 de 128x64 e o `sensor` um SHT3x (temperatura e
humidade), ambos no I2C. O pcbsim procura no conector os pinos SDA e SCL e segue as
pistas até ao ESP32: se algum não chegar a um GPIO, o módulo não responde no
firmware (como na placa real) e a validação dá erro. Avisa também se faltarem os
pull-ups na placa. Há um ecrã e um sensor no máximo por simulação.

```toml
[[externo]]
id = "OLED1"
tipo = "ecra"
conector = "J4"

[externo.parametros]
endereco = 0x3C
```

```toml
[[externo]]
id = "J3.1"
tipo = "analogico"
conector = "J3.1"
nome = "Potenciómetro (cursor)"

[externo.parametros]
tensao_v = 1.65
tensao_max_v = 3.3
```

## Pré-carga: ADC isolado, CAN e sistema de tração (ESP32-S3)

Para placas de pré-carga de carros elétricos, o QEMU do pcbsim tem, no ESP32-S3:

* um **AMC131M03** no GP-SPI2 (FSPI). O pcbsim encontra-o na placa sozinho
  (periférico `adc_isolado`, na placa): o pino /DRDY e, em cada canal, a net medida
  (até a um conector) e o ganho do divisor, calculado com as resistências do cobre
  e a entrada de 250 kΩ do ADC;
* um **nó CAN** no barramento do TWAI (`tipo = "can"`), que faz de resto do carro.

O `tipo = "pre_carga"` junta o acumulador, os relés fora da placa e o condensador do
inversor. As bobinas são comandadas pelas saídas low-side da placa e só fecham com o
SDC acima de `sdc_min_v`; os contactos auxiliares vão para as entradas da placa; o
condensador carrega pela resistência de pré-carga que está no cobre entre
`entrada_pre` e `veiculo` (ou `r_pre_ohm`). O ADC isolado mede `acumulador` e
`veiculo` (contra o TS− do acumulador: com o AIR− aberto lê-se 0 V).

Com a libngspice, tudo isto está no mesmo circuito da placa: o acumulador, os contactos
dos relés, o condensador do inversor e as bobinas ligam aos nós dos conectores, por isso
a carga passa pela resistência e pelo fusível da placa e o ADC mede a tensão que chega aos
pinos dele. Sem o TS− conhecido fica o modelo simples (a carga por uma exponencial).

```toml
[[externo]]
id = "CAN"
tipo = "can"
conector = "J1.8"

[externo.parametros]
periodicos = ["100#00@50"]

[[externo]]
id = "TS"
tipo = "pre_carga"
conector = "J7.1"

[externo.parametros]
acumulador_v = 600.0
c_uf = 200.0              # condensador do inversor
acumulador = "J5.1"       # TS+ do acumulador (canal do ADC isolado)
veiculo = "J8.1"          # lado do veículo do AIR+
entrada_pre = "J7.1"      # saída do relé de pré-carga
sdc = "J1.4"              # analógico com a tensão do SDC (alimenta as bobinas)
saida_pre = "J1.6"        # saídas low-side que comandam as bobinas
saida_air_mais = "J1.5"
saida_air_menos = "J1.10"
aux_pre = "J1.13"         # entradas dos contactos auxiliares (1 = fechado)
aux_air_mais = "J1.12"
aux_air_menos = "J1.7"
# opcionais: t_fecho_ms (20), t_abertura_ms (8), descarga_s (2), sdc_min_v (8),
# r_bobina_ohm (1000, suposto), l_bobina_mh (0), acumulador_menos = "J6.1" (TS−; por omissão a referência do ADC isolado),
# falhas: f2_aberto = true, colados = ["pre"], nao_fecham = ["air_mais"], aux_partidos = ["air_menos"]
```

Sem janela, as falhas e o CAN mudam-se com `--entrada`: `CAN=100#01@1` (o comando
passa a RUN ao fim de 1 s), `CAN=desligado@3` (fio do CAN cortado), `TS=f2_aberto=1@2`,
`TS=colados=pre@2`, `TS=acumulador_v=400@2`. Na janela, o cartão do nó CAN deixa
editar as mensagens e o do sistema de tração liga e desliga as falhas.

## `[[peca]]`: fichas de peças que não estão na biblioteca

Mesmo formato das fichas da biblioteca (`src/pcbsim/biblioteca/LEIA-ME.md`). As
fichas do `.pcb_sim` ganham a todas as outras, por isso a IA só tem de escrever as
peças que o `pcbsim validar` diz que não reconhece.

```toml
[[peca]]
id = "rele-24v"
tipo = "rele"
reconhecer.valor = ["^G5LE-1-24"]
pinos = { bobina_a = ["1"], bobina_b = ["2"], com = ["COM"], no = ["NO"], nc = ["NC"] }
eletrico = { v_bobina_v = 24.0, r_bobina_ohm = 1440, operar = 0.75 }
```

## Como o `pcbsim criar` preenche o ficheiro

* Cada pino de conector que chega a um GPIO entra uma vez por net (os outros pinos
  da mesma net são o mesmo sinal); os pinos da UART0 (a porta série da janela) e as
  linhas de dados do USB ficam de fora.
* A direção vem do código do firmware, quando o pcbsim o encontra: um pino que o
  firmware lê fica `entrada`, um `analogRead` fica `analogico`; os outros ficam
  `sinal` (saída). Ver o que o firmware faz com cada GPIO: ferramenta MCP
  `pinos_firmware`.
* Com várias entradas de alimentação, ficam ligadas a de tensão mais alta e as que
  alimentam o que ela não alimenta (24 V para os relés e 5 V à parte para o MCU); as
  outras ficam com `ligado = false`, para se ligarem na janela.

A validação pelo MCP (`validar_pcb_sim`, `escrever_pcb_sim`, `ler_pcb_sim`) junta
"pontos a rever": não impedem a simulação, mas dizem onde o ficheiro provavelmente
não descreve a bancada (um pino com a direção ao contrário do firmware, duas fontes
ligadas, o mesmo sinal duas vezes, o nó CAN ou o sistema de tração em falta numa
placa com CAN ou ADC isolado, campos e parâmetros que o pcbsim não conhece).

## Regras

* Os caminhos são relativos à pasta do `.pcb_sim`; ao **Guardar como…** noutra
  pasta, são recalculados.
* A simulação usa sempre as ligações do cobre (`ligacoes = "cobre"`): o ficheiro diz
  o que está fora da placa, nunca muda as pistas.
* Sem `pcb =` (e com `ligacoes = "cobre"`, que é o valor por omissão), o pcbsim usa a
  `.kicad_pcb` que está ao lado do esquemático e dá um aviso para a escrever no ficheiro.
  Se não houver nenhuma, é um **erro**: as ligações viriam do esquemático e uma pista em
  falta passava. Para simular só o esquemático de propósito, escreve `ligacoes = "esquema"`
  (a saída diz "Ligações: as do esquemático").
* `pcbsim validar` sai com o código 1 quando a placa tem erros (cobre em falta,
  sobretensões, correntes acima do máximo, ...) e escreve `Resultado: N erro(s)`, como
  as ferramentas MCP.
* Campos desconhecidos são ignorados, para versões futuras poderem acrescentar coisas.
* Guardar na janela reescreve o ficheiro a partir dos dados, mas os comentários (`# ...`)
  voltam ao pé da linha ou da tabela que comentavam; o cabeçalho de comentários do
  ficheiro fica no lugar do padrão. Um comentário de algo que deixou de existir (um
  `[[externo]]` apagado) passa para o fim. Os endereços I2C escrevem-se em hexadecimal
  (`endereco = 0x3C`) e as fichas `[[peca]]` com as sub-tabelas na mesma linha
  (`pinos = { ... }`), como na biblioteca.
