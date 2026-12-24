/* A rede do projeto: cada anotação solta um feixe de fios, os feixes se trançam em volta do nome NEXUS e saem para as IAs.
   É o mesmo fio que corta as letras do logo. O desenho depende só do tempo passado para `pintar`. */
(() => {
const TAU = Math.PI * 2, IDA = 1.5; // segundos que a luz leva da anotação até a IA
const entre = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const suave = (v) => { const x = entre(v); return x * x * x * (x * (x * 6 - 15) + 10); };
const mistura = (a, b, t) => a + (b - a) * t;
function sorteio(inicio) {
  let s = inicio >>> 0;
  return () => { s = (s + 0x6d2b79f5) | 0; let t = Math.imul(s ^ (s >>> 15), 1 | s); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
const CORES = { fundo: "#0e0618", centro: "#241038", seda: "#eadfff", letra: "#ffffff", apagada: "#b2a4c6",
  claude: "#ffa23e", chatgpt: "#35dcc0", gemini: "#5f9dff", deepseek: "#ff7096", qwen: "#b4ef55", grok: "#f4f1f8", openrouter: "#ff7f5c", ollama: "#ecd5a0",
  decisao: "#b094ff", tarefa: "#56bdff", problema: "#ff6b7e", informacao: "#4ddea4", documento: "#ffd166" };
const corDe = (no) => CORES[no.tipo === "ia" ? no.id : no.forma] ?? "#b094ff";

class Rede {
  /** `nos`: [{id, tipo: "nota" | "ia", nome, forma}]. `aoClicar(no)` torna os nós clicáveis e alcançáveis pelo teclado. */
  constructor(tela, { nos, nascer = 2.6, letras = 15, margem = {}, giro = 1, titulo = "NEXUS", rotulos = false, aoClicar } = {}) {
    Object.assign(this, { tela, lapis: tela.getContext("2d"), nascer, letras, margem, giro, titulo, rotulos, aoClicar, sinais: [], fixos: new Set(), sobre: null, mira: [0, 0], olho: [0, 0] });
    this.trocar(nos);
    document.fonts?.ready.then(() => this.medir());
  }

  /** Troca as anotações sem repetir a entrada. */
  trocar(nos) {
    this.notas = nos.filter((n) => n.tipo === "nota").map((n) => ({ ...n }));
    this.ias = nos.filter((n) => n.tipo === "ia").map((n) => ({ ...n }));
    this.nos = [...this.notas, ...this.ias];
    this.porId = new Map(this.nos.map((n) => [n.id, n]));
    this.sinais = []; this.fios = null;
    this.medir(); this.botoes();
  }

  medir() {
    const { clientWidth: w, clientHeight: h } = this.tela, dpr = Math.min(devicePixelRatio || 1, 2), c = this.lapis;
    if (!w || !h) return;
    Object.assign(this, { w, h, dpr });
    this.tela.width = Math.round(w * dpr); this.tela.height = Math.round(h * dpr);
    const m = { cima: 0, baixo: 0, esquerda: 0, direita: 0, ...this.margem }, q = this.notas.length;
    const aw = w - m.esquerda - m.direita, ah = h - m.cima - m.baixo;
    this.deitada = aw > ah * .82;
    this.vao = Math.min(ah / Math.max(q, 1), this.letras * 6.4);
    // Deitada, os nomes ficam em coluna ao lado: das anotações à esquerda, das IAs à direita.
    this.linhas = !this.rotulos || !this.deitada || !q || this.vao < this.letras * 1.25 ? 0 : this.vao >= this.letras * 2.9 ? 2 : 1;
    c.font = this.fonteIa();
    this.aoLado = this.deitada && aw >= 520;  // estreita, o nome da IA desce para baixo do ponto e sobra espaço para os fios
    const maior = Math.max(0, ...this.ias.map((n) => c.measureText(n.nome ?? "").width));
    const nomeIa = this.aoLado ? maior + this.letras * 1.5 : maior / 2;
    this.coluna = this.linhas ? entre(aw * .28, 84, 250) : 0;
    const comeco = this.deitada ? m.esquerda + this.coluna + this.letras * .9 : m.cima + this.letras * 1.2;
    const fim = this.deitada ? w - m.direita - nomeIa : h - m.baixo - this.letras * 2.4;
    this.meio = (fim - comeco) / 2;
    this.centro = this.deitada ? [comeco + this.meio, m.cima + ah / 2] : [m.esquerda + aw / 2, comeco + this.meio];
    this.corpo = this.titulo ? entre((this.deitada ? this.meio * 2 : aw) * (this.deitada ? .165 : .2), 18, 92) : 0;
    c.font = this.fonteTitulo();
    const largo = this.titulo ? c.measureText(this.titulo).width : 0;
    this.nucleo = entre(((this.deitada ? largo * .56 : this.corpo * .95) || this.meio * .16) / this.meio, .1, .55);
    this.corda = this.titulo ? (this.deitada ? this.corpo * .92 : largo * .5) : Math.min(ah, aw) * .16;
    const altura = this.deitada ? ah : aw, filas = (quantos, passo) => (i) => (i - (quantos - 1) / 2) * Math.min(passo, (altura - this.letras * 2) / Math.max(quantos - 1, 1));
    const naNota = filas(q, this.deitada ? this.vao : altura), naIa = filas(this.ias.length, this.deitada ? Math.max(this.letras * 5.4, altura * .3) : altura * .4);
    this.notas.forEach((no, i) => { [no.l, no.t] = [-1, naNota(i)]; });
    this.ias.forEach((no, i) => { [no.l, no.t] = [1, naIa(i)]; });
    for (const no of this.nos) [no.px, no.py] = this.ver(no.l, no.t);
    this.fios ??= this.tecer();
    const [x, y] = this.centro, [a, b] = this.deitada ? [[x - this.meio, 0], [x + this.meio, 0]] : [[0, y - this.meio], [0, y + this.meio]];
    this.faixa = [...a, ...b]; this.tintas = new Map();
    for (const f of this.fios) f.fim = f.ia ? f.ia.t : 0;
    this.posicionar();
  }
  fonteTitulo() { return `${this.corpo}px Fio, Arco, sans-serif`; }
  fonteIa() { return `700 ${this.letras * 1.12}px Arco, "Segoe UI", sans-serif`; }
  /** Do espaço da rede (ao longo, atravessado) para a tela. */
  ver(l, t) { const [x, y] = this.centro; return this.deitada ? [x + l * this.meio, y + t] : [x + t, y + l * this.meio]; }

  // ------------------------------------------------------------------ fios
  tecer() {
    const acaso = sorteio(23), donas = this.notas.length ? this.notas : [null], cada = Math.round(entre(entre(this.meio * .62, 70, 170) / donas.length, 3, 22));
    return donas.flatMap((nota, n) => Array.from({ length: cada }, (_, i) => ({
      nota, i, ia: this.ias[(i + n) % Math.max(this.ias.length, 1)], fase: (n / donas.length) * TAU + (cada > 1 ? i / (cada - 1) - .5 : 0) * 1.15,
      solto: acaso() * 2 - 1, atraso: acaso(), ritmo: acaso() * TAU, raio: .72 + acaso() * .34, luz: 0,
    })));
  }
  /** Onde o fio está: `u` vai de -1 (anotação) a 1 (IA). Perto do zero ele gira em volta do nome. Devolve também a profundidade. */
  lugar(f, u, t, fim = f.fim) {
    const x0 = entre((Math.abs(u) - this.nucleo * .62) / (1 - this.nucleo * .62)), k = x0 * x0 * (3 - 2 * x0), ponta = u < 0 ? f.nota?.t ?? 0 : fim;
    const volta = f.fase + (u / this.nucleo) * 2.1 - t * .3 * this.giro + this.olho[0] * .8;
    const barriga = Math.sin(Math.PI * k) * (f.solto * (u < 0 ? Math.min(this.letras * 1.4, this.vao * .5) : this.letras * 2.3) + Math.sin(t * .6 * this.giro + f.ritmo) * 2);
    const [x, y] = this.ver(u, ponta * k + Math.sin(volta) * this.corda * f.raio * (1 - k) + barriga);
    return [x, y, k < .5 ? Math.cos(volta) : 0];
  }
  tinta(de, para) {
    const chave = de + para;
    if (!this.tintas.has(chave)) {
      const g = this.lapis.createLinearGradient(...this.faixa);
      g.addColorStop(0, de); g.addColorStop(.3, de); g.addColorStop(.7, para); g.addColorStop(1, para);
      this.tintas.set(chave, g);
    }
    return this.tintas.get(chave);
  }

  // ------------------------------------------------------------------ sinais
  /** A luz sai das anotações, dá a volta no nome e chega na IA. Devolve quando chega. */
  perguntar(ids, ia, inicio, segura = 2.6) {
    const quais = new Set(ids.filter((id) => this.porId.has(id)));
    this.sinais.push({ quais, para: ia, t: inicio, fim: inicio + IDA + segura, cor: CORES[ia] });
    return inicio + IDA;
  }
  /** A resposta de uma IA volta até o nome e segue para a outra. */
  passar(de, para, inicio, segura = 2.6) {
    this.sinais.push({ de, para, t: inicio, fim: inicio + IDA + segura, cor: CORES[de] });
    return inicio + IDA;
  }
  /** Repete perguntas enquanto a tela está aberta. Um clique adia a próxima. */
  contar(perguntas, cada = 6.5) {
    const ias = this.ias.map((n) => n.id);
    let vez = 0;
    this.proxima = this.nascer * .8;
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

  /** Quem está aceso agora, de 0 a 1. */
  acesos(t) {
    const saida = new Map(), por = (id, luz) => { if (luz > (saida.get(id) ?? 0)) saida.set(id, luz); };
    for (const s of this.sinais) {
      const some = 1 - suave((t - s.fim) / .8);
      if (some <= 0 || t < s.t) continue;
      if (s.quais) for (const id of s.quais) por(id, some);
      if (s.de) por(s.de, some);
      por(s.para, some * suave((t - s.t - IDA * .8) / .3));
    }
    for (const id of this.fixos) if (this.porId.has(id)) por(id, 1);
    if (this.sobre) por(this.sobre.id, .9);
    return saida;
  }

  // ------------------------------------------------------------------ desenho
  pintar(t) {
    if (!this.w || !this.fios) return;
    const c = this.lapis, { w, h } = this, nasceu = suave(t / this.nascer);
    this.antes?.(t);
    this.sinais = this.sinais.filter((s) => t < s.fim + 1);
    for (const i of [0, 1]) this.olho[i] += (this.mira[i] - this.olho[i]) * .05;
    const acesos = this.acesos(t), notaAcesa = this.notas.some((n) => acesos.has(n.id)), destinos = this.ias.filter((n) => this.fixos.has(n.id) || this.sinais.some((s) => s.para === n.id && t >= s.t));
    c.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    c.globalAlpha = 1; c.globalCompositeOperation = "source-over";
    const ceu = c.createRadialGradient(...this.centro, 0, ...this.centro, Math.max(w, h) * .62);
    ceu.addColorStop(0, CORES.centro); ceu.addColorStop(1, CORES.fundo);
    c.fillStyle = ceu; c.fillRect(0, 0, w, h);

    // Fio de anotação escolhida é claro e vai para a IA escolhida; o resto fica quase apagado, espalhado entre todas.
    const passos = Math.round(entre(this.meio / 2.6, 48, 96)), frente = [];
    c.globalCompositeOperation = "screen"; c.lineCap = "round"; c.lineJoin = "round";
    for (const f of this.fios) {
      const acesa = !notaAcesa ? .45 : acesos.get(f.nota?.id) ?? 0;
      if (this.ias.length) f.ia = acesa > .1 && destinos.length ? destinos[f.i % destinos.length] : this.ias[(f.i + (f.nota ? this.notas.indexOf(f.nota) : 0)) % this.ias.length];
      const alvo = f.ia?.t ?? 0;
      f.fim = this.giro ? f.fim + (alvo - f.fim) * .075 : alvo; f.luz += (acesa - f.luz) * (this.giro ? .1 : 1);
      const alfa = mistura(.16, .62, f.luz);
      c.strokeStyle = this.tinta(corDe(f.nota ?? { forma: "decisao" }), corDe(f.ia ?? { forma: "decisao" })); c.lineWidth = mistura(.6, .95, f.luz);
      const ate = -1 + 2 * nasceu, de = f.nota ? -1 : -this.nucleo;
      let antes = null, lado = 0;
      c.globalAlpha = alfa; c.beginPath();
      for (let i = 0; i <= passos; i++) {
        const u = mistura(de, 1, i / passos);
        if (u > ate) break;
        const p = this.lugar(f, u, t), agora = this.titulo && p[2] > 0 && f.i % 4 === 1 ? 1 : 0;  // na frente do nome fica para depois das letras
        if (antes && agora !== lado) { if (agora) frente.push([f, alfa, [antes, p]]); else c.moveTo(p[0], p[1]); }
        else if (agora && antes) frente.at(-1)?.[0] === f ? frente.at(-1)[2].push(p) : frente.push([f, alfa, [antes, p]]);
        else if (!antes) c.moveTo(p[0], p[1]); else c.lineTo(p[0], p[1]);
        antes = p; lado = agora;
      }
      c.stroke();
    }
    if (this.titulo) {
      c.globalCompositeOperation = "source-over"; c.font = this.fonteTitulo(); c.textAlign = "center"; c.textBaseline = "middle";
      c.globalAlpha = suave((t / this.nascer - .3) / .4); c.fillStyle = CORES.letra;
      c.fillText(this.titulo, this.centro[0], this.centro[1] + this.corpo * .04);
      c.globalCompositeOperation = "screen";
    }
    // Só um em cada quatro passa por cima: as letras ficam presas no meio da trança e continuam fáceis de ler.
    c.globalCompositeOperation = "source-over";
    for (const [f, alfa, pontos] of frente) {
      c.strokeStyle = this.tinta(corDe(f.nota ?? { forma: "decisao" }), corDe(f.ia ?? { forma: "decisao" })); c.globalAlpha = alfa; c.lineWidth = mistura(.7, 1.2, f.luz);
      c.beginPath(); pontos.forEach((p, i) => c[i ? "lineTo" : "moveTo"](p[0], p[1])); c.stroke();
    }
    c.globalCompositeOperation = "screen";
    for (const s of this.sinais) this.correr(s, t);
    c.globalCompositeOperation = "source-over";
    this.escrito = -99;
    for (const no of this.nos) this.marca(no, acesos.get(no.id) ?? 0, t, suave((t / this.nascer - (no.tipo === "ia" ? .7 : 0)) / .3));
    c.globalAlpha = 1;
  }

  /** A luz correndo pelos fios: cabeça clara, rabo que some. */
  correr(s, t) {
    const c = this.lapis, fios = s.quais?.size ? this.fios.filter((f) => s.quais.has(f.nota?.id)) : this.fios, pula = Math.ceil(fios.length / 16);
    const para = this.porId.get(s.para), de = this.porId.get(s.de);
    if (!para) return;
    fios.forEach((f, n) => {
      if (n % pula) return;
      const v = (t - s.t - f.atraso * IDA * .22) / (IDA * .78);
      if (v <= 0 || v >= 1.35) return;
      // Vindo de outra IA, a primeira metade é a volta dela até o nome.
      const cabeca = v * 2 - 1, em = (u) => de && u < 0 ? this.lugar(f, -u, t, de.t) : this.lugar(f, de || s.quais?.size ? u : Math.abs(u), t, para.t);
      for (let i = 0; i < 7; i++) {
        const a = cabeca - .5 * (i / 7), b = cabeca - .5 * ((i + 1) / 7);
        if (a <= -1 || b >= 1) continue;
        const [x1, y1] = em(entre(a, -1, 1)), [xm, ym] = em(entre((a + b) / 2, -1, 1)), [x2, y2] = em(entre(b, -1, 1));
        c.globalAlpha = (1 - i / 7) ** 1.5 * .95; c.strokeStyle = i ? s.cor : "#fff"; c.lineWidth = 1.9 - i * .15;
        c.beginPath(); c.moveTo(x1, y1); c.quadraticCurveTo(xm * 2 - (x1 + x2) / 2, ym * 2 - (y1 + y2) / 2, x2, y2); c.stroke();
      }
    });
  }

  /** O ponto e o nome. Escolhido é cheio e claro; de fora é vazado e apagado. O formato diz o tipo, sem depender da cor. */
  marca(no, luz, t, alfa) {
    if (alfa <= 0) return;
    const c = this.lapis, ia = no.tipo === "ia", cor = corDe(no), r = ia ? this.letras * .42 : entre(this.vao * .2, 2.4, this.letras * .36), { px: x, py: y } = no;
    c.globalAlpha = alfa; c.lineWidth = 1.6; c.strokeStyle = cor;
    c.fillStyle = CORES.fundo; c.beginPath(); this.forma(no, r + 3.5); c.fill();
    c.fillStyle = luz > .3 ? cor : CORES.fundo; c.beginPath(); this.forma(no, r); c.fill(); c.stroke();
    if (ia && luz > .3) { c.globalAlpha = alfa * luz * .5; c.beginPath(); c.arc(x, y, r + 5 + Math.sin(t * 2) * .8 * this.giro, 0, TAU); c.stroke(); }
    if (!no.nome || !this.letras) return;
    c.textBaseline = "middle"; c.fillStyle = luz > .3 ? CORES.letra : CORES.apagada; c.globalAlpha = alfa;
    if (ia) {
      c.font = this.fonteIa(); c.textAlign = this.aoLado ? "left" : "center";
      this.aoLado ? c.fillText(no.nome, x + this.letras * 1.15, y + 1) : c.fillText(no.nome, x, y + this.letras * (this.deitada && no.t < -1 ? -1.55 : 1.6));
      return;
    }
    c.font = `${luz > .3 ? 600 : 400} ${this.letras}px Plex, "Segoe UI", sans-serif`;
    if (this.linhas) {
      c.textAlign = "right";
      const partes = this.quebrar(no.nome, this.coluna - this.letras * .5, this.linhas);
      partes.forEach((parte, i) => c.fillText(parte, x - this.letras * .95, y + 1 + (i - (partes.length - 1) / 2) * this.letras * 1.25));
    } else if (luz > .3 && (this.sobre === no || !this.sobre)) {
      const [parte] = this.quebrar(no.nome, this.w * .5, 1), meia = c.measureText(parte).width / 2 + 7, lx = this.deitada ? x + this.letras * 1.2 + meia : entre(x, meia + 6, this.w - meia - 6), ly = this.deitada ? Math.max(y, this.escrito + this.letras * 1.75) : y + this.letras * (1.7 + (this.notas.indexOf(no) % 3) * 1.6);
      this.escrito = ly;
      c.globalAlpha = alfa * .88; c.fillStyle = CORES.fundo; c.beginPath(); c.roundRect(lx - meia, ly - this.letras * .8, meia * 2, this.letras * 1.6, 4); c.fill();
      c.globalAlpha = alfa; c.fillStyle = CORES.letra; c.textAlign = "center"; c.fillText(parte, lx, ly + 1);
    }
  }
  /** Decisão é círculo, tarefa é quadrado, problema é triângulo, informação é losango e documento é folha. */
  forma({ px: x, py: y, forma, tipo }, r) {
    const c = this.lapis, linha = (...p) => { p.forEach(([a, b], i) => c[i ? "lineTo" : "moveTo"](x + a * r, y + b * r)); c.closePath(); };
    if (tipo === "ia" || !forma || forma === "decisao") c.arc(x, y, r, 0, TAU);
    else if (forma === "tarefa") c.roundRect(x - r * .92, y - r * .92, r * 1.84, r * 1.84, r * .4);
    else if (forma === "problema") linha([0, -1.15], [1.1, .85], [-1.1, .85]);
    else if (forma === "informacao") linha([0, -1.25], [1.25, 0], [0, 1.25], [-1.25, 0]);
    else linha([-.85, -1.15], [.3, -1.15], [.85, -.6], [.85, 1.15], [-.85, 1.15]);
  }
  /** Parte o nome em até `linhas` que cabem em `largura`. */
  quebrar(texto, largura, linhas) {
    const c = this.lapis, saida = [""];
    for (const palavra of texto.split(/\s+/)) {
      const junto = (saida.at(-1) + " " + palavra).trim();
      if (c.measureText(junto).width <= largura || !saida.at(-1)) saida[saida.length - 1] = junto;
      else if (saida.length < linhas) saida.push(palavra);
      else { saida[saida.length - 1] += "…"; break; }
    }
    return saida.map((l) => { while (l.length > 2 && c.measureText(l).width > largura) l = l.replace(/…$/, "").slice(0, -1).trimEnd() + "…"; return l; });
  }

  // ------------------------------------------------------------------ na tela
  botoes() {
    if (!this.aoClicar) return;
    this.toques ??= this.tela.parentElement.appendChild(Object.assign(document.createElement("div"), { className: "rede-toques" }));
    this.toques.replaceChildren(...this.nos.map((no) => {
      const b = Object.assign(document.createElement("button"), { type: "button", title: "" });
      b.setAttribute("aria-label", no.nome);
      if (this.fixos.has(no.id)) b.setAttribute("aria-pressed", "true");
      b.onclick = () => this.aoClicar(no);
      b.onpointerenter = b.onfocus = () => { this.sobre = no; };
      b.onpointerleave = b.onblur = () => { if (this.sobre === no) this.sobre = null; };
      return b;
    }));
    this.posicionar();
  }
  /** O nome ao lado também é clicável. */
  posicionar() {
    if (!this.w) return;
    this.toques?.childNodes.forEach((b, i) => {
      const no = this.nos[i], ia = no.tipo === "ia", nome = ia ? this.aoLado : this.deitada && this.linhas;
      const alto = ia ? 40 : this.deitada ? entre(this.vao, 14, 44) : 44, antes = nome && !ia ? this.coluna + this.letras : 16, depois = nome && ia ? this.w - no.px - 4 : 16;
      Object.assign(b.style, { left: `${no.px - antes}px`, top: `${no.py - alto / 2}px`, width: `${antes + depois}px`, height: `${alto}px` });
    });
  }
  marcar(ids) {
    this.fixos = new Set(ids);
    this.toques?.childNodes.forEach((b, i) => b.setAttribute("aria-pressed", String(this.fixos.has(this.nos[i].id))));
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
