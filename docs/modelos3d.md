# Modelos 3D

A vista 3D usa, para cada componente, o primeiro modelo que encontrar por esta ordem:

1. **Associação à mão** num `modelos3d.toml` (ver abaixo): na biblioteca do projeto,
   `<pasta do .pcb_sim>/pcbsim-biblioteca/modelos3d/`, e na do utilizador,
   `~/.pcbsim/biblioteca/modelos3d/`. Ganha ao modelo que o footprint indica.
2. **O modelo do footprint do KiCad** (STEP ou WRL), procurado:
   1. na pasta do projeto (`${KIPRJMOD}`) ou na variável de ambiente com o mesmo nome;
   2. na instalação do KiCad (ou nas variáveis `KICADn_3DMODEL_DIR`);
   3. na cache `~/.pcbsim/modelos3d`;
   4. na biblioteca oficial do KiCad (só STEP), descarregada uma vez para a cache. Se a
      rede falhar, volta a tentar ao fim de 5 minutos.
3. Sem modelo, a peça fica com uma **forma simples** gerada pelo tipo (resistência,
   condensador, CI, conector...), com o tamanho do footprint.

O código está em `src/pcbsim/modelos3d.py`. O STEP é lido na própria janela com o
occt-import-js (`ui/occt-worker.js`).

## Peças sem modelo

Na janela, o canto inferior direito mostra `Modelos 3D: 57 de 59 peças · 2 sem
modelo`. Carregar em **2 sem modelo** abre a lista, com uma linha por footprint.

- Carregar numa linha centra a vista na peça.
- **Importar STEP…** abre o diálogo de ficheiros. O modelo escolhido é copiado para a
  biblioteca do utilizador e fica associado ao footprint, nesta placa e em todas as
  outras que o usem. As peças com esse footprint passam logo a mostrá-lo.

No terminal:

```sh
pcbsim modelos3d ~/Documents/pcbsim-placas/minha-placa
pcbsim modelos3d ~/Documents/pcbsim-placas/minha-placa --descarregar
pcbsim modelos3d ~/Documents/pcbsim-placas/minha-placa --importar ~/Downloads/rele.step --para K1
```

- Sem opções, diz de onde vem o modelo de cada peça e quais ficam sem modelo.
- `--descarregar` experimenta já a biblioteca oficial do KiCad para as peças que
  ainda não estão na cache.
- `--importar` aceita um ficheiro ou um endereço http(s) direto para o ficheiro.
  Escolhe a chave com uma de:
  - `--para REF` (o footprint desse componente);
  - `--footprint`;
  - `--mpn`;
  - `--ref` (só esse componente, na biblioteca do projeto).
- `--biblioteca projeto` guarda o modelo na pasta do projeto em vez da do utilizador.
  Só funciona quando o projeto já tem o `.pcb_sim`; o pcbsim nunca escreve na pasta
  do KiCad.
- `--offset "x y z"` (mm), `--rotacao "x y z"` (graus) e `--escala` ajustam o modelo.
- `--substituir` troca um modelo já associado à mesma chave.

A IA tem as ferramentas MCP `modelos3d_em_falta` e `associar_modelo3d`, que fazem o
mesmo. Sem `substituir = true`, a IA não troca uma associação que já exista.

## Formato do `modelos3d.toml`

```toml
# Relé do exemplo reles-4-canais (STEP do fabricante)
[[modelo]]
footprint = "local_lib:RELAY_SRD-05VDC-SL-C"
ficheiro = "SRD-05VDC-SL-C-1a2b3c4d.step"
origem = "SRD-05VDC-SL-C.step"
rotacao_graus = [0.0, 0.0, 90.0]

[[modelo]]
mpn = "AMS1117-3.3"
ficheiro = "SOT-223-5e6f7a8b.step"

# Só no modelos3d.toml do projeto:
[[modelo]]
ref = "J3"
ficheiro = "borne-3-vias.wrl"
offset_mm = [0.0, -1.27, 0.0]
```

(Os nomes dos ficheiros e os 8 carateres do SHA-256 são ilustrativos.)

| Campo | Obrigatório | O que é |
|---|---|---|
| `footprint`, `mpn` ou `ref` | um (e só um) | A que peças se aplica. Um `footprint` com a biblioteca (`Lib:Nome`) só vale para essa biblioteca; só com o nome vale para todas. O `mpn` compara-se sem espaços, sem maiúsculas/minúsculas e sem sufixos de embalagem (`#PBF`, `-TR`...). A `ref` só vale na biblioteca do projeto. |
| `ficheiro` | sim | O modelo, `.step`, `.stp` ou `.wrl`, relativo à pasta do `modelos3d.toml` e dentro dela. |
| `offset_mm` | não | Deslocamento `[x, y, z]` em mm, como no KiCad. |
| `rotacao_graus` | não | Rotação `[x, y, z]` em graus, como no KiCad. |
| `escala` | não | Um número ou `[x, y, z]`. |
| `origem` | não | De onde veio o ficheiro (o pcbsim escreve o endereço ou o nome original). |
| `nome` | não | Nota livre. |

Quando duas associações servem à mesma peça, ganha a do projeto. Dentro de cada
biblioteca, a referência ganha ao MPN e o MPN ganha ao footprint. Entradas com erros
não contam e aparecem no `pcbsim modelos3d`, no início do `pcbsim simular` e na
ferramenta `modelos3d_em_falta`.

O pcbsim acrescenta as entradas no fim do ficheiro sem mexer no resto, comentários
incluídos. Os ficheiros importados ficam com um pedaço do SHA-256 no nome
(ex.: `SRD-05VDC-SL-C-1a2b3c4d.step`), por isso um modelo novo nunca apaga outro.

### Acertar a posição

Um STEP do fabricante nem sempre tem a origem no mesmo sítio do footprint. Se o
modelo aparecer deslocado ou rodado, há duas formas de o acertar:

- mudar `offset_mm` e `rotacao_graus` no `modelos3d.toml` e reabrir a janela;
- voltar a importar com `--offset`/`--rotacao` e `--substituir`.

Os valores são os mesmos do diálogo de modelos 3D das propriedades do footprint no
KiCad.
