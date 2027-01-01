/* Offline regressions that exercise production functions without a native window.
   BH_UI_DIR points to an unpacked baseline. Run UI geometry separately with Playwright. */
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const root = process.env.BH_UI_DIR || path.join(__dirname, "..", "ui");
const source = name=>fs.readFileSync(path.join(root,name),"utf8");
const reports = [];
async function scenario(name, test) {
  try { await test(); reports.push(["PASS", name]); }
  catch (e) { reports.push(["FAIL", name, String(e).slice(0,170)]); process.exitCode=1; }
}
const tick=()=>new Promise(done=>setImmediate(done));
function segment(name,first,last){
  const text=source(name), i=text.indexOf(first), j=text.indexOf(last,i+first.length);
  if (i<0 || j<0) throw Error(name+" missing "+first);
  return text.slice(i,j);
}
async function main(){
  await scenario("counter has only the theme danger ink",()=>{
    const rules=segment("home.css","#additionPanel .tile[data-has-errors]","#additionPanel .tile-icon");
    assert.match(rules,/color:var\(--panel-danger-text\)/);
    assert.doesNotMatch(rules,/(border|padding|background|font-weight|min-width)/);
  });
  await scenario("catalogue action symbols, installed counts, no-world explanation",()=>{
    const html=source("index.html");
    for (let id of ["map","data"]) for (let [op,icon] of [["Add","plus"],["Browse","download"]])
      assert.ok(html.split("\n").some(line=>line.includes('id="'+id+op+'"')&&line.includes('data-icon="'+icon+'"')));
    for(let id of ["modCount","mapCount","visualCount","dataCount","dataRequirement"])
      assert.equal(html.split('id="'+id+'"').length,2,id);
    // Deferred panel mounting must not resurrect any of the old dialogs,
    // including selectors assembled at runtime from a category prefix.
    const legacy=/\b(?:mod|data|visual)(?:Channel(?:Hint)?|Version(?:s|Label)?)\b/;
    assert.doesNotMatch(html,legacy);
    for (const file of fs.readdirSync(root).filter(n=>/\.(css|js)$/.test(n)))
      assert.doesNotMatch(source(file),legacy,file);
    assert.doesNotMatch(source("mods.js"),/part\(["'](?:Versions?|VersionLabel|ChannelHint)["']\)/);
    assert.ok(html.includes('src="dev-inline.js"')&&html.includes('href="dev-layout.css"'));
    assert.ok(source("skins.js").includes('exclude(cell,skin), "trash", "btn danger"'));
    const state = {dest:null,ready:false,worlds:[],items:null,current:"test",
      Authors:{count:new Intl.NumberFormat("ru")},writable:()=>state.ready,gameFor:()=>false,
      destination:()=>state.dest};
    const nodes={"#dataBrowse":{},"#dataAdd":{},"#dataWorld":{options:[{}]},"#worldStatus p":{},"#dataRequirement":{},"#dataCount":{}};
    state.$=s=>nodes[s];
    vm.runInNewContext(segment("worlds.js","function destinationHint()","function renderItems()"),state);
    state.destinationHint();
    assert.match(nodes["#dataRequirement"].textContent,/нет миров/);
    assert.ok(nodes["#dataBrowse"].disabled && nodes["#dataAdd"].disabled);
    nodes["#worldStatus p"].textContent="Read error";
    state.destinationHint();
    assert.equal(nodes["#dataRequirement"].textContent,"Read error");
    state.worlds.push({});
    state.destinationHint();
    assert.match(nodes["#dataRequirement"].textContent,/Выбери мир/);
    state.dest={locked:true};
    state.destinationHint();
    assert.match(nodes["#dataRequirement"].textContent,/Закрой/);
    state.ready=true; state.items=[{},{}];
    state.destinationHint();
    assert.ok(nodes["#dataRequirement"].hidden);
    assert.ok(!nodes["#dataBrowse"].disabled && !nodes["#dataAdd"].disabled);
    assert.equal(nodes["#dataCount"].textContent,"2");
  });
  await scenario("local ZIP identity requires complete SHA-512 and size",()=>{
    const sandbox={};
    vm.runInNewContext(segment("authors.js","function installedFile(","const installedProjects="),sandbox);
    const same=sandbox.installedFile;
    const v={size:381,sha512:"ab".repeat(64),number:"1"};
    const renamed={file:"renamed.zip",sha512:"AB".repeat(64),version:"2",size:381,enabled:true};
    const stale={...renamed,sha512:"00".repeat(64)};
    assert.equal(same([stale],v),undefined);
    assert.equal(same([renamed],{...v,size:382}),undefined);
    assert.equal(same([{...renamed,folder:true}],v),undefined);
    assert.equal(same([{...renamed,sha512:"xx"}],{...v,sha512:"xx"}),undefined);
    assert.equal(same([{...renamed,enabled:false},renamed],v),renamed);
    assert.equal(same([renamed],v),renamed);
  });
  await scenario("one scan per inventory and generation, retries survive an error", async()=>{
    let profile={id:"test",loader:"neoforge",version:"26.1.2"};
    const reads=[],timeouts=[];
    const sandbox={invoke:(...args)=>new Promise((resolve,reject)=>reads.push({args,resolve,reject})),
      window:{addEventListener(){}},document:{documentElement:{lang:"ru"},addEventListener(){}},
      interfaceLocked:()=>false,performance:{now:()=>0},page:"visual",Authors:{prepareText(){}},
      clearTimeout(){},setTimeout:f=>timeouts.push(f),active:()=>profile};
    vm.runInNewContext(segment("selection.js","const AddonInventory=","// Start each read")+
      segment("visual.js","function scan(","function prime(")+";this.reset=AddonInventory.reset",sandbox);
    const scan=sandbox.scan;
    const one=scan("test","resource",true);
    assert.equal(scan("test","resource",true),one);
    assert.equal(scan("test","resource"),one);
    const other=scan("test","shader");
    profile={...profile,version:"1.20.1"};
    const newer=scan("test","resource");
    const second=scan("other","resource");
    assert.equal(reads.length,4);
    reads[2].resolve("newer");
    reads[0].resolve("older");
    reads[3].resolve("other");
    reads[1].reject(new Error("offline"));
    await assert.rejects(other,/offline/);
    assert.deepEqual(await Promise.all([one,newer,second]),["older","newer","other"]);
    const next=scan("test","shader",true);
    reads[4].resolve({items:[]});
    await tick();
    assert.equal(scan("test","shader"),next);
    assert.equal(scan("test","shader"),next);
    sandbox.reset();
    assert.notEqual(scan("test","shader"),next);
    reads[5].resolve("updated");
    timeouts.forEach(f=>f());
  });
  await scenario("DPI and window resize scheduling, offscreen cleanup, six intensity cycles",()=>{
    const events={},ro=[],io=[],raf=[];
    const sandbox={window:{devicePixelRatio:1,addEventListener:(e,f)=>events[e]=f,dispatchEvent(){}},
      document:{hidden:false,querySelectorAll:()=>[],addEventListener(){}},matchMedia:()=>({addEventListener(){},removeEventListener(){}}),
      requestAnimationFrame:f=>raf.push(f),Event,ResizeObserver:class{constructor(f){ro.push(f)}observe(){}unobserve(){}},
      IntersectionObserver:class{constructor(f,opts){io.push({f,opts})}observe(){}unobserve(){}}};
    vm.runInNewContext(source("images.js"),sandbox);
    const images=sandbox.window.HarborImages, node={isConnected:true,getBoundingClientRect:()=>({width:64,height:64})};
    const requested=[];
    const stop=images.watch(node,size=>requested.push(size),true);
    const ahead=io.find(o=>o.opts?.scrollMargin);
    assert.ok(ahead,"prefetch nested scrolling panes");
    const visit={target:node,isIntersecting:true,boundingClientRect:node.getBoundingClientRect(),intersectionRect:node.getBoundingClientRect()};
    ahead.f([visit]);
    for(let i=0;i<6;i++){
      for(let dpr of [1,1.25,1.5]){
        sandbox.window.devicePixelRatio=dpr;
        for(let i=0;i<30;i++) events.resize();
        assert.equal(raf.length,1);
        raf.shift()();
      }
    }
    assert.deepEqual(requested,Array.from({length:6},()=>[64,96]).flat());
    ahead.f([{...visit,isIntersecting:false}]);
    assert.ok(!images.isVisible(node));
    stop();
    ahead.f([visit]);
    assert.ok(!images.isVisible(node));
  });
  await scenario("local thumbnails coalesce by profile, file digest, world, type and tier",async()=>{
    const reads=[];
    const sandbox={invoke:(cmd,args)=>new Promise(resolve=>reads.push([cmd,args,resolve]))};
    vm.runInNewContext(segment("mods.js","const iconReads=","function mount("),sandbox);
    const icon=sandbox.iconRead;
    const item={file:"same.zip",sha512:"01".repeat(64)};
    const call=(id="A",world="A",kind="data",edge=96,local=item)=>icon(local,id,kind,world,edge);
    const first=call();
    assert.equal(call(),first);
    const requests=[first,call("B"),call("A","B"),call("A","A","shader"),call("A","A","data",128),
        call("A","A","data",96,{...item,sha512:"02".repeat(64)})];
    assert.equal(reads.length,6);
    reads.forEach(([cmd,args,resolve])=>resolve(args.op.kind));
    await Promise.all(requests);
    assert.notEqual(first,call());
    reads[6][2](null);
  });
  for(const line of reports) console.log(...line);
}
main().catch(e=>{console.error(e);process.exitCode=1});
