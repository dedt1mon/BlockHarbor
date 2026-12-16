const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const {test} = require("node:test");
const source = fs.readFileSync(path.join(__dirname, "../ui/friend-connect.js"), "utf8");
const id=n=>String(n).padStart(32,"0");
const [peerId,roomId,targetId,operationId,profileId,approvalId]=[1,2,3,4,5,6].map(id);
function setup(){
  const dto={peers:[{id:peerId,available:true,name:"Mike <img>"}],rooms:[{id:roomId,peerId,revision:1,label:"Mike's room",status:"available",owned:false}],offers:[]};
  const calls=[],notices=[],modals=[],dialog={open:false};
  const install={isConnected:true,addEventListener(key,fn){this[key]=fn;}};
  const context={window:{},document:{hidden:false},view:"friends",navigationRequest:1,roomExchangeLive:()=>true,
    hasRoomFeatures:()=>true,roomJoinValue:()=>({capability:{supported:true},joins:[]}),roomExchangeValue:()=>dto,
    roomJoinBusy:()=>false,roomExchangeBusy:()=>false,roomJoinOtherWork:()=>false,roomJoinPeerName:()=>dto.peers[0].name,
    capturedRunSnapshots:()=>[],roomExchangeId:value=>/^[a-f0-9]{32}$/.test(value),roomExchangeCount:(value,max)=>value>=0&&value<=max,
    roomExchangeFields:(v,keys)=>v&&Object.keys(v).length===keys.length&&keys.every(k=>Object.hasOwn(v,k)),
    $:q=>q==="#dialog"?dialog:q==="[data-friend-install]"?install:null,fmt:x=>x+" b",ic:()=>"",esc:x=>x.replaceAll("<","&lt;"),
    runJob:async(action,data,ui)=>{calls.push({action,data});ui.accepted?.({job:"abcde00001"});},acceptedJobGeneration:0,
    roomJoinSubmission:false,playSubmission:false,updatePlayButtons(){},roomJoinMutationVersion:0,beginRoomJoinStateRequest:()=>({}),
    bhAppText:s=>s,modal(title,html){dialog.open=true;modals.push(html);},closeDialog(){dialog.open=false;},
    notice:t=>notices.push(t),schedulePoll(){}};
  vm.createContext(context);vm.runInContext(source,context);
  const api=context.FriendConnectUI;
  return {api,dto,context,calls,notices,modals,install,
    connect:()=>api.handle({isConnected:true,dataset:{friendAction:"connect",friendId:roomId,friendPeer:peerId,revision:"1"}}),
    finish:answer=>api.finish({id:"abcde00001",kind:"friend-connect",ok:true,friendConnect:answer})};
}
const ready={targetId,roomId,revision:1,operationId,profileId};
const missing={approvalId,files:["mods/test<img>.jar"],bytes:28};
test("received room connects in one action without build picker or exchange panels",async()=>{
  const h=setup(),html=h.api.render();
  assert.match(html,/data-friend-action="connect"/);
  assert.doesNotMatch(html,/<img>|<select|Проверка состава запуска|Обмен до запуска|Внешность игровых окон|Vanilla через Steam/);
  await h.connect();await h.connect();
  assert.equal(h.calls.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(h.calls[0])),{action:"roomExchangeConnect",data:{peerId,roomId,revision:1}});
  await h.finish(ready);await h.finish(ready);
  assert.deepEqual(h.calls.map(x=>x.action),["roomExchangeConnect","roomJoinStart"]);
  assert.equal(h.modals.length,0);
});
test("only the user click approves the missing file list, and no path is reflected as markup",async()=>{
  const h=setup();
  await h.connect();await h.finish(missing);
  assert.equal(h.calls.length,1);assert.equal(h.modals.length,1);
  assert.match(h.modals[0],/Установить моды/);assert.doesNotMatch(h.modals[0],/<img>/);
  await h.install.click();await h.install.click();
  assert.equal(h.calls.length,2);assert.equal(h.calls[1].data.approvalId,approvalId);
  await h.finish(ready);assert.equal(h.calls[2].action,"roomJoinStart");
});
test("navigating away or losing the room cannot promote an old job or approval",async()=>{
  const h=setup();await h.connect();h.context.navigationRequest++;await h.finish(ready);
  assert.equal(h.calls.length,1);
  const g=setup();await g.connect();await g.finish(missing);
  g.dto.rooms[0].revision++;await g.install.click();
  assert.equal(g.calls.length,1);assert.equal(g.notices.length,1);
});
test("friends-only presence requests a host invite without launching, sending a manifest, or granting files", async () => {
  const h=setup(), token=id(8);
  h.dto.rooms=[];
  h.context.state={job:{friendWorlds:{local:[],friends:[{peerId,token,requested:false,waiting:false}]}}};
  h.context.act=async(action,data)=>h.calls.push({action,data});
  h.context.tick=async()=>{};
  assert.match(h.api.render(),/data-friend-action="ask"/);
  const ask=()=>h.api.handle({isConnected:true,dataset:{friendAction:"ask",friendId:peerId,friendToken:token}});
  await ask();
  assert.deepEqual(JSON.parse(JSON.stringify(h.calls)),[{action:"friendInviteRequest",data:{peerId,token}}]);
  h.context.state.job.friendWorlds.friends[0].waiting=true;
  assert.match(h.api.render(),/Запрос отправлен/);
  await ask();
  h.context.roomExchangeLive=()=>false;
  assert.doesNotMatch(h.api.render(),/data-friend-action="ask"/);
  await ask();
  assert.equal(h.calls.length,1);
});
test("only an open world with a ready bridge can be invited to, the wrong mode gets a hint",()=>{
  const h=setup(), run={runId:id(9),snapshotId:"a".repeat(64)};
  h.dto.rooms=[];
  h.context.capturedRunSnapshots=()=>[run];
  h.context.runWorldObservationState=()=>"open";
  const status={runId:run.runId,reason:"open-lan-required"};
  h.context.state={job:{localGameRunning:true,friendWorlds:{local:[status],friends:[
    {peerId,token:null,requested:true,waiting:false}]}}};
  assert.match(h.api.render(),/Друзья Steam/);
  assert.doesNotMatch(h.api.render(),/data-friend-action="invite"/);
  status.reason="ready";
  assert.match(h.api.render(),/Просит приглашение/);
  assert.match(h.api.render(),/data-friend-action="invite"/);
});
test("a guest with an open client is not offered an unsafe second launch", async()=>{
  const h=setup();
  h.context.state={job:{localGameRunning:true}};
  assert.match(h.api.render(),/сохрани мир и закрой/);
  await h.connect();
  assert.equal(h.calls.length,0);
});
test("a confirmed guest sees the current join until the game closes",()=>{
  const h=setup();
  h.context.state={job:{localGameRunning:true,friendWorlds:{local:[{reason:"open-lan-required"}],friends:[]}}};
  h.context.roomJoinTerminal=new Set(["joined","failed"]);
  h.context.roomJoinValue=()=>({capability:{supported:true},joins:[{roomId,phase:"joined",label:"Mike"}]});
  h.context.roomJoinPhaseText=()=>"Вход в мир подтверждён";
  assert.match(h.api.render(),/Вход в мир подтверждён/);
  assert.doesNotMatch(h.api.render(),/data-friend-action="connect"|Открой мир|закрой её/);
  h.context.state.job.localGameRunning=false;
  assert.match(h.api.render(),/data-friend-action="connect"/);
  assert.doesNotMatch(h.api.render(),/Вход в мир подтверждён/);
});
