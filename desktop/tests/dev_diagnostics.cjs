// Run the real diagnostics module without a native webview.
// Synthetic records reflect 4.0.8 fields. DOM/IPC are isolated stubs.
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict"), path = require("node:path");
const nodes = new Map(), count = [], deleted = [];
function dom(tag) {
  const node = {tag, textContent:"", children:[], classList:{toggle(){}},
    append(...rows){node.children.push(...rows)}, replaceChildren(...rows){node.children=rows}};
  return node;
}
function $(s) { if(!nodes.has(s)) nodes.set(s,dom(s)); return nodes.get(s); }
const tag = {id:"catalog_game",severity:"warning",title:"Версия игры не заявлена",
  message:"Villages Revamped · В карточке Modrinth нет Minecraft 26.1.2.",
  files:["villages-revamped-v2.8.jar"], advice:"Проверь список поддерживаемых версий выпуска."};
const warning={...tag,id:"catalog_loader",title:"Загрузчик не заявлен"};
const error={...tag,id:"game_version",title:"Версия игры не подходит",severity:"error",message:"Minecraft 1.20.1"};
const crash={...error,id:"process-exit",severity:"unknown",title:"Завершение Minecraft",message:"Код 1"};
const event=(id,findings)=>({id,findings,stage:"launch",loader:"neoforge",game:"26.1.2",created:Date.parse("2027-01-01T00:48:00+03:00")});
let records = [event("legacy",[tag,warning]),event("mixed",[tag,error]),event("duplicate",[error]),{...event("crash",[crash]),stage:"game",exitCode:1}];
const context = { $, document:{documentElement:{lang:"ru"},createElement:dom},
  window:{Classic:{inventoryCount:(_p,_k,n)=>count.push(n)}}, page:"diagnostics",loaders:{neoforge:"NeoForge"},
  active:()=>({id:"test"}),readInventory:async p=>p,interfaceLocked:()=>false,ensurePanel(){},notify(){},report(e){throw e},
  invoke:async(cmd,{op})=>{
    assert.equal(cmd,"diagnostics");
    if(op.action==="history") return records;
    if(op.action==="clear"){deleted.push(...op.keys);records=records.filter(r=>!op.keys.includes(r.id));return;}
    throw Error(op.action);
  }};
const source = process.env.BH_UI_DIR || path.join(__dirname,"../ui");
vm.runInNewContext(fs.readFileSync(path.join(source,"diagnostics.js"),"utf8")+"\nDiagnostics.sync()",context);
setImmediate(async()=>{
  const titles = $("#diagRecords").children.map(r=>r.children[0].children[0].textContent);
  console.log(JSON.stringify({titles,count}));
  assert.deepEqual(titles,[error.title,crash.title]);
  assert.deepEqual(count,[2]);
  await $("#diagClear").onclick();
  assert.deepEqual(count,[2,0]);
  assert.deepEqual(deleted,["mixed","duplicate","crash"]);
  console.log("PASS catalog omissions do not hide real errors, unexpected exits or modify legacy-only records");
});
