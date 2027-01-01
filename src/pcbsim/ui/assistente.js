// Painel do assistente: a conversa com a IA ao lado da placa (assistente.py, docs/assistente.md).
// Não depende do app.js. O texto da IA entra sempre como texto (textContent), nunca como HTML.

const t = (k, ...a) => (window.PcbsimI18n ? window.PcbsimI18n.t(k, ...a) : k);
const FERRAMENTAS_IDS = [
  "formato", "listar_perifericos", "procurar_componente", "ler_datasheet", "guardar_ficha",
  "modelos_spice_em_falta", "modelos3d_em_falta", "associar_modelo3d", "propor_modelo3d", "guardar_modelo3d",
  "medir", "netlist_spice", "temperaturas", "inspecionar_placa", "pinos_firmware",
  "criar_pcb_sim", "ler_pcb_sim", "validar_pcb_sim", "escrever_pcb_sim",
  "testar_placa", "simular", "correr_cenarios", "escrever_cenarios",
];
const FERRAMENTAS = new Set(FERRAMENTAS_IDS);
const IDEIAS = ["ass_idea_1", "ass_idea_2", "ass_idea_3"];

const botao = document.getElementById("assistente-abrir");
const el = (tag, cls, texto) => { const e = document.createElement(tag); if (cls) e.className = cls; if (texto != null) e.textContent = texto; return e; };
const nomeDe = (f) => (FERRAMENTAS.has(f) ? t(`ass_tool_${f}`) : f.replaceAll("_", " "));

const painel = el("section");
painel.id = "assistente"; painel.hidden = true; painel.setAttribute("aria-label", t("ass_title"));
const topo = el("div", "TopoAss"), conta = el("span");
const nova = el("button", "mini", t("ass_new_chat")), fechar = el("button", "fechar", "✕");
fechar.title = t("close"); fechar.setAttribute("aria-label", t("ass_close_aria"));
topo.append(el("b", "", t("ass_title")), conta, nova, fechar);
const conversa = el("div"); conversa.id = "ass-conversa"; conversa.setAttribute("aria-live", "polite");
const pedido = el("div"); pedido.id = "ass-pedido"; pedido.hidden = true;
const escrever = el("form"); escrever.id = "ass-escrever";
const texto = el("textarea"); texto.placeholder = t("ass_placeholder"); texto.setAttribute("aria-label", t("ass_message_aria"));
const enviar = el("button", "mini prim", t("ass_send")); enviar.type = "submit";
escrever.append(texto, enviar);
painel.append(topo, conversa, pedido, escrever);
document.body.append(painel);

let S = { n: -1, mensagens: [], pedido: [], ocupado: false, ia: null }, visto = "", relogio = 0;

async function pedir(caminho, corpo) {
  const r = await fetch(caminho, corpo === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
  const d = await r.json();
  if (!r.ok) throw new Error(d.erro || t("ass_no_response"));
  return d;
}

async function agir(caminho, corpo = {}) {
  try { mostrar(await pedir(caminho, corpo)); return true; } catch (e) { conversa.append(el("div", "erro", e.message)); conversa.scrollTop = conversa.scrollHeight; return false; }
}

// Só pergunta enquanto há uma resposta a chegar, e nunca antes de a anterior voltar.
async function seguir() {
  clearTimeout(relogio);
  if (painel.hidden) return;
  try { mostrar(await pedir("/assistente")); } catch { /* a janela está a fechar */ }
}

// --- texto da IA: parágrafos, listas, negrito e código
function emLinha(pai, s) {
  for (const p of s.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
    if (p.length > 2 && p.startsWith("`") && p.endsWith("`")) pai.append(el("code", "", p.slice(1, -1)));
    else if (p.length > 4 && p.startsWith("**") && p.endsWith("**")) pai.append(el("b", "", p.slice(2, -2)));
    else if (p) pai.append(p);
  }
  return pai;
}
function formatar(s) {
  const raiz = el("div");
  s.split(/^```.*$/m).forEach((troco, i) => {
    if (i % 2) { const pre = el("pre"); pre.append(el("code", "", troco.replace(/^\n|\n$/g, ""))); raiz.append(pre); return; }
    let lista = null, par = null;
    for (const linha of troco.split("\n")) {
      const item = linha.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/), titulo = linha.match(/^#{1,6}\s+(.*)$/);
      if (item) {
        const tipo = item[1] ? "OL" : "UL";
        if (!lista || lista.tagName !== tipo) { lista = el(tipo.toLowerCase()); if (item[1]) lista.start = +item[1]; raiz.append(lista); }
        lista.append(emLinha(el("li"), item[2])); par = null;
      } else if (titulo) { const p = el("p"); p.append(emLinha(el("b"), titulo[1].replaceAll("**", ""))); raiz.append(p); lista = par = null; }
      else if (!linha.trim()) par = null;
      else { lista = null; if (par) par.append(el("br")); else { par = el("p"); raiz.append(par); } emLinha(par, linha); }
    }
  });
  return raiz;
}

// --- desenho
function vazio() {
  const v = el("div", "vazio"), c = S.ia;
  const verificar = el("button", "mini", t("ass_check_again")); verificar.onclick = () => agir("/assistente/verificar");
  const linha = el("div", "linha");
  if (!c) v.append(el("p", "", t("ass_searching")));
  else if (!c.instalado || c.antigo) {
    const cmd = c.antigo ? c.atualizar : c.instalar, copiar = el("button", "mini prim", t("ass_copy_cmd"));
    copiar.onclick = async () => { try { await navigator.clipboard.writeText(cmd); copiar.textContent = t("ass_copied"); } catch { getSelection().selectAllChildren(pre); } };
    const pre = el("pre"); pre.append(el("code", "", cmd));
    v.append(el("p", "", c.antigo ? t("ass_too_old", c.programa, c.versao) : t("ass_missing_cli", c.programa, c.nome)), pre);
    linha.append(copiar, verificar); v.append(linha);
  } else if (c.problema) { v.append(el("p", "", c.problema)); linha.append(verificar); v.append(linha); }
  else if (!c.sessao) {
    const entrar = el("button", "mini prim", t("ass_login_btn")); entrar.onclick = () => agir("/assistente/entrar");
    v.append(el("p", "", t("ass_no_session", c.programa)));
    linha.append(entrar, verificar); v.append(linha);
  } else {
    v.append(el("p", "", t("ass_intro", c.nome)),
      el("p", "", c.paga_a_parte ? t("ass_privacy_api", c.destino, c.programa) : t("ass_privacy_sub", c.destino)));
    if (c.paga_a_parte) {
      const trocar = el("button", "mini", t("ass_use_sub")); trocar.title = t("ass_use_sub_title", c.programa);
      trocar.onclick = () => agir("/assistente/entrar"); linha.append(trocar, verificar); v.append(linha);
    }
    for (const k of IDEIAS) { const txt = t(k), b = el("button", "ideia", txt); b.onclick = () => agir("/assistente/enviar", { texto: txt }); v.append(b); }
  }
  return v;
}

function mensagem(m) {
  const d = el("div", m.papel);
  for (const p of m.partes) {
    if (p.tipo === "ferramenta") {
      const mau = p.estado === "erro" || p.estado === "por autorizar", sinal = { feito: "✓", "a correr": "…", erro: "✕" }[p.estado] || "–";
      d.append(el("div", "passo" + (mau ? " mau" : ""), `${sinal} ${nomeDe(p.nome)}${p.estado === "erro" ? t("ass_step_err") : p.estado === "por autorizar" ? t("ass_step_auth") : ""}`));
    } else if (p.tipo === "aviso") d.append(el("div", "erro", p.texto));
    else if (m.papel === "ia") d.append(formatar(p.texto));
    else d.append(m.papel === "nota" ? p.texto.replace(/[a-z0-9]+(_[a-z0-9]+)+/g, (f) => (FERRAMENTAS.has(f) ? nomeDe(f) : f)) : p.texto);
  }
  return d;
}

function mostrar(d) {
  S = d;
  const c = S.ia, pronto = !!(c && c.instalado && !c.antigo && !c.problema && c.sessao);
  const programa = c && c.instalado ? `${c.programa} ${c.versao}` : "", paga = c && c.conta ? c.conta + (c.paga_a_parte ? t("ass_paid_extra") : "") : "";
  conta.textContent = programa && (paga || programa); // o programa e a versão só no título: com «Conversa nova» não cabia tudo
  conta.title = [programa, programa && paga].filter(Boolean).join(", ");
  nova.hidden = !S.mensagens.length;
  texto.disabled = !pronto;
  enviar.textContent = t(S.ocupado ? "ass_stop" : "ass_send");
  enviar.disabled = !pronto && !S.ocupado;
  if (visto !== String(S.n)) {
    const noFundo = conversa.scrollHeight - conversa.scrollTop - conversa.clientHeight < 40;
    visto = String(S.n);
    conversa.replaceChildren(...(S.mensagens.length ? S.mensagens.map(mensagem) : [vazio()]));
    if (S.mensagens.length && c && !pronto) conversa.append(vazio()); // a sessão acabou a meio
    if (S.ocupado) conversa.append(el("div", "pensar", t("ass_thinking")));
    if (noFundo) conversa.scrollTop = conversa.scrollHeight;
    pedido.hidden = !S.pedido.length;
    if (S.pedido.length) {
      const sim = el("button", "mini prim", t("ass_allow")), nao = el("button", "mini", t("ass_deny")), linha = el("div", "linha");
      sim.onclick = () => agir("/assistente/autorizar"); nao.onclick = () => agir("/assistente/recusar");
      linha.append(sim, nao);
      pedido.replaceChildren(el("b", "", t("ass_asks_auth")), ...S.pedido.map((p) => {
        const x = el("details"); x.open = true; x.append(el("summary", "", nomeDe(p.nome)), el("pre", "", p.detalhe)); return x;
      }), linha);
    }
  }
  clearTimeout(relogio);
  if (S.ocupado || !c) relogio = setTimeout(seguir, 300);
}

// --- botões
function abrir(sim) {
  painel.hidden = !sim;
  document.body.classList.toggle("com-assistente", sim);
  botao.setAttribute("aria-expanded", String(sim));
  try { localStorage.setItem("assistente", sim ? "1" : ""); } catch { /* sem armazenamento */ }
  if (!sim) { clearTimeout(relogio); botao.focus(); return; }
  visto = "";
  seguir();
  if (!S.ia) agir("/assistente/verificar");
  texto.focus();
}
botao.onclick = () => abrir(painel.hidden);
fechar.onclick = () => abrir(false);
nova.onclick = () => agir("/assistente/nova");
escrever.onsubmit = async (e) => {
  e.preventDefault();
  if (S.ocupado) { agir("/assistente/parar"); return; }
  const t = texto.value.trim();
  if (t && await agir("/assistente/enviar", { texto: t })) { texto.value = ""; conversa.scrollTop = conversa.scrollHeight; }
};
texto.onkeydown = (e) => { // Enter envia, Shift+Enter muda de linha (e o Enter de um acento a meio não envia)
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!S.ocupado) escrever.requestSubmit(); }
};

pedir("/assistente").then((d) => { // sem assistente (uma simulação sem a janela única) o botão não aparece
  botao.hidden = false; S = d;
  let aberto = ""; try { aberto = localStorage.getItem("assistente"); } catch { /* sem armazenamento */ }
  if (aberto) abrir(true);
}).catch(() => {});
