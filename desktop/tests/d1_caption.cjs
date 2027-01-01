"use strict";
// The listeners below come from the real UI. These checks cannot simulate DWM.
const fs=require("node:fs"), path=require("node:path"), vm=require("node:vm");
const assert=require("node:assert/strict"), root=process.env.BH_UI_DIR||path.resolve(__dirname,"../ui");
const source=fs.readFileSync(path.join(root,"app.js"),"utf8");
const markup=fs.readFileSync(path.join(root,"index.html"),"utf8");
const styles=fs.readFileSync(path.join(root,"desktop.css"),"utf8");
const first=source.indexOf('$("#windowBar").onclick');
const calls=[], parent={}, bar={};
const ipc={minimize:()=>calls.push("minimize"),toggleMaximize:()=>calls.push("maximize"),close:()=>calls.push("close")};
const sandbox={thisBarControls:parent,$:()=>bar,mainWindow:ipc,finishSeason:async()=>{},closingWindow:false,pendingHome:false,
 report:e=>{throw e}};
vm.runInNewContext(source.slice(first,source.indexOf('document.addEventListener("contextmenu"',first)),sandbox);
async function probe(){
 let n=0;
 for(const scale of [1,1.25,1.5])for(const max of [false,true])for(const name of ["minimize","maximize","close"]){
  assert.equal(markup.split('data-native-window="'+name+'"').length,2);
  const top=0;
  const rect={left:100,right:144,top,bottom:36-top};
  const button={getBoundingClientRect:()=>rect,parentElement:parent,dataset:{nativeWindow:name}};
  async function click(x,y,detail,expected){
   calls.length=0;
   await bar.onclick({target:{closest:()=>button},detail,clientX:x,clientY:y});
   assert.deepEqual(calls,expected?[name]:[],name+" y="+y+" scale="+scale);
   n++;
  }
  for(const y of [top-1/scale,top,top+1/scale,18,rect.bottom-1/scale,rect.bottom])await click(126,y,1,y>=top&&y<rect.bottom);
  await click(100,0,1,true);
  await click(144-1/scale,0,1,true);
  await click(100-1/scale,14,1,false);
  await click(144,14,1,false);
  await click(0,0,0,true);
 }
 assert(!/height:\s*calc\(100% - (?:4|8)px\)/.test(styles));
 console.log("PASS",n,"caption event boundaries and keyboard activation, simulated geometry");
}
probe().catch(e=>{console.error(e);process.exitCode=1});
