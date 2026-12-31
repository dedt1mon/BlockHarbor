"""Offline transport test. A private TLS fixture is trusted in a single test process only."""
import json,os,ssl,subprocess,tempfile,threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
ROOT=Path(__file__).resolve().parents[2]
row=json.loads((ROOT/'core/src/worlds/scan/maps/starter.json').read_bytes())
class Site(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        path=self.path
        assert not self.headers.get('Authorization') and not self.headers.get('x-api-key')
        data=json.dumps(dict(schema=1,revision=8 if path=='/older' else 9,maps=[row])).encode()
        if path=='/malformed':data=b'{'
        self.send_response({'/redirect':302,'/missing':404}.get(path,200))
        if path=='/redirect':self.send_header('Location','/catalog-v1.json')
        self.send_header('Content-Length',str({'/large':4194305,'/broken':len(data)+64}.get(path,len(data))))
        self.end_headers()
        self.wfile.write(data)
with tempfile.TemporaryDirectory() as tmp:
    base=Path(tmp)
    def sslcmd(cmd):
        subprocess.run(['openssl']+cmd.split(),check=True,cwd=base,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    sslcmd('req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.crt -days 1 -subj /CN=Local-TLS-QA')
    sslcmd('req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj /CN=localhost')
    (base/'ext').write_text('subjectAltName=DNS:localhost,IP:127.0.0.1\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n')
    sslcmd('x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out server.crt -days 1 -extfile ext')
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(base/'server.crt',base/'server.key')
    ca=str(base/'ca.crt')
    with ThreadingHTTPServer(('127.0.0.1',0),Site) as server:
        server.socket=ctx.wrap_socket(server.socket,server_side=True)
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            cmd=['cargo','test','--locked','--offline','-p','bh_core','--lib','local_https_feed','--','--ignored']
            if os.environ.get("BH_TEST_RELEASE"): cmd.insert(2,"--release")
            env=dict(os.environ,BH_GITHUB_TLS_PORT=str(server.server_port))
            subprocess.run(cmd,env=dict(env,BH_TEST_UNTRUSTED='1'),check=True,cwd=ROOT)
            subprocess.run(cmd,env=dict(env,SSL_CERT_FILE=ca),check=True,cwd=ROOT)
        finally:server.shutdown()
    print('PASS local TLS transport, rejects untrusted certificate, redirect, oversized and broken response, malformed data and rollback')
