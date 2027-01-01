// Ponte entre a página Início (código do OrcaSlicer em orca/home.js) e o pcbsim.
// No OrcaSlicer, SendWXMessage() manda as mensagens ao C++ e a resposta volta por
// HandleStudio(); aqui as mesmas mensagens vão ao servidor local do pcbsim (inicio.py)
// e aos diálogos da janela (pywebview). Também tem os textos em português (ORCA_UI_STRINGS,
// que o orca/i18n.js usa) e os diálogos do pcbsim.
"use strict";

// Os textos vêm do catálogo injetado pelo servidor (ui/i18n/{pt,en}.json via estaticos.com_tema).
const _i18n = () => window.PcbsimI18n;
const _t = (k, ...a) => (_i18n() ? _i18n().t(k, ...a) : k);
window.ORCA_UI_STRINGS = window.PCBSIM_I18N_DADOS || {};

const Pcbsim = { dados: { projetos: [], preferencias: {} }, porCaminho: new Map(), nomeAtual: null };
const pcbsimApi = () => (window.pywebview && window.pywebview.api) || null;

async function PcbsimPedir(caminho, corpo) {
  const opcoes = corpo === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) };
  const r = await fetch(caminho, opcoes);
  let j = {};
  try { j = await r.json(); } catch (_) { j = { erro: _t("error_status", r.status) }; }
  if (!r.ok || j.erro) throw new Error(j.erro || _t("error_status", r.status));
  if (j.projetos) PcbsimGuardarDados(j);
  return j;
}

function PcbsimGuardarDados(j) {
  Pcbsim.dados = j;
  Pcbsim.porCaminho = new Map();
  for (const p of j.projetos) Pcbsim.porCaminho.set(p.placas[0].pcb_sim, p);
  document.getElementById("Raiz").textContent = j.raiz || "";
  document.getElementById("Versao").textContent = j.versao ? _t("version", j.versao) : "";
  PcbsimAplicarTema(j.preferencias && j.preferencias.tema);
  PcbsimMostrarAberto(j.aberto);
}

// Separadores Preparar e Simular: voltam ao projeto aberto (sem o ler outra vez).
function PcbsimMostrarAberto(aberto) {
  Pcbsim.aberto = aberto || null;
  const prep = document.getElementById("SepPreparar"), sim = document.getElementById("SepSimular");
  prep.disabled = sim.disabled = !aberto;
  prep.title = aberto ? _t("prepare_project_title", aberto.nome) : T("open_to_prepare", "Open a project to prepare it");
  sim.title = aberto ? (aberto.fase === "preparar" ? _t("simulate_project_title", aberto.nome) : _t("simulating_project_title", aberto.nome)) : T("open_to_simulate", "Open a project to simulate");
  document.getElementById("ProjetoAberto").textContent = aberto ? aberto.nome : "";
}

function PcbsimIrProjeto(fase) {
  if (Pcbsim.aberto) location.href = `${Pcbsim.aberto.ir}?fase=${fase}`;
}

function PcbsimQuando(iso) {
  if (!iso) return _t("never_opened");
  const d = new Date(iso);
  const loc = _i18n() ? _i18n().locale() : "pt-PT";
  const dias = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (dias <= 0) return _t("opened_today", d.toLocaleTimeString(loc, { hour: "2-digit", minute: "2-digit" }));
  if (dias === 1) return _t("opened_yesterday");
  if (dias < 7) return _t("opened_days_ago", dias);
  return _t("opened_on", d.toLocaleDateString(loc));
}

function PcbsimEtiquetas(p) {
  const r = (p.placas[0] && p.placas[0].resumo) || {};
  const t = [];
  if (p.placas.length > 1) t.push({ text: _t("boards_count", p.placas.length) });
  if (r.mcu) t.push({ text: r.mcu });
  const cobre = r.ilhas_cobre != null; // null: sem .kicad_pcb, só as ligações do esquemático
  if (r.erros) t.push({ text: `${r.erros} ${_t(r.erros > 1 ? "error_many" : "error_one")}`, kind: "err" });
  else if (r.avisos) t.push({ text: `${r.avisos} ${_t(r.avisos > 1 ? "warning_many" : "warning_one")}`, kind: "aviso" });
  else if (r.erros === 0 && cobre) t.push({ text: _t("no_warnings"), kind: "ok" });
  if (r.erros != null && !cobre) t.push({ text: _t("schematic_only"), kind: "aviso" });
  if (r.firmware === false && r.mcu) t.push({ text: _t("no_firmware"), kind: "aviso" });
  return t;
}

// Lista no formato do OrcaSlicer (get_recent_projects) para o ShowRecentFileList de orca/home.js.
function PcbsimMostrarLista() {
  const filtro = (document.getElementById("Procurar").value || "").trim().toLowerCase();
  const lista = Pcbsim.dados.projetos
    .filter((p) => !filtro || p.nome.toLowerCase().includes(filtro) || p.placas[0].pcb_sim.toLowerCase().includes(filtro))
    .map((p) => ({
      path: p.placas[0].pcb_sim,
      image: `/miniatura/${encodeURIComponent(p.id)}`,
      time: p.existe ? PcbsimQuando(p.aberto) : _t("missing_file"),
      project_name: p.nome,
      exists: p.existe,
      tags: PcbsimEtiquetas(p),
    }));
  document.getElementById("SemProjetos").hidden = Pcbsim.dados.projetos.length > 0;
  HandleStudio({ command: "get_recent_projects", response: lista });
  if (!Pcbsim.dados.projetos.length) $("#RecentClearAllBtn").hide();
}

async function PcbsimAtualizar() {
  try {
    await PcbsimPedir("/projetos");
  } catch (e) {
    PcbsimAviso(T("failed", "Failed"), e.message);
  }
  PcbsimMostrarLista();
  PcbsimClaudeEstado();
}

// --- Claude Desktop (servidor MCP) ------------------------------------------------------------
// Só lê a configuração; muda-a apenas quando se carrega no botão e se confirma (POST /claude-desktop).
function PcbsimClaudeMostrar(e) {
  Pcbsim.claude = e;
  const t = document.getElementById("ClaudeEstado"), b = document.getElementById("ClaudeLigar");
  let texto;
  if (!e.ligado) texto = _t("claude_not_connected");
  else if (e.igual) texto = _t("claude_connected_same");
  else texto = _t("claude_connected_other", (e.atual && e.atual.command) || "?");
  if (e.problema) texto += " " + e.problema;
  t.textContent = texto;
  t.classList.toggle("Problema", !!e.problema);
  b.removeAttribute("data-i18n"); // senão o TranslatePage da lista punha outra vez o texto de quem ainda não ligou
  b.textContent = !e.ligado ? T("ai_connect", "Connect to Claude Desktop") : e.igual ? _t("claude_reconnect") : _t("claude_switch");
}

async function PcbsimClaudeEstado() {
  try { PcbsimClaudeMostrar(await PcbsimPedir("/claude-desktop")); }
  catch (_) { document.getElementById("ClaudeEstado").textContent = _t("claude_read_error"); }
}

function PcbsimClaudeLigar() {
  const e = Pcbsim.claude || {};
  const cmd = e.este ? `${e.este.command} ${e.este.args.join(" ")}` : "";
  PcbsimAviso(_t("claude_connect_title"),
    _t("claude_connect_confirm", e.config || "claude_desktop_config.json", cmd),
    async () => {
      try {
        const j = await PcbsimPedir("/claude-desktop", {});
        PcbsimClaudeMostrar(j.estado);
        PcbsimAviso(_t("claude_connected_title"),
          _t("claude_connected_msg") + (j.copia ? _t("claude_backup_msg", j.copia) : ""));
      } catch (err) {
        PcbsimAviso(T("failed", "Failed"), err.message);
        PcbsimClaudeEstado();
      }
    });
}

// --- donativos ----------------------------------------------------------------------------------
// A página do GitHub Sponsors abre no browser do sistema; se não abrir, mostra-se o endereço.
async function PcbsimDonativo() {
  const api = pcbsimApi();
  let abriu = false;
  try { abriu = !!(api && await api.donativos()); } catch (_) { /* mostra-se o endereço */ }
  if (!abriu) PcbsimAviso(T("donate_title", "Support NeoSim"), _t("donate_error", Pcbsim.dados.donativos || _t("github_sponsors")));
}

function PcbsimFiltrar() { PcbsimMostrarLista(); }

// --- o que o OrcaSlicer mandava ao C++ ---------------------------------------------------
function SendWXMessage(strMsg) {
  let m;
  try { m = JSON.parse(strMsg); } catch (_) { return; }
  const dados = m.data || {};
  const p = dados.path ? Pcbsim.porCaminho.get(dados.path) : null;
  switch (m.command) {
    case "get_recent_projects":
      PcbsimAtualizar();
      break;
    case "homepage_newproject":
      PcbsimAbrir("DlgKicad");
      break;
    case "homepage_openproject":
      PcbsimAbrirPcbSim();
      break;
    case "homepage_open_recentfile":
      if (p) PcbsimAbrirProjeto(p);
      break;
    case "homepage_explore_recentfile":
      if (p && pcbsimApi()) pcbsimApi().mostrar(p.placas[0].pcb_sim);
      break;
    case "homepage_rename_recentfile":
      if (p) { Pcbsim.nomeAtual = p.id; document.getElementById("NNome").value = p.nome; PcbsimAbrir("DlgNome"); }
      break;
    case "homepage_delete_recentfile":
      if (p) PcbsimPedir("/remover", { id: p.id }).then(PcbsimMostrarLista, (e) => { PcbsimAviso(T("failed", "Failed"), e.message); PcbsimAtualizar(); });
      break;
    case "homepage_delete_all_recentfile":
      PcbsimPedir("/limpar", {}).then(PcbsimMostrarLista, (e) => { PcbsimAviso(T("failed", "Failed"), e.message); PcbsimAtualizar(); });
      break;
  }
}

let pcbsimAbrindo = false;
async function PcbsimAbrirProjeto(p) {
  if (pcbsimAbrindo) return;
  pcbsimAbrindo = true;
  document.body.style.cursor = "progress";
  try {
    // O servidor lê o projeto (KiCad, cobre, placa 3D) e a janela passa ao Preparar.
    const j = await PcbsimPedir("/abrir", { id: p.id });
    if (j.ir) { location.href = j.ir; return; }
  } catch (e) {
    PcbsimAviso(T("failed", "Failed"), e.message);
  }
  pcbsimAbrindo = false;
  document.body.style.cursor = "";
}
window.pcbsimErro = (texto) => PcbsimAviso(T("failed", "Failed"), texto);
document.addEventListener("DOMContentLoaded", () => {
  const erro = new URLSearchParams(location.search).get("erro"); // a app não conseguiu abrir o ficheiro do Finder
  if (!erro) return;
  history.replaceState(null, "", location.pathname);
  PcbsimAviso(T("failed", "Failed"), erro);
});
window.addEventListener("pywebviewready", () => {
  const api = pcbsimApi();
  if (api && typeof api.titulo === "function") api.titulo("NeoSim");
});

async function PcbsimAbrirPcbSim() {
  const api = pcbsimApi();
  if (!api) { PcbsimAbrir("DlgPcbsim"); return; }
  const f = await api.escolher_pcb_sim();
  if (!f) return;
  try { const j = await PcbsimPedir("/importar-pcb_sim", { ficheiro: f }); PcbsimMostrarLista(); PcbsimAbrirProjeto({ id: j.projeto }); }
  catch (e) { PcbsimAviso(T("failed", "Failed"), e.message); }
}

// --- diálogos -------------------------------------------------------------------------------
function PcbsimAbrir(id) {
  const d = document.getElementById(id);
  d.hidden = false;
  d.querySelectorAll(".Erro").forEach((e) => (e.textContent = ""));
  const i = d.querySelector("input");
  if (i) setTimeout(() => i.focus(), 0);
}
function PcbsimFechar(id) { document.getElementById(id).hidden = true; }

function PcbsimAviso(titulo, texto, aoConfirmar) {
  document.getElementById("AvisoTitulo").textContent = titulo;
  document.getElementById("AvisoTexto").textContent = texto;
  document.getElementById("AvisoCancelar").hidden = !aoConfirmar;
  document.getElementById("AvisoOk").onclick = () => { PcbsimFechar("DlgAviso"); if (aoConfirmar) aoConfirmar(); };
  PcbsimAbrir("DlgAviso");
}
function PcbsimConfirmar(texto, aoConfirmar) { PcbsimAviso(T("clear_all", "Clear all"), texto, aoConfirmar); }

async function PcbsimEscolher(fn, campo) {
  const api = pcbsimApi();
  if (!api) return;
  const r = await api[fn]();
  if (r) document.getElementById(campo).value = r;
}

async function PcbsimAcao(botao, erroId, fn) {
  const b = document.getElementById(botao);
  if (b && b.classList.contains("ButtonStyleDisabled")) return;
  if (b) { b.classList.remove("ButtonStyleConfirm"); b.classList.add("ButtonStyleDisabled"); }
  document.getElementById(erroId).textContent = "";
  try { await fn(); }
  catch (e) { document.getElementById(erroId).textContent = e.message; }
  finally { if (b) { b.classList.add("ButtonStyleConfirm"); b.classList.remove("ButtonStyleDisabled"); } }
}

// Importação a decorrer: o Cancelar larga-a (o servidor não escreve nada) e solta o diálogo.
let kicadPedido = null;
function PcbsimKicadLivre() {
  kicadPedido = null;
  document.getElementById("KOcupado").hidden = true;
  const b = document.getElementById("KOk");
  b.classList.add("ButtonStyleConfirm"); b.classList.remove("ButtonStyleDisabled");
}
function PcbsimCancelarKicad() {
  if (kicadPedido) {
    fetch("/cancelar-importar", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pedido: kicadPedido }) }).catch(() => {});
    PcbsimKicadLivre();
  }
  PcbsimFechar("DlgKicad");
}

function PcbsimImportarKicad(duplicar) {
  if (kicadPedido) return;
  if (!document.getElementById("KPasta").value.trim()) {
    document.getElementById("KErro").textContent = _t("choose_kicad_error");
    return;
  }
  const pedido = `${Date.now()}-${Math.random()}`;
  PcbsimAcao("KOk", "KErro", async () => {
    document.getElementById("KOcupado").hidden = false;
    kicadPedido = pedido;
    let j;
    try {
      j = await PcbsimPedir("/importar-kicad", {
        pasta: document.getElementById("KPasta").value,
        firmware: document.getElementById("KFirmware").value,
        nome: document.getElementById("KNome").value,
        duplicar: duplicar === true,
        pedido,
      });
    } catch (e) {
      if (kicadPedido !== pedido) return; // cancelada: a resposta já não interessa
      PcbsimKicadLivre();
      throw e;
    }
    if (kicadPedido !== pedido) { PcbsimMostrarLista(); return; } // cancelada tarde demais: já ficou na lista
    PcbsimKicadLivre();
    if (j && j.duplicado) {
      // Esta pasta já está na lista: confirmar antes de criar outra cópia.
      const nomes = j.duplicado.map((p) => `«${p.nome}»`).join(", ");
      PcbsimAviso(_t("already_imported_title"), _t("already_imported_msg", nomes),
        () => PcbsimImportarKicad(true));
      return;
    }
    PcbsimFechar("DlgKicad");
    ["KPasta", "KFirmware", "KNome"].forEach((i) => (document.getElementById(i).value = ""));
    PcbsimMostrarLista();
    if (j && (j.notas || []).length) PcbsimAviso(_t("project_imported_title"), j.notas.join("\n\n"));
  });
}

function PcbsimAcrescentar() {
  PcbsimAcao(null, "PErro", async () => {
    const j = await PcbsimPedir("/importar-pcb_sim", { ficheiro: document.getElementById("PFicheiro").value });
    PcbsimFechar("DlgPcbsim");
    document.getElementById("PFicheiro").value = "";
    PcbsimMostrarLista();
    PcbsimAbrirProjeto({ id: j.projeto });
  });
}

function PcbsimRenomear() {
  PcbsimAcao(null, "NErro", async () => {
    await PcbsimPedir("/renomear", { id: Pcbsim.nomeAtual, nome: document.getElementById("NNome").value });
    PcbsimFechar("DlgNome");
    PcbsimMostrarLista();
  });
}

const ICONE_SOL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>';
const ICONE_LUA = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/></svg>';
// --- tema -------------------------------------------------------------------------------------
function PcbsimAplicarTema(t) {
  const claro = t === "claro";
  document.documentElement.dataset.tema = claro ? "claro" : "escuro";
  const b = document.getElementById("BotaoTema");
  if (!b) return;
  // Botão só com ícone (como os da barra do OrcaSlicer): a lua passa ao escuro, o sol ao claro.
  const texto = claro ? T("theme_dark", "Dark theme") : T("theme_light", "Light theme");
  b.title = texto;
  b.setAttribute("aria-label", texto);
  b.innerHTML = claro ? ICONE_LUA : ICONE_SOL;
}

async function PcbsimMudarTema() {
  const novo = document.documentElement.dataset.tema === "claro" ? "escuro" : "claro";
  PcbsimAplicarTema(novo);
  try { await PcbsimPedir("/tema", { tema: novo }); } catch (_) { /* fica só nesta janela */ }
}

document.addEventListener("DOMContentLoaded", () => {
  if (!_i18n()) return;
  _i18n().ligarSeletor(document.getElementById("BotaoIdioma"), (_novo, textos) => {
    window.ORCA_UI_STRINGS = textos || window.PCBSIM_I18N_DADOS || {};
    if (typeof TranslatePage === "function") TranslatePage();
    _i18n().traduzirPagina();
    if (Pcbsim.dados && Pcbsim.dados.versao) document.getElementById("Versao").textContent = _t("version", Pcbsim.dados.versao);
    PcbsimAplicarTema(document.documentElement.dataset.tema);
    PcbsimMostrarAberto(Pcbsim.aberto);
    PcbsimMostrarLista();
    if (Pcbsim.claude) PcbsimClaudeMostrar(Pcbsim.claude);
  });
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && kicadPedido) PcbsimCancelarKicad();
  if (e.key === "Escape") document.querySelectorAll(".Fundo").forEach((f) => (f.hidden = true));
  if (e.key === "Enter" && !(e.target.closest && e.target.closest("button"))) { // num botão, o Enter é desse botão
    const aberto = [...document.querySelectorAll(".Fundo")].find((f) => !f.hidden);
    const ok = aberto && aberto.querySelector(".ButtonStyleConfirm");
    if (ok) ok.click();
  }
});
