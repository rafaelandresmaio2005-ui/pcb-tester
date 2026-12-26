# Cenários: `pcbsim testar`

Um ficheiro de cenários diz como a placa arranca, o que muda a meio e o que se espera ver. O `pcbsim testar`
corre cada um com o firmware real e as ligações do cobre, e diz quais passam.

```sh
pcbsim testar examples/sem-mcu                      # usa o cenarios.toml da pasta
pcbsim testar placa.cenarios.toml --cenario normal  # só os que têm "normal" no nome
pcbsim testar placa.pcb_sim --avarias               # estraga cópias da placa (ver em baixo)
```

O código de saída é 0 se passaram todos e 1 se algum falhou ou o ficheiro tem um erro. Sem indicar o ficheiro, usa
`<projeto>.cenarios.toml` ou `cenarios.toml` ao lado do `.pcb_sim`. O registo de cada corrida (série, periféricos e
avisos com os instantes) fica em `.pcbsim/testar/`, ao lado do projeto; `--json F` escreve o resultado para outro
programa ler e `--detalhes` mostra também o que passou.

O firmware compila-se uma vez. Cada cenário corre num processo à parte, com metade dos núcleos do computador
ocupados (`-j N` muda) e com o relógio determinístico: o mesmo cenário dá sempre o mesmo resultado. Com `--rapido`
corre sem `-icount`, em menos tempo, mas os instantes podem mudar um pouco de corrida para corrida.

## O ficheiro

```toml
formato = "cenarios"
versao = 1
projeto = "placa.pcb_sim"     # relativo a este ficheiro
duracao_s = 5                 # por omissão, para todos
inicio = ["J1.4=12"]          # em todos, antes de ligar a placa: REF=valor

[[cenario]]
nome = "o LED pisca e o relé liga com o botão"
duracao_s = 3
inicio = ["J3.1=2.5"]         # junta-se ao de todos
entradas = ["SW2=1@1", "SW2=0@1.5", "CAN=100#01@50@2"]   # REF=valor@segundos

[[cenario.espera]]
serie = '-> (\w+)'            # expressão regular
sequencia = ["LIGADO", "DESLIGADO"]

[[cenario.espera]]
ref = "K1"
valor = true
durante_s = [1.1, 1.5]
```

As entradas são as do `pcbsim simular --entrada`. O tempo é o do último `@`.

| Campo do cenário | |
|---|---|
| `nome`, `duracao_s` | o nome (único) e quanto se simula |
| `inicio` | estado de partida, antes de a placa ligar |
| `entradas` | o que muda a meio |
| `avarias` | estraga uma cópia da placa antes de a simular (ver em baixo) |
| `ignorar_erros` | expressões regulares: os erros da placa ou da simulação que não fazem falhar |
| `[[cenario.espera]]` | o que se espera; pelo menos uma |

### O que se espera

Cada `[[cenario.espera]]` tem um destes campos:

| Campo | O que vê | Com |
|---|---|---|
| `serie` | uma linha da porta série (expressão regular) | `sequencia` (o primeiro grupo de todas as linhas que batem certo, por ordem) ou `vezes` |
| `can` | uma mensagem que o firmware enviou, pelo ID em hexadecimal | `dados` (expressão regular nos bytes em hexadecimal), `vezes` |
| `ref` | um campo do cartão de um periférico (`campo`; por omissão `aceso`) | `valor`, `contem`, ou `min`/`max` |
| `tensao` | a tensão de uma net, em relação à massa do MCU | `min_v`, `max_v` |
| `sistema` | um acontecimento da simulação, como `brownout` ou `em reset` | `vezes` |
| `aviso` | um erro da verificação da placa, como no `pcbsim validar` | |

E diz-se quando:

| | |
|---|---|
| `aos_s = 2` | nesse instante (`ref` e `tensao`) |
| `durante_s = [1, 2]` | sempre, de 1 a 2 s (`ref` e `tensao`) |
| `entre_s = [1, 2]` | pelo menos uma vez entre 1 e 2 s |
| `nunca = true` | nunca, na corrida toda ou no `entre_s` |
| nada | pelo menos uma vez |

As tensões e os cartões veem-se no fim de cada passo do relógio (1 ou 5 ms; `--passo-ms`): um pico mais curto do que o
passo não se vê. Um cenário só com `aviso` não simula nada.

### O que faz falhar sem se pedir

- um erro da verificação da placa (cobre, sobretensões, correntes...) que não se esperava;
- o firmware a rebentar (`Guru Meditation`, watchdog...) ou o MCU a reiniciar a meio;
- um brownout, o EN à massa, ou a placa que não arranca;
- o ngspice, o QEMU ou uma parte da simulação que falha a meio;
- uma entrada que a placa não aceita, uma peça, uma net ou um campo que não existe.

## Avarias de propósito

Uma avaria estraga uma cópia temporária do esquemático e da PCB; os ficheiros da placa só se leem.

```toml
[[cenario]]
nome = "R1 trocada"
avarias = ["valor R1 = 10"]

[[cenario.espera]]
aviso = "D1: passam .* acima do máximo"
```

| | |
|---|---|
| `cortar NET` | tira a pista ou a via dessa net que separa mais pinos; se nenhuma chega sozinha (um plano), as que tocam num pino, ou todo o cobre da net |
| `valor REF = X` | muda o valor da peça no esquemático |
| `tensao ID = V` | muda a tensão de uma fonte ou bateria externa |

Com avarias, os erros da placa não fazem falhar o cenário: verifica-os com `aviso`.

`pcbsim testar PROJETO --avarias` faz isto sozinho, uma avaria de cada vez, e compara com a placa sem avarias:

- corta cada net com dois ou mais pinos na PCB;
- sobe cada fonte a 1,5, 2, 3, 5 e 10 vezes a tensão, até dar erro, e liga-a ao contrário;
- multiplica e divide por 100 cada resistência.

Sai com 1 se uma pista cortada ou uma tensão errada não der nenhum erro nem aviso. Uma sobretensão só se apanha se a ficha de
alguma peça tiver a tensão máxima (`v_max_alim_v`, `v_max_entrada_v`: ver o LEIA-ME da biblioteca). As resistências são uma
lista a rever e não uma falha: uma pull-up de valor errado pode deixar a placa a funcionar. Um valor que tem de estar certo
verifica-se com um cenário (uma tensão, um tempo).
