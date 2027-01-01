"use strict";
// Node tests for selection vs. installation, stale replies, keyboard traversal
// and compatibility. Geometry is tested by dev_inline.py in Chromium.
const fs=require("node:fs"),path=require("node:path"),vm=require("node:vm");
const assert=require("node:assert/strict");
const root=process.env.BH_UI_DIR || path.resolve(__dirname,"../ui");
const js=file=>fs.readFileSync(path.join(root,file),"utf8");
assert(!/showPopover\(|positionMenu\(/.test(js("packs.js")), "Pack picker must not open a popover");
assert(!js("index.html").includes('class="addon-versions"'), "Addons must not expand below their card");
class Node {
  constructor(tag="div"){
    this.tag=tag; this.children=[]; this.attrs={};this.dataset={};this.events={};
    this.classList={add:()=>{},remove:()=>{}};
    this.isConnected=true; this.offsetHeight=24;this.clientHeight=48;this.scrollTop=0;
  }
  get parentElement(){return this.parent;}
  get offsetTop(){return this.parent.children.indexOf(this)*this.offsetHeight;}
  getAttribute(k){return this.attrs[k];}
  setAttribute(k,v){this.attrs[k]=String(v);}
  removeAttribute(k){delete this.attrs[k];}
  addEventListener(k,fn){this.events[k]=fn;}
  append(...nodes){for (const node of nodes) {
    if (node.tag==="fragment") {this.append(...node.children);continue;}
    node.parent=this;this.children.push(node);
  }}
  replaceChildren(...nodes){this.children=[];this.append(...nodes);}
  remove(){
    if(this.parent)this.parent.children=this.parent.children.filter(x=>x!==this);
    this.parent=null;
  }
  contains(n){return !!n && (n===this || this.contains(n.parent));}
  focus(){document.activeElement=this;}
  querySelector(sel){return this.children.find(n=>n.className===sel.slice(1));}
  closest(sel){return sel==="[role=option]" ? this : null;}
}
const document=new Node(), editor=new Node(), versions=new Node();
document.createElement=tag=>new Node(tag);
document.getElementById=id=>id==="editor"?editor:versions;
document.createDocumentFragment=()=>new Node("fragment");
const Inline=vm.runInNewContext(js("dev-inline.js")+"\nInlineVersions", {
  document,getComputedStyle:()=>({paddingTop:'4px'}),window:{},Authors:{date:()=>"",glyph:()=>new Node("svg")},loaders:{fabric:"Fabric"},interfaceLocked:()=>false,
  MutationObserver:class {observe(){} disconnect(){}}, Event,
  setTimeout,clearTimeout
});
const rows=Array.from({length:20},(_,i)=>({id:"v"+i,name:"Workshop "+i,
  kind:i%2?"beta":"release",games:["1.21.1"],loaders:["fabric"]}));
const target={kind:"mod",game:"1.21.1",loader:"fabric"};
const wrongGame={...rows[0],id:"switched-game",games:["1.21"]};
const wrongLoader={...rows[0],id:"switched-loader",loaders:["forge"]};
const wrongType={...rows[0],id:"switched-type",projectType:"datapack"};
const unknown={...rows[0],id:"unknown-kind",kind:"other"};
const list=Inline.choices([...rows,rows[1],wrongGame,wrongLoader,wrongType,unknown],target);
assert.deepEqual(list,rows);
assert.equal(Inline.choices([{id:"compact",kind:"release"}],{kind:"modpack"}).length,0);
assert.equal(Inline.choices([wrongGame,wrongLoader],{...target,kind:"modpack"}).length,0);
for(const [kind,loader] of [["shader","iris"],["resourcepack","minecraft"],["datapack","datapack"]]){
  const exact={...rows[0],loaders:[loader]};
  assert.deepEqual(Inline.choices([wrongGame,wrongLoader,exact],{kind,game:target.game}),[exact]);
}
const key=(key,target)=>({key,target,timeStamp:123,preventDefault(){},stopPropagation(){}});
// The editor shares form controls with saved presets. Never select an
// option that got detached during a metadata refresh.
function exerciseEditor(){
  const field=new Node("select"), events=[];
  field.setAttribute("aria-label","Game");
  Object.assign(field,{id:"game",value:"0",selectedIndex:0,
    options:Array.from({length:80},(_,index)=>({label:String(index),value:String(index),index,dataset:{}})),
    closest:q=>q.endsWith(".pair select") ? field : null,
    dispatchEvent:e=>events.push(e.type)});
  versions.append(field);
  editor.append(versions);
  editor.open=true;
  versions.after=box=>editor.append(box);
  const open=()=>{
    editor.events.click(key("",field));
    const menu=editor.querySelector(".inline-versions");
    assert.equal(document.activeElement,menu);
    assert.equal(menu.id,"editorChoices");
    assert.equal(menu.children.length,80);
    return menu;
  };
  let menu=open();
  menu.onkeydown(key("End"));
  assert(menu.scrollTop>0);
  document.events.keydown(key("Escape",menu));
  assert.equal(document.activeElement,field);
  assert.equal(editor.children.length,1);
  assert.equal(field.selectedIndex,0);
  menu=open();
  field.options[2]={...field.options[2]};
  menu.onclick({target:menu.children[2]});
  assert.equal(field.selectedIndex,0);
  menu.onkeydown(key("End"));
  menu.onkeydown(key("Enter"));
  assert.equal(field.selectedIndex,79);
  assert.equal(editor.children.length,1);
  assert.equal(document.activeElement,field);
  assert.deepEqual(events,["input","change"]);
  console.log("PASS inline editor focus, stale option rejection, 80 rows, keyboard selection and Escape");
}
exerciseEditor();
function card(load,criteria=target,seed){
  let valid=true,selected=0;
  const row=new Node(),trigger=new Node("button"),slot=new Node();
  slot.className="version-slot";
  trigger.setAttribute("aria-label","Project");
  slot.append(trigger);row.append(slot);
  Inline.bind(row,trigger,load,criteria,{seed,valid:()=>valid,onPick(){selected++;}});
  return {row,trigger,slot,invalidate(){valid=false;},picks:()=>selected,
    menu:()=>slot.querySelector(".version-frame")?.querySelector(".inline-versions")};
}
(async()=>{
  let release,requests=0;
  const a=card(()=>new Promise(ok=>release=ok));
  const pending=a.trigger.onclick();
  const delayedFrame=a.slot.querySelector(".version-frame");
  assert(!delayedFrame.querySelector(".version-close"));
  document.events.keydown(key("Escape",a.menu()));
  assert(!a.menu() && a.picks()===0 && document.activeElement===a.trigger);
  let available=rows;
  const b=card(async()=>({versions:available}));
  await b.trigger.onclick();
  release({versions:rows});
  await pending;
  assert(!a.menu() && b.menu());
  console.log("PASS no close control, Escape during pending read, focus return and stale data ignored");
  assert.equal(b.menu().children.length,20);
  b.menu().onkeydown(key("End"));
  assert.equal(b.menu().scrollTop,432);
  document.events.keydown(key("Escape",b.menu()));
  assert.equal(document.activeElement,b.trigger);
  assert(!b.menu());
  assert.equal(b.picks(),0);
  await b.trigger.onclick();
  b.menu().onclick({target:b.menu().children[7]});
  assert.equal(b.picks(),1);
  assert.equal(Inline.chosen(b.row).id,"v7");
  assert.equal(document.activeElement,b.trigger);
  assert(!b.menu());
  await b.trigger.onclick();
  assert.equal(b.menu().children[7].getAttribute("aria-selected"),"true");
  Inline.close();
  assert.equal(requests,0);
  const button=new Node();
  const click=()=>Inline.install(b.row,button,v=>{assert.equal(v.id,"v7");requests++;},()=>{button.disabled=false;});
  await click();
  assert.equal(requests,1);
  available=rows.slice(0,3);
  await click();
  assert.equal(requests,1,"withdrawn release must not silently install another file");
  Inline.close();
  const busy=Inline.resolve(a.row);
  a.invalidate();
  release({versions:rows});
  assert.equal(await busy,undefined);
  const c=card(async()=>({versions:[{...rows[0],kind:"alpha"}]}));
  assert.equal(await Inline.resolve(c.row),undefined,"no automatic alpha");
  Inline.reset(c.row);
  assert(!c.menu());
  const pack={...target,kind:"modpack"};
  const old={...rows[0],date:"2026-01-01"},stable={...rows[2],date:"2026-03-01"};
  const beta={...rows[1],date:"2026-05-01"}, alpha={...rows[3],kind:"alpha"};
  const seed=[beta,wrongLoader,wrongGame,old,stable];
  let current=seed;
  const tile=card(async()=>({versions:current}),pack,seed);
  assert.match(tile.trigger.getAttribute("aria-label"),/★ Workshop 2/);
  assert.equal((await Inline.resolve(tile.row)).id,stable.id);
  current=[old,beta,wrongGame];
  assert.equal(await Inline.resolve(tile.row),undefined,"withdrawn auto suggestion must never download another file");
  assert(tile.menu());
  Inline.close();
  const preview=card(async()=>({versions:[alpha]}),pack,[alpha]);
  assert.match(preview.trigger.getAttribute("aria-label"),/★ Workshop 3 .*Альфа/);
  assert.equal(await Inline.resolve(preview.row),undefined,"alpha still requires explicit choice");
  preview.menu().onkeydown(key("Enter"));
  assert.equal((await Inline.resolve(preview.row)).id,alpha.id);
  console.log("PASS stable release chosen ahead of newer beta, guard withdrawn automatic and explicit alpha");
  console.log("PASS inline card focus, Escape, keyboard, single list, exact type + game + loader, withdrawn pins and stale responses");
})().catch(error=>{console.error(error);process.exitCode=1;});
