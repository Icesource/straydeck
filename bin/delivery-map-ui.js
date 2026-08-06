/* DD-057 Delivery Map projection.
 *
 * The data model remains a delivery graph, but the product deliberately does
 * not draw one.  The center renders merge order as quiet batches; the right
 * rail compresses those batches into completed/current/waiting navigation and
 * reveals gates/attachments one item at a time.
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
      .dm-mr-details{display:grid;grid-template-columns:minmax(180px,.9fr) minmax(240px,1.2fr) auto;gap:18px;padding:13px 12px 14px;border-top:1px solid var(--hair-soft);background:var(--proj-open)}.dm-detail-block{min-width:0}.dm-detail-block>label{display:block;margin-bottom:7px;color:var(--ink-faint);font:9px var(--mono);letter-spacing:.06em}.dm-gates{display:flex;flex-wrap:wrap;gap:7px 11px}.dm-gate{display:inline-flex;align-items:center;gap:5px;color:var(--ink-dim);font-size:10.5px}.dm-gate::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--idle)}.dm-gate.bad{color:var(--dm-bad)}.dm-gate.bad::before{background:var(--dm-bad)}.dm-gate.warn{color:var(--needs)}.dm-gate.warn::before{background:var(--needs)}.dm-gate.ok{color:var(--done)}.dm-gate.ok::before{background:var(--done)}.dm-detail-resources{display:flex;flex-wrap:wrap;gap:6px}.dm-res-shell{display:flex;min-width:0}.dm-res-open{height:29px;max-width:210px;display:flex;align-items:center;gap:6px;border:1px solid var(--hair);border-radius:5px 0 0 5px;background:var(--bg-row);padding:0 7px;color:var(--ink-dim);cursor:pointer}.dm-res-open:hover{border-color:var(--ink-faint);color:var(--ink)}.dm-res-open span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px}.dm-res-more{width:27px;border:1px solid var(--hair);border-left:0;border-radius:0 5px 5px 0;background:var(--bg-row);color:var(--ink-faint);cursor:pointer}.dm-open-mr{align-self:end;height:29px;border:1px solid color-mix(in srgb,var(--mr) 45%,transparent);border-radius:5px;background:transparent;color:var(--mr);padding:0 10px;cursor:pointer;font-size:10px}.dm-proposals{grid-column:1/-1;margin-top:-3px;border-top:1px solid color-mix(in srgb,var(--needs) 25%,transparent)}.dm-proposal{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:8px;align-items:center;padding:8px 0;font-size:10.5px}.dm-proposal span{color:var(--needs);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dm-proposal button{height:25px;border:1px solid color-mix(in srgb,var(--needs) 35%,transparent);background:transparent;color:var(--needs);cursor:pointer;font-size:9.5px}.dm-proposal button.quiet{border-color:var(--hair);color:var(--ink-faint)}
      .dm-unplaced{margin-top:18px;padding:10px 11px;border:1px dashed color-mix(in srgb,var(--needs) 35%,var(--hair));border-radius:6px;background:var(--needs-bg);color:var(--ink-dim);font-size:11px;line-height:1.5}.dm-unplaced b{margin-left:8px;color:var(--needs)}
      .termres .dm-rail-shell,.dm-compact{--dm-panel:var(--bg-elev);--dm-ink:var(--ink);--dm-dim:var(--ink-dim);--dm-faint:var(--ink-faint);--dm-hair:var(--hair);--dm-hair2:var(--hair-soft);--dm-run:var(--run);--dm-warn:var(--needs);--dm-bad:#ff7a7a;--dm-ok:var(--done);--dm-mr:var(--mr);--dm-issue:#d7a55f;--dm-doc:var(--cr);--dm-diff:#c98aa9;--dm-ci:#7ca6d8;--dm-report:#72b6a5;--dm-deploy:var(--cd);--dm-link:var(--ink-dim)}
      .termres .dm-rail-shell{height:100%;min-height:0;display:flex;flex-direction:column;background:transparent;color:var(--ink);font-family:var(--sans)}
      .dm-rail-head{padding:15px 14px 12px;border-bottom:1px solid rgba(255,255,255,.06);background:rgba(20,20,25,.30)}.dm-rail-kicker{display:flex;align-items:center;color:var(--ink-faint);font:9px var(--mono);letter-spacing:.12em;text-transform:uppercase}.dm-rail-kicker span{margin-left:auto;color:var(--done)}.dm-rail-head h2{margin:6px 0 3px;font-size:14px;font-weight:650}.dm-rail-head p{margin:0;color:rgba(224,225,232,.58);font-size:11.5px;line-height:1.45}
      .dm-rail-scroll{flex:1;min-height:0;overflow:auto;padding:10px 9px 16px;scrollbar-width:thin;scrollbar-color:transparent transparent}.dm-rail-scroll:hover{scrollbar-color:rgba(190,190,200,.20) transparent}
      .dm-rail-group{margin-bottom:16px}.dm-rail-group-head{display:flex;align-items:center;gap:8px;padding:2px 6px 9px;color:var(--ink-faint);font-size:10px}.dm-rail-group-head::after{content:"";height:1px;flex:1;background:rgba(255,255,255,.055)}.dm-rail-group-head b{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-dim);font-size:10.5px;font-weight:500}.dm-rail-group-head span{order:3;white-space:nowrap}
      .dm-rail-wave{margin:0 0 13px}.dm-rail-wave-head{height:23px;display:flex;align-items:center;gap:7px;padding:0 7px;color:var(--ink-faint);font-size:9.5px}.dm-rail-wave-head::after{content:"";height:1px;flex:1;background:rgba(255,255,255,.05)}.dm-rail-wave-head b{font-weight:550;color:var(--ink-dim)}.dm-rail-wave-head span{order:3;white-space:nowrap}.dm-rail-wave-head.current b{color:var(--run)}.dm-rail-wave-head.current::before{content:"";width:5px;height:5px;border-radius:50%;background:var(--run);box-shadow:0 0 7px color-mix(in srgb,var(--run) 48%,transparent)}
      .dm-rail-list{display:flex;flex-direction:column}.dm-rail-mr{overflow:hidden;border-radius:6px;transition:background .12s}.dm-rail-mr:hover{background:var(--bg-row-hover)}.dm-rail-mr.selected{background:var(--run-bg)}.dm-rail-mr.done{opacity:.62}.dm-rail-row{min-height:48px;display:grid;grid-template-columns:minmax(0,1fr) 27px;align-items:center}.dm-rail-main{min-width:0;display:grid;grid-template-columns:6px minmax(0,1fr);gap:9px;align-items:center;border:0;background:transparent;padding:7px 3px 7px 8px;color:var(--ink);text-align:left;cursor:pointer}.dm-rail-marker{box-sizing:border-box;width:6px;height:6px;border:1px solid var(--ink-faint);border-radius:50%;background:transparent}.dm-rail-mr.bad .dm-rail-marker{border-color:var(--dm-bad);background:var(--dm-bad)}.dm-rail-mr.warn .dm-rail-marker{border-color:var(--needs);background:var(--needs)}.dm-rail-mr.ok:not(.done) .dm-rail-marker{border-color:var(--done);background:var(--done)}.dm-rail-main>span{min-width:0}.dm-rail-main b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;font-weight:600}.dm-rail-meta{min-width:0;display:flex!important;gap:5px;align-items:center;margin-top:3px;overflow:hidden;white-space:nowrap;font:9.5px var(--sans)!important;color:var(--ink-faint)}.dm-rail-repo{flex:none;font-family:var(--mono);color:var(--ink-faint)}.dm-rail-repo::after{content:"·";margin-left:5px;color:rgba(224,225,232,.22)}.dm-rail-state{min-width:0;overflow:hidden;text-overflow:ellipsis;color:var(--ink-dim)}.dm-rail-state.bad{color:var(--dm-bad)}.dm-rail-state.warn{color:var(--needs)}.dm-rail-state.ok{color:var(--done)}.dm-rail-toggle{width:27px;height:40px;display:grid;place-items:center;border:0;background:transparent;padding:0;color:var(--ink-faint);cursor:pointer}.dm-rail-toggle:hover{color:var(--ink)}.dm-rail-toggle .dm-chevron{font-size:13px}
      .dm-rail-details{margin:0 7px 8px 13px;padding:2px 7px 8px 14px;border-left:1px solid var(--hair);background:transparent}.dm-rail-gates{display:flex;flex-direction:column;gap:5px;margin-bottom:8px}.dm-rail-gates span{min-width:0;display:grid;grid-template-columns:42px minmax(0,1fr);gap:6px;align-items:baseline}.dm-rail-gates small{color:var(--ink-faint);font-size:9px}.dm-rail-gates b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink-dim);font-size:10px;font-weight:500}.dm-rail-relation{margin:0 0 8px;padding-top:7px;border-top:1px solid var(--hair-soft);color:var(--ink-dim);font-size:10px;line-height:1.5}.dm-rail-attachments{display:flex;flex-direction:column;gap:2px}.dm-rail-attachment{width:100%;height:30px;display:grid;grid-template-columns:30px minmax(0,1fr) auto;gap:6px;align-items:center;border:0;border-radius:5px;background:transparent;padding:0 5px;color:var(--ink-dim);text-align:left;cursor:pointer}.dm-rail-attachment:hover{background:var(--bg-row-hover);color:var(--ink)}.dm-rail-attachment b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10px;font-weight:500}.dm-rail-attachment small{color:var(--ink-faint);font-size:8.5px}
      .dm-rail-key{margin-top:4px;padding-top:7px;border-top:1px solid var(--hair-soft)}.dm-rail-key h3{display:flex;align-items:center;gap:8px;margin:0;padding:5px 7px 7px;color:var(--ink-faint);font-size:9.5px;font-weight:500}.dm-rail-key h3::after{content:"";height:1px;flex:1;background:rgba(255,255,255,.05)}.dm-key-list{display:flex;flex-direction:column;gap:1px}.dm-key{width:100%;min-height:38px;display:grid;grid-template-columns:31px minmax(0,1fr) auto;gap:7px;align-items:center;border:0;border-radius:6px;background:transparent;padding:0 7px;color:var(--ink-dim);text-align:left;cursor:pointer}.dm-key:hover{background:var(--bg-row-hover)}.dm-key:hover b{color:var(--ink)}.dm-key b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;font-weight:500}.dm-key small{color:var(--ink-faint);font-size:9px;white-space:nowrap}.dm-rail-more{width:100%;height:32px;border:0;border-radius:6px;background:transparent;color:var(--run);cursor:pointer;text-align:left;padding:0 7px;font-size:10px}.dm-rail-unplaced{margin-top:9px;padding:8px;border:1px dashed color-mix(in srgb,var(--needs) 35%,var(--hair));border-radius:6px;background:var(--needs-bg);color:var(--ink-dim);font-size:10px;line-height:1.45}.dm-rail-unplaced b{color:var(--needs)}
      .dm-rail-foot{height:42px;display:flex;align-items:center;padding:0 12px;border-top:1px solid rgba(255,255,255,.06);background:rgba(20,20,25,.30)}.dm-rail-foot button{height:28px;border:0;background:transparent;color:var(--run);padding:0;cursor:pointer;font-size:10.5px;text-align:left}.dm-rail-foot button:hover{color:var(--ink)}
      .dm-compact{display:flex;flex-direction:column}.dm-compact-head{height:35px;display:flex;align-items:center;margin:0 6px 9px;border-bottom:1px solid var(--hair-soft);color:var(--dm-faint);font-size:10px}.dm-compact-head b{color:var(--dm-dim);font-weight:550}.dm-compact-head span{margin-left:5px}.dm-compact-head button{margin-left:auto;border:0;background:transparent;color:var(--dm-run);cursor:pointer;font-size:10px}.dm-compact .dm-rail-group{margin-bottom:8px}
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
  const deliveryForMr = id => deliveries().find(row => (row.mrs || []).some(mr => mr.id === id));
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

  function proposalHtml(delivery, mr) {
    const rows = (delivery.edges || []).filter(edge => edge.state === 'proposed'
      && (edge.dependent === mr.id || edge.prerequisite === mr.id));
    if (!rows.length) return '';
    return `<div class="dm-proposals">${rows.map(edge => {
      const dependent = mrById(edge.dependent), prerequisite = mrById(edge.prerequisite);
      const label = `「${dependent ? displayTitle(dependent) : '当前任务'}」等待「${prerequisite ? displayTitle(prerequisite) : '上游任务'}」`;
      return `<div class="dm-proposal"><span title="${esc(edge.reason || '')}">待确认 · ${esc(label)}</span><button data-dm-dependency="confirmed" data-dependent="${esc(edge.dependent)}" data-prerequisite="${esc(edge.prerequisite)}">确认</button><button class="quiet" data-dm-dependency="rejected" data-dependent="${esc(edge.dependent)}" data-prerequisite="${esc(edge.prerequisite)}">忽略</button></div>`;
    }).join('')}</div>`;
  }

  function resourceButtons(mr, rail = false, compact = false) {
    const owned = (mr.resource_ids || []).map(resourceById).filter(Boolean);
    if (!owned.length) return rail ? '' : '<span class="dm-status">暂无附件</span>';
    if (rail) {
      const visible = owned.slice(0, 4);
      return `<div class="dm-rail-attachments">${visible.map(row => {
        const action = compact
          ? `onclick="openDeliveryMapRailResource(event,'${esc(S.data?.root_card_id || '')}','','${esc(row.id)}')"`
          : `data-dm-open-resource="${esc(row.id)}" data-mr-context="${esc(mr.id)}"`;
        return `<button class="dm-rail-attachment" ${action}>${typeChip(row.type, true)}<b>${esc(row.title)}</b><small>打开</small></button>`;
      }).join('')}${owned.length > 4 ? `<small>其余 ${owned.length - 4} 项在中央展开</small>` : ''}</div>`;
    }
    return owned.map(row => `<span class="dm-res-shell"><button class="dm-res-open" data-dm-open-resource="${esc(row.id)}" data-mr-context="${esc(mr.id)}">${typeChip(row.type, true)}<span>${esc(row.title)}</span></button><button class="dm-res-more" data-dm-resource-menu="${esc(row.id)}" data-mr-context="${esc(mr.id)}" aria-label="资源操作">•••</button></span>`).join('');
  }

  function mrDetails(delivery, mr) {
    if (S.expandedMr !== mr.id) return '';
    return `<div class="dm-mr-details"><div class="dm-detail-block"><label>当前门槛</label>${gateBadges(mr)}</div><div class="dm-detail-block"><label>直接附件 · ${(mr.resource_ids || []).length}</label><div class="dm-detail-resources">${resourceButtons(mr)}</div></div><button class="dm-open-mr" data-dm-open-mr="${esc(mr.id)}">打开评审</button>${proposalHtml(delivery, mr)}</div>`;
  }

  function mrRow(delivery, mr) {
    const selected = S.expandedMr === mr.id;
    return `<article class="dm-order-mr${selected ? ' selected' : ''}" data-dm-order-mr="${esc(mr.id)}"><button class="dm-order-main" data-dm-select-mr="${esc(mr.id)}"><span class="dm-order-copy"><b class="dm-order-title">${esc(displayTitle(mr))}</b></span><span class="dm-status ${esc(mr.tone || '')}">${esc(statusText(mr))}</span><span class="dm-chevron">⌄</span><span class="dm-order-id">${typeChip('MR', true)}${esc(mr.repo || '代码变更')}</span><small class="dm-order-relation">${esc(relationText(mr))}</small></button>${mrDetails(delivery, mr)}</article>`;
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
      return `<section class="dm-order-step ${label.tone}"><header class="dm-step-label ${label.tone}"><b>${label.title}</b><small>${label.note}</small></header><div class="dm-step-list size-${Math.min(ids.length, 3)}">${ids.map(mrById).filter(Boolean).map(mr => mrRow(delivery, mr)).join('')}</div></section>`;
    }).join('')}</div></section>`;
  }

  function unplacedHtml() {
    const rows = S.data?.unplaced_mrs || [];
    if (!rows.length) return '';
    return `<div class="dm-unplaced">${typeChip('MR', true)}<b>待确认顺序 · ${rows.length}</b><br>${esc(rows.map(displayTitle).join('；'))}</div>`;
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
    return `<div class="dm-shell"><div class="dm-topbar"><b>交付资源</b><span>任务关系与直接附件</span><button data-dm-refresh>重新整理</button></div><div class="dm-scroll">${S.error ? `<div class="dm-error">整理失败，继续展示上一份有效结果：${esc(S.error)}</div>` : ''}<header class="dm-head"><div><h1>交付顺序</h1><p>${esc(S.data.summary || '当前卡片的代码评审关系与共用资料。')}</p><span class="dm-state ${esc(S.data.map_state || '')}">${['building', 'updating'].includes(S.data.map_state) ? '更新中 · 当前位置保持不变' : S.data.map_state === 'deterministic' ? '顺序尚未确认' : '已整理'}</span></div><div class="dm-head-meta"><b>${stats.actionable} 可推进 · ${stats.waiting} 等待</b><span>${stats.total} 项代码评审 · ${deliveries().length} 项交付</span></div></header>${sharedBand()}<div class="dm-deliveries">${deliveries().map(deliveryHtml).join('') || '<div class="dm-empty">已发现资源，但尚未形成可靠的交付关系。</div>'}</div>${unplacedHtml()}</div>${choiceHtml()}</div>`;
  }

  function railMr(mr, compact = false) {
    const expanded = S.expandedMr === mr.id;
    const root = S.rootId || S.data?.root_card_id || '';
    const openAction = compact ? `onclick="StrayDeliveryMap.openMr('${esc(mr.id)}')"` : `data-dm-open-mr="${esc(mr.id)}"`;
    const expandAction = compact
      ? `onclick="event.stopPropagation();StrayDeliveryMap.openAtMr('${esc(root)}','${esc(mr.id)}')"`
      : `data-dm-toggle-mr="${esc(mr.id)}"`;
    const state = railState(mr);
    const rowTone = mr.merged ? 'done' : state.tone;
    const gateTip = gateFacts(mr).map(fact => `${fact.name} ${gateSummary(fact)}`).join('；');
    return `<article class="dm-rail-mr ${esc(rowTone)}${expanded ? ' expanded selected' : ''}" data-dm-rail-mr="${esc(mr.id)}"><div class="dm-rail-row"><button class="dm-rail-main" ${openAction}><i class="dm-rail-marker" aria-hidden="true"></i><span><b>${esc(displayTitle(mr))}</b><small class="dm-rail-meta"><span class="dm-rail-repo">${esc(mr.repo || '代码变更')}</span><span class="dm-rail-state ${esc(state.tone)}">${esc(state.text)}</span></small></span></button><button class="dm-rail-toggle" ${expandAction} aria-expanded="${expanded}" title="${esc(gateTip)}"><span class="dm-chevron">⌄</span></button></div>${expanded ? `<div class="dm-rail-details"><div class="dm-rail-gates">${gateFacts(mr).map(fact => `<span><small>${esc(fact.name)}</small><b>${esc(gateSummary(fact))}</b></span>`).join('')}</div><p class="dm-rail-relation">${esc(relationText(mr))}</p>${resourceButtons(mr, true, compact)}</div>` : ''}</article>`;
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

  function railWaves(delivery, compact = false) {
    const rows = delivery.mrs || [];
    const waves = (delivery.waves || []).length ? delivery.waves : [rows.map(mr => mr.id)];
    const currentIndex = waves.findIndex(ids => ids.some(id => !mrById(id)?.merged));
    const groups = currentIndex < 0
      ? [{ tone: 'done', title: '已完成', ids: waves.flat() }]
      : [
        { tone: 'done', title: '已完成', ids: waves.slice(0, currentIndex).flat() },
        { tone: 'current', title: waves[currentIndex].filter(id => !mrById(id)?.merged).length > 1 && delivery.coverage === 'confirmed' ? '现在可并行' : '现在推进', ids: waves[currentIndex] },
        { tone: 'waiting', title: '等待依赖', ids: waves.slice(currentIndex + 1).flat() },
      ];
    return groups.map(group => {
      const mrs = group.ids.map(mrById).filter(Boolean);
      if (!mrs.length) return '';
      return `<section class="dm-rail-wave ${group.tone}"><header class="dm-rail-wave-head ${group.tone}"><b>${group.title}</b><span>${mrs.length} 项</span></header><div class="dm-rail-list">${mrs.map(mr => railMr(mr, compact)).join('')}</div></section>`;
    }).join('');
  }

  function railDelivery(delivery, compact = false) {
    const rows = orderedMrs(delivery);
    const showHeader = deliveries().length > 1;
    return `<section class="dm-rail-group">${showHeader ? `<header class="dm-rail-group-head"><b>${esc(delivery.title)}</b><span>${rows.length} 项</span></header>` : ''}${railWaves(delivery, compact)}</section>`;
  }

  function keyResourcesHtml(compact = false) {
    const rows = sharedResources();
    if (!rows.length) return '';
    const visible = rows.slice(0, 4);
    const moreAction = compact
      ? `onclick="event.stopPropagation();StrayDeliveryMap.open('${esc(S.data?.root_card_id || '')}');StrayDeliveryMap.showShared()"`
      : 'data-dm-show-shared';
    return `<section class="dm-rail-key"><h3>共用资料</h3><div class="dm-key-list">${visible.map(row => {
      const action = compact
        ? `onclick="openDeliveryMapRailResource(event,'${esc(S.data?.root_card_id || '')}','','${esc(row.id)}')"`
        : `data-dm-open-resource="${esc(row.id)}"`;
      return `<button class="dm-key" ${action}>${typeChip(row.type, true)}<b>${esc(row.title)}</b><small>${useCount(row.id)} 项</small></button>`;
    }).join('')}${rows.length > 4 ? `<button class="dm-rail-more" ${moreAction}>其余 ${rows.length - 4} 项在中央查看</button>` : ''}</div></section>`;
  }

  function railHtml() {
    if (!S.data) return '<div class="dm-rail-shell"><div class="dm-rail-head"><h2>交付资源</h2><p>正在读取资源…</p></div></div>';
    const stats = deliveryStats(), unplaced = S.data.unplaced_mrs || [];
    return `<div class="dm-rail-shell"><div class="dm-rail-head"><div class="dm-rail-kicker">当前卡片<span>${['building', 'updating'].includes(S.data.map_state) ? '更新中' : '已整理'}</span></div><h2>交付资源</h2><p>${stats.actionable} 个可推进 · ${stats.waiting} 个等待；展开一项查看详情。</p></div><div class="dm-rail-scroll">${deliveries().map(delivery => railDelivery(delivery)).join('')}${keyResourcesHtml()}${unplaced.length ? `<div class="dm-rail-unplaced"><b>待确认顺序 · ${unplaced.length}</b><br>${esc(unplaced.map(displayTitle).join('；'))}</div>` : ''}</div><div class="dm-rail-foot"><button data-dm-open-delivery>展开交付顺序</button></div></div>`;
  }

  function compactRailHtml(data, ownerId = '') {
    if (!data || !(data.deliveries || []).length) return '';
    const previous = { data: S.data, rootId: S.rootId, ownerId: S.ownerId, selectedMr: S.selectedMr, expandedMr: S.expandedMr };
    S.data = data; S.rootId = data.root_card_id || S.rootId; S.ownerId = ownerId || '';
    ensureSelection();
    const stats = deliveryStats();
    const html = `<div class="dm-compact"><div class="dm-compact-head"><b>交付脉络</b><span>${stats.actionable} 并行 · ${stats.waiting} 等待</span><button onclick="openDeliveryMap(event,'${esc(data.root_card_id || '')}')">全图 ↗</button></div>${(data.deliveries || []).map(delivery => railDelivery(delivery, true)).join('')}${keyResourcesHtml(true)}</div>`;
    Object.assign(S, previous);
    return html;
  }

  function renderRail() {
    const rail = q(document, '#termModal .termres');
    if (!rail || !S.active) return;
    rail.hidden = false; rail.innerHTML = railHtml(); bind(rail);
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

  function openAtMr(rootId, id) {
    open(rootId);
    S.selectedMr = id; S.expandedMr = id;
    render();
  }

  function showShared() {
    S.showAllShared = true;
    render();
    const pane = ensurePane(), scroll = q(pane, '.dm-scroll'), section = q(pane, '.dm-shared-section');
    if (scroll && section) scroll.scrollTo({ top: Math.max(0, section.offsetTop - 58), behavior: 'smooth' });
  }

  async function openTarget(resourceId, mrContext = '') {
    const row = resourceById(resourceId) || mrById(resourceId);
    if (!row || !S.rootId) return;
    try {
      const url = `${callbacks.origin()}/api/delivery-map/open-target?card=${encodeURIComponent(S.rootId)}&resource=${encodeURIComponent(resourceId)}${mrContext ? `&mr=${encodeURIComponent(mrContext)}` : ''}`;
      const response = await fetch(url, { cache: 'no-store' });
      const body = await response.json().catch(() => ({}));
      if (response.status === 409 && body.state === 'choose') {
        S.choice = { resourceId, row, options: body.options || [] }; render(); return;
      }
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      if (body.precision === 'mr') callbacks.notify('已打开对应代码评审；当前代码平台没有提供文档文件锚点');
      const opened = callbacks.openResource({ ...row, url: body.url || row.url || '', target: body });
      if (!opened && body.url) window.open(body.url, '_blank', 'noopener');
    } catch (error) {
      callbacks.notify(`资源打开失败：${error?.message || error}`);
    }
  }

  function openMr(id) { return openTarget(id); }
  function selectResource(id) {
    const mr = mrById(id);
    if (mr) return expandMr(mr.id);
    const delivery = deliveries().find(item => (item.mrs || []).some(row => (row.resource_ids || []).includes(id)));
    const owner = delivery && (delivery.mrs || []).find(row => (row.resource_ids || []).includes(id));
    if (owner) { S.selectedMr = owner.id; S.expandedMr = owner.id; }
    render(); openTarget(id, owner?.id || '');
  }

  async function dependencyAction(decision, dependent, prerequisite) {
    try {
      const response = await fetch(`${callbacks.origin()}/api/delivery-map/dependency`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          card: S.rootId, dependent, prerequisite, decision,
          event_id: `delivery-dependency::${Date.now()}::${Math.random().toString(16).slice(2)}`,
        }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(body.detail || body.error || `HTTP ${response.status}`);
      callbacks.notify(decision === 'confirmed' ? '依赖关系已确认' : '建议关系已忽略');
      await load(false);
    } catch (error) {
      callbacks.notify(`关系更新失败：${error?.message || error}`);
    }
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
    qa(root, '[data-dm-toggle-mr]').forEach(node => node.onclick = event => {
      event.stopPropagation(); expandMr(node.dataset.dmToggleMr);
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
    qa(root, '[data-dm-dependency]').forEach(node => node.onclick = () => dependencyAction(node.dataset.dmDependency, node.dataset.dependent, node.dataset.prerequisite));
    qa(root, '[data-dm-refresh]').forEach(node => node.onclick = () => load(true));
    qa(root, '[data-dm-open-delivery]').forEach(node => node.onclick = () => q(ensurePane(), '.dm-scroll')?.scrollTo({ top: 0, behavior: 'smooth' }));
    qa(root, '[data-dm-show-shared]').forEach(node => node.onclick = showShared);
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
  function configure(next) { callbacks = { ...callbacks, ...(next || {}) }; injectStyle(); }

  window.StrayDeliveryMap = {
    configure, open, openAtMr, showShared, deactivate,
    isActive: rootId => S.active && (!rootId || S.rootId === rootId),
    selectOwner, selectResource, expandMr, openMr,
    renderInspector, navHtml, sideFootHtml, compactRailHtml,
    state: () => ({ ...S }), load,
  };
})();
