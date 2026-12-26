// Ponte entre a página Início (código do OrcaSlicer em orca/home.js) e o pcbsim.
// No OrcaSlicer, SendWXMessage() manda as mensagens ao C++ e a resposta volta por
// HandleStudio(); aqui as mesmas mensagens vão ao servidor local do pcbsim (inicio.py)
// e aos diálogos da janela (pywebview). Também tem os textos em português (ORCA_UI_STRINGS,
// que o orca/i18n.js usa) e os diálogos do pcbsim.
"use strict";

window.ORCA_UI_STRINGS = {
  home: "Início",
  prepare: "Preparar",
  simulate: "Simular",
  open_to_prepare: "Abre um projeto para o preparar",
  open_to_simulate: "Abre um projeto para simular",
  recent: "Projetos",
  recently_opened: "Projetos",
  workspace: "Espaço de trabalho",
  workspace_note: "Os projetos importados do KiCad ficam aqui. As pastas do KiCad e do firmware só são lidas, nunca alteradas.",
  new_project: "Novo projeto",
  create_new_project: "Importar do KiCad",
  open_project: "Abrir projeto",
  clear_all: "Limpar a lista",
  clear_all_confirm: "Tirar todos os projetos da lista? Os ficheiros ficam no disco.",
  search: "Procurar projetos",
  no_projects: "Ainda não há projetos",
  no_projects_hint: "Importa a pasta de um projeto KiCad, ou abre um .pcb_sim que já tenhas.",
  open: "Abrir",
  rename: "Mudar o nome…",
  open_containing_folder: "Mostrar no Finder",
  show_in_folder: "Mostrar no Finder",
  remove: "Tirar da lista",
  import_kicad: "Importar projeto KiCad",
  import_kicad_desc: "O pcbsim lê o esquemático e o cobre da PCB e cria o projeto de simulação (.pcb_sim) no espaço de trabalho.",
  kicad_folder: "Pasta do projeto KiCad (ou o .kicad_pro)",
  firmware_folder: "Pasta do firmware (opcional, se não estiver dentro da do KiCad)",
  project_name: "Nome do projeto (opcional)",
  project_name_hint: "por omissão, o nome do esquemático",
  choose: "Escolher…",
  reading_board: "A ler a placa…",
  cancel: "Cancelar",
  import: "Importar",
  open_pcb_sim: "Abrir ficheiro .pcb_sim",
  open_pcb_sim_desc: "O ficheiro fica onde está e passa a aparecer na lista de projetos.",
  add: "Acrescentar",
  rename_title: "Mudar o nome do projeto",
  name: "Nome",
  save: "Guardar",
  theme_light: "Tema claro",
  theme_dark: "Tema escuro",
  failed: "Não foi possível",
  ai_title: "IA (Claude Desktop)",
  ai_connect: "Ligar ao Claude Desktop",
};

const Pcbsim = { dados: { projetos: [], preferencias: {} }, porCaminho: new Map(), nomeAtual: null };
const pcbsimApi = () => (window.pywebview && window.pywebview.api) || null;

async function PcbsimPedir(caminho, corpo) {
  const opcoes = corpo === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) };
  const r = await fetch(caminho, opcoes);
  let j = {};
  try { j = await r.json(); } catch (_) { j = { erro: `erro ${r.status}` }; }
  if (!r.ok || j.erro) throw new Error(j.erro || `erro ${r.status}`);
  if (j.projetos) PcbsimGuardarDados(j);
  return j;
}

function PcbsimGuardarDados(j) {
  Pcbsim.dados = j;
  Pcbsim.porCaminho = new Map();
  for (const p of j.projetos) Pcbsim.porCaminho.set(p.placas[0].pcb_sim, p);
  document.getElementById("Raiz").textContent = j.raiz || "";
  document.getElementById("Versao").textContent = j.versao ? `pcbsim ${j.versao}` : "";
  PcbsimAplicarTema(j.preferencias && j.preferencias.tema);
  PcbsimMostrarAberto(j.aberto);
}

// Separadores Preparar e Simular: voltam ao projeto aberto (sem o ler outra vez).
function PcbsimMostrarAberto(aberto) {
  Pcbsim.aberto = aberto || null;
  const prep = document.getElementById("SepPreparar"), sim = document.getElementById("SepSimular");
  prep.disabled = sim.disabled = !aberto;
  prep.title = aberto ? `Preparar: ${aberto.nome}` : T("open_to_prepare", "Open a project to prepare it");
  sim.title = aberto ? (aberto.fase === "preparar" ? `Simular: ${aberto.nome}` : `${aberto.nome}: a simular`) : T("open_to_simulate", "Open a project to simulate");
  document.getElementById("ProjetoAberto").textContent = aberto ? aberto.nome : "";
}

function PcbsimIrProjeto(fase) {
  if (Pcbsim.aberto) location.href = `${Pcbsim.aberto.ir}?fase=${fase}`;
}

function PcbsimQuando(iso) {
  if (!iso) return "nunca aberto";
  const d = new Date(iso);
  const dias = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (dias <= 0) return `aberto hoje, ${d.toLocaleTimeString("pt-PT", { hour: "2-digit", minute: "2-digit" })}`;
  if (dias === 1) return "aberto ontem";
  if (dias < 7) return `aberto há ${dias} dias`;
  return `aberto a ${d.toLocaleDateString("pt-PT")}`;
}

function PcbsimEtiquetas(p) {
  const r = (p.placas[0] && p.placas[0].resumo) || {};
  const t = [];
  if (p.placas.length > 1) t.push({ text: `${p.placas.length} placas` });
  if (r.mcu) t.push({ text: r.mcu });
  const cobre = r.ilhas_cobre != null; // null: sem .kicad_pcb, só as ligações do esquemático
  if (r.erros) t.push({ text: `${r.erros} erro${r.erros > 1 ? "s" : ""}`, kind: "err" });
  else if (r.erros === 0) t.push(cobre ? { text: "cobre OK", kind: "ok" } : { text: "só esquemático", kind: "aviso" });
  if (r.firmware === false && r.mcu) t.push({ text: "sem firmware", kind: "aviso" });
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
      time: p.existe ? PcbsimQuando(p.aberto) : "ficheiro em falta",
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
  if (!e.ligado) texto = "As ferramentas do pcbsim ainda não estão no Claude Desktop.";
  else if (e.igual) texto = "Ligado a esta versão do pcbsim.";
  else texto = `Ligado a outro pcbsim (${(e.atual && e.atual.command) || "?"}).`;
  if (e.problema) texto += " " + e.problema;
  t.textContent = texto;
  t.classList.toggle("Problema", !!e.problema);
  b.removeAttribute("data-i18n"); // senão o TranslatePage da lista punha outra vez o texto de quem ainda não ligou
  b.textContent = !e.ligado ? T("ai_connect", "Connect to Claude Desktop") : e.igual ? "Ligar outra vez" : "Passar a esta versão";
}

async function PcbsimClaudeEstado() {
  try { PcbsimClaudeMostrar(await PcbsimPedir("/claude-desktop")); }
  catch (_) { document.getElementById("ClaudeEstado").textContent = "Não consegui ler a configuração do Claude Desktop."; }
}

function PcbsimClaudeLigar() {
  const e = Pcbsim.claude || {};
  const cmd = e.este ? `${e.este.command} ${e.este.args.join(" ")}` : "";
  PcbsimAviso("Ligar ao Claude Desktop",
    `Vou escrever a entrada "pcbsim" em ${e.config || "claude_desktop_config.json"} (${cmd}). O resto da configuração fica ` +
    "igual e guardo antes uma cópia do ficheiro ao lado dele. Depois fecha o Claude Desktop (⌘Q) e volta a abri-lo.",
    async () => {
      try {
        const j = await PcbsimPedir("/claude-desktop", {});
        PcbsimClaudeMostrar(j.estado);
        PcbsimAviso("Ligado ao Claude Desktop",
          `Fecha o Claude Desktop (⌘Q) e volta a abri-lo para ver as ferramentas do pcbsim.` +
          (j.copia ? ` A configuração anterior ficou em ${j.copia}.` : ""));
      } catch (err) {
        PcbsimAviso(T("failed", "Failed"), err.message);
        PcbsimClaudeEstado();
      }
    });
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
  if (api && typeof api.titulo === "function") api.titulo("pcbsim");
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
    document.getElementById("KErro").textContent = "Escolhe a pasta do projeto KiCad.";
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
      PcbsimAviso("Já importado", `Esta pasta do KiCad já está na lista como ${nomes}. Importar outra cópia?`,
        () => PcbsimImportarKicad(true));
      return;
    }
    PcbsimFechar("DlgKicad");
    ["KPasta", "KFirmware", "KNome"].forEach((i) => (document.getElementById(i).value = ""));
    PcbsimMostrarLista();
    if (j && (j.notas || []).length) PcbsimAviso("Projeto importado", j.notas.join("\n\n"));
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

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && kicadPedido) PcbsimCancelarKicad();
  if (e.key === "Escape") document.querySelectorAll(".Fundo").forEach((f) => (f.hidden = true));
  if (e.key === "Enter") {
    const aberto = [...document.querySelectorAll(".Fundo")].find((f) => !f.hidden);
    const ok = aberto && aberto.querySelector(".ButtonStyleConfirm");
    if (ok) ok.click();
  }
});
