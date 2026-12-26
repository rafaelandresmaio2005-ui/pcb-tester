// Vista 3D da PCB e painel de periféricos externos.
// Coordenadas: X = x do KiCad, Z = y do KiCad, Y = altura (mm). Topo da placa em Y = 0.
import * as THREE from "three";
import { OrbitControls } from "three/addons/OrbitControls.js";
import { VRMLLoader } from "three/addons/VRMLLoader.js";

const $ = (id) => document.getElementById(id);
const LED_COLORS = {
  vermelho: 0xff2a1a, verde: 0x23e05f, azul: 0x2f7dff, amarelo: 0xffd21a, laranja: 0xff8a00,
  branco: 0xffffff, infravermelho: 0x9a2cff,
};
const CSS_COLORS = { vermelho: "#ff3b2f", verde: "#2fe06a", azul: "#3b8cff", amarelo: "#ffd60a", laranja: "#ff9500", branco: "#ffffff", infravermelho: "#b05cff" };

// ---------------------------------------------------------------------------
// Cena

const view = $("view");
const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
renderer.toneMappingExposure = 1.05;
view.prepend(renderer.domElement);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(32, 1, 0.5, 5000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.screenSpacePanning = true;

scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x1a1712, 1.1));
const sun = new THREE.DirectionalLight(0xffffff, 2.2);
sun.castShadow = true;
sun.shadow.mapSize.set(2048, 2048);
sun.shadow.bias = -0.0004;
scene.add(sun);
scene.add(sun.target);
const fill = new THREE.DirectionalLight(0xb8c8ff, 0.5);
scene.add(fill);
// Luz por baixo, sem sombras, para a vista "Baixo" não ficar às escuras.
const under = new THREE.DirectionalLight(0xffffff, 1.6);
under.position.set(0.3, -1, 0.4);
scene.add(under);

const root = new THREE.Group(); // tudo o que é da placa
scene.add(root);

function resize() {
  const w = view.clientWidth, h = view.clientHeight;
  renderer.setSize(w, h, false);
  camera.aspect = w / Math.max(h, 1);
  camera.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(view);

// ---------------------------------------------------------------------------
// Materiais e texturas

const M = {
  mask: new THREE.MeshStandardMaterial({ color: 0x1d5e36, roughness: 0.45, metalness: 0.05 }),
  core: new THREE.MeshStandardMaterial({ color: 0xc9b98a, roughness: 0.9 }),
  copperUnderMask: new THREE.MeshStandardMaterial({ color: 0x2a7a45, roughness: 0.4, metalness: 0.1 }),
  pad: new THREE.MeshStandardMaterial({ color: 0xd8b25a, roughness: 0.3, metalness: 0.85 }),
  silk: new THREE.LineBasicMaterial({ color: 0xf2f2ea }),
  black: new THREE.MeshStandardMaterial({ color: 0x1b1b1d, roughness: 0.55 }),
  darkGrey: new THREE.MeshStandardMaterial({ color: 0x2f3134, roughness: 0.6 }),
  metal: new THREE.MeshStandardMaterial({ color: 0xc9ccd1, roughness: 0.28, metalness: 0.9 }),
  tin: new THREE.MeshStandardMaterial({ color: 0xd6d8da, roughness: 0.35, metalness: 0.8 }),
  ceramic: new THREE.MeshStandardMaterial({ color: 0xb89a6b, roughness: 0.6 }),
  relay: new THREE.MeshStandardMaterial({ color: 0x1d4fb5, roughness: 0.4 }),
  terminal: new THREE.MeshStandardMaterial({ color: 0x2c8a4f, roughness: 0.5 }),
  moduleBoard: new THREE.MeshStandardMaterial({ color: 0x18242c, roughness: 0.5 }),
  white: new THREE.MeshStandardMaterial({ color: 0xeeeeea, roughness: 0.5 }),
  gold: new THREE.MeshStandardMaterial({ color: 0xe2b84f, roughness: 0.25, metalness: 0.95 }),
};

function labelTexture(text, { bg = "#c9ccd1", fg = "#222", w = 512, h = 256, size = 64 } = {}) {
  const c = document.createElement("canvas");
  c.width = w; c.height = h;
  const g = c.getContext("2d");
  g.fillStyle = bg; g.fillRect(0, 0, w, h);
  g.fillStyle = fg;
  g.font = `600 ${size}px -apple-system, Helvetica, sans-serif`;
  g.textAlign = "center"; g.textBaseline = "middle";
  const lines = String(text).split("\n");
  lines.forEach((l, i) => g.fillText(l, w / 2, h / 2 + (i - (lines.length - 1) / 2) * size * 1.15));
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 4;
  return t;
}

let haloTex = null;
function halo() {
  if (haloTex) return haloTex;
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const grd = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grd.addColorStop(0, "rgba(255,255,255,1)");
  grd.addColorStop(0.25, "rgba(255,255,255,.45)");
  grd.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grd; g.fillRect(0, 0, 128, 128);
  haloTex = new THREE.CanvasTexture(c);
  return haloTex;
}

// Halo de um LED: um sprite virado para a câmara, centrado no LED. Assente na placa, metade dele
// ficava atrás dela e via-se um corte a direito; aqui, onde o raio bate na face da placa antes do
// sprite, conta a profundidade da placa. As peças à frente continuam a tapar o halo; o próprio LED
// (`raio`, em mm) não.
function materialHalo(col, raio) {
  const m = new THREE.SpriteMaterial({ map: halo(), color: col, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true });
  const altura = { value: 0 }; // do centro do halo à face da placa, em mm
  m.userData.altura = altura;
  m.onBeforeCompile = (sh) => {
    sh.uniforms.haloAltura = altura;
    sh.uniforms.haloRaio = { value: raio };
    const varyings = "varying vec3 vHaloPos;\nvarying vec3 vHaloFace;\nvarying vec3 vHaloCima;\nvarying vec2 vHaloProj;\n";
    sh.vertexShader = "uniform float haloAltura;\n" + varyings + sh.vertexShader.replace("gl_Position = projectionMatrix * mvPosition;", `$&
      vHaloPos = mvPosition.xyz;
      vHaloCima = normalize(modelViewMatrix[1].xyz);
      vHaloFace = modelViewMatrix[3].xyz - vHaloCima * haloAltura;
      vHaloProj = vec2(projectionMatrix[2][2], projectionMatrix[3][2]);`);
    sh.fragmentShader = "uniform float haloRaio;\n" + varyings + sh.fragmentShader.replace("void main() {", `$&
      float haloD = dot(vHaloPos, vHaloCima);
      float haloT = abs(haloD) > 1e-6 ? dot(vHaloFace, vHaloCima) / haloD : 1.0;
      float haloZ = min(vHaloPos.z + haloRaio, -0.01);
      if (haloT > 0.0 && haloT < 1.0) haloZ = max(haloZ, vHaloPos.z * haloT);
      gl_FragDepth = clamp(0.5 - 0.5 * (vHaloProj.x + vHaloProj.y / haloZ), 0.0, 1.0);`);
  };
  return m;
}

// Nome do pino de um GPIO: "GPIO5" num ESP32, "PC13" num STM32 (o servidor manda os nomes).
let nomesGpio = {};
// Texto da placa (valores, nets) dentro de HTML: um valor como "<10k" não pode virar uma etiqueta.
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
function nomeGpio(g) { return nomesGpio[g] || `GPIO${g}`; }

// ---------------------------------------------------------------------------
// Construção da placa

const byRef = new Map(); // ref -> { group, fp, state }
let board = null;
let T = 1.6;

function rotXY(x, y, deg) {
  const a = (deg * Math.PI) / 180, c = Math.cos(a), s = Math.sin(a);
  return [x * c + y * s, -x * s + y * c];
}

function shapeFrom(points) {
  const s = new THREE.Shape();
  points.forEach(([x, y], i) => (i ? s.lineTo(x, y) : s.moveTo(x, y)));
  return s;
}

function buildBoard(pcb) {
  T = pcb.espessura || 1.6;
  const outline = shapeFrom(pcb.contorno);
  for (const cut of pcb.recortes || []) outline.holes.push(new THREE.Path(cut.map(([x, y]) => new THREE.Vector2(x, y))));
  for (const h of pcb.furos || []) {
    const r = Math.min(h.w, h.h) / 2;
    if (r < 0.15) continue;
    const p = new THREE.Path();
    p.absarc(h.x, h.y, r, 0, Math.PI * 2, true);
    outline.holes.push(p);
  }
  for (const v of pcb.vias || []) {
    const p = new THREE.Path();
    p.absarc(v.x, v.y, v.furo / 2, 0, Math.PI * 2, true);
    outline.holes.push(p);
  }
  // Substrato: as faces de cima/baixo têm a máscara verde, as laterais o FR4.
  const geo = new THREE.ExtrudeGeometry(outline, { depth: T, bevelEnabled: false, curveSegments: 18 });
  geo.rotateX(Math.PI / 2); // y do KiCad -> z; extrusão para baixo
  const pcbMesh = new THREE.Mesh(geo, [M.mask, M.core]);
  pcbMesh.receiveShadow = true;
  pcbMesh.userData.placa = true; // a câmara térmica pinta o mapa da grelha nas faces (uv = x, y do KiCad)
  root.add(pcbMesh);

  // Cobre sob a máscara (zonas e pistas), em verde mais claro.
  const layerY = { "F.Cu": 0.012, "B.Cu": -T - 0.012 };
  for (const lay of ["F.Cu", "B.Cu"]) {
    const shapes = (pcb.zonas || []).filter((z) => z.camada === lay).map((z) => shapeFrom(z.pontos));
    if (shapes.length) {
      const g = new THREE.ShapeGeometry(shapes);
      g.rotateX(Math.PI / 2);
      const m = new THREE.Mesh(g, M.copperUnderMask);
      m.position.y = layerY[lay];
      if (lay === "B.Cu") m.scale.y = -1;
      m.receiveShadow = true;
      root.add(m);
    }
    const tr = (pcb.pistas || []).filter((t) => t.camada === lay);
    if (tr.length) {
      const box = new THREE.BoxGeometry(1, 0.02, 1);
      const inst = new THREE.InstancedMesh(box, M.copperUnderMask, tr.length * 2);
      const disc = new THREE.CylinderGeometry(0.5, 0.5, 0.02, 12);
      const ends = new THREE.InstancedMesh(disc, M.copperUnderMask, tr.length * 2);
      const o = new THREE.Object3D();
      let ei = 0;
      tr.forEach((t, i) => {
        const dx = t.x2 - t.x1, dy = t.y2 - t.y1, len = Math.hypot(dx, dy);
        o.position.set((t.x1 + t.x2) / 2, layerY[lay] + 0.004, (t.y1 + t.y2) / 2);
        o.rotation.set(0, -Math.atan2(dy, dx), 0);
        o.scale.set(Math.max(len, 0.001), 1, t.w);
        o.updateMatrix();
        inst.setMatrixAt(i, o.matrix);
        for (const [x, y] of [[t.x1, t.y1], [t.x2, t.y2]]) {
          o.position.set(x, layerY[lay] + 0.004, y);
          o.rotation.set(0, 0, 0);
          o.scale.set(t.w, 1, t.w);
          o.updateMatrix();
          ends.setMatrixAt(ei++, o.matrix);
        }
      });
      inst.count = tr.length;
      ends.count = ei;
      root.add(inst, ends);
    }
  }

  // Pads expostos (dourados) e vias.
  const padsTop = [], padsBot = [];
  for (const fp of pcb.componentes) {
    for (const p of fp.pads) {
      const cams = p.camadas.join(" ");
      const top = /\*\.Cu|F\.Cu/.test(cams), bot = /\*\.Cu|B\.Cu/.test(cams);
      if (p.tipo === "np_thru_hole") continue;
      if (top) padsTop.push(p);
      if (bot) padsBot.push(p);
    }
  }
  const addPads = (list, y) => {
    const rect = list.filter((p) => p.forma !== "circle");
    const circ = list.filter((p) => p.forma === "circle");
    const o = new THREE.Object3D();
    if (rect.length) {
      const im = new THREE.InstancedMesh(new THREE.BoxGeometry(1, 0.035, 1), M.pad, rect.length);
      rect.forEach((p, i) => {
        o.position.set(p.x, y, p.y);
        o.rotation.set(0, (p.rot * Math.PI) / 180, 0);
        o.scale.set(p.w, 1, p.h);
        o.updateMatrix();
        im.setMatrixAt(i, o.matrix);
      });
      im.receiveShadow = true;
      root.add(im);
    }
    if (circ.length) {
      const im = new THREE.InstancedMesh(new THREE.CylinderGeometry(0.5, 0.5, 0.035, 24), M.pad, circ.length);
      circ.forEach((p, i) => {
        o.position.set(p.x, y, p.y);
        o.rotation.set(0, 0, 0);
        o.scale.set(p.w, 1, p.h);
        o.updateMatrix();
        im.setMatrixAt(i, o.matrix);
      });
      im.receiveShadow = true;
      root.add(im);
    }
  };
  addPads(padsTop, 0.02);
  addPads(padsBot, -T - 0.02);
  if ((pcb.vias || []).length) {
    const ring = new THREE.RingGeometry(0.5, 1, 20);
    ring.rotateX(-Math.PI / 2);
    for (const [y, flip] of [[0.016, 1], [-T - 0.016, -1]]) {
      const im = new THREE.InstancedMesh(ring, M.copperUnderMask, pcb.vias.length);
      const o = new THREE.Object3D();
      pcb.vias.forEach((v, i) => {
        o.position.set(v.x, y, v.y);
        o.scale.set(v.d / 2, flip, v.d / 2);
        o.updateMatrix();
        im.setMatrixAt(i, o.matrix);
      });
      root.add(im);
    }
  }

  // Serigrafia.
  for (const [side, y] of [["F", 0.03], ["B", -T - 0.03]]) {
    const segs = [];
    for (const poly of (pcb.serigrafia || {})[side] || []) {
      for (let i = 0; i + 1 < poly.length; i++) segs.push(poly[i][0], y, poly[i][1], poly[i + 1][0], y, poly[i + 1][1]);
    }
    if (segs.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute("position", new THREE.Float32BufferAttribute(segs, 3));
      root.add(new THREE.LineSegments(g, M.silk));
    }
  }

  for (const fp of pcb.componentes) buildComponent(fp);
}

function box(w, h, d, mat) {
  const m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
  m.castShadow = true;
  m.receiveShadow = true;
  return m;
}

// Corpo de cada componente: forma simples conforme o tipo (sem modelos 3D externos).
function buildComponent(fp) {
  if (fp.tipo === "nenhum" || fp.dnp) return;
  const [x1, y1, x2, y2] = fp.caixa;
  const w = Math.max(x2 - x1, 0.4), d = Math.max(y2 - y1, 0.4);
  const cx = (x1 + x2) / 2, cy = (y1 + y2) / 2;
  const g = new THREE.Group();
  const H = fp.altura;
  // Texto no topo legível com a placa na posição normal: componentes rodados
  // mais de 90° ficam com o texto virado 180° (como na serigrafia do KiCad).
  const eRot = ((fp.rot % 360) + 360) % 360;
  const flipText = fp.lado !== "B" && eRot > 90.5 && eRot <= 270.5 ? Math.PI : 0;
  const label = (txt, mat, hh, opts) => {
    const top = new THREE.Mesh(new THREE.PlaneGeometry(w * 0.92, d * 0.92), new THREE.MeshStandardMaterial({ map: labelTexture(txt, opts), roughness: 0.5, metalness: mat === M.metal ? 0.6 : 0 }));
    top.rotation.x = -Math.PI / 2;
    top.rotation.z = flipText;
    top.position.y = hh + 0.01;
    return top;
  };
  let lens = null;

  switch (fp.tipo) {
    case "modulo": {
      const base = box(w, 0.8, d, M.moduleBoard);
      base.position.y = 0.4;
      g.add(base);
      // blindagem metálica: a antena fica do lado de y mínimo
      const sd = d * 0.7, sz = d / 2 - sd / 2 - 0.3;
      const shield = box(w - 1.2, H - 0.8, sd, M.metal);
      shield.position.set(0, 0.8 + (H - 0.8) / 2, sz);
      g.add(shield);
      const lab = new THREE.Mesh(new THREE.PlaneGeometry(w - 2, sd - 1.5),
        new THREE.MeshStandardMaterial({ map: labelTexture(fp.valor.replace(/_/g, "-").replace(/-N\d+$/, ""), { bg: "#c9ccd1", fg: "#3a3d42", size: 52 }), roughness: 0.3, metalness: 0.6 }));
      lab.rotation.x = -Math.PI / 2;
      lab.position.set(0, H + 0.01, sz);
      g.add(lab);
      // antena impressa (zigue-zague dourado)
      const ant = box(w * 0.7, 0.04, 0.35, M.gold);
      ant.position.set(0, 0.82, -d / 2 + 2);
      g.add(ant);
      break;
    }
    case "rele": {
      const b = box(w, H, d, M.relay);
      b.position.y = H / 2;
      g.add(b);
      g.add(label(fp.valor.split("(")[0].trim(), M.relay, H, { bg: "#1d4fb5", fg: "#e8eefc", size: 44 }));
      break;
    }
    case "terminal": {
      const b = box(w, H, d, M.terminal);
      b.position.y = H / 2;
      g.add(b);
      for (const p of fp.pads) {
        const [lx, ly] = rotXY(p.x - fp.x, p.y - fp.y, -fp.rot);
        const screw = new THREE.Mesh(new THREE.CylinderGeometry(1.1, 1.1, 0.4, 20), M.metal);
        screw.position.set(lx - cx, H + 0.1, ly - cy);
        g.add(screw);
      }
      break;
    }
    case "header": {
      const b = box(w, 2.5, d, M.black);
      b.position.y = 1.25;
      g.add(b);
      for (const p of fp.pads) {
        const [lx, ly] = rotXY(p.x - fp.x, p.y - fp.y, -fp.rot);
        const pin = box(0.64, H, 0.64, M.gold);
        pin.position.set(lx - cx, H / 2, ly - cy);
        g.add(pin);
      }
      break;
    }
    case "led":
    case "led5": {
      const base = box(w * 0.9, H * 0.45, d * 0.9, M.white);
      base.position.y = H * 0.225;
      g.add(base);
      lens = new THREE.Mesh(
        fp.tipo === "led5" ? new THREE.CylinderGeometry(Math.min(w, d) * 0.42, Math.min(w, d) * 0.42, H * 0.55, 24) : new THREE.BoxGeometry(w * 0.8, H * 0.55, d * 0.8),
        new THREE.MeshStandardMaterial({ color: 0x772222, roughness: 0.15, transparent: true, opacity: 0.85, emissive: 0x000000 })
      );
      lens.position.y = H * 0.45 + H * 0.275;
      lens.castShadow = true;
      g.add(lens);
      break;
    }
    case "passivo": {
      const isCap = /^C/i.test(fp.ref);
      const long = w >= d;
      const body = box(long ? w * 0.62 : w * 0.92, H, long ? d * 0.92 : d * 0.62, isCap ? M.ceramic : M.black);
      body.position.y = H / 2;
      g.add(body);
      for (const sgn of [-1, 1]) {
        const cap = box(long ? w * 0.2 : w * 0.95, H * 1.02, long ? d * 0.95 : d * 0.2, M.tin);
        cap.position.set(long ? sgn * w * 0.4 : 0, H / 2, long ? 0 : sgn * d * 0.4);
        g.add(cap);
      }
      break;
    }
    case "usb":
    case "cristal": {
      const b = box(w * 0.95, H, d * 0.95, M.metal);
      b.position.y = H / 2;
      g.add(b);
      break;
    }
    case "botao": {
      const b = box(w * 0.9, H * 0.6, d * 0.9, M.darkGrey);
      b.position.y = H * 0.3;
      g.add(b);
      const k = new THREE.Mesh(new THREE.CylinderGeometry(Math.min(w, d) * 0.25, Math.min(w, d) * 0.25, H * 0.5, 24), M.black);
      k.position.y = H * 0.6 + H * 0.25;
      k.castShadow = true;
      g.add(k);
      break;
    }
    case "ic":
    case "smd": {
      const b = box(w * 0.8, H, d * 0.8, M.black);
      b.position.y = H / 2;
      g.add(b);
      if (fp.tipo === "ic" && w > 3) g.add(label(fp.valor, M.black, H, { bg: "#1b1b1d", fg: "#8b8b8b", size: 54 }));
      break;
    }
    default: {
      const b = box(w * 0.9, H, d * 0.9, fp.tipo === "jack" || fp.tipo === "rj45" ? M.black : M.darkGrey);
      b.position.y = H / 2;
      g.add(b);
    }
  }

  const holder = new THREE.Group();
  g.position.set(cx, 0, cy);
  holder.add(g);
  holder.rotation.y = (fp.rot * Math.PI) / 180;
  holder.position.set(fp.x, 0, fp.y);
  if (fp.lado === "B") {
    holder.position.y = -T;
    holder.scale.y = -1;
  }
  holder.userData = { ref: fp.ref, valor: fp.valor };
  holder.traverse((o) => (o.userData.ref = fp.ref));
  root.add(holder);

  const entry = { group: holder, body: g, fp, lens, light: null, halo: null, glowColor: null, state: null, modelMats: null };
  byRef.set(fp.ref, entry);
}

// ---------------------------------------------------------------------------
// Modelos 3D (STEP e VRML): o que o footprint do KiCad indica, ou o associado à mão (modelos3d.toml)

const DEG = Math.PI / 180;
let stepWorker = null, stepSeq = 0;
const stepPending = new Map();
function readStep(buffer) {
  if (!stepWorker) {
    stepWorker = new Worker("/occt-worker.js");
    stepWorker.onmessage = (ev) => { const f = stepPending.get(ev.data.id); stepPending.delete(ev.data.id); if (f) f(ev.data.res); };
  }
  return new Promise((resolve) => { const id = ++stepSeq; stepPending.set(id, resolve); stepWorker.postMessage({ id, buffer }, [buffer]); });
}

const stepMats = new Map();
function stepMaterial(rgb) {
  const key = rgb ? rgb.map((c) => Math.round(c * 255)).join(",") : "-";
  if (!stepMats.has(key)) {
    const c = rgb ? new THREE.Color().setRGB(rgb[0], rgb[1], rgb[2], THREE.SRGBColorSpace) : new THREE.Color(0x8c8f94);
    const grey = rgb && Math.abs(rgb[0] - rgb[1]) < 0.06 && Math.abs(rgb[1] - rgb[2]) < 0.06 && rgb[0] > 0.55;
    const gold = rgb && rgb[0] > 0.7 && rgb[1] > 0.5 && rgb[2] < 0.4;
    stepMats.set(key, new THREE.MeshStandardMaterial({ color: c, roughness: grey || gold ? 0.35 : 0.6, metalness: grey || gold ? 0.7 : 0.05 }));
  }
  return stepMats.get(key);
}

function stepObject(res) {
  const group = new THREE.Group();
  for (const m of res.meshes || []) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.Float32BufferAttribute(m.attributes.position.array, 3));
    if (m.attributes.normal) geo.setAttribute("normal", new THREE.Float32BufferAttribute(m.attributes.normal.array, 3));
    geo.setIndex(m.index.array);
    if (!m.attributes.normal) geo.computeVertexNormals();
    let mat;
    const faces = (m.brep_faces || []).filter((f) => f.color);
    if (faces.length) {
      const mats = [stepMaterial(m.color)];
      const idx = new Map();
      for (const f of m.brep_faces) {
        const key = f.color ? f.color.join(",") : "";
        if (f.color && !idx.has(key)) { idx.set(key, mats.length); mats.push(stepMaterial(f.color)); }
        geo.addGroup(f.first * 3, (f.last - f.first + 1) * 3, f.color ? idx.get(key) : 0);
      }
      mat = mats;
    } else {
      mat = stepMaterial(m.color);
    }
    const mesh = new THREE.Mesh(geo, mat);
    mesh.castShadow = true;
    group.add(mesh);
  }
  return group;
}

const modelTemplates = new Map(); // id -> Promise<Object3D|null>, em mm, no referencial 3D do KiCad
function loadTemplate(id) {
  if (!modelTemplates.has(id)) {
    modelTemplates.set(id, (async () => {
      const r = await fetch(`/modelo/${id}`);
      if (!r.ok) return null;
      const fmt = r.headers.get("X-Formato");
      const buf = await r.arrayBuffer();
      if (fmt === "wrl") {
        const sceneW = new VRMLLoader().parse(new TextDecoder().decode(buf), "");
        const g = new THREE.Group();
        g.scale.setScalar(2.54); // VRML do KiCad: unidades de 0,1 polegada
        g.add(sceneW);
        sceneW.traverse((o) => { if (o.isMesh) o.castShadow = true; });
        return g;
      }
      const res = await readStep(buf);
      return res && res.success ? stepObject(res) : null;
    })().catch((e) => { console.warn("modelo", id, e); return null; }));
  }
  return modelTemplates.get(id);
}

function placeModel(entry, m, tmpl) {
  // Referencial do KiCad 3D (X direita, Y para cima na placa, Z para fora) -> cena (X, altura, Z = y do KiCad).
  const axes = new THREE.Group();
  axes.rotation.x = -Math.PI / 2;
  if (entry.fp.lado === "B") axes.scale.x = -1; // com o scale.y = -1 do suporte dá a rotação de 180° do KiCad
  const k = new THREE.Group();
  k.position.set(...m.offset);
  k.rotation.set(-m.rotacao[0] * DEG, -m.rotacao[1] * DEG, -m.rotacao[2] * DEG, "ZYX");
  k.scale.set(...m.escala);
  const inst = tmpl.clone(true);
  if (entry.lens) {
    // LED: materiais próprios para poder acender o modelo.
    entry.modelMats = [];
    inst.traverse((o) => {
      if (!o.isMesh) return;
      o.material = Array.isArray(o.material) ? o.material.map((x) => x.clone()) : o.material.clone();
      entry.modelMats.push(...(Array.isArray(o.material) ? o.material : [o.material]));
    });
  }
  inst.traverse((o) => (o.userData.ref = entry.fp.ref));
  k.add(inst);
  axes.add(k);
  entry.group.add(axes);
  (entry.pecas3d ||= []).push(axes);
  if (entry.lens) {
    // A luz fica no topo do modelo, não à altura suposta pelo nome do footprint.
    entry.group.updateWorldMatrix(true, true);
    const b = new THREE.Box3().setFromObject(axes).applyMatrix4(entry.group.matrixWorld.clone().invert());
    if (!b.isEmpty()) entry.topo = Math.max(entry.topo ?? 0, b.max.y);
    posicionarLuz(entry);
  }
  // As formas simples deixam de se ver; a luz e o halo do LED ficam.
  entry.body.children.forEach((c) => { if (c.isMesh) c.visible = false; });
  const st = states.get(entry.fp.ref);
  if (st && entry.fp && st.tipo === "led") setLed(entry, st.aceso, st.cor, st.brilho);
}

async function loadModels(pcb) {
  const work = [];
  for (const fp of pcb.componentes) {
    const e = byRef.get(fp.ref);
    if (!e || fp.dnp) continue;
    for (const m of fp.modelos || []) work.push([e, m]);
  }
  const ids = [...new Set(work.map(([, m]) => m.id))];
  let feitos = 0, ok = 0;
  const info = $("modelos");
  const mostra = () => (info.textContent = `Modelos 3D: ${feitos}/${ids.length}`);
  mostra();
  // Primeiro os modelos mais usados (resistências, condensadores...).
  const uso = new Map();
  for (const [, m] of work) uso.set(m.id, (uso.get(m.id) || 0) + 1);
  ids.sort((a, b) => uso.get(b) - uso.get(a));
  const fila = [...ids];
  const trabalhador = async () => {
    while (fila.length) {
      const id = fila.shift();
      const tmpl = await loadTemplate(id);
      feitos++;
      if (tmpl) {
        ok++;
        for (const [e, m] of work) if (m.id === id) placeModel(e, m, tmpl);
      }
      mostra();
    }
  };
  await Promise.all([trabalhador(), trabalhador(), trabalhador()]);
  window.__pcbsimModelos = { total: ids.length, ok, feito: true };
  resumoModelos();
}

// Peças sem modelo 3D (ficam com a forma simples): lista e importação de um STEP.
function tirarModelos(entry) {
  for (const a of entry.pecas3d || []) entry.group.remove(a);
  entry.pecas3d = [];
  entry.modelMats = null;
  entry.body.children.forEach((c) => { if (c.isMesh) c.visible = true; });
}

function semModelo() {
  return [...byRef.values()]
    .filter((e) => !(e.pecas3d || []).length)
    .sort((a, b) => a.fp.ref.localeCompare(b.fp.ref, undefined, { numeric: true }));
}

function resumoModelos() {
  const info = $("modelos");
  const sem = semModelo();
  info.textContent = `Modelos 3D: ${byRef.size - sem.length} de ${byRef.size} peças`;
  if (sem.length) {
    const b = document.createElement("button");
    b.className = "ligacao";
    b.textContent = `${sem.length} sem modelo`;
    b.title = "Ver as peças sem modelo 3D";
    b.addEventListener("click", () => { $("sem-modelo").hidden = false; listarSemModelo(); });
    info.append(" · ", b);
  }
  if (!$("sem-modelo").hidden) listarSemModelo();
  window.__pcbsimModelos = { ...(window.__pcbsimModelos || {}), semModelo: sem.map((e) => e.fp.ref) };
}

function listarSemModelo() {
  // Uma linha por footprint: um modelo importado serve para todas as peças com ele.
  const ul = $("sm-lista");
  ul.innerHTML = "";
  const grupos = new Map();
  for (const e of semModelo()) {
    const k = e.fp.lib || `#${e.fp.ref}`;
    if (!grupos.has(k)) grupos.set(k, []);
    grupos.get(k).push(e);
  }
  $("sm-nota").textContent = temApi()
    ? "Ficam com uma forma simples. Um modelo importado fica na tua biblioteca e serve para todas as peças com o mesmo footprint, nesta placa e nas outras."
    : "Ficam com uma forma simples. Para importar um STEP: pcbsim modelos3d <projeto> --importar <ficheiro.step> --para <REF>";
  if (!grupos.size) {
    ul.innerHTML = '<li class="vazio">Todas as peças têm modelo 3D.</li>';
    return;
  }
  for (const es of grupos.values()) {
    const fp = es[0].fp;
    const li = document.createElement("li");
    li.title = "Mostrar na placa";
    li.dataset.ref = fp.ref;
    li.innerHTML = '<div class="txt"><div class="refs"></div><div class="fp"></div></div>';
    const valores = [...new Set(es.map((e) => e.fp.valor).filter(Boolean))];
    li.querySelector(".refs").textContent = es.map((e) => e.fp.ref).join(" ") + (valores.length === 1 ? ` · ${valores[0]}` : "");
    li.querySelector(".fp").textContent = fp.lib || "sem footprint";
    li.addEventListener("click", () => focarComponente(fp.ref));
    if (temApi()) {
      const b = document.createElement("button");
      b.className = "mini";
      b.textContent = "Importar STEP…";
      b.title = es.length > 1 ? `Para as ${es.length} peças com este footprint` : "Para esta peça e as outras com o mesmo footprint";
      b.addEventListener("click", (ev) => { ev.stopPropagation(); importarModelo(fp.ref, b); });
      li.appendChild(b);
    }
    ul.appendChild(li);
  }
}

async function importarModelo(ref, botao) {
  const erro = $("sm-erro");
  erro.textContent = "";
  botao.disabled = true;
  let r;
  try {
    r = await window.pywebview.api.importar_modelo3d(ref);
  } catch (e) {
    r = { erro: String(e) };
  }
  botao.disabled = false;
  if (!r || (!r.componentes && !r.erro)) return; // diálogo cancelado
  if (r.erro) {
    erro.textContent = r.erro;
    return;
  }
  await Promise.all(Object.entries(r.componentes).map(async ([rf, modelos]) => {
    const e = byRef.get(rf);
    if (!e) return;
    e.fp.modelos = modelos;
    const tmpls = await Promise.all(modelos.map((m) => loadTemplate(m.id)));
    if (!tmpls.some(Boolean)) return;
    tirarModelos(e);
    modelos.forEach((m, i) => { if (tmpls[i]) placeModel(e, m, tmpls[i]); });
  }));
  const e = byRef.get(ref);
  if (r.aviso) erro.textContent = r.aviso;
  else if (e && !(e.pecas3d || []).length) erro.textContent = "A janela não conseguiu ler esse modelo (o ficheiro está estragado?).";
  resumoModelos();
}

function focarComponente(ref) {
  const e = byRef.get(ref);
  if (!e) return;
  const [x1, y1, x2, y2] = e.fp.caixa;
  const target = e.group.getWorldPosition(new THREE.Vector3());
  const dist = Math.max(Math.max(x2 - x1, y2 - y1) * 3.2, 45);
  const from = { t: controls.target.clone(), p: camera.position.clone() };
  const to = { t: target, p: target.clone().add(new THREE.Vector3(dist * 0.25, dist, dist * 0.55)) };
  camera.up.set(0, 1, 0);
  focusAnim = { from, to, t0: performance.now(), ms: 450 };
}

// ---------------------------------------------------------------------------
// Estados vindos da simulação

const highlightMat = new THREE.MeshBasicMaterial({ color: 0x7fb2ff, wireframe: true, transparent: true, opacity: 0.7 });

function posicionarLuz(entry) {
  if (!entry.light) return;
  const topo = entry.topo || entry.fp.altura;
  entry.light.position.y = topo + 0.7;
  entry.halo.position.y = topo * 0.8;
  entry.halo.material.userData.altura.value = topo * 0.8 - 0.15; // um pouco acima do cobre e da serigrafia
}

function setLed(entry, on, colorName, brilho = 1) {
  if (!entry.lens) return;
  const luz = on ? Math.pow(brilho, 0.45) : 0; // o olho vê um PWM de 25 % com mais de metade do brilho
  const col = LED_COLORS[colorName] ?? LED_COLORS.vermelho;
  if (!entry.light) {
    entry.light = new THREE.PointLight(col, 0, 30, 1.6);
    entry.lens.parent.add(entry.light);
    const lado = Math.max(entry.fp.caixa[2] - entry.fp.caixa[0], entry.fp.caixa[3] - entry.fp.caixa[1]);
    entry.halo = new THREE.Sprite(materialHalo(col, lado / 2));
    const s = lado * 4.5;
    entry.halo.scale.set(s, s, s);
    entry.lens.parent.add(entry.halo);
    posicionarLuz(entry);
  }
  entry.lens.material.color.setHex(new THREE.Color(col).multiplyScalar(0.35 + 0.65 * luz).getHex());
  entry.lens.material.emissive.setHex(on ? col : 0x000000);
  entry.lens.material.emissiveIntensity = 2.4 * luz;
  entry.light.intensity = 8 * luz;
  entry.halo.visible = on;
  entry.halo.material.opacity = luz;
  if (entry.modelMats) {
    for (const m of entry.modelMats) {
      if (!m.emissive) continue;
      m.emissive.setHex(on ? col : 0x000000);
      m.emissiveIntensity = 0.9 * luz;
    }
  }
}

function setButton(entry, pressed) {
  // Botão da placa: desce um pouco enquanto está premido e fica com o contorno verde.
  if (entry.baseY === undefined) entry.baseY = entry.group.position.y;
  const lado = entry.fp.lado === "B" ? 1 : -1;
  entry.group.position.y = entry.baseY + (pressed ? lado * 0.35 : 0);
  setRelay(entry, pressed);
}

function setRelay(entry, on) {
  let ind = entry.indicator;
  if (!ind) {
    const [x1, y1, x2, y2] = entry.fp.caixa;
    const geo = new THREE.EdgesGeometry(new THREE.BoxGeometry(x2 - x1 + 0.6, entry.fp.altura + 0.6, y2 - y1 + 0.6));
    ind = new THREE.LineSegments(geo, new THREE.LineBasicMaterial({ color: 0x5fcf8a, transparent: true, opacity: 0.9 }));
    ind.position.set((x1 + x2) / 2, entry.fp.altura / 2, (y1 + y2) / 2);
    entry.group.add(ind);
    entry.indicator = ind;
  }
  ind.visible = on;
}

const hlBoxes = new Map();
function highlight(ref, on) {
  const e = byRef.get(ref);
  if (!e) return;
  let b = hlBoxes.get(ref);
  if (!b) {
    const [x1, y1, x2, y2] = e.fp.caixa;
    b = new THREE.Mesh(new THREE.BoxGeometry(x2 - x1 + 1.2, e.fp.altura + 1.2, y2 - y1 + 1.2), highlightMat);
    b.position.set((x1 + x2) / 2, e.fp.altura / 2, (y1 + y2) / 2);
    e.group.add(b);
    hlBoxes.set(ref, b);
  }
  b.visible = on;
}

const states = new Map(); // ref -> card
let semPlaca = false; // sem .kicad_pcb (só o esquemático): as peças da placa vão para o painel
function applyCard(card) {
  states.set(card.ref, card);
  if (card.avaria || card.modo === "nunca") markBroken(card.ref);
  // Pinos do MCU sem firmware: não são uma peça da placa 3D, ficam sempre no painel.
  if (card.local === "placa" && card.tipo !== "adc_isolado" && card.tipo !== "pino" && !semPlaca) {
    const e = byRef.get(card.ref);
    if (e) {
      if (card.tipo === "led") setLed(e, card.aceso, card.cor, card.brilho);
      if (card.tipo === "rele") setRelay(e, card.aceso);
      if (card.entrada) setButton(e, card.aceso);
    }
  } else {
    renderExternal(card);
  }
}

// ---------------------------------------------------------------------------
// Painel de periféricos externos

// Ícones dos cartões: um .svg por tipo em ui/icones/ (regras e modelo em ui/icones/LEIA-ME.md),
// servidos em /icones/<nome>.svg e carregados no init. Desenham-se com currentColor: a cor vem
// da categoria (variáveis --icone-* da barra.css, com uma cor de recurso que serve nos dois temas).
const CATEGORIA_ICONE = {
  fonte: "energia", bateria: "energia", pre_carga: "energia",
  carga: "saida", sinal: "saida", led: "saida", rele: "saida",
  botao: "entrada", interruptor: "entrada", entrada: "entrada", reset: "entrada", analogico: "entrada",
  pino: "entrada",
  ecra: "comunicacao", sensor: "comunicacao", can: "comunicacao", adc_isolado: "comunicacao",
};
const COR_CATEGORIA = {
  energia: "var(--icone-energia, #D99A2B)", saida: "var(--icone-saida, #2F7FD8)",
  entrada: "var(--icone-entrada, #9B6FE0)", comunicacao: "var(--icone-comunicacao, #1FA9C9)",
};
const SVG_ICONE = {};
async function carregarIcones() {
  await Promise.all(Object.keys(CATEGORIA_ICONE).map(async (n) => {
    try {
      const r = await fetch(`/icones/${n}.svg`);
      if (r.ok) SVG_ICONE[n] = await r.text();
    } catch { /* sem o ícone, o cartão fica só com o texto */ }
  }));
}
function icone(nome) {
  const n = nome in SVG_ICONE ? nome : "sinal";
  const svg = (SVG_ICONE[n] || "").replace("<svg ", '<svg width="20" height="20" ');
  return `<span style="display:inline-flex;color:${COR_CATEGORIA[CATEGORIA_ICONE[n]]}">${svg}</span>`;
}
const TITULOS = {
  fonte: "Fonte", bateria: "Bateria", carga: "Carga no relé", led: "LED externo", sinal: "Sinal digital",
  botao: "Botão", interruptor: "Interruptor", entrada: "Entrada digital", reset: "Reset",
  analogico: "Sinal analógico", ecra: "Ecrã OLED", sensor: "Sensor",
  can: "Nó CAN", pre_carga: "Sistema de tração", adc_isolado: "ADC isolado",
  pino: "Pino do MCU",
};
const TITULOS_PLACA = { led: "LED", rele: "Relé" }; // peças da placa no painel (sem .kicad_pcb)
const ENTRADAS = new Set(["botao", "interruptor", "entrada", "reset", "analogico"]);
const I2C = new Set(["ecra", "sensor"]);
const volts = (x) => Number(x).toFixed(2).replace(".", ",") + " V";

// Ecrã SSD1306: RAM em páginas de 8 linhas; com A1/C8 (o habitual) fica direita.
function desenharEcra(cv, card) {
  const ctx = cv.getContext("2d");
  const est = card.estado || {};
  const img = ctx.createImageData(128, 64);
  const hex = card.imagem || "";
  const ligado = !!est.ligado && !card.avaria;
  const vx = est.virado_x ?? 1, vy = est.virado_y ?? 1, inv = est.invertido ? 1 : 0, ini = est.linha_ini || 0;
  const brilho = 120 + Math.round(135 * ((est.contraste ?? 127) / 255));
  for (let y = 0; y < 64; y++) {
    const ry = (y + ini) % 64, pg = ry >> 3, bit = ry & 7;
    for (let x = 0; x < 128; x++) {
      let on = 0;
      if (ligado) {
        const b = hex.length >= 2048 ? parseInt(hex.substr((pg * 128 + x) * 2, 2), 16) : 0;
        on = (est.tudo_aceso ? 1 : (b >> bit) & 1) ^ inv;
      }
      const sx = vx ? x : 127 - x, sy = vy ? y : 63 - y;
      const i = (sy * 128 + sx) * 4;
      img.data[i] = on ? Math.round(brilho * 0.55) : 6;
      img.data[i + 1] = on ? brilho : 10;
      img.data[i + 2] = on ? brilho : 14;
      img.data[i + 3] = 255;
    }
  }
  ctx.putImageData(img, 0, 0);
}

// Uma de cada vez, pela ordem em que se carregou: dois pedidos ao mesmo tempo podiam chegar trocados
// (largar antes de premir) e o botão ficava premido.
let filaEntradas = Promise.resolve();
function enviarEntrada(ref, valor) {
  filaEntradas = filaEntradas.then(() =>
    fetch("/entrada", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ref, valor }) })).catch(() => {});
  return filaEntradas;
}

function renderExternal(card) {
  const box = $("externos");
  box.querySelector(".empty")?.remove();
  let el = box.querySelector(`[data-ref="${CSS.escape(card.ref)}"]`);
  if (!el) {
    el = document.createElement("div");
    el.className = "card";
    el.dataset.ref = card.ref;
    el.innerHTML = '<div class="ico"></div><div><div class="t"></div><div class="s"></div><div class="v"></div></div>';
    el.addEventListener("mouseenter", () => highlight(el.dataset.conn, true));
    el.addEventListener("mouseleave", () => highlight(el.dataset.conn, false));
    // Entradas: carregar no cartão como se fosse o botão / interruptor real.
    el.addEventListener("pointerdown", () => {
      const c = states.get(el.dataset.ref);
      if (!c || !ENTRADAS.has(c.tipo) || c.tipo === "analogico") return;
      if (c.tipo === "botao") { el.dataset.premido = "1"; enviarEntrada(c.ref, true); }
      else enviarEntrada(c.ref, !c.aceso);
    });
    const solta = () => {
      // Um clique rápido larga antes de o servidor dizer que o botão ficou premido: conta o que se fez aqui.
      if (!el.dataset.premido) return;
      delete el.dataset.premido;
      enviarEntrada(el.dataset.ref, false);
    };
    el.addEventListener("pointerup", solta);
    el.addEventListener("pointerleave", solta);
    box.appendChild(el);
  }
  const conn = (card.conector || card.ref).split(".")[0];
  el.dataset.conn = conn;
  const d = card.detalhes || {};
  const titulo = card.local === "placa" ? (TITULOS_PLACA[card.tipo] || TITULOS[card.tipo]) : TITULOS[card.tipo];
  el.querySelector(".t").textContent = `${titulo || card.tipo} · ${conn}`;
  let sub = d.nome || "";
  const gp = card.gpio >= 0 ? nomeGpio(card.gpio) : d.gpio_esquema >= 0 ? `${nomeGpio(d.gpio_esquema)} sem ligação` : "";
  if (card.tipo === "carga") sub = `${d.nome || ""} · relé ${d.rele} · ${gp}`;
  else if (card.tipo === "pino") sub = `sem firmware · net ${String(d.net || "").replace(/^\//, "") || "?"}`;
  else if (card.modo === "circuito" && d.comandos) sub = "comandado " + d.comandos.replace(/\bo /g, "pelo ");
  else if (card.modo === "circuito") sub = card.local === "placa" && card.tipo === "rele" ? "pela bobina, no circuito" : "no circuito da placa";
  else if (card.tipo === "led" || card.tipo === "sinal" || ENTRADAS.has(card.tipo)) sub = `${d.nome || ""} · ${card.conector} · ${gp || "sem GPIO"}`;
  else if (card.tipo === "fonte" || card.tipo === "bateria") sub = `${d.nome || ""} · net ${String(d.net || "").replace(/^\//, "")}` + (d.desligada ? ` · ${d.desligada}` : "");
  el.querySelector(".s").textContent = sub;
  const ico = el.querySelector(".ico");
  const v = el.querySelector(".v");
  el.classList.toggle("avaria", !!card.avaria);
  el.title = card.avaria ? "Não funciona: " + card.avaria : "";
  if (card.avaria || card.modo === "nunca") {
    ico.innerHTML = icone(card.tipo);
    v.textContent = card.avaria ? "não funciona · ver verificação" : "nunca comuta · ver verificação";
    v.className = "v err";
  } else if (card.tipo === "led") {
    ico.innerHTML = `<div class="lamp ${card.aceso ? "on" : ""}" style="--c:${CSS_COLORS[card.cor] || CSS_COLORS.verde}; opacity:${card.aceso ? 0.35 + 0.65 * Math.pow(card.brilho ?? 1, 0.45) : 1}"></div>`;
    v.textContent = card.texto;
    v.className = "v" + (card.aceso ? " on" : "");
  } else if (card.tipo === "rele") {
    ico.innerHTML = icone("rele");
    const e = card.eletrico || {};
    v.textContent = card.texto + (e.i_bobina_ma != null ? ` · bobina ${Math.round(e.i_bobina_ma)} mA` : "");
    v.className = "v" + (card.aceso ? " on" : "");
  } else if (card.tipo === "carga") {
    ico.innerHTML = icone("carga");
    const t = d.terminais || {};
    const no = Object.keys(t).find((k) => /^NO/.test(k)), nc = Object.keys(t).find((k) => /^NC/.test(k));
    v.innerHTML = `<div class="sw"><span class="${card.aceso ? "on" : ""}">COM–NO ${esc(t[no])}</span><span class="${card.aceso ? "" : "on"}">COM–NC ${esc(t[nc])}</span></div>`;
    v.className = "v";
  } else if (card.tipo === "ecra") {
    ico.innerHTML = icone("ecra");
    el.title = "";
    v.className = "v";
    let cv = v.querySelector("canvas");
    if (!cv) {
      v.innerHTML = '<canvas class="oled" width="128" height="64"></canvas>';
      cv = v.querySelector("canvas");
    }
    desenharEcra(cv, card);
    v.querySelector(".nota")?.remove();
    const nota = card.avaria ? "não responde: " + card.avaria
      : !card.firmware ? "o firmware não vê o ecrã: falta o QEMU do pcbsim (pcbsim instalar-qemu --compilar)"
      : `0x${(card.detalhes.endereco ?? 0x3c).toString(16).toUpperCase()} · SDA GPIO${card.detalhes.sda_gpio} · SCL GPIO${card.detalhes.scl_gpio}` + (card.estado && card.estado.ligado === 0 ? " · desligado pelo firmware" : "");
    const n = document.createElement("div");
    n.className = "nota";
    n.textContent = nota;
    v.appendChild(n);
  } else if (card.tipo === "sensor") {
    ico.innerHTML = icone("sensor");
    el.title = "";
    v.className = "v on";
    const d = card.detalhes;
    if (!v.querySelector(".sensor")) {
      v.innerHTML = '<div class="analog sensor" data-k="temperatura_c"><input type="range" min="-20" max="60" step="0.5"><span></span></div>' +
        '<div class="analog sensor" data-k="humidade"><input type="range" min="0" max="100" step="1"><span></span></div>';
      for (const linha of v.querySelectorAll(".sensor")) {
        const r = linha.querySelector("input");
        let ultimo = 0, pendente = null;
        const manda = () => { ultimo = Date.now(); pendente = null; enviarEntrada(el.dataset.ref, { [linha.dataset.k]: Number(r.value) }); };
        r.addEventListener("input", () => {
          linha.querySelector("span").textContent = linha.dataset.k === "humidade" ? `${r.value} %` : `${Number(r.value).toFixed(1).replace(".", ",")} °C`;
          if (Date.now() - ultimo > 80) manda(); else if (!pendente) pendente = setTimeout(manda, 80);
        });
        r.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        r.addEventListener("change", manda);
      }
    }
    for (const linha of v.querySelectorAll(".sensor")) {
      const r = linha.querySelector("input"), k = linha.dataset.k;
      if (document.activeElement !== r) r.value = d[k] ?? (k === "humidade" ? 50 : 22);
      linha.querySelector("span").textContent = k === "humidade" ? `${Math.round(d[k] ?? 50)} %` : `${Number(d[k] ?? 22).toFixed(1).replace(".", ",")} °C`;
    }
    v.querySelector(".nota")?.remove();
    const n = document.createElement("div");
    n.className = "nota";
    n.textContent = card.avaria ? "não responde: " + card.avaria
      : !card.firmware ? "o firmware não vê o sensor: falta o QEMU do pcbsim (pcbsim instalar-qemu --compilar)"
      : `SHT3x em 0x${(d.endereco ?? 0x44).toString(16).toUpperCase()} · SDA GPIO${d.sda_gpio} · SCL GPIO${d.scl_gpio}`;
    v.appendChild(n);
  } else if (card.tipo === "pino") {
    // Sem firmware: o utilizador faz de firmware e põe o pino a 0, a 1 ou solto (entrada).
    ico.innerHTML = icone("pino");
    el.title = "";
    v.className = "v" + (card.estado !== "z" ? " on" : "") + (card.acima_do_maximo ? " err" : "");
    let seg = v.querySelector(".estados");
    if (!seg) {
      v.innerHTML = '<div class="estados"></div><div class="lido"></div>';
      seg = v.querySelector(".estados");
      for (const [val, txt] of [["z", "Solto"], ["0", "0"], ["1", "1"]]) {
        const b = document.createElement("button");
        b.type = "button";
        b.dataset.valor = val;
        b.textContent = txt;
        b.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        b.addEventListener("click", (ev) => { ev.stopPropagation(); enviarEntrada(el.dataset.ref, val); });
        seg.appendChild(b);
      }
    }
    for (const b of seg.querySelectorAll("button")) {
      b.classList.toggle("ativo", b.dataset.valor === card.estado);
      b.disabled = !!d.so_entrada && b.dataset.valor !== "z";
    }
    v.querySelector(".lido").textContent = card.texto;
  } else if (card.tipo === "analogico") {
    ico.innerHTML = icone("analogico");
    el.title = "";
    v.className = "v on";
    let r = v.querySelector("input[type=range]");
    if (!r) {
      v.innerHTML = '<div class="analog"><input type="range" min="0" step="0.01"><span></span></div>';
      r = v.querySelector("input");
      // Enquanto se arrasta, manda o valor no máximo a cada 50 ms.
      let ultimo = 0, pendente = null;
      const manda = () => { ultimo = Date.now(); pendente = null; enviarEntrada(el.dataset.ref, Number(r.value)); };
      r.addEventListener("input", () => {
        v.querySelector("span").textContent = volts(r.value);
        if (Date.now() - ultimo > 50) manda(); else if (!pendente) pendente = setTimeout(manda, 50);
      });
      r.addEventListener("pointerdown", (ev) => ev.stopPropagation());
      r.addEventListener("change", manda);
    }
    r.max = card.tensao_max ?? 3.3;
    if (document.activeElement !== r) r.value = card.tensao ?? 0;
    v.querySelector("span").textContent = volts(card.tensao ?? 0);
    v.querySelector(".nota")?.remove();
    if (!card.firmware) {
      const n = document.createElement("div");
      n.className = "nota";
      n.textContent = "o firmware não lê este valor: falta o QEMU com entradas (pcbsim instalar-qemu --compilar) ou o GPIO não tem ADC";
      v.appendChild(n);
    }
  } else if (ENTRADAS.has(card.tipo)) {
    ico.innerHTML = icone(card.tipo);
    el.classList.add("entrada");
    el.title = card.tipo === "botao" ? "Carrega para premir" : "Clica para mudar";
    v.innerHTML = "";
    v.className = "v" + (card.aceso ? " on" : "");
    v.textContent = card.texto;
    if (!card.firmware) {
      const n = document.createElement("div");
      n.className = "nota";
      n.textContent = "o firmware não vê esta entrada: falta o QEMU com entradas (pcbsim instalar-qemu --compilar)";
      v.appendChild(n);
    }
  } else if (card.tipo === "fonte" || card.tipo === "bateria") {
    ico.innerHTML = icone(card.tipo);
    const e = card.energia || {};
    const n = (x, c = 2) => Number(x).toFixed(c).replace(".", ",");
    const lim = d.corrente_max_a ? ` · limite ${n(d.corrente_max_a * 1000, 0)} mA` : "";
    v.className = "v on" + (e.excesso ? " err" : "");
    let html = `<div>${esc(card.texto)}${lim}</div>`;
    if (card.tipo === "bateria" && e.carga_pct != null) {
      const aut = e.autonomia_h == null ? "" : e.autonomia_h >= 1 ? ` · ${n(e.autonomia_h, 1)} h` : ` · ${Math.round(e.autonomia_h * 60)} min`;
      html += `<div class="bat"><div class="nivel" style="width:${Math.max(0, Math.min(100, e.carga_pct))}%"></div></div>` +
        `<div class="nota">${d.capacidade_mah ? n(d.capacidade_mah, 0) + " mAh" : ""}${aut} restantes</div>` +
        `<div class="analog bat-ctl"><input type="range" min="0" max="100" step="1" title="Carga da bateria"><select title="Descarregar mais depressa">` +
        [1, 60, 600, 3600].map((k) => `<option value="${k}">×${k}</option>`).join("") + `</select></div>`;
    }
    for (const r of card.reguladores || []) {
      html += `<div class="nota${r.fora_de_regulacao ? " err" : ""}">${r.ref}: ${n(r.vin)} → ${n(r.vout)} V · ${n(r.corrente_ma, 0)} mA · ${n(r.potencia_w)} W${r.fora_de_regulacao ? " · fora de regulação" : ""}</div>`;
    }
    const ativo = v.querySelector(".bat-ctl input");
    if (!(ativo && document.activeElement === ativo)) {
      v.innerHTML = html;
      const ctl = v.querySelector(".bat-ctl");
      if (ctl) {
        const r = ctl.querySelector("input"), sel = ctl.querySelector("select");
        r.value = Math.round(e.carga_pct);
        sel.value = String(e.acelerar || 1);
        r.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        r.addEventListener("change", () => enviarEntrada(el.dataset.ref, { carga_pct: Number(r.value) }));
        sel.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        sel.addEventListener("change", () => enviarEntrada(el.dataset.ref, { acelerar: Number(sel.value) }));
      }
    }
  } else if (card.tipo === "can") {
    ico.innerHTML = icone("can");
    el.title = "";
    v.className = "v on";
    // Mensagens que se enviam (editáveis: ID#dados@ms) e as que o firmware enviou
    if (!v.querySelector(".can-tx")) {
      v.innerHTML = '<div class="can-tx"></div><div class="can-rx nota"></div>';
    }
    const tx = v.querySelector(".can-tx");
    const per = card.detalhes.periodicos || [];
    if (!tx.contains(document.activeElement)) {
      tx.innerHTML = "";
      per.forEach((f, i) => {
        const inp = document.createElement("input");
        inp.value = f;
        inp.title = "ID#dados@período em ms (hexadecimal). Enter para enviar.";
        inp.className = "can-in";
        inp.addEventListener("pointerdown", (ev) => ev.stopPropagation());
        inp.addEventListener("keydown", (ev) => {
          if (ev.key !== "Enter") return;
          const lista = [...tx.querySelectorAll("input")].map((x) => x.value.trim()).filter(Boolean);
          enviarEntrada(el.dataset.ref, lista);
          inp.blur();
        });
        tx.appendChild(inp);
      });
      const corte = document.createElement("button");
      corte.textContent = card.detalhes.desligado ? "ligar o CAN" : "cortar o CAN";
      corte.addEventListener("pointerdown", (ev) => ev.stopPropagation());
      corte.addEventListener("click", () => enviarEntrada(el.dataset.ref, card.detalhes.desligado ? "ligado" : "desligado"));
      tx.appendChild(corte);
    }
    const rx = card.recebidas || {};
    v.querySelector(".can-rx").textContent = Object.keys(rx).length
      ? "recebe " + Object.entries(rx).map(([id, r]) => `${id}#${r.dados}`).join(" · ")
      : (card.firmware ? "ainda não recebeu nada" : "o firmware não vê o CAN: falta o QEMU do pcbsim");
  } else if (card.tipo === "pre_carga") {
    ico.innerHTML = icone("pre_carga");
    el.title = "";
    v.className = "v on";
    const pct = card.v_acumulador > 0 ? Math.max(0, Math.min(100, 100 * card.v_veiculo / card.v_acumulador)) : 0;
    const nomes = { pre: "pré-carga", air_mais: "AIR+", air_menos: "AIR−" };
    const reles = Object.entries(card.reles || {}).map(([n, f]) => `<span class="${f ? "on" : ""}">${nomes[n] || n}</span>`).join("");
    const falhas = [["f2_aberto", "F2 aberto"], ["colados=pre", "pré colado"], ["colados=air_mais", "AIR+ colado"], ["nao_fecham=air_mais", "AIR+ não fecha"], ["nao_fecham=air_menos", "AIR− não fecha"]];
    const d = card.detalhes;
    const ativa = (k) => k === "f2_aberto" ? !!d.f2_aberto : (d[k.split("=")[0]] || []).includes(k.split("=")[1]);
    v.innerHTML = `<div class="sw">${reles}</div>` +
      `<div class="bat"><div class="nivel" style="width:${pct}%"></div></div>` +
      `<div class="nota">acumulador ${Math.round(card.v_acumulador)} V · veículo ${Math.round(card.v_veiculo)} V (${Math.round(pct)} %) · τ ${(d.r_pre_ohm * d.c_uf * 1e-6).toFixed(2).replace(".", ",")} s</div>` +
      `<div class="sw falhas">${falhas.map(([k, t]) => `<span data-k="${k}" class="${ativa(k) ? "on" : ""}" title="Falha simulada">${t}</span>`).join("")}</div>`;
    for (const s of v.querySelectorAll(".falhas span")) {
      s.addEventListener("pointerdown", (ev) => ev.stopPropagation());
      s.addEventListener("click", () => {
        const k = s.dataset.k;
        if (k === "f2_aberto") return enviarEntrada(el.dataset.ref, `f2_aberto=${d.f2_aberto ? 0 : 1}`);
        const [campo, nome] = k.split("=");
        const lista = new Set(d[campo] || []);
        lista.has(nome) ? lista.delete(nome) : lista.add(nome);
        enviarEntrada(el.dataset.ref, `${campo}=${[...lista].join(",")}`);
      });
    }
  } else if (card.tipo === "adc_isolado") {
    ico.innerHTML = icone("adc_isolado");
    v.textContent = card.texto;
    v.className = "v" + (card.firmware ? " on" : " err");
  } else {
    ico.innerHTML = icone("sinal");
    v.textContent = card.texto;
    v.className = "v" + (card.aceso ? " on" : "");
  }
  $("nperif").textContent = box.querySelectorAll(".card").length;
}

function eletricoTexto(e) {
  const n = (x, d = 1) => Number(x).toFixed(d).replace(".", ",");
  const um = (d) => (d.v_bobina !== undefined ? `bobina ${n(d.v_bobina, 2)} V, ${n(d.i_bobina_ma, 0)} mA` : `${n(d.i_ma)} mA`);
  if (e.i_ma !== undefined) return `${n(e.i_ma)} mA`;
  return `GPIO a 0: ${um(e["0"])} · a 1: ${um(e["1"])}`;
}


// ---------------------------------------------------------------------------
// Editor das entradas e saídas (guardado no ficheiro .pcb_sim)

let edCfg = null; // resposta de /config
let edLista = []; // rascunho dos [[externo]]
const temApi = () => !!(window.pywebview && window.pywebview.api);

function nomeFicheiro(f) { return f ? f.split(/[\\/]/).pop() : ""; }

function mostrarFicheiro(cfg) {
  const el = $("ficheiro");
  el.textContent = cfg.existe ? nomeFicheiro(cfg.ficheiro) : "projeto sem .pcb_sim";
  el.title = cfg.existe ? cfg.ficheiro : `Ao guardar fica em ${cfg.ficheiro}`;
}

async function carregarConfig() {
  const r = await fetch("/config");
  if (!r.ok) return null;
  edCfg = await r.json();
  mostrarFicheiro(edCfg);
  $("editar").hidden = false;
  return edCfg;
}

function pinoInfo(pino) {
  for (const c of edCfg.conectores) for (const p of c.pinos) if (p.pino === pino) return p;
  return null;
}

function novoId(tipo) {
  const base = { botao: "BOTAO", interruptor: "INTERRUPTOR", entrada: "ENTRADA", led: "LED", sinal: "SINAL", fonte: "FONTE", bateria: "BATERIA", carga: "CARGA",
    analogico: "ANALOGICO", ecra: "ECRA", sensor: "SENSOR", can: "CAN", pre_carga: "TRACAO" }[tipo] || "EXT";
  let n = 1;
  while (edLista.some((e) => e.id === `${base}${n}`)) n++;
  return `${base}${n}`;
}

async function abrirEditor() {
  await carregarConfig();
  edLista = structuredClone(edCfg.externos);
  $("ed-ficheiro").textContent = edCfg.existe ? `Ficheiro: ${edCfg.ficheiro}` : `Ainda não há ficheiro: ao guardar fica em ${edCfg.ficheiro}`;
  $("ed-como").hidden = !temApi();
  $("ed-erro").textContent = "";
  preencherCatalogo();
  renderEditor();
  $("editor").hidden = false;
}

// Catálogo de periféricos (fichas [[periferico]]): predefinições dos tipos que já existem.
const fichaDe = (id) => (edCfg.catalogo || []).find((f) => f.id === id) || null;

function preencherCatalogo() {
  const sel = $("ed-catalogo");
  const cat = edCfg.catalogo || [];
  sel.innerHTML = "";
  sel.hidden = !cat.length;
  sel.appendChild(opt("", "+ Do catálogo…", true));
  let grupo = null;
  for (const f of cat) {
    if (!grupo || grupo.label !== f.categoria_nome) {
      grupo = document.createElement("optgroup");
      grupo.label = f.categoria_nome;
      sel.appendChild(grupo);
    }
    const o = opt(f.id, f.nome, false);
    o.title = f.descricao || f.tipo;
    grupo.appendChild(o);
  }
}

function pinoPara(motor) {
  // Onde ligar um periférico novo: um ponto de partida, que se muda na linha.
  const usado = (p) => edLista.some((e) => e.conector === p);
  const conectores = edCfg.conectores || [];
  if (motor === "carga" || I2C.has(motor)) {
    const i2c = I2C.has(motor) && conectores.find((c) => c.pinos.some((p) => /SDA/i.test(`${p.nome} ${p.net}`)));
    return (i2c || conectores[0])?.ref || "J1";
  }
  const pinos = conectores.flatMap((c) => c.pinos);
  let p = null;
  if (motor === "fonte" || motor === "bateria") {
    const rail = /(^|[^A-Z])(VIN|VBAT|VBUS|VCC|BAT|\+?\d+V\d*)([^A-Z]|$)/i;
    const rails = pinos.filter((x) => x.gpio == null && x.net && rail.test(x.net.replace(/^\//, "")));
    p = rails.find((x) => !usado(x.pino)) || rails[0];
  } else {
    p = pinos.find((x) => x.gpio != null && !usado(x.pino));
  }
  return (p || pinos[0])?.pino || "J1.1";
}

function adicionarDoCatalogo(id) {
  const f = fichaDe(id);
  if (!f) return;
  edLista.push({ id: novoId(f.motor), tipo: f.motor, predefinicao: f.id, nome: f.nome, conector: pinoPara(f.motor), ligado: true,
    origem: "manual", parametros: structuredClone(f.parametros), _gpio_auto: true, _ativo_auto: true });
  renderEditor();
  $("ed-lista").scrollTop = 1e9;
}

function opt(value, label, sel) {
  const o = document.createElement("option");
  o.value = value;
  o.textContent = label;
  if (sel) o.selected = true;
  return o;
}

function campo(label, el, cls = "") {
  const l = document.createElement("label");
  if (cls) l.className = cls;
  l.append(label, el);
  return l;
}

function renderEditor() {
  const box = $("ed-lista");
  box.innerHTML = "";
  if (!edLista.length) box.innerHTML = '<div class="empty">Nenhuma entrada ou saída. Usa "+ Adicionar".</div>';
  edLista.forEach((e, i) => box.appendChild(linhaEditor(e, i)));
}

function linhaEditor(e, i) {
  const row = document.createElement("div");
  row.className = "ext" + (e.ligado === false ? " fora" : "");
  row.draggable = true;
  row.dataset.i = i;
  // Arrastar para mudar a ordem (é a ordem do painel e do ficheiro).
  row.addEventListener("dragstart", (ev) => { row.classList.add("drag"); ev.dataTransfer.setData("text/plain", String(i)); });
  row.addEventListener("dragend", () => row.classList.remove("drag"));
  row.addEventListener("dragover", (ev) => { ev.preventDefault(); row.classList.add("sobre"); });
  row.addEventListener("dragleave", () => row.classList.remove("sobre"));
  row.addEventListener("drop", (ev) => {
    ev.preventDefault();
    row.classList.remove("sobre");
    const de = Number(ev.dataTransfer.getData("text/plain"));
    if (Number.isNaN(de) || de === i) return;
    const [x] = edLista.splice(de, 1);
    edLista.splice(i, 0, x);
    renderEditor();
  });

  const pega = document.createElement("div");
  pega.className = "pega";
  pega.textContent = "⋮⋮";
  pega.title = "Arrastar para mudar a ordem";

  const campos = document.createElement("div");
  campos.className = "campos";
  const mudar = () => renderEditor();

  // Tipo
  const tipo = document.createElement("select");
  for (const [k, v] of Object.entries(edCfg.tipos)) tipo.appendChild(opt(k, v, k === e.tipo));
  tipo.onchange = () => {
    e.tipo = tipo.value;
    e.parametros = {};
    const f = fichaDe(e.predefinicao);
    if (f && e.nome === f.nome) delete e.nome;
    delete e.predefinicao; // a ficha é de outro tipo
    delete e.gpio; e._gpio_auto = true;
    delete e.ativo; e._ativo_auto = true;
    if ((e.tipo === "carga" || I2C.has(e.tipo)) && e.conector.includes(".")) e.conector = e.conector.split(".")[0];
    mudar();
  };
  campos.appendChild(campo("Tipo", tipo, "c3"));

  // Nome
  const nome = document.createElement("input");
  nome.value = e.nome || "";
  nome.placeholder = e.id;
  nome.oninput = () => { e.nome = nome.value; };
  campos.appendChild(campo("Nome", nome, "c3"));

  // Onde liga: pino do conector (ou o conector inteiro, para a carga de um relé)
  const onde = document.createElement("select");
  let achou = false;
  for (const c of edCfg.conectores) {
    if (e.tipo === "carga" || I2C.has(e.tipo)) {
      const s = c.ref === e.conector;
      achou ||= s;
      onde.appendChild(opt(c.ref, `${c.ref}${c.valor ? " · " + c.valor : ""}`, s));
      continue;
    }
    const g = document.createElement("optgroup");
    g.label = `${c.ref}${c.valor ? " · " + c.valor : ""}`;
    for (const p of c.pinos) {
      const s = p.pino === e.conector;
      achou ||= s;
      const net = (p.net || "sem ligação").replace(/^\//, "");
      g.appendChild(opt(p.pino, `${p.pino}${p.nome && p.nome !== p.pino.split(".")[1] ? " (" + p.nome + ")" : ""} · ${net}${p.gpio != null ? " · " + nomeGpio(p.gpio) : ""}`, s));
    }
    onde.appendChild(g);
  }
  if (!achou) onde.insertBefore(opt(e.conector, `${e.conector} (não existe na placa)`, true), onde.firstChild);
  onde.onchange = () => { e.conector = onde.value; mudar(); };
  campos.appendChild(campo(e.tipo === "carga" || I2C.has(e.tipo) ? "Conector" : "Pino do conector", onde, "c3"));

  if (e.tipo === "fonte" || e.tipo === "bateria") {
    const p = (e.parametros ||= {});
    const v = document.createElement("input");
    v.type = "number"; v.step = "0.1"; v.min = "0"; v.value = p.tensao_v ?? (e.tipo === "bateria" ? 3.7 : 5);
    v.oninput = () => { p.tensao_v = v.value === "" ? undefined : Number(v.value); };
    campos.appendChild(campo("Tensão (V)", v, ""));
    const a = document.createElement("input");
    a.type = "number"; a.step = "0.1"; a.min = "0"; a.value = p.corrente_max_a ?? "";
    a.placeholder = "—";
    a.oninput = () => { p.corrente_max_a = a.value === "" ? undefined : Number(a.value); };
    campos.appendChild(campo("Limite (A)", a, "c2"));
    if (e.tipo === "bateria") {
      const num = (chave, padraoV, rotulo, passo) => {
        const x = document.createElement("input");
        x.type = "number"; x.step = passo; x.min = "0"; x.value = p[chave] ?? padraoV;
        x.oninput = () => { p[chave] = x.value === "" ? undefined : Number(x.value); };
        campos.appendChild(campo(rotulo, x, "c2"));
      };
      num("capacidade_mah", 1000, "Capacidade (mAh)", "50");
      num("carga_pct", 100, "Carga ao arrancar (%)", "5");
    }
  } else if (I2C.has(e.tipo)) {
    const p = (e.parametros ||= {});
    const end = document.createElement("input");
    const padrao = e.tipo === "ecra" ? 0x3c : 0x44;
    end.value = "0x" + (p.endereco ?? padrao).toString(16).toUpperCase().padStart(2, "0");
    end.title = e.tipo === "ecra" ? "SSD1306: 0x3C ou 0x3D" : "SHT3x: 0x44 ou 0x45";
    end.oninput = () => { const v = parseInt(end.value, 16); if (!Number.isNaN(v)) p.endereco = v; };
    campos.appendChild(campo("Endereço I2C", end, "c2"));
    if (e.tipo === "sensor") {
      const num = (chave, padraoV, rotulo, passo) => {
        const n = document.createElement("input");
        n.type = "number"; n.step = passo; n.value = p[chave] ?? padraoV;
        n.oninput = () => { p[chave] = n.value === "" ? undefined : Number(n.value); };
        campos.appendChild(campo(rotulo, n, "c2"));
      };
      num("temperatura_c", 22, "Temperatura (°C)", "0.5");
      num("humidade", 50, "Humidade (%)", "1");
    }
  } else {
    // GPIO: automático (pelas pistas da placa) ou escolhido à mão
    const gp = document.createElement("select");
    const pin = e.conector.includes(".") ? pinoInfo(e.conector) : null;
    const auto = e.tipo === "carga" ? "pelo relé" : pin && pin.gpio != null ? nomeGpio(pin.gpio) : "nenhum";
    gp.appendChild(opt("auto", `Pela placa (${auto})`, e._gpio_auto !== false));
    for (const g of edCfg.gpios) gp.appendChild(opt(String(g), nomeGpio(g), e._gpio_auto === false && e.gpio === g));
    gp.onchange = () => {
      if (gp.value === "auto") { e._gpio_auto = true; delete e.gpio; } else { e._gpio_auto = false; e.gpio = Number(gp.value); }
    };
    campos.appendChild(campo("GPIO", gp, "c2"));

    const at = document.createElement("select");
    const padrao = ENTRADAS.has(e.tipo) ? (e.tipo === "entrada" ? "alto" : "baixo") : "alto";
    at.appendChild(opt("auto", `Automático`, e._ativo_auto !== false));
    at.appendChild(opt("alto", ENTRADAS.has(e.tipo) ? "Ativo a 1 (liga a 3V3)" : "Ativo a 1", e._ativo_auto === false && e.ativo === "alto"));
    at.appendChild(opt("baixo", ENTRADAS.has(e.tipo) ? "Ativo a 0 (liga a GND)" : "Ativo a 0", e._ativo_auto === false && e.ativo === "baixo"));
    at.title = `Automático: ${e.ativo || padrao}`;
    at.onchange = () => {
      if (at.value === "auto") { e._ativo_auto = true; delete e.ativo; } else { e._ativo_auto = false; e.ativo = at.value; }
    };
    if (e.tipo !== "analogico") campos.appendChild(campo("Nível ativo", at, "c2"));

    if (e.tipo === "led") {
      const p = (e.parametros ||= {});
      const cor = document.createElement("select");
      for (const c of edCfg.cores) cor.appendChild(opt(c, c, (p.cor || "verde") === c));
      cor.onchange = () => { p.cor = cor.value; };
      campos.appendChild(campo("Cor", cor, "c2"));
    } else if (e.tipo === "carga") {
      const p = (e.parametros ||= {});
      const c = document.createElement("input");
      c.value = p.carga || ""; c.placeholder = "ex.: lâmpada 230 V";
      c.oninput = () => { p.carga = c.value || undefined; };
      campos.appendChild(campo("O que está ligado", c, "c2"));
    } else if (e.tipo === "botao" || e.tipo === "interruptor") {
      const p = (e.parametros ||= {});
      const st = document.createElement("select");
      st.appendChild(opt("0", e.tipo === "botao" ? "Solto" : "Desligado", !p.premido));
      st.appendChild(opt("1", e.tipo === "botao" ? "Premido" : "Ligado", !!p.premido));
      st.onchange = () => { p.premido = st.value === "1"; };
      campos.appendChild(campo("Ao arrancar", st, "c2"));
    } else if (e.tipo === "entrada") {
      const p = (e.parametros ||= {});
      const st = document.createElement("select");
      st.appendChild(opt("0", "Nível 0", !p.nivel));
      st.appendChild(opt("1", "Nível 1", !!p.nivel));
      st.onchange = () => { p.nivel = Number(st.value); };
      campos.appendChild(campo("Ao arrancar", st, "c2"));
    } else if (e.tipo === "analogico") {
      const p = (e.parametros ||= {});
      const num = (chave, padrao, rotulo) => {
        const n = document.createElement("input");
        n.type = "number"; n.step = "0.01"; n.min = "0"; n.max = "3.9";
        n.value = p[chave] ?? padrao;
        n.oninput = () => { p[chave] = n.value === "" ? undefined : Number(n.value); };
        campos.appendChild(campo(rotulo, n, "c2"));
      };
      num("tensao_v", 0, "Tensão ao arrancar (V)");
      num("tensao_max_v", 3.3, "Máximo do cursor (V)");
    }
  }

  const info = document.createElement("div");
  info.className = "tag c6";
  info.style.gridColumn = "span 6";
  const partes = [`id ${e.id}`, e.origem === "manual" ? "acrescentado à mão" : "encontrado na placa"];
  if (e.predefinicao) {
    const f = fichaDe(e.predefinicao);
    partes.push(f ? `ficha ${f.nome}` : `ficha ${e.predefinicao} (não está no catálogo)`);
    if (f && f.descricao) info.title = f.descricao;
  }
  if (e._novo) partes.push("novo desde a última vez");
  if (e.ligado === false) partes.push("retirado da simulação");
  info.textContent = partes.join(" · ");
  if (e._avaria) { info.classList.add("err"); info.textContent += ` · não funciona: ${e._avaria}`; }
  else if (e._novo) info.classList.add("novo");
  campos.appendChild(info);

  const acoes = document.createElement("div");
  acoes.className = "acoes";
  const sobe = document.createElement("button");
  sobe.className = "mini"; sobe.textContent = "↑"; sobe.title = "Subir"; sobe.disabled = i === 0;
  sobe.onclick = () => { edLista.splice(i - 1, 0, edLista.splice(i, 1)[0]); mudar(); };
  const desce = document.createElement("button");
  desce.className = "mini"; desce.textContent = "↓"; desce.title = "Descer"; desce.disabled = i === edLista.length - 1;
  desce.onclick = () => { edLista.splice(i + 1, 0, edLista.splice(i, 1)[0]); mudar(); };
  const tira = document.createElement("button");
  tira.className = "mini";
  if (e.origem === "manual") {
    tira.textContent = "✕"; tira.title = "Apagar";
    tira.onclick = () => { edLista.splice(i, 1); mudar(); };
  } else if (e.ligado === false) {
    tira.textContent = "↺"; tira.title = "Voltar a pôr na simulação";
    tira.onclick = () => { e.ligado = true; mudar(); };
  } else {
    tira.textContent = "✕"; tira.title = "Retirar da simulação (fica no ficheiro como desligado)";
    tira.onclick = () => { e.ligado = false; mudar(); };
  }
  acoes.append(sobe, desce, tira);

  row.append(pega, campos, acoes);
  return row;
}

function adicionarExterno() {
  // Por omissão, um botão no primeiro pino de conector que chega a um GPIO.
  let pino = null;
  for (const c of edCfg.conectores) for (const p of c.pinos) if (!pino && p.gpio != null && !edLista.some((e) => e.conector === p.pino)) pino = p.pino;
  pino ||= edCfg.conectores[0]?.pinos[0]?.pino || "J1.1";
  edLista.push({ id: novoId("botao"), tipo: "botao", conector: pino, ligado: true, origem: "manual", parametros: {}, _gpio_auto: true, _ativo_auto: true });
  renderEditor();
  $("ed-lista").scrollTop = 1e9;
}

function paraEnviar() {
  return edLista.map((e) => {
    const o = { ...e };
    if (e._gpio_auto !== false) delete o.gpio;
    if (e._ativo_auto !== false) delete o.ativo;
    if (o.parametros) for (const k of Object.keys(o.parametros)) if (o.parametros[k] === undefined || o.parametros[k] === "") delete o.parametros[k];
    return o;
  });
}

function fecharEditor() {
  $("editor").hidden = true;
  if (porRecarregar) aoMudarPlaca(porRecarregar);
}

async function guardarEditor(caminho) {
  const b = $("ed-guardar");
  b.disabled = true;
  $("ed-erro").textContent = "";
  try {
    const r = await fetch("/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ externos: paraEnviar(), caminho: caminho || null, guardar: true, versao: edCfg.versao }),
    });
    const j = await r.json();
    if (!r.ok) { $("ed-erro").textContent = j.erro || "Não foi possível guardar."; return; }
    edCfg = j;
    mostrarFicheiro(j);
    fecharEditor();
  } catch (err) {
    $("ed-erro").textContent = String(err);
  } finally {
    b.disabled = false;
  }
}

function cabecalho(s) {
  $("nome").textContent = s.nome || "pcbsim";
  $("mcu").textContent = s.mcu ? `${s.mcu_ref} · ${s.mcu}` : "sem MCU";
  nomesGpio = s.nomes_gpio || {};
  document.title = s.nome ? `${s.nome} — pcbsim` : "pcbsim";
}

async function recarregarEstado() {
  const s = await fetch("/estado").then((r) => r.json());
  cabecalho(s);
  limparAvarias();
  for (const [ref, c] of [...states]) if (c.local === "externo" || semPlaca) states.delete(ref);
  $("externos").innerHTML = "";
  if (!s.perifericos.some((p) => p.local === "externo" || semPlaca)) $("externos").innerHTML = '<div class="empty">Nenhum periférico ligado aos conectores.</div>';
  s.perifericos.forEach(applyCard);
  renderAvisos(s);
  if (!semPlaca) buildMarkers(s.avisos);
  mostrarEstado(s);
  return s;
}

// Os ficheiros do projeto mudaram no disco (gravados no KiCad, pela IA ou à mão) e o pcbsim já os leu outra vez.
let porRecarregar = null; // a espera de fechar o editor (não perder o que lá está) ou de acabar o Reiniciar
let aReiniciar = false;
function aoMudarPlaca(d) {
  if (!$("editor").hidden || aReiniciar) {
    porRecarregar = { ...d, vista: d.vista || !!(porRecarregar && porRecarregar.vista) };
    if (!aReiniciar) $("ed-erro").textContent = "O projeto mudou no disco. A vista atualiza-se ao fechar esta lista.";
    return;
  }
  porRecarregar = null;
  faixa("disco", d.erro ? "O projeto " + primeiraLinha(d.erro) : "");
  if (d.erro) return;
  if (d.vista) { // a placa em 3D é outra: a página toda, com a mesma câmara
    guardarVista();
    location.reload();
  } else {
    recarregarEstado();
    carregarConfig().catch(() => {});
  }
}

// ---------------------------------------------------------------------------
// Separadores da janela única: Início · Preparar · Simular (janela.py)
//
// Preparar: a placa, o cobre e os periféricos sem o QEMU; as entradas mudadas aqui
// são o estado no arranque. Simular: compila (a saída aparece no Monitor série) e
// corre. O servidor diz a fase em /estado e avisa as mudanças (evento "fase").

let fase = "simular"; // "preparar" | "a compilar" | "simular"
let comFases = false; // false: uma simulação só (serve(sim)), sem Início nem Preparar
let urlInicio = "";

const primeiraLinha = (t) => String(t).split("\n")[0];

// A faixa por cima da placa, com um motivo de cada vez: "erro" (não deu para simular), "energia" ou "disco".
function faixa(tipo, texto) {
  const b = $("banner");
  if (texto) {
    b.textContent = texto;
    b.dataset.tipo = tipo;
    b.style.display = "block";
  } else if (b.dataset.tipo === tipo) {
    b.style.display = "none";
    b.dataset.tipo = "";
  }
}
function mostrarErro(texto) { faixa("erro", texto ? "Não deu para simular: " + primeiraLinha(texto) : ""); }
window.pcbsimErro = (texto) => { mostrarErro(texto); addSerial("Erro: " + texto); };

function mostrarFase(f, erro) {
  fase = f;
  const preparar = f === "preparar";
  $("sep-preparar").classList.toggle("Sel", preparar);
  $("sep-simular").classList.toggle("Sel", !preparar);
  $("sep-simular").title = preparar ? "Simular: compila o firmware e corre-o no QEMU" : "A simular (Preparar para parar)";
  $("dica-preparar").hidden = !preparar;
  $("tempo").hidden = f !== "simular";
  $("serie").dataset.vazio = preparar ? "O firmware ainda não corre. Carrega em Simular placa (em cima, à direita) para o compilar e arrancar."
    : f === "a compilar" ? "A compilar o firmware…" : "";
  const e = $("estado");
  if (preparar) { e.textContent = "a preparar"; e.className = "pill preparar"; }
  else if (f === "a compilar") { e.textContent = "a compilar…"; e.className = "pill ocupado"; }
  mostrarErro(erro || "");
  mostrarAcoes();
}

// Botões de ação à direita da barra (como o "Slice plate" / "Print plate" do OrcaSlicer):
// Preparar → "Simular placa"; a compilar → "A compilar…" e "Parar"; simular → "Reiniciar" e "Parar".
function mostrarAcoes() {
  $("acoes").hidden = !comFases;
  const sim = $("acao-simular"), rot = sim.querySelector("span");
  $("acao-parar").hidden = fase === "preparar";
  sim.disabled = fase === "a compilar";
  rot.textContent = fase === "preparar" ? "Simular placa" : fase === "a compilar" ? "A compilar…" : "Reiniciar";
  sim.title = fase === "simular" ? "Para a simulação, compila outra vez e arranca do início" : "Compila o firmware e corre-o no QEMU";
}

async function aoMudarFase(d) {
  const antes = fase;
  if (d.fase === "a compilar") $("serie").textContent = "";
  mostrarFase(d.fase, d.erro);
  if (d.erro) addSerial("Erro: " + d.erro);
  if (d.fase === "a compilar" || (d.fase === antes && !d.erro)) return;
  // Preparar novo ou simulação nova: outros cartões, outros avisos.
  const s = await recarregarEstado();
  if (fase === "simular" && !s.alimentacao) addSerial(s.mcu ? "── firmware a correr ──" : "── placa sem MCU: o circuito a correr ──");
}

async function pedirFase(f) {
  try {
    const r = await fetch("/fase", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ fase: f }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.erro) mostrarErro(j.erro || `erro ${r.status}`);
  } catch (err) {
    mostrarErro(String(err));
  }
}

$("sep-preparar").addEventListener("click", () => { if (comFases && fase !== "preparar") pedirFase("preparar"); });
$("sep-simular").addEventListener("click", () => { if (comFases && fase === "preparar") pedirFase("simular"); });
$("acao-simular").addEventListener("click", async () => {
  if (!comFases || fase === "a compilar") return;
  aReiniciar = true; // a página não se recarrega entre os dois pedidos
  try {
    if (fase === "simular") await pedirFase("preparar"); // reiniciar: volta ao Preparar e compila de novo
    await pedirFase("simular");
  } finally {
    aReiniciar = false;
  }
  if (porRecarregar) aoMudarPlaca(porRecarregar);
});
$("acao-parar").addEventListener("click", () => { if (comFases && fase !== "preparar") pedirFase("preparar"); });

// Secções do painel lateral: um clique no título fecha e abre (como no OrcaSlicer).
document.querySelectorAll("aside .Seccao > h2").forEach((h) =>
  h.addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    h.parentElement.classList.toggle("Fechada");
  }));

$("editar").addEventListener("click", abrirEditor);
$("sm-fechar").addEventListener("click", () => ($("sem-modelo").hidden = true));
$("ed-cancelar").addEventListener("click", fecharEditor);
$("ed-add").addEventListener("click", adicionarExterno);
$("ed-catalogo").addEventListener("change", (ev) => {
  const id = ev.target.value;
  ev.target.value = "";
  if (id) adicionarDoCatalogo(id);
});
$("ed-guardar").addEventListener("click", () => guardarEditor(null));
$("ed-como").addEventListener("click", async () => {
  const f = await window.pywebview.api.guardar_como();
  if (f) guardarEditor(f);
});
$("abrir").addEventListener("click", async () => {
  const r = await window.pywebview.api.abrir();
  if (r && r.ir) location.href = r.ir; // o projeto novo já está no Preparar
  else if (r && r.erro) window.pcbsimErro(r.erro);
});
const ICONE_SOL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>';
const ICONE_LUA = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/></svg>';
// Tema escuro/claro (o mesmo do Início, guardado no espaço de trabalho)
function aplicarTema(t) {
  const claro = t === "claro";
  document.documentElement.dataset.tema = claro ? "claro" : "escuro";
  const b = $("BotaoTema"), texto = claro ? "Tema escuro" : "Tema claro";
  b.title = texto;
  b.setAttribute("aria-label", texto);
  b.innerHTML = claro ? ICONE_LUA : ICONE_SOL;
}
aplicarTema(document.documentElement.dataset.tema);
$("BotaoTema").addEventListener("click", () => {
  const novo = document.documentElement.dataset.tema === "claro" ? "escuro" : "claro";
  aplicarTema(novo);
  fetch("/tema", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tema: novo }) }).catch(() => {});
});
$("inicio").addEventListener("click", () => { if (urlInicio) location.href = urlInicio; });
function ligarApi() {
  $("abrir").hidden = !temApi();
  const api = temApi() && window.pywebview.api;
  if (api && typeof api.titulo === "function") api.titulo(document.title);
}
window.addEventListener("pywebviewready", ligarApi);

// ---------------------------------------------------------------------------
// Câmara

let fitInfo = null;
function frame(kind) {
  if (!fitInfo) return;
  const { size } = fitInfo;
  const dist = size * 1.55;
  controls.target.set(0, 0, 0);
  if (kind === "topo") camera.position.set(0, dist * 1.15, 0.001);
  else if (kind === "baixo") camera.position.set(0, -dist * 1.15, 0.001);
  else camera.position.set(dist * 0.35, dist * 0.85, dist * 0.75);
  camera.up.set(0, 1, 0);
  if (kind === "topo") camera.up.set(0, 0, -1);
  if (kind === "baixo") camera.up.set(0, 0, 1);
  camera.lookAt(0, 0, 0);
  controls.update();
  document.querySelectorAll("#vistas button").forEach((b) => b.classList.toggle("sel", b.dataset.v === kind));
}
document.querySelectorAll("#vistas button").forEach((b) => b.addEventListener("click", () => frame(b.dataset.v)));

// A câmara passa por um recarregar da página (a placa mudou no disco).
function guardarVista() {
  sessionStorage.setItem("vista", JSON.stringify({ nome: document.title, p: camera.position.toArray(), t: controls.target.toArray(), u: camera.up.toArray() }));
}
function reporVista() {
  const v = JSON.parse(sessionStorage.getItem("vista") || "null");
  sessionStorage.removeItem("vista");
  if (!v || v.nome !== document.title) return;
  camera.up.fromArray(v.u);
  camera.position.fromArray(v.p);
  controls.target.fromArray(v.t);
  controls.update();
}

// ---------------------------------------------------------------------------
// Dica ao passar o rato

const ray = new THREE.Raycaster();
const mouse = new THREE.Vector2();
const tip = $("tip");
renderer.domElement.addEventListener("pointermove", (ev) => {
  const r = renderer.domElement.getBoundingClientRect();
  mouse.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(root.children, true).find((h) => h.object.userData.ref);
  if (!hit) { tip.style.display = "none"; return; }
  const ref = hit.object.userData.ref;
  const e = byRef.get(ref);
  const st = states.get(ref);
  const extra = [...states.values()].filter((c) => c.local === "externo" && (c.conector || "").split(".")[0] === ref);
  tip.innerHTML = `<b>${esc(ref)}</b> ${e ? esc(e.fp.valor) : ""}` +
    (st ? `<div class="st">${st.tipo} · ${esc(st.texto)}${st.gpio >= 0 ? " · " + nomeGpio(st.gpio) : ""}</div>` : "") +
    (st && st.avaria ? `<div class="st" style="color:var(--err)">${esc(st.avaria)}</div>` : "") +
    (st && st.eletrico ? `<div class="st" style="color:var(--muted)">${eletricoTexto(st.eletrico)}</div>` : "") +
    (st && st.entrada ? `<div class="st" style="color:var(--muted)">carrega para premir${st.firmware ? "" : " (o firmware não vê: falta o QEMU com entradas)"}</div>` : "") +
    extra.map((c) => `<div class="st">ligado: ${TITULOS[c.tipo] || c.tipo} · ${esc(c.texto)}</div>`).join("") +
    (ter.aberto && ter.pecas[ref] && ter.pecas[ref].t_c != null
      ? `<div class="st">${ter.pecas[ref].t_c.toFixed(1).replace(".", ",")} °C · ${(ter.pecas[ref].p_w * 1000).toFixed(1).replace(".", ",")} mW</div>` : "") +
    (e && (window.__pcbsimModelos || {}).feito && !(e.pecas3d || []).length ? '<div class="st" style="color:var(--muted)">sem modelo 3D (forma simples)</div>' : "");
  tip.style.display = "block";
  tip.style.left = `${ev.clientX - r.left + 14}px`;
  tip.style.top = `${ev.clientY - r.top + 14}px`;
});
renderer.domElement.addEventListener("pointerleave", () => (tip.style.display = "none"));

// Carregar nos botões da própria placa (na vista 3D).
let premido = null;
renderer.domElement.addEventListener("pointerdown", (ev) => {
  if (ev.button !== 0) return;
  if (quemPoePontas()) return; // com o multímetro ou o osciloscópio a pôr pontas, carregar põe a ponta (ver Pontas)
  const r = renderer.domElement.getBoundingClientRect();
  mouse.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(mouse, camera);
  const hit = ray.intersectObjects(root.children, true).find((h) => h.object.userData.ref);
  const st = hit && states.get(hit.object.userData.ref);
  if (!st || !st.entrada || st.local !== "placa") return;
  controls.enabled = false; // não rodar a placa enquanto se carrega no botão
  premido = st;
  if (st.tipo === "interruptor") enviarEntrada(st.ref, !st.aceso);
  else enviarEntrada(st.ref, true);
});
window.addEventListener("pointerup", () => {
  if (!premido) return;
  if (premido.tipo !== "interruptor") enviarEntrada(premido.ref, false);
  premido = null;
  controls.enabled = true;
});


// ---------------------------------------------------------------------------
// Multímetro: pontas nos pads da placa, leitura pelo servidor (POST /medir)

const mm = { aberto: false, modo: "v", vermelha: null, preta: null, ref: null, alvo: "vermelha", pads: [], marcas: {}, t: null };
const MM_MODOS = { v: "V⎓", a: "A", ohm: "Ω", continuidade: "•))", diodo: "▶|" };

function mmPads(pcb) {
  mm.pads = [];
  for (const fp of pcb.componentes || []) {
    for (const p of fp.pads || []) {
      if (p.tipo === "np_thru_hole" || !p.n) continue;
      const cams = (p.camadas || []).join(" ");
      mm.pads.push({ ref: fp.ref, n: p.n, x: p.x, y: p.y, r: Math.max(p.w, p.h) / 2, net: p.net, topo: /\*\.Cu|F\.Cu/.test(cams), baixo: /\*\.Cu|B\.Cu/.test(cams) });
    }
  }
}

// Uma ponta (do multímetro ou do osciloscópio) espetada num pad, com o cabo da cor `cor`.
function marcaPonta(cor, pad) {
  const g = new THREE.Group();
  const ponta = new THREE.Mesh(new THREE.ConeGeometry(0.35, 2.2, 16), new THREE.MeshStandardMaterial({ color: 0xcccccc, metalness: 0.9, roughness: 0.2 }));
  ponta.rotation.x = Math.PI; ponta.position.y = 1.1;
  const cabo = new THREE.Mesh(new THREE.CylinderGeometry(0.6, 0.6, 7, 16), new THREE.MeshStandardMaterial({ color: cor, roughness: 0.5 }));
  cabo.position.y = 2.2 + 3.5;
  g.add(ponta, cabo);
  g.traverse((o) => (o.userData.terIgnorar = true));
  const y = pad.topo ? 0.04 : -T - 0.04;
  g.position.set(pad.x, y, pad.y);
  if (!pad.topo) g.rotation.x = Math.PI;
  root.add(g);
  return g;
}

function mmMarca(qual, pad) {
  if (mm.marcas[qual]) { root.remove(mm.marcas[qual]); mm.marcas[qual] = null; }
  if (pad) mm.marcas[qual] = marcaPonta(qual === "vermelha" ? 0xd3271d : 0x111111, pad);
}

// O pad onde se carregou (o mais perto do ponto da peça; `porPeca`: só os pads dessa peça).
function padMaisPerto(ev, porPeca) {
  const r = renderer.domElement.getBoundingClientRect();
  mouse.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(mouse, camera);
  const marcas = [...Object.values(mm.marcas), ...osc.marcas].filter(Boolean);
  const hits = ray.intersectObjects(root.children, true).filter((h) => !marcas.some((m) => m.getObjectById(h.object.id)));
  const hit = hits[0];
  if (!hit) return null;
  const p = root.worldToLocal(hit.point.clone());
  const ref = (() => { for (let o = hit.object; o; o = o.parent) if (o.userData && o.userData.ref) return o.userData.ref; return null; })();
  // Fora de uma peça, só os pads da face em que se carregou: um pad do outro lado da placa não se vê.
  const face = p.y > -T / 2 ? "topo" : "baixo";
  const lista = ref && porPeca ? mm.pads.filter((q) => q.ref === ref) : mm.pads.filter((q) => q[face]);
  let melhor = null, dmin = Infinity;
  for (const q of lista) {
    const d = Math.hypot(q.x - p.x, q.y - p.z) - q.r;
    if (d < dmin) { dmin = d; melhor = q; }
  }
  return { pad: melhor && (ref || dmin < 1.5) ? melhor : null, ref };
}

function mmMostrarPonta(qual) {
  const el = $("mm-" + qual), v = mm[qual];
  el.querySelector("b").textContent = v ? `${v.ref}.${v.n}` : (qual === "preta" ? "GND" : "—");
  el.querySelector("span").textContent = v ? (v.netSim || v.net || "").replace(/^\//, "") : "";
  $("mm-vermelha").classList.toggle("alvo", mm.alvo === "vermelha");
  $("mm-preta").classList.toggle("alvo", mm.alvo === "preta");
}

function mmModo(m) {
  mm.modo = m;
  document.querySelectorAll("#mm-modos button").forEach((b) => b.classList.toggle("sel", b.dataset.m === m));
  $("mm-modo").textContent = MM_MODOS[m];
  $("mm-preta").style.display = m === "a" ? "none" : "";
  $("mm-vermelha").style.display = m === "a" ? "none" : "";
  $("mm-nota").className = "nota";
  mm.notaMedida = false;
  $("mm-nota").textContent = m === "a" ? "Carrega numa peça para medir a corrente que passa nela."
    : (m === "v" ? "Carrega num pad para pôr a ponta vermelha (⇧ + clique para a preta)." : "Com a placa sem energia, como um multímetro real.");
  mmLer();
}

async function mmLer() {
  if (!mm.aberto) return;
  const corpo = { modo: mm.modo };
  if (mm.modo === "a") { if (!mm.ref) { $("mm-valor").textContent = "—"; $("mm-onde").textContent = ""; return; } corpo.ref = mm.ref; }
  else {
    if (!mm.vermelha) { $("mm-valor").textContent = "—"; $("mm-onde").textContent = ""; return; }
    corpo.vermelha = `${mm.vermelha.ref}.${mm.vermelha.n}`;
    if (mm.preta) corpo.preta = `${mm.preta.ref}.${mm.preta.n}`;
  }
  try {
    const r = await fetch("/medir", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
    const d = await r.json();
    if (!r.ok) { $("mm-valor").textContent = "Err"; $("mm-nota").className = "nota err"; $("mm-nota").textContent = d.erro || "erro"; return; }
    $("mm-valor").textContent = d.texto;
    $("mm-visor").classList.toggle("bip", !!d.bip);
    $("mm-onde").textContent = d.modo === "a" ? d.ref : "";
    if (mm.vermelha) mm.vermelha.netSim = d.vermelha;
    if (mm.preta) mm.preta.netSim = d.preta;
    mmMostrarPonta("vermelha"); mmMostrarPonta("preta");
    // Uma medida sem nota apaga a nota ou o erro da anterior; a ajuda do modo fica.
    if (d.nota || mm.notaMedida || $("mm-nota").classList.contains("err")) { $("mm-nota").className = "nota"; $("mm-nota").textContent = d.nota || ""; }
    mm.notaMedida = !!d.nota;
  } catch (e) { /* a janela pode estar a mudar de fase */ }
}

function mmAbrir(on) {
  mm.aberto = on;
  if (on) pontasPara = "mm";
  $("multimetro").hidden = !on;
  $("mm-abrir").classList.toggle("sel", on);
  clearInterval(mm.t);
  if (on) { mm.t = setInterval(() => { if (mm.modo === "v" || mm.modo === "a") mmLer(); }, 300); mmLer(); }
  else { mmMarca("vermelha", null); mmMarca("preta", null); }
  if (on) { if (mm.vermelha) mmMarca("vermelha", mm.vermelha); if (mm.preta) mmMarca("preta", mm.preta); }
}

$("mm-abrir").addEventListener("click", () => mmAbrir(!mm.aberto));
$("mm-fechar").addEventListener("click", () => mmAbrir(false));
document.querySelectorAll("#mm-modos button").forEach((b) => b.addEventListener("click", () => mmModo(b.dataset.m)));
$("mm-vermelha").addEventListener("click", () => { pontasPara = "mm"; mm.alvo = "vermelha"; mmMostrarPonta("vermelha"); });
$("mm-preta").addEventListener("click", () => {
  pontasPara = "mm";
  if (mm.alvo === "preta" && mm.preta) { mm.preta = null; mmMarca("preta", null); mm.alvo = "vermelha"; mmLer(); } // segundo clique: volta à massa
  else mm.alvo = "preta";
  mmMostrarPonta("preta");
});
// ---------------------------------------------------------------------------
// Pontas: o multímetro e o osciloscópio escolhem a net da mesma maneira, carregando num
// pad da placa. Um clique (sem arrastar) põe a ponta; arrastar continua a rodar a placa.
// Com os dois abertos, as pontas vão para o último em que se carregou.

let pontasPara = null; // "mm" | "osc"
let pontaDown = null;
function quemPoePontas() {
  const oscQuer = osc.aberto && osc.alvo != null;
  if (oscQuer && (pontasPara === "osc" || !mm.aberto)) return "osc";
  return mm.aberto ? "mm" : null;
}
renderer.domElement.addEventListener("pointerdown", (ev) => { pontaDown = quemPoePontas() && ev.button === 0 ? [ev.clientX, ev.clientY] : null; });
renderer.domElement.addEventListener("pointerup", (ev) => {
  const quem = quemPoePontas();
  if (!quem || !pontaDown || ev.button !== 0) return;
  const [x0, y0] = pontaDown;
  pontaDown = null;
  if (Math.hypot(ev.clientX - x0, ev.clientY - y0) > 4) return;
  if (quem === "osc") { const got = padMaisPerto(ev, true); if (got && got.pad) oscPorPonta(osc.alvo, got.pad); return; }
  const got = padMaisPerto(ev, mm.modo !== "a");
  if (!got) return;
  if (mm.modo === "a") {
    if (!got.ref) return;
    mm.ref = got.ref;
  } else {
    if (!got.pad) return;
    const qual = ev.shiftKey ? "preta" : mm.alvo;
    mm[qual] = { ...got.pad };
    mmMarca(qual, got.pad);
    mmMostrarPonta(qual);
    if (qual === "preta") { mm.alvo = "vermelha"; mmMostrarPonta("vermelha"); }
  }
  mmLer();
});


// ---------------------------------------------------------------------------
// Câmara térmica: cor de cada peça pela temperatura (POST /termica)

const ter = { aberto: false, t: null, pecas: {} };
const TER_CORES = [[0, 0, 16], [59, 15, 112], [140, 41, 129], [222, 73, 104], [254, 159, 109], [252, 253, 191]]; // "inferno"

function terCor(k) {
  k = Math.max(0, Math.min(1, k)) * (TER_CORES.length - 1);
  const i = Math.min(Math.floor(k), TER_CORES.length - 2), f = k - i, a = TER_CORES[i], b = TER_CORES[i + 1];
  return new THREE.Color((a[0] + (b[0] - a[0]) * f) / 255, (a[1] + (b[1] - a[1]) * f) / 255, (a[2] + (b[2] - a[2]) * f) / 255);
}

const terMats = new Map(); // ref (ou "" para a placa) -> material da cor da temperatura
function terMat(ref) {
  let m = terMats.get(ref);
  if (!m) { m = new THREE.MeshLambertMaterial({ color: 0x000010, emissive: 0x000000 }); terMats.set(ref, m); }
  return m;
}

// Pinta tudo (placa e peças) com a cor da temperatura; guarda o material original.
// A placa leva o mapa da grelha térmica (textura nas faces); o cobre e os pads, sem peça,
// escondem-se para o mapa se ver. Chamado a cada leitura: os modelos 3D que chegam depois
// também ficam pintados.
function terPintar() {
  markers.traverse((o) => (o.userData.terIgnorar = true));
  for (const b of hlBoxes.values()) b.userData.terIgnorar = true;
  terLuzes(false);
  root.traverse((o) => {
    if (!o.isMesh || o.userData.terIgnorar) return;
    if (o.material && o.material.isSpriteMaterial) return;
    if (!o.userData.terOrig) o.userData.terOrig = o.material;
    if (o.userData.placa) { o.material = ter.mapaMat ? [ter.mapaMat, terMat("")] : terMat(""); return; }
    if (!o.userData.ref && ter.mapaMat) {
      if (o.userData.terVis === undefined) o.userData.terVis = o.visible;
      o.visible = false;
      return;
    }
    o.material = terMat(o.userData.ref || "");
  });
}

// A luz dos LEDs acesos mudava as cores do mapa: apaga-se enquanto a câmara está aberta.
function terLuzes(on) {
  for (const e of byRef.values()) {
    if (e.light) e.light.visible = on;
    if (e.halo) e.halo.visible = on;
  }
}

function terRepor() {
  terLuzes(true);
  root.traverse((o) => {
    if (o.isMesh && o.userData.terOrig) { o.material = o.userData.terOrig; delete o.userData.terOrig; }
    if (o.isMesh && o.userData.terVis !== undefined) { o.visible = o.userData.terVis; delete o.userData.terVis; }
  });
}

// Mapa da grelha (°C por célula, null fora da placa) numa textura: 1 píxel por célula,
// filtrada; as células de fora tomam a média das vizinhas para a borda não escurecer.
function terMapa(m, lo, hi) {
  const { nx, ny } = m;
  let t = m.t.map((l) => l.slice());
  for (let passo = 0; passo < 3; passo++) {
    const n = t.map((l) => l.slice());
    for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
      if (t[j][i] != null) continue;
      let s = 0, c = 0;
      for (const [a, b] of [[0, 1], [0, -1], [1, 0], [-1, 0]]) {
        const v = (t[j + a] || [])[i + b];
        if (v != null) { s += v; c++; }
      }
      if (c) n[j][i] = s / c;
    }
    t = n;
  }
  let cv = ter.canvas;
  if (!cv || cv.width !== nx || cv.height !== ny) {
    cv = ter.canvas = document.createElement("canvas");
    cv.width = nx; cv.height = ny;
    if (ter.tex) ter.tex.dispose();
    ter.tex = new THREE.CanvasTexture(cv);
    ter.tex.flipY = false; // linha 0 do canvas = y mínimo da placa (v = y do KiCad)
    ter.tex.wrapS = ter.tex.wrapT = THREE.ClampToEdgeWrapping;
    ter.tex.magFilter = ter.tex.minFilter = THREE.LinearFilter;
    ter.tex.generateMipmaps = false;
    ter.tex.colorSpace = THREE.SRGBColorSpace;
    ter.mapaMat = new THREE.MeshBasicMaterial({ map: ter.tex });
  }
  const g = cv.getContext("2d"), img = g.createImageData(nx, ny);
  for (let j = 0; j < ny; j++) for (let i = 0; i < nx; i++) {
    const v = t[j][i] ?? lo, c = terCor(0.04 + 0.96 * (v - lo) / (hi - lo)), k = 4 * (j * nx + i);
    img.data[k] = c.r * 255; img.data[k + 1] = c.g * 255; img.data[k + 2] = c.b * 255; img.data[k + 3] = 255;
  }
  g.putImageData(img, 0, 0);
  // uv das faces = (x, y) em mm; a textura cobre [x0, x0 + nx·h] × [y0, y0 + ny·h].
  ter.tex.repeat.set(1 / (nx * m.h), 1 / (ny * m.h));
  ter.tex.offset.set(-m.x0 / (nx * m.h), -m.y0 / (ny * m.h));
  ter.tex.needsUpdate = true;
}

async function terLer() {
  if (!ter.aberto) return;
  try {
    const amb = parseFloat($("ter-amb").value);
    const r = await fetch("/termica", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ambiente_c: isNaN(amb) ? null : amb, mapa: true }) });
    if (!r.ok) return;
    const d = await r.json();
    const lo = d.ambiente_c, hi = Math.max(d.max_c ?? lo, d.mapa ? d.mapa.max_c : lo, lo + 10);
    const fmt = (x) => x.toFixed(1).replace(".", ",") + " °C";
    $("ter-min").textContent = fmt(lo);
    $("ter-max").textContent = fmt(hi);
    const pintar = (m, c) => { m.color.copy(c).multiplyScalar(0.55); m.emissive.copy(c).multiplyScalar(0.6); };
    pintar(terMat(""), terCor(0.04));
    if (d.mapa) terMapa(d.mapa, lo, hi);
    ter.pecas = d.pecas;
    for (const [ref] of byRef) {
      const p = d.pecas[ref];
      if (p && p.t_c == null && p.p_w > 0.001) { pintar(terMat(ref), new THREE.Color(0x9a9a9a)); continue; } // aquece, mas não se sabe quanto
      const t = p && p.t_c != null ? p.t_c : lo;
      pintar(terMat(ref), terCor(0.08 + 0.92 * (t - lo) / (hi - lo)));
    }
    terPintar();
    const top = Object.entries(d.pecas).filter(([, p]) => p.t_c != null).sort((a, b) => b[1].t_c - a[1].t_c).slice(0, 6);
    $("ter-lista").innerHTML = top.map(([ref, p]) =>
      `<li class="${p.estado}">${ref} ${fmt(p.t_c)} · ${(p.p_w * 1000).toFixed(0)} mW</li>`).join("");
    const sem = Object.entries(d.pecas).filter(([, p]) => p.t_c == null && p.p_w > 0.001).sort((a, b) => b[1].p_w - a[1].p_w);
    $("ter-sem").textContent = sem.length ? `A cinzento, sem ficha térmica: ${sem.slice(0, 5).map(([ref, p]) => `${ref} ${(p.p_w * 1000).toFixed(0)} mW`).join(", ")}${sem.length > 5 ? "…" : ""}` : "";
  } catch (e) { /* a janela pode estar a mudar de fase */ }
}

function terAbrir(on) {
  ter.aberto = on;
  $("termica").hidden = !on;
  $("ter-abrir").classList.toggle("sel", on);
  clearInterval(ter.t);
  if (on) { ter.t = setInterval(terLer, 500); terLer(); }
  else terRepor();
}
$("ter-abrir").addEventListener("click", () => terAbrir(!ter.aberto));
$("ter-amb").addEventListener("change", terLer);


// ---------------------------------------------------------------------------
// Osciloscópio (POST /osciloscopio): 4 canais lógicos (GPIO, UART) ou analógicos (V:<net>,
// co-simulação com o ngspice), base de tempo, trigger, cursores

const OSC_CORES = ["#f5d90a", "#22d3ee", "#e879f9", "#60a5fa"];
const OSC_BASES = [1e-6, 2e-6, 5e-6, 1e-5, 2e-5, 5e-5, 1e-4, 2e-4, 5e-4, 1e-3, 2e-3, 5e-3, 1e-2, 2e-2, 5e-2, 0.1, 0.2, 0.5, 1, 2, 5];
// pontas[i]: { pad, ponta: "REF.pino", net, canais: {logico, uart, analogico}, modo } (POST /osciloscopio/ponta)
const osc = { aberto: false, run: true, single: false, t: null, dados: null, cursores: false, x1: 0.3, x2: 0.7, arrastar: null,
  pontas: [null, null, null, null], marcas: [null, null, null, null], alvo: 0, erro: "" };
const OSC_MODOS = { logico: "L", analogico: "A", uart: "U", can: "C", relogio: "R" };

function oscTempo(s) {
  const a = Math.abs(s);
  const f = (x, u) => `${(+x.toPrecision(4)).toString().replace(".", ",")} ${u}`;
  if (a === 0) return "0 s";
  if (a < 1e-6) return f(s * 1e9, "ns");
  if (a < 1e-3) return f(s * 1e6, "µs");
  if (a < 1) return f(s * 1e3, "ms");
  return f(s, "s");
}
function oscFreq(hz) {
  if (hz == null) return "—";
  if (hz >= 1e6) return `${(hz / 1e6).toFixed(3).replace(".", ",")} MHz`;
  if (hz >= 1e3) return `${(hz / 1e3).toFixed(3).replace(".", ",")} kHz`;
  return `${hz.toFixed(hz < 10 ? 3 : 1).replace(".", ",")} Hz`;
}

function oscVolt(v) {
  if (v == null) return "—";
  if (Math.abs(v) < 5e-6) return "0 V";
  const a = Math.abs(v);
  if (a < 1 && a > 0) return `${(v * 1000).toFixed(a < 0.01 ? 2 : 1).replace(".", ",")} mV`;
  return `${v.toFixed(3).replace(".", ",")} V`;
}
function oscNome(id) {
  if (id === "can") return "CAN";
  if (id === "can_tx") return "CAN TX";
  if (id.startsWith("clk:")) return "relógio " + id.slice(4);
  return id === "uart" ? "UART" : id.startsWith("V:") ? "V " + id.slice(2).replace("@", " · ") : /^GPIO\d+$/.test(id) ? nomeGpio(+id.slice(4)) : id; }

function oscCanal(i) { const p = osc.pontas[i]; return p ? p.canais[p.modo] || "" : ""; }
function oscCanalTrigger() { const v = $("osc-trig").value; return v === "" ? "" : oscCanal(+v); }

function oscMostrarPontas() {
  for (let i = 0; i < 4; i++) {
    const el = $("osc-c" + i), p = osc.pontas[i];
    el.classList.toggle("alvo", osc.alvo === i);
    el.querySelector("b").textContent = p ? p.ponta : "—";
    el.querySelector("span").textContent = p ? p.net : "";
    const modos = p ? Object.keys(OSC_MODOS).filter((m) => p.canais[m]) : [];
    const bm = el.querySelector("button.modo");
    bm.hidden = modos.length < 2;
    bm.textContent = p ? OSC_MODOS[p.modo] : "";
    el.querySelector("button.tirar").hidden = !p;
  }
  const tr = $("osc-trig").value;
  $("osc-trig").innerHTML = '<option value="">Auto (sem trigger)</option>' +
    [0, 1, 2, 3].filter((i) => oscCanal(i)).map((i) => `<option value="${i}">${i + 1} · ${oscNome(oscCanal(i))}</option>`).join("");
  $("osc-trig").value = oscCanal(+tr) ? tr : "";
  $("osc-nivel-l").hidden = !oscCanalTrigger().startsWith("V:");
  $("osc-dica").className = "nota-osc" + (osc.erro ? " err" : "");
  $("osc-dica").textContent = osc.erro || (osc.alvo != null ? `Carrega num pad da placa para pôr a ponta ${osc.alvo + 1}.` : "");
}

async function oscPorPonta(i, pad) {
  const alvo = `${pad.ref}.${pad.n}`;
  try {
    const r = await fetch("/osciloscopio/ponta", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ponta: alvo }) });
    const d = await r.json();
    if (!r.ok) { osc.erro = d.erro || "erro"; oscMostrarPontas(); return; }
    osc.erro = "";
    const antes = osc.pontas[i], primeira = !osc.pontas.some(Boolean);
    // Mantém o modo que se escolheu (lógico/analógico) se a nova net também o tiver.
    const modo = antes && d.canais[antes.modo] ? antes.modo : Object.keys(OSC_MODOS).find((m) => d.canais[m] === d.padrao);
    osc.pontas[i] = { pad: { ...pad }, ponta: alvo, net: d.net, canais: d.canais, modo };
    oscMarca(i);
    osc.alvo = null; // até se carregar noutra ponta, os cliques voltam aos botões da placa
    if (primeira) { oscMostrarPontas(); $("osc-trig").value = String(i); } // a primeira ponta faz de trigger
    oscMostrarPontas();
    oscMudou();
  } catch (e) { /* a janela pode estar a mudar de fase */ }
}

function oscMarca(i) {
  if (osc.marcas[i]) { root.remove(osc.marcas[i]); osc.marcas[i] = null; }
  const p = osc.pontas[i];
  if (p && osc.aberto) osc.marcas[i] = marcaPonta(new THREE.Color(OSC_CORES[i]).getHex(), p.pad);
}

function oscMudou() { osc.dados = osc.run ? osc.dados : null; oscLer(); oscDesenhar(); }

async function oscLer() {
  if (!osc.aberto || (!osc.run && osc.dados)) return;
  const canais = [...new Set([0, 1, 2, 3].map(oscCanal).filter(Boolean))];
  const base = parseFloat($("osc-base").value);
  const corpo = { canais, janela_s: base * 10 };
  if (oscCanalTrigger()) {
    corpo.trigger = { canal: oscCanalTrigger(), flanco: $("osc-flanco").value, posicao: 0.5 };
    const nv = parseFloat(($("osc-nivel").value || "").replace(",", "."));
    if (!isNaN(nv)) corpo.trigger.nivel = nv;
  }
  try {
    const r = await fetch("/osciloscopio", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo) });
    if (!r.ok) return;
    const d = await r.json();
    if (osc.single && corpo.trigger && d.disparo == null) return; // à espera do trigger
    osc.dados = d;
    if (osc.single) { osc.run = false; osc.single = false; oscEstado(); }
    const notas = [d.passo_s ? `Lógicos: resolução do passo do relógio (${oscTempo(d.passo_s)}).` : "Tempo real (sem relógio por passos)."];
    const an = d.analogico;
    for (const [net, porque] of Object.entries((an && an.fora) || {})) notas.push(`Sem sinal em ${net}: ${porque}.`);
    if (an && an.erro) notas.push(`Analógicos: ${an.erro}`);
    else if (an && an.motivo) notas.push(`Analógicos: ${an.motivo}.`);
    else if (an && an.ativo) {
      notas.push(`Analógicos: ngspice com passo de ${oscTempo(an.passo_max_s)} logo depois de cada mudança e maior com a placa parada; os GPIO mudam no fim de cada passo do relógio.`);
      const om = Object.keys(an.omitidos || {});
      if (om.length) notas.push(`Sem modelo SPICE (fora do circuito): ${om.slice(0, 8).join(", ")}${om.length > 8 ? "…" : ""}.`);
    } else if (an) notas.push("Analógicos: a arrancar o ngspice…");
    $("osc-nota").textContent = notas.join(" ");
    oscDesenhar();
  } catch (e) { /* a janela pode estar a mudar de fase */ }
}

function oscEstado() {
  const e = $("osc-estado");
  e.textContent = osc.single ? "WAIT" : osc.run ? "RUN" : "STOP";
  e.className = "estado-osc " + (osc.run || osc.single ? "run" : "stop");
  $("osc-run").classList.toggle("sel", osc.run);
}

function oscDesenhar() {
  const cv = $("osc-ecra"), d = osc.dados;
  const dpr = window.devicePixelRatio || 1;
  const W = cv.clientWidth, H = cv.clientHeight;
  if (cv.width !== W * dpr || cv.height !== H * dpr) { cv.width = W * dpr; cv.height = H * dpr; }
  const g = cv.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);
  // grelha 10 × 8
  g.strokeStyle = "rgba(255,255,255,.09)"; g.lineWidth = 1;
  for (let i = 0; i <= 10; i++) { const x = Math.round((i * W) / 10) + 0.5; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }
  for (let j = 0; j <= 8; j++) { const y = Math.round((j * H) / 8) + 0.5; g.beginPath(); g.moveTo(0, y); g.lineTo(W, y); g.stroke(); }
  g.strokeStyle = "rgba(255,255,255,.22)";
  g.beginPath(); g.moveTo(W / 2 + 0.5, 0); g.lineTo(W / 2 + 0.5, H); g.stroke();
  if (!d) return;
  const t0 = d.t0, t1 = d.t1, X = (t) => ((t - t0) / (t1 - t0)) * W;
  const sel = [0, 1, 2, 3].map(oscCanal);
  const faixa = H / 4;
  sel.forEach((nome, i) => {
    if (!nome || !d.canais[nome]) return;
    const c = d.canais[nome], cor = OSC_CORES[i];
    const yA = faixa * i + faixa * 0.22, yB = faixa * i + faixa * 0.78, yZ = (yA + yB) / 2;
    if (c.analogico) { // escala automática na faixa do canal (de 0 V ou do mínimo até ao máximo)
      const m = c.medidas || {};
      let lo = Math.min(0, m.v_min ?? 0), hi = Math.max(m.v_max ?? 1, lo + 0.1);
      const Yv = (v) => yB - ((v - lo) / (hi - lo)) * (yB - yA);
      g.strokeStyle = "rgba(255,255,255,.15)"; g.setLineDash([2, 3]);
      g.beginPath(); g.moveTo(0, Yv(0)); g.lineTo(W, Yv(0)); g.stroke(); g.setLineDash([]);
      g.strokeStyle = cor; g.lineWidth = 1.4;
      g.beginPath();
      c.pontos.forEach(([t, v], k) => { const x = X(t), y = Yv(v); if (k) g.lineTo(x, y); else g.moveTo(x, y); });
      g.stroke();
      g.fillStyle = cor; g.font = "11px ui-monospace, Menlo, monospace";
      g.fillText(`${i + 1} ${osc.pontas[i].ponta} · ${oscNome(nome)}  ${oscVolt(lo)} … ${oscVolt(hi)}`, 4, faixa * i + 12);
      // A net não existe para o ngspice (só liga a peças sem modelo): dizê-lo em vez de um canal vazio.
      if (c.fora && !c.pontos.length) g.fillText(`sem sinal: ${c.fora}`, 4, yZ + 4);
      return;
    }
    const Y = (v) => (v === 1 ? yA : v === 0 ? yB : yZ);
    if (c.denso) { // relógio rápido demais para esta base de tempo: uma faixa, como num osciloscópio real
      g.fillStyle = cor; g.globalAlpha = 0.35; g.fillRect(0, yA, W, yB - yA); g.globalAlpha = 1;
      g.fillText(`${i + 1} ${osc.pontas[i].ponta} · ${oscNome(nome)}  ${oscFreq(c.frequencia_hz)} (base de tempo larga: aproxima para ver os flancos)`, 4, faixa * i + 12);
      return;
    }
    g.strokeStyle = cor; g.lineWidth = 1.6; g.setLineDash([]);
    g.beginPath();
    let v = c.inicial, x = 0;
    g.moveTo(0, Y(v));
    for (const [t, nv] of c.flancos) {
      const xn = Math.max(0, Math.min(W, X(t)));
      g.lineTo(xn, Y(v));
      g.lineTo(xn, Y(nv));
      v = nv; x = xn;
    }
    g.lineTo(W, Y(v));
    g.stroke();
    g.fillStyle = cor; g.font = "11px ui-monospace, Menlo, monospace";
    const extra = c.relogio ? `  ${oscFreq(c.frequencia_hz)}${c.parado ? " · parado (sem VDD ou EN em baixo)" : ""}`
      : c.bitrate ? `  ${(+(c.bitrate / 1000).toFixed(1)).toString().replace(".", ",")} kbit/s` : "";
    g.fillText(`${i + 1} ${osc.pontas[i].ponta} · ${oscNome(nome)}${extra}`, 4, faixa * i + 12);
    // tramas CAN por cima do traço
    for (const [a, b, txt] of c.tramas || []) {
      const xa = X(a), xb = X(b);
      if (xb - xa < 3) continue;
      g.fillStyle = "rgba(255,255,255,.08)"; g.fillRect(xa, yA - 2, xb - xa, yB - yA + 4);
      if (xb - xa > 30) { g.fillStyle = cor; g.fillText(xb - xa > 7 * txt.length ? txt : txt.split("#")[0], xa + 2, yZ + 4); }
    }
    // bytes da UART por cima do traço
    for (const [a, b, byte] of c.bytes || []) {
      const xa = X(a), xb = X(b);
      if (xb - xa < 14) continue;
      g.fillStyle = "rgba(255,255,255,.08)"; g.fillRect(xa, yA - 2, xb - xa, yB - yA + 4);
      const ch = byte >= 32 && byte < 127 ? String.fromCharCode(byte) : byte === 10 ? "\\n" : "";
      g.fillStyle = cor;
      g.fillText(xb - xa > 46 ? `${byte.toString(16).toUpperCase().padStart(2, "0")} ${ch}` : (ch || byte.toString(16)), xa + 2, yZ + 4);
    }
  });
  // trigger
  if (d.disparo != null) {
    g.fillStyle = "#f97316";
    const xt = X(d.disparo);
    g.beginPath(); g.moveTo(xt - 5, 0); g.lineTo(xt + 5, 0); g.lineTo(xt, 7); g.fill();
  }
  // cursores
  if (osc.cursores) {
    g.setLineDash([4, 3]); g.strokeStyle = "#fb923c"; g.lineWidth = 1;
    for (const k of [osc.x1, osc.x2]) { const x = k * W + 0.5; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, H); g.stroke(); }
    g.setLineDash([]);
  }
  // escala e medições
  g.fillStyle = "#aaa";
  g.fillText(`${oscTempo((t1 - t0) / 10)}/div · t = ${oscTempo(d.agora)}`, W - 210, H - 6);
  const med = [];
  sel.forEach((nome, i) => {
    if (!nome || !d.canais[nome]) return;
    const m = d.canais[nome].medidas;
    if (d.canais[nome].analogico) {
      const c = OSC_CORES[i];
      med.push(`<div style="color:${c}">${i + 1}: Vpp ${oscVolt(m.v_pp)}</div>`, `<div style="color:${c}">Vmáx ${oscVolt(m.v_max)} · Vmín ${oscVolt(m.v_min)}</div>`,
        `<div style="color:${c}">Vrms ${oscVolt(m.v_rms)} · f ${oscFreq(m.frequencia_hz)}</div>`,
        `<div style="color:${c}">subida ${m.subida_s != null ? oscTempo(m.subida_s) : "—"} · descida ${m.descida_s != null ? oscTempo(m.descida_s) : "—"}</div>`);
      return;
    }
    med.push(`<div style="color:${OSC_CORES[i]}">${i + 1}: f ${oscFreq(m.frequencia_hz)}</div>`,
      `<div style="color:${OSC_CORES[i]}">T ${m.periodo_s != null ? oscTempo(m.periodo_s) : "—"}</div>`,
      `<div style="color:${OSC_CORES[i]}">duty ${m.duty != null ? (m.duty * 100).toFixed(1).replace(".", ",") + " %" : "—"}</div>`,
      `<div style="color:${OSC_CORES[i]}">+L ${m.largura_alto_s != null ? oscTempo(m.largura_alto_s) : "—"} · ${m.flancos} fl.</div>`);
  });
  if (osc.cursores) {
    const dt = (osc.x2 - osc.x1) * (t1 - t0);
    med.push(`<div style="color:#fb923c">X1 ${oscTempo(t0 + osc.x1 * (t1 - t0))}</div>`, `<div style="color:#fb923c">X2 ${oscTempo(t0 + osc.x2 * (t1 - t0))}</div>`,
      `<div style="color:#fb923c">ΔX ${oscTempo(dt)}</div>`, `<div style="color:#fb923c">1/ΔX ${dt ? oscFreq(1 / Math.abs(dt)) : "—"}</div>`);
  }
  $("osc-medidas").innerHTML = med.join("");
}

function oscAbrir(on) {
  osc.aberto = on;
  $("osc").hidden = !on;
  $("osc-abrir").classList.toggle("sel", on);
  clearInterval(osc.t);
  if (on) {
    pontasPara = "osc";
    if (!osc.pontas.some(Boolean)) osc.alvo = 0; // sem pontas: o primeiro clique num pad põe a ponta 1
    osc.t = setInterval(oscLer, 200); osc.dados = null; oscLer();
  }
  for (let i = 0; i < 4; i++) oscMarca(i);
  oscMostrarPontas();
}
$("osc-base").innerHTML = OSC_BASES.map((b) => `<option value="${b}">${oscTempo(b)}/div</option>`).join("");
$("osc-base").value = "0.1";
$("osc-abrir").addEventListener("click", () => oscAbrir(!osc.aberto));
$("osc-fechar").addEventListener("click", () => oscAbrir(false));
$("osc-run").addEventListener("click", () => { osc.run = !osc.run; osc.single = false; oscEstado(); oscLer(); });
$("osc-single").addEventListener("click", () => { osc.single = true; osc.run = true; oscEstado(); });
$("osc-cursores").addEventListener("click", () => { osc.cursores = !osc.cursores; $("osc-cursores").classList.toggle("sel", osc.cursores); oscDesenhar(); });
$("osc-trig").addEventListener("change", () => ($("osc-nivel-l").hidden = !oscCanalTrigger().startsWith("V:")));
for (const id of ["osc-base", "osc-trig", "osc-flanco", "osc-nivel"]) $(id).addEventListener("change", oscMudou);
for (let i = 0; i < 4; i++) {
  const el = $("osc-c" + i);
  el.addEventListener("click", (ev) => {
    if (ev.target.closest("button")) return;
    osc.alvo = osc.alvo === i && quemPoePontas() === "osc" ? null : i; // segundo clique: deixa de pôr pontas
    pontasPara = "osc";
    osc.erro = "";
    oscMostrarPontas();
  });
  el.querySelector("button.modo").addEventListener("click", () => {
    const p = osc.pontas[i], modos = Object.keys(OSC_MODOS).filter((m) => p.canais[m]);
    p.modo = modos[(modos.indexOf(p.modo) + 1) % modos.length];
    oscMostrarPontas(); oscMudou();
  });
  el.querySelector("button.tirar").addEventListener("click", () => {
    osc.pontas[i] = null; oscMarca(i); osc.alvo = i; pontasPara = "osc";
    oscMostrarPontas(); oscMudou();
  });
}
$("osc-ecra").addEventListener("pointerdown", (ev) => {
  if (!osc.cursores) return;
  const r = ev.target.getBoundingClientRect(), k = (ev.clientX - r.left) / r.width;
  osc.arrastar = Math.abs(k - osc.x1) < Math.abs(k - osc.x2) ? "x1" : "x2";
  osc[osc.arrastar] = k; oscDesenhar();
});
window.addEventListener("pointermove", (ev) => {
  if (!osc.arrastar) return;
  const r = $("osc-ecra").getBoundingClientRect();
  osc[osc.arrastar] = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)); oscDesenhar();
});
window.addEventListener("pointerup", () => (osc.arrastar = null));
window.addEventListener("resize", () => osc.aberto && oscDesenhar());

// ---------------------------------------------------------------------------
// Arranque

function addSerial(line) {
  const pre = $("serie");
  const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 4;
  pre.textContent += line + "\n";
  if (pre.textContent.length > 60000) pre.textContent = pre.textContent.slice(-40000);
  if (atBottom) pre.scrollTop = pre.scrollHeight;
}

function setRunning(on, texto) {
  const e = $("estado");
  e.textContent = texto || (on ? "a correr" : "parado");
  e.className = "pill " + (on ? "on" : "off");
}

function setUnpowered(motivo) {
  if (fase === "simular") setRunning(false, "sem alimentação");
  faixa("energia", "A placa não arranca: " + motivo);
}

let emBrownout = false; // o MCU parado, sem tensão ou com o EN à massa
function mostrarEstado(s) {
  if (s.alimentacao) { setUnpowered(s.alimentacao); return; }
  faixa("energia", "");
  if (fase !== "simular") return;
  emBrownout = !!s.brownout;
  setRunning(s.a_correr && !s.brownout, s.brownout ? (s.em_reset ? "em reset" : "brownout") : "");
}

// ---------------------------------------------------------------------------
// Erros do cobre na vista 3D

const SEV = { erro: 0xf07a6e, aviso: 0xe6b04a, info: 0x7fb2ff };
const markers = new THREE.Group();
const markerList = []; // { aviso, objs: [], center: Vector3 }
function ringMesh(color, r) {
  const m = new THREE.Mesh(
    new THREE.RingGeometry(r * 0.72, r, 40),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity: 0.95, depthTest: false, side: THREE.DoubleSide })
  );
  m.rotation.x = -Math.PI / 2;
  m.renderOrder = 10;
  return m;
}

function buildMarkers(avisos) {
  for (const o of markers.children) { o.geometry.dispose(); o.material.dispose(); }
  markers.clear();
  markerList.length = 0;
  root.add(markers);
  avisos.forEach((a, i) => {
    const pts = a.pontos || [], lines = a.linhas || [];
    if (!pts.length && !lines.length) return;
    const color = SEV[a.gravidade] ?? SEV.aviso;
    const objs = [];
    const y = 0.35;
    for (const [x1, y1, x2, y2] of lines) {
      const g = new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(x1, y, y1), new THREE.Vector3(x2, y, y2)]);
      const l = new THREE.Line(g, new THREE.LineDashedMaterial({ color, dashSize: 0.8, gapSize: 0.5, depthTest: false, transparent: true }));
      l.computeLineDistances();
      l.renderOrder = 10;
      objs.push(l);
    }
    const seen = new Set();
    const all = [...pts, ...lines.flatMap(([x1, y1, x2, y2]) => [[x1, y1], [x2, y2]])];
    for (const [x, z] of all) {
      const k = `${x.toFixed(2)},${z.toFixed(2)}`;
      if (seen.has(k)) continue;
      seen.add(k);
      const r = ringMesh(color, 1.1);
      r.position.set(x, y, z);
      r.userData.pulse = true;
      objs.push(r);
    }
    objs.forEach((o) => { o.userData.aviso = i; markers.add(o); });
    const cx = all.reduce((s, p) => s + p[0], 0) / all.length, cz = all.reduce((s, p) => s + p[1], 0) / all.length;
    markerList[i] = { aviso: a, objs, center: new THREE.Vector3(cx, 0, cz), span: Math.max(...all.map((p) => Math.hypot(p[0] - cx, p[1] - cz)), 4) };
  });
}

const brokenMat = new THREE.MeshBasicMaterial({ color: 0xf07a6e, wireframe: true, transparent: true, opacity: 0.8 });
const broken = new Map(); // componente -> caixa vermelha
function limparAvarias() {
  for (const b of broken.values()) { b.removeFromParent(); b.geometry.dispose(); }
  broken.clear();
}
function markBroken(ref) {
  const conn = ref.split(".")[0];
  const e = byRef.get(conn);
  if (!e || broken.has(conn)) return;
  const [x1, y1, x2, y2] = e.fp.caixa;
  const b = new THREE.Mesh(new THREE.BoxGeometry(x2 - x1 + 0.8, e.fp.altura + 0.8, y2 - y1 + 0.8), brokenMat);
  b.position.set((x1 + x2) / 2, e.fp.altura / 2, (y1 + y2) / 2);
  e.group.add(b);
  broken.set(conn, b);
}

let focusAnim = null;
function focusOn(i) {
  const m = markerList[i];
  document.querySelectorAll("#avisos li").forEach((li) => li.classList.toggle("sel", Number(li.dataset.i) === i));
  if (!m) return;
  const target = m.center.clone().add(root.position);
  const dist = Math.max(m.span * 3.2, 45);
  const from = { t: controls.target.clone(), p: camera.position.clone() };
  const to = { t: target, p: target.clone().add(new THREE.Vector3(dist * 0.25, dist, dist * 0.55)) };
  camera.up.set(0, 1, 0);
  focusAnim = { from, to, t0: performance.now(), ms: 450, sel: i };
}

function renderAvisos(s) {
  const av = $("avisos");
  av.innerHTML = "";
  const erros = s.avisos.filter((a) => a.gravidade === "erro").length, noCobre = s.avisos_cobre || 0;
  const cobre = s.origem === "cobre da PCB";
  $("navisos").textContent = s.avisos.length || "";
  $("resumo").innerHTML = (erros ? `<b class="mau">${erros} erro${erros > 1 ? "s" : ""}</b> · `
      : cobre && noCobre ? `<b class="medio">Cobre com ${noCobre} aviso${noCobre > 1 ? "s" : ""}</b> · `
      : cobre ? '<b class="bom">Cobre igual ao esquemático</b> · ' : "")
    + (cobre ? "a simulação usa as ligações reais do cobre" : "sem .kicad_pcb: ligações só do esquemático");
  if (!s.avisos.length) av.innerHTML = "<li>Sem avisos.</li>";
  s.avisos.forEach((a, i) => {
    const li = document.createElement("li");
    li.className = a.gravidade;
    li.dataset.i = i;
    li.textContent = a.mensagem;
    if ((a.pontos || []).length || (a.linhas || []).length) {
      li.classList.add("loc");
      const o = document.createElement("span");
      o.className = "onde";
      o.textContent = "mostrar na placa";
      li.appendChild(o);
      li.addEventListener("click", () => focusOn(i));
    }
    av.appendChild(li);
  });
}

async function init() {
  const pedido = new URLSearchParams(location.search).get("fase"); // vindo do Início: ?fase=simular
  if (pedido) history.replaceState(null, "", location.pathname);
  // Primeiro a ligação dos eventos: o que mudar enquanto se lê o estado e a placa fica na fila.
  const es = new EventSource("/eventos"), fila = [];
  es.onmessage = (m) => fila.push(JSON.parse(m.data));
  await new Promise((ok) => { es.onopen = ok; setTimeout(ok, 2000); });
  const [pcb, s] = await Promise.all([fetch("/placa").then((r) => r.json()), fetch("/estado").then((r) => r.json()), carregarIcones()]);
  comFases = !!s.fase;
  urlInicio = s.inicio || "";
  if (s.fase === "inicio" && urlInicio) { location.href = urlInicio; return; } // nenhum projeto aberto
  cabecalho(s);
  $("sep-preparar").hidden = !comFases;
  $("inicio").hidden = !urlInicio;
  if (comFases) mostrarFase(s.fase, s.erro);
  mostrarEstado(s);
  mostrarAcoes();

  if (pcb && pcb.contorno) {
    buildBoard(pcb);
    mmPads(pcb);
    const [x1, y1, x2, y2] = pcb.limites;
    root.position.set(-(x1 + x2) / 2, 0, -(y1 + y2) / 2);
    const size = Math.max(x2 - x1, y2 - y1);
    fitInfo = { size };
    sun.position.set(size * 0.35, size * 2.2, size * 0.55);
    const sc = sun.shadow.camera;
    sc.left = sc.bottom = -size; sc.right = sc.top = size; sc.near = 1; sc.far = size * 5;
    fill.position.set(-size, size * 0.5, -size);
    controls.maxDistance = size * 6;
    controls.minDistance = 5;
    frame("iso");
    reporVista();
  }
  $("loading").remove();

  semPlaca = !(pcb && pcb.contorno);
  if (!s.perifericos.some((p) => p.local === "externo" || semPlaca)) $("externos").innerHTML = '<div class="empty">Nenhum periférico ligado aos conectores.</div>';
  s.perifericos.forEach(applyCard);
  renderAvisos(s);
  if (pcb && pcb.contorno) buildMarkers(s.avisos);
  if (pcb && pcb.componentes) loadModels(pcb);
  if (comFases && s.fase !== "simular") (s.registo || []).forEach(addSerial); // a compilação (ou a última, se falhou)
  if (s.erro) addSerial("Erro: " + s.erro);
  s.serie.forEach(addSerial);
  carregarConfig().catch(() => {});
  ligarApi();

  const tratar = (ev) => {
    if (ev.tipo === "fase") { aoMudarFase(ev.dados); return; }
    if (ev.tipo === "placa") { aoMudarPlaca(ev.dados); return; }
    if (ev.tipo === "compilacao") { addSerial(ev.dados.linha); return; }
    if (fase === "simular") $("tempo").textContent = ev.t.toFixed(1).replace(".", ",") + " s";
    if (ev.tipo === "periferico") applyCard(ev.dados);
    else if (ev.tipo === "serie") addSerial(ev.dados.linha);
    else if (ev.tipo === "config") recarregarEstado();
    else if (ev.tipo === "sistema" && fase === "simular") {
      // Um aviso (circuito no tempo, osciloscópio analógico): a simulação continua a correr.
      if (ev.dados.aviso) addSerial("— " + ev.dados.estado + ": " + (ev.dados.motivo || "") + " —");
      else if (ev.dados.estado === "sem alimentação") setUnpowered(ev.dados.motivo || "");
      else if (ev.dados.estado === "brownout" || ev.dados.estado === "em reset") { // sem tensão, ou com o EN à massa
        // O texto de cima é de antes: a partir daqui o firmware está parado.
        if (!emBrownout) addSerial("— " + ev.dados.estado + ": " + (ev.dados.motivo || "o MCU ficou sem tensão") + " O firmware parou. —");
        emBrownout = true;
        setRunning(false, ev.dados.estado);
      } else {
        if (emBrownout && ev.dados.estado === "a correr") addSerial("— tensão reposta: o MCU reinicia. —");
        emBrownout = false;
        setRunning(ev.dados.estado === "a correr");
      }
    }
  };
  es.onmessage = (m) => tratar(JSON.parse(m.data));
  fila.filter((ev) => ev.n > (s.n || 0)).forEach(tratar); // os outros já estão no estado que se leu
  es.onerror = () => { if (fase === "simular") setRunning(false, "sem ligação"); };
  es.onopen = async () => { // a ligação caiu e voltou (o Mac adormeceu): o que aconteceu entretanto não chegou
    const e = await recarregarEstado();
    if (comFases && e.fase !== fase) { mostrarFase(e.fase, e.erro); mostrarEstado(e); }
  };
  if (comFases && pedido === "simular" && s.fase === "preparar") pedirFase("simular");
  else if (comFases && pedido === "preparar" && s.fase !== "preparar") pedirFase("preparar");
  window.__pcbsimReady = true;
}

resize();
renderer.setAnimationLoop((now) => {
  if (focusAnim) {
    const k = Math.min(1, (now - focusAnim.t0) / focusAnim.ms), e = k * k * (3 - 2 * k);
    controls.target.lerpVectors(focusAnim.from.t, focusAnim.to.t, e);
    camera.position.lerpVectors(focusAnim.from.p, focusAnim.to.p, e);
    if (k >= 1) focusAnim = null;
  }
  const pulse = 1 + 0.18 * Math.sin((now || 0) / 180);
  for (const o of markers.children) if (o.userData.pulse) o.scale.setScalar(pulse);
  controls.update();
  renderer.render(scene, camera);
});
init().catch((e) => { $("loading").textContent = "Erro ao carregar a placa: " + e; console.error(e); });
