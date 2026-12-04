// Run with Node 22.13+ and Python 3. No npm packages or cloud credentials required.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { readFileSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import worker from './worker.mjs';

const root = fileURLToPath(new URL('../', import.meta.url));
// Exercise the deployment migration journal, not a separate hard-coded list:
// an unregistered migration must fail the same API contract here as in Sites.
const journal = JSON.parse(readFileSync(new URL('drizzle/meta/_journal.json', import.meta.url), 'utf8'));
const migrations = journal.entries.map(entry =>
  readFileSync(new URL('drizzle/'+entry.tag+'.sql', import.meta.url), 'utf8')
    .replaceAll('--> statement-breakpoint', ''));
const sha = value => createHash('sha256').update(value).digest('hex');
const partSize = 8 * 1024 ** 2;
const buildName = 'Моя сборка';
const metadata = bytes => ({
  name: buildName, category: 'adventure', minecraft: '1.20.1', loader: 'fabric', size: bytes.length, sha256: sha(bytes),
  buildKey: 'b'.repeat(64),
});

if (!crypto.DigestStream) {
  crypto.DigestStream = class extends WritableStream {
    constructor() {
      const hash = createHash('sha256');
      let done;
      const result = new Promise(resolve => { done = resolve; });
      super({write: chunk => { hash.update(chunk); }, close: () => done(hash.digest())});
      this.digest = result;
    }
  };
}

// Use the production exporter so archive changes exercise the server contract.
function exportBuild(large = false) {
  const python = `
import sys, tempfile, zipfile
from io import BytesIO
from pathlib import Path
from launcher.store import Store
from launcher.build_archive import export_build
with tempfile.TemporaryDirectory() as temp:
    store = Store(Path(temp))
    pid = store.create('Local', '1.20.1', 'fabric')
    folder = store.folder(pid)
    with zipfile.ZipFile(folder/'mods'/'Зимний мод.jar.disabled', 'w') as mod:
        mod.writestr('fabric.mod.json', '{"id":"test"}')
    with zipfile.ZipFile(folder/'resourcepacks'/'Ресурсы.zip', 'w') as pack:
        pack.writestr('pack.mcmeta', '{}')
        if sys.argv[1] == 'large':
            pack.writestr('assets/test/data.bin', b'x'*(8*1024**2))
    stream = BytesIO()
    export_build(store, pid, stream, catalog_name=sys.argv[2])
    sys.stdout.buffer.write(stream.read())
`;
  return execFileSync(process.env.PYTHON || 'python3', ['-c', python, large ? 'large' : 'small', buildName],
    {cwd: root, maxBuffer: 12 * 1024 ** 2});
}
const small = exportBuild();

class D1Fixture {
  constructor() {
    this.db = new DatabaseSync(':memory:');
    this.db.exec('PRAGMA foreign_keys = ON');
    for(const migration of migrations) this.db.exec(migration);
  }
  prepare(sql) {
    const statement = this.db.prepare(sql);
    const bound = (args = []) => ({
      bind: (...values) => bound(values),
      first: async () => statement.get(...args),
      all: async () => ({results: statement.all(...args)}),
      run: async () => ({meta:{changes: statement.run(...args).changes}}),
      execute: () => (statement.columns().length ? {results:statement.all(...args)} : {meta:statement.run(...args)}),
    });
    return bound();
  }
  async batch(statements) {
    this.db.exec('BEGIN');
    try {
      const result = statements.map(statement => statement.execute());
      this.db.exec('COMMIT');
      return result;
    } catch(error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
  }
}

class R2Fixture {
  objects = new Map();
  uploads = new Map();
  async createMultipartUpload(key) {
    const id = crypto.randomUUID();
    this.uploads.set(id, new Map());
    return this.resumeMultipartUpload(key,id);
  }
  resumeMultipartUpload(key,uploadId) {
    return {
      uploadId,
      uploadPart: async (number,buffer) => {
        const bytes = Buffer.from(buffer), etag = sha(bytes);
        this.uploads.get(uploadId).set(number,{bytes, etag});
        return {partNumber:number, etag};
      },
      complete: async parts => {
        const stored = this.uploads.get(uploadId);
        if (!stored) throw Error('Upload already closed');
        const buffers = parts.map(({partNumber,etag}) => {
          const part = stored.get(partNumber);
          assert.equal(part.etag, etag);
          return part.bytes;
        });
        this.objects.set(key,Buffer.concat(buffers));
        this.uploads.delete(uploadId);
      },
      abort: async () => this.uploads.delete(uploadId),
    };
  }
  async get(key, options) {
    const object = this.objects.get(key);
    if (!object) return null;
    const range = options?.range;
    const data = range ? object.subarray(range.offset, range.offset+range.length) : object;
    const response = new Response(data);
    return {size:object.length, body:response.body, arrayBuffer:() => response.arrayBuffer()};
  }
  async head(key) { return this.objects.has(key) ? {size:this.objects.get(key).length} : null; }
  async delete(key) { this.objects.delete(key); }
}
function registry(t) {
  const env = {DB:new D1Fixture(), BUCKET:new R2Fixture(),
    RATE_SALT:'integration-test-only-long-random-test-salt-2026'};
  t.after(() => env.DB.db.close());
  const call = (method, path, body, token, {ip='203.0.113.10', headers:extraHeaders={}}={}) => {
    const headers = {'CF-Connecting-IP':ip,...extraHeaders};
    if (body) headers['Content-Length'] = String(body.length);
    if (token) headers.Authorization = 'Bearer '+token;
    return worker.fetch(new Request('https://catalog.test/v1/'+path,{method, body, headers}),env);
  };
  const begin = (data, opts) => call('POST','uploads',Buffer.from(JSON.stringify(data)),undefined,opts);
  async function open(data) {
    const response = await begin(data);
    assert.equal(response.status,201);
    const {upload,token} = await response.json();
    return {
      put:(n,body) => call('PUT',`uploads/${upload}/parts/${n}`,body,token),
      finish:() => call('POST',`uploads/${upload}/complete`,undefined,token),
      remove:id => call('DELETE','builds/'+id,undefined,token),
      events:id => call('GET',`publications/${id}/events`,undefined,token),
      acknowledge:id => call('DELETE',`publications/${id}/events`,undefined,token),
    };
  }
  return {env,call,begin,open};
}

test('multipart export, retries, concurrent completion, search, archive, and owner withdrawal',async t => {
  const api = registry(t), archive = exportBuild(true), upload = await api.open(metadata(archive));
  const first = archive.subarray(0,partSize), last = archive.subarray(partSize);
  assert.equal((await upload.put(2,last)).status,200);
  assert.equal((await upload.finish()).status,409);
  assert.equal((await upload.put(1,first)).status,200);
  assert.equal((await upload.put(1,first)).status,200);
  const results = await Promise.all([upload.finish(),upload.finish()]);
  for (const response of results) assert.equal(response.status,200);
  const listing = await results[0].json();
  assert.deepEqual(await results[1].json(),listing);
  assert.deepEqual(await (await upload.finish()).json(), listing);
  const page=await (await api.call('GET','builds?q='+encodeURIComponent('СБОР')+'&loader=fabric')).json();
  assert.deepEqual(page.hits,[listing]);
  assert.deepEqual(await (await api.call('GET','builds/'+listing.id)).json(),listing);
  const file=await api.call('GET','builds/'+listing.id+'/archive');
  assert.equal(file.status,200);
  assert.equal(sha(new Uint8Array(await file.arrayBuffer())),sha(archive));
  assert.equal((await api.call('DELETE','builds/'+listing.id)).status,403);
  assert.equal((await upload.remove(listing.id)).status,200);
  assert.equal((await upload.remove(listing.id)).status,404);
  assert.equal((await api.call('GET','builds/'+listing.id+'/archive')).status,404);
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM parts').get().n,0);
});

test('invalid public metadata, incomplete ZIP and checksum failure never become searchable',async t => {
  const api = registry(t);
  const mismatch = await api.open({...metadata(small),name:'Другая сборка'});
  assert.equal((await mismatch.put(1,small)).status,400);
  for (const [bytes,digest] of [[small.subarray(0,-22),sha(small.subarray(0,-22))],[small,'0'.repeat(64)]]) {
    const upload = await api.open({...metadata(bytes),sha256:digest});
    assert.equal((await upload.put(1,bytes)).status,200);
    assert.equal((await upload.finish()).status,422);
    assert.equal(api.env.BUCKET.objects.size,0);
  }
  assert.equal((await (await api.call('GET','builds')).json()).total,0);
});

test('search never waits for expired archive cleanup and exact codes ignore browsing filters',async t => {
  const api=registry(t), first=await api.open(metadata(small));
  await first.put(1,small);
  const expired=await (await first.finish()).json();
  const second=await api.open(metadata(small));
  await second.put(1,small);
  const visible=await (await second.finish()).json();
  api.env.DB.db.prepare('UPDATE builds SET created=0 WHERE id=?').run(expired.id);
  let deletions=0;
  api.env.BUCKET.delete=async()=>{deletions++; throw Error('Storage cleanup is unavailable');};
  const response=await api.call('GET','builds?q='+visible.id.toLowerCase()+'&version=1.21.1&loader=neoforge&category=magic&offset=20');
  assert.equal(response.status,200);
  const page=await response.json();
  assert.deepEqual(page.hits,[visible]);
  assert.equal(page.offset,0);
  assert.equal(deletions,0);
  assert.deepEqual((await (await api.call('GET','builds')).json()).hits,[visible]);
  assert.equal(deletions,0);
  assert.equal((await api.call('GET','builds/'+expired.id)).status,404);
  api.env.BUCKET.objects.delete(`builds/${visible.id}.zip`);
  assert.equal((await api.call('GET','builds/'+visible.id)).status,503);
});

test('public catalog search binds injection-shaped text and filters as literal values',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const visible=await (await upload.finish()).json();
  for(const field of ['q','category','version','loader']) {
    for(const payload of ["' OR 1=1 --", "'; DROP TABLE builds; --", '<img src=x onerror=alert(1)>']) {
      const response=await api.call('GET','builds?'+new URLSearchParams({[field]:payload}));
      assert.equal(response.status,200);
      assert.match(response.headers.get('Content-Type'),/^application\/json/);
      assert.equal(response.headers.get('X-Content-Type-Options'),'nosniff');
      assert.equal((await response.json()).total,0);
      assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,1);
    }
  }
  assert.equal((await api.call('GET','builds?offset='+encodeURIComponent('0; DROP TABLE builds; --'))).status,400);
  assert.deepEqual((await (await api.call('GET','builds')).json()).hits,[visible]);
});

test('expired incomplete uploads are pruned and reservations obey storage budget',async t => {
  const api = registry(t);
  const upload = await api.open(metadata(small));
  assert.equal((await upload.put(1,small)).status,200);
  api.env.CATALOG_STORAGE_LIMIT=small.length;
  assert.equal((await api.begin(metadata(small))).status,429);
  assert.equal(api.env.BUCKET.uploads.size,1);
  api.env.DB.db.exec('UPDATE builds SET created=0');
  assert.equal((await upload.finish()).status,410);
  assert.equal((await api.begin(metadata(small))).status,201);
  assert.equal(api.env.BUCKET.uploads.size,1);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM parts').get().n,0);
});

test('directory packs, ZIP64 local headers and opt-in configuration files', async t => {
  const api = registry(t);
  function fixture(configMode, includeMarker) {
    const py = `
import io,json,sys,zipfile
stream=io.BytesIO()
meta=dict(name=sys.argv[1],minecraft="1.20.1",loader="fabric",format="BlockHarbor",formatVersion=1,worlds=False,publicConfigs=(sys.argv[2]=="opt-in"))
with zipfile.ZipFile(stream,"w") as z:
    with z.open("blockharbor.json","w",force_zip64=True) as m:
        m.write(json.dumps(meta,ensure_ascii=False).encode())
    z.writestr("shaderpacks/Custom/shaders/main.vsh","test")
    z.writestr("resourcepacks/Краски/","")
    if sys.argv[3]=="yes":
        z.writestr("resourcepacks/Краски/pack.mcmeta","{}")
    z.writestr("resourcepacks/Краски/assets/test/lang/ru_ru.json","{}")
    z.writestr("defaultconfigs/visuals.toml","particles=true")
sys.stdout.buffer.write(stream.getvalue())
`;
    return execFileSync(process.env.PYTHON || 'python3',['-c',py,buildName,configMode,includeMarker ? 'yes' : 'no']);
  }
  for (const [mode,marker,expected] of [['opt-in',true,200],['off',true,422],['opt-in',false,422]]) {
    const bytes=fixture(mode,marker), upload=await api.open(metadata(bytes));
    assert.equal((await upload.put(1,bytes)).status,200);
    assert.equal((await upload.finish()).status,expected);
  }
});

test('completion resumes from a previously completed R2 object and withdrawal wins a concurrent check',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  assert.equal((await upload.put(1,small)).status,200);
  const row=api.env.DB.db.prepare('SELECT * FROM builds').get();
  const parts=api.env.DB.db.prepare('SELECT number AS partNumber,etag FROM parts ORDER BY number').all();
  await api.env.BUCKET.resumeMultipartUpload('builds/'+row.id+'.zip',row.multipart).complete(parts);
  const get=api.env.BUCKET.get.bind(api.env.BUCKET);
  const reached=Promise.withResolvers(), resume=Promise.withResolvers();
  api.env.BUCKET.get=async (key,opts) => {
    const object=await get(key,opts);
    if(opts?.range) { reached.resolve(); await resume.promise; }
    return object;
  };
  const completing=upload.finish();
  await reached.promise;
  assert.equal((await upload.remove(row.id)).status,200);
  resume.resolve();
  assert.equal((await completing).status,410);
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal((await (await api.call('GET','builds')).json()).total,0);
});


test('public snapshot expires exactly one hour after completion and replay cannot renew it',async t => {
  const api=registry(t), author=await api.open(metadata(small));
  assert.equal((await author.put(1,small)).status,200);
  const first=await (await author.finish()).json();
  const row=api.env.DB.db.prepare('SELECT created,state FROM builds WHERE id=?').get(first.id);
  assert.equal(row.state,'ready');
  assert.equal(first.expiresAt,row.created+3600);
  assert.deepEqual(await (await author.finish()).json(),first);
  const page=await (await api.call('GET','builds')).json();
  assert.deepEqual(page.hits,[first]);
  const fetched=await api.call('GET','builds/'+first.id+'/archive');
  assert.equal(fetched.status,200);
  assert.equal(sha(new Uint8Array(await fetched.arrayBuffer())),sha(small));
  api.env.DB.db.prepare("UPDATE builds SET created=created-3600 WHERE id=?").run(first.id);
  assert.equal((await author.finish()).status,410);
  assert.equal((await api.call('GET','builds/'+first.id)).status,404);
  assert.equal((await api.call('GET','builds/'+first.id+'/archive')).status,404);
  const expiredPage=await (await api.call('GET','builds')).json();
  assert.equal(expiredPage.total,0);
  assert.deepEqual(expiredPage.hits,[]);
  // Reads enforce the deadline without waiting for physical R2 deletion.
  assert.equal(api.env.BUCKET.objects.size,1);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,1);
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,0);
});

test('scheduled janitor deletes expired R2 objects without catalog traffic',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const listing=await (await upload.finish()).json();
  api.env.DB.db.exec("UPDATE builds SET created=0 WHERE state='ready'");
  assert.equal(api.env.BUCKET.objects.size,1);
  await worker.scheduled({cron:'*/5 * * * *'},api.env,{waitUntil(){}});
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,0);
  assert.equal((await api.call('GET','builds/'+listing.id)).status,404);
});

test('expired publications free space before next upload reservation',async t => {
  const api=registry(t), author=await api.open(metadata(small));
  await author.put(1,small);
  await author.finish();
  api.env.CATALOG_STORAGE_LIMIT=small.length;
  assert.equal((await api.begin(metadata(small))).status,429);
  api.env.DB.db.exec("UPDATE builds SET created=0 WHERE state='ready'");
  assert.equal((await api.begin(metadata(small))).status,201);
  assert.equal(api.env.BUCKET.objects.size,0);
});



test('256 MiB cap, storage reserve, and per-network active-slot limit',async t => {
  const api=registry(t);
  const big=await api.begin({...metadata(small),size:256*1024*1024+1});
  assert.equal(big.status,413);
  assert.match((await big.json()).error,/256 МиБ/);
  const allowed=await api.begin({...metadata(small),size:256*1024*1024});
  assert.equal(allowed.status,201); // metadata only; no large file allocated
  const reserve=await api.begin(metadata(small));
  assert.equal(reserve.status,201);
  const third=await api.begin(metadata(small));
  assert.equal(third.status,201);
  const fourth=await api.begin({...metadata(small),buildKey:'c'.repeat(64),sha256:'d'.repeat(64)});
  assert.equal(fourth.status,429);
  assert.match((await fourth.json()).error,/3 активных/);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,3);
  const otherNetwork=await api.begin(metadata(small),{ip:'198.51.100.44'});
  assert.equal(otherNetwork.status,201);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,4);
  assert.equal(api.env.DB.db.prepare('SELECT length(subject) AS n FROM publication_rate LIMIT 1').get().n,64);
  const raw=api.env.DB.db.prepare('SELECT subject FROM publication_rate LIMIT 1').get().subject;
  assert.ok(!raw.includes('203.0.113.10'));
});

test('three attempts then one each 300 seconds, including boundary, withdrawals and long idle',async t => {
  let moment=2000000000;
  t.mock.method(Date,'now',()=>moment*1000);
  const api=registry(t);
  async function publishAndWithdraw() {
    const owner=await api.open(metadata(small));
    assert.equal((await owner.put(1,small)).status,200);
    const listing=await (await owner.finish()).json();
    assert.equal((await owner.remove(listing.id)).status,200);
  }
  for(let i=0;i<3;i++) await publishAndWithdraw();
  const fourth=await api.begin(metadata(small));
  assert.equal(fourth.status,429);
  const info=await fourth.json();
  assert.equal(info.code,'PUBLISH_RATE_BAN');
  assert.equal(info.retryAfterSeconds,300);
  assert.equal(info.blockedUntil,moment+300);
  assert.equal(fourth.headers.get('Retry-After'),'300');
  assert.deepEqual(api.env.DB.db.prepare('SELECT attempts,next_allowed FROM publication_rate').all()
    .map(row=>({...row})),[{attempts:3,next_allowed:moment+300},{attempts:3,next_allowed:moment+300}]);
  moment+=299;
  const again=await (await api.begin(metadata(small))).json();
  assert.equal(again.blockedUntil,info.blockedUntil); // rejected retries never move the boundary
  assert.equal(again.retryAfterSeconds,1);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,0);
  assert.equal(api.env.BUCKET.uploads.size,0);
  moment++;
  await publishAndWithdraw();
  assert.equal((await api.begin(metadata(small))).status,429);
  moment+=86400;
  await worker.scheduled({},api.env,{});
  await publishAndWithdraw();
  assert.equal((await api.begin(metadata(small))).status,429); // idle time cannot refill three tokens
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_rate').get().n,2);
});

test('concurrent publication bursts remain atomic even with many simultaneous clients',async t => {
  const api=registry(t);
  const results=await Promise.all(Array.from({length:16},()=>api.begin(metadata(small))));
  assert.equal(results.filter(x=>x.status===201).length,3);
  const blocked=await Promise.all(results.map(async x=>x.status===429?await x.json():{}));
  assert.ok(blocked.some(x=>x.code==='PUBLISH_RATE_BAN'));
  assert.deepEqual(api.env.DB.db.prepare('SELECT attempts FROM publication_rate').all().map(row=>row.attempts),[3,3]);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,3);
});

test('same archive cannot reset its quota with another build key, and edited profile keeps its quota',async t => {
  const api=registry(t);
  for(let i=0;i<3;i++) assert.equal((await api.begin(metadata(small))).status,201);
  const sameBytes={...metadata(small),buildKey:'c'.repeat(64)};
  const renamed={...metadata(small),name:'Новое имя',sha256:'d'.repeat(64)};
  for(const data of [sameBytes,renamed]) {
    const response=await api.begin(data);
    assert.equal(response.status,429);
    assert.equal((await response.json()).code,'PUBLISH_RATE_BAN');
  }
  // Rejection must not leave half of a two-key reservation behind.
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_rate').get().n,2);
  api.env.DB.db.exec("UPDATE builds SET created=0");
  const otherBuild=await api.begin({...sameBytes,sha256:'d'.repeat(64)});
  assert.equal(otherBuild.status,201);
  assert.equal((await api.begin(metadata(small),{ip:'198.51.100.44'})).status,201);
  const restarted=(await import('./worker.mjs?rate-restart='+crypto.randomUUID())).default;
  const body=Buffer.from(JSON.stringify(metadata(small)));
  const retry=await restarted.fetch(new Request('https://catalog.test/v1/uploads',{
    method:'POST',body,headers:{'CF-Connecting-IP':'203.0.113.10','Content-Length':String(body.length)}}),api.env);
  assert.equal(retry.status,429);
  assert.equal((await retry.json()).code,'PUBLISH_RATE_BAN');
});

test('missing edge identity or secret fails closed only for publishing',async t => {
  const api=registry(t);
  api.env.RATE_SALT='';
  assert.equal((await api.begin(metadata(small))).status,503);
  assert.equal((await api.call('GET','builds')).status,200);
  api.env.RATE_SALT='integration-test-only-long-random-test-salt-2026';
  const body=Buffer.from(JSON.stringify(metadata(small)));
  const withoutIp=await worker.fetch(new Request('https://catalog.test/v1/uploads',{
    method:'POST',body,headers:{'Content-Length':String(body.length)}}),api.env);
  assert.equal(withoutIp.status,403);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_rate').get().n,0);
});

test('a stable build key is required before any reservation or quota is created',async t => {
  const api=registry(t);
  for(const buildKey of [undefined,'',123,'../profile','A'.repeat(64),'a'.repeat(65)]) {
    assert.equal((await api.begin({...metadata(small),buildKey})).status,400);
  }
  assert.equal(api.env.BUCKET.uploads.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_rate').get().n,0);
});


test('cooldown does not revoke verified builds or abort recoverable uploads',async t => {
  const api=registry(t), owner=await api.open(metadata(small));
  await owner.put(1,small);
  const published=await (await owner.finish()).json();
  const pending=await api.open(metadata(small));
  await api.begin(metadata(small));
  const blocked=await api.begin(metadata(small));
  assert.equal((await blocked.json()).code,'PUBLISH_RATE_BAN');
  const remaining=await (await api.call('GET','builds')).json();
  assert.equal(remaining.total,1);
  assert.equal(remaining.hits[0].id,published.id);
  assert.equal(api.env.BUCKET.objects.size,1);
  assert.equal(api.env.BUCKET.uploads.size,2);
  assert.equal((await api.call('GET','builds/'+published.id+'/archive')).status,200);
  assert.equal((await pending.put(1,small)).status,200);
  assert.equal((await pending.finish()).status,200);
});

test('unfinished uploads expire after 30 minutes and release their reservation',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  const row=api.env.DB.db.prepare('SELECT id FROM builds').get();
  assert.equal(api.env.BUCKET.uploads.size,1);
  api.env.DB.db.exec("UPDATE builds SET created=created-1801 WHERE state='uploading'");
  assert.equal((await upload.put(1,small)).status,410);
  assert.equal((await upload.finish()).status,410);
  assert.equal((await api.call('GET','builds/'+row.id)).status,404);
  assert.equal((await api.call('GET','builds/'+row.id+'/archive')).status,404);
  const page=await (await api.call('GET','builds')).json();
  assert.equal(page.total,0);
  assert.deepEqual(page.hits,[]);
  // Expired reservations remain hidden until the independent janitor runs.
  assert.equal(api.env.BUCKET.uploads.size,1);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,1);
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.uploads.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM builds').get().n,0);
});


test('capabilities endpoint advertises effective one-hour and anti-spam constraints',async t => {
  const api=registry(t);
  const response=await api.call('GET','capabilities');
  assert.equal(response.status,200);
  const policy=await response.json();
  assert.deepEqual(policy, {
    publicRetentionSeconds:3600,
    manifestFormat:1,
    ownerNotificationFormat:1,
    publishLimits:{
      maxArchiveBytes:256*1024*1024, maxActive:3,
      burstAttempts:3, cooldownSeconds:300,rateScope:'publisher-build',stableBuildKeyRequired:true,
    },
  });
  // Policy discovery is read-only and cannot consume any publisher quotas.
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_rate').get().n,0);
});

test('capabilities do not report an unconfigured publisher as operational',async t => {
  const api=registry(t);
  api.env.RATE_SALT='';
  assert.equal((await api.call('GET','capabilities')).status,503);
  assert.equal((await api.call('GET','builds')).status,200);
  api.env.RATE_SALT='integration-test-only-long-random-test-salt-2026';
  api.env.DB.db.exec('DROP TABLE publication_rate');
  assert.equal((await api.call('GET','capabilities')).status,503);
  assert.equal((await api.call('GET','builds')).status,200);
});

test('owner expiry receipt survives restart and is removed only by authenticated acknowledgement',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const listing=await (await upload.finish()).json();
  assert.deepEqual(await (await upload.events(listing.id)).json(),{events:[]});
  api.env.DB.db.prepare("UPDATE builds SET created=created-3600 WHERE id=?").run(listing.id);
  const restarted=(await import('./worker.mjs?restart='+crypto.randomUUID())).default;
  await restarted.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,0);
  const expired=api.env.DB.db.prepare('SELECT * FROM publication_events WHERE id=?').get(listing.id);
  assert.equal(expired.expired_at,listing.expiresAt-3600);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM builds').get().n,0);
  assert.equal((await api.call('GET',`publications/${listing.id}/events`)).status,403);
  assert.equal((await api.call('DELETE',`publications/${listing.id}/events`,undefined,'f'.repeat(64))).status,403);
  const first=await (await upload.events(listing.id)).json();
  assert.equal(first.events.length,1);
  assert.equal(first.events[0].id,'publication-expired:'+listing.id);
  assert.deepEqual(await (await upload.events(listing.id)).json(),first);
  assert.equal((await upload.acknowledge(listing.id)).status,200);
  assert.equal((await upload.events(listing.id)).status,404);
});

test('failed object deletion retries durably and does not starve another expired publication',async t => {
  const api=registry(t), uploads=[];
  for(let n=0;n<2;n++) {
    const upload=await api.open(metadata(small));
    await upload.put(1,small);
    uploads.push({upload,listing:await (await upload.finish()).json()});
  }
  api.env.DB.db.exec("UPDATE builds SET created=0 WHERE state='ready'");
  const failed=uploads[0].listing.id;
  const original=api.env.BUCKET.delete.bind(api.env.BUCKET);
  api.env.BUCKET.delete=async key => {
    if(key===`builds/${failed}.zip`) throw new Error('Injected transient storage error');
    await original(key);
  };
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,1);
  const pending=api.env.DB.db.prepare('SELECT * FROM builds WHERE id=?').get(failed);
  assert.equal(pending.state,'removing');
  assert.equal(pending.expired_at,3600);
  assert.equal(pending.cleanup_attempts,1);
  assert.ok(pending.cleanup_after>Math.floor(Date.now()/1000));
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM publication_events').get().n,1);
  assert.equal((await api.call('GET','builds/'+failed+'/archive')).status,404);
  api.env.BUCKET.delete=original;
  api.env.DB.db.exec('UPDATE builds SET cleanup_after=0');
  const restarted=(await import('./worker.mjs?retry='+crypto.randomUUID())).default;
  await restarted.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM builds').get().n,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM parts').get().n,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM publication_events').get().n,2);
});

test('a late multipart completion cannot resurrect a withdrawn archive',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const row=api.env.DB.db.prepare('SELECT * FROM builds').get();
  const resume=api.env.BUCKET.resumeMultipartUpload.bind(api.env.BUCKET);
  const reached=Promise.withResolvers(), proceed=Promise.withResolvers();
  api.env.BUCKET.resumeMultipartUpload=(key,id) => {
    const multipart=resume(key,id);
    return {...multipart,complete:async parts => {
      reached.resolve();
      await proceed.promise;
      // Simulate a delayed acknowledgement/write after withdrawal. The final
      // state check must clean this object even if a storage adapter permits it.
      api.env.BUCKET.objects.set(key,Buffer.from(small));
      api.env.BUCKET.uploads.delete(id);
    }};
  };
  const finishing=upload.finish();
  await reached.promise;
  assert.equal((await upload.remove(row.id)).status,200);
  proceed.resolve();
  assert.equal((await finishing).status,410);
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM builds').get().n,0);
});

test('logical expiry is enforced on the second even when physical cleanup is deferred',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const listing=await (await upload.finish()).json();
  const original=Date.now;
  t.after(()=>{Date.now=original;});
  Date.now=()=>listing.expiresAt*1000-1;
  assert.equal((await api.call('GET','builds/'+listing.id)).status,200);
  Date.now=()=>listing.expiresAt*1000;
  assert.equal((await api.call('GET','builds/'+listing.id)).status,404);
  assert.equal((await api.call('GET','builds/'+listing.id+'/archive')).status,404);
  assert.equal(api.env.BUCKET.objects.size,1);
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,0);
});

test('new notification capability is not advertised before its migration',async t => {
  const api=registry(t);
  api.env.DB.db.exec('DROP TABLE publication_events');
  assert.equal((await api.call('GET','capabilities')).status,503);
});

test('concurrent janitors cannot recreate an owner receipt after its acknowledgement',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const listing=await (await upload.finish()).json();
  api.env.DB.db.exec("UPDATE builds SET created=0 WHERE state='ready'");
  const reached=Promise.withResolvers(), proceed=Promise.withResolvers();
  const remove=api.env.BUCKET.delete.bind(api.env.BUCKET);
  let calls=0;
  api.env.BUCKET.delete=async key => {
    if(++calls===1) { reached.resolve(); await proceed.promise; }
    await remove(key);
  };
  const first=worker.scheduled({},api.env,{});
  await reached.promise;
  await worker.scheduled({},api.env,{});
  assert.equal((await upload.acknowledge(listing.id)).status,200);
  proceed.resolve();
  await first;
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM publication_events').get().n,0);
});

test('scheduled cleanup has a bounded per-invocation budget and drains the remainder on restart',async t => {
  const api=registry(t);
  const insert=api.env.DB.db.prepare("INSERT INTO builds(id,upload,owner_hash,multipart,state,name,search_name,category,minecraft,loader,size,sha256,created,publisher) VALUES(?,?,?,?,'ready','Test','test','adventure','1.20.1','fabric',?,?,0,'test')");
  for(let n=0;n<150;n++) {
    const id='BH-'+n.toString(16).padStart(12,'0').toUpperCase();
    insert.run(id,n.toString(16).padStart(32,'0'),'b'.repeat(64),'completed',small.length,sha(small));
    api.env.BUCKET.objects.set(`builds/${id}.zip`,small);
  }
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,22);
  await worker.scheduled({},api.env,{});
  assert.equal(api.env.BUCKET.objects.size,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM builds').get().n,0);
  assert.equal(api.env.DB.db.prepare('SELECT COUNT(*) AS n FROM publication_events').get().n,150);
});

test('public scheduler endpoint is bounded, throttled across restart and cannot delete active publications',async t => {
  let moment=2000000000;
  t.mock.method(Date,'now',()=>moment*1000);
  const api=registry(t), owner=await api.open(metadata(small));
  await owner.put(1,small);
  const active=await (await owner.finish()).json();
  await api.open(metadata(small)); // a fresh unfinished upload must also survive
  const insert=api.env.DB.db.prepare("INSERT INTO builds(id,upload,owner_hash,multipart,state,name,search_name,category,minecraft,loader,size,sha256,created,publisher) VALUES(?,?,?,?,'ready','Test','test','adventure','1.20.1','fabric',?,?,0,'test')");
  for(let n=0;n<20;n++) {
    const id='BH-'+n.toString(16).padStart(12,'0').toUpperCase();
    insert.run(id,n.toString(16).padStart(32,'0'),'b'.repeat(64),'completed',small.length,sha(small));
    api.env.BUCKET.objects.set(`builds/${id}.zip`,small);
  }
  const endpoint='https://catalog.test/v1/maintenance/prune';
  for(const request of [
    new Request(endpoint+'?id='+active.id,{method:'POST'}),
    new Request(endpoint,{method:'POST',body:JSON.stringify({id:active.id}),headers:{'Content-Length':'30'}}),
  ]) assert.equal((await worker.fetch(request,api.env)).status,400);
  assert.equal((await worker.fetch(new Request(endpoint),api.env)).status,404);
  assert.equal(api.env.BUCKET.objects.size,21);
  api.env.RATE_SALT=''; // an external scheduler needs neither publisher nor admin credentials
  const responses=await Promise.all(Array.from({length:8},()=>worker.fetch(new Request(endpoint,{method:'POST'}),api.env)));
  for(const response of responses) assert.equal(response.status,200);
  const stats=await Promise.all(responses.map(response=>response.json()));
  assert.equal(stats.reduce((sum,row)=>sum+row.checked,0),16);
  assert.equal(stats.filter(row=>row.throttled).length,7);
  assert.equal(api.env.BUCKET.objects.size,5);
  assert.equal(api.env.BUCKET.uploads.size,1);
  const restarted=(await import('./worker.mjs?prune-restart='+crypto.randomUUID())).default;
  assert.equal((await (await restarted.fetch(new Request(endpoint,{method:'POST'}),api.env)).json()).throttled,true);
  moment+=5;
  const remainder=await (await restarted.fetch(new Request(endpoint,{method:'POST'}),api.env)).json();
  assert.equal(remainder.checked,4);
  assert.equal(api.env.BUCKET.objects.size,1);
  assert.equal((await api.call('GET','builds/'+active.id+'/archive')).status,200);
  assert.equal(api.env.BUCKET.uploads.size,1);
  moment+=5;
  const empty=await restarted.fetch(new Request(endpoint,{method:'POST',headers:{'Content-Length':'0'}}),api.env);
  assert.equal(empty.status,200);
  assert.equal((await empty.json()).checked,0);
  assert.equal(api.env.DB.db.prepare('SELECT count(*) AS n FROM publication_events').get().n,20);
});

test('public archives resume with an immutable strong validator and every range obeys expiry',async t => {
  const api=registry(t), upload=await api.open(metadata(small));
  await upload.put(1,small);
  const listing=await (await upload.finish()).json();
  const first=await api.call('GET','builds/'+listing.id+'/archive');
  const validator=first.headers.get('ETag');
  assert.equal(validator,'"sha256-'+sha(small)+'"');
  assert.equal(first.headers.get('Accept-Ranges'),'bytes');
  const offset=31;
  const range=await api.call('GET','builds/'+listing.id+'/archive',undefined,undefined,
    {headers:{Range:`bytes=${offset}-`,'If-Range':validator}});
  assert.equal(range.status,206);
  assert.equal(range.headers.get('ETag'),validator);
  assert.equal(range.headers.get('Content-Range'),`bytes ${offset}-${small.length-1}/${small.length}`);
  assert.equal(Number(range.headers.get('Content-Length')),small.length-offset);
  assert.deepEqual(Buffer.from(await range.arrayBuffer()),small.subarray(offset));
  const changed=await api.call('GET','builds/'+listing.id+'/archive',undefined,undefined,
    {headers:{Range:`bytes=${offset}-`,'If-Range':'"wrong"'}});
  assert.equal(changed.status,200);
  assert.equal(sha(new Uint8Array(await changed.arrayBuffer())),sha(small));
  for(const value of [`bytes=${small.length}-`,'bytes=5-2','bytes=0-5,10-15','bytes=-30']) {
    const invalid=await api.call('GET','builds/'+listing.id+'/archive',undefined,undefined,{headers:{Range:value}});
    assert.equal(invalid.status,416);
    assert.equal(invalid.headers.get('Content-Range'),'bytes */'+small.length);
  }
  api.env.DB.db.exec("UPDATE builds SET created=0");
  assert.equal((await api.call('GET','builds/'+listing.id+'/archive',undefined,undefined,
    {headers:{Range:`bytes=${offset}-`,'If-Range':validator}})).status,404);
});
