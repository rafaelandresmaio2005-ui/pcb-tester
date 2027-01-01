// Tradução da interface do NeoSim (português e inglês), sem dependências externas.
// O servidor (estaticos.com_tema) injeta os textos do idioma escolhido em window.PCBSIM_I18N_DADOS
// e põe `lang` e `data-idioma` no <html> antes de a página aparecer.
"use strict";

(function () {
  const IDIOMAS = [
    ["pt", "PT", "Português"],
    ["en", "EN", "English"],
  ];
  const HTML_LANG = { pt: "pt-PT", en: "en" };

  function idioma() {
    const d = document.documentElement.dataset.idioma;
    return d === "en" ? "en" : "pt";
  }

  function locale() {
    return idioma() === "en" ? "en-US" : "pt-PT";
  }

  function dados() {
    return (typeof window.PCBSIM_I18N_DADOS === "object" && window.PCBSIM_I18N_DADOS) || {};
  }

  // Texto da chave `chave`, com substituição de {0}, {1}... ou %s (função para evitar padrões com $).
  function t(chave, ...args) {
    const mapa = dados();
    let texto = Object.prototype.hasOwnProperty.call(mapa, chave) ? String(mapa[chave]) : String(chave);
    if (args.length) {
      let idx = 0;
      texto = texto.replace(/\{(\d+)\}|%s/g, (_, n) => {
        const i = n !== undefined ? Number(n) : idx++;
        return i < args.length ? String(args[i]) : "";
      });
    }
    return texto;
  }

  function num(x, casas = 2) {
    const s = Number(x).toFixed(casas);
    return idioma() === "en" ? s : s.replace(".", ",");
  }

  function pl(n, um, varios) {
    return `${n} ${n === 1 ? um : varios}`;
  }

  function traduzirPagina(raiz = document) {
    raiz.querySelectorAll("[data-i18n]").forEach((el) => {
      const chave = el.dataset.i18n;
      const mapa = dados();
      if (!Object.prototype.hasOwnProperty.call(mapa, chave)) return;
      const noTexto = Array.from(el.childNodes).find((n) => n.nodeType === Node.TEXT_NODE && n.nodeValue.trim());
      if (noTexto) noTexto.nodeValue = mapa[chave];
      else el.insertBefore(document.createTextNode(mapa[chave]), el.firstChild);
    });
    ["title", "placeholder", "aria-label", "vazio"].forEach((attr) => {
      raiz.querySelectorAll(`[data-i18n-${attr}]`).forEach((el) => {
        const chave = el.getAttribute(`data-i18n-${attr}`);
        const mapa = dados();
        if (Object.prototype.hasOwnProperty.call(mapa, chave)) {
          el.setAttribute(attr === "vazio" ? "data-vazio" : attr, mapa[chave]);
        }
      });
    });
  }

  function atualizarSeletor(el) {
    if (!el) return;
    el.value = idioma();
    el.title = t("language_label");
    el.setAttribute("aria-label", t("language_label"));
  }

  function ligarSeletor(el, aoMudar) {
    if (!el) return;
    el.innerHTML = "";
    for (const [id, curto, nome] of IDIOMAS) {
      const o = document.createElement("option");
      o.value = id;
      o.textContent = `${curto} — ${nome}`;
      el.appendChild(o);
    }
    atualizarSeletor(el);
    el.addEventListener("change", async () => {
      const novo = el.value === "en" ? "en" : "pt";
      if (novo === idioma()) return;
      let j = null;
      try {
        const r = await fetch("/idioma", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ idioma: novo }),
        });
        if (r.ok) j = await r.json();
      } catch (_) {
        /* mantém na janela mesmo se o pedido falhar */
      }
      document.documentElement.dataset.idioma = novo;
      document.documentElement.lang = HTML_LANG[novo] || "pt-PT";
      if (j && j.textos) window.PCBSIM_I18N_DADOS = j.textos;
      atualizarSeletor(el);
      if (typeof aoMudar === "function") aoMudar(novo, j && j.textos);
    });
  }

  window.PcbsimI18n = { IDIOMAS, idioma, locale, t, num, pl, traduzirPagina, atualizarSeletor, ligarSeletor };
})();
