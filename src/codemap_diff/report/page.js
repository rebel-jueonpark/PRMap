{
const D = JSON.parse(document.getElementById('data').textContent);
const $ = id => document.getElementById(id);
const SVG = 'http://www.w3.org/2000/svg';

// -- small helpers ---------------------------------------------------------------------------------
// Names from the repository only ever become text nodes and attributes, never markup.
function el(tag, props, ...kids) {
  const n = tag === 'svg' || el.svg.has(tag) ? document.createElementNS(SVG, tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? '' : v);
  }
  n.append(...kids.flat(9).filter(k => k != null && k !== false && k !== ''));
  return n;
}
el.svg = new Set(['g', 'path', 'text', 'marker']);
const group = (list, key) => { const m = new Map(); for (const x of list) { const k = key(x); m.has(k) ? m.get(k).push(x) : m.set(k, [x]); } return m; };
const index = list => new Map(list.map(x => [x.id, x]));
const tail = p => p.slice(p.lastIndexOf('/') + 1);
const front = p => p.slice(0, p.lastIndexOf('/') + 1);
const part = id => id === '' ? '(최상위)' : id;
// A component is named by its folder, and a folder that everyone calls the same by the one above it too.
const folder = id => (id.match(/(?:^|\/)([^/]+\/(?:src|lib|source|sources|include|python))$/) || [])[1] || tail(id);
const above = id => id.slice(0, id.length - folder(id).length);
const SHAPE = { added: 'M8 3.5v9M3.5 8h9', removed: 'M3.5 8h9', moved: 'M3 8h9M8.5 4.2L12.3 8l-3.8 3.8', modified: 'M3 9.2c1.6-3 3.4-3 5-1.2s3.4 1.8 5-1.2', changed: 'M3 9.2c1.6-3 3.4-3 5-1.2s3.4 1.8 5-1.2' };
const WORD = { added: '추가', removed: '삭제', moved: '이동', renamed: '이름 변경', modified: '변경', changed: '변경', same: '그대로' };
// Not every language has classes. There, and where languages meet, the word is type.
const TYPE = D.symbols.some(s => s.kind === 'class' && s.form && s.form !== 'class' && !s.test && s.status !== 'same') ? '타입' : '클래스';
const KIND = { file: '파일', class: TYPE, function: '함수', method: '메서드' };
const FORM = { class: '클래스', struct: '구조체', interface: '인터페이스', trait: '트레잇', enum: '열거형', union: '공용체', type: '타입', namespace: '네임스페이스', module: '모듈', object: '객체', record: '레코드', annotation: '애너테이션', macro: '매크로', declaration: '선언', part: '타입의 일부', tests: '테스트' };
const kindOf = s => FORM[s.form] || (s.kind === 'class' ? '클래스' : KIND[s.kind]);
const LINK = { import: D.summary.languages.every(l => l === 'c' || l === 'cpp') ? 'include' : 'import', call: '호출', inherit: TYPE === '타입' ? '상속·구현' : '상속' };

const comps = index(D.components), files = index(D.files), syms = index(D.symbols);
const inFile = group(D.symbols.filter(s => s.kind !== 'file'), s => s.file);
const weak = x => x.status === 'modified' && !x.structural;
const icon = (status, soft) => { const s = el('svg', { viewBox: '0 0 16 16', 'aria-hidden': true }); s.append(el('path', { d: SHAPE[status] })); return el('span', { class: `tag ${status}${soft ? ' weak' : ''}`, role: 'img', 'aria-label': soft ? '내용만 바뀜' : WORD[status], title: soft ? '내용만 바뀜' : WORD[status] }, s); };
const tag = x => x.status === 'same' ? null : icon(x.status, weak(x));
const symName = s => s.kind === 'file' ? '파일의 최상위 코드' : s.id.includes('::') ? s.id.slice(s.id.indexOf('::') + 2).replace(/ \(이전\)$/, '') : s.name;
const nameOf = id => syms.has(id) ? symName(syms.get(id)) : id.includes('::') ? id.slice(id.indexOf('::') + 2) : tail(id);
const pathOf = id => { const s = syms.get(id) || files.get(id); return s ? (s.new || s.old || s).path || s.path || s.file : id.split('::')[0]; };

const state = { level: 'components', mode: 'both', rest: null, tests: false, focus: null, pick: null, tab: 'sum' };
const resting = () => state.rest ?? calm();                    // until someone decides, unchanged code shows where there is room for it

// -- what each level shows ----------------------------------------------------------------------------
const BIG = 130;                       // boxes a person can still take in at once
const READABLE = .6;                   // the scale down to which a map can be read without zooming
const roomy = new Map();
function calm() {
  const key = JSON.stringify([state.level, state.tests, state.focus]);
  if (!roomy.has(key)) {
    state.rest = true; const all = scaleOf(graph());
    state.rest = false; const few = scaleOf(graph());
    state.rest = null;
    roomy.set(key, all >= READABLE || all >= few * .97);
  }
  return roomy.get(key);
}

function componentLevel() {
  const ends = new Set(D.component_edges.filter(e => e.status !== 'same').flatMap(e => [e.source, e.target]));
  const list = D.components.filter(c => (state.tests || !c.test) && (resting() || c.status !== 'same' || ends.has(c.id)));
  const boxes = list.map(c => {
    const lines = [];
    const t = tally(c.counts);
    if (t) lines.push(t);
    else lines.push(`파일 ${c.files.head || c.files.base}개`);
    if (c.leading.length) lines.push(c.leading.slice(0, 3).join(', '));
    return { id: c.id, pick: ['component', c.id], group: c.id, sub: above(c.id), title: folder(c.id) || '(최상위)', lines, x: c, base: c.files.base > 0, head: c.files.head > 0 };
  });
  const has = new Set(list.map(c => c.id));
  const edges = D.component_edges.filter(e => has.has(e.source) && has.has(e.target) && (e.status !== 'same' || resting() && touched(e)))
    .map(e => ({ a: e.source, b: e.target, status: e.status, e, label: e.moved ? '' : counts(e), pick: ['component-edge', e] }));
  const moves = D.component_moves.filter(m => has.has(m.source) && has.has(m.target)).map(m => ({ a: m.source, b: m.target, label: moveText(m) }));
  return { groups: null, boxes, edges, moves };
}
const touched = e => comps.get(e.source).status !== 'same' || comps.get(e.target).status !== 'same';
const counts = e => [e.plus ? `＋${e.plus}` : '', e.minus ? `−${e.minus}` : ''].filter(Boolean).join(' ');
const moveText = m => ['file', 'class', 'function'].filter(k => m[k]).map(k => `${KIND[k]} ${m[k]}개`).join(', ') + ' 이동';

function tally(c) {
  const out = [];
  for (const k of ['file', 'class', 'function']) {
    const n = c[k];
    if (!n) continue;
    const plus = (n.added || 0) + (n.moved_in || 0), minus = (n.removed || 0) + (n.moved_out || 0), other = (n.modified || 0) + (n.moved || 0) + (n.renamed || 0);
    const words = [plus ? `＋${plus}` : '', minus ? `−${minus}` : '', other ? `~${other}` : ''].filter(Boolean);
    if (words.length) out.push(`${KIND[k]} ${words.join(' ')}`);
  }
  const only = (c.function?.body || 0) + (c.class?.body || 0);
  if (out.length < 2 && only) out.push(`내용만 ${only}`);
  return out.join(' · ');
}

function symbolTally(list) {
  const c = {};
  for (const s of list) {
    if (s.status === 'same') continue;
    const k = s.kind === 'class' ? 'class' : 'function';
    const what = weak(s) ? 'body' : s.status;
    (c[k] ||= {})[what] = (c[k][what] || 0) + 1;
  }
  return tally(c);
}

function fileLevel() {
  let edges = D.file_edges.filter(e => resting() || e.status !== 'same');
  const ends = new Set(edges.flatMap(e => [e.source, e.target]));
  let list = D.files.filter(f => (state.tests || !f.test) && (resting() || f.status !== 'same' || ends.has(f.id)));
  if (state.focus) {
    const inside = f => state.focus[0] === 'component' ? f.component === state.focus[1] || f.old_component === state.focus[1] : f.id === state.focus[1];
    list = around(list, inside, edges);
  }
  list = limited(list, f => f.id);
  const boxes = [];
  for (const f of list) {
    const lines = [];
    const t = symbolTally(inFile.get(f.id) || []);
    if (t) lines.push(t);
    if (f.old_path) lines.push(`이전: ${f.old_component === f.component && tail(f.old_path) !== tail(f.path) ? tail(f.old_path) : f.old_path}`);
    const moved = f.old_path && f.old_component !== f.component;
    boxes.push({ id: f.id, pick: ['file', f.id], group: f.component, title: tail(f.path), sub: beyond(f.path, f.component), lines, x: f, base: f.status !== 'added' && !moved, head: f.status !== 'removed' });
    if (moved) boxes.push({ id: 'old:' + f.id, pick: ['file', f.id], group: f.old_component, title: tail(f.old_path), sub: beyond(f.old_path, f.old_component), lines: [`옮겨 감: ${f.path}`], x: f, ghost: true, base: true, head: false });
  }
  const has = new Set(boxes.map(b => b.id));
  edges = edges.filter(e => has.has(e.source) && has.has(e.target)).map(e => ({ a: e.source, b: e.target, status: e.status, e, pick: ['file-edge', e] }));
  const moves = list.filter(f => has.has('old:' + f.id)).map(f => ({ a: 'old:' + f.id, b: f.id }));
  return { groups: id => ({ id, pick: ['component', id], sub: above(id), title: folder(id) || '(최상위)', status: comps.get(id)?.status }), boxes, edges, moves };
}
const beyond = (path, component) => { const f = front(path).replace(/\/$/, ''); component = component.replace(/ ?\(테스트\)$/, ''); return f === component || !f.startsWith(component) ? '' : f.slice(component ? component.length + 1 : 0) + '/'; };

function around(list, inside, edges) {
  const keep = new Set(list.filter(inside).map(x => x.id)), add = new Set();
  for (const e of edges) {
    if (keep.has(e.source)) add.add(e.target);
    if (keep.has(e.target)) add.add(e.source);
  }
  return list.filter(x => keep.has(x.id) || add.has(x.id));
}

let cut = null;                        // how many boxes were left out, to say so on the map
function limited(list, home) {
  cut = null;
  const boxes = new Set(list.map(home));
  if (boxes.size <= BIG) return list;
  const worth = new Map();
  for (const x of list) worth.set(home(x), (worth.get(home(x)) || 0) + (x.status === 'same' ? 0 : weak(x) ? 1 : x.kind === 'class' || !x.kind ? 12 : 8));
  const best = new Set([...boxes].sort((a, b) => worth.get(b) - worth.get(a) || (a < b ? -1 : 1)).slice(0, BIG));
  cut = { all: boxes.size, shown: BIG };
  return list.filter(x => best.has(home(x)));
}

function symbolLevel() {
  const links = D.symbol_edges.filter(e => resting() || e.status !== 'same');
  const ends = new Set(links.flatMap(e => [e.source, e.target]));
  let list = D.symbols.filter(s => (state.tests || !s.test) && (resting() || s.status !== 'same' || ends.has(s.id)));
  const boxOf = s => { while (s.kind === 'method' && syms.has(s.parent)) s = syms.get(s.parent); return s.id; };
  if (state.focus) {
    const inside = s => state.focus[0] === 'component' ? files.get(s.file)?.component === state.focus[1] : s.file === state.focus[1] || s.old_file === state.focus[1];
    list = around(list, inside, links);
  }
  const here = new Set(list.map(s => s.id));
  for (const id of new Set(list.map(boxOf))) if (!here.has(id)) list.push(syms.get(id));
  list = limited(list, boxOf);
  const boxes = [], byId = new Map();
  for (const s of list) {
    if (s.kind === 'method' && syms.has(s.parent)) continue;
    const moved = s.changes?.includes('moved') && (s.old_file || s.old_parent);
    const box = { id: s.id, pick: ['symbol', s.id], group: s.file, title: s.kind === 'file' ? '최상위 코드' : s.name + (s.kind === 'class' ? '' : '()'), small: s.kind !== 'class', sub: s.parent ? nameOf(s.parent) + '.' : '', lines: [], rows: [], x: s,
      base: s.status !== 'added' && !moved, head: s.status !== 'removed' };
    if (s.changes?.includes('renamed')) box.lines.push(`이전 이름: ${nameFrom(s)}`);
    boxes.push(box); byId.set(s.id, box);
    if (moved) {
      const ghost = { id: 'old:' + s.id, pick: ['symbol', s.id], group: s.old_file || s.file, title: nameFrom(s) + (s.kind === 'class' ? '' : '()'), small: s.kind !== 'class', sub: s.old_parent ? nameOf(s.old_parent) + '.' : '', lines: [`옮겨 감: ${s.old_file ? tail(s.file) : nameOf(s.parent)}`], rows: [], x: s, ghost: true, base: true, head: false };
      boxes.push(ghost); byId.set(ghost.id, ghost);
    }
  }
  const rank = { added: 0, removed: 1, moved: 2, modified: 3, same: 4 };
  const moves = [];
  for (const s of [...list].sort((a, b) => rank[a.status] - rank[b.status] || weak(a) - weak(b) || (a.new || a.old || {}).line - (b.new || b.old || {}).line)) {
    if (s.kind !== 'method' || !syms.has(s.parent)) continue;
    const home = byId.get(boxOf(s));
    const moved = s.changes?.includes('moved');
    home?.rows.push({ id: s.id, pick: ['symbol', s.id], title: s.name + '()', x: s, base: s.status !== 'added' && !moved, head: s.status !== 'removed' });
    const before = moved && s.old_parent && byId.get(s.old_parent);
    if (before) {
      before.rows.push({ id: 'old:' + s.id, pick: ['symbol', s.id], title: nameFrom(s) + '()', x: s, ghost: true, base: true, head: false });
      moves.push({ a: 'old:' + s.id, b: s.id });
    }
  }
  for (const b of boxes) {
    if (b.x.kept && !b.ghost) b.rows.push({ quiet: true, title: `그대로인 메서드 ${b.x.kept}개`, base: true, head: true });
    if (byId.has('old:' + b.id)) moves.push({ a: 'old:' + b.id, b: b.id });
  }
  const has = new Set(boxes.flatMap(b => [b.id, ...b.rows.map(r => r.id)]));
  const edges = links.filter(e => has.has(e.source) && has.has(e.target)).map(e => ({ a: e.source, b: e.target, status: e.status, e, pick: ['symbol-edge', e] }));
  const label = id => { const f = files.get(id), p = f ? f.path : id; return { id, pick: ['file', id], sub: front(p), title: tail(p), status: f?.status }; };
  return { groups: label, boxes, edges, moves };
}
const nameFrom = s => s.old_name || s.name;

// -- layout -------------------------------------------------------------------------------------------------
const ruler = document.createElement('canvas').getContext('2d');
const width = (text, font) => { ruler.font = font; return ruler.measureText(text).width; };
const FONT = getComputedStyle(document.body).fontFamily;

function measure(b) {
  const widest = Math.max(
    width(b.title, `650 ${b.small ? 13.5 : 14.5}px ${FONT}`) + 48,
    ...(b.sub ? [width(b.sub, `12.5px ${FONT}`) + 26] : []),
    ...b.lines.map(t => width(t, `12.5px ${FONT}`) + 26),
    ...(b.rows || []).map(r => width(r.title, `13px ${FONT}`) + 50));
  b.w = Math.round(Math.min(Math.max(widest, 130), b.rows ? 290 : 262));
  b.top = 14 + (b.sub ? 17 : 0) + 21 + 17 * b.lines.length + 3;
  b.h = b.top + (b.rows?.length ? b.rows.length * 24 + 6 : 0);
}

// Things that nothing links to go below the rest in rows, so that they do not form one endless column.
function arrange(items, links, dir, gapX, gapY, goal) {
  const linked = new Set(links.flatMap(l => [l.a, l.b]));
  const inside = items.filter(i => linked.has(i.id)), loose = items.filter(i => !linked.has(i.id));
  let w = 0, h = 0;
  const routes = new Map();
  if (inside.length) {
    const g = new dagre.graphlib.Graph({ multigraph: true });
    g.setGraph({ rankdir: dir, nodesep: gapY, ranksep: gapX, edgesep: 14 });
    g.setDefaultEdgeLabel(() => ({}));
    const key = new Map(inside.map((i, n) => [i.id, 'n' + n]));          // dagre stumbles over an empty name, which the top folder has
    for (const i of inside) g.setNode(key.get(i.id), { width: i.w, height: i.h });
    for (const l of links) g.setEdge(key.get(l.a), key.get(l.b), { weight: l.weight || 1, minlen: 1 });
    dagre.layout(g);
    for (const i of inside) { const n = g.node(key.get(i.id)); i.x0 = n.x - i.w / 2; i.y0 = n.y - i.h / 2; }
    for (const l of links) routes.set(l.a + '\n' + l.b, g.edge(key.get(l.a), key.get(l.b)).points.slice(1, -1));
    w = Math.max(...inside.map(i => i.x0 + i.w)); h = Math.max(...inside.map(i => i.y0 + i.h));
  }
  if (loose.length) {
    const area = loose.reduce((n, i) => n + (i.w + 14) * (i.h + 14), 0);
    const limit = Math.max(w, Math.sqrt(area * goal), ...loose.map(i => i.w));
    let x = 0, y = h ? h + 26 : 0, row = 0;
    for (const i of loose) {
      if (x && x + i.w > limit) { x = 0; y += row + 14; row = 0; }
      i.x0 = x; i.y0 = y; x += i.w + 14; row = Math.max(row, i.h); w = Math.max(w, i.x0 + i.w);
    }
    h = y + row;
  }
  return { w, h, routes };
}

function build() {
  const g = { components: componentLevel, files: fileLevel, symbols: symbolLevel }[state.level]();
  g.boxes.forEach(measure);
  const spot = g.spot = new Map();                           // id -> box and the height at which lines meet it
  for (const b of g.boxes) {
    spot.set(b.id, { b, dy: b.rows?.length ? b.top / 2 : b.h / 2 });
    (b.rows || []).forEach((r, i) => r.id && spot.set(r.id, { b, dy: b.top + 3 + 24 * i + 12, row: true }));
  }
  const old = id => spot.has('old:' + id) ? 'old:' + id : syms.get(id)?.kind === 'method' && spot.has('old:' + syms.get(id).parent) ? 'old:' + syms.get(id).parent : id;
  g.draws = [];
  for (const e of g.edges) {
    const was = [old(e.a), old(e.b)], follows = was[0] !== e.a || was[1] !== e.b;
    if (e.status === 'added') g.draws.push({ ...e, on: 'both head' });
    else if (e.status === 'removed') g.draws.push({ ...e, a: was[0], b: was[1], on: 'both base' });
    else if (!follows) g.draws.push({ ...e, on: 'both base head' });
    else g.draws.push({ ...e, on: 'both head' }, { ...e, a: was[0], b: was[1], on: 'base' });
  }
  for (const m of g.moves) g.draws.push({ ...m, status: 'move', on: 'both' });
  g.draws = g.draws.filter(d => spot.has(d.a) && spot.has(d.b));
  g.zones = g.groups ? [...group(g.boxes, b => b.group)].map(([id, boxes]) => ({ ...g.groups(id), id, boxes })) : [];
  for (const z of g.zones) for (const b of z.boxes) b.zone = z;

  // Boxes with rows are read from left to right. The others may as well go down, if that fits the screen better.
  const size = () => Math.min((map.clientWidth - 40) / g.w, (map.clientHeight - 80) / g.h);
  spread(g, 'LR');
  if (state.level !== 'symbols' && g.boxes.length < 90) {
    const wide = size();
    spread(g, 'TB');
    if (size() < wide * 1.05) spread(g, 'LR');
  }
  return g;
}

function spread(g, dir) {
  const wires = g.draws.filter(d => d.status !== 'move'), at = id => g.spot.get(id).b;
  g.dir = dir;
  if (!g.groups) g.routes = arrange(g.boxes, unique(wires, d => [d.a, d.b]), dir, dir === 'LR' ? 74 : 58, 24, 1.6).routes;
  else {
    for (const z of g.zones) {
      const links = unique(wires.filter(d => at(d.a).zone === z && at(d.b).zone === z && at(d.a) !== at(d.b)), d => [at(d.a).id, at(d.b).id]);
      const r = arrange(z.boxes, links, dir, dir === 'LR' ? 54 : 36, 14, 1.1);
      z.w = Math.max(r.w + 24, Math.min(width(z.sub + z.title, `650 13px ${FONT}`) + 34, 420)); z.h = r.h + 34 + 14; z.inner = r.routes;
    }
    g.routes = arrange(g.zones, unique(wires.filter(d => at(d.a).zone !== at(d.b).zone), d => [at(d.a).zone.id, at(d.b).zone.id]), dir, dir === 'LR' ? 88 : 62, 28, 1.5).routes;
    for (const b of g.boxes) { b.x0 += b.zone.x0 + 12; b.y0 += b.zone.y0 + 34; }
  }
  g.w = Math.max(0, ...g.boxes.map(b => b.x0 + b.w), ...g.zones.map(z => z.x0 + z.w));
  g.h = Math.max(0, ...g.boxes.map(b => b.y0 + b.h), ...g.zones.map(z => z.y0 + z.h));
}

function unique(list, ends) {
  const seen = new Map();
  for (const d of list) {
    const [a, b] = ends(d), k = a + '\n' + b;
    seen.has(k) ? seen.get(k).weight++ : seen.set(k, { a, b, weight: 1 });
  }
  return [...seen.values()].map(l => ({ ...l, weight: Math.min(l.weight, 6) }));
}

// Lines run along the main axis of the layout: m is the place along it, c the place across it.
function route(g, d) {
  const H = g.dir === 'LR', A = g.spot.get(d.a), B = g.spot.get(d.b), a = A.b, b = B.b;
  const from = x => H ? x.x0 : x.y0, to = x => from(x) + (H ? x.w : x.h);
  const across = s => H ? s.b.y0 + s.dy : s.b.x0 + s.b.w / 2;
  const xy = p => H ? `${r1(p.m)} ${r1(p.c)}` : `${r1(p.c)} ${r1(p.m)}`;
  const point = (m, c) => H ? [m, c] : [c, m];
  const ca = across(A), cb = across(B);
  if (a === b || from(a) < to(b) && from(b) < to(a)) {                                // side by side: go round
    const far = Math.max(to(a), to(b)) + 16 + Math.min(Math.abs(cb - ca) / 6, 34);
    return { d: `M${xy({ m: to(a), c: ca })}C${xy({ m: far, c: ca })} ${xy({ m: far, c: cb })} ${xy({ m: to(b) + 5, c: cb })}`, mid: point(far - 6, (ca + cb) / 2) };
  }
  const ahead = to(a) <= from(b), z = a.zone;
  const found = d.status === 'move' ? null : !z ? g.routes.get(a.id + '\n' + b.id) : z === b.zone ? z.inner.get(a.id + '\n' + b.id)?.map(p => ({ x: p.x + z.x0 + 12, y: p.y + z.y0 + 34 })) : g.routes.get(z.id + '\n' + b.zone.id);
  const m1 = ahead ? to(a) : from(a), m2 = ahead ? from(b) - 5 : to(b) + 5;
  const via = (found || []).map(p => H ? { m: p.x, c: p.y } : { m: p.y, c: p.x }).filter(p => ahead ? p.m > m1 + 8 && p.m < m2 - 8 : p.m < m1 - 8 && p.m > m2 + 8);
  const lean = (s, c, p) => s.row ? c : c + Math.max(-1, Math.min(1, (p.c - c) / 200)) * ((H ? s.b.h : s.b.w) / 2 - 12) * (s.b.rows?.length ? .3 : 1);
  const pts = [{ m: m1, c: lean(A, ca, via[0] || { c: cb }) }, ...via, { m: m2, c: lean(B, cb, via.at(-1) || { c: ca }) }];
  let path = `M${xy(pts[0])}`;
  for (let i = 1; i < pts.length; i++) {
    const p = pts[i - 1], q = pts[i], m = (p.m + q.m) / 2;
    path += `C${xy({ m, c: p.c })} ${xy({ m, c: q.c })} ${xy(q)}`;
  }
  const c = pts.length > 2 ? pts[Math.floor((pts.length - 1) / 2) || 1] : { m: (m1 + m2) / 2, c: (pts[0].c + pts[1].c) / 2 };
  return { d: path, mid: point(c.m, c.c) };
}
const r1 = n => Math.round(n * 10) / 10;

// -- drawing --------------------------------------------------------------------------------------------------
const world = $('world'), map = $('map');
const drawn = new Map();
let G = null, view = { x: 0, y: 0, k: 1 }, moved = false;

function graph() {
  const key = JSON.stringify([state.level, resting(), state.tests, state.focus]);
  if (!drawn.has(key)) { const g = build(); g.cut = cut; drawn.set(key, g); }
  return drawn.get(key);
}
const room = () => ({ w: map.clientWidth, h: map.clientHeight, top: state.focus ? 60 : 16, low: $('key').offsetHeight + 22 });
const scaleOf = g => { const r = room(); return g.w ? Math.min((r.w - 40) / g.w, (r.h - r.top - r.low) / g.h, 1.15) : 0; };

function draw(keep) {
  G = graph();
  const lines = $('lines').querySelector('g');
  const gone = x => ['base', 'head', 'both'].filter(m => m === 'both' ? false : !x[m]).map(m => 'no-' + m).join(' ');
  $('zones').replaceChildren(...G.zones.map(z => z.node = el('div', { class: `zone ${z.status || ''}`, style: `left:${z.x0}px;top:${z.y0}px;width:${z.w}px;height:${z.h}px` })));
  $('boxes').replaceChildren(...G.zones.map(z => z.name = el('button', { class: 'zname', title: part(z.sub + z.title), style: `left:${z.x0 + 6}px;top:${z.y0 + 5}px;max-width:${z.w - 12}px`, onclick: () => choose(z.pick), ondblclick: () => dive(z.pick) }, z.sub, el('b', {}, z.title))), ...G.boxes.map(b => {
      const status = b.ghost ? 'ghost' : b.x.status;
      const rows = (b.rows || []).map(r => r.quiet ? el('div', { class: 'row quiet' }, r.title)
        : r.node = el('button', { class: `row ${r.ghost ? 'ghost' : ''} ${gone(r)}`, title: hover(r), onclick: () => choose(r.pick) }, r.ghost ? '⇢' : tag(r.x), el('span', {}, r.title)));
      return b.node = el('div', { class: `box ${status}${!b.ghost && weak(b.x) ? ' weak' : ''}${b.small ? ' small' : ''} ${gone(b)}`, style: `left:${b.x0}px;top:${b.y0}px;width:${b.w}px;height:${b.h}px` },
        el('button', { class: 'head', title: hover(b), onclick: () => choose(b.pick), ondblclick: () => dive(b.pick) },
          b.sub && el('div', { class: 'sub' }, b.sub), el('div', { class: 'name' }, b.ghost ? null : tag(b.x), el('span', {}, b.title)), b.lines.map(t => el('div', { class: 'text', title: t }, t))),
        rows.length ? el('div', { class: 'rows' }, rows) : null);
    }));
  const order = { same: 0, move: 1, changed: 2, removed: 3, added: 4 };
  const paths = [], hits = [], notes = [];
  for (const d of [...G.draws].sort((p, q) => order[p.status] - order[q.status])) {
    const r = route(G, d), off = ['base', 'both', 'head'].filter(m => !d.on.split(' ').includes(m)).map(m => 'no-' + m).join(' ');
    d.nodes = [el('path', { d: r.d, class: `wire ${d.status} ${off}`, 'marker-end': `url(#m-${d.status})` })];
    paths.push(d.nodes[0]);
    if (d.pick) hits.push(el('path', { d: r.d, class: `hit ${d.status} ${off}`, onclick: () => choose(d.pick) }));
    if (d.label) { const t = el('text', { x: r1(r.mid[0]), y: r1(r.mid[1] + 4), class: `note ${off}` }, d.label); d.nodes.push(t); notes.push(t); }
  }
  lines.replaceChildren(...paths, ...hits, ...notes);
  settle(G.draws.filter(d => d.label));
  world.dataset.mode = state.mode;
  $('where').replaceChildren(...[
    state.focus && el('button', { onclick: () => { state.focus = null; refresh(); } }, '보는 범위: ', el('b', {}, part(state.focus[0] === 'component' ? state.focus[1] : pathOf(state.focus[1]))), '  ✕'),
    G.cut && el('p', {}, `상자 ${G.cut.all}개 가운데 구조가 많이 바뀐 ${G.cut.shown}개만 보입니다. 상자를 고르고 범위를 좁히면 나머지도 볼 수 있습니다.`),
  ].filter(Boolean));
  map.querySelector('.none')?.remove();
  if (!G.boxes.length) map.append(el('p', { class: 'none' }, D.components.some(c => c.test && c.status !== 'same') && !state.tests ? '테스트가 아닌 코드에는 이 단계에서 보여 줄 변경이 없습니다. 위의 “테스트”를 켜면 테스트의 변경이 보입니다.' : '이 단계에서 보여 줄 변경이 없습니다.'));
  if (!keep) fit();
  mark();
}
// A label stands in the middle of its line, or at the nearest place on it where it covers no box and no other label.
function settle(list) {
  const taken = G.zones.length ? [] : G.boxes.map(b => [b.x0, b.y0, b.x0 + b.w, b.y0 + b.h]);
  for (const d of list.sort((p, q) => p.label.length - q.label.length)) {
    const [path, note] = [d.nodes[0], d.nodes[1]], w = width(d.label, `600 12.5px ${FONT}`) / 2 + 3, all = path.getTotalLength();
    const at = (x, y) => [x - w, y - 9, x + w, y + 9], over = r => taken.reduce((n, t) => n + Math.max(0, Math.min(r[2], t[2]) - Math.max(r[0], t[0])) * Math.max(0, Math.min(r[3], t[3]) - Math.max(r[1], t[1])), 0);
    let best = { x: +note.getAttribute('x'), y: note.getAttribute('y') - 4 };
    best.over = over(at(best.x, best.y));
    for (let i = 1; best.over && i < 21; i++) {
      const p = path.getPointAtLength(all * (.5 + (i % 2 ? 1 : -1) * Math.ceil(i / 2) * .04)), n = over(at(p.x, p.y));
      if (n < best.over) best = { x: p.x, y: p.y, over: n };
    }
    note.setAttribute('x', r1(best.x)); note.setAttribute('y', r1(best.y + 4));
    taken.push(at(best.x, best.y));
  }
}
const hover = b => b.x && b.x.kind && b.x.kind !== 'file' ? `${kindOf(b.x)} ${symName(b.x)}` : b.x?.path || part(b.id || '');

function place() { world.style.transform = `translate(${view.x}px,${view.y}px) scale(${view.k})`; }
function fit() {
  moved = false;
  const w = map.clientWidth, h = map.clientHeight, top = $('where').childElementCount ? 60 : 16, low = $('key').offsetHeight + 22;
  if (!G.w) return;
  const k = Math.min((w - 40) / G.w, (h - top - low) / G.h, 1.15);
  view.k = Math.max(k, .42);
  view.x = Math.max((w - G.w * view.k) / 2, 20);
  view.y = Math.max(top + (h - top - low - G.h * view.k) / 2, top);
  if (view.k > k + .001) {                                   // too big to read as a whole: start where most has changed
    const best = [...(G.zones.length ? G.zones : G.boxes)].sort((a, b) => heat(b) - heat(a))[0];
    const at = (from, size, all, room, lead) => all * view.k <= room - lead ? null : Math.min(lead, Math.max(room - 20 - all * view.k, room / 2 - (from + size / 2) * view.k));
    view.x = at(best.x0, best.w, G.w, w, 20) ?? view.x; view.y = at(best.y0, best.h, G.h, h - low, top) ?? view.y;
  }
  place();
}
const heat = z => (z.boxes || [z]).reduce((n, b) => n + (b.ghost || b.x.status === 'same' ? 0 : weak(b.x) ? 1 : 4) + (b.rows || []).filter(r => r.x && r.x.status !== 'same').length, 0);
function zoom(f, cx = map.clientWidth / 2, cy = map.clientHeight / 2) {
  const k = Math.min(2.5, Math.max(.12, view.k * f));
  view.x = cx - (cx - view.x) * k / view.k; view.y = cy - (cy - view.y) * k / view.k; view.k = k; moved = true;
  place();
}
function reveal(spot) {
  if (!spot) return;
  const b = spot.b, w = map.clientWidth, h = map.clientHeight;
  if (view.k < .7) view.k = .85;
  const x = b.x0 * view.k + view.x, y = b.y0 * view.k + view.y;
  if (x < 20 || y < 60 || x + b.w * view.k > w - 20 || y + Math.min(b.h, 200) * view.k > h - 60) {
    view.x = w / 2 - (b.x0 + b.w / 2) * view.k;
    view.y = h / 2 - (b.y0 + (b.h > 300 ? spot.dy : b.h / 2)) * view.k;
  }
  moved = true;
  place();
}

// -- choosing ---------------------------------------------------------------------------------------------------
const same = (p, q) => p && q && p[0] === q[0] && p[1] === q[1];
function mark() {
  for (const n of world.querySelectorAll('.near, .pick')) n.classList.remove('near', 'pick');
  const p = state.pick;
  let on = false;
  if (p) {
    const mine = new Set(), others = new Set();
    for (const b of G.boxes) {
      if (same(b.pick, p)) mine.add(b.id);
      for (const r of b.rows || []) if (r.id && same(r.pick, p)) mine.add(r.id);
    }
    for (const z of G.zones) if (same(z.pick, p)) { z.node.classList.add('pick', 'near'); z.name.classList.add('near'); for (const b of z.boxes) { mine.add(b.id); for (const r of b.rows || []) if (r.id) mine.add(r.id); } on = true; }
    if (p[0] === 'symbol' && syms.get(p[1])?.kind === 'class') for (const id of [...mine]) for (const r of G.spot.get(id).b.rows || []) if (r.id) mine.add(r.id);
    for (const d of G.draws) {
      if (!d.on.includes(state.mode)) continue;
      const hit = mine.has(d.a) || mine.has(d.b) || same(d.pick, p);
      if (hit) { on = true; for (const n of d.nodes) n.classList.add('near'); others.add(d.a); others.add(d.b); }
    }
    for (const id of [...mine, ...others]) { const b = G.spot.get(id).b; b.node.classList.add('near'); b.zone?.node.classList.add('near'); b.zone?.name.classList.add('near'); }
    for (const b of G.boxes) {
      if (same(b.pick, p)) { b.node.classList.add('pick'); on = true; }
      for (const r of b.rows || []) if (r.node && same(r.pick, p)) { r.node.classList.add('pick'); on = true; }
    }
  }
  world.classList.toggle('picked', on);
}

function choose(pick, show) {
  state.pick = same(pick, state.pick) && !show ? null : pick;
  state.tab = state.pick ? 'one' : 'sum';
  mark(); panel();
}

const LEVEL = { component: 'components', file: 'files', symbol: 'symbols', 'component-edge': 'components' };
// Shows something on the map: at its own level, narrowing the view if it would not be there otherwise.
function go(pick) {
  const [kind, id] = pick;
  if (LEVEL[kind]) {
    const x = kind === 'component' ? comps.get(id) : kind === 'file' ? files.get(id) : kind === 'symbol' ? syms.get(id) : null;
    if (kind !== 'component-edge' && !x) return;
    if (x?.test) state.tests = true;
    if (x?.status === 'same') state.rest = true;
    if (state.level !== LEVEL[kind]) { state.level = LEVEL[kind]; state.focus = null; }
    state.pick = pick; state.tab = 'one';
    draw(true);
    if (kind !== 'component-edge' && !G.spot.has(id)) { state.focus = kind === 'symbol' ? ['file', x.file] : ['component', x.component]; draw(true); }
    if (kind !== 'component-edge') reveal(G.spot.get(id)); else fit();
    controls(); panel();
    if (matchMedia('(max-width: 860px)').matches) map.scrollIntoView({ block: 'start' });
  }
}
function dive(pick) {
  if (pick[0] === 'component') { state.level = 'files'; state.focus = pick; }
  else if (pick[0] === 'file') { state.level = 'symbols'; state.focus = pick; }
  else return;
  state.pick = pick; state.tab = 'one';
  refresh();
}
function refresh() { controls(); draw(); panel(); }

// -- the panel -----------------------------------------------------------------------------------------------------
const code = text => el('code', {}, text);
const ticks = text => text.split('`').map((t, i) => i % 2 ? code(t) : t);
const go2 = (pick, ...kids) => el('button', { class: 'link', onclick: () => go(pick) }, kids);
const blob = (side, path, line, end) => D.web && D[side].commit ? `${D.web}/blob/${D[side].commit}/${path.split('/').map(encodeURIComponent).join('/')}${line ? `#L${line}${end && end !== line ? `-L${end}` : ''}` : ''}` : null;
const inDiff = (file, side, line) => D.url && files.get(file)?.diff ? `${D.url}/files#diff-${files.get(file).diff}${line ? (side === 'base' ? 'L' : 'R') + line : ''}` : null;
const out = (href, text, cls) => href ? el('a', { href, target: '_blank', rel: 'noopener', class: cls }, text) : null;
const at = (side, path, line, cls = 'at') => out(blob(side, path, line), `${tail(path)}:${line}`, cls) || el('span', { class: 'dim' }, `${tail(path)}:${line}`);
const more = n => n > 0 ? el('p', { class: 'dim' }, `이 밖에 ${n}개가 더 있습니다.`) : null;

const meant = meaning([
  ...D.symbols.filter(s => s.kind !== 'file').map(s => ({ ...s, pick: ['symbol', s.id], full: [s.id, symName(s)], last: s.name })),
  ...D.files.map(f => ({ ...f, pick: ['file', f.id], full: [f.path], last: tail(f.path) })),
  ...D.components.map(c => ({ ...c, pick: ['component', c.id], full: [c.id] })),
]);
const say = explanations({
  el, ready: panel, later: f => requestAnimationFrame(f), send: m => parent.postMessage(m, '*'),
  link: text => { const pick = meant(text); return pick && !same(pick, state.pick) ? go2(pick, code(text)) : null; },
});

function summaryTab() {
  const c = D.summary.code, t = D.summary.test;
  const cell = n => el('td', { class: n ? '' : 'zero' }, n ? String(n) : '0');
  const parts = D.components.filter(x => !x.test), links = D.component_edges.filter(e => !e.test);
  const count = (list, s) => list.filter(x => x.status === s).length;
  const row = (name, n) => el('tr', {}, el('th', { scope: 'row' }, name), cell(n.added), cell(n.removed), cell((n.moved || 0) + (n.renamed || 0)), cell(n.modified), cell(n.body));
  const kinds = f => D.findings.filter(x => x.level === f);
  const show = f => el('details', { open: f.level === 'check' }, el('summary', {}, el('b', {}, f.title), ` ${f.count}`), el('p', { class: 'dim' }, f.why),
    el('ul', { class: 'list' }, f.items.map(i => el('li', {}, el('span', { class: 'grow' }, i.edge ? go2(['component-edge', D.component_edges.find(e => e.source === i.edge[0] && e.target === i.edge[1])], i.text) : target(i.node) ? go2(target(i.node), i.text) : i.text), i.path && at(i.side === 'old' ? 'base' : 'head', i.path, i.line)))), more(f.count - f.items.length));
  const tests = ['file', 'class', 'function'].map(k => t[k] && `${KIND[k]} ${Object.entries(t[k]).map(([s, n]) => `${n}개 ${s === 'body' ? '내용 변경' : WORD[s]}`).join(', ')}`).filter(Boolean);
  return [
    say.show('overview', ''),
    el('ul', { class: 'lead' }, D.headline.map(h => el('li', {}, ticks(h)))),
    el('table', {}, el('thead', {}, el('tr', {}, ['', '추가', '삭제', '이동', '변경', '내용만'].map(h => el('th', { scope: 'col' }, h)))), el('tbody', {},
      row('컴포넌트', { added: count(parts, 'added'), removed: count(parts, 'removed'), modified: parts.filter(x => x.status === 'modified' && x.structural).length, body: parts.filter(weak).length }),
      row('컴포넌트 의존', { added: count(links, 'added'), removed: count(links, 'removed'), modified: count(links, 'changed') }),
      row('파일', c.file || {}), row(TYPE, c.class || {}), row('함수', c.function || {}))),
    el('p', { class: 'dim' }, tests.length ? `테스트는 표에서 뺐습니다. ${tests.join(' · ')}` : '테스트의 변경은 없습니다.'),
    kinds('check').length ? [el('h3', {}, '먼저 확인할 점'), kinds('check').map(show)] : null,
    kinds('note').length ? [el('h3', {}, '참고할 점'), kinds('note').map(show)] : null,
    D.other_files.length ? [el('h3', {}, '지도에 없는 변경'), unread('구조를 읽지 않는 파일', D.other_files.filter(f => !f.partly)), unread('일부만 읽은 파일', D.other_files.filter(f => f.partly))] : null,
    el('h3', {}, '이 지도를 읽는 법'),
    el('p', { class: 'dim' }, `지도와 표는 코드를 실행하지 않고 읽어서 만들었고, AI가 추측한 내용은 없습니다.${say.offered() ? ' ‘설명 만들기’로 만든 글만 AI가 씁니다.' : ''} 어디를 부르는지 코드만으로 알 수 없는 호출은 그리지 않습니다. 변경 전은 ${D.base.name}에서 이 변경이 갈라져 나온 커밋(${D.base.commit.slice(0, 7)})입니다.`),
    D.components_beyond ? el('p', { class: 'dim' }, `이 변경과 멀리 떨어진 컴포넌트 ${D.components_beyond}개는 지도에서 뺐습니다.`) : null,
    D.notes.map(n => el('p', { class: 'dim' }, n)),
  ];
}
const unread = (name, files) => files.length ? el('details', {}, el('summary', {}, `${name} ${files.length}개`), el('ul', { class: 'list' }, files.slice(0, 200).map(f => el('li', {}, el('span', { class: 'grow mono' }, f.path), el('span', { class: 'dim' }, f.why || { A: '추가', D: '삭제', M: '변경', R: '이동' }[f.status]))))) : null;
const target = id => id && syms.has(id) ? ['symbol', id] : id && files.has(id) ? ['file', id] : null;

let find = '';
function listTab() {
  const box = el('input', { id: 'find', type: 'search', placeholder: '이름이나 경로로 찾기', 'aria-label': '이름이나 경로로 찾기', value: find });
  const holder = el('div');
  const fill = () => {
    const q = find.trim().toLowerCase();
    const list = D.files.filter(f => f.status !== 'same' && (state.tests || !f.test || q));
    const items = [];
    let left = 400;
    for (const f of list) {
      const inside = (inFile.get(f.id) || []).filter(s => s.status !== 'same');
      const hit = !q || f.path.toLowerCase().includes(q) || (f.old_path || '').toLowerCase().includes(q);
      const kids = inside.filter(s => hit || symName(s).toLowerCase().includes(q));
      if (!hit && !kids.length || left <= 0) continue;
      left -= 1 + kids.length;
      items.push(el('div', { class: 'fold' }, el('ul', { class: 'list' }, el('li', {}, tag(f), el('span', { class: 'grow' }, go2(['file', f.id], el('span', { class: 'dim' }, front(f.path)), el('b', {}, tail(f.path)))))),
        kids.length ? el('ul', { class: 'list' }, kids.map(s => el('li', {}, tag(s), el('span', { class: 'grow' }, go2(['symbol', s.id], code(symName(s))), el('span', { class: 'dim' }, ' ' + changeText(s)))))) : null));
    }
    holder.replaceChildren(...(items.length ? items : [el('p', { class: 'dim' }, q ? '맞는 이름이 없습니다.' : '구조를 읽는 파일 가운데 바뀐 것이 없습니다.')]), ...(left <= 0 ? [el('p', { class: 'dim' }, '너무 많아 여기까지만 보입니다. 이름으로 찾으면 나머지도 나옵니다.')] : []));
  };
  box.addEventListener('input', () => { find = box.value; fill(); });
  fill();
  return [box, holder];
}
const CHANGE = { moved: '다른 곳으로 옮김', renamed: '이름 변경', signature: '시그니처 변경', bases: '상위 타입 변경', marks: '데코레이터·수식어 변경', body: '내용 변경' };
const changeText = s => s.status === 'added' ? '추가' : s.status === 'removed' ? '삭제' : (s.changes || []).map(c => CHANGE[c]).join(', ') || WORD[s.status];

const wordsIn = text => text.match(/[\w$]+|\s+|[^\w\s]/g) || [];
function compared(a, b) {                                    // word by word, by the longest common run
  const x = wordsIn(a), y = wordsIn(b);
  if (x.length * y.length > 400000) return [[a], [b]];
  const t = Array.from({ length: x.length + 1 }, () => new Uint16Array(y.length + 1));
  for (let i = x.length - 1; i >= 0; i--) for (let j = y.length - 1; j >= 0; j--) t[i][j] = x[i] === y[j] ? t[i + 1][j + 1] + 1 : Math.max(t[i + 1][j], t[i][j + 1]);
  const p = [], q = [];
  let i = 0, j = 0;
  const push = (list, tagName, w) => { const last = list.at(-1); last && last[0] === tagName ? last[1] += w : list.push([tagName, w]); };
  while (i < x.length || j < y.length) {
    if (i < x.length && j < y.length && x[i] === y[j]) { push(p, '', x[i]); push(q, '', y[j]); i++; j++; }
    else if (j >= y.length || i < x.length && t[i + 1][j] >= t[i][j + 1]) push(p, 'del', x[i++]);
    else push(q, 'ins', y[j++]);
  }
  const show = list => list.map(([k, w]) => k ? el(k, {}, w) : w);
  return [show(p), show(q)];
}

function linkList(title, list, side) {                     // who uses this, or what this uses
  if (!list.length) return null;
  const order = { added: 0, removed: 1, changed: 2, same: 3 };
  const rows = [...list].sort((a, b) => order[a.status] - order[b.status]);
  return [el('h3', {}, `${title} ${list.length}`), el('ul', { class: 'list' }, rows.slice(0, 60).map(e => el('li', {}, tag(e), el('span', { class: 'grow' }, side(e))))), more(rows.length - 60)];
}
const facts = (...rows) => rows.filter(Boolean).map(r => el('p', { class: 'dim' }, r));

function componentPane(c) {
  const inside = D.files.filter(f => (f.component === c.id || f.old_component === c.id) && f.status !== 'same');
  const words = { added: '추가', removed: '삭제', moved: '안에서 이동', renamed: '이름 변경', moved_in: '들어옴', moved_out: '나감', modified: '변경', body: '내용만 변경' };
  const uses = D.component_edges.filter(e => e.source === c.id), used = D.component_edges.filter(e => e.target === c.id);
  const line = other => e => [el('button', { class: 'link', onclick: () => choose(['component-edge', e], true) }, part(e[other])), el('span', { class: 'dim' }, ` ${counts(e) || (e.moved ? '파일 이동에 따른 변화' : '')}`)];
  return [
    el('h2', {}, tag(c), ' ', part(c.id)),
    facts(`컴포넌트 · ${c.status === 'same' ? '바뀐 코드 없음' : c.status === 'added' ? '새로 생김' : c.status === 'removed' ? '없어짐' : c.structural ? '구조가 바뀜' : '내용만 바뀜'} · 파일 ${c.files.base}개 → ${c.files.head}개`, c.leading.length && [`많이 쓰이는 ${TYPE}: `, c.leading.map((n, i) => [i ? ', ' : '', code(n)])]),
    inside.length ? el('div', { class: 'acts' }, el('button', { onclick: () => dive(['component', c.id]) }, '이 안의 파일 보기'), el('button', { onclick: () => { state.level = 'symbols'; state.focus = ['component', c.id]; refresh(); } }, `${TYPE}·함수 보기`)) : null,
    c.status !== 'same' && say.show('component', c.id),
    ['file', 'class', 'function'].filter(k => c.counts[k]).map(k => el('p', {}, `${KIND[k]}: ${Object.entries(c.counts[k]).map(([s, n]) => `${words[s]} ${n}`).join(', ')}`)),
    linkList('쓰는 컴포넌트', uses, line('target')), linkList('이 컴포넌트를 쓰는 곳', used, line('source')),
    inside.length ? [el('h3', {}, `바뀐 파일 ${inside.length}`), el('ul', { class: 'list' }, inside.map(f => el('li', {}, tag(f), el('span', { class: 'grow' }, go2(['file', f.id], beyond(f.path, c.id) + tail(f.path)), f.old_path ? el('span', { class: 'dim' }, f.component === c.id ? ` 이전: ${f.old_path}` : ` 옮겨 감: ${f.path}`) : null))))] : null,
  ];
}

function filePane(f) {
  const inside = (inFile.get(f.id) || []).filter(s => s.status !== 'same');
  const uses = D.file_edges.filter(e => e.source === f.id), used = D.file_edges.filter(e => e.target === f.id);
  const line = other => e => [el('button', { class: 'link', onclick: () => choose(['file-edge', e], true) }, files.get(e[other]).path), el('span', { class: 'dim' }, ` ${counts(e)}`)];
  const loc = f.loc.base != null && f.loc.head != null ? (f.loc.base === f.loc.head ? `${f.loc.head}줄` : `${f.loc.base}줄 → ${f.loc.head}줄`) : `${f.loc.head ?? f.loc.base}줄`;
  const hidden = f.user_count - used.filter(e => e.head).length;
  return [
    el('h2', {}, tag(f), ' ', el('span', { class: 'dim' }, front(f.path)), tail(f.path)),
    facts(`파일 · ${f.status === 'same' ? '그대로' : weak(f) ? '내용만 바뀜' : WORD[f.status]} · ${loc}`, f.old_path && `이전 경로: ${f.old_path}`, f.doc),
    el('div', { class: 'acts' }, out(inDiff(f.id), 'PR에서 보기'), f.status !== 'added' && out(blob('base', f.old_path || f.path), '변경 전 코드'), f.status !== 'removed' && out(blob('head', f.path), '변경 후 코드'),
      inside.length ? el('button', { onclick: () => dive(['file', f.id]) }, `${TYPE}·함수 보기`) : null),
    f.status !== 'same' && say.show('file', f.id),
    inside.length ? [el('h3', {}, `바뀐 ${TYPE}·함수 ${inside.length}`), el('ul', { class: 'list' }, inside.map(s => el('li', {}, tag(s), el('span', { class: 'grow' }, go2(['symbol', s.id], code(symName(s))), el('span', { class: 'dim' }, ' ' + changeText(s))))))] : null,
    linkList('쓰는 파일', uses, line('target')), linkList('이 파일을 쓰는 곳', used, line('source')),
    hidden > 0 ? el('p', { class: 'dim' }, `지도에 없는 파일 ${hidden}개도 이 파일을 씁니다.`) : null,
  ];
}

function symbolPane(s) {
  if (s.kind === 'file') return [el('h2', {}, '파일의 최상위 코드'), facts(s.file)];
  const a = s.old, b = s.new, signs = x => (x.variants || [x.signature]).join('\n');
  const [p, q] = a && b ? compared([...(a.marks || []), signs(a)].join('\n'), [...(b.marks || []), signs(b)].join('\n')) : [[a && [...(a.marks || []), signs(a)].join('\n')], [b && [...(b.marks || []), signs(b)].join('\n')]];
  const differ = a && b && (signs(a) !== signs(b) || (a.marks || []).join() !== (b.marks || []).join());
  const bases = x => (x.bases || []).join(', ') || '없음';
  const uses = D.symbol_edges.filter(e => e.source === s.id), used = D.symbol_edges.filter(e => e.target === s.id && e.status !== 'same');
  const line = other => e => [go2(target(e[other]), code(nameOf(e[other]))), el('span', { class: 'dim' }, ` ${LINK[e.kind]}${e.inferred ? ', 타입으로 추정' : ''}`)];
  const inner = D.symbols.filter(m => m.parent === s.id && m.status !== 'same');
  const callers = s.callers || [];
  return [
    el('h2', {}, tag(s), ' ', code(symName(s))),
    facts(`${kindOf(s)} · ${s.status === 'same' ? '그대로' : changeText(s)}`, (b || a).path, s.changes?.includes('moved') && `이전 위치: ${s.old_file ? a.path : ''}${s.old_file && s.old_parent ? ' ' : ''}${s.old_parent ? nameOf(s.old_parent) : ''}`, s.doc),
    differ ? [el('div', { class: 'sign' }, p), el('div', { class: 'sign' }, q)] : el('div', { class: 'sign' }, b ? q : p),
    s.changes?.includes('bases') && signs(a) === signs(b) ? el('p', {}, '상위 타입: ', code(bases(a)), ' → ', code(bases(b))) : null,
    el('div', { class: 'acts' }, s.status !== 'same' ? out(inDiff(s.file, b ? 'head' : 'base', (b || a).line), 'PR에서 보기') : null, a ? out(blob('base', a.path, a.line, a.end), '변경 전 코드') : null, b ? out(blob('head', b.path, b.line, b.end), a ? '변경 후 코드' : '코드 보기') : null),
    s.status !== 'same' && say.show('symbol', s.id),
    inner.length ? [el('h3', {}, `바뀐 메서드 ${inner.length}`), el('ul', { class: 'list' }, inner.map(m => el('li', {}, tag(m), el('span', { class: 'grow' }, go2(['symbol', m.id], code(m.name)), el('span', { class: 'dim' }, ' ' + changeText(m))))))] : null,
    linkList('부르거나 물려받는 것', uses, line('target')),
    linkList('새로 이어지거나 끊긴 쪽', used, line('source')),
    callers.length ? [el('h3', {}, `지금 이것을 쓰는 곳 ${s.caller_count}`), el('ul', { class: 'list' }, callers.map(([id, n]) => el('li', {}, el('span', { class: 'grow' }, target(id) ? go2(target(id), code(nameOf(id))) : code(nameOf(id))), at('head', id.split('::')[0], n)))), more(s.caller_count - callers.length)] : null,
  ];
}

function edgePane(kind, e) {
  const single = kind === 'symbol-edge';
  const label = id => kind === 'component-edge' ? part(id) : kind === 'file-edge' ? files.get(id).path : nameOf(id);
  const to = id => kind === 'component-edge' ? ['component', id] : kind === 'file-edge' ? ['file', id] : target(id);
  const refs = (list, side, word) => list?.length ? [el('h3', {}, word), el('ul', { class: 'list' }, list.map(([k, a, b, line]) => el('li', {}, el('span', { class: 'grow' }, el('span', { class: 'dim' }, LINK[k] + ' '), ref(a), ' → ', ref(b)), line ? at(side, side === 'base' ? oldPath(a) : a.split('::')[0], line) : null)))] : null;
  const ref = id => target(id) ? go2(target(id), code(nameOf(id))) : code(nameOf(id));
  const what = { added: '새로 생긴 의존', removed: '없어진 의존', changed: '달라진 의존', same: '그대로인 의존' }[e.status];
  return [
    el('h2', {}, tag(e), ' ', single ? LINK[e.kind] : what),
    el('p', {}, go2(to(e.source), code(label(e.source)))), el('p', {}, '→ ', go2(to(e.target), code(label(e.target)))),
    single ? [facts(`${what}${e.inferred ? ' · 변수의 타입으로 추정한 연결' : ''}`), el('p', {}, at(e.status === 'removed' ? 'base' : 'head', e.status === 'removed' ? oldPath(e.source) : e.source.split('::')[0], e.line))]
      : facts(`이어 주는 코드: 변경 전 ${e.base}곳 → 변경 후 ${e.head}곳`, e.moved && '코드의 연결은 그대로이고, 파일이 다른 컴포넌트로 옮겨져서 생긴 변화입니다.'),
    refs(e.added, 'head', `새로 이어진 곳 ${e.plus}`), refs(e.removed, 'base', `끊긴 곳 ${e.minus}`),
    e.added && e.plus > e.added.length ? more(e.plus - e.added.length) : null, e.removed && e.minus > e.removed.length ? more(e.minus - e.removed.length) : null,
  ];
}
const oldPath = id => { const s = syms.get(id), f = files.get(id.split('::')[0].replace(/ \(이전\)$/, '')); return s?.old?.path || f?.old_path || id.split('::')[0].replace(/ \(이전\)$/, ''); };

let read = 0;                                                // how far down someone has read the summary, for when they come back
$('pane').addEventListener('scroll', () => { if (state.tab === 'sum') read = $('pane').scrollTop; });
function panel() {
  for (const b of document.querySelectorAll('.tabs button')) b.setAttribute('aria-selected', b.dataset.v === state.tab);
  const p = state.pick, pane = $('pane');
  const one = () => !p ? [el('p', { class: 'dim' }, '지도에서 상자나 화살표를 누르면 무엇이 어떻게 바뀌었는지 여기에 나옵니다. 상자를 두 번 누르면 그 안으로 들어갑니다.')]
    : p[0] === 'component' ? componentPane(comps.get(p[1]) || { id: p[1], status: 'same', files: { base: 0, head: 0 }, counts: {}, leading: [] }) : p[0] === 'file' ? filePane(files.get(p[1])) : p[0] === 'symbol' ? symbolPane(syms.get(p[1])) : edgePane(...p);
  pane.replaceChildren(...[(state.tab === 'sum' ? summaryTab : state.tab === 'all' ? listTab : one)()].flat(9).filter(Boolean));
  pane.setAttribute('aria-labelledby', 't-' + state.tab);
  pane.scrollTop = state.tab === 'sum' ? read : 0;
}

// -- controls ---------------------------------------------------------------------------------------------------------
function controls() {
  for (const id of ['level', 'mode']) for (const b of $(id).children) b.setAttribute('aria-pressed', b.dataset.v === state[id]);
  $('rest').checked = resting(); $('tests').checked = state.tests;
}
$('level').addEventListener('click', e => { const v = e.target.dataset.v; if (v) { state.level = v; if (state.focus?.[0] === 'file' && v !== 'symbols' || v === 'components') state.focus = null; refresh(); } });
$('mode').addEventListener('click', e => { const v = e.target.dataset.v; if (v) { state.mode = v; world.dataset.mode = v; controls(); mark(); } });
for (const id of ['rest', 'tests']) $(id).addEventListener('change', e => { state[id] = e.target.checked; refresh(); });
document.querySelector('.tabs').addEventListener('click', e => { const v = e.target.dataset.v; if (v) { state.tab = v; panel(); } });
$('in').addEventListener('click', () => zoom(1.3)); $('out').addEventListener('click', () => zoom(1 / 1.3)); $('fit').addEventListener('click', fit);
map.addEventListener('wheel', e => { e.preventDefault(); const r = map.getBoundingClientRect(); zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : e.deltaMode ? .05 : .0016)), e.clientX - r.left, e.clientY - r.top); }, { passive: false });

const touches = new Map();
let start = null;
map.addEventListener('pointerdown', e => {
  if (e.button || e.target.closest('.zoom, .where')) return;
  touches.set(e.pointerId, [e.clientX, e.clientY]);
  start = { x: e.clientX - view.x, y: e.clientY - view.y, sx: e.clientX, sy: e.clientY, far: false, blank: !e.target.closest('.box, .zname, .hit') };
});
addEventListener('pointermove', e => {
  if (!touches.has(e.pointerId)) return;
  const before = [...touches.values()];
  touches.set(e.pointerId, [e.clientX, e.clientY]);
  const now = [...touches.values()], r = map.getBoundingClientRect();
  if (now.length === 2) {
    const gap = t => Math.hypot(t[0][0] - t[1][0], t[0][1] - t[1][1]);
    zoom(gap(now) / Math.max(gap(before), 1), (now[0][0] + now[1][0]) / 2 - r.left, (now[0][1] + now[1][1]) / 2 - r.top);
    start.far = true;
  } else if (start) {
    if (Math.hypot(e.clientX - start.sx, e.clientY - start.sy) > 5) { start.far = true; map.classList.add('drag'); }
    if (start.far) { view.x = e.clientX - start.x; view.y = e.clientY - start.y; moved = true; place(); }
  }
});
for (const type of ['pointerup', 'pointercancel']) addEventListener(type, e => {
  if (!touches.delete(e.pointerId)) return;
  map.classList.remove('drag');
  if (start && !start.far && start.blank && type === 'pointerup' && state.pick) { state.pick = null; if (state.tab === 'one') state.tab = 'sum'; mark(); panel(); }
  if (touches.size) { const [x, y] = [...touches.values()][0]; start = { ...start, x: x - view.x, y: y - view.y }; }
});
map.addEventListener('click', e => { if (start?.far) { e.stopPropagation(); e.preventDefault(); } }, true);       // the end of a drag is not a choice
$('boxes').addEventListener('focusin', e => {
  if (!e.target.matches(':focus-visible')) return;
  const r = e.target.getBoundingClientRect(), m = map.getBoundingClientRect();
  if (r.left < m.left + 8 || r.right > m.right - 8 || r.top < m.top + 50 || r.bottom > m.bottom - 50) { view.x += m.left + m.width / 2 - (r.left + r.right) / 2; view.y += m.top + m.height / 2 - (r.top + r.bottom) / 2; moved = true; place(); }
});
map.addEventListener('scroll', () => { map.scrollLeft = map.scrollTop = 0; });                               // focus must not scroll the map away
addEventListener('keydown', e => { if (e.key === 'Escape' && state.pick) { state.pick = null; if (state.tab === 'one') state.tab = 'sum'; mark(); panel(); } });

// -- start ---------------------------------------------------------------------------------------------------------------
$('title').append(D.url ? el('a', { href: D.url, target: '_blank', rel: 'noopener' }, `${D.title} #${D.number}`) : D.title);
$('meta').append(...[D.repo && el('span', {}, D.repo), el('span', {}, '변경 전 ', code(D.base.commit.slice(0, 7)), D.base.name ? ` (${D.base.name})` : ''), el('span', {}, '변경 후 ', code(D.head.commit.slice(0, 7)), D.head.name ? ` (${D.head.name})` : ''), D.author && el('span', {}, `작성자 ${D.author}`)].filter(Boolean));
$('level').lastElementChild.textContent = `${TYPE}·함수`;
$('key').append(...['added', 'removed', 'moved', 'modified'].map(s => el('span', {}, icon(s), WORD[s])), el('span', {}, icon('modified', true), '내용만'), el('span', { class: 'way' }, '화살표: 쓰는 쪽 → 쓰이는 쪽'));
$('lines').querySelector('defs').append(...['same', 'added', 'removed', 'changed', 'move'].map(s => el('marker', { id: `m-${s}`, class: s, viewBox: '0 0 8 8', refX: 4, refY: 4, markerWidth: s === 'same' ? 7 : 9, markerHeight: s === 'same' ? 7 : 9, orient: 'auto', markerUnits: 'userSpaceOnUse' }, el('path', { d: 'M0 .6L7.4 4L0 7.4z' }))));

const parts = D.components.filter(c => !c.test && c.status !== 'same');
const shape = D.component_edges.some(e => !e.test && (e.status === 'added' || e.status === 'removed')) || parts.some(c => c.status !== 'modified');
const changedSymbols = D.symbols.filter(s => !s.test && s.status !== 'same').length;
// The most detailed level that can still be read at once, unless the change is about the big picture.
const readable = level => { state.level = level; return (level !== 'symbols' || changedSymbols) && scaleOf(graph()) >= READABLE; };
state.level = shape || parts.length > 3 ? 'components' : ['symbols', 'files'].find(readable) || 'components';
if (!parts.length && D.components.some(c => c.test && c.status !== 'same')) { state.tests = true; state.level = 'files'; }
refresh();
if (document.body.classList.contains('embedded') && parent !== window) {
  addEventListener('message', e => { if (e.source === parent) say.hear(e.data); });
  say.start();
}
new ResizeObserver(() => { if (!moved && G) fit(); }).observe(map);
}
