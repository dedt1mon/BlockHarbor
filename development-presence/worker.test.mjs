import {test} from "node:test";
import {strict as assert} from "node:assert";
import {DatabaseSync} from "node:sqlite";
import {readFileSync} from "node:fs";
import worker from "./worker.mjs";

function setup() {
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("./drizzle/0000_lease.sql", import.meta.url), "utf8"));
  const DB = {
    prepare(sql) {
      const statement = db.prepare(sql);
      return {statement, args: [], bind(...args) { return {statement, args}; }};
    },
    batch: stmts => stmts.map(({statement, args}, i) =>
      i === 2 ? {results: statement.all(...args)} : {meta: statement.run(...args)})
  };
  const post = async (key, path = "online", params = {}) => worker.fetch(new Request(
    "https://test.invalid/v1/" + path,
    {method: "POST", body: key, headers: {"content-type":"text/plain", "content-length":"48", ...params}}
  ), {DB});
  return {db, post};
}
test("repeat, second client, close, crash expiry and no plaintext", async () => {
  const {db, post} = setup();
  const a = "a".repeat(48), b = "b".repeat(48);
  for (const [key, path, expected] of [[a,"online",1],[a,"online",1],[b,"online",2],[a,"leave",1]]) {
    const r = await post(key, path);
    assert.equal(r.status, 200);
    assert.deepEqual(await r.json(), {count: expected});
    assert.equal(r.headers.get("cache-control"),"no-store");
  }
  const row = db.prepare("select * from development_presence").get();
  assert.equal(row.key_hash.length, 64);
  assert.ok(!row.key_hash.includes(b));
  db.exec("UPDATE development_presence SET expires_at=unixepoch()-2");
  assert.deepEqual(await (await post(a)).json(),{count:1});
  assert.deepEqual(await (await post(a,"leave")).json(),{count:0});
  db.close();
});
test("reject unknown endpoints, extra fields, browser and malformed requests", async () => {
  const {db, post} = setup();
  const a = "a".repeat(48);
  for (const bad of ["nickname", "X".repeat(48), a+"1", JSON.stringify({code:a})])
    assert.equal((await post(bad)).status,400);
  assert.equal((await post(a, "online", {origin:"https://test.invalid"})).status,400);
  assert.equal((await post(a, "online?steamid=1")).status,404);
  assert.equal((await post(a, "users")).status,404);
  assert.equal(db.prepare("select count(*) as n from development_presence").get().n,0);
  db.close();
});
