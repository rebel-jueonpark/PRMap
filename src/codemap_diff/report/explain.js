// What an LLM says about the change. This page has no network: it asks the page around it, if there is one that can.
//   to that page:  { codemap: 'explain', kind, target, how }, where how is look (is there one already?), write or again
//   from it:       { codemap: 'explanation', kind, target, status, text, problem, model, since, written, unknown, left_out }
//                  with a status of none, waiting, thinking, writing, done or failed
// The text can hold anything. It only ever becomes text nodes in the few plain elements below.
// There is no test of this file here: whoever has such a page can test the two together.
function explanations({ el, link, send, ready, later }) {
  const told = new Map();                                    // 'kind\ntarget' -> the last answer about it
  const asked = new Set();
  const BUSY = { waiting: '코드를 읽는 중', thinking: '생각하는 중', writing: '쓰는 중' };
  let place = null, due = false, folded = false;             // place: where the one that is on the screen is shown

  function ask(kind, target, how) {
    asked.add(`${kind}\n${target}`);
    send({ codemap: 'explain', kind, target, how });
  }
  function hear(m) {
    if (m?.codemap !== 'explanation') return;
    const first = !told.size;
    told.set(`${m.kind}\n${m.target}`, m);
    if (first) ready();
    if (place?.kind !== m.kind || place.target !== m.target || due) return;
    due = true;                                              // a text that is being written comes in many small steps
    later(() => { due = false; fill(place); });
  }
  function show(kind, target) {
    place = { kind, target, node: el('section', {}) };
    if (told.size && !asked.has(`${kind}\n${target}`)) ask(kind, target, 'look');
    fill(place);
    return place.node;
  }

  function fill({ kind, target, node }) {
    const a = told.get(`${kind}\n${target}`);
    const button = (how, cls, label, hint) => el('button', { class: cls, onclick: () => ask(kind, target, how), 'aria-label': hint, title: hint }, label);
    if (!a) return node.replaceChildren();
    if (a.status === 'none') return node.replaceChildren(button('write', 'tell', '설명 만들기'));
    const unknown = new Set(a.unknown), busy = BUSY[a.status];
    node.replaceChildren(...[
      a.text && el('details', { class: 'told', open: !folded, ontoggle: e => { folded = !e.target.open; } }, el('summary', {}, '설명'), prose(a.text, unknown),
        a.status === 'done' && el('p', { class: 'dim' }, unknown.size > 0 && '줄을 그은 이름은 이 PR의 코드에서 찾지 못했습니다. ', a.left_out > 0 && `변경이 커서 파일 ${a.left_out}개는 내용을 읽지 않고 썼습니다. `,
          el('span', { title: a.written }, `${a.model}, ${a.since} 작성. 틀릴 수 있으니 코드와 함께 확인하세요. `), button('again', 'link', '다시 만들기', '설명 다시 만들기'))),
      busy && el('p', { class: 'dim', role: 'status' }, busy, el('span', { class: 'dots' }), !a.text && ' 1분쯤 걸릴 수 있습니다. 그동안 다른 곳을 봐도 계속 만들어집니다.'),
      a.status === 'failed' && el('p', { class: 'trouble', role: 'alert' }, `${a.problem} `, button('write', 'link', '다시 시도')),
    ].filter(Boolean));
  }

  // The part of Markdown that explanations use: headings, paragraphs, lists, code, **bold** and `names`.
  function prose(text, unknown) {
    const out = [], lists = [];                              // lists: those that the next item may belong to, from the outside in
    let last = null, block = null;                           // last: the paragraph or item that the next line goes on with
    const words = line => {
      const all = [];
      let bold = null;
      for (const t of line.split(/(`[^`]+`|\*\*)/)) {
        if (t === '**') { if (bold) all.push(el('b', {}, bold)); bold = bold ? null : []; }
        else (bold || all).push(/^`[^`]+`$/.test(t) ? name(t.slice(1, -1), unknown) : t);
      }
      return bold ? [...all, el('b', {}, bold)] : all;       // not closed yet: it is still being written
    };
    for (const line of text.split('\n')) {
      const [, heading] = /^#+\s+(.*)/.exec(line) || [];
      const [, indent, sign, item] = /^(\s*)([-*+]|\d+[.)])\s+(.*)/.exec(line) || [];
      if (/^\s*```/.test(line)) { block = block ? null : el('pre', {}); if (block) out.push(block); last = null; }
      else if (block) block.append(line + '\n');
      else if (!line.trim() || /^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) last = null;
      else if (heading) { out.push(el('h3', {}, words(heading))); last = null; lists.length = 0; }
      else if (item) {
        while (lists.length && lists.at(-1).indent > indent.length) lists.pop();
        if (!lists.length || lists.at(-1).indent < indent.length) {
          const node = el(/\d/.test(sign) ? 'ol' : 'ul', {});
          if (lists.length) lists.at(-1).item.append(node); else out.push(node);
          lists.push({ indent: indent.length, node });
        }
        last = lists.at(-1).item = el('li', {}, words(item));
        lists.at(-1).node.append(last);
      }
      else if (last) last.append(' ', ...words(line.trim()));
      else { out.push(last = el('p', {}, words(line.trim()))); lists.length = 0; }
    }
    return out;
  }
  const name = (text, unknown) => unknown.has(text) ? el('code', { class: 'unknown', title: '이 PR의 코드에서 찾지 못한 이름입니다' }, text) : link(text) || el('code', {}, text);

  return { start: () => ask('overview', '', 'look'), hear, show, offered: () => told.size > 0 };
}

// What a name in such a text means on the map, or null if that is not clear. A place has the full names that lead to it
// and the last part of them. What changes and is still there comes first, and the definition of a class before its parts.
function meaning(places) {
  const named = [new Map(), new Map()];
  const add = (map, name, place) => name && (map.get(name) || map.set(name, []).get(name)).push(place);
  for (const p of places) { for (const n of p.full) add(named[0], n, p); add(named[1], p.last, p); }
  const rank = p => (p.status === 'removed' || p.form === 'part' ? 4 : p.status === 'same' ? 2 : 0) + (p.test ? 1 : 0);
  return text => {
    const name = text.replace(/\(.*\)$/s, '').replace(/<.*>$/s, '').replace(/\/$/, '').replaceAll('::', '.');
    const found = named[0].get(text) || named[0].get(name) || named[1].get(name) || [];
    const best = Math.min(...found.map(rank)), those = found.filter(p => rank(p) === best);
    return those.length === 1 ? those[0].pick : null;
  };
}
