"""Leitura dos GPIOs no código do firmware (para a IA acertar o .pcb_sim)."""

from pathlib import Path

from pcbsim import pinos_firmware

EX = Path(__file__).resolve().parent.parent / "examples"


def test_exemplos_arduino():
    r = pinos_firmware.analisar(EX / "estacao" / "firmware")
    assert r.direcao(2) == "saida" and r.direcao(34) == "analogico"
    assert {u.papel for u in r.usos if u.gpio in (21, 22)} == {"i2c_sda", "i2c_scl"}
    r = pinos_firmware.analisar(EX / "reles-4-canais" / "firmware")
    assert r.direcao(0) == "entrada"
    assert all(r.direcao(g) == "saida" for g in (21, 19, 18, 5))  # tabela CANAIS[]
    assert not r.nao_resolvidos


def test_esp_idf(tmp_path):
    (tmp_path / "main").mkdir()
    (tmp_path / "main" / "pinos.h").write_text(
        "#pragma once\n#define PIN_AIR_P GPIO_NUM_16\n#define PIN_SDC  (gpio_num_t)8  // SDC\n"
        "static const gpio_num_t PIN_AUX = GPIO_NUM_17;\nconstexpr int CAN_TX = 4, CAN_RX = 5;\n"
    )
    (tmp_path / "main" / "main.c").write_text(
        '#include "pinos.h"\n'
        "void app_main(void) {\n"
        "  gpio_config_t s = {\n    .pin_bit_mask = (1ULL << PIN_AIR_P) | BIT64(15),\n    .mode = GPIO_MODE_OUTPUT,\n  };\n"
        "  gpio_config(&s);\n"
        "  gpio_config_t e = { .mode = GPIO_MODE_INPUT, .pin_bit_mask = 1ULL << PIN_AUX };\n"
        "  gpio_set_level(PIN_AIR_P, 1);\n"
        "  twai_general_config_t g = TWAI_GENERAL_CONFIG_DEFAULT(CAN_TX, CAN_RX, TWAI_MODE_NORMAL);\n"
        "  adc_oneshot_config_channel(adc, ADC_CHANNEL_7, &cfg);  /* gpio_set_level(3, 1) */\n"
        "  gpio_set_level(pinos[i], 0);\n"
        "}\n"
    )
    r = pinos_firmware.analisar(tmp_path, familia="esp32s3")
    assert r.direcao(16) == "saida" and r.direcao(15) == "saida"
    assert r.direcao(17) == "entrada"
    assert r.direcao(4) == "barramento" and {u.papel for u in r.usos if u.gpio == 5} == {"can_rx"}
    assert r.direcao(8) == "analogico"  # ADC1_CH7 = GPIO8 no S3
    assert r.direcao(3) is None  # estava num comentário
    assert any("pinos[i]" in e for e, _, _ in r.nao_resolvidos)
    assert "GPIO16 [saida]" in r.texto()


def _escreve(pasta, **ficheiros):
    for nome, texto in ficheiros.items():
        (pasta / f"{nome}.cpp").write_text(texto)


def test_o_mesmo_nome_em_dois_ficheiros(tmp_path):
    _escreve(tmp_path, a="static const int PINO = 4;\nvoid a() { pinMode(PINO, OUTPUT); }\n",
             b="static const int PINO = 15;\nvoid b() { pinMode(PINO, INPUT); }\n", c="void c() { digitalWrite(PINO, 1); }\n")
    r = pinos_firmware.analisar(tmp_path)
    assert r.direcao(4) == "saida" and r.direcao(15) == "entrada"
    assert [e for e, _, _ in r.nao_resolvidos] == ["digitalWrite(PINO, 1) → PINO"]


def test_pinos_de_outro_chip_num_if(tmp_path):
    _escreve(tmp_path, a="#if CONFIG_IDF_TARGET_ESP32S3\n#define LED 48\n#elif defined(CONFIG_IDF_TARGET_ESP32)\n#define LED 2\n#else\n"
             "#define LED 7\n#endif\n#ifndef CONFIG_IDF_TARGET_ESP32S3\nvoid x() { pinMode(13, OUTPUT); }\n#endif\n"
             "#ifdef VERSAO_B\n#define BUZ 4\n#else\n#define BUZ 5\n#endif\nvoid setup() { pinMode(LED, OUTPUT); pinMode(BUZ, OUTPUT); }\n")
    assert set(pinos_firmware.analisar(tmp_path, "esp32s3").por_gpio()) == {48}
    r = pinos_firmware.analisar(tmp_path, "esp32")
    assert set(r.por_gpio()) == {2, 13} and any("BUZ" in e for e, _, _ in r.nao_resolvidos)  # VERSAO_B não se sabe: não se adivinha


def test_ler_a_propria_saida_nao_e_conflito(tmp_path):
    _escreve(tmp_path, a="void setup() { pinMode(2, OUTPUT); pinMode(4, OUTPUT); pinMode(4, INPUT); }\n"
             "void loop() { digitalWrite(2, !digitalRead(2)); }\n")
    r = pinos_firmware.analisar(tmp_path)
    assert r.direcao(2) == "saida" and r.direcao(4) == "conflito"
