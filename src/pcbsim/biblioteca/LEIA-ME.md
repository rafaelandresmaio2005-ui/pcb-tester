# Biblioteca de peças do pcbsim

Cada ficheiro `.toml` tem uma ou mais `[[peca]]`. Uma peça diz:

- `id`, `tipo` e `descricao`;
- `reconhecer`: como a encontrar num esquemático. Listas de expressões regulares
  para `valor` (valor e campos como MPN), `lib` (símbolo), `footprint` e `ref`
  (prefixo da referência). Basta um de `valor`/`lib`/`footprint` bater; se houver
  `ref`, também tem de bater. `nao_valor` exclui valores que batiam por engano.
  `prioridade` desempata (peças concretas > genéricas);
- `pinos`: o papel de cada pino, por nome ou número (o primeiro que existir ganha).
  Peças com várias unidades (ex.: dois transístores num chip) usam `unidades`. Uma peça
  com mais pinos do que o tipo tem (um WS2812B com símbolo de LED) só é a da ficha do
  pcbsim se os papéis se encontrarem pelo **nome** dos pinos, e um conector nunca é outra
  coisa por causa do que o valor diz (`ESP32_PROG`);
- `eletrico`: os valores usados na simulação elétrica (SI: V, A, Ω), com os mínimos
  da datasheet para a verificação de pior caso;
- `datasheet` (opcional): o endereço da datasheet de onde vêm os valores. Num
  comentário ao lado de cada valor, a página ou a tabela (ex.: `# p. 5, tabela 7.5`).

Uma ficha estragada (TOML inválido, um número escrito como texto) não impede de abrir a
placa: fica de fora, com um aviso na verificação. Peças marcadas no KiCad como DNP não
entram na simulação.

### Máximos absolutos (sobretensões)

Com estes campos no `eletrico`, uma tensão acima do máximo é um **erro** ("Sobretensão:
... na placa real fica destruído"), verificado com as tensões dos rails sem carga
(`eletrico.sobretensoes`). Sem o campo, a peça não é verificada: o valor vem da
tabela "Absolute Maximum Ratings" da datasheet, nunca de um palpite.

| Tipo | Campo | O que se compara |
|---|---|---|
| `mcu` | `v_max_alim_v` | a net do pino `alimentacao` |
| `mcu` | `v_max_pino_v` | cada GPIO ligado a um rail ou que o circuito leva acima do máximo |
| `regulador` | `v_max_entrada_v` | a net do pino `entrada` |
| `temporizador`, `ampop`, `comparador`, `logica`, `buffer`, `flipflop`, `ci` | `v_max_alim_v` | a net do pino `vcc`, contra a do `gnd` ou do `vee` |
| `rele` | `v_max_bobina` (fração de `v_bobina_v`, ex.: 1.3) | a bobina, com o lado que não está num rail à massa |

Quando a ficha junta peças de fabricantes diferentes, o máximo pode ir por peça, numa
tabela {expressão regular do valor/MPN = número}; a peça sem número na tabela não é
verificada:

```toml
eletrico = { vout_v = 3.3, v_max_entrada_v = { "AMS1117" = 15.0, "LM1117" = 20.0 } }
```

### Correntes máximas

Com estes campos (um número ou uma tabela por valor/MPN, como acima), uma corrente acima
do máximo é um **erro**, calculada pela solução DC com a placa em repouso, cada saída a 0
e a 1, cada botão fechado e a alimentação toda ligada (`dc.avisos_correntes`). Sem
o campo não se verifica.

| Tipo | Campo |
|---|---|
| `led`, `diodo` | `if_max_a` |
| `npn`, `pnp` | `ic_max_a` |
| `nmos`, `pmos` | `id_max_a` |

Uma fonte externa com tensão negativa numa net que não é negativa pelo nome (`-12V`,
`VEE`, `NEG`) também é um erro: polaridade invertida.

Os valores vêm da datasheet, não de memória. A IA lê-a com as ferramentas MCP
`procurar_componente` e `ler_datasheet` (índice local em `~/.pcbsim/componentes`,
ver `src/pcbsim/componentes.py`).

### Campos de cada tipo que convém conhecer

- **Regulador**: os papéis são `entrada`, `saida`, `massa` e, se os houver, `enable` e `fb`.
  Sem a `massa` ligada, não dá tensão. O EN precisa de `en_liga_v` (liga acima disto) e
  `en_desliga_v` (desliga abaixo); `en_solto` diz o que faz por ligar (1 = ligado, 0 =
  desligado; sem número supõe-se ligado, com um aviso). Num regulador ajustável, com o papel
  `fb` e `vref_v`, a saída vem do divisor que está na placa; o `vout_v` só serve quando o
  divisor não se consegue calcular.
- **Placa de desenvolvimento** (DevKit): uma ficha `mcu` com o papel `entrada` (VIN, 5V) e
  `regulador = { vout_v = ..., dropout_v = ..., i_max_a = ... }`.
- **Relé**: `bobina_a`, `bobina_b`, `com`, `no`, `nc` e, num relé de dois polos, `com2`,
  `no2`, `nc2`. Sem `v_bobina_v`, a tensão vem do valor da peça ou da alimentação da bobina e
  a resistência de `p_bobina_w`. Fecha acima de `operar` e abre abaixo de `libertar` (frações
  da tensão nominal). A polaridade da bobina não conta.
- **Zener**: um `diodo` com `zener = true`; a tensão lê-se do valor ou do MPN (`BZX84C3V3`,
  `1N4733A`, `5V1`).

Ordem de procura: as fichas `[[peca]]` do próprio `.pcb_sim`, a biblioteca do projeto
(`pcbsim-biblioteca/` ao lado do `.pcb_sim` e ao lado do esquemático), a do
utilizador (`~/.pcbsim/biblioteca/`) e esta. A IA só tem de escrever uma ficha
quando uma peça não é reconhecida; com a ferramenta MCP `guardar_ficha` fica na
biblioteca do utilizador (um ficheiro `<id>.toml`) e serve para a próxima vez.

Tipos: resistencia, condensador, bobine, fusivel, led, diodo, npn, pnp, nmos, pmos,
opto, rele, regulador, mcu, conector, botao, interruptor, protecao, ci, buffer, cristal, mecanico,
jumper, temporizador, ampop, comparador, logica, flipflop, potenciometro, fonte_corrente.

Uma peça sem ficha pode ainda ser reconhecida pelo símbolo do KiCad (`simbolo.py`); uma ficha ganha sempre.
Nos `pinos`, `"#7"` é o pino número 7 (e não um pino chamado «7»). `suposto = ["..."]` no `eletrico` é a lista
do que não vem da datasheet: sai como aviso no `validar`.

- **Fonte de corrente** (AL5809): papéis `entrada` e `saida`; `i_a` (A, número ou tabela pelo valor da peça) e
  `v_min_v` (2,5), a tensão mínima entre os dois pinos.
- **Potenciómetro**: papéis `a`, `cursor` e `b`; o cursor fica a meio.
- **Conversor isolado ou elevador** (`regulador` com `v_min_entrada_v`): dá `vout_v` com a entrada a partir daí, ou
  `vout_sel_v` se o pino `sel` estiver ligado à saída; `massa_saida` é a massa do lado isolado. Os canais digitais
  vão em `unidades` (`a`, `y`, `vcc_e`/`gnd_e` do lado da entrada, `vcc`/`gnd` do lado da saída, `oe`), com os campos
  de `logica`. Exemplos em `isolados.toml`.
- **Díodo ideal**: `queda_diodo_ideal_v` na ficha do controlador; o MOSFET N com a porta ligada a ele conta como um
  díodo com essa queda.

## Modelo SPICE do fabricante (`[peca.spice]`, opcional)

Para o ngspice (`pcbsim spice`, MCP `netlist_spice`, osciloscópio analógico) a peça
entra com o modelo do fabricante quando a ficha o tem:

```toml
[peca.spice]
ficheiro = "modelos/BC817.lib"   # relativo ao .toml da ficha (o .lib/.mod do fabricante)
modelo = "BC817"                 # nome do .model ou do .subckt
elemento = "Q"                   # Q, D, M, X (subcircuito, por omissão)...
pinos = ["c", "b", "e"]          # papéis da ficha (pinos/unidades), pela ordem do modelo
```

`saidas = ["rxd"]` diz que papéis o modelo comanda (o MCU lê-os) e `r_saida_ohm` a resistência deles.
`extra = "vbr=6"` passa parâmetros ao subcircuito.

Sem `[peca.spice]`, o pcbsim usa os campos `Sim.*` do esquemático do KiCad (se os
houver) ou um modelo feito com os números do `eletrico` (Vf, hFE, Vgs(th), Rds(on),
CTR, bobina e contactos do relé). Os ficheiros dos fabricantes guardam-se com as
fichas do projeto ou do utilizador; confirma a licença antes de os pôr no pcbsim.

Peças sem modelo nenhum (tipos `ci`, `protecao`, `cristal`, `jumper`...) ficam fora do
ngspice, e as nets que só ligam a elas ficam sem sinal no osciloscópio analógico. O MCP
`modelos_spice_em_falta` lista-as; a IA lê a datasheet e escreve uma ficha só para essa
peça (id próprio, `reconhecer` pelo MPN, prioridade maior que a da ficha do pcbsim) com
`[peca.spice]` e `ficheiro = "modelos/<id>.lib"`, e passa o texto do modelo (do
fabricante ou comportamental, com a página de cada valor) em `guardar_ficha` com
`modelo_spice`. O pcbsim confere o `.subckt`/`.model`, as portas contra os `pinos` e
corre-o no ngspice (`netlist_spice.validar_modelo`) antes de o guardar ao lado da ficha.

Uma `protecao` com `vbr_v` (tensão de rutura; número, ou tabela por expressão regular do valor),
`r_din_ohm`, `it_a` e `bidirecional` entra como TVS. Um regulador com `i_ss_a` e o papel `ss` arranca em
C·Vref/I (ou em `t_arranque_s`; sem nada, um comutado leva 1 ms, suposto) e tira da entrada a corrente que entrega.

## CIs com modelo comportamental do pcbsim (`temporizador`, `ampop`, `comparador`, `logica`, `flipflop`)

Um 555, um ampop, um comparador ou uma porta lógica não precisa de um modelo do fabricante:
o pcbsim tem um modelo comportamental para cada um destes tipos (`modelos/pcbsim.lib`), com
os números do `eletrico` da ficha. Um campo em falta fica com o valor de um componente
ideal (a omissão na tabela); os números vêm da datasheet, como nos outros tipos. Só o
ngspice corre estes modelos: no `pcbsim validar` (só a solução DC) as saídas destes CIs
ficam soltas; a simular, a solução DC do multímetro e da térmica recebe do ngspice a tensão delas.

| Tipo | Papéis dos pinos | `eletrico` (omissão) |
|---|---|---|
| `temporizador` (555) | `gnd`, `vcc`, `disparo`, `limiar`, `saida`; opcionais `reset` (sem ele, nunca em reset), `controlo`, `descarga` | `queda_alta_v` (0), `v_saida_baixa_v` (0), `r_saida_ohm` (10), `r_descarga_ohm` (10), `i_q_a` (0), `v_reset_v` (0,7) |
| `ampop` | `vcc`, `vee` e, por unidade, `mais`, `menos`, `saida` | `gbw_hz` (1e6), `slew_v_us` (1), `ganho_malha_aberta` (1e5), `queda_alta_v` e `queda_baixa_v` (0: rail a rail), `r_saida_ohm` (50), `i_q_a` (0, da peça inteira) |
| `comparador` | `vcc`, `gnd` e, por unidade, `mais`, `menos`, `saida` | `saida` (`"coletor_aberto"`, por omissão, ou `"push_pull"`), `r_on_ohm` (50), `t_resposta_s` (1e-6), `i_q_a` (0), `queda_alta_v` (0, só push-pull) |
| `logica` | `vcc`, `gnd` e, por porta, as entradas `a` a `h` e a saída `y`; opcionais `oe` (saída de três estados), `vcc_e` e `gnd_e` (entrada alimentada de outro lado) | `funcao` (obrigatória: `nand`, `and`, `nor`, `or`, `xor`, `xnor`, `not`/`inversor`, `buf`/`buffer`), `schmitt` (false), `vt_frac` (0,5 de VCC), `vt_mais_frac` e `vt_menos_frac` (0,6 e 0,4, com `schmitt`), `r_saida_ohm` (50), `t_atraso_s` (5e-9), `queda_alta_v` (0), `saida = "coletor_aberto"`, `oe_ativo` (`"alto"`), `oe_solto`, `entrada_solta` e `sem_entrada` (0 ou 1: o nível com a entrada solta ou sem alimentação); `funcao` pode ser uma lista, uma por porta |
| `flipflop` (tipo D) | `vcc`, `gnd` e, por unidade, `d`, `relogio`, `q`, `nq`; opcionais `set` e `reset` | `sr_ativo` (`"baixo"`), `vt_frac` (0,5), `r_saida_ohm` (50), `t_atraso_s` (20e-9), `queda_alta_v` (0), `i_q_a` (0); começa com Q a 0 |

O que o modelo faz:

- 555: divisor interno de 3 × 5 kΩ e a tabela de funções da datasheet: RESET abaixo de
  `v_reset_v` põe a saída baixa; DISPARO abaixo de metade do CONTROLO (1/3 de VCC) põe-na
  alta; LIMIAR acima do CONTROLO (2/3 de VCC) põe-na baixa; com a saída baixa, a DESCARGA
  liga à massa por `r_descarga_ohm`.
- Ampop: ganho `ganho_malha_aberta`, produto ganho-largura de banda `gbw_hz`, `slew_v_us`
  (V/µs) e saída limitada aos rails menos as quedas, por `r_saida_ohm`.
- Comparador: saída baixa (por `r_on_ohm`) com IN+ abaixo de IN-; coletor aberto só puxa
  para a massa (o pull-up está na placa).
- Portas lógicas CMOS: cada entrada passa a 1 acima de `vt_frac`·VCC (Schmitt: acima de
  `vt_mais_frac`·VCC e só volta a 0 abaixo de `vt_menos_frac`·VCC).

Peças com várias unidades (ampop duplo, quatro portas NAND): os papéis de cada unidade em
`unidades` e os comuns (alimentação) em `pinos`; uma unidade sem nada ligado à saída, ou
fora do esquemático, fica fora da netlist.

```toml
[[peca]]
id = "ampop-duplo-exemplo"
tipo = "ampop"
descricao = "Ampop duplo de 8 pinos (exemplo do formato)"
prioridade = 100
reconhecer.valor = ["^AMPOP-EXEMPLO"]
pinos = { vcc = ["V+", "8"], vee = ["V-", "4"] }
unidades = [ { mais = ["3"], menos = ["2"], saida = ["1"] },
             { mais = ["5"], menos = ["6"], saida = ["7"] } ]
# eletrico = { gbw_hz = ..., slew_v_us = ..., queda_alta_v = ... }, com os números da
# datasheet do fabricante e a página de cada um num comentário.
```

