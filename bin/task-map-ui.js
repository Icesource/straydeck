/* DD-055 Task Map UI.
 *
 * The Cockpit owns terminal/Card lifecycle. This module owns only the
 * disposable Task Map view state and renders into the existing three-pane work
 * surface. Keeping it here avoids adding another state domain to cockpit.html.
 */
(() => {
  'use strict';

  const S = {
    active: false,
    rootId: '',
    ownerId: '',
    mode: 'overview',
    expandedType: '',
    selectedId: '',
    data: null,
    loading: false,
    error: '',
    request: 0,
    poll: 0,
    disclosureInitialized: false,
  };
  let callbacks = {
    origin: () => location.origin === 'null' ? 'http://127.0.0.1:9876' : location.origin,
    notify: () => {},
    enterCard: () => {},
    openResource: () => false,
    onStateChange: () => {},
  };

  const esc = value => String(value == null ? '' : value)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const allResources = () => S.data ? [
    ...(S.data.resources || []),
    ...(S.data.history_resources || []),
    ...(S.data.research_resources || []),
    ...(S.data.unresolved_resources || []),
  ] : [];
  const byId = id => allResources().find(row => row.id === id);
  const typeClass = type => String(type || 'LINK').toLowerCase().replace(/[^a-z0-9-]/g, '');
  const roleLabel = role => ({
    requirement: '需求边界', design_basis: '设计依据', implementation: '实现交付',
    validation: '验证证据', release: '发布交付',
    research_evidence: '研究证据', incidental: '参考',
  })[role] || '任务资源';
  const PHASES = [
    { key: 'requirement', label: '需求', hint: '目标与验收边界' },
    { key: 'documentation', label: '设计 / 文档', hint: '方案、约束与说明' },
    { key: 'implementation', label: '实现', hint: '代码与配置交付' },
    { key: 'validation', label: '验证', hint: '评审、测试与证据' },
    { key: 'release', label: '发布', hint: '变更与部署交付' },
  ];
  const relationLabel = type => ({
    depends_on: '依赖', blocks: '阻塞', implements: '实现',
    validates: '验证', documents: '说明',
  })[type] || '关联';
  const phaseFor = row => {
    if (PHASES.some(phase => phase.key === row.phase)) return row.phase;
    if (row.role === 'requirement' || row.map_type === 'ISSUE') return 'requirement';
    if (row.role === 'design_basis' || row.map_type === 'DOC') return 'documentation';
    if (row.role === 'validation' || row.map_type === 'REPORT') return 'validation';
    if (row.role === 'release' || ['CR', 'DEPLOY'].includes(row.map_type)) return 'release';
    return 'implementation';
  };
  const statusText = row => {
    if (row.status) return row.status;
    if (row.status_bucket === 'done') return '已完成';
    if (row.status_bucket === 'bad') return '需要处理';
    if (row.status_bucket === 'pending') return '进行中';
    return '状态待同步';
  };
  const statusTone = row => ({
    bad: 'bad', done: 'ok', pending: 'warn', unknown: 'muted',
  })[row.status_bucket] || 'muted';
  const typeIcon = type => {
    const paths = {
      MR: '<circle cx="6" cy="5" r="2.4"/><circle cx="18" cy="8" r="2.4"/><circle cx="6" cy="19" r="2.4"/><path d="M6 7.5v9M8.5 7h3.5a6 6 0 0 1 6 6v2.5"/>',
      PR: '<circle cx="6" cy="5" r="2.4"/><circle cx="18" cy="8" r="2.4"/><circle cx="6" cy="19" r="2.4"/><path d="M6 7.5v9M8.5 7h3.5a6 6 0 0 1 6 6v2.5"/>',
      ISSUE: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.8v5.4M12 16.5h.01"/>',
      DOC: '<path d="M7 3.5h7l4 4V20.5H7zM14 3.5v4h4M10 12h5M10 15.5h5"/>',
      REPORT: '<path d="M5 19.5h14M7.5 16V11M12 16V6.5M16.5 16V9M7.5 7l3-2 3 1 3-2"/>',
      CR: '<path d="M7 17 17 7M10 7h7v7M6 5h5M5 6v13h13v-5"/>',
      DEPLOY: '<path d="M12 19V6M7.5 10.5 12 6l4.5 4.5M6 19h12"/>',
      CHANGE: '<path d="M5 8h14M5 16h14M9 5v6M15 13v6"/>',
      LINK: '<path d="M10 13.5 13.5 10M8.5 16H7a4 4 0 0 1 0-8h3M15.5 8H17a4 4 0 0 1 0 8h-3"/>',
    };
    return `<svg viewBox="0 0 24 24" aria-hidden="true">${paths[type] || '<circle cx="12" cy="12" r="2"/>'}</svg>`;
  };
  const gateLabel = (key, value) => {
    const labels = {
      comments: '评论', blocking_ci: '卡点 CI', review_evidence: '评审',
    };
    const values = {
      unknown: '待检查', failed: '失败', present: '已有意见',
      closed: '已闭环', passed: '通过', waived: '已说明豁免',
    };
    return `${labels[key]} ${values[value] || value || '待检查'}`;
  };

  function injectStyle() {
    if (document.getElementById('task-map-style')) return;
    const style = document.createElement('style');
    style.id = 'task-map-style';
    style.textContent = `
      .task-map-pane{display:flex;flex:1;min-width:0;min-height:0;overflow:hidden;background:#111217;color:var(--ink)}
      .task-map-pane[hidden]{display:none}
      .termbody.task-map-open .termstack,.termbody.task-map-open>.termshots{display:none!important}
      .termbody.task-map-open .termwork>.readerpane{display:none!important}
      .termbody.task-map-open .termwork{min-width:0}
      body.surface-mode .termmask.task-map-surface{--sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei",sans-serif;--mono:"SFMono-Regular","JetBrains Mono",Consolas,monospace}
      .termbox.task-map-active .termidentity{display:none}
      .tm-shell{display:flex;flex-direction:column;min-width:0;min-height:0;width:100%;height:100%;font-family:var(--sans)}
      .tm-topbar{height:40px;box-sizing:border-box;display:flex;align-items:center;padding:0 13px;border-bottom:1px solid rgba(255,255,255,.07);gap:10px;background:rgba(17,18,23,.94)}
      .tm-brand{font:700 8.5px/1 var(--mono);letter-spacing:.14em;color:var(--ink-faint)}
      .tm-scope{font-size:9.5px;color:var(--ink-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-scope b{color:var(--run);font-weight:650}
      .tm-modes{margin-left:auto;display:flex;gap:3px}
      .tm-mode{border:0;background:transparent;color:var(--ink-faint);font:9.5px var(--sans);padding:5px 8px;border-radius:5px;cursor:pointer}
      .tm-mode:hover{color:var(--ink);background:rgba(255,255,255,.045)}
      .tm-mode.on{color:var(--ink);background:rgba(255,255,255,.075)}
      .tm-scroll{flex:1;min-height:0;overflow:auto;padding:18px 24px 30px;scrollbar-width:thin;scrollbar-color:transparent transparent}
      .tm-scroll:hover{scrollbar-color:rgba(255,255,255,.14) transparent}
      .tm-scroll::-webkit-scrollbar{width:6px}.tm-scroll::-webkit-scrollbar-thumb{background:transparent;border-radius:10px}
      .tm-scroll:hover::-webkit-scrollbar-thumb{background:rgba(255,255,255,.14)}
      .tm-hero{min-height:96px;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:20px;padding:2px 0 17px;border-bottom:1px solid rgba(255,255,255,.075)}
      .tm-kicker{font:8.5px/1.4 var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--ink-faint);margin-bottom:6px}
      .tm-hero h1{font-size:25px;line-height:1.2;margin:0 0 7px;letter-spacing:-.02em;color:#ececf0}
      .tm-hero p{font-size:10.5px;line-height:1.6;margin:0;color:var(--ink-dim);max-width:720px}
      .tm-score{text-align:right;min-width:92px;align-self:center}.tm-score b{font:600 20px/1.1 var(--mono);color:#e8e8ec}.tm-score span{display:block;margin-top:5px;font-size:9px;color:var(--ink-faint)}
      .tm-state{display:inline-flex;align-items:center;gap:5px;margin-top:8px;font:8.5px var(--mono);color:var(--ink-faint)}
      .tm-state i{width:5px;height:5px;border-radius:50%;background:var(--done)}
      .tm-state.building i,.tm-state.updating i{background:var(--needs);animation:pulse 1.7s infinite}
      .tm-next{min-height:62px;display:grid;grid-template-columns:68px minmax(260px,1.25fr) minmax(220px,.9fr) auto;margin:14px 0 18px;border-top:1px solid rgba(220,164,85,.24);border-bottom:1px solid rgba(220,164,85,.24);background:rgba(166,111,40,.035)}
      .tm-next-label{display:flex;align-items:center;justify-content:center;padding:10px;color:#d4a45d;font:700 9px var(--mono);border-right:1px solid rgba(220,164,85,.18)}
      .tm-next-item{border-right:1px solid rgba(220,164,85,.18);padding:10px 13px;min-width:0;cursor:pointer}
      .tm-next-item:hover{background:rgba(220,164,85,.055)}
      .tm-next-item b{display:block;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-next-item span{display:block;margin-top:4px;font-size:8.8px;color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-rule{border:0;background:transparent;color:#a98452;padding:0 13px;cursor:pointer;font:8.5px var(--mono)}
      .tm-rule:hover{color:#d4a45d}
      .tm-rule-note{margin:-11px 0 18px;padding:11px 14px;border:1px solid rgba(220,164,85,.18);border-top:0;color:var(--ink-dim);font-size:10.5px;line-height:1.65}
      .tm-section-head{display:flex;align-items:center;justify-content:space-between;margin:0 0 9px}
      .tm-section-head h2{font-size:11.5px;margin:0;color:#dedee3}.tm-section-head span{font-size:8.8px;color:var(--ink-faint)}
      .tm-stages{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));border-top:1px solid rgba(255,255,255,.08);border-bottom:1px solid rgba(255,255,255,.08);margin-bottom:20px}
      .tm-stage{position:relative;text-align:left;border:0;border-right:1px solid rgba(255,255,255,.08);background:transparent;padding:12px 14px;cursor:pointer;color:var(--ink)}
      .tm-stage:last-child{border-right:0}.tm-stage:hover{background:rgba(255,255,255,.035)}
      .tm-stage em{display:block;font:8.5px var(--mono);font-style:normal;color:var(--ink-faint);margin-bottom:5px}
      .tm-stage b{display:block;font-size:10.5px}.tm-stage span{display:block;margin-top:3px;font-size:8.5px}
      .tm-stage .done{color:var(--done)}.tm-stage .bad{color:#d86d72}.tm-stage .pending{color:#d0a058}.tm-stage .muted{color:var(--ink-faint)}
      .tm-groups{border-top:1px solid rgba(255,255,255,.08)}
      .tm-group{border-bottom:1px solid rgba(255,255,255,.08);background:rgba(255,255,255,.012)}
      .tm-group summary{list-style:none;display:grid;grid-template-columns:42px 165px minmax(0,1fr) auto;align-items:center;gap:10px;min-height:58px;padding:8px 12px;cursor:pointer}
      .tm-group summary::-webkit-details-marker{display:none}.tm-group:hover>summary{background:rgba(255,255,255,.025)}
      .tm-type-icon{width:28px;height:28px;display:grid;place-items:center;border:1px solid color-mix(in srgb,currentColor 45%,transparent);background:color-mix(in srgb,currentColor 8%,transparent)}
      .tm-type-icon svg{width:15px;height:15px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
      .tm-type-id b{display:block;font:700 10.5px var(--mono);letter-spacing:.07em}.tm-type-id small{display:block;font:500 8px var(--sans);letter-spacing:0;color:var(--ink-faint);margin-top:3px}
      .tm-type-summary{font-size:9.5px;color:var(--ink-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-group-meta{display:flex;align-items:center;gap:12px;font-size:9px;color:var(--ink-faint);white-space:nowrap}
      .tm-group-meta i{font-style:normal;font-size:14px;transition:transform .16s}.tm-group[open] .tm-group-meta i{transform:rotate(45deg)}
      .tm-group.mr{color:#78afd2;background:rgba(83,139,177,.055)}.tm-group.issue{color:#d2a552;background:rgba(185,132,42,.045)}
      .tm-group.doc{color:#a793cf;background:rgba(132,104,184,.045)}.tm-group.report{color:#72b6a7;background:rgba(62,142,124,.045)}
      .tm-group.cr,.tm-group.deploy{color:#c38e66}.tm-group.change{color:#8da7b0}.tm-group.link{color:#9b9ba4}
      .tm-resource-list{border-top:1px solid rgba(255,255,255,.065);padding:5px 8px 8px;display:grid;gap:3px}
      .tm-resource{display:grid;grid-template-columns:minmax(220px,1.2fr) minmax(180px,1fr) auto;gap:16px;align-items:center;min-height:48px;padding:6px 9px;border:1px solid transparent;background:rgba(8,9,12,.18);color:var(--ink);text-align:left;cursor:pointer}
      .tm-resource:hover,.tm-resource.on{border-color:rgba(255,255,255,.12);background:rgba(255,255,255,.035)}
      .tm-resource b{display:block;font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-resource small{display:block;margin-top:3px;font-size:9.5px;color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-resource-reason{font-size:10px;line-height:1.4;color:var(--ink-dim);overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
      .tm-status{font-size:9.5px;white-space:nowrap}.tm-status.bad{color:#df7378}.tm-status.ok{color:var(--done)}.tm-status.warn{color:#d4a45d}.tm-status.muted{color:var(--ink-faint)}
      .tm-overview-mr{padding:10px 12px 12px;border-top:1px solid rgba(255,255,255,.065);background:rgba(83,139,177,.025)}
      .tm-overview-mr-head{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:2px 0 9px;margin-bottom:7px;border-bottom:1px solid rgba(255,255,255,.075)}
      .tm-overview-mr-head b{display:block;font-size:9px;color:var(--ink)}.tm-overview-mr-head span{display:block;margin-top:3px;font-size:8px;line-height:1.45;color:var(--ink-faint)}
      .tm-overview-mr-items{display:grid;gap:5px}
      .tm-overview-mr-row{width:100%;min-width:0;min-height:63px;display:grid;grid-template-columns:30px minmax(0,1fr) 110px 80px;gap:10px;align-items:center;padding:7px 9px;border:1px solid rgba(255,255,255,.095);background:#17181d;color:var(--ink);text-align:left;cursor:pointer}
      .tm-overview-mr-row:hover,.tm-overview-mr-row.on{border-color:rgba(120,175,210,.42);background:#1b1e23}
      .tm-overview-order{width:25px;height:20px;display:grid;place-items:center;background:rgba(121,168,207,.1);color:#8ab2d2;font:8px var(--mono)}
      .tm-overview-copy{min-width:0}.tm-overview-copy>b{display:block;font-size:9.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-overview-copy>small{display:block;margin-top:3px;color:var(--ink-faint);font-size:8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-overview-purpose{font-size:8.5px;color:var(--ink-dim)}.tm-overview-state{text-align:right;font:8px var(--mono);white-space:nowrap;color:var(--ink-faint)}.tm-overview-state.bad{color:#df7378}.tm-overview-state.ok{color:var(--done)}.tm-overview-state.warn{color:#d4a45d}
      .tm-empty{padding:28px;text-align:center;color:var(--ink-faint);font-size:11px;border:1px dashed rgba(255,255,255,.08)}
      .tm-error{margin:0 0 12px;padding:9px 11px;border:1px solid rgba(216,109,114,.26);color:#d8868a;font-size:10px}
      .tm-subhead{display:flex;justify-content:space-between;align-items:flex-end;margin:0 0 15px}
      .tm-subhead h1{font-size:21px;margin:0 0 5px}.tm-subhead p{margin:0;font-size:11px;color:var(--ink-dim)}
      .tm-copy{border:1px solid rgba(255,255,255,.14);background:rgba(255,255,255,.03);color:var(--ink-dim);padding:7px 11px;border-radius:6px;font:10.5px var(--sans);cursor:pointer}
      .tm-copy:hover{border-color:var(--run);color:var(--run)}
      .tm-merge-plan{display:grid;gap:8px}.tm-merge-level{display:grid;grid-template-columns:42px minmax(0,1fr);border:1px solid rgba(255,255,255,.085)}
      .tm-level-no{display:grid;place-items:center;border-right:1px solid rgba(255,255,255,.085);font:700 10px var(--mono);color:#75a9c9}
      .tm-level-items{display:grid}.tm-merge-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:12px;padding:10px 12px;border-bottom:1px solid rgba(255,255,255,.065);cursor:pointer}
      .tm-merge-row:last-child{border-bottom:0}.tm-merge-row:hover{background:rgba(255,255,255,.03)}
      .tm-merge-row b{font-size:11.5px}.tm-merge-row small{display:block;margin-top:3px;color:var(--ink-faint);font-size:9.5px}
      .tm-gates{display:flex;gap:5px;align-items:center;margin-top:6px;overflow:hidden}.tm-gate{--gate-type:#9ea1ad;display:inline-flex;align-items:center;gap:4px;border:1px solid color-mix(in srgb,var(--gate-type) 38%,transparent);padding:3px 5px;font:7px var(--mono);color:var(--gate-type);white-space:nowrap;background:color-mix(in srgb,var(--gate-type) 7%,transparent)}.tm-gate::before{content:'';width:5px;height:5px;border-radius:50%;background:#8f929d}.tm-gate.gate-comments{--gate-type:#b59ada}.tm-gate.gate-ci{--gate-type:#dfa45f}.tm-gate.gate-review{--gate-type:#75acd0}.tm-gate.bad::before{background:#e66e74}.tm-gate.ok::before{background:var(--done)}.tm-gate.pending::before{background:#d8a44f}
      .tm-repos{display:grid;gap:8px}.tm-repo{display:grid;grid-template-columns:170px minmax(0,1fr);border:1px solid rgba(255,255,255,.085)}
      .tm-repo-name{padding:12px;border-right:1px solid rgba(255,255,255,.085)}.tm-repo-name b{font-size:11px}.tm-repo-name small{display:block;margin-top:4px;color:var(--ink-faint);font-size:9px}
      .tm-materials{display:grid;gap:7px}
      .tm-materials .tm-group{border:1px solid rgba(255,255,255,.085)}
      .tm-owner-note{display:flex;align-items:center;gap:8px;margin-bottom:12px;padding:8px 10px;border:1px solid rgba(91,203,177,.2);font-size:10.5px;color:var(--ink-dim)}
      .tm-owner-note b{color:var(--run)}.tm-owner-note button{margin-left:auto;border:0;background:transparent;color:var(--ink-faint);cursor:pointer}
      .tm-nav{display:grid;grid-template-columns:28px minmax(0,1fr) auto;gap:9px;align-items:center;width:100%;box-sizing:border-box;margin:0 0 9px;padding:10px 8px;border:0;border-top:1px solid rgba(255,255,255,.08);border-bottom:1px solid rgba(255,255,255,.08);border-radius:0;background:transparent;color:var(--ink);text-align:left;cursor:pointer}
      .tm-nav:hover,.tm-nav.on{background:#171b20;box-shadow:inset 2px 0 #5d829d}
      .tm-nav-icon{width:25px;height:25px;display:grid;place-items:center;border:1px solid rgba(120,175,210,.42);color:#78afd2}.tm-nav-icon svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.7}.tm-nav-copy{min-width:0}.tm-nav-copy b{display:block;font-size:10.5px;font-weight:600}.tm-nav-copy small{display:block;margin-top:3px;font-size:8.5px;color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-nav-count{font:8px var(--mono);color:var(--ink-faint)}
      .tm-side-foot{margin-top:auto;padding:11px 13px;border-top:1px solid rgba(255,255,255,.07);color:var(--ink-faint);font-size:9px;line-height:1.55;background:rgba(20,20,25,.24)}
      body.surface-mode .task-map-surface .termside .tside-context{padding:16px 14px 13px}
      body.surface-mode .task-map-surface .termside .ws-kicker{font-size:8.5px}
      body.surface-mode .task-map-surface .termside .tside-h-n{font-size:15px;line-height:1.35;font-weight:700}
      body.surface-mode .task-map-surface .termside .tside-h-sub{margin-top:4px;font:400 9.5px/1.55 var(--sans)}
      body.surface-mode .task-map-surface .termside .ws-side-status{margin-top:10px;font-size:9.5px}
      body.surface-mode .task-map-surface .termside .tside-children{display:flex;flex:1;flex-direction:column;padding:10px 8px 8px}
      body.surface-mode .task-map-surface .termside .tside-sub-h{margin:11px 7px 6px;font-size:8px;font-weight:400;letter-spacing:.08em}
      body.surface-mode .task-map-surface .termside .tside-item{min-height:0;padding:9px 8px;margin:1px 0;font-size:10.5px}
      body.surface-mode .task-map-surface .termside .tside-item .ts-name{font-weight:600}
      body.surface-mode .task-map-surface .termside .tside-item .ts-sub{margin-top:3px;font-size:9px}
      body.surface-mode .task-map-surface .termhead{height:45px;padding:0 8px}
      body.surface-mode .task-map-surface .ttab{height:35px;min-width:140px;max-width:225px;padding:0 10px;border-radius:8px 8px 0 0;font:400 10px/1 var(--sans)}
      body.surface-mode .task-map-surface .ttab.on{height:38px}
      body.surface-mode .task-map-surface .termhead .btn,body.surface-mode .task-map-surface .termhead .ttnew{font-size:9.5px;padding:5px 8px;border-radius:5px}
      .tside-item.tm-owner-on{background:rgba(91,203,177,.08)!important;border-left-color:var(--run)!important}
      .tm-inspector{height:100%;display:flex;flex-direction:column;min-height:0}
      .tm-inspector-head{padding:15px 14px 12px;border-bottom:1px solid rgba(255,255,255,.06);background:rgba(20,20,25,.3)}
      .tm-inspector-head .tm-kicker{margin-bottom:5px}.tm-inspector-head h2{font-size:15px;margin:0}.tm-inspector-head p{font-size:9.5px;line-height:1.55;color:var(--ink-faint);margin:4px 0 0}
      .tm-inspector-scroll{flex:1;min-height:0;overflow:auto;scrollbar-width:thin;scrollbar-color:transparent transparent}
      .tm-inspector-scroll:hover{scrollbar-color:rgba(255,255,255,.14) transparent}
      .tm-inspect{padding:15px}.tm-inspect-role{font:700 8.5px var(--mono);letter-spacing:.08em;color:var(--ink-faint);text-transform:uppercase}.tm-inspect h3{font-size:16px;line-height:1.4;margin:8px 0 4px}.tm-inspect-id{font:8.5px/1.45 var(--mono);color:var(--ink-faint);word-break:break-all}
      .tm-inspect-status{display:flex;align-items:center;gap:7px;margin:15px 0 0;padding:9px 0;border-top:1px solid rgba(255,255,255,.065);border-bottom:1px solid rgba(255,255,255,.065);font-size:9.5px}.tm-inspect-status::before{content:'';width:6px;height:6px;flex:none;border-radius:50%;background:currentColor}.tm-inspect-status.bad{color:#df7378}.tm-inspect-status.ok{color:var(--done)}.tm-inspect-status.warn{color:#d4a45d}.tm-inspect-status.muted{color:var(--ink-faint)}
      .tm-inspect-block{padding:12px 0;border-bottom:1px solid rgba(255,255,255,.065)}.tm-inspect-block h4{font:8px var(--mono);letter-spacing:.08em;color:var(--ink-faint);margin:0 0 7px;text-transform:uppercase}.tm-inspect-block p{font-size:10px;line-height:1.65;color:var(--ink-dim);margin:0}
      .tm-chip{display:inline-block;border:1px solid rgba(255,255,255,.09);padding:3px 5px;margin:0 3px 3px 0;font-size:9px;color:var(--ink-dim)}
      .tm-wing{border-top:1px solid rgba(255,255,255,.07);padding:10px}.tm-wing h3{font:8.5px var(--mono);letter-spacing:.1em;color:var(--ink-faint);margin:0 0 6px}
      .tm-wing-diag{padding:8px 3px 2px;color:var(--ink-faint);font:8.5px/1.45 var(--mono)}
      .tm-wing-group{border-bottom:1px solid rgba(255,255,255,.065);--tm-wing-type:var(--ink-dim)}.tm-wing-group summary{list-style:none;display:grid;grid-template-columns:48px minmax(0,1fr) auto;padding:8px 6px;cursor:pointer;font-size:9.5px;background:color-mix(in srgb,var(--tm-wing-type) 5%,transparent)}.tm-wing-group summary::-webkit-details-marker{display:none}.tm-wing-group summary b{color:var(--tm-wing-type)}.tm-wing-group summary span{color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-wing-group summary i{font-style:normal;color:var(--ink-faint)}
      .tm-wing-group.mr,.tm-wing-group.pr{--tm-wing-type:#78afd2}.tm-wing-group.issue{--tm-wing-type:#d2a552}.tm-wing-group.doc{--tm-wing-type:#a793cf}.tm-wing-group.report{--tm-wing-type:#72b6a7}.tm-wing-group.cr,.tm-wing-group.deploy{--tm-wing-type:#c38e66}
      .tm-wing-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:6px;width:100%;box-sizing:border-box;border:0;background:transparent;color:var(--ink-dim);padding:7px 3px;text-align:left;cursor:pointer}.tm-wing-row:hover,.tm-wing-row.on{background:rgba(255,255,255,.035);color:var(--ink)}.tm-wing-row b{font-size:9.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-wing-row small{display:block;margin-top:2px;color:var(--ink-faint);font-size:8.5px}.tm-wing-row span{font-size:8.5px;white-space:nowrap}
      .tm-flow{display:grid;gap:0;border-top:1px solid rgba(255,255,255,.08);border-bottom:1px solid rgba(255,255,255,.08)}
      .tm-flow-stage{position:relative;display:grid;grid-template-columns:116px minmax(0,1fr);gap:14px;padding:12px 0;border-bottom:1px solid rgba(255,255,255,.07)}.tm-flow-stage:last-child{border-bottom:0}.tm-flow-stage:not(:last-child)::after{content:'↓';position:absolute;left:51px;bottom:-9px;z-index:1;width:18px;text-align:center;color:#6c93ac;background:#111217;font:11px/18px var(--mono)}
      .tm-flow-label{padding:7px 8px}.tm-flow-label em{display:block;font:700 9px/1 var(--mono);font-style:normal;letter-spacing:.1em;color:#8eb4ca}.tm-flow-label b{display:block;margin-top:6px;font-size:13px}.tm-flow-label small{display:block;margin-top:4px;color:var(--ink-faint);font-size:10.5px;line-height:1.45}
      .tm-flow-nodes{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:7px}.tm-flow-node{--node-type:#8fa1aa;position:relative;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;min-height:58px;padding:9px 10px;border:1px solid color-mix(in srgb,var(--node-type) 24%,rgba(255,255,255,.06));background:color-mix(in srgb,var(--node-type) 5%,#15161b);color:var(--ink);text-align:left;cursor:pointer}.tm-flow-node:hover,.tm-flow-node.on{border-color:color-mix(in srgb,var(--node-type) 58%,transparent);background:color-mix(in srgb,var(--node-type) 10%,#15161b)}.tm-flow-node.mr,.tm-flow-node.pr{--node-type:#78afd2}.tm-flow-node.issue{--node-type:#d2a552}.tm-flow-node.doc{--node-type:#a793cf}.tm-flow-node.report{--node-type:#72b6a7}.tm-flow-node.cr,.tm-flow-node.deploy{--node-type:#c38e66}.tm-flow-node b{display:block;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-flow-node small{display:block;margin-top:3px;color:var(--ink-faint);font-size:10.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-flow-state{align-self:start;color:var(--ink-faint);font:10px var(--mono);white-space:nowrap}.tm-flow-state.bad{color:#df7378}.tm-flow-state.ok{color:var(--done)}.tm-flow-state.warn{color:#d4a45d}.tm-flow-rel{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:4px;padding-top:4px;border-top:1px solid rgba(255,255,255,.055)}.tm-flow-rel span{max-width:100%;padding:2px 5px;border-left:2px solid #668ca4;background:rgba(102,140,164,.08);color:var(--ink-dim);font-size:10.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-flow-unconfirmed{grid-column:1/-1;color:var(--ink-faint);font-size:10.5px}
      .tm-compact-flow{display:grid;gap:0}.tm-compact-head{display:flex;align-items:center;justify-content:space-between;padding:9px 6px 6px;color:#a9abb5;font:10.5px var(--mono);letter-spacing:.05em}.tm-compact-head button{border:0;background:transparent;color:#8fc1df;font:10.5px var(--sans);cursor:pointer}.tm-compact-stage{position:relative;padding:0 0 10px 14px}.tm-compact-stage:not(:last-child)::before{content:'';position:absolute;left:4px;top:19px;bottom:-2px;border-left:1px solid rgba(120,175,210,.28)}.tm-compact-stage h4{position:relative;margin:0;padding:6px 0;color:#c1c2ca;font:700 10.5px var(--mono);letter-spacing:.08em}.tm-compact-stage h4::before{content:'';position:absolute;left:-13px;top:10px;width:6px;height:6px;border-radius:50%;background:#6e9ab5;box-shadow:0 0 0 3px #17191e}.tm-compact-nodes{display:grid;gap:3px}.tm-compact-node{--node-type:#8fa1aa;display:grid;grid-template-columns:minmax(0,1fr) auto;gap:5px;width:100%;box-sizing:border-box;padding:7px 6px;border:0;border-left:2px solid color-mix(in srgb,var(--node-type) 52%,transparent);background:color-mix(in srgb,var(--node-type) 5%,transparent);color:#d2d3d9;text-align:left;cursor:pointer}.tm-compact-node:hover{background:color-mix(in srgb,var(--node-type) 10%,transparent);color:#f0f0f3}.tm-compact-node.mr,.tm-compact-node.pr{--node-type:#78afd2}.tm-compact-node.issue{--node-type:#d2a552}.tm-compact-node.doc{--node-type:#a793cf}.tm-compact-node.report{--node-type:#72b6a7}.tm-compact-node.cr,.tm-compact-node.deploy{--node-type:#c38e66}.tm-compact-node b{font-size:12px;font-weight:560;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-compact-node em{font:10px var(--mono);font-style:normal}.tm-compact-node em.bad{color:#ed7c81}.tm-compact-node em.ok{color:var(--done)}.tm-compact-node em.warn{color:#dfad5c}.tm-compact-node em.muted{color:#a5a7b1}.tm-compact-node small{grid-column:1/-1;color:#a5a7b1;font-size:10.5px;line-height:1.35;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
      .tm-wing-removed{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:center;padding:7px 5px;border-top:1px solid rgba(255,255,255,.05);color:var(--ink-dim)}.tm-wing-removed b{font-size:9.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.tm-wing-removed button{border:0;background:transparent;color:#78afd2;font:9px var(--sans);cursor:pointer}
      .tm-inspect-actions{display:grid;grid-template-columns:1fr 1fr 1fr;gap:6px;padding:10px;border-top:1px solid rgba(255,255,255,.07)}.tm-inspect-actions button{height:31px;border:1px solid rgba(255,255,255,.11);border-radius:6px;background:rgba(255,255,255,.025);color:var(--ink-dim);font:10px var(--sans);cursor:pointer}.tm-inspect-actions button.primary{border-color:rgba(91,203,177,.45);color:var(--run)}.tm-inspect-actions button.quiet{color:var(--ink-faint)}.tm-inspect-actions button:disabled{opacity:.35;cursor:default}
      /* The resource map is a reading surface: keep its smallest useful copy
         above the denser terminal chrome instead of inheriting prototype scale. */
      body.surface-mode .termmask.task-map-surface{--ink-dim:#c5c6ce;--ink-faint:#a2a4ae}
      .tm-scope,.tm-mode{font-size:11.5px}
      .tm-kicker{font-size:10px}.tm-hero h1{font-size:30px}.tm-hero p{font-size:13px}.tm-score b{font-size:24px}.tm-score span{font-size:11px}.tm-state{font-size:11px}
      .tm-next-label{font-size:11px}.tm-next-item b{font-size:13.5px}.tm-next-item span{font-size:11px}.tm-rule{font-size:10.5px}
      .tm-section-head h2{font-size:14px}.tm-section-head span{font-size:11px}.tm-stage em{font-size:10.5px}.tm-stage b{font-size:13px}.tm-stage span{font-size:11px}
      .tm-type-id b{font-size:13px}.tm-type-id small{font-size:10.5px}.tm-type-summary{font-size:12px}.tm-group-meta{font-size:11.5px}
      .tm-resource b{font-size:13px}.tm-resource small{font-size:11px}.tm-resource-reason{font-size:12px}.tm-status{font-size:11px}
      .tm-overview-mr-head b{font-size:12px}.tm-overview-mr-head span{font-size:10.5px}.tm-overview-order{font-size:10px}.tm-overview-copy>b{font-size:12.5px}.tm-overview-copy>small{font-size:10.5px}.tm-overview-purpose{font-size:11px}.tm-overview-state{font-size:10.5px}.tm-gate{font-size:10px}
      .tm-subhead h1{font-size:24px}.tm-subhead p{font-size:13px}.tm-copy{font-size:11.5px}.tm-merge-row b{font-size:13px}.tm-merge-row small{font-size:11px}.tm-repo-name b{font-size:12px}.tm-repo-name small{font-size:10.5px}.tm-owner-note{font-size:11.5px}.tm-empty{font-size:12px}.tm-error{font-size:11.5px}
      .tm-nav-copy b{font-size:13px}.tm-nav-copy small{font-size:11px}.tm-nav-count{font-size:10.5px}.tm-side-foot{font-size:10.5px}
      body.surface-mode .task-map-surface .termside .ws-kicker{font-size:10px}
      body.surface-mode .task-map-surface .termside .tside-h-n{font-size:17px}
      body.surface-mode .task-map-surface .termside .tside-h-sub{font-size:11.5px}
      body.surface-mode .task-map-surface .termside .ws-side-status{font-size:11.5px}
      body.surface-mode .task-map-surface .termside .tside-sub-h{font-size:10px}
      body.surface-mode .task-map-surface .termside .tside-item{font-size:13px}
      body.surface-mode .task-map-surface .termside .tside-item .ts-sub{font-size:11px}
      body.surface-mode .task-map-surface .ttab{font-size:12px}
      body.surface-mode .task-map-surface .termhead .btn,body.surface-mode .task-map-surface .termhead .ttnew{font-size:11.5px}
      .tm-inspector-head h2{font-size:17px}.tm-inspector-head p{font-size:11.5px}.tm-inspect-role{font-size:10.5px}.tm-inspect h3{font-size:18px}.tm-inspect-id{font-size:10px}.tm-inspect-status{font-size:12px}
      .tm-inspect-block h4{font-size:10.5px}.tm-inspect-block p{font-size:12px}.tm-chip{font-size:10.5px}.tm-wing h3{font-size:10.5px}.tm-wing-diag{font-size:10px}.tm-wing-group summary{font-size:11.5px}.tm-wing-row b{font-size:12px}.tm-wing-row small,.tm-wing-row span{font-size:10px}.tm-inspect-actions button{font-size:11.5px}
      @media(max-width:1180px){.tm-scroll{padding:18px 16px 40px}.tm-group summary{grid-template-columns:38px 120px minmax(0,1fr) auto}.tm-resource{grid-template-columns:minmax(180px,1fr) auto}.tm-resource-reason{display:none}.tm-overview-mr-row{grid-template-columns:30px minmax(0,1fr) 72px}.tm-overview-purpose{display:none}.tm-next{grid-template-columns:70px minmax(0,1fr) auto}.tm-next-item:nth-of-type(3){display:none}.tm-repos{display:block}.tm-repo{grid-template-columns:130px 1fr}.tm-flow-stage{grid-template-columns:95px minmax(0,1fr)}.tm-flow-stage:not(:last-child)::after{left:40px}.tm-flow-nodes{grid-template-columns:1fr}}
    `;
    document.head.appendChild(style);
  }

  function ensurePane() {
    injectStyle();
    const modal = document.getElementById('termModal');
    if (!modal) return null;
    let pane = modal.querySelector('.task-map-pane');
    if (!pane) {
      pane = document.createElement('section');
      pane.className = 'task-map-pane';
      pane.hidden = true;
      modal.querySelector('.termwork')?.appendChild(pane);
    }
    return pane;
  }

  function currentRows() {
    const rows = (S.data && S.data.resources || []);
    if (!S.ownerId) return rows;
    return rows.filter(row => (row.owners || []).some(owner => owner.id === S.ownerId));
  }

  function resourceMeta(row) {
    const owner = (row.owners || []).find(item => !item.is_root) || (row.owners || [])[0];
    const bits = [row.display_id, row.repo, owner && owner.name].filter(Boolean);
    return bits.join(' · ');
  }

  function relationEdges(data, rows) {
    const ids = new Set((rows || []).map(row => row.id));
    const explicit = (data && data.relations || []).filter(edge => (
      ids.has(edge.from) && ids.has(edge.to)
    ));
    if (explicit.length) return explicit;
    // Older persisted projections only exposed depends_on per resource. Keep
    // them readable without fabricating any of the richer relation types.
    return (rows || []).flatMap(row => (row.depends_on || [])
      .filter(id => ids.has(id))
      .map(id => ({ from: row.id, to: id, type: 'depends_on', reason: '' })));
  }

  function relationBits(data, row, rows, limit = 2) {
    const index = new Map((rows || []).map(item => [item.id, item]));
    const bits = [];
    for (const edge of relationEdges(data, rows)) {
      if (edge.from === row.id) {
        const target = index.get(edge.to);
        if (target) bits.push(`${relationLabel(edge.type)} ${target.display_title}`);
      } else if (edge.to === row.id) {
        const source = index.get(edge.from);
        if (!source) continue;
        const text = ({
          depends_on: `被 ${source.display_title} 依赖`,
          blocks: `受 ${source.display_title} 阻塞`,
          implements: `由 ${source.display_title} 实现`,
          validates: `由 ${source.display_title} 验证`,
          documents: `由 ${source.display_title} 说明`,
        })[edge.type] || `关联自 ${source.display_title}`;
        bits.push(text);
      }
    }
    const shown = bits.slice(0, limit);
    if (bits.length > limit) shown.push(`另有 ${bits.length - limit} 条关系`);
    return shown;
  }

  function phaseSections(data, rows) {
    const sections = PHASES.map(phase => ({
      ...phase, rows: (rows || []).filter(row => phaseFor(row) === phase.key),
    })).filter(section => section.rows.length);
    const known = new Set(sections.flatMap(section => section.rows.map(row => row.id)));
    const other = (rows || []).filter(row => !known.has(row.id));
    if (other.length) sections.push({ key: 'other', label: '其他', hint: '尚未归入交付阶段', rows: other });
    return sections;
  }

  function flowNode(data, row, rows, compact = false, rootId = '', ownerId = '') {
    const relations = relationBits(data, row, rows, compact ? 1 : 2);
    const action = compact
      ? `onclick="openTaskMapRailResource(event,'${esc(rootId)}','${esc(ownerId)}','${esc(row.id)}')"`
      : `data-tm-resource="${esc(row.id)}"`;
    if (compact) {
      return `<button class="tm-compact-node ${typeClass(row.map_type)}" ${action}>`
        + `<b>${esc(row.display_title)}</b><em class="${statusTone(row)}">${esc(statusText(row))}</em>`
        + `<small>${esc(relations[0] || `顺序未确认 · ${roleLabel(row.role)}`)}</small></button>`;
    }
    return `<button class="tm-flow-node ${typeClass(row.map_type)}${row.id === S.selectedId ? ' on' : ''}" ${action}>`
      + `<span><b>${esc(row.display_title)}</b><small>${esc(resourceMeta(row) || roleLabel(row.role))}</small></span>`
      + `<span class="tm-flow-state ${statusTone(row)}">${esc(statusText(row))}</span>`
      + (relations.length
        ? `<span class="tm-flow-rel">${relations.map(text => `<span>${esc(text)}</span>`).join('')}</span>`
        : '<span class="tm-flow-unconfirmed">无已确认关系 · 同阶段不代表先后</span>')
      + '</button>';
  }

  function flowHtml(data, rows) {
    const sections = phaseSections(data, rows);
    return `<div class="tm-flow">${sections.map((section, index) => (
      `<section class="tm-flow-stage"><div class="tm-flow-label"><em>0${index + 1}</em>`
      + `<b>${esc(section.label)}</b><small>${esc(section.hint)}</small></div>`
      + `<div class="tm-flow-nodes">${section.rows.map(row => flowNode(data, row, rows)).join('')}</div></section>`
    )).join('')}</div>`;
  }

  function compactRailHtml(data, ownerId = '') {
    if (!data) return '';
    const all = data.resources || [];
    const rows = ownerId
      ? all.filter(row => (row.owners || []).some(owner => owner.id === ownerId))
      : all;
    if (!rows.length) return '';
    const rootId = data.root_card && data.root_card.id || '';
    const relationCount = relationEdges(data, rows).length;
    return `<div class="tm-compact-flow"><div class="tm-compact-head"><span>任务脉络 · ${relationCount ? `${relationCount} 条已确认关系` : '顺序未确认'}</span>`
      + `<button onclick="openTaskMap(event,'${esc(rootId)}')">查看全图 ↗</button></div>`
      + phaseSections(data, rows).map(section => `<section class="tm-compact-stage"><h4>${esc(section.label)} · ${section.rows.length}</h4>`
        + `<div class="tm-compact-nodes">${section.rows.map(row => flowNode(data, row, rows, true, rootId, ownerId)).join('')}</div></section>`).join('')
      + '</div>';
  }

  function groupStats(group, rows) {
    const members = rows.filter(row => row.map_type === group.type);
    const bad = members.filter(row => row.status_bucket === 'bad').length;
    const pending = members.filter(row => row.status_bucket === 'pending').length;
    if (bad) return `${bad} 项有卡点`;
    if (pending) return `${pending} 项推进中`;
    if (members.length && members.every(row => row.status_bucket === 'done')) return '均已完成';
    return `${members.length} 项`;
  }

  function resourceRow(row, cls = 'tm-resource') {
    return `<button class="${cls}${row.id === S.selectedId ? ' on' : ''}" data-tm-resource="${esc(row.id)}">`
      + `<span><b>${esc(row.display_title)}</b><small>${esc(resourceMeta(row))}</small></span>`
      + (cls === 'tm-resource' ? `<span class="tm-resource-reason">${esc(row.reason || row.summary || '')}</span>` : '')
      + `<span class="tm-status ${statusTone(row)}">${esc(statusText(row))}</span></button>`;
  }

  function reviewOrder(rows) {
    const active = rows.filter(row => row.status_bucket !== 'done');
    const completed = rows.filter(row => row.status_bucket === 'done');
    const levels = new Map();
    active.forEach(row => {
      const key = row.order_hint == null ? null : String(row.order_hint);
      if (!levels.has(key)) levels.set(key, []);
      levels.get(key).push(row);
    });
    const labels = new Map();
    [...levels.entries()]
      .filter(([key]) => key != null)
      .sort(([a], [b]) => Number(a) - Number(b))
      .forEach(([key, members]) => members.forEach((row, index) => {
        labels.set(row.id, members.length > 1 ? `${key}${String.fromCharCode(65 + index)}` : key);
      }));
    (levels.get(null) || []).forEach(row => labels.set(row.id, '—'));
    completed.forEach(row => labels.set(row.id, '✓'));
    const sequence = [...levels.entries()]
      .filter(([key]) => key != null)
      .sort(([a], [b]) => Number(a) - Number(b))
      .map(([key, members]) => members.length > 1
        ? members.map((_, index) => `${key}${String.fromCharCode(65 + index)}`).join(' / ')
        : key)
      .join(' → ');
    return {
      labels,
      summary: sequence ? `建议顺序 · ${sequence}` : '暂未形成可靠依赖顺序 · 可并行评审',
    };
  }

  function overviewMrBody(members) {
    const order = reviewOrder(members);
    const sorted = [...members].sort((a, b) => {
      if (a.status_bucket === 'done' && b.status_bucket !== 'done') return 1;
      if (b.status_bucket === 'done' && a.status_bucket !== 'done') return -1;
      if (a.order_hint == null && b.order_hint != null) return 1;
      if (b.order_hint == null && a.order_hint != null) return -1;
      return (a.order_hint || 99) - (b.order_hint || 99)
        || a.display_title.localeCompare(b.display_title);
    });
    return `<div class="tm-overview-mr"><div class="tm-overview-mr-head"><div><b>${esc(order.summary)}</b>`
      + '<span>可合并口径：评论闭环 · 卡点 CI 通过或有跳过说明 · 存在明确评审意见</span></div>'
      + '<button class="tm-copy" data-tm-copy>复制评审清单</button></div>'
      + `<div class="tm-overview-mr-items">${sorted.map(row => (
        `<button class="tm-overview-mr-row${row.id === S.selectedId ? ' on' : ''}" data-tm-resource="${esc(row.id)}">`
        + `<span class="tm-overview-order">${esc(order.labels.get(row.id) || '—')}</span>`
        + `<span class="tm-overview-copy"><b>${esc(row.display_title)}</b><small>${esc(resourceMeta(row))}</small>${gateHtml(row)}</span>`
        + `<span class="tm-overview-purpose">${esc(roleLabel(row.role))}</span>`
        + `<span class="tm-overview-state ${statusTone(row)}">${esc(statusText(row))}</span></button>`
      )).join('')}</div></div>`;
  }

  function typeGroup(group, rows, material = false) {
    const members = rows.filter(row => row.map_type === group.type);
    if (!members.length) return '';
    const open = S.expandedType === group.type;
    const body = ['MR', 'PR'].includes(group.type)
      ? overviewMrBody(members)
      : `<div class="tm-resource-list">${members.map(row => resourceRow(row)).join('')}</div>`;
    return `<details class="tm-group ${typeClass(group.type)}" data-tm-group="${esc(group.type)}"${open ? ' open' : ''}>`
      + `<summary><span class="tm-type-icon">${typeIcon(group.type)}</span>`
      + `<span class="tm-type-id"><b>${esc(group.type)}</b><small>${esc({
        MR: '代码评审', PR: '代码评审', ISSUE: '需求问题', CR: '变更单',
        DEPLOY: '发布部署', DOC: '设计文档', REPORT: '验证报告',
        CHANGE: '代码变更', LINK: '参考链接',
      }[group.type] || '任务资源')}</small></span>`
      + `<span class="tm-type-summary">${esc(group.summary || members[0].reason || '')}</span>`
      + `<span class="tm-group-meta"><span>${esc(groupStats(group, rows))}</span><span>${members.length} 项</span><i>${open ? '−' : '+'}</i></span></summary>`
      + `${body}</details>`;
  }

  function stateHtml() {
    const state = S.data && S.data.map_state;
    if (state === 'ready' || state === 'deterministic') return '';
    const label = {
      ready: 'AI 结构已生成', building: '正在生成任务结构',
      updating: '事实已变化，正在更新结构', stale: '沿用最近结构 · 更新待重试',
      deterministic: '按事实自动整理',
    }[state] || '任务结构';
    return `<span class="tm-state ${esc(state || '')}"><i></i>${esc(label)}</span>`;
  }

  function ownerNote() {
    if (!S.ownerId || !S.data) return '';
    const owner = S.data.cards.find(card => card.id === S.ownerId);
    return `<div class="tm-owner-note">当前按子卡筛选：<b>${esc(owner && owner.name || '子卡')}</b>`
      + `<button data-tm-clear-owner>清除筛选 ×</button></div>`;
  }

  function hero(rows) {
    const mrs = rows.filter(row => ['MR', 'PR'].includes(row.map_type));
    const done = mrs.filter(row => row.status_bucket === 'done').length;
    return `<header class="tm-hero"><div><h1>资源总览</h1>`
      + `<p>${esc(S.data.summary || '当前主卡与子卡的关键任务资源。')}</p>${stateHtml()}</div>`
      + `<div class="tm-score"><b>${done} / ${mrs.length}</b><span>MR 已就绪</span></div></header>`;
  }

  function nextActions(rows) {
    const actions = (S.data.attention_resource_ids || []).map(byId)
      .filter(Boolean).filter(row => !S.ownerId || rows.includes(row)).slice(0, 2);
    const fallback = rows.filter(row => row.status_bucket !== 'done').slice(0, 2);
    const shown = actions.length ? actions : fallback;
    if (!shown.length) {
      return `<div class="tm-next"><div class="tm-next-label">下一步</div>`
        + `<div class="tm-next-item"><b>目前无需要处理</b><span>继续关注 Provider 状态变化</span></div>`
        + `<button class="tm-rule" data-tm-rule>判定规则 +</button></div><div class="tm-rule-note" hidden data-tm-rule-note></div>`;
    }
    return `<div class="tm-next"><div class="tm-next-label">下一步</div>`
      + shown.map(row => `<div class="tm-next-item" data-tm-resource="${esc(row.id)}"><b>${esc(
        row.status_bucket === 'bad' ? `处理 ${row.display_title}` : `推进 ${row.display_title}`
      )}</b><span>${esc(statusText(row))} · ${esc(row.reason || '')}</span></div>`).join('')
      + `<button class="tm-rule" data-tm-rule>判定规则 +</button></div>`
      + `<div class="tm-rule-note" hidden data-tm-rule-note>只有“未终结、当前任务家族可行动、并且影响交付”的对象才进入下一步。排序固定为：失败或冲突 → 当前用户必需动作 → 阻塞深度；AI 相关性不会直接决定这里。</div>`;
  }

  function stages(rows) {
    return `<div class="tm-section-head"><h2>交付阶段</h2></div>`
      + `<div class="tm-stages">${(S.data.stages || []).map((stage, index) => {
        const types = (stage.resource_types || []).filter(type => rows.some(row => row.map_type === type));
        return `<button class="tm-stage" data-tm-stage="${esc(types[0] || '')}"><em>0${index + 1}</em>`
          + `<b>${esc(stage.name)}</b><span class="${esc(stage.tone)}">${esc(stage.status)}</span></button>`;
      }).join('')}</div>`;
  }

  function overview(rows) {
    const groups = (S.data.groups || []).filter(group => rows.some(row => row.map_type === group.type));
    return ownerNote() + hero(rows) + nextActions(rows) + stages(rows)
      + `<div class="tm-section-head"><h2>资源概览</h2></div>`
      + `<div class="tm-groups">${groups.length
        ? groups.map(group => typeGroup(group, rows)).join('')
        : '<div class="tm-empty">当前任务地图还没有准入资源。会话中偶然出现的链接不会直接进入这里。</div>'
      }</div>`;
  }

  function gateHtml(row) {
    const gate = row.merge_gate || {};
    return `<div class="tm-gates">`
      + ['comments', 'blocking_ci', 'review_evidence'].map(key => {
        const value = gate[key] || 'unknown';
        const kind = { comments: 'comments', blocking_ci: 'ci', review_evidence: 'review' }[key];
        const tone = value === 'failed' ? 'bad'
          : ['present', 'closed', 'passed', 'waived'].includes(value) ? 'ok' : 'pending';
        return `<span class="tm-gate gate-${kind} ${tone}">${esc(gateLabel(key, value))}</span>`;
      }).join('') + `</div>`;
  }

  function mergeRow(row) {
    return `<div class="tm-merge-row" data-tm-resource="${esc(row.id)}"><span><b>${esc(row.display_title)}</b>`
      + `<small>${esc(resourceMeta(row))} · ${esc(row.reason || '')}</small></span>${gateHtml(row)}</div>`;
  }

  function mrView(rows) {
    const mrs = rows.filter(row => ['MR', 'PR'].includes(row.map_type));
    const active = mrs.filter(row => row.status_bucket !== 'done');
    const byRepo = new Map();
    for (const row of mrs) {
      const repo = row.repo || '未识别项目';
      if (!byRepo.has(repo)) byRepo.set(repo, []);
      byRepo.get(repo).push(row);
    }
    const levels = (S.data.merge_plan && S.data.merge_plan.levels || [])
      .map(level => ({
        ...level,
        rows: level.resource_ids.map(byId).filter(row => row && active.includes(row)),
      })).filter(level => level.rows.length);
    const inLevels = new Set(levels.flatMap(level => level.rows.map(row => row.id)));
    const independent = active.filter(row => !inLevels.has(row.id));
    const order = levels.map(level => `<div class="tm-merge-level"><div class="tm-level-no">${esc(level.label)}</div><div class="tm-level-items">${level.rows.map(mergeRow).join('')}</div></div>`).join('')
      + (independent.length ? `<div class="tm-merge-level"><div class="tm-level-no">—</div><div class="tm-level-items">${independent.map(mergeRow).join('')}</div></div>` : '');
    return ownerNote() + `<header class="tm-subhead"><div><div class="tm-kicker">当前主卡 · MR / 合并</div><h1>MR 评审与建议顺序</h1>`
      + `<p>${levels.length ? '顺序是 AI 提出的依赖解释，未经确认前不用于自动合并。' : '当前没有可靠依赖证据；MR 分开放置，不强行编造线性顺序。'}</p></div>`
      + `<button class="tm-copy" data-tm-copy>复制评审清单</button></header>`
      + `<div class="tm-section-head"><h2>建议评审顺序</h2><span>${active.length} 个待处理 · ${mrs.length - active.length} 个已完成</span></div>`
      + `<div class="tm-merge-plan">${order || '<div class="tm-empty">当前没有待评审 MR。</div>'}</div>`
      + `<div class="tm-section-head" style="margin-top:22px"><h2>按项目查看</h2><span>MR、Issue 和资料仍在各自类型中分开</span></div>`
      + `<div class="tm-repos">${[...byRepo].map(([repo, repoRows]) => `<section class="tm-repo"><div class="tm-repo-name"><b>${esc(repo)}</b><small>${repoRows.length} 项</small></div><div>${repoRows.map(mergeRow).join('')}</div></section>`).join('')}</div>`;
  }

  function relationshipView(rows) {
    const count = relationEdges(S.data, rows).length;
    return ownerNote() + `<header class="tm-subhead"><div><div class="tm-kicker">当前主卡 · 任务脉络</div><h1>资源关系与交付顺序</h1>`
      + `<p>${count ? `只展示 ${count} 条有依据的关系；箭头表示交付阶段，不把同层对象强行排成先后。` : '当前没有可靠关系证据；资源仍按阶段归组，但不会虚构依赖和线性顺序。'}</p></div></header>`
      + flowHtml(S.data, rows);
  }

  function materialsView(rows) {
    const groups = (S.data.groups || []).filter(group => !['MR', 'PR', 'CHANGE'].includes(group.type)
      && rows.some(row => row.map_type === group.type));
    return ownerNote() + `<header class="tm-subhead"><div><div class="tm-kicker">当前主卡 · 资料</div><h1>需求、文档与证据</h1>`
      + `<p>不同资源类型分开放置；标题、数量和用途始终可见，明细按需展开。</p></div></header>`
      + `<div class="tm-materials">${groups.length ? groups.map(group => typeGroup(group, rows, true)).join('') : '<div class="tm-empty">当前没有准入的需求或资料。</div>'}</div>`
      + ((S.data.research_groups || []).length ? `<div class="tm-section-head" style="margin-top:22px"><h2>研究证据</h2><span>默认不进入交付主视线</span></div>`
        + `<div class="tm-empty">${esc(S.data.research_groups[0].title)} · ${S.data.research_groups[0].resource_ids.length} 项已聚合折叠</div>` : '');
  }

  function paneHtml() {
    if (S.loading && !S.data) return `<div class="tm-shell"><div class="tm-topbar"><span class="tm-scope">正在读取当前主卡的任务资源…</span></div><div class="tm-scroll"><div class="tm-empty">正在组装 Card 树与资源事实…</div></div></div>`;
    if (S.error && !S.data) return `<div class="tm-shell"><div class="tm-topbar"><span class="tm-scope">资源总览</span></div><div class="tm-scroll"><div class="tm-error">${esc(S.error)}</div><button class="tm-copy" data-tm-retry>重试</button></div></div>`;
    if (!S.data) return '';
    const rows = currentRows();
    const body = S.mode === 'flow' ? relationshipView(rows)
      : S.mode === 'mr' ? mrView(rows)
        : S.mode === 'materials' ? materialsView(rows) : overview(rows);
    return `<div class="tm-shell"><div class="tm-topbar"><span class="tm-scope"><b>资源总览</b> · ${esc(S.data.root_card && S.data.root_card.name || '')}</span>`
      + `<nav class="tm-modes"><button class="tm-mode${S.mode === 'overview' ? ' on' : ''}" data-tm-mode="overview">概览</button>`
      + `<button class="tm-mode${S.mode === 'flow' ? ' on' : ''}" data-tm-mode="flow">关系</button>`
      + `<button class="tm-mode${S.mode === 'mr' ? ' on' : ''}" data-tm-mode="mr">MR / 合并</button>`
      + `<button class="tm-mode${S.mode === 'materials' ? ' on' : ''}" data-tm-mode="materials">资料</button></nav></div>`
      + `<div class="tm-scroll">${S.error ? `<div class="tm-error">地图更新失败，继续展示上一份有效结构：${esc(S.error)}</div>` : ''}${body}</div></div>`;
  }

  function selectedResource() {
    const rows = currentRows();
    let row = byId(S.selectedId);
    if (row && S.ownerId && !(row.owners || []).some(owner => owner.id === S.ownerId)) row = null;
    if (!row) {
      row = (S.data && S.data.attention_resource_ids || []).map(byId).find(item => item && rows.includes(item)) || rows[0];
      S.selectedId = row && row.id || '';
    }
    return row;
  }

  function relationText(row) {
    if (!row) return '';
    return relationBits(S.data, row, currentRows(), 6).join('；');
  }

  function inspectorHtml() {
    if (!S.data) return `<div class="tm-inspector"><header class="tm-inspector-head"><h2>资源详情</h2><p>等待任务地图加载</p></header></div>`;
    const row = selectedResource();
    const groups = (S.data.groups || []).filter(group => (S.data.resources || []).some(item => item.map_type === group.type));
    const quick = groups.map(group => {
      const rows = (S.data.resources || []).filter(item => item.map_type === group.type);
      return `<details class="tm-wing-group ${typeClass(group.type)}"><summary><b>${esc(group.type)}</b><span>${esc(groupStats(group, S.data.resources || []))}</span><i>+</i></summary>`
        + `<div>${rows.map(item => resourceRow(item, 'tm-wing-row')).join('')}</div></details>`;
    }).join('');
    const diagnostics = S.data.diagnostics || {};
    const diagnosticLine = diagnostics.excluded_count
      ? `<div class="tm-wing-diag">已过滤 ${diagnostics.excluded_count} 项未进入当前视图的资源</div>` : '';
    const removed = S.data.removed_resources || [];
    const removedHtml = removed.length ? `<details class="tm-wing-group" open><summary><b>已移出</b><span>${removed.length} 项</span><i>−</i></summary><div>${removed.map(item => `<div class="tm-wing-removed"><b>${esc(item.display_title)}</b><button data-tm-restore="${esc(item.id)}">恢复</button></div>`).join('')}</div></details>` : '';
    const secondary = [
      ['待确认', S.data.unresolved_resources || []],
      ['过程记录', S.data.history_resources || []],
      ['研究证据', S.data.research_resources || []],
    ].filter(([, items]) => items.length).map(([label, items]) => (
      `<details class="tm-wing-group"><summary><b>${label}</b><span>${items.length} 项</span><i>+</i></summary>`
      + `<div>${items.map(item => resourceRow(item, 'tm-wing-row')).join('')}</div></details>`
    )).join('');
    if (!row) {
      const inventory = quick + secondary + removedHtml;
      return `<div class="tm-inspector"><header class="tm-inspector-head"><h2>资源详情</h2><p>当前没有准入资源</p></header><div class="tm-inspector-scroll"><div class="tm-wing"><h3>其他资源</h3>${inventory || '<div class="tm-empty">暂无资源</div>'}${diagnosticLine}</div></div></div>`;
    }
    const childOwner = (row.owners || []).find(item => !item.is_root && item.session_id);
    const source = (row.owners || []).map(item => `<span class="tm-chip">${esc(item.is_root ? '主卡' : '子卡')} · ${esc(item.name)}</span>`).join('');
    const relation = relationText(row);
    const detailTitle = ({
      MR: 'MR 详情', PR: 'PR 详情', ISSUE: 'Issue 详情', CR: '变更详情',
      DEPLOY: '发布详情', DOC: '文档详情', REPORT: '报告详情',
      CHANGE: '代码变更详情', LINK: '链接详情',
    })[row.map_type] || '资源详情';
    return `<div class="tm-inspector"><header class="tm-inspector-head"><h2>${detailTitle}</h2></header>`
      + `<div class="tm-inspector-scroll"><div class="tm-inspect"><h3>${esc(row.display_title)}</h3><div class="tm-inspect-id">${esc(row.display_id || row.id)}</div>`
      + `<div class="tm-inspect-status ${statusTone(row)}">当前状态 · ${esc(statusText(row))}</div>`
      + `<section class="tm-inspect-block"><h4>为什么需要关注</h4><p>${esc(row.reason || '与当前任务交付直接相关。')}</p></section>`
      + (row.merge_gate ? `<section class="tm-inspect-block"><h4>合并前检查</h4><p>${['comments', 'blocking_ci', 'review_evidence'].map(key => `<span class="tm-chip">${esc(gateLabel(key, row.merge_gate[key]))}</span>`).join('')}</p></section>` : '')
      + (source ? `<section class="tm-inspect-block"><h4>由谁推进</h4><p>${source}</p></section>` : '')
      + (relation ? `<section class="tm-inspect-block"><h4>依赖关系</h4><p>${esc(relation)}</p></section>` : '') + `</div>`
      + `<div class="tm-wing"><h3>其他资源</h3>${quick}${secondary}${removedHtml}${diagnosticLine}</div></div>`
      + `<div class="tm-inspect-actions"><button class="primary" data-tm-open${row.url ? '' : ' disabled'}>打开原工具</button>`
      + `<button data-tm-enter-card${childOwner ? '' : ' disabled'}>进入负责子卡</button>`
      + `<button class="quiet" data-tm-exclude${row.placement === 'current' ? '' : ' disabled'}>移出当前地图</button></div></div>`;
  }

  function render() {
    const pane = ensurePane();
    if (!pane || !S.active) return;
    pane.innerHTML = paneHtml();
    const rail = document.querySelector('#termModal .termres');
    if (rail) {
      rail.hidden = false;
      rail.innerHTML = inspectorHtml();
    }
    bind(pane, rail);
    callbacks.onStateChange({ ...S });
  }

  function bind(pane, rail) {
    [pane, rail].filter(Boolean).forEach(root => {
      root.querySelectorAll('[data-tm-resource]').forEach(node => {
        node.onclick = event => {
          event.stopPropagation();
          selectResource(node.dataset.tmResource);
        };
      });
      root.querySelectorAll('[data-tm-mode]').forEach(node => {
        node.onclick = () => { S.mode = node.dataset.tmMode; render(); };
      });
      root.querySelectorAll('[data-tm-group]').forEach(node => {
        node.ontoggle = () => {
          if (node.open) {
            S.expandedType = node.dataset.tmGroup;
            root.querySelectorAll('[data-tm-group]').forEach(other => {
              if (other !== node) other.open = false;
            });
          } else if (S.expandedType === node.dataset.tmGroup) {
            S.expandedType = '';
          }
        };
      });
      root.querySelectorAll('[data-tm-stage]').forEach(node => {
        node.onclick = () => {
          const type = node.dataset.tmStage;
          if (!type) return;
          S.mode = ['MR', 'PR', 'CHANGE'].includes(type) ? 'mr'
            : type === 'ISSUE' || type === 'DOC' || type === 'REPORT' ? 'materials' : 'overview';
          S.expandedType = type;
          render();
          requestAnimationFrame(() => document.querySelector(`[data-tm-group="${CSS.escape(type)}"]`)?.scrollIntoView({ block: 'nearest' }));
        };
      });
      root.querySelectorAll('[data-tm-rule]').forEach(node => {
        node.onclick = () => {
          const note = root.querySelector('[data-tm-rule-note]');
          if (!note) return;
          note.hidden = !note.hidden;
          node.textContent = note.hidden ? '判定规则 +' : '判定规则 −';
        };
      });
      root.querySelectorAll('[data-tm-clear-owner]').forEach(node => {
        node.onclick = () => selectOwner(null, '');
      });
      root.querySelectorAll('[data-tm-copy]').forEach(node => {
        node.onclick = copyReviewList;
      });
      root.querySelectorAll('[data-tm-retry]').forEach(node => {
        node.onclick = () => load(true);
      });
      root.querySelectorAll('[data-tm-open]').forEach(node => {
        node.onclick = () => {
          const row = selectedResource();
          if (!row || !row.url) return;
          if (!callbacks.openResource(row)) window.open(row.url, '_blank', 'noopener');
        };
      });
      root.querySelectorAll('[data-tm-enter-card]').forEach(node => {
        node.onclick = () => {
          const row = selectedResource();
          const owner = row && (row.owners || []).find(item => !item.is_root && item.session_id);
          if (owner) callbacks.enterCard(owner);
        };
      });
      root.querySelectorAll('[data-tm-exclude]').forEach(node => {
        node.onclick = () => {
          const row = selectedResource();
          if (row) updateOverride('exclude_from_current', row.id);
        };
      });
      root.querySelectorAll('[data-tm-restore]').forEach(node => {
        node.onclick = () => updateOverride('restore_to_current', node.dataset.tmRestore);
      });
    });
  }

  async function updateOverride(action, resourceId) {
    if (!S.rootId || !resourceId) return;
    try {
      const response = await fetch(`${callbacks.origin()}/api/task-map/override`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ card: S.rootId, resource_id: resourceId, action }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      S.selectedId = '';
      callbacks.notify(action === 'exclude_from_current' ? '已移出当前地图' : '已恢复到当前地图');
      await load(false);
    } catch (error) {
      callbacks.notify(`资源纠错失败：${error && error.message || error}`);
    }
  }

  async function copyText(text) {
    try {
      if (!navigator.clipboard || !navigator.clipboard.writeText) throw new Error('clipboard');
      await navigator.clipboard.writeText(text);
    } catch (_) {
      const area = document.createElement('textarea');
      area.value = text; area.style.position = 'fixed'; area.style.opacity = '0';
      document.body.appendChild(area); area.select(); document.execCommand('copy'); area.remove();
    }
  }

  async function copyReviewList() {
    const rows = currentRows().filter(row => ['MR', 'PR'].includes(row.map_type));
    const pending = rows.filter(row => row.status_bucket !== 'done');
    const completed = rows.filter(row => row.status_bucket === 'done');
    const levels = new Map();
    for (const row of pending) {
      const key = row.order_hint == null ? '待确认' : String(row.order_hint);
      if (!levels.has(key)) levels.set(key, []);
      levels.get(key).push(row);
    }
    const lines = [
      `【${S.data.title || S.data.root_card.name}】MR 评审请求`,
      '',
      S.data.merge_plan && S.data.merge_plan.basis === 'ai-proposed'
        ? '建议评审顺序：AI 根据任务关系整理，依赖尚未确认，不用于自动合并。'
        : '建议评审顺序：当前缺少可靠依赖证据，请评审人按项目并行查看。',
      '',
    ];
    let index = 0;
    for (const [level, items] of levels) {
      for (let offset = 0; offset < items.length; offset += 1) {
        const row = items[offset];
        index += 1;
        const mark = level === '待确认' ? '—' : items.length > 1 ? `${level}${String.fromCharCode(65 + offset)}` : level;
        lines.push(`${mark}｜${row.display_title}${row.display_id ? `（${row.display_id}）` : ''}`);
        lines.push(`链接：${row.url || '未采集到可打开链接'}`);
        lines.push(`作用：${row.reason || row.summary || '当前任务交付'}`);
        if (row.merge_gate) {
          lines.push(`门槛：${gateLabel('comments', row.merge_gate.comments)}｜${gateLabel('blocking_ci', row.merge_gate.blocking_ci)}｜${gateLabel('review_evidence', row.merge_gate.review_evidence)}`);
        }
        lines.push('');
      }
    }
    lines.push('统一合并口径：');
    lines.push('1. 每条有效评论必须解决；不采纳的评论必须回复说明原因。');
    lines.push('2. 卡点 CI 必须通过；已知不可运行的 CI 只能在写明跳过原因后豁免。');
    lines.push('3. 必须存在明确评审意见；人工评审或 Code 平台 AI 评审均可。');
    if (completed.length) {
      lines.push('', '已完成：');
      completed.forEach(row => {
        lines.push(`- ${row.display_title}${row.display_id ? `（${row.display_id}）` : ''}`);
        if (row.url) lines.push(`  ${row.url}`);
      });
    }
    await copyText(lines.join('\n'));
    callbacks.notify(`已复制 ${pending.length} 个待评审 MR、链接、简介与建议顺序`);
  }

  function selectResource(id) {
    S.selectedId = id || '';
    render();
    document.querySelector('#termModal .tm-inspector-scroll')?.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function selectOwner(event, ownerId) {
    if (event && event.stopPropagation) event.stopPropagation();
    S.ownerId = ownerId || '';
    S.selectedId = '';
    if (S.ownerId) S.mode = 'mr';
    render();
    callbacks.onStateChange({ ...S });
  }

  async function load(force = false) {
    if (!S.rootId) return;
    const seq = ++S.request;
    S.loading = true; S.error = '';
    render();
    try {
      const origin = callbacks.origin();
      const url = `${origin}/api/task-map?card=${encodeURIComponent(S.rootId)}${force ? '&refresh=1' : ''}`;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 60000);
      let response;
      try {
        response = await fetch(url, { cache: 'no-store', signal: controller.signal });
      } finally {
        clearTimeout(timeout);
      }
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      if (seq !== S.request || !S.active) return;
      S.data = body; S.error = body.map_error || ''; S.loading = false;
      if (!S.disclosureInitialized) {
        S.expandedType = (body.groups || []).some(group => group.type === 'MR') ? 'MR' : '';
        S.disclosureInitialized = true;
      }
      selectedResource();
      render();
      clearTimeout(S.poll);
      const delay = ['building', 'updating'].includes(body.map_state) ? 3500 : 30000;
      S.poll = setTimeout(() => { if (S.active) load(false); }, delay);
    } catch (error) {
      if (seq !== S.request || !S.active) return;
      S.loading = false; S.error = `资源地图读取失败：${error && error.message || error}`;
      render();
    }
  }

  function open(rootId, ownerId = '') {
    const pane = ensurePane();
    const modal = document.getElementById('termModal');
    if (!pane || !modal || !rootId) return;
    const changed = S.rootId !== rootId;
    S.active = true; S.rootId = rootId; S.ownerId = ownerId || '';
    if (changed) {
      S.data = null; S.selectedId = ''; S.expandedType = ''; S.mode = 'overview';
      S.disclosureInitialized = false;
    }
    const body = modal.querySelector('.termbody');
    body?.classList.add('task-map-open');
    modal.classList.add('task-map-surface');
    modal.querySelector('.termbox')?.classList.add('task-map-active');
    pane.hidden = false;
    const reader = modal.querySelector('.readerpane');
    if (reader) reader.hidden = true;
    modal.querySelector('.termtl')?.setAttribute('hidden', '');
    render();
    load(false);
    callbacks.onStateChange({ ...S });
  }

  function deactivate() {
    if (!S.active) return;
    S.active = false; S.ownerId = '';
    clearTimeout(S.poll);
    const modal = document.getElementById('termModal');
    const pane = modal && modal.querySelector('.task-map-pane');
    const body = modal && modal.querySelector('.termbody');
    if (pane) pane.hidden = true;
    if (body) body.classList.remove('task-map-open');
    modal?.classList.remove('task-map-surface');
    modal?.querySelector('.termbox')?.classList.remove('task-map-active');
    callbacks.onStateChange({ ...S });
  }

  function renderInspector() {
    if (!S.active) return false;
    render();
    return true;
  }

  function navHtml(rootId) {
    const active = S.active && S.rootId === rootId;
    const count = active && S.data ? (S.data.resources || []).length : 0;
    const children = active && S.data ? Math.max(0, (S.data.cards || []).length - 1) : 0;
    return `<button class="tm-nav${active ? ' on' : ''}" onclick="StrayTaskMap.open('${esc(rootId)}')" title="查看当前主卡与子卡共同的任务资源">`
      + '<span class="tm-nav-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><rect x="4" y="4" width="6" height="6"/><rect x="14" y="4" width="6" height="6"/><rect x="4" y="14" width="6" height="6"/><rect x="14" y="14" width="6" height="6"/></svg></span>'
      + `<span class="tm-nav-copy"><b>资源总览</b>`
      + `<small>当前主卡${children ? ` + ${children} 张子卡` : ''}</small></span>`
      + `<span class="tm-nav-count">${count ? `${count} 项` : '↗'}</span></button>`;
  }

  function sideFootHtml() {
    return '<div class="tm-side-foot">点击子卡，仅查看它承担的资源。</div>';
  }

  function configure(next) {
    callbacks = { ...callbacks, ...(next || {}) };
    injectStyle();
  }

  window.StrayTaskMap = {
    configure, open, deactivate, isActive: rootId => S.active && (!rootId || S.rootId === rootId),
    selectOwner, selectResource, renderInspector, navHtml, sideFootHtml, compactRailHtml,
    state: () => ({ ...S }), load,
  };
})();
