const {test} = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
function fixture() {
  let now=0;
  let requests=0;
  const context = {
    Date: {now:()=>now}, document:{documentElement:{lang:"ru"}},
    state:{contents:{mods:[]}},
    api:async()=>({hits:[++requests]})
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../ui/catalog.js"),"utf8"),context);
  return {...context,advance(){now+=90001;},count(){return requests;}};
}
test("cached catalog shares read traffic only for matching live inputs",async()=>{
  const f=fixture(),profile={loader:"fabric",version:"1.21.1"};
  const read=(query="id=a&kind=mods")=>f.addonPage(profile,"mods",query);
  const a=read(),b=read();
  assert.equal(await a,await b);
  assert.equal(await read(),await a);
  assert.equal(f.count(),1);
  f.advance();
  await read();
  await read("id=b&kind=mods");
  f.state.contents.mods.push({name:"x.jar",size:5});
  await read();
  f.document.documentElement.lang="en";
  await read();
  profile.loader="neoforge";
  await read();
  await read("id=a&kind=mods&filters=changed");
  assert.equal(f.count(),7);
});
test("no partial, failed or aborted page is reused",async()=>{
  const f=fixture(),read=f.readBrowsePage;
  let attempts=0;
  await assert.rejects(read("key",async()=>{throw Error("Offline");}));
  for(const sample of [{hits:[],partial:true},{hits:[],primaryUnavailable:true}]) {
    assert.equal(await read("key",async()=>{attempts++;return sample;}),sample);
  }
  const controller=new AbortController();
  const first=read("key",async()=>{attempts++;return {hits:[1]};},controller.signal);
  controller.abort();
  const second=read("key",async()=>{attempts++;return {hits:[2]};});
  assert.notEqual(await first,await second);
  assert.equal(await read("key",()=>assert.fail()),await second);
  assert.equal(attempts,4);
});
