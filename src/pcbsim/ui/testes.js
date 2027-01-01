// Aba Testes: o resultado de POST /testar (testar_placa.py) em listas por estado, o que falhou primeiro e o que
// passou no fim, fechado e por área. E o que mudou desde outra versão da placa: a `comparacao` do mesmo pedido
// (comparar_placa.py, versoes_placa.py).

const _PADRAO_PT = {
  ts_title_falhou: "Falhou", ts_title_ver: "A ver", ts_title_nao_testado: "Não testado", ts_title_passou: "Passou",
  ts_count_falhou: "falhou", ts_count_ver: "a ver", ts_count_nao_testado: "não testado", ts_count_passou: "passou",
  ts_to_test: "Para testar", ts_fold_stopped: "Deixaram de se testar", ts_fold_started: "Passaram a testar-se",
  ts_fold_untested_new: "Não se testam", ts_fold_pass_new: "Passam", ts_fold_untested_old: "Não se testavam",
  ts_fold_pass_old: "Passavam", ts_fold_still_pass: "Continuam a passar", ts_before: "Antes", ts_now: "Agora",
  ts_none_changed: "Nenhuma prova mudou desde esta versão da placa.",
  ts_none_state_changed: "Nenhuma prova mudou de estado desde esta versão da placa.",
  ts_small_one: "{0} prova que passa mudou pouco de valor", ts_small_many: "{0} provas que passam mudaram pouco de valor",
  ts_still_one: "{0} problema continua por resolver, como antes. Vê-o em Tudo",
  ts_still_many: "{0} problemas continuam por resolver, como antes. Vê-os em Tudo",
  ts_worse_one: "pior", ts_worse_many: "piores", ts_resolved_one: "resolvido", ts_resolved_many: "resolvidos",
  ts_better_one: "melhor", ts_better_many: "melhores", ts_diff_one: "diferença", ts_diff_many: "diferenças",
  ts_no_state_change: "Nenhum estado mudou", ts_nothing_changed: "Nada mudou", ts_today: "hoje", ts_yesterday: "ontem",
  ts_failed_one: "falhou", ts_failed_many: "falharam", ts_ver_suffix: "{0} a ver", ts_no_problems: "sem problemas",
  ts_scen_running: "A correr os cenários: {0} de {1}.", ts_scen_one: "cenário", ts_scen_many: "cenários",
  ts_scen_ran: "{0} do firmware, corridos às {1}.", ts_scen_pending: "{0} do firmware por correr.",
};
const _i18n = () => (typeof window !== "undefined" ? window.PcbsimI18n : null);
const t = (k, ...a) => (_i18n() ? _i18n().t(k, ...a) : (_PADRAO_PT[k] || k).replace(/\{(\d+)\}/g, (_, i) => String(a[Number(i)] ?? "")));
const _loc = () => (_i18n() ? _i18n().locale() : "pt-PT");
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const maiuscula = (t) => t.slice(0, 1).toUpperCase() + t.slice(1);
const ponto = (t) => (/[.!?…]$/.test(t) ? t : `${t}.`);
const quantos = (n, um, varios) => `${n} ${n === 1 ? um : varios}`;

const svg = (d) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
export const ICONES = {
  falhou: svg('<circle cx="12" cy="12" r="9.5"/><path d="m8.5 8.5 7 7M15.5 8.5l-7 7"/>'),
  ver: svg('<circle cx="12" cy="12" r="9.5"/><path d="M12 7v6M12 16.5v.1"/>'),
  nao_testado: svg('<circle cx="12" cy="12" r="9.5" stroke-dasharray="3.4 2.6"/><path d="M8.5 12h7"/>'),
  info: svg('<circle cx="12" cy="12" r="9.5"/><path d="M12 11.5V17M12 7.5v.1"/>'),
  passou: svg('<path d="m5 12.5 4.5 4.5L19 7.5"/>'),
};
const ORDEM_ESTADOS = ["falhou", "ver", "nao_testado", "passou"];
const tituloEstado = (e) => t(`ts_title_${e}`);
const contaEstado = (e) => t(`ts_count_${e}`);

export const contas = (d) => ORDEM_ESTADOS.map((e) =>
  `<button type="button" class="${e}${d.contagem[e] ? "" : " zero"}" data-ir="${e}" ${d.contagem[e] ? "" : "disabled"}><b>${d.contagem[e]}</b><span>${esc(contaEstado(e))}</span></button>`).join("");

const nota = (rotulo, t) => (t ? `<p>${rotulo ? `<b>${rotulo}:</b> ` : ""}${esc(rotulo ? ponto(t) : maiuscula(ponto(t)))}</p>` : "");

function linha(p, i, escolhida, texto = esc(maiuscula(p.motivo)), mais = "") {
  mais += nota("", p.como) + nota(t("ts_to_test"), p.falta);
  return `<li class="${p.estado}"><button type="button" data-i="${i}" aria-expanded="${i === escolhida}">${ICONES[p.estado]}<span class="t">${esc(p.titulo)}</span><span class="m">${texto}</span></button>` +
    (mais ? `<div class="Mais" ${i === escolhida ? "" : "hidden"}>${mais}</div>` : "") + "</li>";
}

const seccao = (classe, titulo, n, dentro) => `<section class="${classe}" id="ts-${classe}"><h4>${titulo}<span>${n}</span></h4>${dentro}</section>`;

// Linhas que ficam fechadas; `abertas` são as chaves das que se abriram.
const dobra = (chave, estado, nome, linhas, abertas) =>
  `<details class="${estado}" data-dobra="${esc(chave)}" ${abertas.has(chave) ? "open" : ""}><summary>${ICONES[estado]}<span>${esc(nome)}</span><small>${linhas.length}</small></summary><ul>${linhas.join("")}</ul></details>`;

const notas = (l) => (l.length ? `<div class="Notas">${l.map((n) => `<p>${esc(ponto(n))}</p>`).join("")}</div>` : "");

export function listas(d, escolhida, abertas) {
  let html = "";
  const provas = d.provas.map((p, i) => [p, i]), linhas = (l) => l.map(([p, i]) => linha(p, i, escolhida));
  for (const e of ["falhou", "ver", "nao_testado"]) {
    const l = provas.filter(([p]) => p.estado === e);
    if (l.length) html += seccao(e, tituloEstado(e), l.length, `<ul>${linhas(l).join("")}</ul>`);
  }
  const passou = provas.filter(([p]) => p.estado === "passou");
  if (passou.length) {
    html += seccao("passou", tituloEstado("passou"), passou.length, Object.entries(d.areas).map(([a, nome]) => {
      const l = passou.filter(([p]) => p.area === a);
      return l.length ? dobra(a, "passou", nome, linhas(l), abertas) : "";
    }).join(""));
  }
  return html + notas(d.notas);
}

// --- o que mudou -------------------------------------------------------------------------------------------------

const MUDARAM = ["pior", "resolvido", "melhor", "novo", "desapareceu"]; // o estado, e não só o valor
// As que enchem a lista sem pedir nada ficam fechadas quando são muitas (um rail cortado deixa dezenas por testar).
const DOBRAS = {
  pior: { nao_testado: "ts_fold_stopped" },
  melhor: { passou: "ts_fold_started" },
  novo: { nao_testado: "ts_fold_untested_new", passou: "ts_fold_pass_new" },
  desapareceu: { nao_testado: "ts_fold_untested_old", passou: "ts_fold_pass_old" },
  valor: { passou: "ts_fold_still_pass" },
};
const POUCAS = 3;

// O problema que se resolveu e o que já não aparece são de antes; o resto é o que há agora.
const de_antes = (m) => ["resolvido", "desapareceu", "por_correr"].includes(m.tipo);
const estado = (m) => (m.tipo === "resolvido" ? "passou" : (m.agora || m.antes).estado);

function mudanca(m, i, escolhida) {
  const [antes, agora] = m.textos, foi = de_antes(m), p = m.agora || m.antes;
  return linha({ ...p, titulo: m.titulo, estado: estado(m) }, i, escolhida, `<em>${esc(maiuscula(ponto(m.frase)))}</em> ${esc(foi ? `${t("ts_before")}: ${antes}` : maiuscula(agora))}`,
    foi ? nota(t("ts_now"), agora) : nota(t("ts_before"), antes));
}

export function mudancas(d, escolhida, abertas) {
  const c = d.comparacao;
  let html = notas(c.notas), vistas = 0;
  for (const [tipo, nome] of Object.entries(c.tipos)) {
    const l = c.diferencas.map((m, i) => [m, i]).filter(([m]) => m.tipo === tipo), linhas = (x) => x.map(([m, i]) => mudanca(m, i, escolhida));
    if (!l.length || tipo === "continua") continue;
    const fechadas = Object.entries(DOBRAS[tipo] || {}).map(([e, chave]) => [e, t(chave), l.filter(([m]) => estado(m) === e)]).filter(([, , x]) => x.length > POUCAS);
    const a_vista = l.filter((x) => !fechadas.some(([, , f]) => f.includes(x)));
    html += seccao(tipo, nome, l.length, (a_vista.length ? `<ul>${linhas(a_vista).join("")}</ul>` : "") + fechadas.map(([e, n, x]) => dobra(`${tipo} ${e}`, e, n, linhas(x), abertas)).join(""));
    vistas += l.length;
  }
  if (!vistas) html += `<p class="Nada">${esc(t(c.pequenas ? "ts_none_state_changed" : "ts_none_changed"))}</p>`;
  const n = c.contagem.continua;
  return html + notas([
    ...(c.pequenas ? [t(c.pequenas === 1 ? "ts_small_one" : "ts_small_many", c.pequenas)] : []),
    ...(n ? [t(n === 1 ? "ts_still_one" : "ts_still_many", n)] : []),
  ]);
}

export const mudou = (c) => MUDARAM.some((t) => c.contagem[t]);

export function resumo(c) {
  const chaves = { pior: ["ts_worse_one", "ts_worse_many"], resolvido: ["ts_resolved_one", "ts_resolved_many"], melhor: ["ts_better_one", "ts_better_many"] };
  const partes = Object.entries(chaves).filter(([k]) => c.contagem[k])
    .map(([k, [um, varios]]) => `<span class="${k}">${quantos(c.contagem[k], t(um), t(varios))}</span>`);
  const outras = c.diferencas.filter((m) => m.tipo !== "continua").length;
  return partes.join(", ") || (outras ? quantos(outras, t("ts_diff_one"), t("ts_diff_many")) : t(c.pequenas ? "ts_no_state_change" : "ts_nothing_changed"));
}

// "2026-12-30 10:42" -> "hoje, 10:42"
export function gravada(txt, agora = new Date()) {
  const d = new Date(txt.replace(" ", "T")), dias = Math.round((new Date(agora).setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  if (Number.isNaN(dias)) return txt;
  const dia = dias === 0 ? t("ts_today") : dias === 1 ? t("ts_yesterday") : d.toLocaleDateString(_loc(), { day: "numeric", month: "numeric", ...(dias > 300 ? { year: "numeric" } : {}) });
  return `${dia}, ${txt.slice(11)}`;
}

export const versoes = (c) => c.versoes.map((v) => {
  const tem = [v.falhou && quantos(v.falhou, t("ts_failed_one"), t("ts_failed_many")), v.ver && t("ts_ver_suffix", v.ver)].filter(Boolean).join(", ") || t("ts_no_problems");
  return `<option value="${esc(v.id)}">${esc(gravada(v.gravada))} (${tem})</option>`;
}).join("");

// ------------------------------------------------------------------------------------------------------------------

export function cenarios(c) {
  if (c.a_correr) return t("ts_scen_running", c.feitos, c.total);
  if (c.erro) return maiuscula(ponto(c.erro));
  if (!c.nomes.length) return "";
  const qtd = quantos(c.nomes.length, t("ts_scen_one"), t("ts_scen_many"));
  return c.quando ? t("ts_scen_ran", qtd, c.quando) : t("ts_scen_pending", qtd);
}

// As linhas que se veem: as provas, ou só o que mudou, com o sítio da placa (as peças e os pontos de antes, no que
// já não há agora).
export function visiveis(d, so_mudou) {
  if (!so_mudou) return d.provas;
  return d.comparacao.diferencas.map((m) => {
    const lados = (de_antes(m) ? [m.antes, m.agora] : [m.agora, m.antes]).filter(Boolean), p = lados.find((x) => x.refs.length || (x.pontos || []).length) || lados[0];
    return { tipo: m.tipo, area: p.area, titulo: m.titulo, motivo: m.textos.join(" "), estado: estado(m), refs: p.refs, pontos: p.pontos, linhas: p.linhas };
  });
}

// Que peças assinalar na placa: as da linha escolhida ou, sem nenhuma, as que falharam, as que há a ver e as
// de uma verificação por fazer que seja só de poucas peças (os condensadores todos tapavam a placa). No que
// mudou, os problemas novos e os que se resolveram.
export function assinaladas(l, escolhida, so_mudou) {
  if (escolhida != null && l[escolhida]) return l[escolhida].refs.slice(0, 16).map((ref) => ({ ref, estado: l[escolhida].estado }));
  const por = new Map(), serve = so_mudou
    ? (p) => p.tipo === "resolvido" || (["pior", "melhor", "novo"].includes(p.tipo) && ["falhou", "ver"].includes(p.estado))
    : (p) => p.estado !== "passou" && (p.estado !== "nao_testado" || p.refs.length <= 3);
  for (const e of ORDEM_ESTADOS) for (const p of l) if (p.estado === e && serve(p)) for (const r of p.refs) if (!por.has(r)) por.set(r, e);
  return [...por].slice(0, 16).map(([ref, e]) => ({ ref, estado: e }));
}
