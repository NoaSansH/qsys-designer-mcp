"""Assisted EQ driven from a phone: one page, a few taps.

The MCP serves a page over HTTPS on the local network (a phone's browser only lends its mic to a secure page).
The user scans a QR code shown on the PC, then, on the phone: Mesurer at each position (the phone records
while the PC plays the sweeps into Q-SYS), Calculer, then Appliquer or Annuler. Nothing else to open.

The work itself is done by callbacks the server module gives (play, import a recording, fit, apply, revert),
so the page and its server are tested without sound or a Core.
"""

from __future__ import annotations

import datetime
import html
import ipaddress
import json
import os
import secrets
import socket
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def addresses() -> list[str]:
    """This PC's IPv4 addresses, the one a phone most likely reaches first: an iPhone's personal hotspot
    (172.20.10.x), then the default route's, then the others."""
    found = []
    try:
        found += [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))          # no packet is sent: only picks the outgoing interface
        found.insert(0, s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    out = []
    for a in found:
        if a not in out and not a.startswith(("127.", "169.254.")):
            out.append(a)
    out.sort(key=lambda a: not a.startswith("172.20.10."))
    return out or ["127.0.0.1"]


def lan_ip() -> str:
    return addresses()[0]


def certificate(folder: str, ips: list[str]) -> tuple[str, str]:
    """A self-signed certificate for these addresses, kept in folder and made again when they change."""
    ip = ",".join(sorted(ips))
    crt, key = os.path.join(folder, "phone-cert.pem"), os.path.join(folder, "phone-key.pem")
    mark = os.path.join(folder, "phone-cert.ip")
    if os.path.exists(crt) and os.path.exists(key) and os.path.exists(mark) and open(mark).read() == ip:
        return crt, key
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Q-SYS EQ")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=825))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(a)) for a in sorted(ips)]), critical=False)
            .sign(k, hashes.SHA256()))
    os.makedirs(folder, exist_ok=True)
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(mark, "w") as f:
        f.write(ip)
    return crt, key


def qr_page(url: str, zone: str, others: list[str] | None = None) -> str:
    """The page shown on the PC: a QR code to scan with the phone's camera (others: the page at the PC's
    other addresses, in case the phone is on another of its networks)."""
    import segno
    svg = segno.make(url, error="m").svg_inline(scale=10, dark="#111", light="#fff")
    alt = "".join(f"<br>{html.escape(u)}" for u in (others or []))
    return f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><title>EQ {html.escape(zone)}</title>
<style>body{{font:18px system-ui,sans-serif;display:flex;flex-direction:column;align-items:center;justify-content:center;
min-height:95vh;margin:0;background:#111418;color:#e8eaed;text-align:center}} .qr{{background:#fff;padding:18px;border-radius:14px}}
small{{color:#9aa0a6;max-width:520px;line-height:1.5}}</style></head><body>
<h1>Égalisation : {html.escape(zone)}</h1><div class="qr">{svg}</div>
<p>Scanne avec l'appareil photo de l'iPhone, sur le même Wi-Fi que ce PC.</p>
<small>La première fois, Safari dit que la connexion n'est pas privée (le certificat est celui de ce PC) :
« Afficher les détails », puis « consulter ce site web ». Si rien ne s'ouvre, autorise Python dans le pare-feu de Windows
(réseaux privés).{('<br><br>Si le téléphone est sur un autre réseau du PC :' + alt) if alt else ''}</small></body></html>"""


class PhoneServer:
    """The page and its few endpoints, on a background thread. callbacks: state(), play(pos) -> seconds,
    upload(pos, path) -> dict, fit() -> dict, apply() -> dict, revert() -> dict."""

    def __init__(self, callbacks: dict, port: int = 8443, folder: str | None = None, ip: str | None = None,
                 tls: bool = True):
        self.cb = callbacks
        self.token = secrets.token_urlsafe(9)
        self.ips = [ip] if ip else addresses()
        self.ip = self.ips[0]
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype + "; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _route(self, method):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                if not secrets.compare_digest(q.get("k", ""), srv.token):
                    return self._send(403, {"error": "lien périmé : rescanne le QR code sur le PC"})
                try:
                    if method == "GET" and u.path == "/":
                        return self._send(200, PAGE.replace("__TOKEN__", srv.token), "text/html")
                    if method == "GET" and u.path == "/state":
                        return self._send(200, srv.cb["state"]())
                    if method == "POST" and u.path == "/play":
                        return self._send(200, {"seconds": srv.cb["play"](q.get("pos", ""))})
                    if method == "POST" and u.path == "/upload":
                        n = int(self.headers.get("Content-Length", 0))
                        if not 0 < n <= 64 * 1024 * 1024:
                            return self._send(413, {"error": "enregistrement vide ou trop long"})
                        fd, path = tempfile.mkstemp(suffix=".wav")
                        with os.fdopen(fd, "wb") as f:
                            f.write(self.rfile.read(n))
                        try:
                            return self._send(200, srv.cb["upload"](q.get("pos", ""), path))
                        finally:
                            os.remove(path)
                    if method == "POST" and u.path in ("/fit", "/apply", "/revert"):
                        return self._send(200, srv.cb[u.path[1:]]())
                    return self._send(404, {"error": "inconnu"})
                except Exception as e:                    # shown on the phone, the server keeps running
                    return self._send(500, {"error": str(e)})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

        self.httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        self.scheme = "http"
        if tls:
            crt, key = certificate(folder or tempfile.gettempdir(), self.ips)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt, key)
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
            self.scheme = "https"
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def url_for(self, ip: str) -> str:
        return f"{self.scheme}://{ip}:{self.port}/?k={self.token}"

    @property
    def url(self) -> str:
        return self.url_for(self.ip)

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


PAGE = r"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes"><title>Égalisation</title><style>
*{box-sizing:border-box}body{font:17px -apple-system,system-ui,sans-serif;margin:0;padding:16px 16px 40px;background:#111418;color:#e8eaed}
h1{font-size:21px;margin:4px 0 2px}.sub{color:#9aa0a6;font-size:15px;margin-bottom:12px}
svg{width:100%;background:#1a1e24;border-radius:12px;margin:6px 0 12px;touch-action:manipulation}
.plan rect{fill:none;stroke:#5f6368;stroke-width:2}.plan text{fill:#fff;font-size:12px;text-anchor:middle;pointer-events:none}
.plan .front{fill:#9aa0a6}.p circle{fill:#3c4043;stroke:#111418;stroke-width:2}.p.done circle{fill:#1e8e3e}
.p.odd circle{fill:#e37400}.p.cur circle{stroke:#8ab4f8;stroke-width:4}
button{width:100%;font:600 19px -apple-system,system-ui;padding:18px;border:0;border-radius:14px;margin:6px 0;color:#fff;background:#1a73e8}
button.alt{background:#3c4043}button.warn{background:#b3261e}button:disabled{opacity:.45}
.msg{min-height:26px;margin:8px 0;font-size:16px}.ok{color:#81c995}.bad{color:#f28b82}
.chart line{stroke:#2a2f36}.chart text{fill:#9aa0a6;font-size:10px}polyline{fill:none;stroke-width:2}
.avg{stroke:#fff}.pred{stroke:#81c995;stroke-dasharray:6 4}table{width:100%;border-collapse:collapse;font-size:15px}
td{padding:6px 4px;border-bottom:1px solid #2a2f36}.hide{display:none}.big{font-size:44px;font-weight:700;text-align:center;margin:10px 0}
</style></head><body>
<h1 id="zone">Égalisation</h1><div class="sub" id="sub"></div>
<svg id="plan" class="plan"></svg>
<div class="msg" id="msg">Touche un point sur le plan pour le choisir, pose l'iPhone à hauteur d'oreille, micro (en bas) vers les enceintes.</div>
<div id="count" class="big hide"></div>
<button id="go">Mesurer</button>
<button id="fit" class="alt">Calculer l'égalisation</button>
<div id="result" class="hide"><svg id="chart" class="chart" viewBox="0 0 600 260"></svg><table id="filters"></table>
<button id="apply">Appliquer sur le Q-SYS</button><button id="revert" class="warn hide">Annuler : remettre comme avant</button></div>
<script>
const K="__TOKEN__", q=(p)=>p+(p.includes("?")?"&":"?")+"k="+K;
let S=null, cur=null, busy=false;
const $=(id)=>document.getElementById(id);
function msg(t,c){const m=$("msg");m.textContent=t;m.className="msg "+(c||"");}
async function api(path,opt){const r=await fetch(q(path),opt);const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j;}
function el(tag,attrs,text){const e=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(text!=null)e.textContent=text;return e;}
function draw(){
  $("zone").textContent="Égalisation : "+S.zone;
  const done=new Set(S.done), odd=new Set(S.outliers||[]);
  $("sub").textContent=S.done.length+" / "+S.positions.length+" points mesurés · niveau "+S.level+" dBFS";
  const [w,d]=S.size, sc=320/Math.max(w,d), P=$("plan");
  P.setAttribute("viewBox",`-12 -30 ${w*sc+24} ${d*sc+42}`);P.replaceChildren();
  P.append(el("rect",{x:0,y:0,width:w*sc,height:d*sc}),el("text",{class:"front",x:w*sc/2,y:-12},"AVANT (écran)"));
  for(const p of S.positions){
    const g=el("g",{class:"p"+(done.has(p.name)?" done":"")+(odd.has(p.name)?" odd":"")+(p.name===cur?" cur":"")});
    g.append(el("circle",{cx:p.x_m*sc,cy:p.y_m*sc,r:17}),el("text",{x:p.x_m*sc,y:p.y_m*sc+4},p.name));
    g.addEventListener("click",()=>{if(!busy){cur=p.name;draw();}});P.append(g);
  }
  $("go").textContent="Mesurer "+(cur||"");$("go").disabled=busy||!cur;
  $("fit").disabled=busy||S.done.length<2;
  $("revert").classList.toggle("hide",!S.applied);
}
function nextPoint(){const done=new Set(S.done);const n=S.positions.find(p=>!done.has(p.name));cur=n?n.name:cur;}
async function load(){S=await api("/state");if(!cur)nextPoint();draw();}

// raw mic samples, no processing (echo cancelling, noise reduction and automatic gain off)
async function record(seconds,onTick){
  const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false,channelCount:1}});
  const ctx=new (window.AudioContext||window.webkitAudioContext)();await ctx.resume();
  const src=ctx.createMediaStreamSource(stream), node=ctx.createScriptProcessor(4096,1,1), chunks=[];
  node.onaudioprocess=(e)=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(node);node.connect(ctx.destination);
  return {rate:ctx.sampleRate, stop:async()=>{node.disconnect();src.disconnect();stream.getTracks().forEach(t=>t.stop());await ctx.close();
    let n=0;for(const c of chunks)n+=c.length;const pcm=new Int16Array(n);let i=0;
    for(const c of chunks)for(const v of c)pcm[i++]=Math.max(-1,Math.min(1,v))*32767;return pcm;}};
}
function wav(pcm,rate){
  const b=new ArrayBuffer(44+pcm.length*2),v=new DataView(b),s=(o,t)=>{for(let i=0;i<t.length;i++)v.setUint8(o+i,t.charCodeAt(i));};
  s(0,"RIFF");v.setUint32(4,36+pcm.length*2,true);s(8,"WAVE");s(12,"fmt ");v.setUint32(16,16,true);v.setUint16(20,1,true);
  v.setUint16(22,1,true);v.setUint32(24,rate,true);v.setUint32(28,rate*2,true);v.setUint16(32,2,true);v.setUint16(34,16,true);
  s(36,"data");v.setUint32(40,pcm.length*2,true);new Int16Array(b,44).set(pcm);return b;
}
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms));
$("go").addEventListener("click",async()=>{
  if(!cur)return;busy=true;draw();const pos=cur;
  try{
    msg("Micro…");const rec=await record();
    await sleep(500);
    const {seconds}=await api("/play?pos="+encodeURIComponent(pos),{method:"POST"});
    msg("Ne bouge plus, silence dans la salle.");$("count").classList.remove("hide");
    for(let t=Math.ceil(seconds)+1;t>0;t--){$("count").textContent=t;await sleep(1000);}
    $("count").classList.add("hide");msg("Calcul…");
    const pcm=await rec.stop();
    const r=await api("/upload?pos="+encodeURIComponent(pos),{method:"POST",body:wav(pcm,rec.rate),headers:{"Content-Type":"audio/wav"}});
    await load();
    if(r.kept){nextPoint();draw();msg(pos+" mesuré."+(r.warning?" "+r.warning:"")+(S.done.length>=S.positions.length?" Tous les points sont faits : Calculer.":" Va sur "+cur+"."),r.warning?"bad":"ok");}
    else msg(pos+" à refaire : "+r.advice,"bad");
  }catch(e){msg("Erreur : "+e.message,"bad");$("count").classList.add("hide");}
  busy=false;draw();
});
function chart(r){
  const C=$("chart");C.replaceChildren();
  for(const [f,l] of [[50,"50"],[100,"100"],[500,"500"],[1000,"1k"],[5000,"5k"],[10000,"10k"]]){const x=60*Math.log2(f/20);
    C.append(el("line",{x1:x,y1:0,x2:x,y2:260}),el("text",{x:x+2,y:256},l));}
  for(const [c,cls] of [[r.average,"avg"],[r.predicted,"pred"]]){if(!c)continue;
    const i=c.freqs.reduce((b,f,j)=>Math.abs(f-1000)<Math.abs(c.freqs[b]-1000)?j:b,0);
    C.append(el("polyline",{class:cls,points:c.freqs.map((f,j)=>`${(60*Math.log2(f/20)).toFixed(1)},${(130-8*(c.db[j]-c.db[i])).toFixed(1)}`).join(" ")}));}
  const T=$("filters");T.replaceChildren();
  r.filters.forEach((x,i)=>{const tr=document.createElement("tr");for(const t of [i+1,x.frequency+" Hz",(x.gain>0?"+":"")+x.gain+" dB","Q "+x.q]){const td=document.createElement("td");td.textContent=t;tr.append(td);}T.append(tr);});
}
$("fit").addEventListener("click",async()=>{busy=true;draw();
  try{const r=await api("/fit",{method:"POST"});chart(r);$("result").classList.remove("hide");
    msg(r.filters.length?r.filters.length+" filtres proposés (blanc : mesuré, vert : après)."+(r.outliers.length?" Points à part : "+r.outliers.join(", ")+".":""):"Rien à corriger.","ok");}
  catch(e){msg("Erreur : "+e.message,"bad");}busy=false;await load();});
$("apply").addEventListener("click",async()=>{busy=true;draw();
  try{const r=await api("/apply",{method:"POST"});msg("Appliqué sur "+r.component+". Écoute ; « Annuler » remet comme avant.","ok");}
  catch(e){msg("Erreur : "+e.message,"bad");}busy=false;await load();});
$("revert").addEventListener("click",async()=>{busy=true;draw();
  try{await api("/revert",{method:"POST"});msg("Remis comme avant.","ok");}catch(e){msg("Erreur : "+e.message,"bad");}
  busy=false;await load();});
load().catch(e=>msg("Erreur : "+e.message,"bad"));
</script></body></html>"""
