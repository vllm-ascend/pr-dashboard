/* vllm-ascend PR 评审看板。页面只负责展示：口径、状态和统计都由采集器算好，
   这里读取 data/summary.json 和 data/prs.json。 */
(function () {
  'use strict';

  var HOUR = 3600000, DAY = 8640000;
  var REPO = 'https://github.com/vllm-project/vllm-ascend';
  var BOARD = 'https://github.com/wangxiyuan/vllm-ascend-pr-dashboard';
  var ACTIONS_URL = BOARD + '/actions';
  // 连续两个采集周期都没有新数据才提示可能过期：每轮要跑十几分钟，定时任务本身也可能被 GitHub 延迟，偶尔漏一轮不算异常
  var STALE_AFTER_CYCLES = 3;
  var SLOW_AFTER_MS = 15000;

  var STATES = {
    first_review: { label: '待首审', g: 'owner', who: '改动文件的 owner' },
    reviewed: { label: '已审未批', g: 'owner', who: '改动文件的 owner' },
    author: { label: '待作者修改', g: 'author', who: '作者' },
    ci_trigger: { label: '待触发 CI', g: 'ci', who: 'maintainer' },
    ci_running: { label: 'CI 进行中', g: 'ci', who: '无' },
    ci_failed: { label: 'CI 未过', g: 'fail', who: '作者或 maintainer' },
    ready: { label: '待合并', g: 'ok', who: 'maintainer' }
  };
  var ORDER = ['first_review', 'reviewed', 'author', 'ci_trigger', 'ci_running', 'ci_failed', 'ready'];
  var REVIEW_SIDE = { first_review: 1, reviewed: 1, author: 1 };
  var TOK = { owner: 'warn', author: 'fg-disabled', ci: 'info', fail: 'danger', ok: 'success' };
  var REASON = { owner: '等 owner 批', owner_sole: '等 owner 批（唯一 owner）', recheck: '等重看', requested: '被点名未响应' };
  var AGE_BUCKETS = ['0–3 天', '3–7 天', '7–14 天', '14–30 天', '30–60 天', '60–90 天'];
  var SIZE_BUCKETS = ['<100 行', '100–500 行', '500–2000 行', '>2000 行'];
  var ASSOC_LABEL = { MEMBER: '成员', COLLABORATOR: '协作者', CONTRIBUTOR: '贡献者', NONE: '外部' };
  var ASSOC_ORDER = ['MEMBER', 'COLLABORATOR', 'CONTRIBUTOR', 'NONE'];
  var WINDOWS = [7, 30, 90];
  var TAB_TITLES = { overview: '', queue: 'PR 队列', codeowners: 'Codeowner', maintainers: 'Maintainer' };
  var TABS = ['overview', 'queue', 'codeowners', 'maintainers'];

  // ===== 数据 =====
  var MODE = 'loading', LOAD_ERROR = '';
  var NOW = 0, PRS = [], SUM = null, NAME = {}, OSTAT = {}, MAINTAINERS = [], AREAS = [];

  function fetchJson(url) {
    return fetch(url, { cache: 'no-cache' }).then(function (r) {
      if (!r.ok) throw new Error(url + ' 请求失败（HTTP ' + r.status + '）');
      return r.json();
    });
  }
  function apply(summary, prs) {
    SUM = summary; PRS = prs; NOW = Date.parse(summary.generatedAt);
    NAME = {}; OSTAT = {}; MAINTAINERS = []; AREAS = summary.areas || [];
    (summary.people.owners || []).forEach(function (o) { NAME[o.login] = o.name; OSTAT[o.login] = o; });
    (summary.people.maintainers || []).forEach(function (m) { NAME[m.login] = m.name; MAINTAINERS.push(m.login); });
    Object.keys(summary.people.pending || {}).forEach(function (l) { if (!NAME[l]) NAME[l] = l; });
  }
  function load() {
    MODE = 'loading'; LOAD_ERROR = ''; render();
    Promise.all([fetchJson('data/summary.json'), fetchJson('data/prs.json')]).then(function (r) {
      apply(r[0], r[1]); MODE = 'ready'; render();
    }, function (err) {
      MODE = 'error'; LOAD_ERROR = err && err.message ? err.message : String(err); render();
    });
  }
  // 账号在数据里一律是小写，网址和输入框里可以随便写大小写
  function key(login) { return String(login || '').toLowerCase(); }
  function nameOf(login) { var k = key(login); return NAME[k] || (k ? login : ''); }
  function reasons(pr, login) { return (pr.pending && pr.pending[key(login)]) || []; }
  var NO_PENDING = { total: 0, owner: 0, sole: 0, recheck: 0, requested: 0, oldest: 0 };
  function pendingOf(login) { return (SUM.people.pending || {})[key(login)] || NO_PENDING; }

  // ===== 展示辅助 =====
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function fmt(n) { return n.toLocaleString('en-US'); }
  function pct(a, b) { return b ? Math.round(a / b * 100) : 0; }
  function dur(h) { return h === null || h === undefined ? '<span class="dash">—</span>' : h < 48 ? Math.round(h) + ' 小时' : (h / 24).toFixed(1) + ' 天'; }
  function days(d) { return d + ' 天'; }
  function dot(g) { return '<i class="dot" data-g="' + g + '"></i>'; }
  function stChip(s) { return '<span class="st">' + dot(STATES[s].g) + STATES[s].label + '</span>'; }
  function prUrl(pr, suffix) { return REPO + '/pull/' + pr.n + (suffix || ''); }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  // 页面上的时间都是北京时间
  function stamp(ms) { var d = new Date(ms + 8 * HOUR); return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) + ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()); }
  function monthDay(ms) { var d = new Date(ms + 8 * HOUR); return (d.getUTCMonth() + 1) + '/' + d.getUTCDate(); }
  function agoText(ms) { var h = Math.max(1, Math.round(ms / HOUR)); return h < 48 ? h + ' 小时前' : Math.round(h / 24) + ' 天前'; }
  function stateCounts() { var c = {}; ORDER.forEach(function (s) { c[s] = 0; }); PRS.forEach(function (p) { c[p.state]++; }); return c; }
  function ageBucket(d) { return d < 3 ? AGE_BUCKETS[0] : d < 7 ? AGE_BUCKETS[1] : d < 14 ? AGE_BUCKETS[2] : d < 30 ? AGE_BUCKETS[3] : d < 60 ? AGE_BUCKETS[4] : AGE_BUCKETS[5]; }
  function sizeBucket(pr) { var n = pr.add + pr.del; return n < 100 ? SIZE_BUCKETS[0] : n < 500 ? SIZE_BUCKETS[1] : n < 2000 ? SIZE_BUCKETS[2] : SIZE_BUCKETS[3]; }
  function areaOwners(area) {
    var hit = AREAS.filter(function (a) { return a.area === area; })[0];
    return hit ? hit.owners.map(function (o) { return NAME[o] || o; }) : [];
  }
  function areaStats() {
    var m = {};
    PRS.forEach(function (pr) {
      pr.areas.forEach(function (a) {
        var st = m[a] || (m[a] = { area: a, n: 0, wait: 0, oldest: 0 });
        st.n++;
        if (pr.state === 'first_review' || pr.state === 'reviewed') { st.wait++; st.oldest = Math.max(st.oldest, pr.ageDays); }
      });
    });
    return Object.keys(m).map(function (k) { return m[k]; }).sort(function (a, b) { return b.wait - a.wait || b.n - a.n; });
  }

  // ===== 路由：标签页和筛选条件都在网址里 =====
  var slowTimer = null, pendingFocus = null, expanded = {}, keepBars = false;
  var viewEls = {};
  function parseHash() {
    var h = location.hash.replace(/^#\/?/, ''), parts = h.split('?'), tab = TABS.indexOf(parts[0]) >= 0 ? parts[0] : 'overview', params = {};
    new URLSearchParams(parts[1] || '').forEach(function (v, k) { params[k] = v; });
    return { tab: tab, params: params };
  }
  function hrefFor(tab, params) {
    var keys = Object.keys(params).filter(function (k) { return params[k] !== '' && params[k] !== null && params[k] !== undefined; });
    var qs = keys.map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(params[k]); }).join('&');
    return '#/' + tab + (qs ? '?' + qs : '');
  }
  function q(tab, params) { return esc(hrefFor(tab, params)); }
  function go(tab, params, replace) {
    var h = hrefFor(tab, params);
    if (replace) { history.replaceState(null, '', h); render(); }
    else if (location.hash === h) render();
    else location.hash = h;
  }
  function metaText() {
    if (MODE !== 'ready') return '正在加载看板数据…';
    return '数据生成于 ' + stamp(NOW) + '（UTC+8），每 ' + SUM.cadenceHours + ' 小时更新一次' + (SUM.complete ? '' : '，本次采集不完整');
  }
  function banner() {
    var out = '', age = Date.now() - NOW, limit = STALE_AFTER_CYCLES * SUM.cadenceHours * HOUR;
    if (age > limit) out += '<div class="banner" role="status" data-od-id="stale-banner">' + dot('fail') + '<span><b>数据可能已经过期。</b>生成于 ' + agoText(age) + '，正常每 ' + SUM.cadenceHours + ' 小时更新一次。</span><a href="' + ACTIONS_URL + '">查看采集运行记录</a></div>';
    if (!SUM.complete) out += '<div class="banner" role="status" data-od-id="partial-banner">' + dot('warn') + '<span><b>这次采集不完整。</b>' + esc((SUM.notes || []).join(' ')) + '</span><a href="' + ACTIONS_URL + '">查看采集运行记录</a></div>';
    return out;
  }
  function render() {
    var r = parseHash(), p = r.params;
    clearTimeout(slowTimer);
    TABS.forEach(function (t) {
      viewEls[t].hidden = t !== r.tab;
      document.querySelector('[data-tab="' + t + '"]').setAttribute('aria-current', t === r.tab ? 'page' : 'false');
    });
    document.title = (TAB_TITLES[r.tab] ? TAB_TITLES[r.tab] + ' · ' : '') + 'vllm-ascend PR 评审看板';
    document.getElementById('meta').textContent = metaText();
    document.getElementById('banner').innerHTML = MODE === 'ready' ? banner() : '';
    var el = viewEls[r.tab].querySelector('.content');
    if (MODE === 'error') el.innerHTML = errorBox();
    else if (MODE === 'loading') { el.innerHTML = skeletonFor(r.tab); startSlow(); }
    else if (!PRS.length && r.tab === 'overview') el.innerHTML = noDataBox();
    else if (r.tab === 'overview') renderOverview(el);
    else if (r.tab === 'queue') renderQueue(el, p, keepBars);
    else if (r.tab === 'codeowners') renderCodeowners(el, p, keepBars);
    else renderMaintainers(el, p, keepBars);
    keepBars = false;
    if (p.at && r.tab === 'overview') { var sec = document.getElementById('overview-' + p.at); if (sec) { sec.scrollIntoView(); sec.focus({ preventScroll: true }); } }
    if (pendingFocus) { var t = document.querySelector(pendingFocus); pendingFocus = null; if (t) t.focus(); }
  }
  function startSlow() {
    slowTimer = setTimeout(function () {
      var n = document.getElementById('slow');
      if (n) n.textContent = '加载时间比预期长。GitHub Pages 偶尔响应慢，可以稍后再试。';
    }, SLOW_AFTER_MS);
  }

  // ===== 概览 =====
  function block(id, title, body) { return '<section class="block" id="' + id + '" tabindex="-1" data-od-id="' + id + '"><h3>' + title + '</h3>' + body + '</section>'; }
  var JUMPS = [['scope', '统计范围'], ['state', '卡在哪一环'], ['flow', '每周流量'], ['dist', '分布'], ['areas', '积压最多的区域']];
  function jumpList() { return '<nav class="jump" aria-label="概览页的区块" data-od-id="overview-jump"><span>本页：</span>' + JUMPS.map(function (j) { return '<a href="' + q('overview', { at: j[0] }) + '">' + j[1] + '</a>'; }).join('') + '</nav>'; }
  function barList(items) {
    var max = Math.max.apply(null, items.map(function (it) { return it.n; })) || 1;
    return '<ul class="bars">' + items.map(function (it) {
      var inner = '<span class="lb">' + esc(it.label) + '</span><span class="bar"><i style="width:' + (it.n / max * 100).toFixed(1) + '%"></i></span><span class="n num">' + fmt(it.n) + '</span>';
      return '<li>' + (it.href ? '<a href="' + esc(it.href) + '">' + inner + '</a>' : inner) + '</li>';
    }).join('') + '</ul>';
  }
  function scopeHtml() {
    var s = SUM.scope, total = s.open, segs = [['draft', 'draft 草稿'], ['old', '创建超过 3 个月'], ['conflict', '有合并冲突']];
    return '<div class="scope"><div class="scope-hero"><span class="v num">' + fmt(s.counted) + '</span><span class="k">个 PR 计入统计</span></div><div>' +
      '<div class="scope-bar" role="img" aria-label="' + fmt(total) + ' 个 open PR 里，draft ' + fmt(s.draft) + ' 个、创建超过 3 个月 ' + fmt(s.old) + ' 个、有合并冲突 ' + fmt(s.conflict) + ' 个被剔除，剩下 ' + fmt(s.counted) + ' 个计入统计">' +
      segs.map(function (x) { return '<span class="ex" style="width:' + (s[x[0]] / total * 100).toFixed(2) + '%"></span>'; }).join('') +
      '<span class="in" style="width:' + (s.counted / total * 100).toFixed(2) + '%"></span></div>' +
      '<ul class="scope-legend"><li><i class="sw total"></i>open 共 <b class="num">' + fmt(total) + '</b></li>' +
      segs.map(function (x) { return '<li><i class="sw ex"></i>' + x[1] + ' <b class="num">' + fmt(s[x[0]]) + '</b></li>'; }).join('') +
      '<li><i class="sw in"></i>计入统计 <b class="num">' + fmt(s.counted) + '</b></li></ul>' +
      '<p class="note">有没有冲突按 GitHub 的 mergeable 状态判断。' + (s.unknown ? '另有 ' + fmt(s.unknown) + ' 个 PR 的合并状态还没算出来，下次更新时归入。' : '') + '</p></div></div>';
  }
  function ageHtml() {
    var items = AGE_BUCKETS.map(function (b) {
      return { label: b, n: PRS.filter(function (p) { return (p.state === 'first_review' || p.state === 'reviewed') && ageBucket(p.ageDays) === b; }).length, href: hrefFor('queue', { state: 'waiting', age: b }) };
    });
    return '<div data-od-id="overview-age"><p class="sub-h">等 owner 审的 PR 已经开了多久</p>' + barList(items) + '<p class="note">点一行看对应的 PR。</p></div>';
  }
  function statesHtml() {
    var c = stateCounts(), t = PRS.length, waiting = c.first_review + c.reviewed;
    var bar = '<div class="state-bar" role="img" aria-label="计入的 ' + t + ' 个 PR 按状态分布：' + ORDER.map(function (s) { return STATES[s].label + ' ' + c[s] + ' 个'; }).join('，') + '">' +
      ORDER.map(function (s) { return '<span style="width:' + (c[s] / t * 100).toFixed(2) + '%;background:var(--' + TOK[STATES[s].g] + ')"></span>'; }).join('') + '</div>';
    var leg = '<ul class="legend">' + ORDER.map(function (s) {
      return '<li><a href="' + q('queue', { state: s }) + '">' + dot(STATES[s].g) + '<span>' + STATES[s].label + '</span><span class="n num">' + fmt(c[s]) + '</span><span class="p num">' + pct(c[s], t) + '%</span></a></li>';
    }).join('') + '</ul>';
    return '<div class="cols"><div data-od-id="overview-states"><p class="sub-h">七个状态，共 ' + fmt(t) + ' 个。球在 owner 手上的 ' + fmt(waiting) + ' 个，占 ' + pct(waiting, t) + '%。点一项看对应的 PR。</p>' + bar + leg + '</div>' + ageHtml() + '</div>';
  }
  function flowHtml(W) {
    var flow = SUM.flow, n = flow.length, H = 220, L = 36, B = 24, top = 8, gw = (W - L - 8) / n, bw = Math.max(5, Math.min(16, (gw - 8) / 3));
    var topVal = 1; flow.forEach(function (w) { topVal = Math.max(topVal, w.created, w.merged, w.closed); });
    var step = topVal <= 400 ? 100 : topVal <= 1000 ? 200 : topVal <= 2000 ? 500 : 1000, max = Math.ceil(topVal / step) * step, ticks = [], v;
    for (v = 0; v <= max; v += step) ticks.push(v);
    function y(x) { return H - B - (x / max) * (H - B - top); }
    var s = '<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="近 13 周每周新开、合并、关闭未合并的 PR 数。最近一周新开 ' + fmt(flow[n - 1].created) + ' 个，合并 ' + fmt(flow[n - 1].merged) + ' 个，关闭未合并 ' + fmt(flow[n - 1].closed) + ' 个。">';
    ticks.forEach(function (x) {
      s += '<line x1="' + L + '" x2="' + (W - 8) + '" y1="' + y(x).toFixed(1) + '" y2="' + y(x).toFixed(1) + '" stroke="var(--border)"/><text x="' + (L - 6) + '" y="' + (y(x) + 4).toFixed(1) + '" text-anchor="end" font-size="12" fill="var(--fg-3)">' + fmt(x) + '</text>';
    });
    flow.forEach(function (w, i) {
      var x0 = L + i * gw + (gw - bw * 3 - 4) / 2, cx = L + i * gw + gw / 2, label = monthDay(Date.parse(w.d)) + ' 这一周';
      s += '<rect x="' + x0.toFixed(1) + '" y="' + y(w.created).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.created)).toFixed(1) + '" fill="var(--fg)"><title>' + label + ' 新开 ' + fmt(w.created) + '</title></rect>';
      s += '<rect x="' + (x0 + bw + 2).toFixed(1) + '" y="' + y(w.merged).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.merged)).toFixed(1) + '" fill="var(--success)"><title>' + label + ' 合并 ' + fmt(w.merged) + '</title></rect>';
      s += '<rect x="' + (x0 + bw * 2 + 4).toFixed(1) + '" y="' + y(w.closed).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.closed)).toFixed(1) + '" fill="var(--fg-disabled)"><title>' + label + ' 关闭未合并 ' + fmt(w.closed) + '</title></rect>';
      if (i % 2 === 0) s += '<text x="' + cx.toFixed(1) + '" y="' + (H - 6) + '" text-anchor="middle" font-size="12" fill="var(--fg-3)">' + monthDay(Date.parse(w.d)) + '</text>';
    });
    var tc = 0, tm = 0, tcl = 0;
    flow.forEach(function (w) { tc += w.created; tm += w.merged; tcl += w.closed; });
    return '<div class="chart">' + s + '</svg></div><ul class="key"><li><i style="background:var(--fg)"></i>新开</li><li><i style="background:var(--success)"></i>合并</li><li><i style="background:var(--fg-disabled)"></i>关闭但未合并</li></ul>' +
      '<p class="note">近 13 周新开 ' + fmt(tc) + ' 个，合并 ' + fmt(tm) + ' 个，关闭未合并 ' + fmt(tcl) + ' 个。新开比关闭多 ' + fmt(tc - tm - tcl) + ' 个，这就是积压增长的速度。一周从周一开始算，最近一周还没过完。</p>';
  }
  function distHtml() {
    var as = ASSOC_ORDER.map(function (k) { return { label: ASSOC_LABEL[k], n: PRS.filter(function (p) { return p.assoc === k; }).length, href: hrefFor('queue', { assoc: k }) }; });
    var sz = SIZE_BUCKETS.map(function (b) { return { label: b, n: PRS.filter(function (p) { return sizeBucket(p) === b; }).length }; });
    var ci = [{ label: '带 CI 标签', n: PRS.filter(function (p) { return !!p.ciLabel; }).length, href: hrefFor('queue', { label: 'ci' }) }, { label: '没有 CI 标签', n: PRS.filter(function (p) { return !p.ciLabel; }).length, href: hrefFor('queue', { label: 'none' }) }];
    return '<div class="cols-3"><div data-od-id="dist-author"><p class="sub-h">作者类型</p>' + barList(as) + '<p class="note">外部 = GitHub 的 author_association 为 NONE，首次贡献。</p></div>' +
      '<div data-od-id="dist-size"><p class="sub-h">改动规模（增删行数）</p>' + barList(sz) + '</div>' +
      '<div data-od-id="dist-ci"><p class="sub-h">有没有 maintainer 打的 CI 标签</p>' + barList(ci) + '<p class="note">ci-run、ready-precise、main2main、ready-a5 中任一个。打标签表示 maintainer 已经看过这个 PR。</p></div></div>';
  }
  function areasHtml() {
    var rows = areaStats().slice(0, 15);
    if (!rows.length) return '<p class="note">还没有计入的 PR。</p>';
    return '<div class="tbl-wrap"><table><thead><tr><th scope="col">区域</th><th scope="col">owner</th><th class="n" scope="col">计入</th><th class="n" scope="col">等 owner 审</th><th class="n" scope="col">其中最老</th></tr></thead><tbody>' +
      rows.map(function (r) {
        var os = areaOwners(r.area);
        var chips = os.slice(0, 4).map(function (o) { return '<a class="chip" href="' + q('queue', { area: r.area, pending: o }) + '">@' + esc(o) + '</a>'; }).join('') + (os.length > 4 ? '<span class="more">+' + (os.length - 4) + '</span>' : '');
        return '<tr><td><a href="' + q('queue', { area: r.area }) + '">' + esc(r.area) + '</a></td><td><div class="owners nowrap">' + chips + '</div></td><td class="n">' + fmt(r.n) + '</td><td class="n">' + fmt(r.wait) + '</td><td class="n">' + days(r.oldest) + '</td></tr>';
      }).join('') + '</tbody></table></div><p class="note">区域取自 CODEOWNERS 的分区注释。点区域名看该区域的全部 PR，点账号看等那个人处理的 PR。</p>';
  }
  function renderOverview(el) {
    el.innerHTML = '<p class="lede">只统计 open、非 draft、无合并冲突、创建不超过 ' + SUM.windowDays + ' 天的 PR。其余 PR 的去向见第一栏。</p>' + jumpList() +
      block('overview-scope', '统计范围', scopeHtml()) +
      block('overview-state', '卡在哪一环', statesHtml()) +
      block('overview-flow', '每周流量', flowHtml(Math.max(320, el.clientWidth))) +
      block('overview-dist', '分布', distHtml()) +
      block('overview-areas', '积压最多的 15 个区域', areasHtml());
  }

  // ===== PR 队列 =====
  var PER = 50;
  var DEFAULT_DIR = { wait: 'desc', size: 'asc', number: 'asc', pending: 'desc', oldest: 'desc', rules: 'desc', ratio: 'desc', resp: 'asc', requested: 'desc', reviews: 'desc', ap: 'desc', cr: 'desc', sub: 'desc', inline: 'desc', merges: 'desc' };
  function queueFilters(p) {
    return { state: p.state || '', area: p.area || '', pending: p.pending || '', assoc: p.assoc || '', label: p.label || '', age: p.age || '', q: (p.q || '').toLowerCase(), sort: p.sort || 'wait', dir: p.dir || DEFAULT_DIR[p.sort || 'wait'], page: Math.max(1, parseInt(p.page, 10) || 1) };
  }
  function filterQueue(f) {
    var who = key(f.pending);
    return PRS.filter(function (pr) {
      if (f.state === 'waiting') { if (pr.state !== 'first_review' && pr.state !== 'reviewed') return false; }
      else if (f.state && pr.state !== f.state) return false;
      if (f.area && pr.areas.indexOf(f.area) < 0) return false;
      if (who && reasons(pr, who).length === 0) return false;
      if (f.assoc && pr.assoc !== f.assoc) return false;
      if (f.label === 'ci') { if (!pr.ciLabel) return false; }
      else if (f.label === 'none') { if (pr.ciLabel) return false; }
      else if (f.label && pr.labels.indexOf(f.label) < 0) return false;
      if (f.age && ageBucket(pr.ageDays) !== f.age) return false;
      if (f.q) { if (('#' + pr.n + ' ' + pr.title.toLowerCase() + ' ' + (pr.author || '') + ' ' + nameOf(pr.author) + ' ').indexOf(f.q) < 0) return false; }
      return true;
    });
  }
  function sortQueue(list, f) {
    var get = { wait: function (p) { return p.ageDays; }, size: function (p) { return p.add + p.del; }, number: function (p) { return p.n; } }[f.sort];
    var dir = f.dir === 'asc' ? 1 : -1;
    return list.slice().sort(function (a, b) { return (get(a) - get(b)) * dir || a.n - b.n; });
  }
  function opt(v, label, cur) { return '<option value="' + esc(v) + '"' + (v === cur ? ' selected' : '') + '>' + esc(label) + '</option>'; }
  function sel(id, label, name, inner) { return '<div class="field"><label for="' + id + '">' + label + '</label><select id="' + id + '" data-f="' + name + '">' + inner + '</select></div>'; }
  function filterBar(f) {
    var st = opt('', '全部状态', f.state) + opt('waiting', '等 owner 审（两项合计）', f.state) + ORDER.map(function (s) { return opt(s, STATES[s].label, f.state); }).join('');
    var areas = areaStats().map(function (a) { return a.area; });
    if (f.area && areas.indexOf(f.area) < 0) areas.push(f.area);
    var ar = opt('', '全部区域', f.area) + areas.map(function (a) { return opt(a, a, f.area); }).join('');
    var as = opt('', '全部作者类型', f.assoc) + ASSOC_ORDER.map(function (k) { return opt(k, ASSOC_LABEL[k], f.assoc); }).join('');
    var labels = SUM.labels || [];
    if (f.label && f.label !== 'ci' && f.label !== 'none' && labels.indexOf(f.label) < 0) labels = labels.concat(f.label);
    var lb = opt('', '全部标签', f.label) + opt('ci', '带 CI 标签', f.label) + opt('none', '没有 CI 标签', f.label) + labels.map(function (k) { return opt(k, k, f.label); }).join('');
    var ag = opt('', '全部年龄', f.age) + AGE_BUCKETS.map(function (b) { return opt(b, b, f.age); }).join('');
    var people = Object.keys(NAME).sort();
    return '<div class="filters" data-od-id="queue-filters">' + sel('f-state', '状态', 'state', st) + sel('f-area', '区域', 'area', ar) +
      '<div class="field"><label for="f-pending">待处理人</label><input id="f-pending" list="people" data-f="pending" autocomplete="off" spellcheck="false" placeholder="输入 GitHub 账号" value="' + esc(f.pending) + '"><datalist id="people">' + people.map(function (l) { return '<option value="' + esc(NAME[l]) + '"></option>'; }).join('') + '</datalist></div>' +
      sel('f-assoc', '作者类型', 'assoc', as) + sel('f-label', '标签', 'label', lb) + sel('f-age', '年龄', 'age', ag) +
      '<div class="field"><label for="f-q">搜索</label><input id="f-q" type="search" data-f="q" placeholder="PR 号、标题、作者" value="' + esc(f.q) + '"></div>' +
      '<button type="button" class="btn" data-act="copy">复制当前筛选链接</button><button type="button" class="btn" data-act="clear">清除筛选</button></div>';
  }
  function describeFilters(f) {
    var parts = [];
    if (f.state) parts.push('状态 = ' + (f.state === 'waiting' ? '等 owner 审' : STATES[f.state].label));
    if (f.area) parts.push('区域 = ' + f.area);
    if (f.pending) parts.push('待处理人 = @' + f.pending);
    if (f.assoc) parts.push('作者类型 = ' + ASSOC_LABEL[f.assoc]);
    if (f.label) parts.push('标签 = ' + (f.label === 'ci' ? '带 CI 标签' : f.label === 'none' ? '没有 CI 标签' : f.label));
    if (f.age) parts.push('年龄 = ' + f.age);
    if (f.q) parts.push('搜索“' + f.q + '”');
    return parts;
  }
  function thSort(key, label, f, cls) {
    var active = f.sort === key ? (f.dir === 'asc' ? 'ascending' : 'descending') : '';
    return '<th scope="col"' + (cls ? ' class="' + cls + '"' : '') + (active ? ' aria-sort="' + active + '"' : '') + '><button type="button" class="sb" data-act="sort" data-key="' + key + '">' + label +
      (active ? '<svg viewBox="0 0 8 12" aria-hidden="true"><path d="' + (active === 'descending' ? 'M0 2h8L4 10z' : 'M4 2l4 8H0z') + '" fill="currentColor"/></svg>' : '') + '</button></th>';
  }
  function sizeCell(pr) { return '<td class="n"><div class="cell2"><b>+' + fmt(pr.add) + ' −' + fmt(pr.del) + '</b><span class="sub">' + pr.nf + ' 个文件</span></div></td>'; }
  function authorCell(pr) {
    return '<td>' + (pr.author ? '<span class="mono author" title="' + esc(pr.author) + '">' + esc(nameOf(pr.author)) + '</span>' : '<span class="dash">已注销账号</span>') + '<br><span class="tag" title="author_association: ' + pr.assoc + '">' + (ASSOC_LABEL[pr.assoc] || pr.assoc) + '</span></td>';
  }
  function ciCell(pr) {
    var t, tip = pr.ciWhy || '';
    if (!pr.ci) t = ['', '未运行'];
    else if (pr.ci === 'SUCCESS') t = ['ok', '通过'];
    else if (pr.ci === 'IN_PROGRESS') t = ['ci', '进行中'];
    else if (pr.ci === 'NEEDS_LABEL') t = ['ci', 'E2E 未跑'];
    else t = ['fail', pr.ci === 'CANCELLED' ? '已取消' : pr.ci === 'TIMED_OUT' ? '超时' : '未通过'];
    // 球还在 owner 或作者手上时，红的 ci-gate 多半只是因为没人批，不代表测试失败
    if (REVIEW_SIDE[pr.state] && t[0] === 'fail') tip = tip ? tip + '。当前先卡在 review：owner 没批齐时 ci-gate 一定是红的，不代表测试失败' : 'owner 没批齐时 ci-gate 一定是红的，不代表测试失败';
    return '<td' + (tip ? ' title="' + esc(tip) + '"' : '') + '><div class="ci"><span class="st">' + dot(t[0]) + t[1] + '</span>' + (pr.ciLabel ? '<span class="mono">' + esc(pr.ciLabel) + '</span>' : '') + '</div></td>';
  }
  function ownerChips(pr, limit) {
    var rank = { none: 0, seen: 1, ok: 2 };
    var os = pr.owners.slice().sort(function (a, b) { return rank[pr.ost[a].st] - rank[pr.ost[b].st] || pr.ost[b].waiting - pr.ost[a].waiting; });
    var shown = os.slice(0, limit), rest = os.length - shown.length;
    return '<div class="owners">' + shown.map(function (o) {
      var s = pr.ost[o], tip = s.st === 'ok' ? '已批准' : s.st === 'seen' ? '审过，但名下文件还没批' : '没有响应';
      var sole = s.st !== 'ok' && pr.groups.some(function (g) { return g.st !== 'ok' && g.owners.length === 1 && g.owners[0] === o; });
      return '<a class="chip ' + s.st + (sole ? ' sole' : '') + '" href="' + q('queue', { pending: nameOf(o) }) + '" title="' + tip + '。点一下只看等他处理的 PR">@<span>' + esc(nameOf(o)) + '</span><i class="g"></i></a>';
    }).join('') + (rest > 0 ? '<button type="button" class="chip expand" data-act="more" aria-label="展开其余 ' + rest + ' 个 owner">+' + rest + '</button>' : '') + '</div>';
  }
  function prCell(pr) {
    return '<td class="sticky-col"><div class="pr"><span class="no">#' + pr.n + '</span><span class="t"><a href="' + prUrl(pr) + '" target="_blank" rel="noopener">' + esc(pr.title) + '</a></span><a class="fl" href="' + prUrl(pr, '/files') + '" target="_blank" rel="noopener">Files</a></div></td>';
  }
  function normalHead(f) {
    return '<thead><tr><th class="sticky-col" scope="col">PR</th><th scope="col">作者</th>' + thSort('wait', '已开', f, 'n') + '<th scope="col">状态</th><th scope="col">该谁审</th><th scope="col">ci-gate</th>' + thSort('size', '改动', f, 'n') + '</tr></thead>';
  }
  function normalRow(pr) {
    return '<tr data-pr="' + pr.n + '">' + prCell(pr) + authorCell(pr) + '<td class="n">' + days(pr.ageDays) + (pr.sinceReview ? '<br><span class="sub">作者有新提交</span>' : '') + '</td><td>' + stChip(pr.state) +
      (pr.hints && pr.hints.length ? '<br><span class="sub">' + esc(pr.hints.join('，')) + '</span>' : '') + '</td>' +
      '<td>' + (pr.owners.length ? ownerChips(pr, expanded[pr.n] ? 99 : 6) : '<span class="dash">没有要批准的 owner</span>') + '</td>' + ciCell(pr) + sizeCell(pr) + '</tr>';
  }
  function shortPath(p) { return p.split('/').slice(-2).join('/'); }
  function reasonCell(pr, login) {
    var who = key(login), mine = pr.reviews.filter(function (x) { return x.who === who; }), last = mine.length ? mine[mine.length - 1].state : '';
    return '<td><div class="reason">' + reasons(pr, who).map(function (k) {
      var t = REASON[k];
      if (k === 'recheck') t += '，上次' + (last === 'APPROVED' ? '批准' : last === 'CHANGES_REQUESTED' ? '要求修改' : '仅评论');
      if (k === 'owner' || k === 'owner_sole') t += '，' + pr.groups.filter(function (g) { return g.st !== 'ok' && g.owners.indexOf(who) >= 0; }).reduce(function (s, g) { return s + g.paths.length; }, 0) + ' 个文件';
      return '<span class="st">' + dot(k === 'requested' ? 'ci' : 'owner') + esc(t) + '</span>';
    }).join('') + '</div></td>';
  }
  function fileCell(pr, login) {
    var who = key(login);
    var paths = [].concat.apply([], pr.groups.filter(function (g) { return g.owners.indexOf(who) >= 0; }).sort(function (a, b) { return (a.st === 'ok') - (b.st === 'ok'); }).map(function (g) { return g.paths; }));
    return '<td><div class="files">' + paths.slice(0, 3).map(function (p) { return '<span class="mono" title="' + esc(p) + '">' + esc(shortPath(p)) + '</span>'; }).join('') + (paths.length > 3 ? '<span class="sub">+' + (paths.length - 3) + ' 个</span>' : '') + '</div></td>';
  }
  function pendRow(pr, login) {
    var r = reasons(pr, login);
    var w = (r.indexOf('owner') >= 0 || r.indexOf('owner_sole') >= 0 || r.indexOf('requested') >= 0) ? pr.ageDays : pr.pushDays;
    return '<tr data-pr="' + pr.n + '">' + prCell(pr) + reasonCell(pr, login) + '<td class="n">' + days(w) + '</td><td>' + stChip(pr.state) + '</td>' + fileCell(pr, login) + authorCell(pr) + ciCell(pr) + sizeCell(pr) + '</tr>';
  }
  function pendingSummary(login, c) {
    var who = key(login), isM = MAINTAINERS.indexOf(who) >= 0, isO = !!OSTAT[who], bits = [];
    if (!isM && !isO) return '<p class="result" data-od-id="queue-summary">@' + esc(nameOf(login)) + ' 既不是 CODEOWNERS owner，也不在 Committers 名单里，没有等他处理的 PR。</p>';
    if (c.owner) bits.push('等 owner 批 ' + c.owner + (c.sole ? ' 个，其中只有他能批 ' + c.sole + ' 个' : ' 个') + '，最老 ' + c.oldest + ' 天');
    if (c.recheck) bits.push('等重看 ' + c.recheck + ' 个');
    if (c.requested) bits.push('被点名未响应 ' + c.requested + ' 个');
    return '<p class="result" data-od-id="queue-summary"><b>@' + esc(nameOf(login)) + '</b><span>' + (isO ? 'codeowner' : '') + (isO && isM ? '，' : '') + (isM ? 'maintainer' : '') + '</span><span>' + (bits.length ? '等他处理：' + bits.join('；') : '没有等他处理的 PR') + '</span></p>' +
      '<p class="note">等 owner 批 = 他名下的文件还没人批；等重看 = 他审过，作者之后又推了新提交；被点名未响应 = 有人请求他 review，他还没审。点标题进 PR，点 Files 直接到 diff。</p>';
  }
  function pager(f, total, pages) {
    function btn(pg, label, cur, dis) { return '<button type="button" class="btn" data-act="page" data-page="' + pg + '"' + (cur ? ' aria-current="page"' : '') + (dis ? ' disabled' : '') + '>' + label + '</button>'; }
    var nums = [], out = '', prev = 0;
    [1, f.page - 1, f.page, f.page + 1, pages].forEach(function (n) { if (n >= 1 && n <= pages && nums.indexOf(n) < 0) nums.push(n); });
    nums.sort(function (a, b) { return a - b; }).forEach(function (n) { if (n - prev > 1) out += '<span class="dash">…</span>'; out += btn(n, n, n === f.page); prev = n; });
    return '<nav class="pager" aria-label="分页">' + btn(f.page - 1, '上一页', false, f.page <= 1) + '<div class="pages">' + out + '</div>' + btn(f.page + 1, '下一页', false, f.page >= pages) + '<span>第 ' + f.page + ' / ' + pages + ' 页，每页 ' + PER + ' 条</span></nav>';
  }
  function paint(el, id, bar, html, keepBar) {
    var host = keepBar && el.querySelector('#' + id);
    if (host) { host.innerHTML = html; return; }
    el.innerHTML = bar + '<div id="' + id + '">' + html + '</div>';
  }
  function renderQueue(el, p, keepBar) {
    if (!PRS.length) { el.innerHTML = noDataBox(); return; }
    var f = queueFilters(p), list = sortQueue(filterQueue(f), f), total = list.length, pages = Math.max(1, Math.ceil(total / PER));
    if (f.page > pages) f.page = pages;
    var rows = list.slice((f.page - 1) * PER, f.page * PER), pend = f.pending ? pendingOf(f.pending) : null;
    var html = (f.pending ? pendingSummary(f.pending, pend) : '') +
      '<p class="result"><span>' + (total ? '共 ' + fmt(total) + ' 个 PR' + (total > PER ? '，第 ' + fmt((f.page - 1) * PER + 1) + ' 到 ' + fmt(Math.min(f.page * PER, total)) + ' 个' : '') : '共 0 个 PR') + '</span><span class="status" role="status" id="copy-status"></span></p>';
    if (!total) {
      html += emptyBox('没有符合条件的 PR', '当前筛选：' + (describeFilters(f).join('，') || '无') + '。放宽一两个条件，或者清除全部筛选。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button><a class="btn" href="#/overview">回到概览</a>');
    } else {
      html += '<div class="tbl-wrap" data-od-id="queue-table"><table>' + (pend ? '<thead><tr>' + thSort('number', 'PR', f, 'sticky-col') + '<th scope="col">原因</th>' + thSort('wait', '已等', f, 'n') + '<th scope="col">状态</th><th scope="col">名下文件</th><th scope="col">作者</th><th scope="col">ci-gate</th>' + thSort('size', '改动', f, 'n') + '</tr></thead>' : normalHead(f)) +
        '<tbody>' + rows.map(function (pr) { return pend ? pendRow(pr, f.pending) : normalRow(pr); }).join('') + '</tbody></table></div>' + pager(f, total, pages);
    }
    paint(el, 'q-body', '<p class="lede">计入统计的全部 PR。筛选条件会写进网址，可以把自己那一档存成书签。点 PR 行里的账号，可以只看等那个人处理的 PR。</p>' + filterBar(f), html, keepBar);
  }

  // ===== Codeowner 与 Maintainer 两张人表 =====
  function personCell(login, isM, isO) {
    var tags = [];
    if (isM !== null) tags.push(isM ? '<span class="tag blue">maintainer</span>' : '<span class="tag">不是 maintainer</span>');
    if (isO !== null) tags.push(isO ? '<span class="tag blue">codeowner</span>' : '<span class="tag">不是 codeowner</span>');
    return '<td class="sticky-col"><div class="person"><a href="' + q('queue', { pending: nameOf(login) }) + '" title="只看等 @' + esc(nameOf(login)) + ' 处理的 PR">@' + esc(nameOf(login)) + '</a><div class="roles">' + tags.join('') + '</div></div></td>';
  }
  function ratioCell(a, b) {
    return b ? '<td class="n"><div class="ratio"><span class="bar"><i style="width:' + pct(a, b) + '%"></i></span><span>' + pct(a, b) + '%</span></div></td>' : '<td class="n"><span class="dash">—</span></td>';
  }
  function bySort(f, val) {
    var dir = f.dir === 'asc' ? 1 : -1;
    return function (a, b) {
      var va = val(a, f.sort), vb = val(b, f.sort);
      if (va === null || va === undefined) va = -1;
      if (vb === null || vb === undefined) vb = -1;
      return (va - vb) * dir || a.login.localeCompare(b.login);
    };
  }
  function spark(wk) {
    var W = 104, H = 24, max = Math.max.apply(null, wk) || 1;
    var pts = wk.map(function (v, i) { return (i * W / 12).toFixed(1) + ',' + (H - 2 - v / max * (H - 4)).toFixed(1); }).join(' ');
    var text = '近 13 周每周 ' + Math.min.apply(null, wk) + ' 到 ' + max + ' 个';
    return '<svg viewBox="0 0 ' + W + ' ' + H + '" aria-hidden="true"><polyline points="' + pts + '" fill="none" stroke="var(--fg)" stroke-width="1.5" stroke-linejoin="round"/></svg><span class="sr-only">' + text + '</span>';
  }
  function subCounts(c, kind) {
    var sub = [];
    if (c.owner) sub.push(c.owner + ' 个等批');
    if (c.recheck) sub.push(c.recheck + ' 个等重看');
    if (kind && c.requested) sub.push(c.requested + ' 个被点名');
    return sub;
  }
  function renderCodeowners(el, p, keepBar) {
    if (!PRS.length && !SUM.people.owners.length) { el.innerHTML = noDataBox(); return; }
    var f = { q: (p.q || '').toLowerCase(), role: p.role || '', sort: p.sort || 'pending', dir: p.dir || DEFAULT_DIR[p.sort || 'pending'] };
    var rows = SUM.people.owners.map(function (o) {
      return { login: o.login, name: o.name, rules: o.rules, isM: o.isM, pending: o.pending.total, owner: o.pending.owner, recheck: o.pending.recheck, requested: o.pending.requested, oldest: o.pending.oldest, touched: o.touched, responded: o.responded, resp: o.resp };
    }).filter(function (r) { return (!f.q || r.login.indexOf(f.q) >= 0 || r.name.toLowerCase().indexOf(f.q) >= 0) && (!f.role || (f.role === 'm') === r.isM); })
      .sort(bySort(f, function (r, k) { return k === 'ratio' ? (r.touched ? r.responded / r.touched : null) : r[k]; }));
    var total = SUM.people.owners.length, nM = SUM.people.owners.filter(function (o) { return o.isM; }).length;
    var head = '<thead><tr><th class="sticky-col" scope="col">账号</th>' + thSort('pending', '待处理', f, 'n') + thSort('oldest', '最老等待', f, 'n') + thSort('rules', '名下规则数', f, 'n') + thSort('ratio', '响应比例', f, 'n') + thSort('resp', '首响中位', f, 'n') + thSort('requested', '被点名未响应', f, 'n') + '</tr></thead>';
    var bar = '<p class="lede">CODEOWNERS 里的 ' + total + ' 个 owner，其中 ' + nM + ' 个同时是 maintainer。点账号看等他处理的 PR。</p>' +
      '<div class="filters" data-od-id="codeowners-filters"><div class="field"><label for="c-q">搜索账号</label><input id="c-q" type="search" data-f="q" placeholder="输入账号的一部分" value="' + esc(p.q || '') + '"></div>' +
      sel('c-role', '身份', 'role', opt('', '全部 owner', f.role) + opt('m', '同时是 maintainer', f.role) + opt('o', '不是 maintainer', f.role)) + '</div>';
    var html = rows.length ? '<p class="result"><span>' + rows.length + ' 个 owner' + (f.role || f.q ? '，符合当前筛选' : '') + '，其中有 PR 等着处理的 ' + rows.filter(function (r) { return r.pending > 0; }).length + ' 个。</span></p>' +
      '<div class="tbl-wrap" data-od-id="codeowners-table"><table>' + head + '<tbody>' + rows.map(function (r) {
        var sub = subCounts(r);
        return '<tr>' + personCell(r.login, r.isM, null) +
          '<td class="n"><div class="cell2"><b>' + fmt(r.pending) + '</b>' + (sub.length ? '<span class="sub">' + sub.join('，') + '</span>' : '') + '</div></td>' +
          '<td class="n">' + (r.oldest ? days(r.oldest) : '<span class="dash">—</span>') + '</td><td class="n">' + r.rules + '</td>' +
          ratioCell(r.responded, r.touched) + '<td class="n">' + dur(r.resp) + '</td><td class="n">' + r.requested + '</td></tr>';
      }).join('') + '</tbody></table></div>' : emptyBox('没有符合条件的 owner', '换一个账号或身份再看。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button>');
    paint(el, 'c-body', bar, html + '<p class="note">待处理 = 等他处理的不重复 PR 数。响应比例 = 他名下区域的计入 PR 里，他提交过 review 的占比。首响中位 = 从 PR 创建到他第一次 review 的中位时长。被点名 = 有人请求他 review，他还没审。</p>', keepBar);
  }
  function renderMaintainers(el, p, keepBar) {
    if (!PRS.length && !SUM.people.maintainers.length) { el.innerHTML = noDataBox(); return; }
    var w = WINDOWS.indexOf(+p.window) >= 0 ? +p.window : 30;
    var f = { q: (p.q || '').toLowerCase(), sort: p.sort || 'reviews', dir: p.dir || DEFAULT_DIR[p.sort || 'reviews'] };
    var rows = SUM.people.maintainers.map(function (m) { return { login: m.login, name: m.name, isO: m.isO, pending: m.pending.total, owner: m.pending.owner, recheck: m.pending.recheck, requested: m.pending.requested, wk: m.wk, v: m.win[w] }; })
      .filter(function (r) { return !f.q || r.login.indexOf(f.q) >= 0 || r.name.toLowerCase().indexOf(f.q) >= 0; })
      .sort(bySort(f, function (r, k) { return k === 'pending' ? r.pending : k === 'sub' ? (r.v.reviews ? r.v.sub / r.v.reviews : null) : r.v[k]; }));
    var head = '<thead><tr><th class="sticky-col" scope="col">账号</th>' + thSort('pending', '待处理', f, 'n') + thSort('reviews', 'review', f, 'n') + thSort('ap', 'approve', f, 'n') + thSort('cr', 'request changes', f, 'n') + thSort('sub', '实质占比', f, 'n') + thSort('inline', '行内评论', f, 'n') + thSort('resp', '首响中位', f, 'n') + thSort('merges', 'merge', f, 'n') + '<th scope="col">近 13 周 review</th></tr></thead>';
    var bar = '<p class="lede">contributors.md 里的 ' + SUM.people.maintainers.length + ' 个 committer。窗口只影响 review、merge、首响这几列，待处理数来自当前 open PR，不随窗口变。点账号看等他处理的 PR。</p>' +
      '<div class="filters" data-od-id="maintainers-filters"><div class="field"><label for="m-q">搜索账号</label><input id="m-q" type="search" data-f="q" placeholder="输入账号的一部分" value="' + esc(p.q || '') + '"></div>' +
      '<div class="field"><span class="sr-only" id="m-wl">统计窗口</span><div class="seg" role="group" aria-labelledby="m-wl">' + WINDOWS.map(function (d) { return '<button type="button" data-act="window" data-w="' + d + '" aria-pressed="' + (w === d ? 'true' : 'false') + '">近 ' + d + ' 天</button>'; }).join('') + '</div></div></div>';
    var html = '<p class="result"><span>' + rows.length + ' 个 committer</span><span>实质 review = review 正文非空，或带行内评论。</span></p>' +
      (rows.length ? '<div class="tbl-wrap" data-od-id="maintainers-table"><table>' + head + '<tbody>' + rows.map(function (r) {
        var sub = subCounts(r, true);
        return '<tr>' + personCell(r.login, null, r.isO) +
          '<td class="n"><div class="cell2"><b>' + fmt(r.pending) + '</b>' + (sub.length ? '<span class="sub">' + sub.join('，') + '</span>' : '') + '</div></td>' +
          '<td class="n">' + fmt(r.v.reviews) + '</td><td class="n">' + fmt(r.v.ap) + '</td><td class="n">' + fmt(r.v.cr) + '</td>' + ratioCell(r.v.sub, r.v.reviews) +
          '<td class="n">' + fmt(r.v.inline) + '</td><td class="n">' + dur(r.v.resp) + '</td><td class="n">' + fmt(r.v.merges) + '</td><td class="spark">' + spark(r.wk) + '</td></tr>';
      }).join('') + '</tbody></table></div>' : emptyBox('没有符合条件的 committer', '换一个账号再看。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button>')) +
      '<p class="note">首响中位 = 他审过的 PR 从创建到他第一次 review 的中位时长。review 不含机器人和作者自己的评论。这一页不打分、不排名，点表头可以按任意一列排序。</p>';
    paint(el, 'm-body', bar, html, keepBar);
  }

  // ===== 加载、空、错误、过期四种状态 =====
  function rep(n, s) { return new Array(n + 1).join(s); }
  function emptyBox(title, body, acts) { return '<div class="state-box" data-od-id="empty-state"><div class="empty"><h3>' + title + '</h3><p>' + body + '</p><div class="acts">' + acts + '</div></div></div>'; }
  function noDataBox() {
    return emptyBox('还没有可展示的数据', '第一次采集完成后这里会自动出现。如果一直没有，去看采集是否在跑。', '<button type="button" class="btn dark" data-act="retry">重新加载</button><a class="btn" href="' + ACTIONS_URL + '">查看采集运行记录</a>');
  }
  function errorBox() {
    return '<div class="err" role="alert" data-od-id="error-state"><h3>看板数据没有加载出来</h3><p>' + esc(LOAD_ERROR) + '</p><p>常见原因是网络中断，或者最近一次采集没有产出数据文件。筛选条件已经保留，重试后还在这一个页面。</p><div class="acts"><button type="button" class="btn dark" data-act="retry">重试</button><a class="btn" href="' + ACTIONS_URL + '">查看采集运行记录</a></div></div>';
  }
  function skeletonFor(tab) {
    var sk = function (w) { return '<span class="sk" style="width:' + w + '"></span>'; };
    var cols = tab === 'maintainers' ? 10 : tab === 'codeowners' ? 7 : 7;
    var table = '<div class="tbl-wrap" aria-hidden="true"><table><thead><tr>' + rep(cols, '<th>' + sk('70%') + '</th>') + '</tr></thead><tbody>' + rep(10, '<tr>' + rep(cols, '<td>' + sk('80%') + '</td>') + '</tr>') + '</tbody></table></div>';
    var top = tab === 'overview'
      ? '<div aria-hidden="true"><div class="sk h32" style="width:200px"></div><div class="sk h28" style="margin-top:16px"></div><div class="sk" style="width:40%;margin-top:24px"></div></div>'
      : '<div class="filters" aria-hidden="true">' + rep(5, '<div class="sk h32" style="width:140px"></div>') + '</div>';
    return '<p class="status" role="status"><span id="slow">正在加载看板数据…</span></p>' + top + table;
  }

  // ===== 事件 =====
  function copyLink() {
    var url = location.href, out = document.getElementById('copy-status');
    if (!out) return;
    function fail() {
      out.innerHTML = '浏览器没有允许自动复制。下面的链接已经选中，按 Ctrl+C 或 Command+C 复制：<input readonly aria-label="当前链接" value="' + esc(url) + '">';
      var i = out.querySelector('input');
      if (i) { i.focus(); i.select(); }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(url).then(function () { out.textContent = '链接已复制。'; }, fail);
    else fail();
  }
  var typed = {};
  function onField(e) {
    var c = e.target.closest ? e.target.closest('[data-f]') : null;
    if (!c) return;
    var route = parseHash(), p = route.params, name = c.getAttribute('data-f'), isText = c.tagName === 'INPUT';
    // 输入框失焦时的 change 只是确认已经处理过的输入：不重绘，否则会吞掉用户正在点的这一下
    if (e.type === 'change' && isText && typed[name] === c.value) return;
    if (isText) typed[name] = c.value;
    p[name] = c.value;
    if (route.tab === 'queue') p.page = 1;
    // 文本输入只重绘结果区，输入框、光标和输入法的组字状态都不受影响；下拉框才整页重绘并把焦点放回去
    if (e.type === 'input') keepBars = true; else pendingFocus = '#' + c.id;
    go(route.tab, p, e.type === 'input');
  }
  document.addEventListener('change', onField);
  document.addEventListener('input', function (e) { if (e.target.matches && e.target.matches('input[type="search"], input[list]')) onField(e); });
  document.addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('[data-act]') : null;
    if (!b) return;
    var act = b.getAttribute('data-act'), route = parseHash(), p = route.params, key, cur, n;
    if (act === 'copy') { copyLink(); return; }
    if (act === 'retry') { load(); return; }
    if (act === 'clear') { var keep = {}; if (route.tab === 'queue' && p.sort) { keep.sort = p.sort; keep.dir = p.dir; } go(route.tab, keep, false); return; }
    if (act === 'page') { p.page = b.getAttribute('data-page'); pendingFocus = '.pager [aria-current="page"]'; go(route.tab, p, false); window.scrollTo(0, 0); return; }
    if (act === 'more') {
      n = b.closest('tr').getAttribute('data-pr');
      expanded[+n] = true;
      pendingFocus = 'tr[data-pr="' + n + '"] .owners .chip:last-of-type';
      render();
      return;
    }
    if (act === 'window') { p.window = b.getAttribute('data-w'); go(route.tab, p, false); return; }
    if (act === 'sort') {
      key = b.getAttribute('data-key');
      cur = p.sort || (route.tab === 'codeowners' ? 'pending' : route.tab === 'maintainers' ? 'reviews' : 'wait');
      if (cur === key) p.dir = (p.dir || DEFAULT_DIR[key]) === 'asc' ? 'desc' : 'asc';
      else { p.sort = key; p.dir = DEFAULT_DIR[key]; }
      if (route.tab === 'queue') p.page = 1;
      pendingFocus = '[data-act="sort"][data-key="' + key + '"]';
      go(route.tab, p, false);
    }
  });

  // ===== 启动 =====
  TABS.forEach(function (t) { viewEls[t] = document.getElementById('view-' + t); });
  window.addEventListener('hashchange', render);
  var resizeTimer = null;
  window.addEventListener('resize', function () { clearTimeout(resizeTimer); resizeTimer = setTimeout(function () { if (parseHash().tab === 'overview' && MODE === 'ready') render(); }, 150); });
  render();
  load();
})();
