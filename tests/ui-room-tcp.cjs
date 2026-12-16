"use strict";
const test = require("node:test"), assert = require("node:assert/strict"), fs = require("node:fs"), vm = require("node:vm");
const source = fs.readFileSync(require("node:path").join(__dirname, "../ui/room-tcp.js"), "utf8");
const id = n => n.toString(16).padStart(32, "0");
function fixture() {
  return {format:"BlockHarborTcpRooms/1", supported:true, recipe:"minecraft-1.21.1-vanilla-tcp-v1",
    identityPolicy:"minecraft-authentication-unchanged-v1", liveGameAcceptance:"NOT_RUN",
    runs:[{runId:id(1), profileId:id(2), slot:0, label:"Мой мир <script>", state:"open", worldSessionId:id(3), canHost:true, canJoin:false},
      {runId:id(4), profileId:id(2), slot:1, label:"Другое окно", state:"menu", worldSessionId:null, canHost:false, canJoin:true}],
    hosts:[], rooms:[{id:id(6), peerId:id(5), peerName:"Друг", label:"Чужой мир"}], connections:[]};
}
function harness() {
  let now = 0, timer = 0; const timeouts = new Map(), actions = [], notices = [], values = new Map();
  const area = {dataset:{}, querySelectorAll:()=>[], querySelector:selector => {
    if (selector === "details") return null;
    return values.get(selector) || null;
  }, innerHTML:""};
  const context = {performance:{now:()=>now}, setTimeout:(f,ms)=>{timeouts.set(++timer,{f,ms});return timer;}, clearTimeout:id=>timeouts.delete(id),
    document:{querySelector:selector=>selector==="[data-room-tcp-root]"?area:null}, navigator:{clipboard:{writeText:async value=>actions.push({copy:value})}}};
  vm.createContext(context); vm.runInContext(source,context);
  let reply = {ok:true, roomTcp:fixture(), roomExchange:{peers:[]}};
  const ui = context.RoomTcpUI;
  ui.configure({act:async(action,params)=>{actions.push({action,...JSON.parse(JSON.stringify(params))});return reply;}, notice:(...x)=>notices.push(x),
    getExchange:()=>({peers:[{id:id(5),name:"Друг",available:true}]}), schedule:()=>{}});
  return {ui,actions,notices,values,area,setTime:value=>now=value,setReply:value=>reply=value,
    accept:value=>ui.accept({roomTcp:value},ui.begin())};
}
test("TCP DTO is finite, detached and never upgrades transport to game login",()=>{
  const h=harness(), input=fixture(), value=h.ui.decode(input);
  assert.equal(value.liveGameAcceptance,"NOT_RUN"); value.runs[0].label="changed"; assert.equal(input.runs[0].label,"Мой мир <script>");
  for (const change of [x=>x.liveGameAcceptance="PASS",x=>x.recipe="all-versions",x=>x.identityPolicy="offline-forced",x=>x.port=25565,
    x=>x.runs[0].canJoin=true,x=>x.runs.push(x.runs[0]),x=>x.rooms[0].peerId="steam:76561198000000001",
    x=>x.connections.push({id:id(8),roomId:id(6),runId:id(4),label:"x",address:"8.8.8.8:80",phase:"waiting-game"}),
    x=>x.connections.push({id:id(8),roomId:id(6),runId:id(4),label:"x",address:"127.0.0.1:65536",phase:"waiting-game"}),
    x=>x.connections.push({id:id(8),roomId:id(6),runId:id(4),label:"x",address:"127.0.0.1:1234",phase:"joined"})]) {
    const invalid=fixture();change(invalid);assert.equal(h.ui.decode(invalid),null);
  }
});
test("initial panel stays collapsed and user names remain escaped",()=>{
  const h=harness();h.accept(fixture());const html=h.ui.render();
  assert.match(html,/<details class="panel room-tcp">/);assert.doesNotMatch(html,/<details[^>]* open/);
  assert.match(html,/Мой мир &lt;script&gt;/);assert.doesNotMatch(html,/<script>/);
  assert.match(html,/Приватные скины/);assert.match(html,/Правила входа Minecraft сохраняются/);assert.equal(h.actions.length,0);
});
test("host and guest selectors use shared field styling alongside the common action buttons",()=>{
  const h=harness(), data=fixture();
  data.hosts=[{id:id(7),runId:id(1),worldSessionId:id(3),label:"Мой мир",peers:[{id:id(5),name:"Друг"}]}];
  data.connections=[{id:id(8),roomId:id(6),runId:id(4),label:"Чужой мир",address:"127.0.0.1:35432",phase:"waiting-game"}];
  h.accept(data); const html=h.ui.render(), selectors=[...html.matchAll(/<select\b[^>]*>/g)].map(match=>match[0]);
  assert.equal(selectors.length,2);
  for (const control of selectors) assert.match(control,/\bclass="field"/);
  assert.match(selectors[0],/data-tcp-peer=/);assert.match(selectors[1],/data-tcp-guest=/);
  const buttons=[...html.matchAll(/<button\b[^>]*>/g)].map(match=>match[0]);
  assert.equal(buttons.length,7);
  for (const control of buttons) {assert.match(control,/\bclass="btn"/);assert.match(control,/\btype="button"/);}
  // The actual browser smoke retains >=43.5px at both viewports and in RTL;
  // native selects without this shared field class rendered at only 19px.
  assert.doesNotMatch(html,/<(?:select|button)\b[^>]*\bstyle=/);
});
test("carrier Unicode names and world labels retain their backend bounds",()=>{
  const h=harness(), value=fixture();
  value.rooms[0].peerName=" "+"😀".repeat(126)+" ";
  value.runs[0].label="😀".repeat(80);
  assert.ok(h.ui.decode(value));
  value.rooms[0].peerName+="x";
  assert.equal(h.ui.decode(value),null);
});
test("leases start with request and a slow read cannot recreate live controls",()=>{
  const h=harness(), request=h.ui.begin();h.setTime(6000);
  assert.equal(h.ui.accept({roomTcp:fixture()},request),false);assert.doesNotMatch(h.ui.render(),/data-tcp-action="grant"/);
  h.accept(fixture());assert.match(h.ui.render(),/data-tcp-action="grant"/);h.setTime(12000);
  assert.doesNotMatch(h.ui.render(),/data-tcp-action="grant"/);
});
test("an older failed/read request cannot overwrite a later accepted mutation",async()=>{
  const h=harness();h.accept(fixture());const old=h.ui.begin();
  await h.ui.handle({dataset:{tcpAction:"refresh"}});
  h.ui.invalidate(old);assert.match(h.ui.render(),/data-tcp-action="grant"/);
  assert.equal(h.ui.accept({roomTcp:null},old),false);
});
test("a current failure fences all earlier reads",()=>{
  const h=harness();h.accept(fixture());const old=h.ui.begin(), current=h.ui.begin();h.ui.invalidate(current);
  assert.equal(h.ui.accept({roomTcp:fixture()},old),false);assert.doesNotMatch(h.ui.render(),/data-tcp-action="grant"/);
});
test("grant submits only observed run/world and selected current peer",async()=>{
  const h=harness();h.accept(fixture());h.values.set('[data-tcp-peer="'+id(1)+'"]',{value:id(5)});
  await h.ui.handle({dataset:{tcpAction:"grant",tcpRun:id(1)}});
  assert.deepEqual(h.actions,[{action:"roomTcpGrant",runId:id(1),worldSessionId:id(3),peerId:id(5)}]);
  h.values.set('[data-tcp-peer="'+id(1)+'"]',{value:id(99)});await h.ui.handle({dataset:{tcpAction:"grant",tcpRun:id(1)}});
  assert.equal(h.actions.length,1);
});
test("manual guest selection never starts a process or invents a remote port",async()=>{
  const h=harness();h.accept(fixture());h.values.set('[data-tcp-guest="'+id(6)+'"]',{value:id(4)});
  await h.ui.handle({dataset:{tcpAction:"connect",tcpTarget:id(6)}});
  assert.deepEqual(h.actions,[{action:"roomTcpConnect",targetId:id(6),runId:id(4)}]);
  h.values.set('[data-tcp-guest="'+id(6)+'"]',{value:id(1)});await h.ui.handle({dataset:{tcpAction:"connect",tcpTarget:id(6)}});
  assert.equal(h.actions.length,1);
});
test("unsupported platform and stale rows cannot submit world mutations",async()=>{
  const h=harness(), data=fixture();data.supported=false;h.accept(data);
  await h.ui.handle({dataset:{tcpAction:"grant",tcpRun:id(1)}});assert.equal(h.actions.length,0);
  h.accept(fixture());h.setTime(6000);await h.ui.handle({dataset:{tcpAction:"connect",tcpTarget:id(6)}});assert.equal(h.actions.length,0);
});
test("invalid mutation acknowledgement disables actions and reports failure",async()=>{
  const h=harness();h.accept(fixture());h.setReply({ok:true,roomTcp:{...fixture(),liveGameAcceptance:"PASS"},roomExchange:{peers:[]}});
  await h.ui.handle({dataset:{tcpAction:"refresh"}});
  assert.equal(h.notices.length,1);assert.doesNotMatch(h.ui.render(),/data-tcp-action="connect"/);
});
