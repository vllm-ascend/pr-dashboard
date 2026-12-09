/* vllm-ascend PR 评审看板。页面只负责展示：口径、状态和统计都由采集器算好，
   这里读取 data/summary.json 和 data/prs.json。 */
(function () {
  'use strict';

  var HOUR = 3600000, DAY = 86400000;
  var REPO = 'https://github.com/vllm-project/vllm-ascend';
  var BOARD = 'https://github.com/wangxiyuan/vllm-ascend-pr-dashboard';
  var ACTIONS_URL = BOARD + '/actions';
  // 连续两个采集周期都没有新数据才提示可能过期：每轮要跑十几分钟，定时任务本身也可能被 GitHub 延迟，偶尔漏一轮不算异常
  var STALE_AFTER_CYCLES = 3;
  var SLOW_AFTER_MS = 15000;

  var STATES = {
    first_review: { label: '待首审', g: 'first_review', who: '改动文件的 owner' },
    reviewed: { label: '已审未批', g: 'reviewed', who: '改动文件的 owner' },
    author: { label: '待作者修改', g: 'author', who: '作者' },
    ci_trigger: { label: '待触发 CI', g: 'ci_trigger', who: 'maintainer' },
    ci_running: { label: 'CI 进行中', g: 'ci_running', who: '无' },
    ci_failed: { label: 'CI 未过', g: 'ci_failed', who: '作者或 maintainer' },
    ready: { label: '待合并', g: 'ready', who: 'maintainer' }
  };
  var ORDER = ['first_review', 'reviewed', 'author', 'ci_trigger', 'ci_running', 'ci_failed', 'ready'];
  var REVIEW_SIDE = { first_review: 1, reviewed: 1, author: 1 };
  var TOK = { owner: 'warn', ci: 'info', fail: 'danger', ok: 'success', first_review: 'c-first-review', reviewed: 'c-reviewed', author: 'c-author', ci_trigger: 'c-trigger', ci_running: 'c-running', ci_failed: 'danger', ready: 'success' };
  var REASON = { owner: '待 owner 批准', owner_sole: '待 owner 批准（唯一 owner）', recheck: '待复审', requested: '待响应评审请求' };
  var AGE_BUCKETS = ['0–3 天', '3–7 天', '7–14 天', '14–30 天', '30–60 天', '60–90 天'];
  var SIZE_BUCKETS = ['<100 行', '100–500 行', '500–2000 行', '>2000 行'];
  var ASSOC_LABEL = { MEMBER: '成员', COLLABORATOR: '协作者', CONTRIBUTOR: '贡献者', NONE: '外部' };
  var ASSOC_ORDER = ['MEMBER', 'COLLABORATOR', 'CONTRIBUTOR', 'NONE'];
  // Statistics windows of the people tables: days (0 is all time), the unit
  // of the trend line and how many of its points are shown.
  var WINDOWS = [
    { d: 7, l: '近 7 天', u: 'd', n: 7, t: '每日 review' },
    { d: 30, l: '近 30 天', u: 'd', n: 30, t: '每日 review' },
    { d: 90, l: '近 90 天', u: 'w', n: 13, t: '每周 review' },
    { d: 180, l: '近 180 天', u: 'w', n: 26, t: '每周 review' },
    { d: 365, l: '近 1 年', u: 'w', n: 52, t: '每周 review' },
    { d: 0, l: '全部', u: 'm', n: 0, t: '每月 review' }
  ];
  var TREND_UNIT = { d: '每日', w: '每周', m: '每月' };
  function windowOf(p) {
    var d = p.window === undefined ? 30 : +p.window;
    return WINDOWS.filter(function (w) { return w.d === d; })[0] || WINDOWS[1];
  }
  var TAB_TITLES = { overview: '', queue: 'PR 队列', issues: 'Issue', people: '人员' };
  var TABS = ['overview', 'queue', 'issues', 'people'];
  // The two tables that shared this page before it had one.
  var OLD_TABS = { codeowners: 'o', maintainers: 'm' };

  // ===== 数据 =====
  var MODE = 'loading', LOAD_ERROR = '';
  // The issues are read after the two main files: undefined until asked for,
  // null when they could not be read.
  var ISSUES, ISSUE_MODE = 'idle';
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
    if (OLD_TABS[parts[0]]) { tab = 'people'; params.role = params.role === undefined ? OLD_TABS[parts[0]] : params.role; history.replaceState(null, '', '#/people?' + new URLSearchParams(params)); }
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
    if (MODE !== 'ready') return '加载数据中…';
    return '数据生成于 ' + stamp(NOW) + '（UTC+8，' + agoText(Date.now() - NOW) + '），每 ' + SUM.cadenceHours + ' 小时更新' + (SUM.complete ? '' : '，本轮采集不完整');
  }
  function banner() {
    var out = '', age = Date.now() - NOW, limit = STALE_AFTER_CYCLES * SUM.cadenceHours * HOUR;
    if (age > limit) out += '<div class="banner" role="status" data-od-id="stale-banner">' + dot('fail') + '<span><b>数据可能已过期。</b>生成于 ' + agoText(age) + '，更新周期 ' + SUM.cadenceHours + ' 小时。</span><a href="' + ACTIONS_URL + '">采集运行记录</a></div>';
    if (!SUM.complete) out += '<div class="banner" role="status" data-od-id="partial-banner">' + dot('warn') + '<span><b>本轮采集不完整。</b>' + esc((SUM.notes || []).join(' ')) + '</span><a href="' + ACTIONS_URL + '">采集运行记录</a></div>';
    return out;
  }
  function render() {
    var r = parseHash(), p = r.params;
    clearTimeout(slowTimer);
    TABS.forEach(function (t) {
      viewEls[t].hidden = t !== r.tab;
      document.querySelector('[data-tab="' + t + '"]').setAttribute('aria-current', t === r.tab ? 'page' : 'false');
    });
    document.title = (TAB_TITLES[r.tab] ? TAB_TITLES[r.tab] + ' · ' : '') + 'vLLM Ascend PR看板';
    document.getElementById('meta').textContent = metaText();
    document.getElementById('banner').innerHTML = MODE === 'ready' ? banner() : '';
    var el = viewEls[r.tab].querySelector('.content');
    if (MODE === 'error') el.innerHTML = errorBox();
    else if (MODE === 'loading') { el.innerHTML = skeletonFor(r.tab); startSlow(); }
    else if (!PRS.length && r.tab === 'overview') el.innerHTML = noDataBox();
    else if (r.tab === 'overview') renderOverview(el, p);
    else if (r.tab === 'queue') renderQueue(el, p, keepBars);
    else if (r.tab === 'issues') renderIssues(el, p, keepBars);
    else renderPeople(el, p, keepBars);
    keepBars = false;
    if (p.at && r.tab === 'overview') { var sec = document.getElementById('overview-' + p.at); if (sec) { sec.scrollIntoView(); sec.focus({ preventScroll: true }); } }
    if (pendingFocus) { var t = document.querySelector(pendingFocus); pendingFocus = null; if (t) t.focus(); }
  }
  function startSlow() {
    slowTimer = setTimeout(function () {
      var n = document.getElementById('slow');
      if (n) n.textContent = '加载时间较长，请稍候。';
    }, SLOW_AFTER_MS);
  }

  // ===== 概览 =====
  function block(id, title, body) { return '<section class="block" id="' + id + '" tabindex="-1" data-od-id="' + id + '"><h3>' + title + '</h3>' + body + '</section>'; }
  var JUMPS = [['scope', '统计范围'], ['state', '状态分布'], ['flow', 'PR 数量'], ['dist', '分布'], ['areas', '积压区域'], ['issues', 'Issue']];
  function jumpList() { return '<nav class="jump" aria-label="概览页的区块" data-od-id="overview-jump"><span>本页：</span>' + JUMPS.map(function (j) { return '<a href="' + q('overview', { at: j[0] }) + '">' + j[1] + '</a>'; }).join('') + '</nav>'; }
  function barList(items) {
    var max = Math.max.apply(null, items.map(function (it) { return it.n; })) || 1;
    return '<ul class="bars">' + items.map(function (it) {
      var inner = '<span class="lb">' + esc(it.label) + '</span><span class="bar"><i style="width:' + (it.n / max * 100).toFixed(1) + '%"></i></span><span class="n num">' + fmt(it.n) + '</span>';
      return '<li>' + (it.href ? '<a href="' + esc(it.href) + '">' + inner + '</a>' : inner) + '</li>';
    }).join('') + '</ul>';
  }
  function scopeHtml() {
    var s = SUM.scope, total = s.open, days90 = SUM.windowDays + ' 天';
    var segs = [['counted', '待处理', 'in'], ['draft', 'draft', 'ex-draft'], ['conflict', '合并冲突', 'ex-conflict'], ['old', '超过 ' + days90, 'ex-old']];
    return '<div class="scope"><div class="scope-hero"><span class="v num">' + fmt(s.counted) + '</span><span class="k">个 PR 待处理，open 共 ' + fmt(total) + ' 个</span></div><div>' +
      '<div class="scope-bar" role="img" aria-label="' + fmt(total) + ' 个 open PR 中，待处理 ' + fmt(s.counted) + ' 个、draft ' + fmt(s.draft) + ' 个、有合并冲突 ' + fmt(s.conflict) + ' 个、创建超过 ' + days90 + ' ' + fmt(s.old) + ' 个">' +
      segs.map(function (x) { return '<span class="' + x[2] + '" style="flex:' + s[x[0]] + ' 1 0"><span>' + x[1] + ' <b class="num">' + fmt(s[x[0]]) + '</b></span></span>'; }).join('') + '</div>' +
      (s.unknown ? '<p class="note">另有 ' + fmt(s.unknown) + ' 个 PR 的合并状态尚未确定，下次更新时归类。</p>' : '') + '</div></div>';
  }
  function ageHtml() {
    var items = AGE_BUCKETS.map(function (b) {
      return { label: b, n: PRS.filter(function (p) { return (p.state === 'first_review' || p.state === 'reviewed') && ageBucket(p.ageDays) === b; }).length, href: hrefFor('queue', { state: 'waiting', age: b }) };
    });
    return '<div data-od-id="overview-age"><p class="sub-h">待 owner 批准的 PR 的存在时长</p>' + barList(items) + '</div>';
  }
  function statesHtml() {
    var c = stateCounts(), t = PRS.length, waiting = c.first_review + c.reviewed;
    var bar = '<div class="state-bar" role="img" aria-label="待处理的 ' + t + ' 个 PR 按状态分布：' + ORDER.map(function (s) { return STATES[s].label + ' ' + c[s] + ' 个'; }).join('，') + '">' +
      ORDER.map(function (s) { return '<span style="width:' + (c[s] / t * 100).toFixed(2) + '%;background:var(--' + TOK[STATES[s].g] + ')"></span>'; }).join('') + '</div>';
    var leg = '<ul class="legend">' + ORDER.map(function (s) {
      return '<li><a href="' + q('queue', { state: s }) + '">' + dot(STATES[s].g) + '<span>' + STATES[s].label + '</span><span class="n num">' + fmt(c[s]) + '</span><span class="p num">' + pct(c[s], t) + '%</span></a></li>';
    }).join('') + '</ul>';
    return '<div class="cols"><div data-od-id="overview-states"><p class="sub-h">共 ' + fmt(t) + ' 个，其中 ' + fmt(waiting) + ' 个（' + pct(waiting, t) + '%）待 owner 批准。</p>' + bar + leg + '</div>' + ageHtml() + '</div>';
  }
  var PERIODS = { week: { label: '每周', other: 'month' }, month: { label: '每月', other: 'week' } };
  function flowHtml(W, period) {
    var monthly = period === 'month', rows = (monthly ? SUM.months : SUM.flow) || [], n = rows.length;
    if (!n) return '<p class="note">暂无数据。</p>';
    var H = 220, L = 44, B = 24, top = 8, gw = (W - L - 8) / n, bw = Math.max(5, Math.min(monthly ? 26 : 16, (gw - 8) / 3));
    var topVal = 1; rows.forEach(function (w) { topVal = Math.max(topVal, w.created, w.merged, w.closed); });
    var step = topVal <= 400 ? 100 : topVal <= 1000 ? 200 : topVal <= 2000 ? 500 : topVal <= 5000 ? 1000 : 2000, max = Math.ceil(topVal / step) * step, ticks = [], v;
    for (v = 0; v <= max; v += step) ticks.push(v);
    function y(x) { return H - B - (x / max) * (H - B - top); }
    function labelOf(r) { return monthly ? r.m : monthDay(Date.parse(r.d)); }
    var last = rows[n - 1], what = monthly ? '近 12 个月每月' : '近 13 周每周', unit = monthly ? '月' : '周';
    var s = '<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + what + '新建、合并、关闭未合并的 PR 数。最近一' + unit + '新建 ' + fmt(last.created) + ' 个，合并 ' + fmt(last.merged) + ' 个，关闭未合并 ' + fmt(last.closed) + ' 个。">';
    ticks.forEach(function (x) {
      s += '<line x1="' + L + '" x2="' + (W - 8) + '" y1="' + y(x).toFixed(1) + '" y2="' + y(x).toFixed(1) + '" stroke="var(--border)"/><text x="' + (L - 6) + '" y="' + (y(x) + 4).toFixed(1) + '" text-anchor="end" font-size="12" fill="var(--fg-3)">' + fmt(x) + '</text>';
    });
    rows.forEach(function (w, i) {
      var x0 = L + i * gw + (gw - bw * 3 - 4) / 2, cx = L + i * gw + gw / 2, label = labelOf(w) + (monthly ? '' : ' 当周');
      s += '<rect x="' + x0.toFixed(1) + '" y="' + y(w.created).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.created)).toFixed(1) + '" fill="var(--fg)"><title>' + label + ' 新建 ' + fmt(w.created) + '</title></rect>';
      s += '<rect x="' + (x0 + bw + 2).toFixed(1) + '" y="' + y(w.merged).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.merged)).toFixed(1) + '" fill="var(--success)"><title>' + label + ' 合并 ' + fmt(w.merged) + '</title></rect>';
      s += '<rect x="' + (x0 + bw * 2 + 4).toFixed(1) + '" y="' + y(w.closed).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(w.closed)).toFixed(1) + '" fill="var(--fg-disabled)"><title>' + label + ' 关闭未合并 ' + fmt(w.closed) + '</title></rect>';
      s += '<text x="' + cx.toFixed(1) + '" y="' + (H - 6) + '" text-anchor="middle" font-size="12" fill="var(--fg-3)">' + labelOf(w) + '</text>';
    });
    var tc = 0, tm = 0, tcl = 0;
    rows.forEach(function (w) { tc += w.created; tm += w.merged; tcl += w.closed; });
    return '<div class="chart">' + s + '</svg></div><ul class="key"><li><i style="background:var(--fg)"></i>新建</li><li><i style="background:var(--success)"></i>合并</li><li><i style="background:var(--fg-disabled)"></i>关闭未合并</li></ul>' +
      '<p class="note">' + what + '新建 ' + fmt(tc) + ' 个，合并 ' + fmt(tm) + ' 个，关闭未合并 ' + fmt(tcl) + ' 个，净增 ' + fmt(tc - tm - tcl) + ' 个。' + (monthly ? '按 UTC 月份，最近一个月未结束。' : '周从周一起算，最近一周未结束。') + '</p>';
  }
  function flowSwitch(period) {
    var other = PERIODS[period].other;
    return '<div class="block-head"><h3>PR 数量</h3><div class="seg" role="group" aria-label="统计周期"><button type="button" aria-pressed="' + (period === 'week') + '" data-act="period" data-p="week">每周</button><button type="button" aria-pressed="' + (period === 'month') + '" data-act="period" data-p="month">每月</button></div></div>';
  }
  function distHtml() {
    var as = ASSOC_ORDER.map(function (k) { return { label: ASSOC_LABEL[k], n: PRS.filter(function (p) { return p.assoc === k; }).length, href: hrefFor('queue', { assoc: k }) }; });
    var sz = SIZE_BUCKETS.map(function (b) { return { label: b, n: PRS.filter(function (p) { return sizeBucket(p) === b; }).length }; });
    var ci = [{ label: '有 CI 标签', n: PRS.filter(function (p) { return !!p.ciLabel; }).length, href: hrefFor('queue', { label: 'ci' }) }, { label: '无 CI 标签', n: PRS.filter(function (p) { return !p.ciLabel; }).length, href: hrefFor('queue', { label: 'none' }) }];
    return '<div class="cols-3"><div data-od-id="dist-author"><p class="sub-h">作者类型</p>' + barList(as) + '</div>' +
      '<div data-od-id="dist-size"><p class="sub-h">改动规模（增删行数）</p>' + barList(sz) + '</div>' +
      '<div data-od-id="dist-ci"><p class="sub-h">CI 标签</p>' + barList(ci) + '<p class="note">ci-run、ready-precise、main2main、ready-a5 之一。</p></div></div>';
  }
  function areasHtml() {
    var rows = areaStats().slice(0, 15);
    if (!rows.length) return '<p class="note">暂无待处理的 PR。</p>';
    return '<div class="tbl-wrap"><table><thead><tr><th scope="col">区域</th><th scope="col">owner</th><th class="n" scope="col">待处理</th><th class="n" scope="col">待 owner 批准</th><th class="n" scope="col">最长等待</th></tr></thead><tbody>' +
      rows.map(function (r) {
        var os = areaOwners(r.area);
        var chips = os.slice(0, 4).map(function (o) { return '<a class="chip" href="' + q('queue', { area: r.area, pending: o }) + '">@' + esc(o) + '</a>'; }).join('') + (os.length > 4 ? '<span class="more">+' + (os.length - 4) + '</span>' : '');
        return '<tr><td><a href="' + q('queue', { area: r.area }) + '">' + esc(r.area) + '</a></td><td><div class="owners nowrap">' + chips + '</div></td><td class="n">' + fmt(r.n) + '</td><td class="n">' + fmt(r.wait) + '</td><td class="n">' + days(r.oldest) + '</td></tr>';
      }).join('') + '</tbody></table></div><p class="note">区域取自 CODEOWNERS 的分区。</p>';
  }
  function renderOverview(el, p) {
    var period = p.period === 'month' ? 'month' : 'week', iperiod = p.iperiod === 'month' ? 'month' : 'week';
    askForIssues();
    el.innerHTML = jumpList() +
      block('overview-scope', '统计范围', scopeHtml()) +
      block('overview-state', '状态分布', statesHtml()) +
      '<section class="block" id="overview-flow" tabindex="-1" data-od-id="overview-flow">' + flowSwitch(period) + flowHtml(Math.max(320, el.clientWidth), period) + '</section>' +
      block('overview-dist', '分布', distHtml()) +
      block('overview-areas', '积压区域（前 15）', areasHtml()) +
      block('overview-issues', 'Issue', issueOverviewHtml(Math.max(320, el.clientWidth), iperiod));
  }

  // ===== Issue =====
  var ISSUE_STATES = { pending: { label: '待响应', g: 'pending' }, info: { label: '待补充信息', g: 'info' }, discuss: { label: '讨论中', g: 'discuss' } };
  var ISSUE_ORDER = ['pending', 'info', 'discuss'];
  var ISSUE_TYPES = ['bug', 'feature request', 'new model', 'documentation', 'RFC', '未分类'];
  var ISSUE_AGES = AGE_BUCKETS.concat(['90–180 天', '180–365 天', '超过 1 年']);
  function issueAgeBucket(d) { return d < 90 ? ageBucket(d) : d < 180 ? ISSUE_AGES[6] : d < 365 ? ISSUE_AGES[7] : ISSUE_AGES[8]; }
  function askForIssues() {
    if (ISSUES !== undefined || !SUM.issues) return;
    ISSUES = null; ISSUE_MODE = 'loading'; render();
    fetchJson('data/issues.json').then(function (list) { ISSUES = list; ISSUE_MODE = 'ready'; render(); }, function () { ISSUE_MODE = 'error'; render(); });
  }
  // Clamped at zero: an issue can be filed between the data's moment and now.
  function issueAge(it) { return Math.max(0, Math.floor((NOW - Date.parse(it.c)) / DAY)); }
  function issueUpdated(it) { return Math.max(0, Math.floor((NOW - Date.parse(it.u)) / DAY)); }
  function authorTag(it) { return it.bot ? '<span class="tag">机器人</span>' : '<span class="tag">' + (ASSOC_LABEL[it.aa] || it.aa) + '</span>'; }
  function issueFlowHtml(W, period) {
    var monthly = period === 'month', rows = ((SUM.issues || {}).flow || {})[monthly ? 'month' : 'week'] || [], n = rows.length;
    if (!n) return '<p class="note">暂无数据。</p>';
    var H = 220, L = 44, B = 24, top = 8, gw = (W - L - 8) / n, bw = Math.max(5, Math.min(monthly ? 26 : 16, (gw - 6) / 2));
    var topVal = 1; rows.forEach(function (r) { topVal = Math.max(topVal, r.created, r.closed); });
    var step = topVal <= 400 ? 100 : topVal <= 1000 ? 200 : topVal <= 2000 ? 500 : 4000, max = Math.ceil(topVal / step) * step, ticks = [], v;
    for (v = 0; v <= max; v += step) ticks.push(v);
    function y(x) { return H - B - (x / max) * (H - B - top); }
    var what = monthly ? '近 12 个月每月' : '近 13 周每周', s = '<svg width="' + W + '" height="' + H + '" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + what + '新建和关闭的 issue 数。">';
    ticks.forEach(function (x) {
      s += '<line x1="' + L + '" x2="' + (W - 8) + '" y1="' + y(x).toFixed(1) + '" y2="' + y(x).toFixed(1) + '" stroke="var(--border)"/><text x="' + (L - 6) + '" y="' + (y(x) + 4).toFixed(1) + '" text-anchor="end" font-size="12" fill="var(--fg-3)">' + fmt(x) + '</text>';
    });
    rows.forEach(function (r, i) {
      var x0 = L + i * gw + (gw - bw * 2 - 2) / 2, label = (monthly ? r.d : monthDay(Date.parse(r.d)) + ' 当周');
      s += '<rect x="' + x0.toFixed(1) + '" y="' + y(r.created).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(r.created)).toFixed(1) + '" fill="var(--fg)"><title>' + label + ' 新建 ' + fmt(r.created) + '</title></rect>';
      s += '<rect x="' + (x0 + bw + 2).toFixed(1) + '" y="' + y(r.closed).toFixed(1) + '" width="' + bw.toFixed(1) + '" height="' + (H - B - y(r.closed)).toFixed(1) + '" fill="var(--success)"><title>' + label + ' 关闭 ' + fmt(r.closed) + '</title></rect>';
      s += '<text x="' + (L + i * gw + gw / 2).toFixed(1) + '" y="' + (H - 6) + '" text-anchor="middle" font-size="12" fill="var(--fg-3)">' + (monthly ? r.d.slice(5) : monthDay(Date.parse(r.d))) + '</text>';
    });
    var tc = 0, tcl = 0; rows.forEach(function (r) { tc += r.created; tcl += r.closed; });
    return '<div class="chart">' + s + '</svg></div><ul class="key"><li><i style="background:var(--fg)"></i>新建</li><li><i style="background:var(--success)"></i>关闭</li></ul>' +
      '<p class="note">' + what + '新建 ' + fmt(tc) + ' 个，关闭 ' + fmt(tcl) + ' 个，净增 ' + fmt(tc - tcl) + ' 个。' + (monthly ? '最近一个月未结束。' : '周从周一起算，最近一周未结束。') + '</p>';
  }
  function issueStateHtml(list) {
    var c = {}; ISSUE_ORDER.forEach(function (k) { c[k] = 0; }); list.forEach(function (it) { c[it.state]++; });
    var t = list.length;
    return '<div data-od-id="issue-states"><p class="sub-h">共 ' + fmt(t) + ' 个，其中 ' + fmt(c.pending) + ' 个待响应。首次响应中位时长 ' + dur(SUM.issues.resp) + '。</p>' +
      '<div class="state-bar" role="img" aria-label="' + fmt(t) + ' 个 issue 按状态分布：' + ISSUE_ORDER.map(function (k) { return ISSUE_STATES[k].label + ' ' + c[k] + ' 个'; }).join('，') + '">' +
      ISSUE_ORDER.map(function (k) { return '<span class="i-' + k + '" style="width:' + (c[k] / t * 100).toFixed(2) + '%"></span>'; }).join('') + '</div><ul class="legend">' +
      ISSUE_ORDER.map(function (k) { return '<li><a href="' + q('issues', { state: k }) + '">' + dot(ISSUE_STATES[k].g) + '<span>' + ISSUE_STATES[k].label + '</span><span class="n num">' + fmt(c[k]) + '</span><span class="p num">' + pct(c[k], t) + '%</span></a></li>'; }).join('') + '</ul></div>';
  }
  function issueLabels(list) {
    var by = {};
    list.forEach(function (it) { it.lab.forEach(function (name) { var r = by[name] || (by[name] = { name: name, n: 0, wait: 0, oldest: 0 }); r.n++; if (it.state === 'pending') r.wait++; r.oldest = Math.max(r.oldest, issueAge(it)); }); });
    return Object.values(by).sort(function (a, b) { return b.n - a.n || a.name.localeCompare(b.name); }).slice(0, 15);
  }
  function issueOverviewHtml(W, period) {
    if (ISSUE_MODE === 'loading') return '<p class="status" role="status">Issue 加载中…</p>';
    if (!ISSUES || !ISSUES.length) return '<p class="note">Issue 数据暂缺。</p>';
    var types = ISSUE_TYPES.map(function (t) { return { label: t, n: ISSUES.filter(function (it) { return it.type === t; }).length, href: hrefFor('issues', { type: t }) }; });
    var ages = ISSUE_AGES.map(function (b) { return { label: b, n: ISSUES.filter(function (it) { return issueAgeBucket(issueAge(it)) === b; }).length, href: hrefFor('issues', { age: b }) }; });
    return issueStateHtml(ISSUES) +
      '<div class="cols"><div data-od-id="issue-types"><p class="sub-h">类型</p>' + barList(types) + '</div><div data-od-id="issue-age"><p class="sub-h">存在时长</p>' + barList(ages) + '</div></div>' +
      '<section class="block" id="overview-issue-flow" tabindex="-1" data-od-id="overview-issue-flow"><div class="block-head"><h3>Issue 数量</h3><div class="seg" role="group" aria-label="统计周期"><button type="button" aria-pressed="' + (period === 'week') + '" data-act="iperiod" data-p="week">每周</button><button type="button" aria-pressed="' + (period === 'month') + '" data-act="iperiod" data-p="month">每月</button></div></div>' + issueFlowHtml(W, period) + '</section>' +
      '<div data-od-id="issue-labels"><p class="sub-h">标签（前 15）</p><div class="tbl-wrap"><table><thead><tr><th scope="col">标签</th><th class="n" scope="col">数量</th><th class="n" scope="col">待响应</th><th class="n" scope="col">最老</th></tr></thead><tbody>' +
      issueLabels(ISSUES).map(function (r) { return '<tr><td><a href="' + q('issues', { label: r.name }) + '">' + esc(r.name) + '</a></td><td class="n">' + fmt(r.n) + '</td><td class="n">' + fmt(r.wait) + '</td><td class="n">' + days(r.oldest) + '</td></tr>'; }).join('') + '</tbody></table></div></div>';
  }
  function issueFilters(p) {
    return { state: p.state || '', type: p.type || '', label: p.label || '', src: p.src || '', age: p.age || '', q: (p.q || '').toLowerCase(), sort: p.sort || 'updated', dir: p.dir || 'asc', page: Math.max(1, parseInt(p.page, 10) || 1) };
  }
  function filterIssues(f) {
    return (ISSUES || []).filter(function (it) {
      if (f.state && it.state !== f.state) return false;
      if (f.type && it.type !== f.type) return false;
      if (f.label && it.lab.indexOf(f.label) < 0) return false;
      if (f.src === 'bot' && !it.bot) return false;
      if (f.src === 'human' && it.bot) return false;
      if (f.age && issueAgeBucket(issueAge(it)) !== f.age) return false;
      if (f.q && ('#' + it.n + ' ' + (it.t || '').toLowerCase() + ' ' + (it.a || '') + ' ').indexOf(f.q) < 0) return false;
      return true;
    });
  }
  function sortIssues(list, f) {
    var get = { number: function (it) { return it.n; }, age: function (it) { return issueAge(it); }, updated: function (it) { return issueUpdated(it); }, comments: function (it) { return it.nc; }, type: function (it) { return ISSUE_TYPES.indexOf(it.type); } }[f.sort];
    var dir = f.dir === 'asc' ? 1 : -1;
    return list.slice().sort(function (a, b) { return (get(a) - get(b)) * dir || b.n - a.n; });
  }
  function issueRow(it) {
    return '<tr><td class="sticky-col"><div class="pr"><span class="no">#' + it.n + '</span><span class="t"><a href="' + REPO + '/issues/' + it.n + '" target="_blank" rel="noopener">' + esc(it.t) + '</a></span></div></td>' +
      '<td>' + (it.a ? '<span class="mono author" title="' + esc(it.a) + '">' + esc(nameOf(it.a)) + '</span>' : '<span class="dash">已注销账号</span>') + '<br>' + authorTag(it) + '</td>' +
      '<td><span class="st">' + dot(ISSUE_STATES[it.state].g) + ISSUE_STATES[it.state].label + '</span></td>' +
      '<td class="nowrap">' + esc(it.type) + '</td><td><div class="owners">' + it.lab.slice(0, 4).map(function (m) { return '<a class="chip" href="' + q('issues', { label: m }) + '">' + esc(m) + '</a>'; }).join('') + '</div></td>' +
      '<td class="n"><div class="cell2"><b>' + fmt(it.nc) + '</b>' + (it.lc ? '<span class="sub">' + esc(nameOf(it.lc)) + '</span>' : '') + '</div></td>' +
      '<td class="n">' + days(issueAge(it)) + '</td><td class="n">' + days(issueUpdated(it)) + '</td></tr>';
  }
  function renderIssues(el, p, keepBar) {
    askForIssues();
    if (ISSUE_MODE === 'loading') { el.innerHTML = '<p class="status" role="status">Issue 加载中…</p>'; return; }
    if (!ISSUES || !ISSUES.length) { el.innerHTML = '<p class="note">Issue 数据暂缺。</p>'; return; }
    var f = issueFilters(p), list = sortIssues(filterIssues(f), f), total = list.length, pages = Math.max(1, Math.ceil(total / PER));
    if (f.page > pages) f.page = pages;
    var labels = Object.keys(ISSUES.reduce(function (m, it) { it.lab.forEach(function (x) { m[x] = 1; }); return m; }, {})).sort();
    if (f.label && labels.indexOf(f.label) < 0) labels.push(f.label);
    var bar = '<div class="filters" data-od-id="issues-filters">' +
      sel('i-state', '状态', 'state', opt('', '全部状态', f.state) + ISSUE_ORDER.map(function (k) { return opt(k, ISSUE_STATES[k].label, f.state); }).join('')) +
      sel('i-type', '类型', 'type', opt('', '全部类型', f.type) + ISSUE_TYPES.map(function (t) { return opt(t, t, f.type); }).join('')) +
      sel('i-label', '标签', 'label', opt('', '全部标签', f.label) + labels.map(function (m) { return opt(m, m, f.label); }).join('')) +
      sel('i-src', '来源', 'src', opt('', '全部来源', f.src) + opt('human', '人工', f.src) + opt('bot', '机器人', f.src)) +
      sel('i-age', '存在时长', 'age', opt('', '全部', f.age) + ISSUE_AGES.map(function (b) { return opt(b, b, f.age); }).join('')) +
      '<div class="field"><label for="i-q">搜索</label><input id="i-q" type="search" data-f="q" placeholder="issue 号、标题、作者" value="' + esc(f.q) + '"></div>' +
      '<button type="button" class="btn" data-act="clear">清除筛选</button></div>';
    var head = '<thead><tr><th class="sticky-col" scope="col">Issue</th><th scope="col">作者</th><th scope="col">状态</th>' + thSort('type', '类型', f) + '<th scope="col">标签</th>' + thSort('comments', '评论', f, 'n') + thSort('age', '创建', f, 'n') + thSort('updated', '最近活动', f, 'n') + '</tr></thead>';
    var html = '<p class="result"><span>' + (total ? '共 ' + fmt(total) + ' 个 issue' + (total > PER ? '，第 ' + fmt((f.page - 1) * PER + 1) + ' 到 ' + fmt(Math.min(f.page * PER, total)) + ' 个' : '') : '共 0 个 issue') + '</span></p>' +
      (total ? '<div class="tbl-wrap" data-od-id="issues-table"><table>' + head + '<tbody>' + list.slice((f.page - 1) * PER, f.page * PER).map(issueRow).join('') + '</tbody></table></div>' + pager(f, total, pages) :
        emptyBox('无符合条件的 issue', '请调整搜索条件。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button>'));
    paint(el, 'i-body', bar, html, keepBar);
  }

  // ===== PR 队列 =====
  var PER = 50;
  var DEFAULT_DIR = { wait: 'desc', size: 'asc', number: 'asc', pending: 'desc', rules: 'desc', trend: 'desc', resp: 'asc', reviews: 'desc', ap: 'desc', cr: 'desc', sub: 'desc', inline: 'desc', merges: 'desc', ireplies: 'desc' };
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
    var st = opt('', '全部状态', f.state) + opt('waiting', '待 owner 批准（合计）', f.state) + ORDER.map(function (s) { return opt(s, STATES[s].label, f.state); }).join('');
    var areas = areaStats().map(function (a) { return a.area; });
    if (f.area && areas.indexOf(f.area) < 0) areas.push(f.area);
    var ar = opt('', '全部区域', f.area) + areas.map(function (a) { return opt(a, a, f.area); }).join('');
    var as = opt('', '全部作者类型', f.assoc) + ASSOC_ORDER.map(function (k) { return opt(k, ASSOC_LABEL[k], f.assoc); }).join('');
    var labels = SUM.labels || [];
    if (f.label && f.label !== 'ci' && f.label !== 'none' && labels.indexOf(f.label) < 0) labels = labels.concat(f.label);
    var lb = opt('', '全部标签', f.label) + opt('ci', '有 CI 标签', f.label) + opt('none', '无 CI 标签', f.label) + labels.map(function (k) { return opt(k, k, f.label); }).join('');
    var ag = opt('', '全部', f.age) + AGE_BUCKETS.map(function (b) { return opt(b, b, f.age); }).join('');
    var people = Object.keys(NAME).sort();
    return '<div class="filters" data-od-id="queue-filters">' + sel('f-state', '状态', 'state', st) + sel('f-area', '区域', 'area', ar) +
      '<div class="field"><label for="f-pending">处理人</label><input id="f-pending" list="people" data-f="pending" autocomplete="off" spellcheck="false" placeholder="GitHub 账号" value="' + esc(f.pending) + '"><datalist id="people">' + people.map(function (l) { return '<option value="' + esc(NAME[l]) + '"></option>'; }).join('') + '</datalist></div>' +
      sel('f-assoc', '作者类型', 'assoc', as) + sel('f-label', '标签', 'label', lb) + sel('f-age', '存在时长', 'age', ag) +
      '<div class="field"><label for="f-q">搜索</label><input id="f-q" type="search" data-f="q" placeholder="PR 号、标题、作者" value="' + esc(f.q) + '"></div>' +
      '<button type="button" class="btn" data-act="clear">清除筛选</button></div>';
  }
  function describeFilters(f) {
    var parts = [];
    if (f.state) parts.push('状态 = ' + (f.state === 'waiting' ? '待 owner 批准（合计）' : STATES[f.state].label));
    if (f.area) parts.push('区域 = ' + f.area);
    if (f.pending) parts.push('处理人 = @' + f.pending);
    if (f.assoc) parts.push('作者类型 = ' + ASSOC_LABEL[f.assoc]);
    if (f.label) parts.push('标签 = ' + (f.label === 'ci' ? '有 CI 标签' : f.label === 'none' ? '无 CI 标签' : f.label));
    if (f.age) parts.push('存在时长 = ' + f.age);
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
    else if (pr.ci === 'NEEDS_LABEL') t = ['ci', '未触发'];
    else t = ['fail', pr.ci === 'CANCELLED' ? '已取消' : pr.ci === 'TIMED_OUT' ? '超时' : '未通过'];
    // 球还在 owner 或作者手上时，红的 ci-gate 多半只是因为没人批，不代表测试失败
    if (REVIEW_SIDE[pr.state] && t[0] === 'fail') tip = tip ? tip + '。owner 尚未批准时 ci-gate 必然为失败状态，不代表测试失败' : 'owner 尚未批准时 ci-gate 必然为失败状态，不代表测试失败';
    return '<td' + (tip ? ' title="' + esc(tip) + '"' : '') + '><div class="ci"><span class="st">' + dot(t[0]) + t[1] + '</span>' + (pr.ciLabel ? '<span class="mono">' + esc(pr.ciLabel) + '</span>' : '') + '</div></td>';
  }
  function ownerChips(pr, limit) {
    var rank = { cr: 0, none: 1, seen: 1, ok: 2 };
    var cr = pr.reviews.filter(function (r) { return pr.owners.indexOf(r.who) >= 0; }).reduce(function (m, r) { m[r.who] = r.state; return m; }, {});
    var os = pr.owners.slice().sort(function (a, b) { return rank[pr.ost[a].st] - rank[pr.ost[b].st] || pr.ost[b].waiting - pr.ost[a].waiting; });
    var shown = os.slice(0, limit), rest = os.length - shown.length;
    return '<div class="owners">' + shown.map(function (o) {
      var s = pr.ost[o], kind = s.st === 'ok' ? 'ok' : cr[o] === 'CHANGES_REQUESTED' ? 'cr' : s.st, tip = kind === 'ok' ? '已批准' : kind === 'cr' ? '要求修改' : kind === 'seen' ? '已评审，名下文件未批准' : '未响应';
      var sole = s.st !== 'ok' && pr.groups.some(function (g) { return g.st !== 'ok' && g.owners.length === 1 && g.owners[0] === o; });
      return '<a class="chip ' + kind + (sole ? ' sole' : '') + '" href="' + q('queue', { pending: nameOf(o) }) + '" title="' + tip + '。查看该 owner 的待处理 PR">@<span>' + esc(nameOf(o)) + '</span><i class="g"></i></a>';
    }).join('') + (rest > 0 ? '<button type="button" class="chip expand" data-act="more" aria-label="显示其余 ' + rest + ' 个 owner">+' + rest + '</button>' : '') + '</div>';
  }
  function prCell(pr) {
    return '<td class="sticky-col"><div class="pr"><span class="no">#' + pr.n + '</span><span class="t"><a href="' + prUrl(pr) + '" target="_blank" rel="noopener">' + esc(pr.title) + '</a></span><a class="fl" href="' + prUrl(pr, '/files') + '" target="_blank" rel="noopener">Files</a></div></td>';
  }
  function normalHead(f) {
    return '<thead><tr><th class="sticky-col" scope="col">PR</th><th scope="col">作者</th>' + thSort('wait', '已存在', f, 'n') + '<th scope="col">状态</th><th scope="col">owner</th><th scope="col">ci-gate</th>' + thSort('size', '改动规模', f, 'n') + '</tr></thead>';
  }
  function normalRow(pr) {
    return '<tr data-pr="' + pr.n + '">' + prCell(pr) + authorCell(pr) + '<td class="n">' + days(pr.ageDays) + (pr.sinceReview ? '<br><span class="sub">有新提交</span>' : '') + '</td><td>' + stChip(pr.state) +
      (pr.hints && pr.hints.length ? '<br><span class="sub">' + esc(pr.hints.join('，')) + '</span>' : '') + '</td>' +
      '<td>' + (pr.owners.length ? ownerChips(pr, expanded[pr.n] ? 99 : 6) : '<span class="dash">无待批准的 owner</span>') + '</td>' + ciCell(pr) + sizeCell(pr) + '</tr>';
  }
  function shortPath(p) { return p.split('/').slice(-2).join('/'); }
  function reasonCell(pr, login) {
    var who = key(login), mine = pr.reviews.filter(function (x) { return x.who === who; }), last = mine.length ? mine[mine.length - 1].state : '';
    return '<td><div class="reason">' + reasons(pr, who).map(function (k) {
      var t = REASON[k];
      if (k === 'recheck') t += '（上次：' + (last === 'APPROVED' ? '批准' : last === 'CHANGES_REQUESTED' ? '要求修改' : '仅评论') + '）';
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
    if (!isM && !isO) return '<p class="result" data-od-id="queue-summary">@' + esc(nameOf(login)) + ' 不是 CODEOWNERS owner，也不在 Committers 名单中。</p>';
    if (c.owner) bits.push('待 owner 批准 ' + c.owner + (c.sole ? ' 个（其中仅其可批准 ' + c.sole + ' 个）' : ' 个') + '，最长 ' + c.oldest + ' 天');
    if (c.recheck) bits.push('待复审 ' + c.recheck + ' 个');
    if (c.requested) bits.push('待响应评审请求 ' + c.requested + ' 个');
    return '<p class="result" data-od-id="queue-summary"><b>@' + esc(nameOf(login)) + '</b><span>' + (isO ? 'codeowner' : '') + (isO && isM ? '，' : '') + (isM ? 'maintainer' : '') + '</span><span>' + (bits.length ? '待处理：' + bits.join('；') : '暂无待处理 PR') + '</span></p>';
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
      '<p class="result"><span>' + (total ? '共 ' + fmt(total) + ' 个 PR' + (total > PER ? '，第 ' + fmt((f.page - 1) * PER + 1) + ' 到 ' + fmt(Math.min(f.page * PER, total)) + ' 个' : '') : '共 0 个 PR') + '</span></p>';
    if (!total) {
      html += emptyBox('无符合条件的 PR', '筛选条件：' + (describeFilters(f).join('，') || '无') + '。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button><a class="btn" href="#/overview">返回概览</a>');
    } else {
      html += '<div class="tbl-wrap" data-od-id="queue-table"><table>' + (pend ? '<thead><tr>' + thSort('number', 'PR', f, 'sticky-col') + '<th scope="col">待处理原因</th>' + thSort('wait', '已等待', f, 'n') + '<th scope="col">状态</th><th scope="col">相关文件</th><th scope="col">作者</th><th scope="col">ci-gate</th>' + thSort('size', '改动规模', f, 'n') + '</tr></thead>' : normalHead(f)) +
        '<tbody>' + rows.map(function (pr) { return pend ? pendRow(pr, f.pending) : normalRow(pr); }).join('') + '</tbody></table></div>' + pager(f, total, pages);
    }
    paint(el, 'q-body', '<p class="lede">待处理的全部 PR。</p>' + filterBar(f), html, keepBar);
  }

  // ===== 人员表 =====
  function personCell(login, isM, isO) {
    var tags = [];
    if (isM) tags.push('<span class="tag blue">maintainer</span>');
    if (isO) tags.push('<span class="tag blue">codeowner</span>');
    return '<td class="sticky-col"><div class="person"><a href="' + q('queue', { pending: nameOf(login) }) + '" title="查看 @' + esc(nameOf(login)) + ' 的待处理 PR">@' + esc(nameOf(login)) + '</a><div class="roles">' + tags.join('') + '</div></div></td>';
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
  function spark(values, w) {
    var W = 104, H = 24, last = values.length - 1, max = Math.max.apply(null, values) || 1;
    var x = function (i) { return (last ? i * W / last : W / 2).toFixed(1); };
    var y = function (v) { return (H - 2 - v / max * (H - 4)).toFixed(1); };
    var pts = values.map(function (v, i) { return x(i) + ',' + y(v); }).join(' ');
    var labels = SUM.people.trend[w.u], unit = TREND_UNIT[w.u];
    var dot = last ? '' : '<circle cx="' + x(0) + '" cy="' + y(values[0]) + '" r="2" fill="var(--fg)"/>';
    return '<svg viewBox="0 0 ' + W + ' ' + H + '" aria-hidden="true"><title>' + labels[labels.length - 1] + ' 之前 ' + values.length + ' ' + (w.u === 'd' ? '天' : w.u === 'w' ? '周' : '个月') + '</title><polyline points="' + pts + '" fill="none" stroke="var(--fg)" stroke-width="1.5" stroke-linejoin="round"/>' + dot + '</svg><span class="sr-only">' + unit + ' ' + Math.min.apply(null, values) + ' 到 ' + max + ' 个</span>';
  }
  function trendOf(r, w) { return w.n ? r.tr[w.u].slice(-w.n) : r.tr.m; }
  // The trend line sorts by the total of what it shows.
  function actVal(r, k) { return k === 'ireplies' ? r.iw : k === 'trend' ? r.t.reduce(function (a, b) { return a + b; }, 0) : k in r.v ? (k === 'sub' ? (r.v.reviews ? r.v.sub / r.v.reviews : null) : r.v[k]) : r[k]; }
  function actHead(f) {
    return thSort('reviews', 'review', f, 'n') + thSort('ap', 'approve', f, 'n') + thSort('cr', 'request changes', f, 'n') + thSort('sub', '有效 review 占比', f, 'n') + thSort('inline', '行内评论', f, 'n');
  }
  function windowField(id, w) {
    return '<div class="field"><span class="sr-only" id="' + id + '">统计窗口</span><div class="seg" role="group" aria-labelledby="' + id + '">' + WINDOWS.map(function (o) { return '<button type="button" data-act="window" data-w="' + o.d + '" aria-pressed="' + (w === o ? 'true' : 'false') + '">' + o.l + '</button>'; }).join('') + '</div></div>';
  }
  // The cells of the review columns, in the order of their headers:
  // reviews, approve, request changes, the ratio, inline comments,
  // ``middle``, merges, ``late``, the trend line.
  function actCells(r, w, middle, late) {
    return '<td class="n">' + fmt(r.v.reviews) + '</td><td class="n">' + fmt(r.v.ap) + '</td><td class="n">' + fmt(r.v.cr) + '</td>' + ratioCell(r.v.sub, r.v.reviews) +
      '<td class="n">' + fmt(r.v.inline) + '</td>' + middle + '<td class="n">' + fmt(r.v.merges) + '</td>' + late + '<td class="spark">' + spark(trendOf(r, w), w) + '</td>';
  }
  function subCounts(c, kind) {
    var sub = [];
    if (c.owner) sub.push(c.owner + ' 个待批准');
    if (c.recheck) sub.push(c.recheck + ' 个待复审');
    if (kind && c.requested) sub.push(c.requested + ' 个待响应请求');
    return sub;
  }
  // The PRs that wait for each person and are at most ``days`` old. Without a
  // window the counts collected for every open PR are used.
  function pendingWithin(days) {
    if (!days) return null;
    var out = {};
    PRS.forEach(function (pr) {
      if (pr.ageDays > days) return;
      Object.keys(pr.pending || {}).forEach(function (login) {
        var why = pr.pending[login], c = out[login] || (out[login] = { total: 0, owner: 0, sole: 0, recheck: 0, requested: 0, oldest: 0 });
        c.total++;
        if (why.indexOf('owner') >= 0 || why.indexOf('owner_sole') >= 0) { c.owner++; c.oldest = Math.max(c.oldest, pr.ageDays); }
        if (why.indexOf('owner_sole') >= 0) c.sole++;
        if (why.indexOf('recheck') >= 0) c.recheck++;
        if (why.indexOf('requested') >= 0) c.requested++;
      });
    });
    return out;
  }
  // One row per owner and per committer: a person who is both has one row.
  function peopleRows() {
    var rows = {};
    (SUM.people.owners || []).forEach(function (o) { rows[o.login] = { login: o.login, name: o.name, isM: false, isO: true, rules: o.rules, win: o.win, tr: o.tr, iw: o.iw, pending: o.pending }; });
    (SUM.people.maintainers || []).forEach(function (m) {
      var row = rows[m.login];
      if (row) { row.isM = true; row.pending = m.pending; row.win = m.win; row.tr = m.tr; row.iw = m.iw; }
      else rows[m.login] = { login: m.login, name: m.name, isM: true, isO: false, rules: 0, win: m.win, tr: m.tr, iw: m.iw, pending: m.pending };
    });
    return Object.values(rows);
  }
  function renderPeople(el, p, keepBar) {
    var w = windowOf(p);
    var f = { q: (p.q || '').toLowerCase(), role: p.role || '', sort: p.sort || 'reviews', dir: p.dir || DEFAULT_DIR[p.sort || 'reviews'] };
    var within = pendingWithin(w.d);
    var rows = peopleRows().map(function (r) {
      var p = within ? within[r.login] || { total: 0, owner: 0, recheck: 0, requested: 0 } : r.pending;
      return { login: r.login, name: r.name, isM: r.isM, isO: r.isO, rules: r.rules, tr: r.tr, t: trendOf(r, w), v: r.win[w.d], iw: (r.iw || {})[w.d] || 0, pending: p.total, owner: p.owner, recheck: p.recheck, requested: p.requested };
    }).filter(function (r) { return (!f.q || r.login.indexOf(f.q) >= 0 || r.name.toLowerCase().indexOf(f.q) >= 0) && (!f.role || (f.role === 'm' ? r.isM : r.isO)); })
      .sort(bySort(f, function (r, k) { return k === 'pending' ? r.pending : actVal(r, k); }));
    var head = '<thead><tr><th class="sticky-col" scope="col">账号</th>' + thSort('pending', '待处理', f, 'n') + actHead(f) + thSort('resp', '首次评审中位时长', f, 'n') + thSort('merges', 'merge', f, 'n') + thSort('ireplies', 'issue 回复', f, 'n') + thSort('rules', '规则数', f, 'n') + thSort('trend', w.t, f, 'n') + '</tr></thead>';
    var bar = '<div class="filters" data-od-id="people-filters"><div class="field"><label for="p-q">搜索</label><input id="p-q" type="search" data-f="q" placeholder="账号" value="' + esc(p.q || '') + '"></div>' +
      sel('p-role', '身份', 'role', opt('', '全部身份', f.role) + opt('m', 'maintainer', f.role) + opt('o', 'codeowner', f.role)) + windowField('p-wl', w) + '</div>';
    var html = rows.length ? '<p class="result"><span>' + rows.length + ' 人</span><span>有效 review：正文非空或含行内评论。</span></p>' +
      '<div class="tbl-wrap" data-od-id="people-table"><table>' + head + '<tbody>' + rows.map(function (r) {
        var sub = subCounts(r, true);
        return '<tr>' + personCell(r.login, r.isM, r.isO) +
          '<td class="n"><div class="cell2"><b>' + fmt(r.pending) + '</b>' + (sub.length ? '<span class="sub">' + sub.join('，') + '</span>' : '') + '</div></td>' +
          actCells(r, w, '<td class="n">' + dur(r.v.resp) + '</td>', '<td class="n">' + fmt(r.iw) + '</td><td class="n">' + (r.rules ? r.rules : '<span class="dash">—</span>') + '</td>') + '</tr>';
      }).join('') + '</tbody></table></div>' : emptyBox('无符合条件的人', '请调整搜索条件。', '<button type="button" class="btn dark" data-act="clear">清除筛选</button>') +
      '<p class="note">首次评审中位时长：其评审过的 PR 从创建到首次 review 的中位时长。不计机器人和作者本人的 review。</p>';
    paint(el, 'p-body', bar, html, keepBar);
  }

  // ===== 加载、空、错误、过期四种状态 =====
  function rep(n, s) { return new Array(n + 1).join(s); }
  function emptyBox(title, body, acts) { return '<div class="state-box" data-od-id="empty-state"><div class="empty"><h3>' + title + '</h3><p>' + body + '</p><div class="acts">' + acts + '</div></div></div>'; }
  function noDataBox() {
    return emptyBox('暂无数据', '首次采集完成后显示。', '<button type="button" class="btn dark" data-act="retry">重新加载</button><a class="btn" href="' + ACTIONS_URL + '">采集运行记录</a>');
  }
  function errorBox() {
    return '<div class="err" role="alert" data-od-id="error-state"><h3>数据加载失败</h3><p>' + esc(LOAD_ERROR) + '</p><p>可能原因：网络中断，或最近一次采集未生成数据文件。筛选条件已保留。</p><div class="acts"><button type="button" class="btn dark" data-act="retry">重试</button><a class="btn" href="' + ACTIONS_URL + '">采集运行记录</a></div></div>';
  }
  function skeletonFor(tab) {
    var sk = function (w) { return '<span class="sk" style="width:' + w + '"></span>'; };
    var cols = tab === 'people' ? 12 : tab === 'issues' ? 8 : 7;
    var table = '<div class="tbl-wrap" aria-hidden="true"><table><thead><tr>' + rep(cols, '<th>' + sk('70%') + '</th>') + '</tr></thead><tbody>' + rep(10, '<tr>' + rep(cols, '<td>' + sk('80%') + '</td>') + '</tr>') + '</tbody></table></div>';
    var top = tab === 'overview'
      ? '<div aria-hidden="true"><div class="sk h32" style="width:200px"></div><div class="sk h28" style="margin-top:16px"></div><div class="sk" style="width:40%;margin-top:24px"></div></div>'
      : '<div class="filters" aria-hidden="true">' + rep(5, '<div class="sk h32" style="width:140px"></div>') + '</div>';
    return '<p class="status" role="status"><span id="slow">加载数据中…</span></p>' + top + table;
  }

  // ===== 事件 =====
  var typed = {};
  function onField(e) {
    var c = e.target.closest ? e.target.closest('[data-f]') : null;
    if (!c) return;
    var route = parseHash(), p = route.params, name = c.getAttribute('data-f'), isText = c.tagName === 'INPUT';
    // 输入框失焦时的 change 只是确认已经处理过的输入：不重绘，否则会吞掉用户正在点的这一下
    if (e.type === 'change' && isText && typed[name] === c.value) return;
    if (isText) typed[name] = c.value;
    p[name] = c.value;
    if (route.tab === 'queue' || route.tab === 'issues') p.page = 1;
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
    if (act === 'retry') { load(); return; }
    if (act === 'clear') { var keep = {}; if ((route.tab === 'queue' || route.tab === 'issues') && p.sort) { keep.sort = p.sort; keep.dir = p.dir; } go(route.tab, keep, false); return; }
    if (act === 'page') { p.page = b.getAttribute('data-page'); pendingFocus = '.pager [aria-current="page"]'; go(route.tab, p, false); window.scrollTo(0, 0); return; }
    if (act === 'more') {
      n = b.closest('tr').getAttribute('data-pr');
      expanded[+n] = true;
      pendingFocus = 'tr[data-pr="' + n + '"] .owners .chip:last-of-type';
      render();
      return;
    }
    if (act === 'period') { p.period = b.getAttribute('data-p'); go(route.tab, p, false); return; }
    if (act === 'iperiod') { p.iperiod = b.getAttribute('data-p'); go(route.tab, p, false); return; }
    if (act === 'window') { p.window = b.getAttribute('data-w'); go(route.tab, p, false); return; }
    if (act === 'sort') {
      key = b.getAttribute('data-key');
      cur = p.sort || (route.tab === 'people' ? 'reviews' : route.tab === 'issues' ? 'updated' : 'wait');
      if (cur === key) p.dir = (p.dir || DEFAULT_DIR[key] || 'desc') === 'asc' ? 'desc' : 'asc';
      else { p.sort = key; p.dir = DEFAULT_DIR[key]; }
      if (route.tab === 'queue' || route.tab === 'issues') p.page = 1;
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
