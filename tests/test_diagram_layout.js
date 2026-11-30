// 結果ページ（templates/page.html）の、関係図の配置を確かめる。
// 配置の関数はページの中にあるので、テンプレートから切り出して node で動かす。
//   node tests/test_diagram_layout.js
'use strict';

const fs = require('fs');
const path = require('path');
const assert = require('assert');

const page = fs.readFileSync(path.join(__dirname, '..', 'templates', 'page.html'), 'utf8');
const pick = (re, what) => {
  const m = page.match(re);
  if (!m) throw new Error(`templates/page.html に ${what} が見つかりません`);
  return m[0];
};
const source = [
  pick(/const DIAGRAM_KIND = \{[^\n]*\};/, 'DIAGRAM_KIND'),
  pick(/const DIAGRAM_EDGE = \{[^\n]*\};/, 'DIAGRAM_EDGE'),
  pick(/function layoutDiagram\(diagram, measure\) \{[\s\S]*?\n {2}\}\n/, 'layoutDiagram'),
].join('\n');
const layoutDiagram = new Function(`${source}\nreturn layoutDiagram;`)();

// 文字幅は 1 文字 7.5px とみなす（ブラウザの実測の代わり）
const measure = (text) => String(text).length * 7.5;
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const labelBox = (e) => ({ x: e.lx - e.tw / 2, y: e.ly - 9, w: e.tw, h: 16 });
const node = (id, label = id) => ({ id, label, kind: 'class', change: 'unchanged', file: '', note: '' });
const edge = (from, to, kind = 'calls', label = '') => ({ from, to, kind, label, change: 'unchanged' });

function checkGeometry(L, name) {
  L.nodes.forEach((a, i) => L.nodes.forEach((b, j) => {
    assert.ok(i >= j || !overlap(a, b), `${name}: 箱 ${a.id} と ${b.id} が重なる`);
  }));
  for (const n of L.nodes) {
    assert.ok(n.x >= 0 && n.y >= 0 && n.x + n.w <= L.width && n.y + n.h <= L.height, `${name}: 箱 ${n.id} が描画範囲からはみ出す`);
  }
  for (const e of L.edges) {
    assert.ok(!/NaN|Infinity/.test(e.d), `${name}: 辺 ${e.from}→${e.to} の座標が数値でない`);
    if (e.text) {
      const b = labelBox(e);
      assert.ok(b.y >= 0 && b.y + b.h <= L.height, `${name}: 辺 ${e.from}→${e.to} のラベルが描画範囲からはみ出す`);
    }
  }
}

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test('空なら null を返す', () => {
  assert.strictEqual(layoutDiagram({ nodes: [], edges: [] }, measure), null);
  assert.strictEqual(layoutDiagram(null, measure), null);
});

test('存在しない箱への辺・自分への辺・重複した id は捨てる', () => {
  const L = layoutDiagram({ nodes: [node('a'), node('b'), node('a', 'dup')], edges: [edge('a', 'b'), edge('x', 'a'), edge('a', 'a')] }, measure);
  assert.deepStrictEqual(L.nodes.map((n) => n.label), ['a', 'b']);
  assert.strictEqual(L.edges.length, 1);
});

test('呼び出す側が左、呼ばれる側が右に並ぶ', () => {
  const L = layoutDiagram({
    nodes: [node('c', 'UsersController'), node('s', 'CreateUser'), node('u', 'User'), node('b', 'ApplicationRecord')],
    edges: [edge('c', 's'), edge('s', 'u'), edge('u', 'b', 'inherits')],
  }, measure);
  const x = Object.fromEntries(L.nodes.map((n) => [n.id, n.x]));
  assert.ok(x.c < x.s && x.s < x.u && x.u < x.b);
  checkGeometry(L, '連鎖');
});

test('列を飛ばす辺は、間の箱と線に重ならない（Controller → Service → Model と Controller → Model）', () => {
  const L = layoutDiagram({
    nodes: [node('c', 'UsersController'), node('s', 'CreateUser'), node('m', 'User')],
    edges: [edge('c', 's', 'calls', 'execute'), edge('s', 'm', 'calls', 'create!'), edge('c', 'm', 'uses')],
  }, measure);
  checkGeometry(L, '列を飛ばす辺');
  const skip = L.edges.find((e) => e.from === 'c' && e.to === 'm');
  assert.strictEqual(skip.route, 'over');
  for (const n of L.nodes) assert.ok(!overlap(labelBox(skip), n), `ラベル「${skip.text}」が箱 ${n.id} に重なる`);
  const others = L.edges.filter((e) => e !== skip).map((e) => e.d);
  assert.ok(!others.includes(skip.d), '列を飛ばす辺が、ほかの辺と同じ線になる');
  // 上を回る線は、すべての箱より上を通る
  const yy = Number(skip.d.split(' ')[1].split(',')[1]);
  assert.ok(L.nodes.every((n) => yy < n.y), '列を飛ばす辺が箱の上を回っていない');
});

test('閉路は 1 本だけ左へ戻る辺にして、下を回す', () => {
  const L = layoutDiagram({ nodes: [node('a'), node('b'), node('c')], edges: [edge('a', 'b'), edge('b', 'c'), edge('c', 'a')] }, measure);
  checkGeometry(L, '閉路');
  const backs = L.edges.filter((e) => e.route === 'back');
  assert.strictEqual(backs.length, 1);
  const yy = Number(backs[0].d.split(' ')[1].split(',')[1]);
  assert.ok(L.nodes.every((n) => yy > n.y + n.h), '戻る辺が箱の下を回っていない');
});

test('長い名前は箱に収まるように切る', () => {
  const long = 'Admin::CompanySettings::UsersController::NotificationPreferencesController';
  const L = layoutDiagram({ nodes: [node('a', long)], edges: [] }, measure);
  const n = L.nodes[0];
  assert.ok(n.label.endsWith('…'));
  assert.ok(measure(n.label) <= n.w - 24, `ラベル（${measure(n.label)}px）が箱の内側（${n.w - 24}px）に収まらない`);
});

test('ランダムなグラフ 500 件で、重なり・はみ出し・数値の崩れが無い', () => {
  let seed = 42;
  const rand = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  for (let t = 0; t < 500; t++) {
    const n = 1 + rand(12);
    const nodes = Array.from({ length: n }, (_, i) => node(`n${i}`, `Node${i}`.repeat(1 + (i % 4))));
    const edges = Array.from({ length: rand(20) }, () => edge(`n${rand(n)}`, `n${rand(n)}`, 'calls', rand(2) ? 'label' : ''));
    checkGeometry(layoutDiagram({ nodes, edges }, measure), `ランダム ${t}`);
  }
});

let failed = 0;
for (const [name, fn] of tests) {
  try {
    fn();
    console.log(`ok  ${name}`);
  } catch (e) {
    failed++;
    console.log(`NG  ${name}\n    ${e.message}`);
  }
}
console.log(failed ? `${failed} 件失敗` : `${tests.length} 件すべて成功`);
process.exitCode = failed ? 1 : 0;
