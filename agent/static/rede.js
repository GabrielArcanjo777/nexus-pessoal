/* Rede neural em 3D: a primeira camada são as anotações, o miolo é o NEXUS e a saída são as IAs.
   O desenho depende só do tempo passado para `pintar`, então a tela e o vídeo mostram a mesma coisa. */
(() => {
const TAU = Math.PI * 2, PASSO = .42; // segundos que o sinal leva de uma camada para a outra
const entre = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const suave = (v) => { const x = entre(v); return x * x * (3 - 2 * x); };
const mistura = (a, b, t) => a + (b - a) * t;
function sorteio(inicio) {
  let s = inicio >>> 0;
  return () => { s = (s + 0x6d2b79f5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const CORES = { fundo: "#12061f", meio: "#321450", fio: "150,112,232", no: "#cdb8ff", claude: "#ffb627", chatgpt: "#38e1c6",
  gemini: "#5aa9ff", deepseek: "#ff7a9c", qwen: "#b8f15a", grok: "#ffffff", openrouter: "#ff8a4c", ollama: "#f0d9a8", letra: "#fff" };

class Rede {
  /** `nos`: [{id, tipo: "nota" | "ia", nome}]. `aoClicar(no)` torna os nós clicáveis e alcançáveis pelo teclado. */
  constructor(tela, { nos, camadas = [12, 16, 12], nascer = 3.6, letras = 15, margem = {}, giro = 1, titulo = "NEXUS", aoClicar } = {}) {
    Object.assign(this, { tela, lapis: tela.getContext("2d"), camadas, nascer, letras, margem, giro, titulo, aoClicar, sinais: [], fixos: new Set(), sobre: null, mira: [0, 0], olho: [0, 0], brilhos: {} });
    this.trocar(nos);
  }

  /** Troca as anotações sem repetir a entrada. */
  trocar(nos) {
    this.notas = nos.filter((n) => n.tipo === "nota").map((n) => ({ ...n }));
    this.ias = nos.filter((n) => n.tipo === "ia").map((n) => ({ ...n }));
    this.miolo = this.camadas.map((q, c) => Array.from({ length: q }, (_, i) => ({ id: `h${c}-${i}`, tipo: "meio" })));
    this.andares = [this.notas, ...this.miolo, this.ias];
    this.nos = this.andares.flat();
    this.porId = new Map(this.nos.map((n) => [n.id, n]));
    this.sinais = [];
    this.medir(); this.botoes();
  }

  medir() {
    const { clientWidth: w, clientHeight: h } = this.tela, dpr = Math.min(devicePixelRatio || 1, 2);
    if (!w || !h) return;
    Object.assign(this, { w, h, dpr });
    this.tela.width = Math.round(w * dpr); this.tela.height = Math.round(h * dpr);
    const m = { cima: 0, baixo: 0, esquerda: 0, direita: 0, ...this.margem };
    const aw = w - m.esquerda - m.direita, ah = h - m.cima - m.baixo;
    this.deitada = aw > ah * 1.05;
    this.centro = [m.esquerda + aw / 2, m.cima + ah / 2];
    const longo = (this.deitada ? aw : ah) * .4, largo = (this.deitada ? ah : aw) * .4, fundo = Math.min(aw, ah) * .3;
    this.longe = Math.max(aw, ah) * 1.5;
    this.ponto = entre(Math.min(aw, ah) / 150, 1.5, 5);
    const acaso = sorteio(11), ultimo = this.andares.length - 1;
    this.andares.forEach((andar, c) => {
      const fim = c === ultimo, q = andar.length, colunas = fim ? 1 : c === 0 ? Math.max(1, Math.round(Math.sqrt(q / 3.2))) : Math.round(Math.sqrt(q));
      const linhas = Math.ceil(q / colunas), abre = fim ? (q > 2 ? Math.min(1.05, .5 + q * .1) : .62) : c === 0 ? 1 : .8 + .12 * (c % 2);
      const passo = mistura(-1, 1, c / ultimo);
      andar.forEach((no, i) => {
        const lin = Math.floor(i / colunas), col = i % colunas, naLinha = Math.min(colunas, q - lin * colunas);
        const a = linhas === 1 ? 0 : (lin / (linhas - 1)) * 2 - 1, b = naLinha === 1 ? (c === 0 ? (lin % 2 ? .45 : -.45) : 0) : (col / (naLinha - 1)) * 2 - 1;
        const desvio = c === 0 ? (acaso() - .5) * .12 : 0;
        const l = passo * longo + desvio * longo, t = (a + (c === 0 && colunas > 1 ? (col % 2) * .5 / linhas : 0)) * largo * abre, z = b * fundo * (c === 0 ? 1 : .95);
        [no.x, no.y, no.z] = this.deitada ? [l, t, z] : [t, l, z];
        no.andar = c; no.nasce = .12 * c + acaso() * .12;
      });
    });
    this.tecer(acaso);
  }

  // ------------------------------------------------------------------ sinais
  /** Cada nó liga nos mais próximos da camada seguinte; nas IAs, todos chegam. Nenhum par se repete. */
  tecer(acaso) {
    this.fios = []; this.saidas = new Map(this.nos.map((n) => [n, []])); this.entradas = new Map(this.nos.map((n) => [n, []]));
    const perto = (no, andar) => {
      const d = (o) => Math.hypot(this.deitada ? o.y - no.y : o.x - no.x, (o.z - no.z) * .7);
      return [...andar].sort((a, b) => d(a) - d(b));
    };
    const ligar = (a, b) => {
      if (this.saidas.get(a).some((f) => f.b === b)) return;
      const f = { a, b, nasce: Math.max(a.nasce, b.nasce) + .04 + acaso() * .24 };
      this.fios.push(f); this.saidas.get(a).push(f); this.entradas.get(b).push(f);
    };
    this.andares.slice(0, -1).forEach((andar, c) => {
      const seguinte = this.andares[c + 1], ultimo = seguinte === this.ias;
      for (const a of andar) for (const b of ultimo ? seguinte : perto(a, seguinte).slice(0, 3)) ligar(a, b);
      for (const b of seguinte) if (andar.length && !this.entradas.get(b).length) ligar(perto(b, andar)[0], b);
    });
  }
  /** Leva o sinal de camada em camada, só pelos fios que existem. Devolve quando chega no destino. */
  correr(nos, camadas, para, inicio, cor, segura, volta = false) {
    const fim = inicio + camadas * PASSO + segura;
    for (let i = 0; i < camadas; i++) {
      const fios = nos.flatMap((no) => (volta ? this.entradas : this.saidas).get(no)).filter((f) => para === null || f.b.tipo !== "ia" || f.b.id === para);
      this.sinais.push({ fios, volta, t: inicio + i * PASSO, fim, cor });
      nos = [...new Set(fios.map((f) => volta ? f.a : f.b))];
    }
    return [inicio + camadas * PASSO, nos];
  }
  /** As anotações acendem, atravessam o NEXUS e chegam na IA. */
  perguntar(ids, ia, inicio, segura = 2.6) {
    const notas = ids.map((id) => this.porId.get(id)).filter(Boolean);
    return this.correr(notas.length ? notas : this.miolo[0], this.miolo.length + (notas.length ? 1 : 0), ia, inicio, CORES[ia], segura)[0];
  }
  /** A resposta de uma IA volta para o miolo e segue para a outra. */
  passar(de, para, inicio, segura = 2.6) {
    const [virou, nos] = this.correr([this.porId.get(de)], 1, null, inicio, CORES[de], segura, true);
    return this.correr(nos, 1, para, virou, CORES[para], segura)[0];
  }
  /** Repete perguntas enquanto a tela está aberta. Um clique adia a próxima. */
  contar(perguntas, cada = 7.5) {
    const ias = this.ias.map((n) => n.id);
    let vez = 0;
    this.proxima = this.nascer;
    this.antes = (t) => {
      if (t < this.proxima) return;
      const uma = ias[vez % ias.length], outra = ias[(vez + 1) % ias.length];
      const chegou = this.perguntar(perguntas[vez % perguntas.length], uma, t);
      if (ias.length > 1) this.passar(uma, outra, chegou + .5);
      vez++; this.proxima = t + cada;
    };
    return this;
  }
  /** Clique num nó: a anotação vai para uma IA; clicar na IA manda tudo para ela. */
  disparar(no) {
    const t = this.agora();
    this.sinais = [];
    if (no.tipo === "nota") { this.vez = ((this.vez ?? -1) + 1) % this.ias.length; this.perguntar([no.id], this.ias[this.vez].id, t); }
    else this.perguntar(this.notas.map((n) => n.id), no.id, t);
    this.proxima = t + 6;
  }

  // ------------------------------------------------------------------ desenho
  projetar(t) {
    const yaw = (this.deitada ? .34 : .5) * Math.sin(t * .32 + .9) * this.giro + this.olho[0] * .35, pitch = -.16 + .06 * Math.sin(t * .23) + this.olho[1] * .22;
    const cy = Math.cos(yaw), sy = Math.sin(yaw), cx = Math.cos(pitch), sx = Math.sin(pitch), [ox, oy] = this.centro;
    for (const no of this.nos) {
      const x = no.x * cy + no.z * sy, z1 = -no.x * sy + no.z * cy, y = no.y * cx - z1 * sx, z = no.y * sx + z1 * cx, k = this.longe / (this.longe + z);
      no.px = ox + x * k; no.py = oy + y * k; no.k = k;
    }
  }
  brilho(cor) {
    if (this.brilhos[cor]) return this.brilhos[cor];
    const b = document.createElement("canvas"); b.width = b.height = 128;
    const c = b.getContext("2d"), g = c.createRadialGradient(64, 64, 0, 64, 64, 64);
    g.addColorStop(0, "#fff"); g.addColorStop(.12, cor); g.addColorStop(.35, cor + "55"); g.addColorStop(1, cor + "00");
    c.fillStyle = g; c.fillRect(0, 0, 128, 128);
    return (this.brilhos[cor] = b);
  }
  luz(x, y, raio, cor, alfa) {
    if (alfa <= .01) return;
    this.lapis.globalAlpha = entre(alfa);
    this.lapis.drawImage(this.brilho(cor), x - raio, y - raio, raio * 2, raio * 2);
  }

  /** Quanto cada nó está aceso agora, e de que cor. */
  acesos(t) {
    const saida = new Map(), por = (no, luz, cor) => { if (luz > (saida.get(no)?.luz ?? 0)) saida.set(no, { luz, cor }); };
    for (const s of this.sinais) {
      const some = 1 - suave((t - s.fim) / .8);
      if (some <= 0) continue;
      for (const f of s.fios) {
        por(s.volta ? f.b : f.a, suave((t - s.t) / .1) * some, s.cor);
        por(s.volta ? f.a : f.b, suave((t - s.t - PASSO) / .1) * some, s.cor);
      }
    }
    for (const id of this.fixos) if (this.porId.has(id)) por(this.porId.get(id), 1, CORES[id] ?? CORES.claude);
    if (this.sobre) por(this.sobre, .85, CORES[this.sobre.id] ?? CORES.claude);
    return saida;
  }

  pintar(t) {
    if (!this.w) return;
    const c = this.lapis, { w, h, ponto } = this, nascendo = t / this.nascer;
    this.antes?.(t);
    this.sinais = this.sinais.filter((s) => t < s.fim + 1);
    for (const i of [0, 1]) this.olho[i] += (this.mira[i] - this.olho[i]) * .06;
    this.projetar(t);
    c.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    c.globalAlpha = 1; c.globalCompositeOperation = "source-over";
    const ceu = c.createRadialGradient(...this.centro, 0, ...this.centro, Math.hypot(w, h) * .6);
    ceu.addColorStop(0, CORES.meio); ceu.addColorStop(1, CORES.fundo);
    c.fillStyle = ceu; c.fillRect(0, 0, w, h);
    c.globalCompositeOperation = "lighter"; c.lineCap = "round";

    // Fios parados, em lotes por profundidade: um traço por lote sai barato mesmo com mil ligações.
    const lotes = [[], [], [], []], pontas = [];
    for (const f of this.fios) {
      const p = nascendo > 1.2 ? 1 : suave((nascendo - f.nasce) / .2);
      if (p <= 0) continue;
      const x = mistura(f.a.px, f.b.px, p), y = mistura(f.a.py, f.b.py, p);
      lotes[entre(Math.floor((f.a.k + f.b.k - 1.6) * 5), 0, 3)].push(f.a.px, f.a.py, x, y);
      if (p < 1) pontas.push(x, y);
    }
    const denso = entre(420 / this.fios.length, .5, 2.4);
    lotes.forEach((lote, i) => {
      c.strokeStyle = `rgba(${CORES.fio},${(.07 + i * .05) * denso})`; c.lineWidth = .6 + i * .2; c.beginPath();
      for (let j = 0; j < lote.length; j += 4) { c.moveTo(lote[j], lote[j + 1]); c.lineTo(lote[j + 2], lote[j + 3]); }
      c.stroke();
    });
    for (let i = 0; i < pontas.length; i += 2) this.luz(pontas[i], pontas[i + 1], ponto * 2.4, CORES.no, .7);

    // Dados correndo. Um fio usado por dois sinais mostra só o mais novo.
    const ultimos = new Map();
    for (const s of this.sinais) if (t > s.t) for (const f of s.fios) if (!(ultimos.get(f)?.t > s.t)) ultimos.set(f, s);
    c.globalCompositeOperation = "source-over"; // somado ao roxo do fundo, a cor do sinal mudaria
    for (const [f, s] of ultimos) {
      const p = (t - s.t) / PASSO, some = 1 - suave((t - s.fim) / .8), [a, b] = s.volta ? [f.b, f.a] : [f.a, f.b];
      const frente = entre(p), cauda = entre(p - .45), em = (v) => [mistura(a.px, b.px, v), mistura(a.py, b.py, v)];
      const traco = (de, ate, g, alfa) => { c.globalAlpha = alfa * some; c.strokeStyle = s.cor; c.lineWidth = g; c.beginPath(); c.moveTo(...em(de)); c.lineTo(...em(ate)); c.stroke(); };
      traco(0, frente, ponto * .35, .55);
      if (cauda < 1) { traco(cauda, frente, ponto * .9, .8); c.globalCompositeOperation = "lighter"; this.luz(...em(frente), ponto * 5, s.cor, some); c.globalCompositeOperation = "source-over"; }
    }

    const acesos = this.acesos(t);
    c.globalCompositeOperation = "lighter";
    for (const no of this.nos) {
      const p = suave((nascendo - no.nasce) / .12);
      if (p <= 0) continue;
      const grande = no.tipo === "ia" ? 3 : no.tipo === "nota" ? 1.5 : 1, r = ponto * grande * no.k * p, { luz = 0, cor } = acesos.get(no) ?? {};
      this.luz(no.px, no.py, r * (3.2 + 2.6 * (1 - p)), CORES.no, .5);
      if (luz) this.luz(no.px, no.py, r * (no.tipo === "meio" ? 6 : 5.2), cor, luz);
      c.globalCompositeOperation = "source-over"; c.globalAlpha = p;
      c.fillStyle = luz > .5 ? "#fff" : CORES.no; c.beginPath(); c.arc(no.px, no.py, r, 0, TAU); c.fill();
      if (no.tipo !== "meio") {
        // Anel em volta do que dá para clicar; nas IAs ele gira como um leitor.
        c.strokeStyle = luz ? cor : CORES.no; c.lineWidth = ponto * .35; c.beginPath();
        if (no.tipo === "ia") for (let i = 0; i < 3; i++) { const g = t * (luz ? 2.4 : .7) + (i / 3) * TAU; c.moveTo(no.px + Math.cos(g) * r * 1.9, no.py + Math.sin(g) * r * 1.9); c.arc(no.px, no.py, r * 1.9, g, g + 1.35); }
        else c.arc(no.px, no.py, r * 2, 0, TAU);
        c.stroke();
      }
      c.globalCompositeOperation = "lighter";
    }
    c.globalCompositeOperation = "source-over";
    this.nomes(acesos, nascendo);
    this.toques?.childNodes.forEach((b, i) => { const n = this.clicaveis[i]; b.style.transform = `translate(${n.px}px, ${n.py}px) translate(-50%, -50%)`; });
    c.globalAlpha = 1;
  }

  /** O nome da anotação só aparece quando ela acende; o das IAs fica sempre. */
  nomes(acesos, nascendo) {
    if (!this.letras) return;
    const c = this.lapis, postos = [];
    const escrever = (texto, x, y, corpo, alfa, forte) => {
      c.font = forte ? `700 ${corpo}px Arco, "Segoe UI", sans-serif` : `600 ${corpo}px Plex, "Segoe UI", sans-serif`;
      c.textAlign = "center"; c.textBaseline = "middle";
      const meia = c.measureText(texto).width / 2 + corpo * .5;
      x = entre(x, meia + 4, this.w - meia - 4); y = entre(y, corpo, this.h - corpo);
      // Dois nomes no mesmo lugar: o segundo desce até caber.
      for (let i = 0; i < 6 && postos.some((p) => Math.abs(p.x - x) < p.meia + meia && Math.abs(p.y - y) < corpo * 1.5); i++) y += corpo * 1.55;
      postos.push({ x, y, meia });
      c.globalAlpha = alfa * .82; c.fillStyle = CORES.fundo; c.beginPath(); c.roundRect(x - meia, y - corpo * .75, meia * 2, corpo * 1.5, 4); c.fill();
      c.globalAlpha = alfa; c.fillStyle = CORES.letra; c.fillText(texto, x, y + corpo * .04);
    };
    for (const no of this.ias) escrever(no.nome, no.px, no.py + this.ponto * 9 + this.letras, this.letras * (this.ias.length > 3 ? 1.05 : 1.4), suave((nascendo - no.nasce) / .15), true);
    if (this.titulo) {
      const alto = Math.min(...this.miolo.flat().map((n) => n.py)), meio = this.miolo[Math.floor(this.miolo.length / 2)], x = meio.reduce((s, n) => s + n.px, 0) / meio.length;
      if (this.deitada) escrever(this.titulo, x, alto - this.letras * 1.6, this.letras * 1.4, suave((nascendo - .6) / .2), true);
      else escrever(this.titulo, this.centro[0], meio.reduce((s, n) => s + n.py, 0) / meio.length, this.letras * 1.4, suave((nascendo - .6) / .2), true);
    }
    const lista = this.notas.map((no) => [no, acesos.get(no)?.luz ?? 0]).filter(([no, luz]) => luz > .02 && no.nome).sort((a, b) => a[0].py - b[0].py);
    if (lista.length <= 8) for (const [no, luz] of lista) escrever(no.nome, no.px, no.py + this.ponto * 4 + this.letras, this.letras, luz);
    else if (this.sobre?.tipo === "nota") escrever(this.sobre.nome, this.sobre.px, this.sobre.py + this.ponto * 4 + this.letras, this.letras, 1);
  }

  // ------------------------------------------------------------------ na tela
  botoes() {
    if (!this.aoClicar) return;
    this.toques ??= this.tela.parentElement.appendChild(Object.assign(document.createElement("div"), { className: "rede-toques" }));
    this.clicaveis = [...this.notas, ...this.ias];
    this.toques.replaceChildren(...this.clicaveis.map((no) => {
      const b = Object.assign(document.createElement("button"), { type: "button", title: "" });
      b.setAttribute("aria-label", no.nome);
      if (this.fixos.has(no.id)) b.setAttribute("aria-pressed", "true");
      b.onclick = () => this.aoClicar(no);
      b.onpointerenter = b.onfocus = () => { this.sobre = no; };
      b.onpointerleave = b.onblur = () => { if (this.sobre === no) this.sobre = null; };
      return b;
    }));
  }
  marcar(ids) {
    this.fixos = new Set(ids);
    this.toques?.childNodes.forEach((b, i) => b.setAttribute("aria-pressed", String(this.fixos.has(this.clicaveis[i].id))));
  }
  /** Roda enquanto está visível. Com "reduzir movimento", a rede fica pronta e parada, e o clique só acende. */
  ligar({ pronta = false } = {}) {
    const quieto = matchMedia("(prefers-reduced-motion: reduce)");
    let visivel = true, quadro = 0;
    const zero = performance.now() - (pronta || quieto.matches ? this.nascer * 1300 : 0);
    if (quieto.matches) { this.giro = 0; this.antes = null; }
    this.agora = () => (performance.now() - zero) / 1000;
    const passo = () => {
      quadro = 0;
      if (!this.tela.isConnected) return this.desligar();
      this.pintar(this.agora());
      if (visivel && !document.hidden) quadro = requestAnimationFrame(passo);
    };
    const acordar = () => { quadro ||= requestAnimationFrame(passo); };
    const tamanho = new ResizeObserver(() => { if (this.tela.clientWidth !== this.w || this.tela.clientHeight !== this.h) this.medir(); acordar(); });
    const olho = new IntersectionObserver(([e]) => { visivel = e.isIntersecting; if (visivel) acordar(); });
    const mexer = (e) => {
      const r = this.tela.getBoundingClientRect(), dentro = e.type !== "pointerleave" && !quieto.matches && e.pointerType !== "touch";
      this.mira = dentro ? [((e.clientX - r.left) / r.width) * 2 - 1, ((e.clientY - r.top) / r.height) * 2 - 1] : [0, 0];
    };
    const caixa = this.tela.parentElement;
    caixa.addEventListener("pointermove", mexer); caixa.addEventListener("pointerleave", mexer);
    tamanho.observe(this.tela); olho.observe(this.tela); document.addEventListener("visibilitychange", acordar);
    this.desligar = () => {
      cancelAnimationFrame(quadro); tamanho.disconnect(); olho.disconnect(); document.removeEventListener("visibilitychange", acordar);
      caixa.removeEventListener("pointermove", mexer); caixa.removeEventListener("pointerleave", mexer); this.toques?.remove();
    };
    acordar();
    return this;
  }
  desligar() {}
}
window.Rede = Rede;
})();
