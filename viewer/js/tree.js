// Passive tree canvas renderer: pan, zoom, hover/tap tooltips.
// Node/edge data come from data/tree.json (see docs/DATA.md). Build-derived text is
// only ever written with textContent.

// ---------------------------------------------------------------------------
// Pure helpers (no DOM)
// ---------------------------------------------------------------------------

/** Angles for the shorter arc from (ax, ay) to (bx, by) on the circle centred at (cx, cy). */
export function shortArc(ax, ay, bx, by, cx, cy) {
  const a1 = Math.atan2(ay - cy, ax - cx);
  const a2 = Math.atan2(by - cy, bx - cx);
  let delta = a2 - a1;
  while (delta > Math.PI) delta -= 2 * Math.PI;
  while (delta < -Math.PI) delta += 2 * Math.PI;
  return { a1, a2: a1 + delta, ccw: delta < 0 };
}

/** Resolve the build's ascendancy name from the build header or the Spec's class ids. */
export function resolveAscendancy(treeData, build) {
  if (build.ascendancy) return build.ascendancy;
  const spec = build.tree;
  if (!treeData || !spec) return '';
  const cls = (treeData.classes || []).find((c) => c.id === spec.classId);
  const asc = cls && (cls.ascendancies || []).find((a) => a.id === spec.ascendClassId);
  return asc ? asc.name : '';
}

/** The option a choice passive was set to (tree.json `o`, by a build's VariantOverride effect id), or null. */
function chosenOption(n, effectId) {
  if (!effectId || !n || !Array.isArray(n.o)) return null;
  return n.o.find((o) => o && o.e === effectId) || null;
}

/** Group allocated nodes for the side panel (a choice passive named with its option). */
export function allocatedSummary(treeData, allocated, variants = new Map()) {
  const keystones = [];
  const notables = [];
  const ascendancy = [];
  let points = 0;
  let ascPoints = 0;
  const missing = [];
  for (const id of allocated) {
    const n = treeData.nodes[String(id)];
    if (!n) {
      missing.push(id);
      continue;
    }
    if (n.t === 'ClassStart' || n.t === 'AscendClassStart') continue;
    if (n.q) continue; // a campaign quest reward: free, not a passive point
    if (n.a) ascPoints++;
    else points++;
    const option = chosenOption(n, variants && typeof variants.get === 'function' ? variants.get(id) : null);
    const entry = { id, name: option ? `${n.n}: ${option.n}` : n.n, stats: option ? option.s || [] : n.s || [],
      type: n.t, ascendancy: n.a || '' };
    if (n.a) {
      if (n.t === 'Notable' || n.t === 'Keystone') ascendancy.push(entry);
    } else if (n.t === 'Keystone') keystones.push(entry);
    else if (n.t === 'Notable') notables.push(entry);
  }
  const byName = (a, b) => a.name.localeCompare(b.name);
  return {
    keystones: keystones.sort(byName),
    notables: notables.sort(byName),
    ascendancy: ascendancy.sort(byName),
    points,
    ascPoints,
    missing,
  };
}

// ---------------------------------------------------------------------------
// Styling
// ---------------------------------------------------------------------------

const WORLD_RADIUS = {
  Keystone: 82,
  Notable: 56,
  Socket: 52,
  ClassStart: 130,
  AscendClassStart: 64,
  Normal: 34,
  Attribute: 30,
};
const MIN_SCREEN_RADIUS = {
  Keystone: 4.5,
  Notable: 3,
  Socket: 3,
  ClassStart: 5,
  AscendClassStart: 3,
  Normal: 1.6,
  Attribute: 1.6,
};

const COLORS = {
  bg: '#0a0c10',
  edge: '#2b3140',
  edgeAlloc: '#dfb366',
  node: {
    Normal: ['#4b5366', null],
    Attribute: ['#3b4252', null],
    Notable: ['#68718a', '#a3abc2'],
    Keystone: ['#6f5f9c', '#c0b0f0'],
    Socket: [null, '#5f97c2'],
    ClassStart: [null, '#7d8698'],
    AscendClassStart: ['#5a6378', '#9aa3b8'],
  },
  alloc: {
    Normal: ['#e3b64c', null],
    Attribute: ['#c9a04a', null],
    Notable: ['#ffd76e', '#fff3c4'],
    Keystone: ['#ff9a4a', '#ffe0bd'],
    Socket: ['#2c5b7d', '#8fd6ff'],
    ClassStart: [null, '#f0c75e'],
    AscendClassStart: ['#f0c75e', '#fff3c4'],
  },
};

function visualType(n) {
  if (n.t === 'Normal' && n.attr) return 'Attribute';
  return COLORS.node[n.t] ? n.t : 'Normal';
}

// ---------------------------------------------------------------------------
// Renderer
// ---------------------------------------------------------------------------

export class TreeView {
  /**
   * @param {HTMLElement} wrap element containing a <canvas> and a .tree-tooltip element
   */
  constructor(wrap) {
    this.wrap = wrap;
    this.canvas = wrap.querySelector('canvas');
    this.tooltip = wrap.querySelector('.tree-tooltip');
    this.ctx = this.canvas.getContext('2d');
    this.scale = 0.02;
    this.ox = 0;
    this.oy = 0;
    this.width = 0;
    this.height = 0;
    this.dpr = 1;
    this.nodes = [];
    this.nodeById = new Map();
    this.edges = [];
    this.buckets = [];
    this.edgeGroups = { dim: [], normal: [], alloc: [] };
    this.allocated = new Set();
    this.hover = null;
    this.focus = null;
    this.pinned = false;
    this.build = null;
    this.frame = 0;
    this.pointers = new Map();
    this.drag = null;
    this.pinch = null;
    this.bindEvents();
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.wrap);
    this.resize();
  }

  setData(treeData) {
    this.data = treeData;
    this.nodes = [];
    this.nodeById = new Map();
    for (const [key, n] of Object.entries(treeData.nodes)) {
      const vt = visualType(n);
      const node = {
        id: Number(key),
        x: n.x,
        y: n.y,
        t: n.t,
        vt,
        name: n.n || '',
        stats: n.s || [],
        options: Array.isArray(n.o) ? n.o : null,
        asc: n.a || '',
        r: WORLD_RADIUS[vt],
        minR: MIN_SCREEN_RADIUS[vt],
        state: 'normal',
      };
      this.nodes.push(node);
      this.nodeById.set(node.id, node);
    }
    this.edges = [];
    for (const e of treeData.edges) {
      const a = this.nodeById.get(e[0]);
      const b = this.nodeById.get(e[1]);
      if (!a || !b) continue;
      const edge = { a, b, arc: null, state: 'normal' };
      if (e.length >= 5) {
        const [cx, cy, r] = [e[2], e[3], e[4]];
        edge.arc = { cx, cy, r, ...shortArc(a.x, a.y, b.x, b.y, cx, cy) };
      }
      this.edges.push(edge);
    }
    this.applyBuildStyles();
    this.fitAll();
  }

  /**
   * @param {{allocated:Set<number>, ascendancy:string, className:string,
   *          attrOverrides:Map<number,string>, socketItems:Map<number,string>}} build
   */
  setBuild(build) {
    this.build = build;
    this.allocated = build.allocated;
    this.hideTooltip();
    this.focus = null;
    this.applyBuildStyles();
  }

  applyBuildStyles() {
    const asc = this.build ? this.build.ascendancy : null;
    const alloc = this.allocated;
    const buckets = new Map();
    for (const n of this.nodes) {
      if (alloc.has(n.id)) n.state = 'alloc';
      else if (n.asc && n.asc !== asc) n.state = 'dim';
      else n.state = 'normal';
      const key = `${n.state}:${n.vt}`;
      if (!buckets.has(key)) buckets.set(key, { state: n.state, vt: n.vt, nodes: [] });
      buckets.get(key).nodes.push(n);
    }
    const order = { dim: 0, normal: 1, alloc: 2 };
    this.buckets = Array.from(buckets.values()).sort((p, q) => order[p.state] - order[q.state]);
    this.edgeGroups = { dim: [], normal: [], alloc: [] };
    for (const e of this.edges) {
      if (alloc.has(e.a.id) && alloc.has(e.b.id)) e.state = 'alloc';
      else if (e.a.state === 'dim' || e.b.state === 'dim') e.state = 'dim';
      else e.state = 'normal';
      this.edgeGroups[e.state].push(e);
    }
    this.requestDraw();
  }

  // --- view transforms -----------------------------------------------------

  toScreen(x, y) {
    return [x * this.scale + this.ox, y * this.scale + this.oy];
  }

  toWorld(sx, sy) {
    return [(sx - this.ox) / this.scale, (sy - this.oy) / this.scale];
  }

  clampScale(s) {
    return Math.min(1.2, Math.max(0.004, s));
  }

  zoomAt(sx, sy, factor) {
    const [wx, wy] = this.toWorld(sx, sy);
    this.scale = this.clampScale(this.scale * factor);
    this.ox = sx - wx * this.scale;
    this.oy = sy - wy * this.scale;
    this.requestDraw();
  }

  zoomBy(factor) {
    this.hideTooltip(); // a pinned tooltip would point at the old position
    this.zoomAt(this.width / 2, this.height / 2, factor);
  }

  fitBox(minX, minY, maxX, maxY, pad = 0.08) {
    if (!this.width || !this.height) return;
    this.hideTooltip();
    const bw = Math.max(maxX - minX, 1500);
    const bh = Math.max(maxY - minY, 1500);
    const s = Math.min(this.width / (bw * (1 + 2 * pad)), this.height / (bh * (1 + 2 * pad)));
    this.scale = this.clampScale(s);
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    this.ox = this.width / 2 - cx * this.scale;
    this.oy = this.height / 2 - cy * this.scale;
    this.requestDraw();
  }

  fitNodes(list) {
    if (!list.length) return this.fitAll();
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    for (const n of list) {
      minX = Math.min(minX, n.x);
      minY = Math.min(minY, n.y);
      maxX = Math.max(maxX, n.x);
      maxY = Math.max(maxY, n.y);
    }
    this.fitBox(minX, minY, maxX, maxY);
  }

  fitAll() {
    if (!this.nodes.length) return;
    this.fitNodes(this.nodes);
  }

  fitAllocated() {
    this.fitNodes(this.nodes.filter((n) => this.allocated.has(n.id)));
  }

  focusNode(id) {
    const n = this.nodeById.get(id);
    if (!n) return;
    this.scale = Math.max(this.scale, 0.12);
    this.ox = this.width / 2 - n.x * this.scale;
    this.oy = this.height / 2 - n.y * this.scale;
    this.focus = n;
    this.hover = n;
    this.pinned = true;
    this.requestDraw();
    this.showTooltip(n, this.width / 2, this.height / 2);
  }

  resize() {
    const rect = this.wrap.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    const centre = this.width ? this.toWorld(this.width / 2, this.height / 2) : null;
    this.width = w;
    this.height = h;
    this.dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    this.canvas.width = Math.round(w * this.dpr);
    this.canvas.height = Math.round(h * this.dpr);
    this.canvas.style.width = `${w}px`;
    this.canvas.style.height = `${h}px`;
    if (centre) {
      this.ox = w / 2 - centre[0] * this.scale;
      this.oy = h / 2 - centre[1] * this.scale;
    }
    this.requestDraw();
  }

  // --- drawing ---------------------------------------------------------------

  requestDraw() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.draw();
    });
  }

  draw() {
    const ctx = this.ctx;
    const s = this.scale;
    ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
    ctx.fillStyle = COLORS.bg;
    ctx.fillRect(0, 0, this.width, this.height);
    if (!this.nodes.length) return;
    ctx.lineCap = 'round';

    this.drawEdges(this.edgeGroups.dim, COLORS.edge, Math.min(4, Math.max(0.8, 10 * s)), 0.25);
    this.drawEdges(this.edgeGroups.normal, COLORS.edge, Math.min(4, Math.max(0.8, 10 * s)), 1);
    this.drawEdges(this.edgeGroups.alloc, COLORS.edgeAlloc, Math.min(9, Math.max(2, 22 * s)), 1);

    const margin = 20;
    for (const b of this.buckets) {
      const palette = b.state === 'alloc' ? COLORS.alloc : COLORS.node;
      const [fill, stroke] = palette[b.vt] || palette.Normal;
      ctx.globalAlpha = b.state === 'dim' ? 0.22 : 1;
      ctx.beginPath();
      let any = false;
      let rs = 0;
      for (const n of b.nodes) {
        const sx = n.x * s + this.ox;
        const sy = n.y * s + this.oy;
        const r = Math.max(n.r * s, n.minR);
        rs = r;
        if (sx < -margin - r || sy < -margin - r || sx > this.width + margin + r || sy > this.height + margin + r) continue;
        ctx.moveTo(sx + r, sy);
        ctx.arc(sx, sy, r, 0, Math.PI * 2);
        any = true;
      }
      if (!any) continue;
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = Math.max(1, Math.min(3, rs * 0.18));
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;

    for (const [n, color] of [
      [this.focus, '#7fd0ff'],
      [this.hover, '#ffffff'],
    ]) {
      if (!n) continue;
      const [sx, sy] = this.toScreen(n.x, n.y);
      const r = Math.max(n.r * s, n.minR) + 4;
      ctx.beginPath();
      ctx.arc(sx, sy, r, 0, Math.PI * 2);
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  }

  drawEdges(list, color, width, alpha) {
    if (!list.length) return;
    const ctx = this.ctx;
    const s = this.scale;
    const ox = this.ox;
    const oy = this.oy;
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.beginPath();
    for (const e of list) {
      const ax = e.a.x * s + ox;
      const ay = e.a.y * s + oy;
      ctx.moveTo(ax, ay);
      if (e.arc) {
        const { cx, cy, r, a1, a2, ccw } = e.arc;
        ctx.arc(cx * s + ox, cy * s + oy, r * s, a1, a2, ccw);
      } else {
        ctx.lineTo(e.b.x * s + ox, e.b.y * s + oy);
      }
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  // --- interaction -------------------------------------------------------------

  hitTest(sx, sy) {
    let best = null;
    let bestD = Infinity;
    const s = this.scale;
    for (const n of this.nodes) {
      const dx = n.x * s + this.ox - sx;
      const dy = n.y * s + this.oy - sy;
      const d = dx * dx + dy * dy;
      if (d < bestD) {
        bestD = d;
        best = n;
      }
    }
    if (!best) return null;
    const reach = Math.max(best.r * s, best.minR) + 6;
    return bestD <= reach * reach ? best : null;
  }

  localPoint(e) {
    const rect = this.canvas.getBoundingClientRect();
    return [e.clientX - rect.left, e.clientY - rect.top];
  }

  bindEvents() {
    const c = this.canvas;
    c.addEventListener(
      'wheel',
      (e) => {
        e.preventDefault();
        const [x, y] = this.localPoint(e);
        const delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
        this.zoomAt(x, y, Math.exp(-delta * 0.0015));
        this.hideTooltip();
      },
      { passive: false }
    );
    c.addEventListener('pointerdown', (e) => {
      c.setPointerCapture(e.pointerId);
      const p = this.localPoint(e);
      this.pointers.set(e.pointerId, p);
      if (this.pointers.size === 1) {
        this.drag = { x: p[0], y: p[1], ox: this.ox, oy: this.oy, moved: false };
      } else if (this.pointers.size === 2) {
        const [p1, p2] = Array.from(this.pointers.values());
        this.drag = null;
        this.pinch = {
          dist: Math.hypot(p1[0] - p2[0], p1[1] - p2[1]) || 1,
          scale: this.scale,
          world: this.toWorld((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2),
        };
      }
    });
    c.addEventListener('pointermove', (e) => {
      const p = this.localPoint(e);
      if (this.pointers.has(e.pointerId)) {
        this.pointers.set(e.pointerId, p);
        if (this.pinch && this.pointers.size >= 2) {
          const [p1, p2] = Array.from(this.pointers.values());
          const dist = Math.hypot(p1[0] - p2[0], p1[1] - p2[1]) || 1;
          const mx = (p1[0] + p2[0]) / 2;
          const my = (p1[1] + p2[1]) / 2;
          this.scale = this.clampScale(this.pinch.scale * (dist / this.pinch.dist));
          this.ox = mx - this.pinch.world[0] * this.scale;
          this.oy = my - this.pinch.world[1] * this.scale;
          this.hideTooltip();
          this.requestDraw();
          return;
        }
        if (this.drag) {
          const dx = p[0] - this.drag.x;
          const dy = p[1] - this.drag.y;
          if (!this.drag.moved && Math.hypot(dx, dy) > 5) {
            this.drag.moved = true;
            this.wrap.classList.add('dragging');
            this.hideTooltip();
          }
          if (this.drag.moved) {
            this.ox = this.drag.ox + dx;
            this.oy = this.drag.oy + dy;
            this.requestDraw();
          }
          return;
        }
      }
      if (e.pointerType === 'mouse' && !this.pinned) {
        const n = this.hitTest(p[0], p[1]);
        if (n !== this.hover) {
          this.hover = n;
          this.requestDraw();
        }
        if (n) this.showTooltip(n, p[0], p[1]);
        else this.hideTooltip(false);
      }
    });
    const end = (e) => {
      if (!this.pointers.has(e.pointerId)) return;
      const p = this.localPoint(e);
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinch = null;
      if (this.drag && !this.drag.moved && e.type === 'pointerup') {
        // Tap / click: pin the tooltip for the node under the pointer.
        const n = this.hitTest(p[0], p[1]);
        this.focus = null;
        this.hover = n;
        if (n) {
          this.pinned = true;
          this.showTooltip(n, p[0], p[1]);
        } else {
          this.hideTooltip();
        }
        this.requestDraw();
      }
      this.drag = null;
      this.wrap.classList.remove('dragging');
      if (this.pointers.size === 1) {
        const [q] = Array.from(this.pointers.values());
        this.drag = { x: q[0], y: q[1], ox: this.ox, oy: this.oy, moved: true };
      }
    };
    c.addEventListener('pointerup', end);
    c.addEventListener('pointercancel', end);
    c.addEventListener('pointerleave', (e) => {
      if (e.pointerType === 'mouse' && !this.pinned && !this.pointers.size) {
        this.hover = null;
        this.hideTooltip(false);
        this.requestDraw();
      }
    });
  }

  // --- tooltip -----------------------------------------------------------------

  describeNode(n) {
    const b = this.build || {};
    const lines = [];
    let title = n.name;
    let kind;
    if (n.t === 'ClassStart') {
      kind = 'Class start';
      title = b.classStart === n.id && b.className ? b.className : 'Class start';
    } else if (n.t === 'AscendClassStart') {
      kind = 'Ascendancy start';
    } else if (n.t === 'Socket') {
      kind = 'Jewel socket';
    } else if (n.vt === 'Attribute') {
      kind = 'Attribute';
    } else {
      kind = n.t === 'Normal' ? 'Passive' : n.t;
    }
    if (n.asc) kind = `${n.asc} · ${kind}`;
    const override = b.attrOverrides && b.attrOverrides.get(n.id);
    const option = chosenOption({ o: n.options }, b.variantOverrides && b.variantOverrides.get(n.id));
    if (option) title = `${n.name}: ${option.n}`;
    for (const s of option ? option.s || [] : n.stats) lines.push(override ? s.replace(/any Attribute/i, override) : s);
    const jewel = b.socketItems && b.socketItems.get(n.id);
    if (jewel) lines.push(`Socketed: ${jewel}`);
    return { title, kind, lines, allocated: this.allocated.has(n.id) };
  }

  showTooltip(n, sx, sy) {
    const tip = this.tooltip;
    if (!tip) return;
    const d = this.describeNode(n);
    tip.replaceChildren();
    const h = document.createElement('div');
    h.className = 'tt-title';
    h.textContent = d.title;
    const k = document.createElement('div');
    k.className = 'tt-kind';
    k.textContent = d.kind + (d.allocated ? ' · allocated' : '');
    if (d.allocated) k.classList.add('tt-alloc');
    tip.append(h, k);
    if (d.lines.length) {
      const ul = document.createElement('ul');
      for (const l of d.lines) {
        const li = document.createElement('li');
        li.textContent = l;
        ul.append(li);
      }
      tip.append(ul);
    }
    tip.hidden = false;
    const tw = tip.offsetWidth;
    const th = tip.offsetHeight;
    let x = sx + 14;
    let y = sy + 14;
    if (x + tw > this.width - 4) x = Math.max(4, sx - tw - 14);
    if (y + th > this.height - 4) y = Math.max(4, sy - th - 14);
    tip.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
  }

  hideTooltip(unpin = true) {
    if (unpin) this.pinned = false;
    if (this.tooltip) this.tooltip.hidden = true;
  }
}
