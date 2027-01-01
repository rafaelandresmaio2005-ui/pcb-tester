// Aba Energia: o diagrama da potência, das fontes às peças (dados de POST /energia, fluxo.py).
// A largura de cada faixa é a potência. Só desenha: as contas são todas do servidor.

const _i18n = () => (typeof window !== "undefined" ? window.PcbsimI18n : null);
const t = (k, ...a) => (_i18n() ? _i18n().t(k, ...a) : k);
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const num = (x, c) => (_i18n() ? _i18n().num(x, c) : Number(x).toFixed(c).replace(".", ","));
export const watts = (w) => (w >= 1 ? `${num(w, 2)} W` : w >= 0.01 ? `${num(w * 1e3, 0)} mW` : w >= 0.00005 ? `${num(w * 1e3, 1)} mW` : "0 mW");
const amperes = (a) => (a >= 1 ? `${num(a, 2).replace(/[.,]?0+$/, "")} A` : a >= 0.01 ? `${num(a * 1e3, 0)} mA` : `${num(a * 1e3, 1)} mA`);
const volts = (v) => `${num(v, 2)} V`;
const lista = (xs) => (xs.length < 2 ? xs.join("") : `${xs.slice(0, -1).join(", ")} ${t("and_word")} ${xs[xs.length - 1]}`);

const LARGURA = { passagem: 108 }, LARGURA_NO = 214; // px
const ALTURA = { regulador: 104, fonte: 84, bateria: 84, mcu: 92, passagem: 58 }, ALTURA_NO = 62;
const MARGEM = 24, ENTRE = 14, BARRA = 8, TOPO = 40; // TOPO: o nome do primeiro rail fica por cima da barra
const GRUPO = { fonte: 0, bateria: 0, passagem: 1, regulador: 1, mcu: 2, carga: 3, outras: 4, resto: 5, desligada: 6 };
const CORES = ["--icone-energia", "--icone-saida", "--icone-entrada", "--icone-comunicacao"]; // da tensão mais alta para a mais baixa

// As peças desligadas de um rail ficam num só nó.
function juntarDesligadas(nos) {
  const out = nos.filter((n) => n.tipo !== "desligada"), por = new Map();
  for (const n of nos) if (n.tipo === "desligada") por.set(n.de, [...(por.get(n.de) || []), n]);
  for (const [rail, ns] of por) {
    out.push({ id: `desligadas:${rail}`, tipo: "desligada", nome: "", de: rail, para: null, p_w: ns.reduce((s, n) => s + n.p_w, 0),
      p_max_w: ns.reduce((s, n) => s + n.p_max_w, 0), pecas: ns.map((n) => n.refs[0]), refs: [] });
  }
  return out;
}

// Árvore das fontes para as peças, com o retângulo de cada nó. Devolve {nos, rails, largura, altura}.
export function dispor(dados, largura, altura) {
  const nos = juntarDesligadas(dados.nos).map((n) => ({ ...n }));
  const filhos = new Map();
  for (const n of nos) if (n.de != null) filhos.set(n.de, [...(filhos.get(n.de) || []), n]);
  for (const f of filhos.values()) f.sort((a, b) => GRUPO[a.tipo] - GRUPO[b.tipo] || b.p_w - a.p_w || (a.nome < b.nome ? -1 : 1));
  const k = Math.min(280, Math.max(altura * 0.36, 120)) / Math.max(dados.entra_w, 1e-6); // px por W
  const feitos = new Set(), colunas = [];
  const medir = (n, col) => {
    feitos.add(n.id);
    n.col = col;
    n.w = LARGURA[n.tipo] || LARGURA_NO;
    colunas[col] = Math.max(colunas[col] || 0, n.w);
    n.faixa = Math.max(k * n.p_w, n.p_w > 0 ? 1.5 : 0);
    n.h = Math.max(ALTURA[n.tipo] || ALTURA_NO, n.faixa);
    n.filhos = n.para == null ? [] : (filhos.get(n.para) || []).filter((f) => !feitos.has(f.id));
    n.filhos.forEach((f) => medir(f, col + 1));
    n.soma = n.filhos.reduce((s, f) => s + f.total, 0) + ENTRE * Math.max(n.filhos.length - 1, 0);
    n.total = Math.max(n.h, n.soma);
  };
  const raizes = nos.filter((n) => n.de == null).sort((a, b) => b.p_w - a.p_w);
  raizes.forEach((n) => medir(n, 0));
  const soma = colunas.reduce((s, w) => s + w, 0), vaos = Math.max(colunas.length - 1, 1);
  const vao = Math.max(84, Math.min(150, (largura - 2 * MARGEM - soma) / vaos));
  const xs = [];
  colunas.forEach((w, i) => (xs[i] = i ? xs[i - 1] + colunas[i - 1] + vao : MARGEM));
  const rails = [];
  const por = (n, y) => {
    n.x = xs[n.col];
    n.y = y + (n.total - n.h) / 2;
    if (n.para == null) return;
    const h = Math.max(4, k * Math.max(n.p_w - (n.perda_w || 0), 0), n.filhos.reduce((s, f) => s + f.faixa, 0));
    const r = { net: n.para, x: n.x + n.w + vao * 0.32, y: n.y + n.h / 2 - h / 2, h, de: n, filhos: n.filhos };
    rails.push(r);
    let yy = y + (n.total - n.soma) / 2;
    for (const f of n.filhos) { por(f, yy); yy += f.total + ENTRE; }
  };
  const alto = raizes.reduce((s, n) => s + n.total + 2 * ENTRE, -2 * ENTRE);
  let y = Math.max(TOPO, (altura - alto) / 2);
  for (const n of raizes) { por(n, y); y += n.total + 2 * ENTRE; }
  const vistos = nos.filter((n) => feitos.has(n.id));
  return { nos: vistos, rails, largura: Math.max(...vistos.map((n) => n.x + n.w), 0) + MARGEM, altura: Math.max(...vistos.map((n) => n.y + n.h), 0) + MARGEM };
}

function textoNo(n, v) {
  const linha = (t, c = "") => (t ? `<span class="${c}">${t}</span>` : "");
  const topo = (a, b) => `<span class="topo"><b>${esc(a)}</b><b class="val">${b}</b></span>`;
  switch (n.tipo) {
    case "fonte": case "bateria":
      return topo(n.nome, watts(n.p_w)) + linha(n.tipo === "bateria" ? t("en_battery") : t("en_connector_source")) + linha(`${volts(n.v)}, ${amperes(n.i_a)}`, "num");
    case "regulador": {
      const rend = n.p_w > 0 ? Math.round((100 * (n.p_w - n.perda_w)) / n.p_w) : 0;
      const uso = n.i_max_a ? Math.min(100, (100 * n.i_a) / n.i_max_a) : null;
      return topo(n.nome, `${rend} %`) + linha(`${esc(n.valor)}, ${t("en_loses", watts(n.perda_w))}`) + linha(`${volts(v(n.de))} → ${volts(n.v)}`, "num") +
        (uso == null ? linha(amperes(n.i_a), "num") : `<span class="uso${uso >= 100 ? " mau" : ""}"><i style="width:${uso.toFixed(1)}%"></i></span>` + linha(t("en_of", amperes(n.i_a), amperes(n.i_max_a)), "num"));
    }
    case "passagem":
      return topo(n.nome, "") + linha(n.perda_w >= 0.0005 ? t("en_loses", watts(n.perda_w)) : esc(n.valor));
    case "mcu":
      return topo(n.nome, watts(n.p_w)) + linha(esc(n.valor)) + linha(`${volts(v(n.de))}${n.i_a ? ", " + amperes(n.i_a) : ""}`, "num") + linha(t("en_table_consumption"));
    case "outras":
      return topo(n.nome, watts(n.p_w)) + linha(esc(n.refs.slice(0, 5).join(", ") + (n.refs.length > 5 ? "…" : "")));
    case "resto":
      return topo(n.nome, watts(n.p_w)) + linha(t("en_resto_desc"));
    case "desligada":
      return topo(t(n.pecas.length > 1 ? "en_off_many" : "en_off_one"), "") +
        `<span class="refs">${n.pecas.slice(0, 6).map((r) => `<button type="button" data-ref="${esc(r)}">${esc(r)}</button>`).join("")}${n.pecas.length > 6 ? `<span>${t("en_and_more", n.pecas.length - 6)}</span>` : ""}</span>` +
        linha(t(n.pecas.length > 1 ? "en_on_adds_many" : "en_on_adds_one", watts(n.p_max_w - n.p_w)));
    default:
      return topo(n.nome, watts(n.p_w)) + linha((n.partes || []).length > 1 ? n.partes.slice(0, 2).map((p) => `${esc(p.ref)} ${watts(p.p_w)}`).join(", ") : esc(n.valor)) +
        linha(n.i_a ? amperes(n.i_a) : "", "num");
  }
}

function faixaSvg(x1, y1, x2, y2, h, cor) {
  const m = (x1 + x2) / 2, f = (v) => v.toFixed(1);
  return `<path d="M${f(x1)} ${f(y1)}C${f(m)} ${f(y1)} ${f(m)} ${f(y2)} ${f(x2)} ${f(y2)}V${f(y2 + h)}C${f(m)} ${f(y2 + h)} ${f(m)} ${f(y1 + h)} ${f(x1)} ${f(y1 + h)}Z" fill="var(${cor})" fill-opacity=".45"/>`;
}

// Desenha em `el`; `reservado` é o canto da miniatura da placa ({w, h}), que nenhum nó pode tapar.
export function desenhar(el, dados, reservado) {
  const larg = el.clientWidth, alt = el.clientHeight;
  let d = dispor(dados, larg, alt);
  const tapa = (e) => reservado.w > 0 && e.nos.some((n) => n.x + n.w > larg - reservado.w - 12 && n.y + n.h > alt - reservado.h - 12);
  let altura = Math.max(d.altura, alt);
  if (tapa(d) || d.largura > larg || d.altura > alt) { // não cabe ao lado da miniatura: encosta em cima e dá espaço para rolar
    const dy = Math.min(...d.nos.map((n) => n.y), ...d.rails.map((r) => r.y)) - TOPO;
    for (const x of [...d.nos, ...d.rails]) x.y -= dy;
    d.altura -= dy;
    altura = Math.max(alt, tapa(d) || d.largura > larg ? d.altura + reservado.h : d.altura);
  }
  const v = (net) => (dados.rails[net] || { v: 0 }).v;
  const niveis = [...new Set(d.rails.map((r) => num(v(r.net), 1)))].sort((a, b) => parseFloat(b.replace(",", ".")) - parseFloat(a.replace(",", ".")));
  const cor = (net) => CORES[niveis.indexOf(num(v(net), 1)) % CORES.length];
  let svg = "", html = "";
  for (const r of d.rails) {
    const c = cor(r.net), n = r.de, h = Math.max(1.5, r.h);
    svg += faixaSvg(n.x + n.w, r.y, r.x, r.y, h, c);
    let y = r.y;
    for (const f of r.filhos) {
      const x1 = r.x + BARRA;
      if (f.tipo === "desligada") {
        const ym = f.y + f.h / 2, m = (x1 + f.x) / 2;
        svg += `<path d="M${x1} ${(r.y + h).toFixed(1)}C${m} ${(r.y + h).toFixed(1)} ${m} ${ym} ${f.x} ${ym}" fill="none" stroke="var(--fg-color-label)" stroke-width="1.5" stroke-dasharray="5 5"/>`;
      } else svg += faixaSvg(x1, y, f.x, f.y + (f.h - f.faixa) / 2, f.faixa, c);
      y += f.faixa;
    }
    svg += `<rect x="${r.x}" y="${(r.y - 3).toFixed(1)}" width="${BARRA}" height="${(h + 6).toFixed(1)}" rx="3" fill="var(${c})"/>`;
    const lado = r.y <= n.y + 2 ? " lado" : ""; // por cima da peça de onde vem há espaço: não tapa as faixas que sobem
    html += `<div class="Rail${lado}" style="left:${r.x + BARRA / 2}px;top:${r.y - 7}px" title="${esc(r.net)}"><b>${esc(r.net.replace(/^\//, ""))}</b><span style="color:var(${c})">${volts(v(r.net))}</span></div>`;
  }
  for (const n of d.nos) {
    const pos = `style="left:${n.x}px;top:${n.y.toFixed(1)}px;width:${n.w}px;height:${n.h.toFixed(1)}px"`;
    html += n.refs.length
      ? `<button type="button" class="No ${n.tipo}" data-id="${esc(n.id)}" data-ref="${esc(n.refs[0])}" title="${esc(t("en_see_on_board", n.refs[0]))}" ${pos}>${textoNo(n, v)}</button>`
      : `<div class="No ${n.tipo}" ${pos}>${textoNo(n, v)}</div>`;
  }
  const foco = el.contains(document.activeElement) ? document.activeElement.dataset : null; // não perder o foco do teclado
  const resumo = d.nos.filter((n) => n.de != null && n.para == null && n.p_w > 0).slice(0, 8).map((n) => `${n.nome} ${watts(n.p_w)}`);
  el.innerHTML = `<div class="Folha" style="width:${Math.max(d.largura, larg)}px;height:${altura}px"><svg role="img" aria-label="${esc(t("en_aria_in", watts(dados.entra_w), lista(resumo)))}" width="${Math.max(d.largura, larg)}" height="${altura}">${svg}</svg>${html}</div>`;
  if (foco && foco.ref) { const b = [...el.querySelectorAll("button")].find((x) => x.dataset.ref === foco.ref && x.dataset.id === foco.id); if (b) b.focus({ preventScroll: true }); }
  return { niveis: niveis.map((n, i) => ({ v: n, cor: CORES[i % CORES.length] })), desligadas: d.nos.some((n) => n.tipo === "desligada") };
}
