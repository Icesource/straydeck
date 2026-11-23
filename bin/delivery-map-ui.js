/* DD-058 Delivery Map projection.
 *
 * The center keeps the quiet merge-order view.  The right rail is a separate,
 * compact projection: resources are switched by type and confirmed MR
 * dependencies are drawn in a fixed-width git-style trace.  It never indents
 * rows or turns the rail into a general graph editor.
 */
(() => {
  'use strict';

  const S = {
    active: false,
    rootId: '',
    ownerId: '',
    selectedMr: '',
    expandedMr: '',
    showAllShared: false,
    data: null,
    loading: false,
    error: '',
    request: 0,
    poll: 0,
    choice: null,
    railTabs: Object.create(null),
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
  const q = (root, selector) => (root || document).querySelector(selector);
  const qa = (root, selector) => [...(root || document).querySelectorAll(selector)];
  const typeLabel = { MR: 'MR', ISSUE: 'ISSUE', DOC: 'DOC', DIFF: 'DIFF', CI: 'CI', REPORT: 'REPORT', DEPLOY: 'DEPLOY', LINK: 'LINK' };
  const stateLabel = {
    merged: '已合并', approved: '已批准', pending: '进行中', open: '进行中',
    closed: '已关闭', unknown: '状态未知', live: '已发布', failed: '失败',
  };
  const gateName = { ci: 'CI', review: '评审', comments: '评论' };
  const gateFallback = {
    unknown: '未知', running: '进行中', passed: '通过', failed: '失败', waived: '已豁免',
    pending: '待评审', approved: '已批准', changes_requested: '需修改',
    open: '待处理', closed: '已闭环',
  };

  function injectStyle() {
    if (document.getElementById('delivery-map-style')) return;
    const style = document.createElement('style');
    style.id = 'delivery-map-style';
    style.textContent = `
      .delivery-map-pane{--dm-bg:var(--bg);--dm-panel:var(--bg-elev);--dm-raised:var(--bg-row);--dm-hover:var(--bg-row-hover);--dm-hair:var(--hair);--dm-hair2:var(--hair-soft);--dm-ink:var(--ink);--dm-dim:var(--ink-dim);--dm-faint:var(--ink-faint);--dm-run:var(--run);--dm-warn:var(--needs);--dm-bad:#ff7a7a;--dm-ok:var(--done);--dm-mr:var(--mr);--dm-issue:#d7a55f;--dm-doc:var(--cr);--dm-diff:#c98aa9;--dm-ci:#7ca6d8;--dm-report:#72b6a5;--dm-deploy:var(--cd);--dm-link:var(--ink-dim);display:flex;flex:1;min-width:0;min-height:0;overflow:hidden;background:var(--bg);color:var(--ink);font-family:var(--sans)}
      .delivery-map-pane[hidden]{display:none}.termbody.delivery-map-open .termstack,.termbody.delivery-map-open>.termshots{display:none!important}.termbody.delivery-map-open .termwork>.readerpane{display:none!important}.termbody.delivery-map-open .termwork{min-width:0}.termbox.delivery-map-active .termidentity{display:none}
      .delivery-nav{display:grid;grid-template-columns:28px minmax(0,1fr) auto;gap:9px;align-items:center;width:100%;box-sizing:border-box;margin:0 0 9px;padding:10px 8px;border:0;border-top:1px solid rgba(255,255,255,.08);border-bottom:1px solid rgba(255,255,255,.08);border-radius:0;background:transparent;color:var(--ink);text-align:left;cursor:pointer}.delivery-nav:hover,.delivery-nav.on{background:#171b20;box-shadow:inset 2px 0 #5d829d}.delivery-nav-icon{width:25px;height:25px;display:grid;place-items:center;border:1px solid rgba(120,175,210,.42);color:#78afd2}.delivery-nav-icon svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.7}.delivery-nav-copy{min-width:0}.delivery-nav-copy b{display:block;font-size:11px;font-weight:600}.delivery-nav-copy small{display:block;margin-top:3px;font-size:9px;color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.delivery-nav-count{font:9px var(--mono);color:var(--ink-faint)}.delivery-side-foot{margin-top:auto;padding:11px 13px;border-top:1px solid rgba(255,255,255,.07);color:var(--ink-faint);font-size:9.5px;line-height:1.55;background:rgba(20,20,25,.24)}.tside-item.delivery-owner-on{background:rgba(91,203,177,.08)!important;border-left-color:var(--run)!important}
      body.surface-mode .delivery-map-surface .termside .tside-context{padding:16px 14px 13px}body.surface-mode .delivery-map-surface .termside .ws-kicker{font-size:8.5px}body.surface-mode .delivery-map-surface .termside .tside-h-n{font-size:15px;line-height:1.35;font-weight:700}body.surface-mode .delivery-map-surface .termside .tside-h-sub{margin-top:4px;font:400 9.5px/1.55 var(--sans)}body.surface-mode .delivery-map-surface .termside .ws-side-status{margin-top:10px;font-size:9.5px}body.surface-mode .delivery-map-surface .termside .tside-children{display:flex;flex:1;flex-direction:column;padding:10px 8px 8px}body.surface-mode .delivery-map-surface .termside .tside-sub-h{margin:11px 7px 6px;font-size:8px;font-weight:400;letter-spacing:.08em}body.surface-mode .delivery-map-surface .termside .tside-item{min-height:0;padding:9px 8px;margin:1px 0;font-size:10.5px}
      .dm-shell{display:flex;flex:1;min-width:0;min-height:0;flex-direction:column}.dm-topbar{height:42px;display:flex;align-items:center;gap:9px;padding:0 18px;border-bottom:1px solid rgba(255,255,255,.05);background:rgba(255,255,255,.015);flex:none}.dm-topbar b{font-size:12px;font-weight:600}.dm-topbar span{color:var(--ink-faint);font-size:10.5px}.dm-topbar button{margin-left:auto;height:27px;border:1px solid var(--hair);border-radius:6px;background:transparent;color:var(--ink-dim);padding:0 9px;cursor:pointer;font-size:10.5px}.dm-topbar button:hover{border-color:var(--ink-faint);color:var(--ink)}
      .dm-scroll{flex:1;min-height:0;overflow:auto;padding:25px 28px 48px;scrollbar-width:thin;scrollbar-color:transparent transparent}.dm-scroll:hover{scrollbar-color:rgba(190,190,200,.20) transparent}.dm-empty{padding:26px;border:1px dashed var(--hair);border-radius:7px;color:var(--ink-faint);text-align:center;font-size:12.5px}.dm-error{margin:0 0 14px;padding:9px 11px;border:1px solid rgba(255,122,122,.35);border-radius:7px;color:#ff8d8d;font-size:12px}.dm-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:24px;align-items:end}.dm-head h1{margin:0;font-size:20px;font-weight:650;letter-spacing:-.015em}.dm-head p{max-width:720px;margin:6px 0 0;color:var(--ink-dim);font-size:13px;line-height:1.55;text-wrap:pretty}.dm-head-meta{text-align:right}.dm-head-meta b{display:block;font:600 12px var(--mono)}.dm-head-meta span{display:block;margin-top:4px;color:var(--ink-faint);font-size:10.5px}.dm-state{display:inline-flex;align-items:center;gap:7px;margin-top:8px;color:var(--ink-faint);font-size:10.5px}.dm-state::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--done)}.dm-state.updating::before,.dm-state.building::before{background:var(--needs);animation:dm-pulse 1.5s infinite}@keyframes dm-pulse{50%{opacity:.35}}
      .dm-type{--type:var(--dm-link);display:inline-flex;align-items:center;justify-content:center;min-width:36px;height:19px;padding:0 5px;border:1px solid color-mix(in srgb,var(--type) 38%,transparent);border-radius:4px;background:transparent;color:var(--type);font:700 8px var(--mono);letter-spacing:.03em}.dm-type.MR{--type:var(--dm-mr)}.dm-type.ISSUE{--type:var(--dm-issue)}.dm-type.DOC{--type:var(--dm-doc)}.dm-type.DIFF{--type:var(--dm-diff)}.dm-type.CI{--type:var(--dm-ci)}.dm-type.REPORT{--type:var(--dm-report)}.dm-type.DEPLOY{--type:var(--dm-deploy)}.dm-type.LINK{--type:var(--dm-link)}.dm-type.mini{min-width:30px;height:18px;font-size:7.5px;padding:0 3px}
      .dm-section-head{display:flex;align-items:center;gap:9px;margin:20px 0 9px}.dm-section-head::after{content:"";height:1px;flex:1;background:var(--hair-soft)}.dm-section-head b{font:500 10.5px var(--mono);letter-spacing:.04em;color:var(--ink-dim)}.dm-section-head span{color:var(--ink-faint);font-size:10px}.dm-section-head button{order:3;border:0;background:transparent;color:var(--run);cursor:pointer;font-size:10px}.dm-shared-list{display:flex;flex-wrap:wrap;gap:6px}.dm-shared-resource{min-width:0;max-width:330px;height:34px;display:flex;gap:7px;align-items:center;padding:0 8px;border:1px solid var(--hair-soft);border-radius:5px;background:var(--bg-row)}.dm-shared-resource>button{min-width:0;border:0;background:transparent;padding:0;text-align:left;color:var(--ink);cursor:pointer}.dm-shared-resource b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;font-weight:500}.dm-shared-resource small{color:var(--ink-faint);font-size:9px;white-space:nowrap}
      .dm-deliveries{display:flex;flex-direction:column;gap:32px;margin-top:27px}.dm-delivery{min-width:0}.dm-delivery+.dm-delivery{padding-top:28px;border-top:1px solid var(--hair)}.dm-delivery-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:18px;align-items:end;margin-bottom:17px}.dm-delivery-head h2{margin:0;font-size:15px;font-weight:650}.dm-delivery-head p{margin:4px 0 0;color:var(--ink-dim);font-size:12px;line-height:1.5}.dm-delivery-stat{color:var(--ink-faint);font-size:10.5px;white-space:nowrap}.dm-delivery-stat b{color:var(--run);font-weight:600}
      .dm-order{display:flex;flex-direction:column;gap:21px}.dm-order-step{min-width:0}.dm-order-step.current{margin:0}.dm-step-label{display:flex;align-items:center;gap:9px;margin:0 2px 8px}.dm-step-label::after{content:"";height:1px;flex:1;background:var(--hair-soft)}.dm-step-label b{font-size:11.5px;font-weight:600;color:var(--ink-dim)}.dm-step-label small{color:var(--ink-faint);font-size:10px}.dm-step-label.current b{color:var(--run)}.dm-step-label.current::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--run);box-shadow:0 0 7px color-mix(in srgb,var(--run) 55%,transparent)}.dm-step-list{min-width:0;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px}.dm-step-list.size-1{grid-template-columns:minmax(0,520px)}.dm-step-list.size-2{grid-template-columns:repeat(2,minmax(0,1fr))}.dm-order-mr{min-width:0;border:1px solid var(--hair-soft);border-radius:7px;background:var(--bg-row);overflow:hidden}.dm-order-mr:hover{border-color:var(--hair)}.dm-order-mr.selected{grid-column:1/-1;border-color:color-mix(in srgb,var(--run) 50%,transparent);background:var(--run-bg)}.dm-order-main{width:100%;min-height:76px;display:grid;grid-template-columns:minmax(0,1fr) auto 15px;grid-template-areas:"copy status chevron" "id relation relation";gap:8px 9px;align-content:center;border:0;background:transparent;padding:11px 12px;color:var(--ink);text-align:left;cursor:pointer}.dm-order-main:hover{background:var(--bg-row-hover)}.dm-order-copy{grid-area:copy;min-width:0}.dm-order-title{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:14px;font-weight:600}.dm-order-id{grid-area:id;min-width:0;display:flex;align-items:center;gap:6px;overflow:hidden;color:var(--ink-faint);font:10px var(--mono);white-space:nowrap}.dm-order-relation{grid-area:relation;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-faint);font-size:10.5px}.dm-order-main>.dm-status{grid-area:status}.dm-status{color:var(--ink-dim);font:10px var(--mono);white-space:nowrap}.dm-status.bad{color:var(--dm-bad)}.dm-status.warn{color:var(--needs)}.dm-status.ok{color:var(--done)}.dm-chevron{grid-area:chevron;color:var(--ink-faint);font-size:14px;transition:transform .16s ease}.dm-order-mr.selected .dm-chevron,.dm-rail-mr.expanded .dm-chevron{transform:rotate(180deg)}
      .dm-mr-details{display:grid;grid-template-columns:minmax(180px,.9fr) minmax(240px,1.2fr) auto;gap:18px;padding:13px 12px 14px;border-top:1px solid var(--hair-soft);background:var(--proj-open)}.dm-detail-block{min-width:0}.dm-detail-block>label{display:block;margin-bottom:7px;color:var(--ink-faint);font:9px var(--mono);letter-spacing:.06em}.dm-gates{display:flex;flex-wrap:wrap;gap:7px 11px}.dm-gate{display:inline-flex;align-items:center;gap:5px;color:var(--ink-dim);font-size:10.5px}.dm-gate::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--idle)}.dm-gate.bad{color:var(--dm-bad)}.dm-gate.bad::before{background:var(--dm-bad)}.dm-gate.warn{color:var(--needs)}.dm-gate.warn::before{background:var(--needs)}.dm-gate.ok{color:var(--done)}.dm-gate.ok::before{background:var(--done)}.dm-detail-resources{display:flex;flex-wrap:wrap;gap:6px}.dm-res-shell{display:flex;min-width:0}.dm-res-open{height:29px;max-width:210px;display:flex;align-items:center;gap:6px;border:1px solid var(--hair);border-radius:5px 0 0 5px;background:var(--bg-row);padding:0 7px;color:var(--ink-dim);cursor:pointer}.dm-res-open:hover{border-color:var(--ink-faint);color:var(--ink)}.dm-res-open span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px}.dm-res-more{width:27px;border:1px solid var(--hair);border-left:0;border-radius:0 5px 5px 0;background:var(--bg-row);color:var(--ink-faint);cursor:pointer}.dm-open-mr{align-self:end;height:29px;border:1px solid color-mix(in srgb,var(--mr) 45%,transparent);border-radius:5px;background:transparent;color:var(--mr);padding:0 10px;cursor:pointer;font-size:10px}
      .dm-unplaced{margin-top:18px;padding:10px 11px;border:1px dashed color-mix(in srgb,var(--needs) 35%,var(--hair));border-radius:6px;background:var(--needs-bg);color:var(--ink-dim);font-size:11px;line-height:1.5}.dm-unplaced b{margin-left:8px;color:var(--needs)}
      .termres .dm-rail-shell,.dm-compact{--dm-panel:var(--bg-elev);--dm-ink:var(--ink);--dm-dim:var(--ink-dim);--dm-faint:var(--ink-faint);--dm-hair:var(--hair);--dm-hair2:var(--hair-soft);--dm-run:var(--run);--dm-warn:var(--needs);--dm-bad:#ff7a7a;--dm-ok:var(--done);--dm-mr:var(--mr);--dm-issue:#d7a55f;--dm-doc:var(--cr);--dm-diff:#c98aa9;--dm-ci:#7ca6d8;--dm-report:#72b6a5;--dm-deploy:var(--cd);--dm-link:var(--ink-dim)}
      .termres .dm-rail-shell{height:100%;min-height:0;display:flex;flex-direction:column;background:transparent;color:var(--ink);font-family:var(--sans)}
      .dm-rail-head{padding:15px 14px 12px;border-bottom:1px solid rgba(255,255,255,.06);background:rgba(20,20,25,.30)}.dm-rail-kicker{display:flex;align-items:center;color:var(--ink-faint);font:9px var(--mono);letter-spacing:.12em;text-transform:uppercase}.dm-rail-kicker span{margin-left:auto;color:var(--done)}.dm-rail-head h2{margin:6px 0 3px;font-size:14px;font-weight:650}.dm-rail-head p{margin:0;color:rgba(224,225,232,.58);font-size:11.5px;line-height:1.45}
      .dm-rail-scroll{flex:1;min-height:0;overflow:auto;padding:10px 9px 16px;scrollbar-width:thin;scrollbar-color:transparent transparent}.dm-rail-scroll:hover{scrollbar-color:rgba(190,190,200,.20) transparent}
      .dm-rail-shell>.dm-resource-tabs,.dm-compact>.dm-resource-tabs{height:43px;flex:none;display:grid;grid-template-columns:repeat(4,1fr);padding:0 8px;border-bottom:1px solid var(--hair-soft);background:rgba(26,27,32,.48)}.dm-resource-tab{position:relative;border:0;background:transparent;color:var(--ink-faint);cursor:pointer;font-size:10.5px;white-space:nowrap}.dm-resource-tab:hover{color:var(--ink-dim)}.dm-resource-tab.on{color:var(--ink)}.dm-resource-tab.on::after{content:"";position:absolute;left:8px;right:8px;bottom:-1px;height:1px;background:var(--run)}.dm-resource-tab .count{margin-left:3px;color:var(--ink-faint);font:9px var(--mono)}
      .dm-compact{height:auto;min-height:0;flex:1;display:flex;flex-direction:column}.dm-compact>.dm-rail-scroll{padding:10px 9px 18px}.dm-resource-panel{min-height:100%}.dm-resource-panel[hidden]{display:none}.dm-panel-summary{height:31px;display:flex;align-items:center;gap:6px;padding:0 7px;margin-bottom:5px;color:var(--ink-faint);font-size:9.5px}.dm-panel-summary strong{font-weight:550;color:var(--ink-dim)}.dm-panel-summary span:last-child{margin-left:auto}
      .dm-rail-delivery+.dm-rail-delivery{margin-top:12px;padding-top:9px;border-top:1px solid var(--hair-soft)}.dm-rail-delivery-head{height:25px;display:flex;align-items:center;gap:7px;padding:0 7px;color:var(--ink-faint);font:9px var(--mono)}.dm-rail-delivery-head::after{content:"";height:1px;flex:1;background:var(--hair-soft)}.dm-rail-delivery-head b{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-dim);font-weight:550}.dm-rail-delivery-head span{order:3;white-space:nowrap}
      .dm-dependency-order{position:relative;display:flex;flex-direction:column;gap:1px}.dm-dependency-graph{position:absolute;z-index:2;left:4px;top:0;width:26px;overflow:visible;pointer-events:none}.dm-dependency-graph .edge{fill:none;stroke:rgba(121,174,210,.5);stroke-width:1.2;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke;transition:opacity .12s,stroke .12s,stroke-width .12s}.dm-dependency-graph .node{stroke-width:1.15;vector-effect:non-scaling-stroke;transition:opacity .12s,stroke-width .12s}.dm-dependency-graph .node.warn{fill:var(--needs);stroke:var(--needs)}.dm-dependency-graph .node.bad{fill:var(--dm-bad);stroke:var(--dm-bad)}.dm-dependency-graph .node.ok{fill:var(--done);stroke:var(--done)}.dm-dependency-graph .node.done{fill:var(--bg-elev);stroke:var(--ink-faint)}.dm-dependency-order.tracing .dm-dependency-graph .edge:not(.active),.dm-dependency-order.tracing .dm-dependency-graph .node:not(.active){opacity:.08}.dm-dependency-graph .edge.active{opacity:1;stroke:#8fc3e5;stroke-width:1.8}.dm-dependency-graph .node.active{opacity:1;stroke-width:2}
      .dm-dependency-order .dm-rail-mr{height:55px;min-height:55px;overflow:visible;border-radius:7px;background:transparent;opacity:1;transition:opacity .12s ease,background .12s ease}.dm-dependency-order .dm-rail-mr:hover,.dm-dependency-order .dm-rail-mr.selected{background:var(--bg-row-hover)}.dm-dependency-order .dm-rail-mr.selected{box-shadow:inset 2px 0 var(--mr)}.dm-dependency-order.tracing .dm-rail-mr:not(.relation-source):not(.relation-linked){opacity:.27}.dm-dependency-order .dm-rail-mr.relation-source{background:var(--bg-row-hover)}.dm-dependency-order .dm-rail-mr.relation-linked{background:rgba(121,174,210,.075)}.dm-dependency-order .dm-rail-mr.done{opacity:.5}.dm-dependency-order .dm-rail-mr.done .dm-rail-title{color:var(--ink-dim)}.dm-dependency-order .dm-rail-mr.done .dm-signal{color:var(--ink-faint)}.dm-dependency-order .dm-rail-mr.done:hover,.dm-dependency-order .dm-rail-mr.done.selected,.dm-dependency-order .dm-rail-mr.done.relation-source,.dm-dependency-order .dm-rail-mr.done.relation-linked{opacity:.82}
      .dm-dependency-order .dm-rail-main{box-sizing:border-box;width:100%;height:55px;min-height:55px;display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"title status" "meta meta";gap:3px 8px;align-content:center;border:0;border-radius:7px;background:transparent;padding:8px 7px 8px 35px;color:var(--ink);text-align:left;cursor:pointer}.dm-dependency-order .dm-rail-title{grid-area:title;min-width:0;display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:600}.dm-mr-status{grid-area:status;align-self:center;justify-self:end;color:var(--ink-faint);font-size:9px;white-space:nowrap}.dm-mr-status.warn{color:var(--needs)}.dm-mr-status.bad{color:var(--dm-bad)}.dm-mr-status.ok{color:var(--done)}.dm-mr-status.done{color:var(--ink-faint)}
      .dm-dependency-order .dm-rail-meta{grid-area:meta;min-width:0;display:flex!important;align-items:center;gap:7px;margin:0;overflow:visible;color:var(--ink-faint);font:9px var(--mono)!important}.dm-dependency-order .dm-rail-repo{min-width:0;flex:1 1 auto;display:inline-flex;align-items:center;gap:5px;color:#9899a1;cursor:help;font-family:var(--mono)}.dm-dependency-order .dm-rail-repo::after{content:none}.dm-rail-repo svg{width:11px;height:11px;flex:none;fill:none;stroke:currentColor;stroke-width:1.25;stroke-linecap:round;stroke-linejoin:round}.dm-repo-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dm-signal-set{display:flex;flex:none;align-items:center;gap:2px;margin-left:auto}.dm-signal{height:21px;min-width:23px;display:inline-flex;align-items:center;justify-content:center;gap:2px;border:0;border-radius:5px;background:transparent;padding:0 4px;color:var(--ink-faint);cursor:help;font:8.5px var(--mono)}.dm-signal:hover{background:rgba(255,255,255,.07)}.dm-signal svg{width:12px;height:12px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}.dm-signal.ok{color:var(--done)}.dm-signal.warn{color:var(--needs)}.dm-signal.bad{color:var(--dm-bad)}.dm-signal.idle{color:var(--ink-faint)}
      .dm-flat-list{display:flex;flex-direction:column;gap:2px}.dm-flat-row{box-sizing:border-box;width:100%;min-height:50px;display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"title state" "meta state";gap:3px 8px;align-content:center;border:0;border-radius:7px;background:transparent;padding:8px;color:var(--ink);text-align:left;cursor:pointer}.dm-flat-row:hover{background:var(--bg-row-hover)}.dm-flat-title{grid-area:title;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:550}.dm-flat-meta{grid-area:meta;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-faint);font:9.5px var(--mono)}.dm-flat-state{grid-area:state;align-self:center;color:var(--ink-dim);font-size:9.5px;white-space:nowrap}.dm-flat-state.ok{color:var(--done)}.dm-flat-state.warn{color:var(--needs)}.dm-flat-state.bad{color:var(--dm-bad)}.dm-panel-empty{padding:42px 15px;color:var(--ink-faint);text-align:center;font-size:11px;line-height:1.7}
      .dm-watch-summary{display:block;width:100%;border:0;background:none;padding:2px 8px 7px;color:var(--ink-dim);text-align:left;font:10px var(--sans);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;cursor:pointer}.dm-watch-summary:hover{color:var(--run)}.dm-dependency-order .dm-rail-mr:has(.dm-watch-summary){height:78px;min-height:78px}
      .dm-hover-tip{position:fixed;z-index:100001;width:228px;box-sizing:border-box;padding:10px 11px;border:1px solid #484951;border-radius:8px;background:#222329;color:var(--ink);box-shadow:0 14px 38px rgba(0,0,0,.5);pointer-events:none;opacity:0;transform:translateY(3px);transition:opacity .12s,transform .12s}.dm-hover-tip.show{opacity:1;transform:translateY(0)}.dm-hover-tip strong{display:block;margin-bottom:4px;font-size:10.5px;font-weight:600}.dm-hover-tip p{margin:0;color:var(--ink-dim);font-size:10px;line-height:1.55;text-wrap:pretty}
      .dm-mr-preview{position:fixed;z-index:100000;width:282px;box-sizing:border-box;padding:13px 14px 12px;border:1px solid #474850;border-radius:9px;background:rgba(32,33,39,.98);color:var(--ink);box-shadow:0 18px 48px rgba(0,0,0,.48);pointer-events:none;opacity:0;transform:translateX(5px);transition:opacity .12s ease,transform .12s ease}.dm-mr-preview::after{content:"";position:absolute;right:-5px;top:24px;width:8px;height:8px;border-top:1px solid #474850;border-right:1px solid #474850;background:#202127;transform:rotate(45deg)}.dm-mr-preview.show{opacity:1;transform:translateX(0)}.dm-mr-preview-head{display:flex;align-items:center;gap:8px;margin-bottom:5px;color:var(--ink-faint);font:9px var(--mono)}.dm-mr-preview-repo{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dm-mr-preview-state{margin-left:auto;white-space:nowrap}.dm-mr-preview-state.warn{color:var(--needs)}.dm-mr-preview-state.bad{color:var(--dm-bad)}.dm-mr-preview-state.ok{color:var(--done)}.dm-mr-preview-title{display:block;font-size:12px;font-weight:620;line-height:1.45;text-wrap:pretty}.dm-mr-preview-purpose{margin:7px 0 9px;color:var(--ink-dim);font-size:10px;line-height:1.55;text-wrap:pretty}.dm-mr-preview-purpose:empty{display:none}.dm-mr-preview-facts{margin:0;border-top:1px solid var(--hair-soft)}.dm-mr-preview-fact{display:grid;grid-template-columns:52px minmax(0,1fr);gap:8px;padding-top:7px;margin-top:7px}.dm-mr-preview-fact[hidden]{display:none}.dm-mr-preview-fact dt{color:var(--ink-faint);font-size:9px}.dm-mr-preview-fact dd{min-width:0;margin:0;color:var(--ink-dim);font-size:9.5px;line-height:1.45;text-wrap:pretty}.dm-mr-preview-fact.attention dd{color:var(--ink)}
      .dm-rail-foot{height:42px;flex:none;display:flex;align-items:center;gap:8px;padding:0 12px;border-top:1px solid rgba(255,255,255,.06);background:rgba(20,20,25,.30);color:var(--ink-faint);font-size:9.5px}.dm-rail-foot span{margin-left:auto;color:var(--run)}.dm-rail-foot button{height:28px;border:0;background:transparent;color:var(--run);padding:0;cursor:pointer;font-size:10px}
      .dm-resource-menu{position:fixed;z-index:99999;min-width:150px;padding:4px;border:1px solid #42434d;border-radius:6px;background:#22232a;box-shadow:0 12px 30px rgba(0,0,0,.4)}.dm-resource-menu button{display:block;width:100%;height:31px;border:0;background:transparent;color:#c7c5cd;text-align:left;padding:0 8px;cursor:pointer;font-size:10.5px}.dm-resource-menu button:hover{background:#2b2c34;color:#fff}.dm-choice-backdrop{position:absolute;inset:0;z-index:30;display:grid;place-items:center;background:rgba(9,9,12,.7)}.dm-choice{width:min(380px,calc(100% - 40px));padding:18px;border:1px solid #41434d;border-radius:8px;background:#1d1e24;box-shadow:0 20px 50px rgba(0,0,0,.45)}.dm-choice h3{margin:0;font-size:15px}.dm-choice p{margin:7px 0 13px;color:var(--dm-dim);font-size:11.5px;line-height:1.55}.dm-choice button{width:100%;min-height:34px;margin-top:5px;border:1px solid var(--dm-hair);background:#18191e;color:var(--dm-ink);cursor:pointer}.dm-choice button.close{color:var(--dm-faint)}
      @media(max-width:1460px){.dm-scroll{padding:22px 20px 42px}.dm-step-list{grid-template-columns:repeat(2,minmax(0,1fr))}.dm-step-list.size-1{grid-template-columns:minmax(0,500px)}.dm-mr-details{grid-template-columns:minmax(165px,.8fr) minmax(200px,1.1fr) auto}.dm-head h1{font-size:19px}}
      @media(max-width:1180px){.dm-step-list,.dm-step-list.size-2{grid-template-columns:1fr}.dm-step-list.size-1{grid-template-columns:1fr}}
    `;
    document.head.appendChild(style);
  }

  function ensurePane() {
    injectStyle();
    const modal = document.getElementById('termModal');
    if (!modal) return null;
    let pane = q(modal, '.delivery-map-pane');
    if (!pane) {
      pane = document.createElement('section');
      pane.className = 'delivery-map-pane';
      pane.hidden = true;
      q(modal, '.termwork')?.appendChild(pane);
    }
    return pane;
  }

  const resources = () => S.data?.resources || [];
  const resourceById = id => resources().find(row => row.id === id || (row.alias_ids || []).includes(id));
  const deliveries = () => S.data?.deliveries || [];
  const placedMrs = () => deliveries().flatMap(delivery => orderedMrs(delivery));
  const allMrs = () => placedMrs().concat(S.data?.unplaced_mrs || []);
  const mrById = id => allMrs().find(row => row.id === id);
  const currentRailCardId = () => S.ownerId || S.data?.scope_card_id
    || S.data?.requested_card_id || S.rootId || S.data?.root_card_id || '';
  const belongsToCard = (row, cardId) => !cardId
    || (row?.owner_card_ids || []).includes(cardId);

  function scopeDataForCard(data, cardId) {
    if (!data || !cardId) return data;
    const scopedResources = (data.resources || []).filter(row => belongsToCard(row, cardId));
    const resourceIds = new Set(scopedResources.map(row => row.id));
    const deliveries = (data.deliveries || []).map(delivery => {
      const mrs = (delivery.mrs || []).filter(row => belongsToCard(row, cardId));
      const mrIds = new Set(mrs.map(row => row.id));
      return {
        ...delivery,
        mrs,
        waves: (delivery.waves || []).map(wave => wave.filter(id => mrIds.has(id))).filter(wave => wave.length),
        edges: (delivery.edges || []).filter(edge => mrIds.has(edge.dependent) && mrIds.has(edge.prerequisite)),
        attachments: (delivery.attachments || []).filter(row => resourceIds.has(row.resource_id)),
      };
    }).filter(delivery => delivery.mrs.length || delivery.attachments.length);
    return {
      ...data,
      scope_card_id: cardId,
      resources: scopedResources,
      deliveries,
      unplaced_mrs: (data.unplaced_mrs || []).filter(row => belongsToCard(row, cardId)),
      kept_resource_ids: (data.kept_resource_ids || []).filter(id => resourceIds.has(id)),
    };
  }
  const statusText = mr => stateLabel[String(mr?.status || '').toLowerCase()] || mr?.status || (mr?.merged ? '已合并' : '状态未知');
  const typeChip = (type, mini = false) => `<span class="dm-type ${esc(type)}${mini ? ' mini' : ''}">${esc(typeLabel[type] || type || 'LINK')}</span>`;
  const displayTitle = mr => {
    const title = String(mr?.title || '').trim();
    const repo = String(mr?.repo || '').trim();
    if (!title || !repo) return title || '未命名任务';
    for (const separator of [' · ', ' / ', ': ', ' - ']) {
      const prefix = `${repo}${separator}`;
      if (title.toLocaleLowerCase().startsWith(prefix.toLocaleLowerCase())) return title.slice(prefix.length).trim();
    }
    return title;
  };
  const gateTone = state => ['failed', 'changes_requested'].includes(state) ? 'bad'
    : ['running', 'pending', 'open'].includes(state) ? 'warn'
      : ['passed', 'approved', 'closed', 'waived'].includes(state) ? 'ok' : '';
  const gateSummary = fact => fact?.summary || gateFallback[fact?.state || 'unknown'] || '未知';
  const gateFacts = mr => ['ci', 'review', 'comments'].map(key => ({
    key, name: gateName[key], ...(mr?.gates?.[key] || { state: 'unknown' }),
  }));
  const gateBadges = mr => `<div class="dm-gates">${gateFacts(mr).map(fact => `<span class="dm-gate ${gateTone(fact.state)}">${esc(fact.name)} · ${esc(gateSummary(fact))}</span>`).join('')}</div>`;

  function orderedMrs(delivery) {
    const byId = new Map((delivery?.mrs || []).map(mr => [mr.id, mr]));
    const ordered = [], seen = new Set();
    for (const ids of delivery?.waves || []) {
      for (const id of ids) {
        const row = byId.get(id);
        if (row && !seen.has(id)) { ordered.push(row); seen.add(id); }
      }
    }
    for (const row of delivery?.mrs || []) {
      if (!seen.has(row.id)) ordered.push(row);
    }
    return ordered;
  }

  function sharedResources(data = S.data) {
    if (!data) return [];
    const rows = data.resources || [];
    const ids = new Set((data.kept_resource_ids || []).filter(id => {
      const row = rows.find(item => item.id === id);
      return row && ['ISSUE', 'DOC'].includes(row.type);
    }));
    for (const delivery of data.deliveries || []) {
      for (const attachment of delivery.attachments || []) {
        const row = (data.resources || []).find(item => item.id === attachment.resource_id);
        if (row && ['ISSUE', 'DOC'].includes(row.type)) ids.add(row.id);
      }
    }
    return [...ids].map(id => (data.resources || []).find(row => row.id === id)).filter(Boolean);
  }

  function useCount(resourceId, data = S.data) {
    return (data?.deliveries || []).reduce((total, delivery) => total
      + (delivery.mrs || []).filter(mr => (mr.resource_ids || []).includes(resourceId)).length, 0);
  }

  function deliveryStats(rows = placedMrs()) {
    const live = rows.filter(mr => !mr.merged);
    return {
      actionable: live.filter(mr => !(mr.waiting_for || []).length).length,
      waiting: live.filter(mr => (mr.waiting_for || []).length).length,
      total: rows.length,
    };
  }

  function ensureSelection() {
    if (!mrById(S.expandedMr)) S.expandedMr = '';
    if (mrById(S.selectedMr)) return;
    const ownerMatch = S.ownerId && allMrs().find(mr => (mr.owner_card_ids || []).includes(S.ownerId));
    S.selectedMr = (ownerMatch || allMrs().find(mr => !mr.merged) || allMrs()[0])?.id || '';
  }

  function relationText(mr) {
    if (!mr) return '';
    if (mr.merged) return '已合入，保留在原位置。';
    if ((mr.waiting_for || []).length) {
      const names = (mr.waiting_for || []).map(id => {
        const upstream = mrById(id);
        return upstream ? displayTitle(upstream) : '上游任务';
      });
      return `等待「${names.join('」「')}」合入`;
    }
    if ((mr.prerequisites || []).length) return '依赖任务已经完成';
    return '当前没有未完成的依赖';
  }

  function sharedBand() {
    const rows = sharedResources();
    if (!rows.length) return '';
    const visible = S.showAllShared ? rows : rows.slice(0, 6);
    return `<section class="dm-shared-section"><div class="dm-section-head"><b>共用资料</b><span>多项任务共用时只出现一次</span>${rows.length > 6 ? `<button data-dm-shared-all>${S.showAllShared ? '收起' : `展开全部 ${rows.length} 项`}</button>` : ''}</div><div class="dm-shared-list">${visible.map(row => `<article class="dm-shared-resource">${typeChip(row.type, true)}<button data-dm-open-resource="${esc(row.id)}"><b>${esc(row.title)}</b></button><small>${row.pinned ? '已保留' : `用于 ${useCount(row.id)} 项`}</small></article>`).join('')}</div></section>`;
  }

  function resourceButtons(mr) {
    const owned = (mr.resource_ids || []).map(resourceById).filter(Boolean);
    if (!owned.length) return '<span class="dm-status">暂无附件</span>';
    return owned.map(row => `<span class="dm-res-shell"><button class="dm-res-open" data-dm-open-resource="${esc(row.id)}" data-mr-context="${esc(mr.id)}">${typeChip(row.type, true)}<span>${esc(row.title)}</span></button><button class="dm-res-more" data-dm-resource-menu="${esc(row.id)}" data-mr-context="${esc(mr.id)}" aria-label="资源操作">•••</button></span>`).join('');
  }

  function mrDetails(mr) {
    if (S.expandedMr !== mr.id) return '';
    return `<div class="dm-mr-details"><div class="dm-detail-block"><label>当前门槛</label>${gateBadges(mr)}</div><div class="dm-detail-block"><label>直接附件 · ${(mr.resource_ids || []).length}</label><div class="dm-detail-resources">${resourceButtons(mr)}</div></div><button class="dm-open-mr" data-dm-open-mr="${esc(mr.id)}">打开评审</button></div>`;
  }

  function mrRow(mr) {
    const selected = S.expandedMr === mr.id;
    return `<article class="dm-order-mr${selected ? ' selected' : ''}" data-dm-order-mr="${esc(mr.id)}"><button class="dm-order-main" data-dm-select-mr="${esc(mr.id)}"><span class="dm-order-copy"><b class="dm-order-title">${esc(displayTitle(mr))}</b></span><span class="dm-status ${esc(mr.tone || '')}">${esc(statusText(mr))}</span><span class="dm-chevron">⌄</span><span class="dm-order-id">${typeChip('MR', true)}${esc(mr.repo || '代码变更')}</span><small class="dm-order-relation">${esc(relationText(mr))}</small></button>${mrDetails(mr)}</article>`;
  }

  function stepLabel(delivery, ids, index, currentIndex) {
    const mrs = ids.map(mrById).filter(Boolean);
    const live = mrs.filter(mr => !mr.merged);
    const allMerged = mrs.length && mrs.every(mr => mr.merged);
    if (allMerged || currentIndex < 0) return { title: '已完成', note: `${mrs.length} 项已经合入`, tone: '' };
    if (index === currentIndex) {
      const parallel = live.length > 1 && delivery.coverage === 'confirmed';
      return { title: parallel ? '现在可并行' : '现在推进', note: parallel ? `${live.length} 项互不等待` : '当前工作', tone: 'current' };
    }
    if (index < currentIndex) return { title: '已完成', note: `${mrs.length} 项已经合入`, tone: '' };
    return {
      title: index === currentIndex + 1 ? '完成当前任务后' : '继续完成依赖后',
      note: mrs.length > 1 ? `${mrs.length} 项互不等待` : '等待依赖合入',
      tone: '',
    };
  }

  function deliveryHtml(delivery, index) {
    const waves = delivery.waves || [];
    const currentIndex = waves.findIndex(ids => ids.some(id => !mrById(id)?.merged));
    const rows = orderedMrs(delivery), stats = deliveryStats(rows);
    const showHead = deliveries().length > 1 || rows.length > 2;
    return `<section class="dm-delivery" data-delivery="${esc(delivery.id)}">${showHead ? `<header class="dm-delivery-head"><div><h2>${deliveries().length > 1 ? `${index + 1}. ` : ''}${esc(delivery.title)}</h2><p>${esc(delivery.summary)}</p></div><div class="dm-delivery-stat"><b>${stats.actionable} 可推进</b> · ${stats.waiting} 等待</div></header>` : ''}<div class="dm-order">${waves.map((ids, stepIndex) => {
      const label = stepLabel(delivery, ids, stepIndex, currentIndex);
      return `<section class="dm-order-step ${label.tone}"><header class="dm-step-label ${label.tone}"><b>${label.title}</b><small>${label.note}</small></header><div class="dm-step-list size-${Math.min(ids.length, 3)}">${ids.map(mrById).filter(Boolean).map(mrRow).join('')}</div></section>`;
    }).join('')}</div></section>`;
  }

  function unplacedHtml() {
    const rows = S.data?.unplaced_mrs || [];
    if (!rows.length) return '';
    return `<div class="dm-unplaced">${typeChip('MR', true)}<b>关系待整理 · ${rows.length}</b><br>${esc(rows.map(displayTitle).join('；'))}</div>`;
  }

  function choiceHtml() {
    if (!S.choice) return '';
    return `<div class="dm-choice-backdrop"><div class="dm-choice"><h3>选择要打开的文档版本</h3><p>这份文档同时存在多个评审版本，系统不会替你猜主版本。</p>${(S.choice.options || []).map((option, index) => `<button data-dm-choice="${index}">${esc(option.title || option.repo || `评审版本 ${index + 1}`)}</button>`).join('')}<button class="close" data-dm-choice-close>取消</button></div></div>`;
  }

  function paneHtml() {
    if (S.loading && !S.data) return '<div class="dm-shell"><div class="dm-topbar"><b>交付资源</b><span>正在读取当前卡片…</span></div><div class="dm-scroll"><div class="dm-empty">正在整理代码评审之间的关系与附件…</div></div></div>';
    if (S.error && !S.data) return `<div class="dm-shell"><div class="dm-topbar"><b>交付资源</b></div><div class="dm-scroll"><div class="dm-error">${esc(S.error)}</div><button data-dm-refresh>重试</button></div></div>`;
    if (!S.data) return '';
    const stats = deliveryStats();
    return `<div class="dm-shell"><div class="dm-topbar"><b>交付资源</b><span>任务关系与直接附件</span><button data-dm-refresh>重新整理</button></div><div class="dm-scroll">${S.error ? `<div class="dm-error">整理失败，继续展示上一份有效结果：${esc(S.error)}</div>` : ''}<header class="dm-head"><div><h1>交付顺序</h1><p>${esc(S.data.summary || '当前卡片的代码评审关系与共用资料。')}</p><span class="dm-state ${esc(S.data.map_state || '')}">${['building', 'updating'].includes(S.data.map_state) ? '更新中 · 当前位置保持不变' : S.data.map_state === 'deterministic' ? '尚未完成整理' : '已整理'}</span></div><div class="dm-head-meta"><b>${stats.actionable} 可推进 · ${stats.waiting} 等待</b><span>${stats.total} 项代码评审 · ${deliveries().length} 项交付</span></div></header>${sharedBand()}<div class="dm-deliveries">${deliveries().map(deliveryHtml).join('') || '<div class="dm-empty">AI 尚未从现有资源中形成交付关系。</div>'}</div>${unplacedHtml()}</div>${choiceHtml()}</div>`;
  }

  function railState(mr) {
    if (mr.merged) return { text: '已合入', tone: 'done' };
    const waiting = (mr.waiting_for || []).filter(id => !mrById(id)?.merged);
    if (waiting.length) {
      const upstream = mrById(waiting[0]);
      const name = upstream ? displayTitle(upstream) : '上游任务';
      return { text: waiting.length > 1 ? `等待「${name}」等 ${waiting.length} 项` : `等待「${name}」`, tone: 'warn' };
    }
    const facts = gateFacts(mr);
    const blocked = facts.find(fact => gateTone(fact.state) === 'bad');
    if (blocked) return { text: `${blocked.name} ${blocked.state === 'failed' ? '失败' : gateSummary(blocked)}`, tone: 'bad' };
    const pending = facts.find(fact => gateTone(fact.state) === 'warn');
    if (pending) return { text: `${pending.name} ${gateSummary(pending)}`, tone: 'warn' };
    return { text: statusText(mr), tone: mr.tone || 'ok' };
  }

  function conciseRailState(mr) {
    if (mr.merged) return { text: '已合并', tone: 'done' };
    const facts = gateFacts(mr);
    const blocked = facts.find(fact => gateTone(fact.state) === 'bad');
    if (blocked) return { text: blocked.key === 'ci' ? 'CI 失败' : '需修改', tone: 'bad' };
    const review = facts.find(fact => fact.key === 'review');
    if (review?.state === 'pending') return { text: '待评审', tone: 'warn' };
    if ((mr.waiting_for || []).some(id => !mrById(id)?.merged)) return { text: '等待', tone: 'warn' };
    if (review?.state === 'approved') return { text: '已批准', tone: 'ok' };
    return { text: statusText(mr), tone: mr.tone === 'bad' ? 'bad' : mr.tone === 'ok' ? 'ok' : 'warn' };
  }

  function remainingCount(fact) {
    if (!fact || ['approved', 'closed', 'passed', 'waived', 'unknown'].includes(fact.state)) return '';
    const summary = gateSummary(fact);
    const ratio = summary.match(/(\d+)\s*\/\s*(\d+)/);
    if (ratio && fact.key !== 'ci') return String(Math.max(0, Number(ratio[2]) - Number(ratio[1])) || '');
    const single = summary.match(/(\d+)\s*(?:位|条|项)/);
    return single ? single[1] : '';
  }

  const repoIcon = () => '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 2.5h8.5a1 1 0 0 1 1 1v9H4.7A1.7 1.7 0 0 1 3 10.8V2.5Z"/><path d="M5.3 2.5v10M4.7 10.1h7.8"/></svg>';
  const reviewIcon = () => '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 8s2.3-4 6.5-4 6.5 4 6.5 4-2.3 4-6.5 4S1.5 8 1.5 8Z"/><circle cx="8" cy="8" r="1.7"/></svg>';
  const commentIcon = () => '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 3.2h10v7H7l-3.5 2.5.8-2.5H3Z"/></svg>';

  function gateSignal(fact) {
    const count = remainingCount(fact);
    const icon = fact.key === 'ci' ? 'CI' : fact.key === 'review' ? reviewIcon() : commentIcon();
    const tone = gateTone(fact.state) || 'idle';
    return `<span class="dm-signal ${tone}" data-dm-tip-title="${esc(fact.name)}" data-dm-tip-detail="${esc(gateSummary(fact))}" onclick="event.stopPropagation();event.preventDefault()">${icon}${count ? `<b>${esc(count)}</b>` : ''}</span>`;
  }

  function confirmedEdges(delivery) {
    return (delivery?.edges || []).filter(edge => edge.state === 'confirmed');
  }

  function railOrderedMrs(delivery) {
    const byId = new Map((delivery?.mrs || []).map(mr => [mr.id, mr]));
    const rows = [], seen = new Set();
    for (const ids of (delivery?.waves || []).slice().reverse()) {
      ids.forEach(id => {
        const row = byId.get(id);
        if (row && !seen.has(id)) { rows.push(row); seen.add(id); }
      });
    }
    (delivery?.mrs || []).forEach(row => { if (!seen.has(row.id)) rows.push(row); });
    return rows;
  }

  function railGraph(delivery, rows) {
    const rowById = new Map(rows.map((row, index) => [row.id, { row, index }]));
    const lanes = new Map();
    for (const ids of delivery?.waves || []) {
      const visible = ids.filter(id => rowById.has(id));
      visible.forEach((id, index) => lanes.set(id, visible.length === 1 ? 13 : 5 + (16 * index / (visible.length - 1))));
    }
    rows.forEach(row => { if (!lanes.has(row.id)) lanes.set(row.id, 13); });
    const point = id => ({ x: lanes.get(id) || 13, y: (rowById.get(id)?.index || 0) * 79 + 27.5 });
    const edges = confirmedEdges(delivery).filter(edge => rowById.has(edge.dependent) && rowById.has(edge.prerequisite));
    const paths = edges.map(edge => {
      const from = point(edge.dependent), to = point(edge.prerequisite);
      const middle = from.y + Math.max(12, Math.min(28, (to.y - from.y) / 2));
      const d = from.x === to.x
        ? `M${from.x} ${from.y}V${to.y}`
        : `M${from.x} ${from.y}V${middle}H${to.x}V${to.y}`;
      return `<path class="edge" data-dependent="${esc(edge.dependent)}" data-prerequisite="${esc(edge.prerequisite)}" d="${d}"/>`;
    }).join('');
    const nodes = rows.map(row => {
      const state = conciseRailState(row), pointValue = point(row.id);
      return `<circle class="node ${row.merged ? 'done' : esc(state.tone)}" data-node="${esc(row.id)}" cx="${pointValue.x}" cy="${pointValue.y}" r="3"/>`;
    }).join('');
    const height = Math.max(1, rows.length * 79 - 1);
    return `<svg class="dm-dependency-graph" viewBox="0 0 26 ${height}" style="height:${height}px" preserveAspectRatio="none" aria-hidden="true">${paths}${nodes}</svg>`;
  }

  function relatedMrs(delivery, id) {
    const ids = new Set();
    confirmedEdges(delivery).forEach(edge => {
      if (edge.dependent === id) ids.add(edge.prerequisite);
      if (edge.prerequisite === id) ids.add(edge.dependent);
    });
    return [...ids];
  }

  function relatedNames(delivery, id, direction) {
    const ids = confirmedEdges(delivery).filter(edge => direction === 'depends'
      ? edge.dependent === id : edge.prerequisite === id).map(edge => direction === 'depends' ? edge.prerequisite : edge.dependent);
    return ids.map(mrById).filter(Boolean).map(displayTitle).join('、');
  }

  function attentionText(mr) {
    if (mr.merged) return '已合入目标分支';
    const facts = gateFacts(mr).filter(fact => ['bad', 'warn'].includes(gateTone(fact.state)));
    if (facts.length) return facts.slice(0, 2).map(fact => `${fact.name} · ${gateSummary(fact)}`).join('；');
    return railState(mr).text;
  }

  function railMr(delivery, mr, compact = false) {
    const root = currentRailCardId();
    const state = conciseRailState(mr), rowTone = mr.merged ? 'done' : state.tone;
    const repo = mr.repo || '代码仓库', repoFull = mr.repo_full || repo;
    const targetUrl = mr.open_target?.state === 'ready' ? mr.open_target.url || '' : '';
    const action = compact
      ? `data-dm-open-target="${esc(targetUrl)}" onclick="StrayDeliveryMap.openRailMr(event,'${esc(root)}','${esc(mr.id)}')"`
      : `data-dm-open-mr="${esc(mr.id)}"`;
    const depends = relatedNames(delivery, mr.id, 'depends');
    const impact = relatedNames(delivery, mr.id, 'impact');
    const selected = !compact && S.selectedMr === mr.id ? ' selected' : '';
    const ci = mr.gates?.ci || {}, comments = mr.gates?.comments || {};
    const ciText = {passed:'通过',failed:'失败',running:'运行中',unknown:'未知',waived:'无需检查'}[ci.state] || '未知';
    const watchText = mr.status_error ? '状态可能过期 · 查看' : `CI ${ciText} · ${comments.summary || '评论状态未知'}`;
    const watchAction = mr.inbox_tracking
      ? `StrayResourceInbox.open(event,{tab:'watches',url:${JSON.stringify(mr.url||targetUrl)}})`
      : `StrayResourceInbox.track(event,${JSON.stringify(root)},${JSON.stringify(mr.url||targetUrl)})`;
    const canTrack = /\/codereview\/\d+(?:[/?#]|$)/.test(mr.url || targetUrl);
    const watchControl = canTrack || mr.inbox_tracking
      ? `<button class="dm-watch-summary" onclick="${esc(watchAction)}" title="查看状态、跟踪变化与收件箱">${esc(watchText)}${mr.inbox_tracking?'':' · 跟踪'}</button>`
      : `<span class="dm-watch-summary">${esc(watchText)}</span>`;
    return `<article class="dm-rail-mr ${esc(rowTone)}${selected}" data-dm-rail-mr="${esc(mr.id)}" data-dm-related="${esc(relatedMrs(delivery, mr.id).join(' '))}" data-dm-preview-title="${esc(displayTitle(mr))}" data-dm-preview-repo="${esc(repo)}" data-dm-preview-state="${esc(state.text)}" data-dm-preview-tone="${esc(state.tone)}" data-dm-preview-purpose="${esc(mr.summary || '')}" data-dm-preview-depends="${esc(depends)}" data-dm-preview-impact="${esc(impact)}" data-dm-preview-attention="${esc(attentionText(mr))}"><button class="dm-rail-main" ${action}><b class="dm-rail-title">${esc(displayTitle(mr))}</b><span class="dm-mr-status ${esc(state.tone)}">${esc(state.text)}</span><span class="dm-rail-meta"><span class="dm-rail-repo" data-dm-tip-title="仓库" data-dm-tip-detail="${esc(repoFull)}">${repoIcon()}<span class="dm-repo-name">${esc(repo)}</span></span><span class="dm-signal-set">${gateFacts(mr).map(gateSignal).join('')}</span></span></button>${watchControl}</article>`;
  }

  function railDelivery(delivery, compact = false) {
    const rows = railOrderedMrs(delivery), showHeader = deliveries().length > 1;
    return `<section class="dm-rail-delivery">${showHeader ? `<header class="dm-rail-delivery-head"><b>${esc(delivery.title)}</b><span>${rows.length} 项</span></header>` : ''}<div class="dm-dependency-order">${railGraph(delivery, rows)}${rows.map(mr => railMr(delivery, mr, compact)).join('')}</div></section>`;
  }

  function resourceRows(type) {
    if (type === 'MR') return allMrs();
    if (type === 'DOC' || type === 'ISSUE') return resources().filter(row => row.type === type);
    return resources().filter(row => !['MR', 'DOC', 'ISSUE'].includes(row.type));
  }

  function resourceMeta(row) {
    const count = useCount(row.id);
    if (count) return `关联 ${count} 个 MR`;
    return row.locator || row.repo || typeLabel[row.type] || '资源';
  }

  function flatResourceRow(row, compact) {
    const root = currentRailCardId();
    const action = compact
      ? `onclick="StrayDeliveryMap.openRailResource(event,'${esc(root)}','${esc(row.id)}')"`
      : `data-dm-open-resource="${esc(row.id)}"`;
    const state = row.status || (row.pinned ? '已保留' : '');
    const tone = /fail|失败/i.test(state) ? 'bad' : /merged|closed|passed|已合|闭环|通过/i.test(state) ? 'ok' : state ? 'warn' : '';
    return `<button class="dm-flat-row" ${action}><b class="dm-flat-title">${esc(row.title || '未命名资源')}</b><small class="dm-flat-meta">${esc(resourceMeta(row))}</small>${state ? `<span class="dm-flat-state ${tone}">${esc(state)}</span>` : ''}</button>`;
  }

  const railTabSpecs = [
    { id: 'MR', label: 'MR' }, { id: 'DOC', label: '文档' },
    { id: 'ISSUE', label: 'Issue' }, { id: 'WORK', label: '工作项' },
  ];

  function railTabsHtml(compact = false) {
    const root = currentRailCardId();
    const active = railTabSpecs.some(tab => tab.id === S.railTabs[root]) ? S.railTabs[root] : 'MR';
    const tabs = railTabSpecs.map(tab => `<button class="dm-resource-tab${tab.id === active ? ' on' : ''}" data-dm-tab="${tab.id}" onclick="StrayDeliveryMap.switchRailTab(event,'${tab.id}')">${tab.label} <span class="count">${resourceRows(tab.id).length}</span></button>`).join('');
    const panels = railTabSpecs.map(tab => {
      let body;
      if (tab.id === 'MR') {
        body = `${deliveries().map(delivery => railDelivery(delivery, compact)).join('')}${(S.data?.unplaced_mrs || []).length ? `<div class="dm-panel-summary"><strong>关系待整理</strong><span>${S.data.unplaced_mrs.length} 项</span></div><div class="dm-dependency-order">${S.data.unplaced_mrs.map(mr => railMr({ edges: [] }, mr, compact)).join('')}</div>` : ''}`;
      } else {
        const rows = resourceRows(tab.id);
        body = rows.length ? `<div class="dm-flat-list">${rows.map(row => flatResourceRow(row, compact)).join('')}</div>` : '<div class="dm-panel-empty">当前没有这类资源</div>';
      }
      return `<section class="dm-resource-panel" data-dm-panel="${tab.id}"${tab.id === active ? '' : ' hidden'}>${body || '<div class="dm-panel-empty">当前没有代码评审</div>'}</section>`;
    }).join('');
    return `<nav class="dm-resource-tabs" aria-label="资源类型">${tabs}</nav><div class="dm-rail-scroll reader-rail-scroll">${panels}</div>`;
  }

  function railHtml() {
    if (!S.data) return '<div class="dm-rail-shell"><div class="dm-rail-head"><h2>外部资源</h2><p>正在读取资源…</p></div></div>';
    return `<div class="dm-rail-shell" data-dm-rail-root="${esc(currentRailCardId())}"><div class="dm-rail-head"><div class="dm-rail-kicker">当前卡片<span>${['building', 'updating'].includes(S.data.map_state) ? '更新中' : '已整理'}</span></div><h2>外部资源</h2><p>按资源类型查看 · 点击按默认方式打开</p></div>${railTabsHtml()}<div class="dm-rail-foot"><button data-dm-open-delivery>查看交付顺序</button><span>悬浮图标看状态</span></div></div>`;
  }

  function compactRailHtml(data, ownerId = '') {
    if (!data) return '';
    const previous = { data: S.data, rootId: S.rootId, ownerId: S.ownerId, selectedMr: S.selectedMr, expandedMr: S.expandedMr };
    const currentCardId = ownerId || data.requested_card_id || data.root_card_id || '';
    S.data = scopeDataForCard(data, currentCardId);
    S.rootId = data.root_card_id || S.rootId; S.ownerId = currentCardId;
    ensureSelection();
    const html = `<div class="dm-compact" data-dm-rail-root="${esc(currentCardId)}">${railTabsHtml(true)}<div class="dm-rail-foot"><button onclick="StrayDeliveryMap.open('${esc(data.root_card_id || S.rootId)}')">查看交付顺序</button><span>悬浮图标看状态</span></div></div>`;
    Object.assign(S, previous);
    return html;
  }

  function switchRailTab(event, tabId) {
    event?.stopPropagation?.();
    const shell = event?.currentTarget?.closest?.('[data-dm-rail-root]');
    if (!shell || !railTabSpecs.some(tab => tab.id === tabId)) return;
    const root = shell.dataset.dmRailRoot || '';
    S.railTabs[root] = tabId;
    qa(shell, '[data-dm-tab]').forEach(tab => tab.classList.toggle('on', tab.dataset.dmTab === tabId));
    qa(shell, '[data-dm-panel]').forEach(panel => { panel.hidden = panel.dataset.dmPanel !== tabId; });
    const scroll = q(shell, '.dm-rail-scroll');
    if (scroll) scroll.scrollTop = 0;
    clearRailRelations(); hideRailOverlays();
  }

  let railEventsInstalled = false;
  let previewTimer = 0;
  let previewTarget = null;

  function ensureRailOverlays() {
    let tip = q(document, '.dm-hover-tip');
    if (!tip) {
      tip = document.createElement('div'); tip.className = 'dm-hover-tip'; tip.setAttribute('role', 'tooltip');
      tip.innerHTML = '<strong></strong><p></p>'; document.body.appendChild(tip);
    }
    let preview = q(document, '.dm-mr-preview');
    if (!preview) {
      preview = document.createElement('aside'); preview.className = 'dm-mr-preview'; preview.setAttribute('role', 'tooltip'); preview.setAttribute('aria-hidden', 'true');
      preview.innerHTML = '<div class="dm-mr-preview-head"><span class="dm-mr-preview-repo"></span><span class="dm-mr-preview-state"></span></div><strong class="dm-mr-preview-title"></strong><p class="dm-mr-preview-purpose"></p><dl class="dm-mr-preview-facts"><div class="dm-mr-preview-fact" data-preview-field="depends"><dt>依赖</dt><dd></dd></div><div class="dm-mr-preview-fact" data-preview-field="impact"><dt>被依赖</dt><dd></dd></div><div class="dm-mr-preview-fact attention" data-preview-field="attention"><dt>当前</dt><dd></dd></div></dl>';
      document.body.appendChild(preview);
    }
    return { tip, preview };
  }

  function hideRailOverlays() {
    clearTimeout(previewTimer); previewTimer = 0; previewTarget = null;
    const { tip, preview } = ensureRailOverlays();
    tip.classList.remove('show'); preview.classList.remove('show'); preview.setAttribute('aria-hidden', 'true');
  }

  function hideMrPreviewOnly() {
    clearTimeout(previewTimer); previewTimer = 0; previewTarget = null;
    const preview = q(document, '.dm-mr-preview');
    preview?.classList.remove('show'); preview?.setAttribute('aria-hidden', 'true');
  }

  function showRailTip(target) {
    const { tip } = ensureRailOverlays();
    tip.querySelector('strong').textContent = target.dataset.dmTipTitle || '';
    tip.querySelector('p').textContent = target.dataset.dmTipDetail || '';
    const rect = target.getBoundingClientRect(), width = 228;
    let left = Math.min(innerWidth - width - 12, Math.max(12, rect.right - width));
    let top = rect.bottom + 7;
    tip.style.left = `${left}px`; tip.style.top = `${top}px`; tip.classList.add('show');
    if (top + tip.offsetHeight > innerHeight - 12) {
      top = rect.top - tip.offsetHeight - 7; tip.style.top = `${Math.max(12, top)}px`;
    }
  }

  function showMrPreview(row) {
    clearTimeout(previewTimer); previewTimer = 0; previewTarget = row;
    const { preview } = ensureRailOverlays(), state = q(preview, '.dm-mr-preview-state');
    q(preview, '.dm-mr-preview-repo').textContent = row.dataset.dmPreviewRepo || '代码仓库';
    q(preview, '.dm-mr-preview-title').textContent = row.dataset.dmPreviewTitle || '未命名变更';
    q(preview, '.dm-mr-preview-purpose').textContent = row.dataset.dmPreviewPurpose || '';
    state.className = `dm-mr-preview-state ${row.dataset.dmPreviewTone || ''}`;
    state.textContent = row.dataset.dmPreviewState || '';
    ['depends', 'impact', 'attention'].forEach(key => {
      const field = q(preview, `[data-preview-field="${key}"]`);
      const suffix = key[0].toUpperCase() + key.slice(1), value = row.dataset[`dmPreview${suffix}`] || '';
      field.hidden = !value; q(field, 'dd').textContent = value;
    });
    const rect = row.getBoundingClientRect();
    preview.style.left = `${Math.max(12, rect.left - 294)}px`;
    preview.style.top = `${Math.min(innerHeight - preview.offsetHeight - 12, Math.max(12, rect.top - 8))}px`;
    preview.classList.add('show'); preview.setAttribute('aria-hidden', 'false');
  }

  function scheduleMrPreview(row, delay = 240) {
    if (previewTarget === row && (previewTimer || q(document, '.dm-mr-preview.show'))) return;
    hideRailOverlays(); previewTarget = row;
    previewTimer = setTimeout(() => { if (document.contains(row)) showMrPreview(row); }, delay);
  }

  function clearRailRelations(order = null) {
    const orders = order ? [order] : qa(document, '.dm-dependency-order.tracing');
    orders.forEach(node => {
      node.classList.remove('tracing');
      qa(node, '.relation-source,.relation-linked,.active').forEach(item => item.classList.remove('relation-source', 'relation-linked', 'active'));
    });
  }

  function showRailRelations(row) {
    const order = row.closest('.dm-dependency-order'); if (!order) return;
    clearRailRelations(order); order.classList.add('tracing'); row.classList.add('relation-source');
    const source = row.dataset.dmRailMr, related = new Set((row.dataset.dmRelated || '').split(/\s+/).filter(Boolean));
    qa(order, '.dm-rail-mr').forEach(item => item.classList.toggle('relation-linked', related.has(item.dataset.dmRailMr)));
    qa(order, '.dm-dependency-graph .edge').forEach(edge => edge.classList.toggle('active', edge.dataset.dependent === source || edge.dataset.prerequisite === source));
    qa(order, '.dm-dependency-graph .node').forEach(node => node.classList.toggle('active', node.dataset.node === source || related.has(node.dataset.node)));
  }

  function installRailEvents() {
    if (railEventsInstalled) return; railEventsInstalled = true;
    document.addEventListener('mouseover', event => {
      const tipTarget = event.target.closest?.('[data-dm-tip-title]');
      if (tipTarget && !tipTarget.contains(event.relatedTarget)) { hideMrPreviewOnly(); showRailTip(tipTarget); return; }
      const row = event.target.closest?.('.dm-rail-mr[data-dm-rail-mr]');
      if (row && !row.contains(event.relatedTarget)) { showRailRelations(row); scheduleMrPreview(row); }
    });
    document.addEventListener('mouseout', event => {
      const tipTarget = event.target.closest?.('[data-dm-tip-title]');
      if (tipTarget && !tipTarget.contains(event.relatedTarget)) q(document, '.dm-hover-tip')?.classList.remove('show');
      const row = event.target.closest?.('.dm-rail-mr[data-dm-rail-mr]');
      if (row && !row.contains(event.relatedTarget)) { clearRailRelations(row.closest('.dm-dependency-order')); hideRailOverlays(); }
    });
    document.addEventListener('mousemove', event => {
      const row = event.target.closest?.('.dm-rail-mr[data-dm-rail-mr]');
      if (!row) return;
      if (event.target.closest?.('[data-dm-tip-title]')) hideMrPreviewOnly();
      else { if (!row.classList.contains('relation-source')) showRailRelations(row); scheduleMrPreview(row); }
    });
    document.addEventListener('focusin', event => {
      const row = event.target.closest?.('.dm-rail-mr[data-dm-rail-mr]');
      if (row) { showRailRelations(row); showMrPreview(row); }
    });
    document.addEventListener('focusout', event => {
      const row = event.target.closest?.('.dm-rail-mr[data-dm-rail-mr]');
      if (row && !row.contains(event.relatedTarget)) { clearRailRelations(row.closest('.dm-dependency-order')); hideRailOverlays(); }
    });
    document.addEventListener('scroll', hideRailOverlays, true);
    window.addEventListener('resize', hideRailOverlays);
  }

  function renderRail() {
    const rail = q(document, '#termModal .termres');
    if (!rail || !S.active) return;
    const previousScroll = q(rail, '.dm-rail-scroll')?.scrollTop || 0;
    const familyData = S.data;
    try {
      S.data = scopeDataForCard(familyData, currentRailCardId());
      hideRailOverlays(); rail.hidden = false; rail.innerHTML = railHtml();
    } finally {
      S.data = familyData;
    }
    const nextScroll = q(rail, '.dm-rail-scroll');
    if (nextScroll) nextScroll.scrollTop = previousScroll;
    bind(rail);
  }

  function render() {
    const pane = ensurePane();
    if (!pane || !S.active) return;
    ensureSelection();
    pane.innerHTML = paneHtml();
    renderRail();
    bind(pane);
    callbacks.onStateChange({ ...S });
  }

  function expandMr(id) {
    if (!mrById(id)) { S.selectedMr = id; S.expandedMr = id; return; }
    S.selectedMr = id;
    S.expandedMr = S.expandedMr === id ? '' : id;
    render();
  }

  async function openTarget(resourceId, mrContext = '', rootOverride = '', rowOverride = null) {
    const rootId = rootOverride || S.rootId;
    const row = rowOverride || resourceById(resourceId) || mrById(resourceId);
    if (!row || !rootId) return;
    try {
      let body = row.type === 'MR' && row.open_target?.state === 'ready' ? row.open_target : null;
      if (!body) {
        const url = `${callbacks.origin()}/api/delivery-map/open-target?card=${encodeURIComponent(rootId)}&resource=${encodeURIComponent(resourceId)}${mrContext ? `&mr=${encodeURIComponent(mrContext)}` : ''}`;
        const response = await fetch(url, { cache: 'no-store' });
        body = await response.json().catch(() => ({}));
        if (response.status === 409 && body.state === 'choose') {
          if (!S.active || S.rootId !== rootId) open(rootId);
          S.choice = { resourceId, row, options: body.options || [] }; render(); return;
        }
        if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      }
      if (body.precision === 'mr') callbacks.notify('已打开对应代码评审；当前代码平台没有提供文档文件锚点');
      const opened = callbacks.openResource({ ...row, url: body.url || row.url || '', target: body });
      if (!opened && body.url) window.open(body.url, '_blank', 'noopener');
    } catch (error) {
      callbacks.notify(`资源打开失败：${error?.message || error}`);
    }
  }

  function openMr(id) { return openTarget(id); }
  function openRailMr(event, rootId, id) {
    event?.stopPropagation?.(); hideRailOverlays();
    const url = event?.currentTarget?.dataset?.dmOpenTarget || '';
    return openTarget(id, '', rootId, {
      id, type: 'MR', url,
      open_target: url ? { state: 'ready', kind: 'remote', url } : null,
    });
  }
  function openRailResource(event, rootId, id) {
    event?.stopPropagation?.(); hideRailOverlays();
    return openTarget(id, '', rootId, { id });
  }
  async function resourceAction(action, resourceId) {
    try {
      const response = await fetch(`${callbacks.origin()}/api/delivery-map/resource`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          card: S.rootId, resource_id: resourceId, action,
          event_id: `delivery-resource::${Date.now()}::${Math.random().toString(16).slice(2)}`,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      callbacks.notify(action === 'remove' ? '已移出当前交付' : action === 'keep' ? '已保留在右翼' : '资源设置已更新');
      await load(false);
    } catch (error) {
      callbacks.notify(`资源设置失败：${error?.message || error}`);
    }
  }

  function showResourceMenu(button, resourceId, mrContext) {
    q(document, '.dm-resource-menu')?.remove();
    const menu = document.createElement('div'); menu.className = 'dm-resource-menu';
    const row = resourceById(resourceId);
    menu.innerHTML = `<button data-action="open">打开 / 预览</button><button data-action="${row?.pinned ? 'unkeep' : 'keep'}">${row?.pinned ? '取消保留' : '保留在右翼'}</button><button data-action="remove">移出当前交付</button>`;
    const rect = button.getBoundingClientRect();
    menu.style.left = `${Math.min(innerWidth - 160, rect.right - 150)}px`;
    menu.style.top = `${Math.min(innerHeight - 112, rect.bottom + 3)}px`;
    menu.onclick = event => {
      const action = event.target.closest('[data-action]')?.dataset.action;
      if (!action) return;
      if (action === 'open') openTarget(resourceId, mrContext);
      else resourceAction(action, resourceId);
      menu.remove();
    };
    document.body.appendChild(menu);
    setTimeout(() => document.addEventListener('click', event => {
      if (!event.target.closest('.dm-resource-menu,[data-dm-resource-menu]')) menu.remove();
    }, { once: true }), 0);
  }

  function bind(root) {
    if (!root) return;
    qa(root, '[data-dm-select-mr]').forEach(node => node.onclick = event => {
      event.stopPropagation(); expandMr(node.dataset.dmSelectMr);
    });
    qa(root, '[data-dm-open-mr]').forEach(node => node.onclick = event => {
      event.stopPropagation(); openMr(node.dataset.dmOpenMr);
    });
    qa(root, '[data-dm-open-resource]').forEach(node => node.onclick = event => {
      event.stopPropagation(); openTarget(node.dataset.dmOpenResource, node.dataset.mrContext || '');
    });
    qa(root, '[data-dm-resource-menu]').forEach(node => node.onclick = event => {
      event.stopPropagation(); showResourceMenu(node, node.dataset.dmResourceMenu, node.dataset.mrContext || '');
    });
    qa(root, '[data-dm-refresh]').forEach(node => node.onclick = () => load(true));
    qa(root, '[data-dm-open-delivery]').forEach(node => node.onclick = () => {
      if (!S.active) open(S.rootId);
      else q(ensurePane(), '.dm-scroll')?.scrollTo({ top: 0, behavior: 'smooth' });
    });
    qa(root, '[data-dm-shared-all]').forEach(node => node.onclick = () => { S.showAllShared = !S.showAllShared; render(); });
    qa(root, '[data-dm-choice]').forEach(node => node.onclick = () => {
      const option = S.choice?.options?.[Number(node.dataset.dmChoice)];
      if (!option?.review_url) return;
      const row = S.choice.row; S.choice = null; render();
      if (!callbacks.openResource({ ...row, url: option.review_url })) window.open(option.review_url, '_blank', 'noopener');
    });
    qa(root, '[data-dm-choice-close]').forEach(node => node.onclick = () => { S.choice = null; render(); });
  }

  async function load(force = false) {
    if (!S.rootId) return;
    const sequence = ++S.request; S.loading = true; S.error = '';
    render();
    try {
      const url = `${callbacks.origin()}/api/delivery-map?card=${encodeURIComponent(S.rootId)}${force ? '&refresh=1' : ''}`;
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 60000);
      let response;
      try { response = await fetch(url, { cache: 'no-store', signal: controller.signal }); }
      finally { clearTimeout(timeout); }
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      if (sequence !== S.request || !S.active) return;
      S.data = body; S.loading = false; S.error = body.map_error || '';
      ensureSelection(); render();
      clearTimeout(S.poll);
      S.poll = setTimeout(() => { if (S.active) load(false); }, ['building', 'updating'].includes(body.map_state) ? 3500 : 30000);
    } catch (error) {
      if (sequence !== S.request || !S.active) return;
      S.loading = false; S.error = `交付资源读取失败：${error?.message || error}`; render();
    }
  }

  function open(rootId, ownerId = '') {
    const pane = ensurePane(), modal = document.getElementById('termModal');
    if (!pane || !modal || !rootId) return;
    const changed = S.rootId !== rootId;
    S.active = true; S.rootId = rootId; S.ownerId = ownerId || '';
    if (changed) {
      S.data = null; S.selectedMr = ''; S.expandedMr = '';
      S.showAllShared = false; S.choice = null;
    }
    q(modal, '.termbody')?.classList.add('delivery-map-open');
    modal.classList.add('delivery-map-surface'); q(modal, '.termbox')?.classList.add('delivery-map-active');
    pane.hidden = false; const reader = q(modal, '.readerpane'); if (reader) reader.hidden = true;
    q(modal, '.termtl')?.setAttribute('hidden', '');
    render(); load(false); callbacks.onStateChange({ ...S });
  }

  function deactivate() {
    if (!S.active) return;
    S.active = false; S.ownerId = ''; clearTimeout(S.poll);
    const modal = document.getElementById('termModal'), pane = modal && q(modal, '.delivery-map-pane');
    if (pane) pane.hidden = true; q(modal, '.termbody')?.classList.remove('delivery-map-open');
    modal?.classList.remove('delivery-map-surface'); q(modal, '.termbox')?.classList.remove('delivery-map-active');
    callbacks.onStateChange({ ...S });
  }

  function selectOwner(event, ownerId) {
    event?.stopPropagation?.(); S.ownerId = ownerId || '';
    const match = S.ownerId && allMrs().find(mr => (mr.owner_card_ids || []).includes(S.ownerId));
    if (match) { S.selectedMr = match.id; S.expandedMr = match.id; render(); } else render();
  }

  function renderInspector() { if (!S.active) return false; renderRail(); return true; }
  function navHtml(rootId) {
    const active = S.active && S.rootId === rootId;
    const count = active ? allMrs().length : 0;
    return `<button class="delivery-nav${active ? ' on' : ''}" onclick="StrayDeliveryMap.open('${esc(rootId)}')" title="查看交付顺序与直接附件"><span class="delivery-nav-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 6h5M5 12h10M5 18h14"/><circle cx="3" cy="6" r="1"/><circle cx="3" cy="12" r="1"/><circle cx="3" cy="18" r="1"/></svg></span><span class="delivery-nav-copy"><b>交付资源</b><small>代码评审关系与直接附件</small></span><span class="delivery-nav-count">${count ? `${count} 项` : '↗'}</span></button>`;
  }
  function sideFootHtml() { return '<div class="delivery-side-foot">这里只回答合并顺序；附件按需展开。</div>'; }
  function configure(next) { callbacks = { ...callbacks, ...(next || {}) }; injectStyle(); installRailEvents(); }

  window.StrayDeliveryMap = {
    configure, open, deactivate,
    isActive: rootId => S.active && (!rootId || S.rootId === rootId),
    selectOwner, expandMr, openMr, openRailMr, openRailResource, switchRailTab,
    renderInspector, navHtml, sideFootHtml, compactRailHtml,
    state: () => ({ ...S }), load,
  };
})();
