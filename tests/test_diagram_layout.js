// 結果ページ（templates/page.html）の、関係図と家系図の配置を確かめる。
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
  pick(/const CLASS_EDGE = \{[^\n]*\};/, 'CLASS_EDGE'),
  pick(/function layoutDiagram\([^)]*\) \{[\s\S]*?\n {2}\}\n/, 'layoutDiagram'),
].join('\n');
const { layoutRaw, CLASS_EDGE } = new Function(`${source}\nreturn { layoutRaw: layoutDiagram, CLASS_EDGE };`)();
const layoutDiagram = (dg, m, opts) => { const L = layoutRaw(dg, m, opts); if (L) L.dir = (opts && opts.direction) || 'LR'; return L; };

// 文字幅は 1 文字 7.5px とみなす（ブラウザの実測の代わり）
const measure = (text) => String(text).length * 7.5;
const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
const labelBox = (e) => ({ x: e.lx - e.tw / 2, y: e.ly - 9, w: e.tw, h: 16 });
const node = (id, label = id) => ({ id, label, kind: 'class', change: 'unchanged', file: '', note: '' });
const edge = (from, to, kind = 'calls', label = '') => ({ from, to, kind, label, change: 'unchanged' });

// 軸に平行な線分が、箱の内側を通るか（箱の縁に触れるだけなら通らないとみなす）
function segmentHitsBox([x1, y1], [x2, y2], n) {
  const e = 0.01;
  const [lx, hx, ly, hy] = [Math.min(x1, x2), Math.max(x1, x2), Math.min(y1, y2), Math.max(y1, y2)];
  return hx > n.x + e && lx < n.x + n.w - e && hy > n.y + e && ly < n.y + n.h - e;
}

// 直線（L）の長さが 0 か、曲線（C）の始まりと終わりの向きが決まらないか
function hasZeroLengthSegment(d) {
  const pt = (s) => s.split(',').map(Number);
  const same = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1]) < 0.01;
  let cur = null;
  for (const seg of d.match(/[MLCQ][^MLCQ]*/g)) {
    const pts = seg.slice(1).trim().split(/\s+/).map(pt);
    const end = pts[pts.length - 1];
    if (seg[0] === 'L' && same(cur, end)) return true;
    if (seg[0] === 'C' && (same(cur, pts[0]) || same(pts[1], end))) return true;
    cur = end;
  }
  return false;
}

function checkGeometry(L, name) {
  L.nodes.forEach((a, i) => L.nodes.forEach((b, j) => {
    assert.ok(i >= j || !overlap(a, b), `${name}: 箱 ${a.id} と ${b.id} が重なる`);
  }));
  for (const n of L.nodes) {
    assert.ok(n.x >= 0 && n.y >= 0 && n.x + n.w <= L.width && n.y + n.h <= L.height, `${name}: 箱 ${n.id} が描画範囲からはみ出す`);
  }
  for (const e of L.edges) {
    // 外側を回る辺の折れ線は、両端の箱以外のどの箱にもかからない（出入りの部分も含めて、すべての区間を調べる）
    if (e.route !== 'next') {
      for (let k = 1; k < e.points.length; k++) {
        for (const n of L.nodes) {
          if (n.id === e.from || n.id === e.to) continue;
          assert.ok(!segmentHitsBox(e.points[k - 1], e.points[k], n), `${name}: 外側を回る辺 ${e.from}→${e.to} が箱 ${n.id} にかかる`);
        }
      }
    }
    // 長さ 0 の線分があると、ブラウザが矢印の向きを取り違える（矢印は線の向きで決まる）
    assert.ok(!hasZeroLengthSegment(e.d), `${name}: 辺 ${e.from}→${e.to} に長さ 0 の線分がある: ${e.d}`);
    assert.ok(!/NaN|Infinity/.test(e.d), `${name}: 辺 ${e.from}→${e.to} の座標が数値でない`);
    if (e.text) {
      const b = labelBox(e);
      assert.ok(b.x >= 0 && b.y >= 0 && b.x + b.w <= L.width && b.y + b.h <= L.height, `${name}: 辺 ${e.from}→${e.to} のラベルが描画範囲からはみ出す`);
      for (const n of L.nodes) assert.ok(!overlap(b, n), `${name}: 辺 ${e.from}→${e.to} のラベルが箱 ${n.id} に重なる`);
    }
  }
  const labels = L.edges.filter((e) => e.text);
  labels.forEach((a, i) => labels.forEach((b, j) => {
    assert.ok(i >= j || !overlap(labelBox(a), labelBox(b)), `${name}: ラベル「${a.text}」と「${b.text}」が重なる`);
  }));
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
  // 上を回る線（折れ線の 3 つ目の点が外側）は、すべての箱より上を通る
  const yy = skip.points[2][1];
  assert.ok(L.nodes.every((n) => yy < n.y), '列を飛ばす辺が箱の上を回っていない');
});

test('閉路は 1 本だけ左へ戻る辺にして、下を回す', () => {
  const L = layoutDiagram({ nodes: [node('a'), node('b'), node('c')], edges: [edge('a', 'b'), edge('b', 'c'), edge('c', 'a')] }, measure);
  checkGeometry(L, '閉路');
  const backs = L.edges.filter((e) => e.route === 'back');
  assert.strictEqual(backs.length, 1);
  const yy = backs[0].points[2][1];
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

// ---- 家系図（上から下）。ページは「子 → 親」の辺を「親 → 子」にして渡す ----
const TB = { direction: 'TB', labels: CLASS_EDGE };
const tree = (nodes, childToParent) => layoutDiagram({ nodes, edges: childToParent.map(([c, p, kind = 'inherits']) => edge(p, c, kind)) }, measure, TB);

test('家系図は親が上、子が下に並び、兄弟は横に並ぶ', () => {
  const L = tree([node('base', 'ApplicationRecord'), node('user', 'User'), node('admin', 'AdminUser'), node('guest', 'GuestUser')],
    [['user', 'base'], ['admin', 'user'], ['guest', 'user']]);
  checkGeometry(L, '家系図');
  const at = Object.fromEntries(L.nodes.map((n) => [n.id, n]));
  assert.ok(at.base.y < at.user.y && at.user.y < at.admin.y, '親が子より上にない');
  assert.strictEqual(at.admin.y, at.guest.y, '兄弟が同じ高さにない');
  assert.ok(L.edges.filter((e) => e.kind === 'inherits').every((e) => !e.text), '継承の辺に文字が付いている');
});

test('家系図で層を飛ばす取り込みは、間の箱の横を回す', () => {
  const L = tree([node('base', 'ApplicationRecord'), node('user', 'User'), node('admin', 'AdminUser'), node('m', 'Auditable')],
    [['user', 'base'], ['admin', 'user'], ['m', 'base', 'includes'], ['admin', 'm', 'includes'], ['admin', 'base', 'includes']]);
  checkGeometry(L, '家系図の飛ばす辺');
  const skip = L.edges.find((e) => e.route === 'over');
  assert.ok(skip, '層を飛ばす辺が無い');
  assert.strictEqual(skip.text, 'include');
  for (const n of L.nodes) assert.ok(!overlap(labelBox(skip), n), `ラベルが箱 ${n.id} に重なる`);
});

test('上から下の図で外側を回る辺が複数あっても、ラベルは一列にそろって描画範囲に収まる', () => {
  // a → b → c → d の連鎖に、a → c（2 本。ラベルが同じ位置に来る）・a → d・b → d の飛ばす辺を足す
  const L = layoutDiagram({
    nodes: ['a', 'b', 'c', 'd'].map((id) => node(id)),
    edges: [edge('a', 'b'), edge('b', 'c'), edge('c', 'd'),
      edge('a', 'c', 'writes', 'success/failed'), edge('a', 'c', 'calls', 'execute'), edge('a', 'd', 'calls', 'finish!'), edge('b', 'd', 'calls', 'execute')],
  }, measure, { direction: 'TB' });
  checkGeometry(L, '外側を回る辺が複数');
  const rights = L.edges.filter((e) => e.route === 'over').map((e) => e.lx + e.tw / 2);
  assert.strictEqual(rights.length, 4);
  assert.ok(rights.every((r) => Math.abs(r - rights[0]) < 0.001), `ラベルの右端がそろっていない: ${rights}`);
  const boxes = L.edges.filter((e) => e.text).map(labelBox);
  boxes.forEach((a, i) => boxes.forEach((b, j) => assert.ok(i >= j || !overlap(a, b), 'ラベルどうしが重なる')));
});

test('家系図のランダムなグラフ 300 件で、重なり・はみ出し・数値の崩れが無い', () => {
  let seed = 7;
  const rand = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  for (let t = 0; t < 300; t++) {
    const n = 1 + rand(14);
    const nodes = Array.from({ length: n }, (_, i) => node(`n${i}`, `Klass${i}`.repeat(1 + (i % 3))));
    const pairs = Array.from({ length: rand(18) }, () => [`n${rand(n)}`, `n${rand(n)}`, ['inherits', 'includes'][rand(2)]]);
    checkGeometry(tree(nodes, pairs), `家系図ランダム ${t}`);
  }
});

test('家系図: 典型的な Rails の継承で、include の線が基底クラスの箱を突き抜けない', () => {
  // AdminUser < User < ApplicationRecord で、AdminUser が Auditable を include する。
  // Auditable と ApplicationRecord が同じ層に並ぶので、横から外側へ出す線だと ApplicationRecord の箱を突き抜けていた
  const L = tree([node('ar', 'ApplicationRecord'), node('user', 'User'), node('admin', 'AdminUser'), node('aud', 'Auditable')],
    [['user', 'ar'], ['admin', 'user'], ['admin', 'aud', 'includes']]);
  checkGeometry(L, '典型的な Rails の継承');
});

test('上から下の関係図で、1 つの箱から呼ぶ辺のラベル（長いメソッド名）が重ならない', () => {
  const L = layoutDiagram({
    nodes: [node('c', 'UsersController'), node('a', 'User'), node('b', 'WelcomeMailer')],
    edges: [edge('c', 'a', 'calls', 'create_with_profile!'), edge('c', 'b', 'calls', 'deliver_welcome_mail')],
  }, measure, { direction: 'TB' });
  checkGeometry(L, '縦向きの関係図');
});

test('上から下の関係図のランダム 500 件（長いメソッド名を混ぜる）で、重なり・はみ出し・数値の崩れが無い', () => {
  let seed = 11;
  const rand = (n) => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed % n; };
  const names = ['execute', 'perform_all_later', 'create_with_profile!', 'deliver_welcome_mail', 'retries_exhausted', ''];
  for (let t = 0; t < 500; t++) {
    const n = 1 + rand(12);
    const nodes = Array.from({ length: n }, (_, i) => node(`n${i}`, `Node${i}`.repeat(1 + (i % 3))));
    const edges = Array.from({ length: rand(20) }, () => edge(`n${rand(n)}`, `n${rand(n)}`, ['calls', 'writes'][rand(2)], names[rand(names.length)]));
    checkGeometry(layoutDiagram({ nodes, edges }, measure, { direction: 'TB' }), `縦向きランダム ${t}`);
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
