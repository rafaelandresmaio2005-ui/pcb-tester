"""Testes da tradução da interface (PT/EN) e da preferência de idioma."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pcbsim import espaco, estaticos, inicio, server

UI = Path(__file__).resolve().parent.parent / "src" / "pcbsim" / "ui"


def _post_json(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def _marcadores(texto: str) -> list[str]:
    return sorted(re.findall(r"\{\d+\}|%s", texto))


def test_catalogos_pt_e_en_com_as_mesmas_chaves_e_marcadores():
    pt = json.loads((UI / "i18n" / "pt.json").read_text("utf-8"))
    en = json.loads((UI / "i18n" / "en.json").read_text("utf-8"))
    assert set(pt) == set(en), f"só em pt: {set(pt) - set(en)}; só em en: {set(en) - set(pt)}"
    for k in pt:
        assert pt[k].strip(), f"chave vazia em pt.json: {k}"
        assert en[k].strip(), f"chave vazia em en.json: {k}"
        assert _marcadores(pt[k]) == _marcadores(en[k]), f"marcadores diferentes em {k}: {pt[k]!r} vs {en[k]!r}"


def test_chaves_usadas_na_interface_existem_nos_catalogos():
    pt = json.loads((UI / "i18n" / "pt.json").read_text("utf-8"))
    usadas: set[str] = set()
    for html in ("inicio.html", "app.html"):
        txt = (UI / html).read_text("utf-8")
        usadas.update(re.findall(r'data-i18n(?:-[a-z-]+)?="([^"]+)"', txt))
    for js in ("ponte.js", "app.js", "energia.js", "cobre.js", "firmware.js", "testes.js", "assistente.js", "i18n.js"):
        txt = (UI / js).read_text("utf-8")
        usadas.update(re.findall(r'\b_?t\("([a-z0-9_]+)"', txt))
    faltam = sorted(usadas - set(pt))
    assert not faltam, f"chaves em falta nos catálogos: {faltam}"


def test_parametro_t_nao_tapa_a_funcao_t():
    """Um parâmetro `t` numa função que chama `t(...)` parte a janela em runtime (TypeError)."""
    for js in ("app.js", "energia.js", "cobre.js", "firmware.js", "testes.js"):
        txt = (UI / js).read_text("utf-8")
        for m in re.finditer(r"function\s+(\w+)\s*\([^)]*\bt\b[^)]*\)\s*\{([^}]*)\}", txt):
            assert not re.search(r"\bt\s*\(", m.group(2)), f"{js}: função {m.group(1)} tapa t()"


def test_espaco_definir_idioma():
    esp = espaco.Espaco.carregar()
    assert esp.preferencias.get("idioma", "pt") == "pt"
    esp.definir_idioma("en")
    esp.guardar()
    assert espaco.Espaco.carregar().preferencias["idioma"] == "en"
    with pytest.raises(espaco.ErroEspaco):
        esp.definir_idioma("xx")


def test_estaticos_com_tema_injeta_idioma_e_textos():
    html = b'<!doctype html><html lang="pt-PT"><head><meta charset="utf-8"></head><body></body></html>'
    pt_html = estaticos.com_tema(html).decode("utf-8")
    assert 'lang="pt-PT"' in pt_html
    assert 'data-idioma="pt"' in pt_html
    assert "window.PCBSIM_I18N_DADOS=" in pt_html

    esp = espaco.Espaco.carregar()
    esp.definir_idioma("en")
    esp.guardar()
    en_html = estaticos.com_tema(html).decode("utf-8")
    assert 'lang="en"' in en_html
    assert 'data-idioma="en"' in en_html
    assert "window.PCBSIM_I18N_DADOS=" in en_html
    assert '"simulate_board": "Simulate board"' in en_html


def test_servidor_inicio_post_idioma():
    estado = inicio.Estado()
    httpd = inicio.servir(estado)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        code, body = _post_json(f"{base}/idioma", {"idioma": "en"})
        assert code == 200
        assert body["idioma"] == "en"
        assert body["preferencias"]["idioma"] == "en"
        assert body["textos"]["home"] == "Home"
        assert espaco.Espaco.carregar().preferencias["idioma"] == "en"

        code, body = _post_json(f"{base}/idioma", {"idioma": "invalido"})
        assert code == 400
        assert "erro" in body

        with urllib.request.urlopen(f"{base}/", timeout=5) as r:
            pagina = r.read().decode("utf-8")
        assert 'data-idioma="en"' in pagina
        assert 'id="BotaoIdioma"' in pagina
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_servidor_app_post_idioma():
    class SimFalsa:
        placa = None
        listeners = []

        def snapshot(self):
            return {"perifericos": [], "avisos": [], "serie": []}

        def tempo(self):
            return 0.0

    httpd = server.serve(SimFalsa())
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        code, body = _post_json(f"{base}/idioma", {"idioma": "en"})
        assert code == 200
        assert body["idioma"] == "en"
        assert body["textos"]["simulate_board"] == "Simulate board"
        assert espaco.Espaco.carregar().preferencias["idioma"] == "en"

        code, _ = _post_json(f"{base}/idioma", {"idioma": "xx"})
        assert code == 400

        with urllib.request.urlopen(f"{base}/", timeout=5) as r:
            pagina = r.read().decode("utf-8")
        assert 'data-idioma="en"' in pagina
        assert 'id="BotaoIdioma"' in pagina
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_traducao_mensagens_e_testes_em_ingles():
    from pcbsim import traducao

    esp = espaco.Espaco.carregar()
    esp.definir_idioma("en")
    esp.guardar()

    assert traducao.filtros_dialogo(("Projeto KiCad (*.kicad_pro;*.kicad_sch)", "Todos os ficheiros (*.*)")) == (
        "KiCad project (*.kicad_pro;*.kicad_sch)",
        "All files (*.*)",
    )
    assert traducao.texto_periferico("5,00 V · 2 mA") == "5.00 V · 2 mA"
    assert traducao.texto_periferico("nível baixo") == "low"
    assert traducao.texto_periferico("solto · flutuante") == "released"
    assert traducao.texto_periferico("solto · 3,30 V · lê 1") == "released · 3.30 V · reads 1"
    assert traducao.texto_mensagem("Falta cobre na net GND: C5.2, C6.2 não chegam ao resto da net.") == (
        "Missing copper on net GND: C5.2, C6.2 not connected to the rest of the net."
    )
    assert traducao.texto_mensagem("L1: ponte de cobre no próprio componente (jumper fechado) liga COIL_1 e TANK_NODE.") == (
        "L1: copper bridge inside the component (closed jumper) connects COIL_1 and TANK_NODE."
    )
    assert "does not run firmware for U2 (ESP32-C3_SuperMini)" in traducao.texto_mensagem(
        "O pcbsim não corre o firmware do U2 (ESP32-C3_SuperMini): os pinos dele põem-se à mão no painel "
        "(0, 1 ou solto) e o resto da placa simula-se. Corre o do ESP32 clássico, do ESP32-S3 e dos STM32 F0, F1, F4, F7, G0, G4, H7, L0, L1 e L5."
    )

    r = traducao.resultado_testes({
        "veredicto": "1 falha, 6 pontos a ver, 25 provas passaram, 15 ficaram por testar.",
        "areas": {"cobre": "Cobre", "emc": "Interferências"},
        "estados": {"falhou": "Falhou", "ver": "A ver"},
        "provas": [
            {"titulo": "Ligação em falta", "motivo": "Falta cobre na net GND: C5.2, C6.2 não chegam ao resto da net.", "como": "", "falta": ""},
            {"titulo": "Pinos do J1 sem proteção", "motivo": "J1.2 (GROVE_5V): não tem TVS nem outra proteção contra descargas (nem condensador à massa).", "como": "", "falta": ""},
            {"titulo": "Retorno da NRF_MISO", "motivo": "NRF_MISO (F.Cu) cruza um corte no plano GND: a corrente de retorno anda mais 15,0 mm para dar a volta.", "como": "", "falta": ""},
            {"titulo": "Retorno da NRF_MOSI", "motivo": "NRF_MOSI (B.Cu) cruza um corte no plano GND: a corrente de retorno anda mais de 15 mm para dar a volta (e mais 1 sítio).", "como": "", "falta": ""},
            {"titulo": "Retorno da NRF_SCK", "motivo": "NRF_SCK (F.Cu) tem 12,3 mm de pista sem plano nenhum na camada ao lado (e mais 5 sítios).", "como": "", "falta": ""},
            {"titulo": "Distâncias de isolamento", "motivo": "O NeoSim só mede as distâncias entre a alta tensão (TS) e a baixa tensão (LV): as outras, entre pistas (clearance), são do KiCad.", "como": "", "falta": ""},
            {"titulo": "Tensão máxima", "motivo": "A ficha da peça não diz a tensão máxima absoluta.", "como": "", "falta": ""},
            {"titulo": "Tensão dos condensadores", "motivo": "O esquemático não diz a tensão nominal: não se sabe se aguentam a que levam.", "como": "", "falta": ""},
            {"titulo": "Peças sem corrente", "motivo": "Em nenhum dos estados experimentados passou corrente nelas: não se viu o que aguentam (um díodo de roda livre só conduz quando a bobina se desliga; uma saída de CI que não se simula conta como solta).", "como": "", "falta": ""},
            {"titulo": "Calor dos CIs", "motivo": "O consumo próprio destes CIs não está no modelo: contam como se não aquecessem.", "como": "", "falta": ""},
        ],
        "notas": [],
    })
    assert r["veredicto"] == "1 failure, 6 to review, 25 passed, 15 not tested."
    assert r["areas"] == {"cobre": "Copper", "emc": "Interference"}
    assert [p["titulo"] for p in r["provas"]] == [
        "Missing connection",
        "Unprotected pins on J1",
        "Return path for NRF_MISO",
        "Return path for NRF_MOSI",
        "Return path for NRF_SCK",
        "Isolation distances",
        "Maximum voltage",
        "Capacitor voltage",
        "Parts with no current",
        "IC heat",
    ]
    assert "no TVS or other ESD protection" in r["provas"][1]["motivo"]
    assert "15.0 mm" in r["provas"][2]["motivo"]
    assert "more than 15 mm (and 1 more location)" in r["provas"][3]["motivo"]
    assert "12.3 mm of trace with no reference plane on the adjacent layer (and 5 more locations)" in r["provas"][4]["motivo"]
    assert "other trace-to-trace clearances are checked in KiCad." in r["provas"][5]["motivo"]
    assert "absolute maximum voltage" in r["provas"][6]["motivo"]
    assert "voltage rating" in r["provas"][7]["motivo"]
    assert "No current flowed through them" in r["provas"][8]["motivo"]
    assert "quiescent power dissipation" in r["provas"][9]["motivo"]

    fw = traducao.estado_firmware({
        "titulo": "O ESP32-S3 está a correr",
        "motivo": "Carrega em Simular placa para o arrancar.",
        "fonte": "fw/, 3 ficheiro(s) de código",
        "serie": "ainda não se escreve na porta série de um STM32",
        "provas": [{"nome": "Alimentação do chip", "ok": True, "valor": "3,30 V, mínimo 2,80 V"}],
        "pinos": [{"gpio": 2, "codigo": ["saída"], "na_placa": [{"ref": "D1", "texto": "aceso"}]}],
    })
    assert fw["titulo"] == "ESP32-S3 is running"
    assert fw["fonte"] == "fw/, 3 source file(s)"
    assert fw["provas"][0] == {"nome": "Chip power", "ok": True, "valor": "3.30 V, min 2.80 V"}
    assert fw["pinos"][0]["codigo"] == ["output"]
    assert fw["pinos"][0]["na_placa"][0]["texto"] == "on"

    assert traducao.texto_erro("Sem solução DC da placa.") == "No DC solution for the board."
    assert traducao.medida({"nota": "Não conduz no sentido da ponta vermelha para a preta."})["nota"] == (
        "Does not conduct from the red probe to the black probe."
    )
    assert "will be damaged" in traducao.texto_mensagem(
        "Sobretensão: U1 tem 5,5 V no VIN, com máximo absoluto de 5 V; na placa real fica destruído."
    )
    assert traducao.texto_mensagem(
        "A solução DC da placa não convergiu: as tensões e as correntes do circuito podem estar erradas."
    ) == "The board DC solution did not converge: circuit voltages and currents may be inaccurate."
    assert traducao.texto_mensagem(
        "R1: LED com pinos por ligar."
    ) == "R1: LED has unconnected pins."

    assert traducao.evento("serie", {"linha": "Falta cobre na net GND: C5.2 não chega ao resto da net."})["linha"] == (
        "Missing copper on net GND: C5.2 not connected to the rest of the net."
    )
    osc = traducao.osciloscopio({
        "canais": [{"fora": "não liga a nenhuma peça com modelo SPICE"}],
        "analogico": {"motivo": "precisa do relógio por passos (não funciona com --tempo-real)", "fora": {"CAN_H": "só liga a peças sem modelo SPICE: U1"}},
    })
    assert osc["canais"][0]["fora"] == "not connected to any part with a SPICE model"
    assert osc["analogico"]["motivo"] == "requires stepped clock (does not work with --tempo-real)"
    assert osc["analogico"]["fora"]["CAN_H"] == "only connected to parts without a SPICE model: U1"

    en = traducao.energia({
        "nos": [
            {"nome": "K3 e Q4"},
            {"nome": "R1, D2 e mais 3"},
            {"nome": "Outras 5 peças"},
            {"nome": "Outros consumos"},
        ],
        "avisos": ["J1: o circuito pede 1200 mA e a fonte só dá 1000 mA."],
    })
    assert [n["nome"] for n in en["nos"]] == [
        "K3 and Q4",
        "R1, D2 and 3 more",
        "5 other parts",
        "Other loads",
    ]
    assert en["avisos"][0] == "J1: the circuit draws 1200 mA and the supply only provides 1000 mA."

    # `como` e `comparacao` nos resultados dos testes
    assert traducao.texto_mensagem(
        "R·I nas pistas entre o J1 e o U2 e na volta pela massa, com 51,0 mA com as saídas do MCU a 1; limite de 3 % dos 4,4 V."
    ) == "I·R along traces between J1 and U2 plus ground return, at 51.0 mA with MCU outputs high; limit 3 % of 4.4 V."
    assert traducao.texto_mensagem(
        "IPC-2221 na via mais fina de cada net com as saídas do MCU a 1; os planos não contam."
    ) == "IPC-2221 on the thinnest via of each net with MCU outputs high; copper planes excluded."
    assert traducao.texto_mensagem(
        "T = 25 °C + 47,0 mW × 340 °C/W + 3,2 °C das vizinhas = 44,2 °C, com todas as saídas ligadas (ficha R_1206)."
    ) == "T = 25 °C + 47.0 mW × 340 °C/W + 3.2 °C from neighbors = 44.2 °C, with all outputs on (entry R_1206)."

    r_comp = traducao.resultado_testes({
        "provas": [],
        "comparacao": {
            "tipos": {"pior": "Pior", "resolvido": "Resolvido"},
            "notas": ["O .pcb_sim também mudou: parte das diferenças pode vir daí e não da placa."],
            "diferencas": [
                {
                    "tipo": "resolvido",
                    "titulo": "Ligação em falta",
                    "frase": "falhava, agora passa",
                    "textos": ["Falta cobre na net GND: C5.2 não chega ao resto da net.", "verificou-se outra vez e já não há este problema."],
                    "antes": {"titulo": "Ligação em falta", "motivo": "Falta cobre na net GND: C5.2 não chega ao resto da net.", "como": "", "falta": ""},
                    "agora": None,
                }
            ],
        },
    })
    assert r_comp["comparacao"]["tipos"] == {"pior": "Worse", "resolvido": "Fixed"}
    assert "The .pcb_sim file also changed" in r_comp["comparacao"]["notas"][0]
    dif = r_comp["comparacao"]["diferencas"][0]
    assert dif["titulo"] == "Missing connection"
    assert dif["frase"] == "failed, now passes"
    assert dif["textos"][1] == "re-checked and this issue is gone."

    # Cartões de periféricos e erros da janela/início/mcu_parado
    assert traducao.texto_periferico("não funciona") == "does not work"
    assert traducao.texto_periferico("premido · pino a 1") == "pressed · pin at 1"
    assert traducao.texto_periferico("envia nada; recebe nada") == "sends nothing; receives nothing"
    assert traducao.texto_erro("não há R99 na placa") == "there is no R99 on the board"
    assert traducao.texto_erro("Escreve a altura em mm, só o número (ex.: 12,5).") == "Enter the height in mm, number only (e.g. 12.5)."
    assert traducao.texto_erro("U1 parado: o botão de reset está premido (EN à massa).") == "U1 stopped: reset button is pressed (EN pulled to ground)."
    assert traducao.texto_erro("U1 parado: o EN (EN) está a 0,50 V e só arranca acima de 2,48 V.") == "U1 stopped: EN (EN) is at 0.50 V and only boots above 2.48 V."
    assert traducao.texto_mensagem(
        "Placa sem microcontrolador: simula-se só o circuito (botões, interruptores, relés, LEDs e alimentação), sem firmware."
    ) == "Board without a microcontroller: only the circuit is simulated (buttons, switches, relays, LEDs, and power), with no firmware."
    assert traducao.texto_mensagem(
        "A alimentação entra pelo J1, mas nenhum conector tem a massa da placa: sem ela não há caminho de retorno."
    ) == "Power enters through J1, but no connector has board ground: without it there is no return path."
    assert traducao.texto_mensagem(
        "U2: o GPIO4 é do ADC2, que não funciona com o Wi-Fi ligado. Se o firmware usar Wi-Fi, passa para um pino do ADC1 (GPIO32, GPIO33)."
    ) == "U2: GPIO4 is on ADC2, which does not work while Wi-Fi is active. If firmware uses Wi-Fi, move to an ADC1 pin (GPIO32, GPIO33)."
    assert traducao.texto_mensagem(
        "C1: condensador polarizado ao contrário, com 5,0 V inversos em repouso. Na placa real pode rebentar."
    ) == "C1: polarized capacitor reversed, with 5.0 V reverse voltage at idle. May fail/burst on the real board."
    assert traducao.texto_mensagem(
        "U1: o GPIO34 não tem resistência de pull-up na placa, nem pull-up interno (é só de entrada): com o contacto aberto o pino fica solto e o firmware lê ruído."
    ) == "U1: GPIO34 has no pull-up resistor on the board and no internal pull-up (input-only): when open, the pin floats and firmware reads noise."
    assert traducao.texto_mensagem(
        "U1: SDA no GPIO4 e SCL no GPIO5; o Wire usa 21/22 por omissão, por isso o firmware tem de chamar Wire.begin(4, 5)."
    ) == "U1: SDA on GPIO4 and SCL on GPIO5; Wire defaults to 21/22, so firmware must call Wire.begin(4, 5)."

    # Títulos com referências acrescentadas e notas de comparação/versões
    r_comp2 = traducao.resultado_testes({
        "provas": [
            {"titulo": "No ar (clearance)", "motivo": "", "como": "", "falta": ""},
            {"titulo": "Limite dos TVS", "motivo": "", "como": "", "falta": ""},
            {"titulo": "Q1, coletor", "motivo": "", "como": "", "falta": ""},
            {"titulo": "Q2, dreno", "motivo": "", "como": "", "falta": ""},
        ],
        "comparacao": {
            "tipos": {"desapareceu": "Desapareceu"},
            "notas": [
                "Os dois resultados são de versões diferentes do NeoSim: as diferenças podem vir do programa e não da placa.",
                "As peças não são as mesmas (só antes: R1, R2 e mais 3; só agora: R3). Uma peça que mudou de referência conta como duas diferentes.",
                "O resultado de uma versão anterior da placa não se consegue ler, e não se compara com ela. Podes apagar o ficheiro /tmp/a.json.",
                "Este resultado não ficou guardado para comparar mais tarde: Permission denied.",
            ],
            "diferencas": [
                {
                    "tipo": "desapareceu",
                    "titulo": "Peças sem corrente D2",
                    "frase": "não se testava e já não aparece",
                    "textos": ["Em nenhum dos estados experimentados passou corrente nelas: não se viu o que aguentam (um díodo de roda livre só conduz quando a bobina se desliga; uma saída de CI que não se simula conta como solta).", ""],
                    "antes": {"titulo": "Peças sem corrente", "motivo": "", "como": "", "falta": ""},
                    "agora": None,
                },
                {
                    "tipo": "melhor",
                    "titulo": "Peças sem corrente D2, D5 e mais 3",
                    "frase": "não se testava, agora passa",
                    "textos": ["", "D1, díodo: 65,1 mA, com máximo de 1,00 A."],
                    "antes": {"titulo": "Peças sem corrente", "motivo": "", "como": "", "falta": ""},
                    "agora": {"titulo": "D1, díodo", "motivo": "65,1 mA, com máximo de 1,00 A.", "como": "", "falta": ""},
                },
            ],
        },
        "cenarios": {"erro": "sem placa"},
    })
    assert [p["titulo"] for p in r_comp2["provas"]] == [
        "Air clearance",
        "TVS clamping limit",
        "Q1, collector",
        "Q2, drain",
    ]
    difs2 = r_comp2["comparacao"]["diferencas"]
    assert difs2[0]["titulo"] == "Parts with no current D2"
    assert difs2[1]["titulo"] == "Parts with no current D2, D5 and 3 more"
    assert difs2[1]["textos"][1] == "D1, diode: 65.1 mA, max 1.00 A."
    assert r_comp2["comparacao"]["notas"] == [
        "The two results are from different NeoSim versions: differences may come from the software rather than the board.",
        "Parts differ (before only: R1, R2 and 3 more; now only: R3). A part whose reference changed counts as two differences.",
        "Could not read a previous board version result, so it is skipped in comparisons. You can delete the file /tmp/a.json.",
        "This result was not saved for later comparison: Permission denied.",
    ]
    assert r_comp2["cenarios"]["erro"] == "no board"

    # Erros do cobre (cobre.py)
    assert traducao.texto_mensagem("Curto-circuito entre VCC e GND.") == "Short circuit between VCC and GND."
    assert traducao.texto_mensagem(
        "R1 está no esquemático mas não na PCB (não se monta)."
    ) == "R1 is in the schematic but missing from the PCB (DNP)."
    assert traducao.texto_mensagem(
        "O pino 2 de U1 (GND) não tem pad na PCB."
    ) == "Pin 2 of U1 (GND) has no pad on the PCB."
    assert traducao.texto_mensagem(
        "A zona da net GND está preenchida mas não tem cobre nenhum: não liga nada."
    ) == "Zone on net GND is filled but contains no copper: it connects nothing."
    assert traducao.texto_mensagem(
        "U1: no esquemático os pinos 1 e 2 estão sem ligação, mas na PCB ligam a GND e VCC. O esquemático e a PCB não batem certo."
    ) == "U1: pin(s) 1 and 2 unconnected in the schematic, but connected to GND and VCC on the PCB. Schematic and PCB do not match."

    # Erros de rotas e exceções dos módulos (.py)
    assert traducao.texto_erro("não há firmware a correr") == "no firmware is running"
    assert traducao.texto_erro("sem assistente") == "no assistant available"
    assert traducao.texto_erro("escolhe a pasta do projeto KiCad") == "select the KiCad project folder"
    assert traducao.texto_erro("o [[externo]] n.º 2 não tem id") == "[[externo]] #2 is missing an id"
    assert traducao.texto_erro("[isolamento] ar_mm tem de ser um número maior do que 0") == "[isolamento] ar_mm must be a number greater than 0"
    assert traducao.texto_erro("a.zip é um .zip: tira de lá o .step e importa esse") == "a.zip is a .zip archive: extract the .step file and import it"
    assert traducao.texto_erro("fw/ não tem platformio.ini") == "fw/ has no platformio.ini"
    assert traducao.texto_erro("o QEMU não abriu a porta série a tempo") == "QEMU did not open the serial port in time"
    assert traducao.texto_erro("fw.hex está cortado: falta a linha de fim") == "fw.hex is truncated: missing EOF record"
    assert traducao.texto_erro("ficheiro não encontrado: foo.kicad_sch") == "file not found: foo.kicad_sch"
    assert traducao.texto_erro("o ngspice já está numa co-simulação") == "ngspice is already running a co-simulation"
    assert traducao.texto_erro("foo.txt não existe") == "foo.txt does not exist"

    # assistente() e eventos sistema/placa
    ass = traducao.assistente({
        "erro": "não encontrado",
        "mensagens": [
            {"papel": "utilizador", "texto": "Não autorizado."},
            {"papel": "nota", "texto": "Não autorizado."},
            {"papel": "erro", "texto": "Parado."},
        ],
    })
    assert ass["erro"] == "not found"
    assert ass["mensagens"][0]["texto"] == "Não autorizado."
    assert ass["mensagens"][1]["texto"] == "Not authorized."
    assert ass["mensagens"][2]["texto"] == "Stopped."

    ev_sys = traducao.evento("sistema", {
        "estado": "a placa mudou no disco",
        "motivo": "a.kicad_pcb. Esta simulação corre com a versão anterior: Reiniciar usa a nova.",
    })
    assert ev_sys["estado"] == "board changed on disk"
    assert ev_sys["motivo"] == "a.kicad_pcb. This simulation is running the previous version: Restart uses the new one."

    ev_pl = traducao.evento("placa", {"vista": False, "erro": "mudou no disco, mas não deu para ler: foo não existe"})
    assert ev_pl["erro"] == "changed on disk, but could not be read: foo does not exist"
