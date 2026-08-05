/* DD-057 Delivery Map UI.
 *
 * The center and the right rail are two projections of one MR dependency
 * model.  Only confirmed MR dependencies affect waves; every other resource
 * stays an attachment with one stable identity.
 */
(() => {
  'use strict';

  const S = {
    active: false,
    rootId: '',
    ownerId: '',
    selectedMr: '',
    selectedResource: '',
    pinnedMr: '',
    railWave: {},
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
  const mark = ['①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧'];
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
      .delivery-map-pane{--dm-bg:#111116;--dm-panel:#15151a;--dm-raised:#1b1b21;--dm-row:#17171d;--dm-hover:#1d1e24;--dm-hair:#2a2a32;--dm-hair2:#232329;--dm-ink:#ebe9e3;--dm-dim:#9b9ba6;--dm-faint:#676873;--dm-run:#55d2b5;--dm-warn:#e5ab58;--dm-bad:#df7777;--dm-ok:#72b080;--dm-mr:#6fb4e8;--dm-issue:#d5a35e;--dm-doc:#b49bd6;--dm-diff:#c98aa9;--dm-ci:#7ca6d8;--dm-report:#72b6a5;--dm-deploy:#d98d68;--dm-link:#9ba3b2;display:flex;flex:1;min-width:0;min-height:0;overflow:hidden;background:var(--dm-bg);color:var(--dm-ink);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei",sans-serif}
      .delivery-map-pane[hidden]{display:none}.termbody.delivery-map-open .termstack,.termbody.delivery-map-open>.termshots{display:none!important}.termbody.delivery-map-open .termwork>.readerpane{display:none!important}.termbody.delivery-map-open .termwork{min-width:0}.termbox.delivery-map-active .termidentity{display:none}
      .delivery-nav{display:grid;grid-template-columns:28px minmax(0,1fr) auto;gap:9px;align-items:center;width:100%;box-sizing:border-box;margin:0 0 9px;padding:10px 8px;border:0;border-top:1px solid rgba(255,255,255,.08);border-bottom:1px solid rgba(255,255,255,.08);border-radius:0;background:transparent;color:var(--ink);text-align:left;cursor:pointer}.delivery-nav:hover,.delivery-nav.on{background:#171b20;box-shadow:inset 2px 0 #5d829d}.delivery-nav-icon{width:25px;height:25px;display:grid;place-items:center;border:1px solid rgba(120,175,210,.42);color:#78afd2}.delivery-nav-icon svg{width:14px;height:14px;fill:none;stroke:currentColor;stroke-width:1.7}.delivery-nav-copy{min-width:0}.delivery-nav-copy b{display:block;font-size:10.5px;font-weight:600}.delivery-nav-copy small{display:block;margin-top:3px;font-size:8.5px;color:var(--ink-faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.delivery-nav-count{font:8px var(--mono);color:var(--ink-faint)}.delivery-side-foot{margin-top:auto;padding:11px 13px;border-top:1px solid rgba(255,255,255,.07);color:var(--ink-faint);font-size:9px;line-height:1.55;background:rgba(20,20,25,.24)}.tside-item.delivery-owner-on{background:rgba(91,203,177,.08)!important;border-left-color:var(--run)!important}
      body.surface-mode .delivery-map-surface .termside .tside-context{padding:16px 14px 13px}body.surface-mode .delivery-map-surface .termside .ws-kicker{font-size:8.5px}body.surface-mode .delivery-map-surface .termside .tside-h-n{font-size:15px;line-height:1.35;font-weight:700}body.surface-mode .delivery-map-surface .termside .tside-h-sub{margin-top:4px;font:400 9.5px/1.55 var(--sans)}body.surface-mode .delivery-map-surface .termside .ws-side-status{margin-top:10px;font-size:9.5px}body.surface-mode .delivery-map-surface .termside .tside-children{display:flex;flex:1;flex-direction:column;padding:10px 8px 8px}body.surface-mode .delivery-map-surface .termside .tside-sub-h{margin:11px 7px 6px;font-size:8px;font-weight:400;letter-spacing:.08em}body.surface-mode .delivery-map-surface .termside .tside-item{min-height:0;padding:9px 8px;margin:1px 0;font-size:10.5px}
      .dm-shell{display:flex;flex:1;min-width:0;min-height:0;flex-direction:column}.dm-topbar{height:42px;display:flex;align-items:center;gap:9px;padding:0 14px;border-bottom:1px solid var(--dm-hair);background:#17171d;flex:none}.dm-topbar b{font-size:11px}.dm-topbar span{color:var(--dm-faint);font-size:9.5px}.dm-topbar button{margin-left:auto;height:27px;border:1px solid var(--dm-hair);border-radius:5px;background:transparent;color:var(--dm-dim);padding:0 9px;cursor:pointer;font-size:10px}.dm-topbar button:hover{border-color:#454650;color:var(--dm-ink)}
      .dm-scroll{flex:1;min-height:0;overflow:auto;padding:20px 22px 34px;scrollbar-width:thin;scrollbar-color:#3b3c45 transparent}.dm-empty{padding:28px;border:1px dashed var(--dm-hair);color:var(--dm-faint);text-align:center;font-size:11.5px}.dm-error{margin-bottom:12px;padding:9px 11px;border:1px solid rgba(223,119,119,.28);color:#df8c8c;font-size:10.5px}.dm-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:18px;align-items:end;padding-bottom:15px;border-bottom:1px solid var(--dm-hair)}.dm-head h1{margin:0;font-size:22px;letter-spacing:-.025em}.dm-head p{max-width:760px;margin:7px 0 0;color:var(--dm-dim);font-size:11px;line-height:1.6}.dm-head-meta{text-align:right}.dm-head-meta b{display:block;font:600 13px ui-monospace,"SF Mono",monospace}.dm-head-meta span{display:block;margin-top:5px;color:var(--dm-faint);font-size:9px}.dm-state{display:inline-flex;align-items:center;gap:6px;margin-top:8px;color:var(--dm-faint);font-size:9px}.dm-state::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--dm-ok)}.dm-state.updating::before,.dm-state.building::before{background:var(--dm-warn);animation:dm-pulse 1.5s infinite}@keyframes dm-pulse{50%{opacity:.35}}
      .dm-section-label{display:flex;align-items:center;gap:8px;margin:16px 0 8px;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace;letter-spacing:.07em}.dm-section-label::after{content:"";height:1px;flex:1;background:var(--dm-hair2)}.dm-section-label b{color:var(--dm-dim)}.dm-shared-list{display:flex;flex-wrap:wrap;gap:7px}.dm-shared{min-width:185px;max-width:310px;height:43px;display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:8px;border:1px solid var(--dm-hair2);background:var(--dm-panel);padding:0 9px}.dm-shared:hover{border-color:#41434c}.dm-shared button{min-width:0;border:0;background:transparent;padding:0;text-align:left;cursor:pointer}.dm-shared b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10.5px}.dm-shared small{color:var(--dm-faint);font-size:8.5px;white-space:nowrap}
      .dm-type{--type:var(--dm-link);display:inline-flex;align-items:center;justify-content:center;min-width:34px;height:19px;padding:0 5px;border:1px solid color-mix(in srgb,var(--type) 43%,transparent);background:color-mix(in srgb,var(--type) 8%,transparent);color:var(--type);font:700 8px ui-monospace,"SF Mono",monospace;letter-spacing:.025em}.dm-type.MR{--type:var(--dm-mr)}.dm-type.ISSUE{--type:var(--dm-issue)}.dm-type.DOC{--type:var(--dm-doc)}.dm-type.DIFF{--type:var(--dm-diff)}.dm-type.CI{--type:var(--dm-ci)}.dm-type.REPORT{--type:var(--dm-report)}.dm-type.DEPLOY{--type:var(--dm-deploy)}.dm-type.LINK{--type:var(--dm-link)}.dm-type.mini{min-width:29px;height:17px;font-size:7px;padding:0 3px}
      .dm-deliveries{display:flex;flex-direction:column;gap:24px;margin-top:19px}.dm-delivery{border-top:1px solid #393a43;padding-top:11px}.dm-delivery.simple{border-top:0;padding-top:0}.dm-delivery-head{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:16px;margin-bottom:10px}.dm-delivery-head h2{margin:0;font-size:14px}.dm-delivery-head p{margin:5px 0 0;color:var(--dm-dim);font-size:10px;line-height:1.5}.dm-delivery-stat{text-align:right}.dm-delivery-stat b{display:block;color:var(--dm-run);font:600 10px ui-monospace,"SF Mono",monospace}.dm-delivery-stat span{display:block;margin-top:4px;color:var(--dm-faint);font-size:9px}
      .dm-map-wrap{overflow-x:auto;overflow-y:hidden;border-top:1px solid var(--dm-hair2);border-bottom:1px solid var(--dm-hair2);background:#121217;scrollbar-width:thin}.dm-map{position:relative;min-width:calc(var(--waves) * 175px);padding:16px 10px 18px}.dm-connectors{position:absolute;inset:0;z-index:0;pointer-events:none;overflow:visible}.dm-connectors path{fill:none;stroke:#3c474e;stroke-width:1.2;vector-effect:non-scaling-stroke}.dm-waves{position:relative;z-index:1;display:grid;grid-template-columns:repeat(var(--waves),minmax(155px,1fr));gap:27px}.dm-wave{min-width:0;display:flex;flex-direction:column;gap:9px}.dm-wave-cap{height:20px;display:flex;align-items:center;gap:7px;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace}.dm-wave-cap b{color:var(--dm-dim)}.dm-wave-cap::after{content:"";height:1px;flex:1;background:#292a32}
      .dm-node{position:relative;min-width:0;height:48px;display:flex;align-items:center;gap:9px;border:1px solid #30313a;border-radius:8px;background:#17171c;padding:0 10px;color:var(--dm-ink);cursor:pointer;text-align:left}.dm-node:hover{border-color:#474954;background:#1a1b21}.dm-node.on{border-color:color-mix(in srgb,var(--dm-run) 58%,#30313a);box-shadow:inset 2px 0 var(--dm-run)}.dm-node.merged{opacity:.78}.dm-node-dot{width:9px;height:9px;flex:none;border:2px solid #747782;border-radius:50%}.dm-node-dot.bad{border-color:var(--dm-bad);background:rgba(223,119,119,.28)}.dm-node-dot.warn{border-color:var(--dm-warn);background:rgba(229,171,88,.22)}.dm-node-dot.ok{border-color:var(--dm-ok);background:rgba(114,176,128,.22)}.dm-node-copy{min-width:0;display:flex;align-items:baseline;gap:5px;overflow:hidden}.dm-node-copy b{flex:none;color:var(--dm-mr);font:700 10px ui-monospace,"SF Mono",monospace;text-transform:uppercase}.dm-node-copy span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}.dm-status{margin-left:auto;color:var(--dm-dim);font:9.5px ui-monospace,"SF Mono",monospace;white-space:nowrap}.dm-status.bad{color:var(--dm-bad)}.dm-status.warn{color:var(--dm-warn)}.dm-status.ok{color:var(--dm-ok)}
      .dm-inspector{display:grid;grid-template-columns:minmax(180px,1.35fr) minmax(165px,1fr) minmax(220px,1.4fr) auto;margin-top:10px;border-top:1px solid var(--dm-hair);border-bottom:1px solid var(--dm-hair);background:var(--dm-panel)}.dm-inspect-block{min-width:0;padding:12px 13px;border-right:1px solid var(--dm-hair2)}.dm-inspect-block label{display:block;margin-bottom:7px;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace;letter-spacing:.06em}.dm-inspect-block b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px}.dm-inspect-block p{margin:5px 0 0;color:var(--dm-dim);font-size:10px;line-height:1.5}.dm-gates{display:flex;flex-wrap:wrap;gap:7px}.dm-gate{display:inline-flex;align-items:center;gap:5px;color:var(--dm-dim);font:9.5px ui-monospace,"SF Mono",monospace}.dm-gate::before{content:"";width:6px;height:6px;border-radius:50%;background:#6d6f79}.dm-gate.bad{color:var(--dm-bad)}.dm-gate.bad::before{background:var(--dm-bad)}.dm-gate.warn{color:var(--dm-warn)}.dm-gate.warn::before{background:var(--dm-warn)}.dm-gate.ok{color:var(--dm-ok)}.dm-gate.ok::before{background:var(--dm-ok)}.dm-inspect-res{display:flex;flex-wrap:wrap;gap:6px}.dm-res-shell{display:flex;min-width:0}.dm-res-open{height:29px;max-width:180px;display:flex;align-items:center;gap:6px;border:1px solid var(--dm-hair2);background:#17171d;padding:0 8px;color:var(--dm-dim);cursor:pointer}.dm-res-open:hover{border-color:#42434d;color:var(--dm-ink)}.dm-res-open span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:9.5px}.dm-res-more{width:25px;border:1px solid var(--dm-hair2);border-left:0;background:#17171d;color:var(--dm-faint);cursor:pointer}.dm-inspect-actions{display:flex;align-items:center;padding:12px 10px}.dm-inspect-actions button{height:31px;border:1px solid rgba(111,180,232,.4);background:#19191f;color:var(--dm-mr);padding:0 10px;cursor:pointer;white-space:nowrap;font-size:10px}
      .dm-proposals{margin-top:8px;border:1px solid rgba(229,171,88,.25);background:#1a1713}.dm-proposal{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:7px;align-items:center;padding:8px 10px;border-bottom:1px solid rgba(229,171,88,.16);font-size:9.5px}.dm-proposal:last-child{border-bottom:0}.dm-proposal span{color:#d4b17b;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dm-proposal button{height:24px;border:1px solid #514632;background:transparent;color:#d8b47d;cursor:pointer;font-size:9px}.dm-proposal button.quiet{border-color:var(--dm-hair);color:var(--dm-faint)}
      .dm-unplaced{display:flex;align-items:center;gap:8px;margin-top:10px;padding:9px 10px;border:1px dashed #4a4339;background:#181612;color:var(--dm-dim);font-size:10px}.dm-unplaced b{font-size:10.5px}.dm-unplaced span:last-child{margin-left:auto;color:var(--dm-warn);font:9px ui-monospace,"SF Mono",monospace}
      .termres .dm-rail-shell,.dm-compact{--dm-panel:#15151a;--dm-ink:#ebe9e3;--dm-dim:#9b9ba6;--dm-faint:#676873;--dm-hair:#2a2a32;--dm-hair2:#232329;--dm-run:#55d2b5;--dm-warn:#e5ab58;--dm-bad:#df7777;--dm-ok:#72b080;--dm-mr:#6fb4e8;--dm-issue:#d5a35e;--dm-doc:#b49bd6;--dm-diff:#c98aa9;--dm-ci:#7ca6d8;--dm-report:#72b6a5;--dm-deploy:#d98d68;--dm-link:#9ba3b2}.termres .dm-rail-shell{height:100%;min-height:0;display:flex;flex-direction:column;background:var(--dm-panel);color:var(--dm-ink);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",sans-serif}.dm-rail-head{padding:15px 13px 13px;border-bottom:1px solid var(--dm-hair2);background:#17171d}.dm-rail-kicker{display:flex;align-items:center;color:var(--dm-faint);font:8.5px ui-monospace,"SF Mono",monospace;letter-spacing:.09em}.dm-rail-kicker span{margin-left:auto;color:var(--dm-ok)}.dm-rail-head h2{margin:8px 0 5px;font-size:17px}.dm-rail-head p{margin:0;color:var(--dm-dim);font-size:10.5px;line-height:1.5}.dm-rail-scroll{flex:1;min-height:0;overflow:auto;padding:8px 7px 13px;scrollbar-width:thin}.dm-rail-index{margin-bottom:11px;border:1px solid #34353e;border-radius:8px;background:#15151a;overflow:visible}.dm-rail-index-head{display:flex;align-items:baseline;gap:8px;padding:11px 10px 9px}.dm-rail-index-head b{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px}.dm-rail-index-head span{margin-left:auto;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace;white-space:nowrap}.dm-formula{display:flex;align-items:center;gap:4px;padding:0 8px 10px;overflow:hidden}.dm-wave-btn{position:relative;min-width:0;height:35px;display:flex;align-items:flex-start;gap:4px;border:1px solid #30313a;border-radius:5px;background:#18191e;padding:6px 5px 0;color:var(--dm-dim);cursor:pointer}.dm-wave-btn:hover{border-color:#484a55;color:var(--dm-ink)}.dm-wave-btn.on{border-color:color-mix(in srgb,var(--dm-run) 52%,#30313a);background:#1b2021;color:var(--dm-ink)}.dm-wave-btn>span:first-child{color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace}.dm-wave-btn b{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:9.5px;font-weight:550}.dm-arrow{color:#555863;font:9px ui-monospace,"SF Mono",monospace;flex:none}.dm-health{position:absolute;right:5px;bottom:4px;display:flex;gap:2px}.dm-health i{width:4px;height:4px;border-radius:50%;background:#656771}.dm-health i.bad{background:var(--dm-bad)}.dm-health i.warn{background:var(--dm-warn)}.dm-health i.ok{background:var(--dm-ok)}
      .dm-rail-focus{border-top:1px solid var(--dm-hair2);background:#17171d}.dm-rail-focus-head{height:33px;display:flex;align-items:center;padding:0 10px;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace}.dm-rail-focus-head b{color:var(--dm-dim)}.dm-rail-focus-head span{margin-left:auto}.dm-rail-mr{position:relative;border-top:1px solid var(--dm-hair2)}.dm-rail-mr:hover,.dm-rail-mr:focus-within{z-index:8}.dm-rail-row{min-height:44px;display:grid;grid-template-columns:32px minmax(0,1fr) 56px auto;gap:7px;align-items:center;padding:0 9px}.dm-rail-row.on{box-shadow:inset 2px 0 var(--dm-run);background:#1d1e24}.dm-rail-open{min-width:0;border:0;background:transparent;padding:0;text-align:left;cursor:pointer}.dm-rail-open b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px}.dm-signals{height:27px;display:flex;align-items:center;justify-content:center;gap:5px;border:1px solid transparent;border-radius:5px;background:transparent;cursor:pointer}.dm-signals:hover,.dm-signals[aria-expanded=true]{border-color:#3d3f49;background:#24252c}.dm-signal{width:10px;height:10px;border:1.5px solid #696b75;border-radius:50%}.dm-signal.bad{border-color:var(--dm-bad);background:rgba(223,119,119,.3)}.dm-signal.warn{border-color:var(--dm-warn);background:rgba(229,171,88,.26)}.dm-signal.ok{border-color:var(--dm-ok);background:rgba(114,176,128,.26)}.dm-peek{display:none;position:absolute;left:7px;right:7px;top:40px;z-index:12;padding:9px 10px;border:1px solid #41434d;border-radius:7px;background:#22232a;box-shadow:0 10px 26px rgba(0,0,0,.35)}.dm-rail-mr:hover .dm-peek,.dm-rail-mr:focus-within .dm-peek,.dm-rail-mr.pinned .dm-peek{display:block}.dm-rail-mr.pinned .dm-peek{position:static;margin:0 7px 7px}.dm-peek-gates{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}.dm-peek-gates small{display:block;color:var(--dm-faint);font-size:8px}.dm-peek-gates b{display:block;margin-top:3px;color:var(--dm-dim);font-size:9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.dm-peek p{margin:7px 0 0;color:var(--dm-dim);font-size:9px;line-height:1.45}.dm-rail-key{margin:12px 3px}.dm-rail-key h3{margin:0 0 7px;color:var(--dm-faint);font:9px ui-monospace,"SF Mono",monospace}.dm-key-list{display:flex;flex-wrap:wrap;gap:6px}.dm-key{max-width:100%;height:32px;display:flex;align-items:center;gap:6px;border:1px solid var(--dm-hair);border-radius:6px;background:#17171d;padding:0 7px;color:var(--dm-dim);cursor:pointer}.dm-key b{max-width:145px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:10.5px}.dm-rail-unplaced{margin:8px 3px;padding:8px;border:1px dashed #46413a;background:#181612;color:var(--dm-dim);font-size:9px;line-height:1.45}.dm-rail-unplaced b{color:var(--dm-warn)}.dm-rail-foot{height:43px;display:flex;align-items:center;padding:0 10px;border-top:1px solid var(--dm-hair2);background:#17171d}.dm-rail-foot button{height:27px;border:1px solid var(--dm-hair);background:transparent;color:var(--dm-dim);padding:0 8px;cursor:pointer;font-size:9.5px}.dm-rail-foot button:last-child{margin-left:auto}
      .dm-resource-menu{position:fixed;z-index:10020;min-width:130px;padding:4px;border:1px solid #41434d;border-radius:7px;background:#24252b;box-shadow:0 15px 34px rgba(0,0,0,.42)}.dm-resource-menu button{width:100%;height:30px;border:0;background:transparent;color:var(--dm-dim);text-align:left;padding:0 8px;cursor:pointer;font-size:10px}.dm-resource-menu button:hover{background:#30313a;color:var(--dm-ink)}.dm-choice-backdrop{position:absolute;inset:0;z-index:40;display:grid;place-items:center;background:rgba(8,8,11,.64)}.dm-choice{width:min(440px,calc(100% - 40px));border:1px solid #41434d;border-radius:10px;background:#202127;padding:16px;box-shadow:0 22px 60px rgba(0,0,0,.48)}.dm-choice h3{margin:0;font-size:15px}.dm-choice p{margin:6px 0 12px;color:var(--dm-dim);font-size:10.5px}.dm-choice button{width:100%;min-height:36px;margin-top:5px;border:1px solid var(--dm-hair);background:#18191e;color:var(--dm-dim);text-align:left;padding:7px 9px;cursor:pointer;font-size:10px}.dm-choice .close{text-align:center}
      .dm-compact{display:flex;flex-direction:column;gap:9px}.dm-compact .dm-rail-index{margin:0}.dm-compact-head{display:flex;align-items:center;color:var(--dm-faint);font-size:9px}.dm-compact-head button{margin-left:auto;border:0;background:transparent;color:var(--dm-run);cursor:pointer;font-size:9px}
      @media(min-width:1450px){.delivery-nav-copy b{font-size:13px}.delivery-nav-copy small{font-size:11px}.delivery-nav-count,.delivery-side-foot{font-size:10.5px}}
      @media(max-width:1380px){.dm-scroll{padding:17px 16px 28px}.dm-waves{gap:18px}.dm-inspector{grid-template-columns:minmax(150px,1.2fr) minmax(145px,.9fr) minmax(185px,1.1fr) auto}.dm-inspect-block{padding:10px}.dm-head h1{font-size:20px}}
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
  const allMrs = () => deliveries().flatMap(delivery => delivery.mrs || []).concat(S.data?.unplaced_mrs || []);
  const mrById = id => allMrs().find(row => row.id === id);
  const deliveryForMr = id => deliveries().find(row => (row.mrs || []).some(mr => mr.id === id));
  const statusText = mr => stateLabel[String(mr?.status || '').toLowerCase()] || mr?.status || (mr?.merged ? '已合并' : '状态未知');
  const typeChip = (type, mini = false) => `<span class="dm-type ${esc(type)}${mini ? ' mini' : ''}">${esc(typeLabel[type] || type || 'LINK')}</span>`;
  const gateTone = state => ['failed', 'changes_requested'].includes(state) ? 'bad'
    : ['running', 'pending', 'open'].includes(state) ? 'warn'
      : ['passed', 'approved', 'closed', 'waived'].includes(state) ? 'ok' : '';
  const gateSummary = fact => fact?.summary || gateFallback[fact?.state || 'unknown'] || '未知';
  const gateFacts = mr => ['ci', 'review', 'comments'].map(key => ({
    key, name: gateName[key], ...(mr?.gates?.[key] || { state: 'unknown' }),
  }));
  const gateBadges = mr => `<div class="dm-gates">${gateFacts(mr).map(fact => `<span class="dm-gate ${gateTone(fact.state)}">${esc(fact.name)} · ${esc(gateSummary(fact))}</span>`).join('')}</div>`;
  const gateSignals = mr => `<span class="dm-signals" data-dm-toggle-peek="${esc(mr.id)}" aria-expanded="${S.pinnedMr === mr.id}" title="${esc(gateFacts(mr).map(f => `${f.name} ${gateSummary(f)}`).join('；'))}">${gateFacts(mr).map(f => `<i class="dm-signal ${gateTone(f.state)}" aria-hidden="true"></i>`).join('')}</span>`;

  function sharedResources(data = S.data) {
    if (!data) return [];
    const ids = new Set(data.kept_resource_ids || []);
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

  function ensureSelection() {
    if (mrById(S.selectedMr)) return;
    const ownerMatch = S.ownerId && allMrs().find(mr => (mr.owner_card_ids || []).includes(S.ownerId));
    S.selectedMr = (ownerMatch || allMrs().find(mr => !mr.merged) || allMrs()[0])?.id || '';
  }

  function activeWaveIndex(delivery) {
    const waves = delivery.waves || [];
    const saved = S.railWave[delivery.id];
    if (Number.isInteger(saved) && saved >= 0 && saved < waves.length) return saved;
    const selected = waves.findIndex(wave => wave.includes(S.selectedMr));
    const current = waves.findIndex(wave => wave.some(id => !mrById(id)?.merged));
    const next = selected >= 0 ? selected : current >= 0 ? current : 0;
    S.railWave[delivery.id] = next;
    return next;
  }

  function relationText(mr) {
    if (!mr) return '';
    if (mr.merged) return '已合入但保留在原层，维持交付记忆。';
    if ((mr.waiting_for || []).length) {
      return `等待 ${(mr.waiting_for || []).map(id => {
        const upstream = mrById(id); return upstream ? `${upstream.repo} ${displayRef(upstream)}` : id;
      }).join(' / ')}；自身状态仍可独立推进。`;
    }
    if ((mr.prerequisites || []).length) return '确认上游均已合入；现在只看自身 CI、评审和评论。';
    return '没有已确认的上游；可独立推进自身状态。';
  }

  function displayRef(row) {
    const value = String(row?.ref || '');
    return value && !value.startsWith('!') ? `!${value}` : value;
  }

  function sharedBand() {
    const rows = sharedResources();
    if (!rows.length) return '';
    return `<section><div class="dm-section-label"><b>共同依据</b><span>身份只保留一次</span></div><div class="dm-shared-list">${rows.map(row => `<article class="dm-shared">${typeChip(row.type, true)}<button data-dm-open-resource="${esc(row.id)}"><b>${esc(row.title)}</b></button><small>${row.pinned ? '已保留' : `支撑 ${useCount(row.id)} MR`}</small></article>`).join('')}</div></section>`;
  }

  function mrNode(mr) {
    return `<button class="dm-node${mr.id === S.selectedMr ? ' on' : ''}${mr.merged ? ' merged' : ''}" data-dm-select-mr="${esc(mr.id)}" title="${esc(`${mr.repo} ${displayRef(mr)} · ${mr.title} · ${statusText(mr)}`)}"><i class="dm-node-dot ${esc(mr.tone || '')}"></i><span class="dm-node-copy"><b>${esc(mr.repo || 'repo')}</b><span>· ${esc(mr.title)}</span></span><span class="dm-status ${esc(mr.tone || '')}">${esc(statusText(mr))}</span></button>`;
  }

  function proposalHtml(delivery, mr) {
    const rows = (delivery.edges || []).filter(edge => edge.state === 'proposed'
      && (edge.dependent === mr.id || edge.prerequisite === mr.id));
    if (!rows.length) return '';
    return `<div class="dm-proposals">${rows.map(edge => {
      const dependent = mrById(edge.dependent), prerequisite = mrById(edge.prerequisite);
      const label = `${dependent?.repo || ''} ${displayRef(dependent)} 等待 ${prerequisite?.repo || ''} ${displayRef(prerequisite)}`;
      return `<div class="dm-proposal"><span title="${esc(edge.reason || '')}">建议关系 · ${esc(label)}</span><button data-dm-dependency="confirmed" data-dependent="${esc(edge.dependent)}" data-prerequisite="${esc(edge.prerequisite)}">确认</button><button class="quiet" data-dm-dependency="rejected" data-dependent="${esc(edge.dependent)}" data-prerequisite="${esc(edge.prerequisite)}">忽略</button></div>`;
    }).join('')}</div>`;
  }

  function inspectorHtml(delivery) {
    const mr = (delivery.mrs || []).find(row => row.id === S.selectedMr);
    if (!mr) return '';
    const owned = (mr.resource_ids || []).map(resourceById).filter(Boolean);
    return `<div class="dm-inspector"><div class="dm-inspect-block"><label>当前选择</label><b>${esc(mr.repo)} ${esc(displayRef(mr))} · ${esc(mr.title)}</b><p>${esc(relationText(mr))}</p></div><div class="dm-inspect-block"><label>自身门槛</label>${gateBadges(mr)}</div><div class="dm-inspect-block"><label>归属资源 · ${owned.length}</label><div class="dm-inspect-res">${owned.map(row => `<span class="dm-res-shell"><button class="dm-res-open" data-dm-open-resource="${esc(row.id)}" data-mr-context="${esc(mr.id)}">${typeChip(row.type, true)}<span>${esc(row.title)}</span></button><button class="dm-res-more" data-dm-resource-menu="${esc(row.id)}" data-mr-context="${esc(mr.id)}">•••</button></span>`).join('') || '<span class="dm-status">暂无附件</span>'}</div></div><div class="dm-inspect-actions"><button data-dm-open-mr="${esc(mr.id)}">打开 MR</button></div></div>${proposalHtml(delivery, mr)}`;
  }

  function deliveryHtml(delivery, index) {
    const waves = delivery.waves || [];
    const mergeable = (delivery.mrs || []).filter(mr => !mr.merged && mr.mergeable_now);
    const simple = deliveries().length === 1 && (delivery.mrs || []).length <= 2;
    return `<section class="dm-delivery${simple ? ' simple' : ''}" data-delivery="${esc(delivery.id)}">${simple ? '' : `<header class="dm-delivery-head"><div><h2>${deliveries().length > 1 ? `${index + 1}. ` : ''}${esc(delivery.title)}</h2><p>${esc(delivery.summary)}</p></div><div class="dm-delivery-stat"><b>${mergeable.length ? `${mergeable.length} 个可合并` : '当前没有可合并项'}</b><span>${delivery.coverage === 'confirmed' ? '同层可并行' : '同层顺序尚未确认'} · ${(delivery.mrs || []).length} MR</span></div></header>`}<div class="dm-map-wrap"><div class="dm-map" style="--waves:${Math.max(1, waves.length)}" data-map="${esc(delivery.id)}"><svg class="dm-connectors" aria-hidden="true"></svg><div class="dm-waves">${waves.map((ids, waveIndex) => `<div class="dm-wave"><div class="dm-wave-cap"><b>${String(waveIndex + 1).padStart(2, '0')}</b>${ids.length > 1 ? `<span>${delivery.coverage === 'confirmed' ? '并行' : '未定序'}</span>` : ''}</div>${ids.map(id => mrById(id)).filter(Boolean).map(mrNode).join('')}</div>`).join('')}</div></div></div>${inspectorHtml(delivery)}</section>`;
  }

  function unplacedHtml() {
    const rows = S.data?.unplaced_mrs || [];
    if (!rows.length) return '';
    return `<div class="dm-unplaced">${typeChip('MR', true)}<b>${esc(rows.map(mr => `${mr.repo} ${displayRef(mr)}`).join(' · '))}</b><span>待归位 · 不猜顺序</span></div>`;
  }

  function choiceHtml() {
    if (!S.choice) return '';
    return `<div class="dm-choice-backdrop"><div class="dm-choice"><h3>选择要打开的文档版本</h3><p>这份文档同时存在多个评审版本，系统不会替你猜主版本。</p>${(S.choice.options || []).map((option, index) => `<button data-dm-choice="${index}">${esc(option.mr_id || `评审版本 ${index + 1}`)}</button>`).join('')}<button class="close" data-dm-choice-close>取消</button></div></div>`;
  }

  function paneHtml() {
    if (S.loading && !S.data) return '<div class="dm-shell"><div class="dm-topbar"><b>资源依赖地图</b><span>正在读取当前卡片族…</span></div><div class="dm-scroll"><div class="dm-empty">正在组装 ResourceFact 与交付关系…</div></div></div>';
    if (S.error && !S.data) return `<div class="dm-shell"><div class="dm-topbar"><b>资源依赖地图</b></div><div class="dm-scroll"><div class="dm-error">${esc(S.error)}</div><button data-dm-refresh>重试</button></div></div>`;
    if (!S.data) return '';
    const mrCount = deliveries().reduce((sum, delivery) => sum + (delivery.mrs || []).length, 0);
    return `<div class="dm-shell"><div class="dm-topbar"><b>资源依赖地图</b><span>MR 决定合并顺序；其他资源只作为附件</span><button data-dm-refresh>重新整理</button></div><div class="dm-scroll">${S.error ? `<div class="dm-error">整理失败，继续展示上一份有效结构：${esc(S.error)}</div>` : ''}<header class="dm-head"><div><h1>交付依赖</h1><p>${esc(S.data.summary || '当前卡片族的 MR 合并关系与共享资源。')}</p><span class="dm-state ${esc(S.data.map_state || '')}">${['building', 'updating'].includes(S.data.map_state) ? '整理中 · 旧图保持可用' : S.data.map_state === 'deterministic' ? '关系尚未整理' : '已整理'}</span></div><div class="dm-head-meta"><b>${deliveries().length} 项交付 · ${mrCount} MR</b><span>${esc(String(S.data.candidate_revision || '').slice(0, 8))} · ${(S.data.diagnostics || {}).candidate_count || 0} 个候选</span></div></header>${sharedBand()}<div class="dm-deliveries">${deliveries().map(deliveryHtml).join('') || '<div class="dm-empty">已发现资源，但尚未形成可靠交付关系。MR 会先留在“待归位”。</div>'}</div>${unplacedHtml()}</div>${choiceHtml()}</div>`;
  }

  function railFormula(delivery, compact = false) {
    const active = activeWaveIndex(delivery);
    const lookup = new Map((delivery.mrs || []).map(mr => [mr.id, mr]));
    return `<div class="dm-formula">${(delivery.waves || []).map((wave, index) => {
      const mrs = wave.map(id => lookup.get(id)).filter(Boolean);
      const health = mrs.map(mr => `<i class="${esc(mr.tone || '')}"></i>`).join('');
      const action = compact
        ? `onclick="StrayDeliveryMap.open('${esc(S.rootId || S.data?.root_card_id || '')}');StrayDeliveryMap.selectWave('${esc(delivery.id)}',${index})"`
        : `data-dm-delivery="${esc(delivery.id)}" data-dm-wave="${index}"`;
      return `<button class="dm-wave-btn${index === active ? ' on' : ''}" ${action}><span>${mark[index] || index + 1}</span><b>${wave.length > 1 ? `${wave.length} 并行` : esc(mrs[0]?.repo || '—')}</b><span class="dm-health">${health}</span></button>`;
    }).join('<i class="dm-arrow">→</i>')}</div>`;
  }

  function railMr(mr, compact = false) {
    const pinned = S.pinnedMr === mr.id;
    const openAction = compact ? `onclick="StrayDeliveryMap.openMr('${esc(mr.id)}')"` : `data-dm-open-mr="${esc(mr.id)}"`;
    return `<div class="dm-rail-mr${pinned ? ' pinned' : ''}" data-dm-rail-mr="${esc(mr.id)}"><div class="dm-rail-row${S.selectedMr === mr.id ? ' on' : ''}" data-dm-select-mr="${esc(mr.id)}">${typeChip('MR', true)}<button class="dm-rail-open" ${openAction}><b>${esc(mr.repo)} · ${esc(mr.title)}</b></button>${gateSignals(mr)}<span class="dm-status ${esc(mr.tone || '')}">${esc(statusText(mr))}</span></div><div class="dm-peek"><div class="dm-peek-gates">${gateFacts(mr).map(fact => `<span><small>${esc(fact.name)}</small><b>${esc(gateSummary(fact))}</b></span>`).join('')}</div><p>${esc(relationText(mr))} · ${(mr.resource_ids || []).length} 个归属资源</p></div></div>`;
  }

  function railDelivery(delivery, compact = false) {
    const active = activeWaveIndex(delivery);
    const ids = (delivery.waves || [])[active] || [];
    const selectedDelivery = deliveryForMr(S.selectedMr) || deliveries()[0];
    const focus = selectedDelivery?.id === delivery.id
      ? `<div class="dm-rail-focus"><div class="dm-rail-focus-head"><b>当前展开 · ${mark[active] || active + 1}</b><span>${ids.length > 1 ? (delivery.coverage === 'confirmed' ? '同层可并行' : '顺序未确认') : '一个合并层'}</span></div>${ids.map(mrById).filter(Boolean).map(mr => railMr(mr, compact)).join('')}</div>`
      : '';
    return `<section class="dm-rail-index"><header class="dm-rail-index-head"><b>${esc(delivery.title)}</b><span>${(delivery.mrs || []).length} MR</span></header>${railFormula(delivery, compact)}${focus}</section>`;
  }

  function keyResourcesHtml(compact = false) {
    const rows = sharedResources();
    if (!rows.length) return '';
    return `<section class="dm-rail-key"><h3>关键依据</h3><div class="dm-key-list">${rows.map(row => {
      const action = compact
        ? `onclick="openDeliveryMapRailResource(event,'${esc(S.data?.root_card_id || '')}','','${esc(row.id)}')"`
        : `data-dm-open-resource="${esc(row.id)}"`;
      return `<button class="dm-key" ${action}>${typeChip(row.type, true)}<b>${esc(row.title)}</b></button>`;
    }).join('')}</div></section>`;
  }

  function railHtml() {
    if (!S.data) return '<div class="dm-rail-shell"><div class="dm-rail-head"><h2>交付依赖</h2><p>等待资源关系加载…</p></div></div>';
    const mrCount = deliveries().reduce((sum, delivery) => sum + (delivery.mrs || []).length, 0);
    const unplaced = S.data.unplaced_mrs || [];
    return `<div class="dm-rail-shell"><div class="dm-rail-head"><div class="dm-rail-kicker">当前卡片<span>${['building', 'updating'].includes(S.data.map_state) ? '整理中' : '已整理'}</span></div><h2>交付依赖</h2><p>${deliveries().length} 项交付 · ${mrCount} MR；一次只展开一个合并层。</p></div><div class="dm-rail-scroll">${deliveries().map(delivery => railDelivery(delivery)).join('')}${keyResourcesHtml()}${unplaced.length ? `<div class="dm-rail-unplaced"><b>待归位 · ${unplaced.length}</b><br>${esc(unplaced.map(mr => `${mr.repo} ${displayRef(mr)}`).join('；'))}</div>` : ''}</div><div class="dm-rail-foot"><button data-dm-open-map>在中央展开完整地图</button><button data-dm-refresh>重新整理</button></div></div>`;
  }

  function compactRailHtml(data, ownerId = '') {
    if (!data || !(data.deliveries || []).length) return '';
    const previousData = S.data, previousRoot = S.rootId, previousOwner = S.ownerId;
    S.data = data; S.rootId = data.root_card_id || S.rootId; S.ownerId = ownerId || '';
    ensureSelection();
    const html = `<div class="dm-compact"><div class="dm-compact-head"><span>交付依赖 · ${(data.deliveries || []).length} 项</span><button onclick="openDeliveryMap(event,'${esc(data.root_card_id || '')}')">查看全图 ↗</button></div>${(data.deliveries || []).map(delivery => railDelivery(delivery, true)).join('')}${keyResourcesHtml(true)}</div>`;
    S.data = previousData; S.rootId = previousRoot; S.ownerId = previousOwner;
    return html;
  }

  function drawConnectors() {
    const pane = ensurePane();
    if (!pane || !S.active) return;
    qa(pane, '.dm-map').forEach(map => {
      const delivery = deliveries().find(row => row.id === map.dataset.map);
      const svg = q(map, '.dm-connectors');
      if (!delivery || !svg) return;
      const base = map.getBoundingClientRect();
      svg.setAttribute('width', map.scrollWidth); svg.setAttribute('height', map.scrollHeight);
      svg.setAttribute('viewBox', `0 0 ${map.scrollWidth} ${map.scrollHeight}`);
      svg.innerHTML = (delivery.edges || []).filter(edge => edge.state === 'confirmed').map(edge => {
        const from = q(map, `[data-dm-select-mr="${CSS.escape(edge.prerequisite)}"]`);
        const to = q(map, `[data-dm-select-mr="${CSS.escape(edge.dependent)}"]`);
        if (!from || !to) return '';
        const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
        const x1 = a.right - base.left, y1 = a.top - base.top + a.height / 2;
        const x2 = b.left - base.left, y2 = b.top - base.top + b.height / 2;
        const middle = x1 + (x2 - x1) / 2;
        return `<path d="M ${x1} ${y1} C ${middle} ${y1}, ${middle} ${y2}, ${x2} ${y2}"/>`;
      }).join('');
    });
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
    requestAnimationFrame(drawConnectors);
    callbacks.onStateChange({ ...S });
  }

  function selectMr(id) {
    if (!mrById(id)) return;
    S.selectedMr = id; S.pinnedMr = '';
    const delivery = deliveryForMr(id);
    if (delivery) {
      const wave = (delivery.waves || []).findIndex(ids => ids.includes(id));
      if (wave >= 0) S.railWave[delivery.id] = wave;
    }
    render();
  }

  function selectWave(deliveryId, index) {
    const delivery = deliveries().find(row => row.id === deliveryId);
    if (!delivery || !Number.isInteger(Number(index))) return;
    const wave = Number(index); S.railWave[deliveryId] = wave;
    S.selectedMr = (delivery.waves?.[wave] || [])[0] || S.selectedMr;
    render();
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
      if (body.precision === 'mr') callbacks.notify('已打开对应 MR；当前代码平台没有提供文档文件锚点');
      const opened = callbacks.openResource({ ...row, url: body.url || row.url || '', target: body });
      if (!opened && body.url) window.open(body.url, '_blank', 'noopener');
    } catch (error) {
      callbacks.notify(`资源打开失败：${error?.message || error}`);
    }
  }

  function openMr(id) { return openTarget(id); }
  function selectResource(id) {
    const mr = mrById(id);
    if (mr) return selectMr(mr.id);
    const delivery = deliveries().find(item => (item.mrs || []).some(row => (row.resource_ids || []).includes(id)));
    const owner = delivery && (delivery.mrs || []).find(row => (row.resource_ids || []).includes(id));
    if (owner) S.selectedMr = owner.id;
    S.selectedResource = id; render(); openTarget(id, owner?.id || '');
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
      callbacks.notify(action === 'remove' ? '已移出当前地图' : action === 'keep' ? '已保留在右翼' : '资源设置已更新');
      await load(false);
    } catch (error) {
      callbacks.notify(`资源设置失败：${error?.message || error}`);
    }
  }

  function showResourceMenu(button, resourceId, mrContext) {
    q(document, '.dm-resource-menu')?.remove();
    const menu = document.createElement('div'); menu.className = 'dm-resource-menu';
    const row = resourceById(resourceId);
    menu.innerHTML = `<button data-action="open">打开 / 预览</button><button data-action="${row?.pinned ? 'unkeep' : 'keep'}">${row?.pinned ? '取消保留' : '保留在右翼'}</button><button data-action="remove">移出当前地图</button>`;
    const rect = button.getBoundingClientRect();
    menu.style.left = `${Math.min(innerWidth - 140, rect.right - 130)}px`;
    menu.style.top = `${Math.min(innerHeight - 104, rect.bottom + 3)}px`;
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
      if (event.target.closest('[data-dm-open-mr],[data-dm-toggle-peek]')) return;
      selectMr(node.dataset.dmSelectMr);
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
    qa(root, '[data-dm-toggle-peek]').forEach(node => node.onclick = event => {
      event.stopPropagation(); S.pinnedMr = S.pinnedMr === node.dataset.dmTogglePeek ? '' : node.dataset.dmTogglePeek; render();
    });
    qa(root, '[data-dm-wave]').forEach(node => node.onclick = () => selectWave(node.dataset.dmDelivery, Number(node.dataset.dmWave)));
    qa(root, '[data-dm-dependency]').forEach(node => node.onclick = () => dependencyAction(node.dataset.dmDependency, node.dataset.dependent, node.dataset.prerequisite));
    qa(root, '[data-dm-refresh]').forEach(node => node.onclick = () => load(true));
    qa(root, '[data-dm-open-map]').forEach(node => node.onclick = () => q(ensurePane(), '.dm-scroll')?.scrollTo({ top: 0, behavior: 'smooth' }));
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
      S.loading = false; S.error = `资源地图读取失败：${error?.message || error}`; render();
    }
  }

  function open(rootId, ownerId = '') {
    const pane = ensurePane(), modal = document.getElementById('termModal');
    if (!pane || !modal || !rootId) return;
    const changed = S.rootId !== rootId;
    S.active = true; S.rootId = rootId; S.ownerId = ownerId || '';
    if (changed) {
      S.data = null; S.selectedMr = ''; S.selectedResource = '';
      S.pinnedMr = ''; S.railWave = {}; S.choice = null;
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
    if (match) selectMr(match.id); else render();
  }

  function renderInspector() { if (!S.active) return false; renderRail(); return true; }
  function navHtml(rootId) {
    const active = S.active && S.rootId === rootId;
    const count = active ? allMrs().length : 0;
    return `<button class="delivery-nav${active ? ' on' : ''}" onclick="StrayDeliveryMap.open('${esc(rootId)}')" title="查看 MR 合并关系与共享资源"><span class="delivery-nav-icon"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="2"/><circle cx="12" cy="7" r="2"/><circle cx="19" cy="12" r="2"/><path d="M7 11l3-3M14 8l3 3"/></svg></span><span class="delivery-nav-copy"><b>资源依赖</b><small>MR 合并顺序与共享附件</small></span><span class="delivery-nav-count">${count ? `${count} MR` : '↗'}</span></button>`;
  }
  function sideFootHtml() { return '<div class="delivery-side-foot">资源按交付关系组织；子卡仍只负责执行上下文。</div>'; }
  function configure(next) { callbacks = { ...callbacks, ...(next || {}) }; injectStyle(); }

  window.addEventListener('resize', () => requestAnimationFrame(drawConnectors));
  window.StrayDeliveryMap = {
    configure, open, deactivate,
    isActive: rootId => S.active && (!rootId || S.rootId === rootId),
    selectOwner, selectResource, selectWave, openMr,
    renderInspector, navHtml, sideFootHtml, compactRailHtml,
    state: () => ({ ...S }), load,
  };
})();
