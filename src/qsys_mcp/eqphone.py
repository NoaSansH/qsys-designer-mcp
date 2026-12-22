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
import time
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
    """A self-signed certificate for these addresses, within Apple's rules for a server certificate (at most
    397 days, server-auth usage, not a CA), kept in folder with its key. Made again only when it expires
    soon or doesn't cover the address the phone will use, so Safari asks to trust it as rarely as possible."""
    crt, key_path = os.path.join(folder, "phone-cert.pem"), os.path.join(folder, "phone-key.pem")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    now = datetime.datetime.now(datetime.timezone.utc)
    if os.path.exists(crt) and os.path.exists(key_path):
        try:
            with open(crt, "rb") as f:
                old = x509.load_pem_x509_certificate(f.read())
            covered = {str(a) for a in old.extensions.get_extension_for_class(
                x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)}
            if ips[0] in covered and old.not_valid_after_utc - now > datetime.timedelta(days=14):
                return crt, key_path
        except Exception:
            pass
    k = None
    if os.path.exists(key_path):
        try:
            with open(key_path, "rb") as f:
                k = serialization.load_pem_private_key(f.read(), None)
        except Exception:
            k = None
    k = k or ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Q-SYS EQ")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1))
            .not_valid_after(now + datetime.timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(a)) for a in ips]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                         crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(k, hashes.SHA256()))
    os.makedirs(folder, exist_ok=True)
    with open(key_path, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    return crt, key_path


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
« Afficher les détails », puis « consulter ce site web ». Si rien ne s'ouvre : quand Windows demande l'accès au réseau
pour Python, coche aussi « réseaux publics » (le partage de connexion de l'iPhone est souvent vu comme public).{('<br><br>Si le téléphone est sur un autre réseau du PC :' + alt) if alt else ''}</small></body></html>"""


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False          # on Windows it would let a second server share the port
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        pass                             # a phone dropping, a failed handshake: nothing to report


class PhoneServer:
    """The page and its few endpoints, on a background thread. callbacks: state(), setup(json body),
    play(pos) -> seconds,
    upload(pos, path) -> dict, fit() -> dict, apply() -> dict, revert() -> dict."""

    def __init__(self, callbacks: dict, port: int = 8443, folder: str | None = None, ip: str | None = None,
                 tls: bool = True, idle_s: float = 3 * 3600):
        self.cb = callbacks
        self.token = secrets.token_urlsafe(9)
        self.ips = [ip] if ip else addresses()
        self.ip = self.ips[0]
        srv = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 30                                   # a silent client can't hold a thread forever

            def setup(self):
                if srv.scheme == "https":                  # the TLS handshake here, in this client's thread
                    self.request.settimeout(15)
                    self.request.do_handshake()
                super().setup()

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
                srv.last = time.monotonic()
                if not secrets.compare_digest(q.get("k", "").encode(), srv.token.encode()):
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
                    if method == "POST" and u.path == "/setup":
                        n = int(self.headers.get("Content-Length", 0))
                        if not 0 < n <= 65536:
                            return self._send(413, {"error": "réglages vides"})
                        return self._send(200, srv.cb["setup"](json.loads(self.rfile.read(n))))
                    if method == "POST" and u.path in ("/fit", "/apply", "/revert"):
                        return self._send(200, srv.cb[u.path[1:]]())
                    return self._send(404, {"error": "inconnu"})
                except Exception as e:                    # shown on the phone, the server keeps running
                    return self._send(500, {"error": str(e)})

            def do_GET(self):
                self._route("GET")

            def do_POST(self):
                self._route("POST")

        self.scheme = "https" if tls else "http"
        self.last = time.monotonic()
        self.httpd = None
        for p in ([port] + [port + i for i in range(1, 10)]) if port else [0]:
            try:
                self.httpd = _Server(("0.0.0.0", p), Handler)
                break
            except OSError:
                continue
        if not self.httpd:
            raise OSError(f"ports {port} to {port + 9} are all in use")
        if tls:
            crt, key = certificate(folder or tempfile.gettempdir(), self.ips)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt, key)
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True, do_handshake_on_connect=False)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.idle_s = idle_s
        self._stopping = threading.Event()
        threading.Thread(target=self._watch, daemon=True).start()

    def _watch(self):
        while not self._stopping.wait(60):
            self._watch_once()

    def _watch_once(self):
        if time.monotonic() - self.last > self.idle_s:
            self.stop()

    def url_for(self, ip: str) -> str:
        return f"{self.scheme}://{ip}:{self.port}/?k={self.token}"

    @property
    def url(self) -> str:
        return self.url_for(self.ip)

    def stop(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        self.httpd.shutdown()
        self.httpd.server_close()


PAGE = r"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="apple-mobile-web-app-capable" content="yes"><title>Égalisation</title><style>
*{box-sizing:border-box}body{font:17px -apple-system,system-ui,sans-serif;margin:0;padding:16px 16px 40px;background:#111418;color:#e8eaed}
h1{font-size:21px;margin:4px 0 2px}.sub{color:#9aa0a6;font-size:15px;margin-bottom:10px}
svg{width:100%;background:#1a1e24;border-radius:12px;margin:6px 0 8px;touch-action:manipulation}
.plan rect.room{fill:none;stroke:#5f6368;stroke-width:2}.plan text{fill:#fff;font-size:12px;text-anchor:middle;pointer-events:none}
.plan .screen{stroke:#8ab4f8;stroke-width:6;stroke-linecap:round}.plan .stext{fill:#8ab4f8}
.plan .spk rect{fill:#fbbc04}.plan .spk text{fill:#111;font-size:10px;font-weight:700}
.p circle{fill:#3c4043;stroke:#111418;stroke-width:2}.p.done circle{fill:#1e8e3e}
.p.odd circle{fill:#e37400}.p.cur circle{stroke:#8ab4f8;stroke-width:4}
button{width:100%;font:600 19px -apple-system,system-ui;padding:18px;border:0;border-radius:14px;margin:6px 0;color:#fff;background:#1a73e8}
button.alt{background:#3c4043}button.warn{background:#b3261e}button.small{font-size:16px;padding:12px}button:disabled{opacity:.45}
button.on{background:#fbbc04;color:#111}
.msg{min-height:26px;margin:8px 0;font-size:16px}.ok{color:#81c995}.bad{color:#f28b82}.where{color:#8ab4f8;font-size:16px;min-height:22px}
.chart line{stroke:#2a2f36}.chart text{fill:#9aa0a6;font-size:10px}polyline{fill:none;stroke-width:2}
.avg{stroke:#fff}.pred{stroke:#81c995;stroke-dasharray:6 4}table{width:100%;border-collapse:collapse;font-size:15px}
td{padding:6px 4px;border-bottom:1px solid #2a2f36}.hide{display:none}.big{font-size:44px;font-weight:700;text-align:center;margin:10px 0}
.row{display:flex;gap:10px}.row label{flex:1;font-size:14px;color:#9aa0a6}
input{width:100%;font:600 20px -apple-system,system-ui;padding:12px;border-radius:10px;border:1px solid #3c4043;background:#1a1e24;color:#fff;margin-top:4px}
.panel{background:#171b21;border-radius:14px;padding:12px;margin:6px 0}
</style></head><body>
<h1 id="zone">Égalisation</h1><div class="sub" id="sub"></div>
<div id="setup" class="panel hide">
  <div class="row"><label>Largeur (m)<input id="w" type="text" inputmode="decimal" autocomplete="off"></label>
  <label>Profondeur (m)<input id="d" type="text" inputmode="decimal" autocomplete="off"></label>
  <label>Points<input id="n" type="text" inputmode="numeric" autocomplete="off"></label></div>
  <button id="spkmode" class="alt small">Placer les enceintes (touche le plan)</button>
  <button id="save" class="small">Valider la salle</button>
</div>
<svg id="plan" class="plan"></svg>
<div class="where" id="where"></div>
<div class="msg" id="msg"></div>
<div id="count" class="big hide"></div>
<div id="measure"><button id="go">Mesurer</button><button id="fit" class="alt">Calculer l'égalisation</button>
<button id="room" class="alt small">La salle (taille, enceintes)</button></div>
<div id="result" class="hide"><svg id="chart" class="chart" viewBox="0 0 600 260"></svg><table id="filters"></table>
<button id="apply">Appliquer sur le Q-SYS</button><button id="revert" class="warn hide">Annuler : remettre comme avant</button></div>
<script>
const K="__TOKEN__", q=(p)=>p+(p.includes("?")?"&":"?")+"k="+K;
let S=null, cur=null, busy=false, editing=false, placing=false, spk=[], lastFit=null;
const $=(id)=>document.getElementById(id), fmt=(v)=>v.toFixed(1).replace(".",",");
const num=(id)=>parseFloat(($(id).value||"").trim().replace(",","."));
function msg(t,c){const m=$("msg");m.textContent=t;m.className="msg "+(c||"");}
function errText(e){
  const n=e&&e.name, t=(e&&e.message)||String(e);
  if(n==="NotAllowedError")return "micro refusé : Réglages > Safari > Micro > Autoriser, puis recharge la page";
  if(n==="NotFoundError")return "pas de micro disponible";
  if(n==="TypeError"&&/fetch|load|network/i.test(t))return "le PC ne répond pas : même Wi-Fi que le PC ? Claude est-il ouvert ?";
  return t||"inconnue";
}
async function api(path,opt){let r;try{r=await fetch(q(path),opt);}catch(e){throw new Error(errText(e));}
  let j={};try{j=await r.json();}catch(e){}if(!r.ok)throw new Error(j.error||("erreur "+r.status));return j;}
let wake=null;async function keepAwake(on){try{if(on&&navigator.wakeLock&&!wake)wake=await navigator.wakeLock.request("screen");
  if(!on&&wake){await wake.release();wake=null;}}catch(e){}}
function el(tag,attrs,text){const e=document.createElementNS("http://www.w3.org/2000/svg",tag);for(const k in attrs)e.setAttribute(k,attrs[k]);if(text!=null)e.textContent=text;return e;}
function size(){return editing?[num("w")>=2?num("w"):8,num("d")>=2?num("d"):6]:(S.size||[8,6]);}
function draw(){
  $("zone").textContent="Égalisation : "+S.zone;
  const done=new Set(S.done), odd=new Set(S.outliers||[]);
  $("sub").textContent=S.size?(fmt(S.size[0])+" × "+fmt(S.size[1])+" m · "+S.done.length+" / "+S.positions.length+" points · niveau "+S.level+" dBFS"):"Commence par la taille de la salle.";
  const [w,d]=size(), sc=320/Math.max(w,d), P=$("plan");
  P.setAttribute("viewBox",`-14 -34 ${w*sc+28} ${d*sc+48}`);P.replaceChildren();
  P.append(el("rect",{class:"room",x:0,y:0,width:w*sc,height:d*sc}),
           el("line",{class:"screen",x1:w*sc*0.3,y1:0,x2:w*sc*0.7,y2:0}),el("text",{class:"stext",x:w*sc/2,y:-12},"ÉCRAN (avant)"));
  for(const s of (editing?spk:S.speakers||[])){const g=el("g",{class:"spk"});
    g.append(el("rect",{x:s.x_m*sc-11,y:s.y_m*sc-8,width:22,height:16,rx:3}),el("text",{x:s.x_m*sc,y:s.y_m*sc+4},"HP"));P.append(g);}
  if(!editing)for(const p of S.positions){
    const g=el("g",{class:"p"+(done.has(p.name)?" done":"")+(odd.has(p.name)?" odd":"")+(p.name===cur?" cur":"")});
    g.append(el("circle",{cx:p.x_m*sc,cy:p.y_m*sc,r:17}),el("text",{x:p.x_m*sc,y:p.y_m*sc+4},p.name));
    g.addEventListener("click",()=>{if(!busy){cur=p.name;draw();}});P.append(g);
  }
  const p=S.positions.find(x=>x.name===cur);
  $("where").textContent=(!editing&&p)?`${p.name} : ${fmt(p.x_m)} m du mur de gauche, ${fmt(p.y_m)} m de l'écran. iPhone à 1,20 m du sol, micro (en bas) vers l'avant.`:"";
  $("setup").classList.toggle("hide",!editing);$("measure").classList.toggle("hide",editing);
  $("go").textContent="Mesurer "+(cur||"");$("go").disabled=busy||!cur;
  $("fit").disabled=busy||S.done.length<2;$("room").disabled=busy;$("apply").disabled=busy;$("revert").disabled=busy;
  $("result").classList.toggle("hide",!(S.proposal&&lastFit));
  $("revert").classList.toggle("hide",!S.applied);
  $("spkmode").classList.toggle("on",placing);
  $("spkmode").textContent=placing?"Touche le plan pour poser / retirer une enceinte · Fini":"Placer les enceintes ("+spk.length+")";
}
$("plan").addEventListener("click",(e)=>{
  if(!editing||!placing)return;
  const P=$("plan"),pt=P.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;const m=pt.matrixTransform(P.getScreenCTM().inverse());
  const [w,d]=size(),sc=320/Math.max(w,d),x=m.x/sc,y=m.y/sc;if(x<0||y<0||x>w||y>d)return;
  const i=spk.findIndex(s=>Math.hypot(s.x_m-x,s.y_m-y)<0.6);
  if(i>=0)spk.splice(i,1);else spk.push({x_m:Math.round(x*10)/10,y_m:Math.round(y*10)/10});draw();
});
// points: enough to see what all seats share, few enough to be quick (small room 3, big room 8)
const autoN=()=>{const a=(num("w")||0)*(num("d")||0);return a<30?3:a<80?4:a<200?6:8;};
let nTouched=false;$("n").addEventListener("input",()=>{nTouched=true;});
for(const id of ["w","d"])$(id).addEventListener("input",()=>{if(!nTouched)$("n").value=autoN();draw();});
function openSetup(){editing=true;placing=false;const [w,d]=S.size||["",""];$("w").value=String(w).replace(".",",");$("d").value=String(d).replace(".",",");$("n").value=S.size?(S.count||6):3;nTouched=!!S.size;
  spk=(S.speakers||[]).map(s=>({...s}));draw();msg("Taille de la salle vue du fond, l'écran devant. Pose les enceintes si tu veux : les points restent à 1,5 m d'elles.");}
$("room").addEventListener("click",openSetup);
$("spkmode").addEventListener("click",()=>{placing=!placing;draw();});
$("save").addEventListener("click",async()=>{
  const w=num("w"),d=num("d"),n=parseInt($("n").value,10)||autoN();
  if(!(w>=2&&w<=200&&d>=2&&d<=200)){msg("Entre la largeur et la profondeur en mètres (par exemple 8,5).","bad");return;}
  const body={width:w,depth:d,count:n,speakers:spk};
  try{
    try{S=await api("/setup",{method:"POST",body:JSON.stringify(body)});}
    catch(e){if(!e.message.includes("confirme"))throw e;
      if(!confirm("Des points sont déjà mesurés. Tout recommencer ?"))return;
      body.reset=true;S=await api("/setup",{method:"POST",body:JSON.stringify(body)});}
  }catch(e){msg("Erreur : "+e.message,"bad");return;}
  editing=false;placing=false;cur=null;lastFit=null;nextPoint();draw();msg("Va sur "+cur+" et appuie sur Mesurer.","ok");
});
function nextPoint(){const done=new Set(S.done);const n=S.positions.find(p=>!done.has(p.name));
  cur=n?n.name:(cur||(S.positions[0]&&S.positions[0].name)||null);}
function hint(){if(!S.size)return;
  if(S.positions.length&&S.done.length>=S.positions.length)msg("Tous les points sont mesurés : Calculer l'égalisation.","ok");
  else if(cur)msg("Va sur "+cur+" et appuie sur Mesurer.");}
async function load(){S=await api("/state");if(!cur)nextPoint();draw();}

// raw mic samples, no processing (echo cancelling, noise reduction and automatic gain off)
async function record(){
  const stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:false,noiseSuppression:false,autoGainControl:false,channelCount:1}});
  const ctx=new (window.AudioContext||window.webkitAudioContext)();await ctx.resume();
  const src=ctx.createMediaStreamSource(stream), node=ctx.createScriptProcessor(4096,1,1), chunks=[];
  node.onaudioprocess=(e)=>chunks.push(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(node);node.connect(ctx.destination);
  rec_rate=ctx.sampleRate;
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
let rec_rate=48000;
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms));
$("go").addEventListener("click",async()=>{
  if(!cur)return;busy=true;draw();const pos=cur;let rec=null;keepAwake(true);
  try{
    msg("Micro…");rec=await record();
    await sleep(500);
    const {seconds}=await api("/play?pos="+encodeURIComponent(pos),{method:"POST"});
    msg("Ne bouge plus, silence dans la salle.");$("count").classList.remove("hide");
    for(let t=Math.ceil(seconds)+1;t>0;t--){$("count").textContent=t;await sleep(1000);}
    $("count").classList.add("hide");msg("Calcul…");
    const pcm=await rec.stop();rec=null;
    const r=await api("/upload?pos="+encodeURIComponent(pos),{method:"POST",body:wav(pcm,rec_rate),headers:{"Content-Type":"audio/wav"}});
    await load();
    if(r.kept&&r.check)msg(pos+" : mesure de contrôle, faite avec l'égalisation appliquée.","ok");
    else if(r.kept){lastFit=null;nextPoint();draw();msg(pos+" mesuré."+(S.done.length>=S.positions.length?" Tous les points sont faits : Calculer.":" Va sur "+cur+"."),"ok");}
    else msg(pos+" à refaire : "+r.advice,"bad");
  }catch(e){msg("Erreur : "+errText(e),"bad");$("count").classList.add("hide");}
  finally{if(rec){try{await rec.stop();}catch(e){}}keepAwake(false);}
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
  r.filters.forEach((x,i)=>{const tr=document.createElement("tr");for(const t of [i+1,(x.frequency<1000?Math.round(x.frequency)+" Hz":(x.frequency/1000).toFixed(2).replace(".",",")+" kHz"),(x.gain>0?"+":"")+fmt(x.gain)+" dB","Q "+fmt(x.q)]){const td=document.createElement("td");td.textContent=t;tr.append(td);}T.append(tr);});
}
$("fit").addEventListener("click",async()=>{busy=true;draw();
  try{const r=await api("/fit",{method:"POST"});lastFit=r;chart(r);
    msg(r.filters.length?r.filters.length+" filtres proposés (blanc : mesuré, vert : après)."+(r.outliers.length?" Points à part : "+r.outliers.join(", ")+".":""):"Rien à corriger.","ok");}
  catch(e){msg("Erreur : "+errText(e),"bad");}busy=false;await load();});
$("apply").addEventListener("click",async()=>{busy=true;draw();
  try{const r=await api("/apply",{method:"POST"});
    msg("Appliqué sur "+r.component+" (Core "+r.host+"). Écoute ; « Annuler » remet comme avant."+((r.notes||[]).length?" "+r.notes.join(" "):""),"ok");}
  catch(e){msg("Erreur : "+errText(e),"bad");}busy=false;await load();});
$("revert").addEventListener("click",async()=>{busy=true;draw();
  try{await api("/revert",{method:"POST"});msg("Remis comme avant.","ok");}catch(e){msg("Erreur : "+errText(e),"bad");}
  busy=false;await load();});
load().then(()=>{if(!S.size)openSetup();else hint();}).catch(e=>msg("Erreur : "+errText(e),"bad"));
</script></body></html>"""
