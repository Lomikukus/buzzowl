/* Agents timeline — a git-branch-history view of agent runs.
 *
 * Time runs left → right; every run is one lane (a row). A run started by
 * another run branches off its parent's lane at the moment it was fired; a run
 * built from other runs' results (the product match after the summary and the
 * news run) is drawn as a merge of their lanes. Tool calls are the commits on a
 * lane: dots at the time they happened, documents written as larger diamonds.
 *
 * Runs are grouped into flows (connected by branches and merges). Flows are
 * stacked newest first, each on its own time axis with idle stretches folded,
 * so a seven-minute run is readable next to a two-day-old one.
 *
 * Everything is built with createElementNS + textContent: run subjects, tasks
 * and step labels come from agents and web pages and are never parsed as HTML.
 *
 *   AgentTimeline.render(container, lanes, {now, selectedId, selectedStep, onSelect, onHover})
 */
(function () {
  'use strict';

  var NS = 'http://www.w3.org/2000/svg';
  var LABEL_W = 260, ROW_H = 32, HEAD_H = 24, FLOW_GAP = 14, PAD_R = 28, PAD_L = 14;
  var GAP_W = 30, FOLD_AFTER_S = 300, K_MAX = 2.5;

  var STATUS_COLOR = {
    running: 'var(--tl-running, #569cd6)', pending: 'var(--tl-pending, #8d8d8d)',
    done: 'var(--tl-done, #3fb68b)', failed: 'var(--tl-failed, #f14c4c)',
    cancelled: 'var(--tl-cancelled, #a0a0a0)',
  };
  var KIND_COLOR = {
    search: '#6cb6ff', fetch: '#e0a060', kb: '#c586c0', write: '#3fb68b',
    spawn: '#e5c07b', action: '#f78c6c', steer: '#7a7a7a', think: '#9aa0a6', other: '#9aa0a6',
  };
  var KIND_LABEL = {
    search: 'web search', fetch: 'page fetched', kb: 'knowledge base', write: 'document written',
    spawn: 'started a run', action: 'changed a record', steer: 'steering', think: 'queue task', other: 'other tool',
  };
  var TYPE_COLOR = {
    research: '#569cd6', osint: '#4fc1ff', match_synthesis: '#3fb68b', pain_point_research: '#73c991',
    monitor: '#c586c0', source_monitor: '#c586c0', market_monitor: '#c586c0', focus_osint: '#c586c0',
    orchestrate: '#dcdcaa', research_prep: '#dcdcaa', orchestrator: '#dcdcaa',
    contact_extraction: '#ce9178', people_search: '#ce9178', enrichment: '#ce9178',
    product_research: '#d7ba7d', product_deep_research: '#d7ba7d', market_news: '#9cdcfe',
  };

  function svg(tag, attrs, parent) {
    var e = document.createElementNS(NS, tag);
    if (attrs) for (var k in attrs) if (attrs[k] != null) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }
  function text(parent, x, y, str, attrs) {
    var t = svg('text', Object.assign({ x: x, y: y }, attrs || {}), parent);
    t.textContent = str;
    return t;
  }
  function ms(iso) { return iso ? Date.parse(iso) : NaN; }
  function clip(s, n) { s = s == null ? '' : String(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; }

  function fmtDur(s) {
    s = Math.max(0, Math.round(s || 0));
    if (s < 60) return s + 's';
    if (s < 3600) return Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's';
    if (s < 86400) return Math.floor(s / 3600) + 'h ' + String(Math.floor((s % 3600) / 60)).padStart(2, '0') + 'm';
    return Math.floor(s / 86400) + 'd ' + Math.floor((s % 86400) / 3600) + 'h';
  }
  function fmtWhen(t) {
    var d = new Date(t), now = new Date();
    var hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
    if (d.toDateString() === now.toDateString()) return 'today ' + hm;
    var y = new Date(now); y.setDate(now.getDate() - 1);
    if (d.toDateString() === y.toDateString()) return 'yesterday ' + hm;
    return d.toLocaleDateString([], { day: 'numeric', month: 'short' }) + ' ' + hm;
  }
  function typeLabel(t) { return String(t || 'agent').replace(/_/g, ' '); }
  function subjectLabel(l) {
    if (!l.subject) return '—';
    if (l.subject === 'org') return 'all clients';
    return l.subject;
  }

  // ── flows: connected components over branches and merges ──────────────────
  function buildFlows(lanes, nowMs) {
    var byId = new Map();
    lanes.forEach(function (l) {
      byId.set(l.id, l);
      l._s = ms(l.created_at);
      l._e = l.completed_at ? ms(l.completed_at) : (l.status === 'running' || l.status === 'pending' ? nowMs : l._s);
      if (!(l._e >= l._s)) l._e = l._s;
    });
    var up = new Map();
    function find(x) { while (up.get(x) !== x) { up.set(x, up.get(up.get(x))); x = up.get(x); } return x; }
    function join(a, b) { a = find(a); b = find(b); if (a !== b) up.set(a, b); }
    lanes.forEach(function (l) { up.set(l.id, l.id); });
    lanes.forEach(function (l) {
      l._parent = (l.parent_id != null && byId.has(l.parent_id)) ? l.parent_id : null;
      l._merges = (l.merge_ids || []).filter(function (m) { return byId.has(m); });
      if (l._parent != null) join(l.id, l._parent);
      l._merges.forEach(function (m) { join(l.id, m); });
    });
    var groups = new Map();
    lanes.forEach(function (l) {
      var r = find(l.id);
      if (!groups.has(r)) groups.set(r, []);
      groups.get(r).push(l);
    });

    var flows = [];
    groups.forEach(function (members) {
      var inFlow = new Set(members.map(function (m) { return m.id; }));
      var kids = new Map();
      members.forEach(function (m) {
        if (m._parent != null) {
          if (!kids.has(m._parent)) kids.set(m._parent, []);
          kids.get(m._parent).push(m);
        }
      });
      kids.forEach(function (arr) { arr.sort(function (a, b) { return a._s - b._s || a.id - b.id; }); });
      var order = [], placed = new Set();
      function visit(n, depth) {
        if (placed.has(n.id)) return;
        placed.add(n.id); n._depth = depth; order.push(n);
        (kids.get(n.id) || []).forEach(function (c) { visit(c, depth + 1); });
      }
      var roots = members.filter(function (m) { return m._parent == null && !m._merges.length; })
        .sort(function (a, b) { return a._s - b._s || a.id - b.id; });
      roots.forEach(function (r) { visit(r, 0); });
      // merge-only runs go below all of their inputs
      var mergeOnly = members.filter(function (m) { return m._parent == null && m._merges.length; })
        .sort(function (a, b) { return a._s - b._s; });
      var progress = true;
      while (progress) {
        progress = false;
        mergeOnly.forEach(function (m) {
          if (placed.has(m.id)) return;
          if (m._merges.every(function (i) { return placed.has(i) || !inFlow.has(i); })) {
            var d = Math.max.apply(null, m._merges.map(function (i) { return (byId.get(i)._depth || 0); }));
            visit(m, Math.min(d + 1, 4)); progress = true;
          }
        });
      }
      members.forEach(function (m) { if (!placed.has(m.id)) visit(m, 0); });

      var start = Math.min.apply(null, members.map(function (m) { return m._s; }));
      var end = Math.max.apply(null, members.map(function (m) { return m._e; }));
      flows.push({ lanes: order, start: start, end: end,
                   active: members.some(function (m) { return m.status === 'running' || m.status === 'pending'; }) });
    });
    flows.sort(function (a, b) { return (b.active - a.active) || (b.end - a.end); });
    return flows;
  }

  // ── a flow's time axis: linear inside busy stretches, idle stretches folded ─
  function buildScale(flow, width) {
    var iv = flow.lanes.map(function (l) { return [l._s, Math.max(l._e, l._s)]; })
      .sort(function (a, b) { return a[0] - b[0]; });
    var segs = [];
    iv.forEach(function (p) {
      var last = segs[segs.length - 1];
      if (last && p[0] - last[1] <= FOLD_AFTER_S * 1000) last[1] = Math.max(last[1], p[1]);
      else segs.push([p[0], p[1]]);
    });
    var active = segs.reduce(function (s, g) { return s + (g[1] - g[0]); }, 0) / 1000;
    var avail = Math.max(width - (segs.length - 1) * GAP_W, 60);
    var k = Math.min(avail / Math.max(active, 1), K_MAX);
    var offs = [], acc = 0;
    segs.forEach(function (g, i) { offs.push(acc); acc += (g[1] - g[0]) / 1000 * k + GAP_W; });
    function x(t) {
      for (var i = 0; i < segs.length; i++) {
        if (t <= segs[i][1] || i === segs.length - 1) {
          var tt = Math.min(Math.max(t, segs[i][0]), segs[i][1]);
          if (t < segs[i][0] && i > 0) return offs[i] - GAP_W / 2;
          return offs[i] + (tt - segs[i][0]) / 1000 * k;
        }
      }
      return 0;
    }
    var gaps = [];
    for (var i = 1; i < segs.length; i++) {
      gaps.push({ x: offs[i] - GAP_W / 2, seconds: (segs[i][0] - segs[i - 1][1]) / 1000 });
    }
    return { x: x, gaps: gaps, k: k };
  }

  function laneMeta(l) {
    var parts = [l.status === 'pending' ? 'waiting for a slot' : l.status, fmtDur(l.duration_s)];
    if (l.step_count) parts.push(l.step_count + ' step' + (l.step_count === 1 ? '' : 's'));
    if (l.docs && l.docs.length) parts.push(l.docs.length + ' doc' + (l.docs.length === 1 ? '' : 's'));
    return parts.join(' · ');
  }

  function stepTip(l, s) {
    var t = s.ts ? new Date(s.ts).toLocaleTimeString([], { hour12: false }) : '';
    var head = (s.doc ? 'document · ' + (s.doc.type || '') : s.tool) + (t ? '  ' + t : '');
    return head + '\n' + (s.doc ? s.doc.title : (s.label || '')) + '\n' + typeLabel(l.agent_type) + ' · ' + subjectLabel(l);
  }

  function render(container, lanes, opts) {
    opts = opts || {};
    var nowMs = opts.now ? Date.parse(opts.now) : Date.now();
    var width = Math.max(container.clientWidth, 640);
    var graphW = width - LABEL_W - PAD_L - PAD_R;
    var flows = buildFlows(lanes, nowMs);

    var height = flows.reduce(function (h, f) { return h + HEAD_H + f.lanes.length * ROW_H + FLOW_GAP; }, 8);
    var root = svg('svg', { width: width, height: Math.max(height, 40), class: 'tl-svg', role: 'img',
                            'aria-label': 'Agent runs timeline' });
    svg('rect', { x: LABEL_W, y: 0, width: width - LABEL_W, height: Math.max(height, 40), class: 'tl-graph-bg' }, root);

    var rowY = new Map(), gx = LABEL_W + PAD_L, y = 6;
    var links = svg('g', { class: 'tl-links' });   // drawn under the lanes, filled below
    var laneLayer = svg('g', { class: 'tl-lanes' });

    flows.forEach(function (flow, fi) {
      var scale = buildScale(flow, graphW);
      var X = function (t) { return gx + scale.x(t); };
      // flow header
      var head = svg('g', { class: 'tl-flow-head' }, laneLayer);
      svg('line', { x1: 0, x2: width, y1: y + 0.5, y2: y + 0.5, class: 'tl-flow-rule' }, head);
      var subjects = [];
      flow.lanes.forEach(function (l) { var s = subjectLabel(l); if (s !== '—' && subjects.indexOf(s) < 0) subjects.push(s); });
      // a client's name reads better than "all clients" as the flow title
      subjects.sort(function (a, b) { return (a === 'all clients') - (b === 'all clients'); });
      text(head, 10, y + 16, clip((subjects.length ? subjects : ['—']).slice(0, 2).join(', ') + (subjects.length > 2 ? ' +' + (subjects.length - 2) : ''), 34),
           { class: 'tl-flow-title' });
      text(head, gx, y + 16, fmtWhen(flow.start) + '  ·  ' + flow.lanes.length + ' run' +
           (flow.lanes.length === 1 ? '' : 's') + '  ·  ' + fmtDur((flow.end - flow.start) / 1000),
           { class: 'tl-flow-meta' });
      scale.gaps.forEach(function (g) {
        var gxp = gx + g.x;
        svg('line', { x1: gxp, x2: gxp, y1: y + HEAD_H, y2: y + HEAD_H + flow.lanes.length * ROW_H, class: 'tl-fold' }, head);
        text(head, gxp, y + HEAD_H - 3, '⋯ ' + fmtDur(g.seconds), { class: 'tl-fold-label', 'text-anchor': 'middle' });
      });
      y += HEAD_H;

      flow.lanes.forEach(function (l) {
        var top = y, mid = y + ROW_H / 2;
        rowY.set(l.id, { mid: mid, X: X, lane: l });
        var g = svg('g', { class: 'tl-lane st-' + l.status + (opts.selectedId === l.id ? ' selected' : ''),
                           'data-run': l.id, tabindex: 0 }, laneLayer);
        svg('rect', { x: 0, y: top, width: width, height: ROW_H, class: 'tl-row-bg' }, g);
        // label column
        var ind = 10 + Math.min(l._depth || 0, 4) * 12;
        if (l._depth) text(g, ind - 10, top + 13, l._merges.length && l._parent == null ? '⤙' : '↳', { class: 'tl-tree' });
        var chip = svg('g', { class: 'tl-chip' }, g);
        var tl = clip(typeLabel(l.agent_type), 16);
        var cw = tl.length * 5.6 + 10;
        svg('rect', { x: ind, y: top + 4, width: cw, height: 12, rx: 2,
                      fill: TYPE_COLOR[l.agent_type] || '#888', 'fill-opacity': 0.18,
                      stroke: TYPE_COLOR[l.agent_type] || '#888', 'stroke-opacity': 0.5 }, chip);
        text(chip, ind + 5, top + 13, tl, { class: 'tl-chip-text', fill: TYPE_COLOR[l.agent_type] || '#aaa' });
        text(g, ind + cw + 6, top + 13, clip(subjectLabel(l), Math.max(8, Math.floor((LABEL_W - ind - cw - 14) / 6))),
             { class: 'tl-subject' });
        text(g, ind, top + 27, laneMeta(l), { class: 'tl-meta st-text-' + l.status });

        // the lane
        var xs = X(l._s), xe = Math.max(X(l._e), xs + 2);
        var col = STATUS_COLOR[l.status] || STATUS_COLOR.pending;
        svg('line', { x1: xs, x2: xe, y1: mid, y2: mid, stroke: col, class: 'tl-line st-line-' + l.status }, g);
        // start: a merge commit has two rings
        if (l._merges.length) svg('circle', { cx: xs, cy: mid, r: 7, class: 'tl-merge-ring', stroke: col }, g);
        svg('circle', { cx: xs, cy: mid, r: 4.2, class: 'tl-start', stroke: col }, g);
        // end
        if (l.status === 'done') svg('circle', { cx: xe, cy: mid, r: 4.2, fill: col, class: 'tl-end' }, g);
        else if (l.status === 'failed') {
          svg('path', { d: 'M' + (xe - 4) + ' ' + (mid - 4) + 'L' + (xe + 4) + ' ' + (mid + 4) + 'M' + (xe + 4) + ' ' + (mid - 4) +
                        'L' + (xe - 4) + ' ' + (mid + 4), stroke: col, class: 'tl-x' }, g);
        } else if (l.status === 'cancelled') {
          svg('rect', { x: xe - 3.5, y: mid - 3.5, width: 7, height: 7, fill: col, class: 'tl-end' }, g);
        } else if (l.status === 'running') {
          svg('circle', { cx: xe, cy: mid, r: 4.5, fill: col, class: 'tl-head' }, g);
          svg('circle', { cx: xe, cy: mid, r: 4.5, fill: 'none', stroke: col, class: 'tl-head-ping' }, g);
        }

        // steps (commits)
        var occupied = [];
        var steps = l.steps || [];
        var labelled = steps.map(function (s) {
          var pri = s.doc ? 0 : s.kind === 'spawn' ? 1 : (s.kind === 'search' || s.kind === 'fetch') ? 2 : 3;
          return { s: s, pri: pri };
        }).sort(function (a, b) { return a.pri - b.pri || a.s.i - b.s.i; });
        var stepG = svg('g', { class: 'tl-steps' }, g);
        steps.forEach(function (s) {
          var sx = Math.min(Math.max(X(ms(s.ts)), xs), xe);
          s._x = sx;
          var c = KIND_COLOR[s.kind] || KIND_COLOR.other;
          var dot;
          if (s.doc) {
            dot = svg('rect', { x: sx - 4.5, y: mid - 4.5, width: 9, height: 9, transform: 'rotate(45 ' + sx + ' ' + mid + ')',
                                fill: c, class: 'tl-dot tl-doc' + (opts.selectedId === l.id && opts.selectedStep === s.i ? ' sel' : '') }, stepG);
          } else if (s.kind === 'spawn') {
            dot = svg('circle', { cx: sx, cy: mid, r: 4, fill: 'var(--c-ink, #111)', stroke: c, 'stroke-width': 2,
                                  class: 'tl-dot' + (opts.selectedId === l.id && opts.selectedStep === s.i ? ' sel' : '') }, stepG);
          } else {
            dot = svg('circle', { cx: sx, cy: mid, r: 2.8, fill: c,
                                  class: 'tl-dot' + (opts.selectedId === l.id && opts.selectedStep === s.i ? ' sel' : '') }, stepG);
          }
          dot.setAttribute('data-step', s.i);
        });
        // labels above the lane where they fit; documents first
        labelled.forEach(function (o) {
          var s = o.s;
          if (o.pri > 2 || s._x == null) return;
          var str = clip(s.doc ? s.doc.title.replace(/ \[Pi\]$/, '') : s.label, s.doc ? 30 : 22);
          if (!str) return;
          var w = str.length * 5.3 + 4, x0 = s._x - 3, x1 = x0 + w;
          if (x1 > width - 4) return;
          if (occupied.some(function (r) { return x0 < r[1] && x1 > r[0]; })) return;
          occupied.push([x0, x1]);
          text(stepG, s._x - 2, mid - 6.5, str, { class: 'tl-step-label' + (s.doc ? ' doc' : '') });
        });
        if (l.steps_truncated) text(g, xe + 8, mid + 3, '+' + l.steps_truncated + ' more', { class: 'tl-more' });
        y += ROW_H;
      });

      // "now" marker for flows with live runs
      if (flow.active) {
        var nx = X(nowMs);
        svg('line', { x1: nx, x2: nx, y1: y - flow.lanes.length * ROW_H, y2: y, class: 'tl-now' }, laneLayer);
        text(laneLayer, nx + 3, y - flow.lanes.length * ROW_H + 9, 'now', { class: 'tl-now-label' });
      }
      y += FLOW_GAP;
    });

    // branches and merges
    rowY.forEach(function (info, id) {
      var l = info.lane;
      if (l._parent != null && rowY.has(l._parent)) {
        var p = rowY.get(l._parent);
        var xf = info.X(l.fork_ts ? ms(l.fork_ts) : l._s);
        var xc = info.X(l._s);
        var y0 = p.mid, y1 = info.mid, R = 7, dir = y1 > y0 ? 1 : -1;
        if (xc < xf + R) xc = xf + R;
        var d = 'M' + xf + ' ' + y0 + 'L' + xf + ' ' + (y1 - dir * R) + 'Q' + xf + ' ' + y1 + ' ' + (xf + R) + ' ' + y1 + 'L' + xc + ' ' + y1;
        svg('path', { d: d, stroke: STATUS_COLOR[l.status] || '#888', class: 'tl-branch' + (l.inferred && l.inferred.indexOf('parent') >= 0 ? ' inferred' : '') }, links);
        svg('circle', { cx: xf, cy: y0, r: 2.6, fill: STATUS_COLOR[l.status] || '#888', class: 'tl-fork' }, links);
      }
      l._merges.forEach(function (mid) {
        if (!rowY.has(mid)) return;
        var src = rowY.get(mid), sl = src.lane;
        var xe = info.X(sl._e), xm = info.X(l._s), y0 = src.mid, y1 = info.mid;
        var dx = Math.max(16, (xm - xe) * 0.5);
        var d = 'M' + xe + ' ' + y0 + 'C' + (xe + dx) + ' ' + y0 + ' ' + (xm - dx) + ' ' + y1 + ' ' + (xm - 7) + ' ' + y1;
        svg('path', { d: d, stroke: STATUS_COLOR[sl.status] || '#888', class: 'tl-merge' + (l.inferred && l.inferred.indexOf('merge') >= 0 ? ' inferred' : '') }, links);
      });
    });
    root.appendChild(links);
    root.appendChild(laneLayer);

    // events: one delegated handler
    root.addEventListener('click', function (e) {
      var lane = e.target.closest('.tl-lane');
      if (!lane || !opts.onSelect) return;
      var st = e.target.getAttribute('data-step');
      opts.onSelect(Number(lane.getAttribute('data-run')), st != null ? Number(st) : null);
    });
    root.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      var lane = e.target.closest('.tl-lane');
      if (lane && opts.onSelect) { e.preventDefault(); opts.onSelect(Number(lane.getAttribute('data-run')), null); }
    });
    if (opts.onHover) {
      root.addEventListener('mousemove', function (e) {
        var lane = e.target.closest('.tl-lane');
        if (!lane) { opts.onHover(null); return; }
        var l = rowY.get(Number(lane.getAttribute('data-run'))).lane;
        var st = e.target.getAttribute('data-step');
        if (st != null) {
          var s = (l.steps || []).filter(function (x) { return x.i === Number(st); })[0];
          opts.onHover(s ? stepTip(l, s) : null, e);
        } else {
          opts.onHover(typeLabel(l.agent_type) + ' · ' + subjectLabel(l) + '\n' + laneMeta(l) + '\nstarted ' +
                       fmtWhen(l._s) + (l.trigger_type ? ' · ' + l.trigger_type : ''), e);
        }
      });
      root.addEventListener('mouseleave', function () { opts.onHover(null); });
    }

    container.replaceChildren(root);
    return { flows: flows.length, rows: rowY.size };
  }

  window.AgentTimeline = {
    render: render, fmtDur: fmtDur, fmtWhen: fmtWhen, typeLabel: typeLabel, subjectLabel: subjectLabel,
    KIND_COLOR: KIND_COLOR, KIND_LABEL: KIND_LABEL, STATUS_COLOR: STATUS_COLOR, TYPE_COLOR: TYPE_COLOR,
  };
})();
