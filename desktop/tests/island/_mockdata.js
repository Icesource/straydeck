module.exports = { data: { mindmap: { workspaces: [
  { name:'hsf-workspace', initiatives:[
    {id:'c1',name:'HSF E2E 仓库规范梳理',sessions:['s1'],t:'5天'},
    {id:'c2',name:'HSF RPC 方向 OKR 梳理',sessions:['s2'],t:'1h'},
    {id:'c3',name:'HSF 机器人人格库建设',sessions:['s3'],t:'2m'},
    {id:'c4',name:'新卡 · hsf-workspace',sessions:['s4'],t:'2天'}]},
  { name:'claude-stray', initiatives:[
    {id:'c5',name:'claude-stray 驾驶舱',sessions:['s5'],t:'6h'},
    {id:'c5a',name:'DD-044 桌面壳',sessions:['s5a'],parent_session_id:'s5',t:'3h'}]},
  { name:'ai-study', initiatives:[{id:'c6',name:'第 0 课地图制作',sessions:['s6'],t:'30天'}]},
  { name:'fitness', initiatives:[{id:'c7',name:'健身计划完整协商与执行',sessions:['s7'],t:'6天'}]}]}},
  live: { s1:{status:'needs_you',reason:'确认是否落地 CI 性能分析文档'}, s2:{status:'needs_you',reason:'确认是否合并 KR4 进 O1'},
    s3:{status:'running'}, s4:{status:'idle'}, s5:{status:'idle'}, s5a:{status:'needs_you',reason:'等你确认合并到主卡'},
    s6:{status:'running'}, s7:{status:'idle'} } };
