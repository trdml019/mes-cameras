"""Mes caméras : serveur du module Home Assistant.

navigateur -> ingress HA -> ce serveur (19840) -> go2rtc (127.0.0.1:19841) -> caméras
Les caméras déjà présentes dans Home Assistant (blurams, UBox...) passent par
un petit relais interne (127.0.0.1:19842) qui parle à l'API de Home Assistant.
"""
import asyncio
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
from urllib.parse import quote, urlsplit

import aiohttp
from aiohttp import web

DATA = os.environ.get("MC_DATA", "/data")
WWW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "www")
GO2RTC = os.environ.get("MC_GO2RTC", "go2rtc")
CORE = os.environ.get("MC_CORE", "http://supervisor/core")
TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
# Seul le relais « ingress » de Home Assistant a le droit de se connecter :
# c'est lui qui vérifie que la personne est bien identifiée.
ALLOWED = set(os.environ.get("MC_ALLOWED", "172.30.32.2").split(","))
PORT, ENGINE_PORT, RELAY_PORT = 19840, 19841, 19842
ENGINE = f"http://127.0.0.1:{ENGINE_PORT}"
# Le module partage le réseau de l'appareil (host_network) : sans clé, tout autre
# programme local pourrait lire les caméras et leurs mots de passe. Clé neuve à chaque démarrage.
KEY = secrets.token_urlsafe(24)
ENGINE_AUTH = {"Authorization": aiohttp.encode_basic_auth("mc", KEY)}
RELAY = f"http://127.0.0.1:{RELAY_PORT}/{KEY}"

# Caméras souvent à batterie : jamais de lecture automatique, pour ne pas les vider.
BATTERY = {"ring", "ubox"}
PLATFORM_BRAND = {"ease_life": "blurams", "ubox_relay": "ubox", "ubox_camera": "ubox", "ring": "ring",
                  "tplink": "tapo", "tapo_control": "tapo"}
ENTITY = re.compile(r"^camera\.[a-z0-9_]+$")
# Fichiers vidéo HLS seulement : aucun « .. », sinon le relais donnerait accès à toute l'API de Home Assistant.
HLS_PATH = re.compile(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*)+")
# Réseau interne de Home Assistant (Supervisor et modules).
INTERNAL = ipaddress.ip_network("172.30.32.0/23")


class UserError(Exception):
    """Message destiné à l'écran."""


# ---------------------------------------------------------------- stockage
class Store:
    def __init__(self):
        self.path = os.path.join(DATA, "cameras.json")
        self.data = {"cams": {}, "ha": {}}
        if os.path.exists(self.path):
            with open(self.path, encoding="utf-8") as f:
                self.data.update(json.load(f))

    def save(self):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)


# ---------------------------------------------------------------- moteur vidéo
def with_fallback(name, url):
    """Source directe, puis conversion H.264 seulement si l'appareil ne lit pas l'original."""
    return [url, f"ffmpeg:{name}#video=h264"]


class Engine:
    def __init__(self, store):
        self.store, self.http, self.proc = store, None, None

    def write_config(self):
        streams = {}
        for cid, c in self.store.data["cams"].items():
            streams[cid] = with_fallback(cid, c["url"])
            if c.get("sub"):
                streams[cid + "_s"] = with_fallback(cid + "_s", c["sub"])
        # go2rtc modifie ce fichier lui-même et exige du YAML en blocs.
        lines = [
            f'api: {{listen: "127.0.0.1:{ENGINE_PORT}", username: "mc", password: "{KEY}", local_auth: true}}',
            'rtsp: {listen: "127.0.0.1:19843"}',
            'webrtc: {listen: ""}',
            'exec: {allow_paths: [ffmpeg]}',
            'log: {level: warn}',
            'streams:',
        ]
        for name, urls in streams.items():
            lines.append(f"  {name}:")
            lines += [f"    - {json.dumps(u)}" for u in urls]
        path = os.path.join(DATA, "go2rtc.yaml")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        return path

    async def run(self):
        while True:
            self.proc = await asyncio.create_subprocess_exec(GO2RTC, "-config", self.write_config())
            await self.proc.wait()
            print("Le moteur vidéo s'est arrêté, redémarrage…")
            HA.registered.clear()
            await asyncio.sleep(2)

    async def ready(self):
        while True:
            try:
                async with self.http.get(f"{ENGINE}/api"):
                    return
            except aiohttp.ClientError:
                await asyncio.sleep(0.5)

    async def put(self, name, url, fallback=True):
        params = [("name", name)] + [("src", s) for s in (with_fallback(name, url) if fallback else [url])]
        async with self.http.put(f"{ENGINE}/api/streams", params=params) as r:
            if r.status >= 400:
                raise UserError((await r.text()).strip())

    async def delete(self, name):
        async with self.http.delete(f"{ENGINE}/api/streams", params={"src": name}):
            pass

    async def probe(self, url, timeout=14):
        """Vrai si l'adresse donne réellement de la vidéo."""
        name = "test_" + secrets.token_hex(4)
        try:
            async with self.http.patch(f"{ENGINE}/api/streams", params={"name": name, "src": url}) as r:
                if r.status >= 400:
                    return False, (await r.text()).strip()
            async with self.http.get(f"{ENGINE}/api/streams", params={"src": name, "video": "all"},
                                     timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                text = await r.text()
                return r.status == 200, text.strip()
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            return False, "délai dépassé" if isinstance(e, asyncio.TimeoutError) else str(e)
        finally:
            await self.delete(name)


# ---------------------------------------------------------------- Home Assistant
class HomeAssistant:
    def __init__(self):
        self.http = self.ws = None
        self.mid, self.wait = 0, {}
        self.cams, self.registered, self.ok = {}, set(), False

    @property
    def headers(self):
        return {"Authorization": f"Bearer {TOKEN}"}

    async def call(self, type_, **kw):
        if not self.ws or self.ws.closed:
            raise UserError("Home Assistant n'est pas joignable.")
        self.mid += 1
        mid = self.mid
        fut = self.wait[mid] = asyncio.get_running_loop().create_future()
        try:
            await self.ws.send_json({"id": mid, "type": type_, **kw})
            return await asyncio.wait_for(fut, 30)
        finally:
            self.wait.pop(mid, None)

    async def run(self):
        while True:
            try:
                async with self.http.ws_connect(CORE.replace("http", "ws", 1) + "/websocket", heartbeat=30,
                                                max_msg_size=64 << 20) as ws:
                    await ws.receive_json()
                    await ws.send_json({"type": "auth", "access_token": TOKEN})
                    if (await ws.receive_json()).get("type") != "auth_ok":
                        raise RuntimeError("accès refusé par Home Assistant")
                    self.ws = ws
                    loop = asyncio.create_task(self.refresh_loop())
                    try:
                        async for m in ws:
                            if m.type != aiohttp.WSMsgType.TEXT:
                                continue
                            d = json.loads(m.data)
                            fut = self.wait.get(d.get("id"))
                            if d.get("type") == "result" and fut and not fut.done():
                                if d.get("success"):
                                    fut.set_result(d.get("result"))
                                else:
                                    fut.set_exception(UserError(d.get("error", {}).get("message", "erreur")))
                    finally:
                        loop.cancel()
            except Exception as e:  # la liaison doit toujours se rétablir
                print("Home Assistant :", type(e).__name__, e)
            self.ok = False
            await asyncio.sleep(5)

    async def refresh_loop(self):
        while True:
            await ENGINE_.ready()
            try:
                await self.refresh()
                self.ok = True
            except Exception as e:
                print("Lecture des caméras :", type(e).__name__, e)
            await asyncio.sleep(20)

    async def refresh(self):
        registry = {e["entity_id"]: e for e in await self.call("config/entity_registry/list")}
        cams = {}
        for s in await self.call("get_states"):
            eid = s["entity_id"]
            if not ENTITY.match(eid):
                continue
            a = s.get("attributes", {})
            brand = PLATFORM_BRAND.get(registry.get(eid, {}).get("platform"), "ha")
            cams[eid] = {
                "name": a.get("friendly_name") or eid,
                "brand": brand,
                "online": s.get("state") != "unavailable",
                "stream": bool(int(a.get("supported_features") or 0) & 2),
            }
        self.cams = cams
        for eid, c in cams.items():
            key = (eid, c["stream"])
            if key in self.registered:
                continue
            # Vidéo fluide si l'intégration l'offre, sinon une image par seconde.
            src = (f"ffmpeg:{RELAY}/hls/{eid}/index.m3u8#video=copy#audio=copy" if c["stream"]
                   else f"{RELAY}/still/{eid}")
            await ENGINE_.put(eid, src, fallback=c["stream"])
            self.registered.add(key)


# ---------------------------------------------------------------- relais interne vers HA
async def relay_hls(req):
    eid = req.match_info["eid"]
    if not ENTITY.match(eid):
        raise web.HTTPNotFound()
    try:
        url = (await HA.call("camera/stream", entity_id=eid, format="hls"))["url"]
    except (UserError, asyncio.TimeoutError) as e:
        return web.Response(status=502, text=str(e))
    if not url.startswith("/api/hls/"):
        raise web.HTTPBadGateway()
    raise web.HTTPFound(f"/{KEY}/p/" + url[len("/api/"):])


async def relay_pass(req):
    path = req.match_info["path"]
    if not HLS_PATH.fullmatch(path):
        raise web.HTTPNotFound()
    async with HA.http.get(f"{CORE}/api/hls/{path}", params=req.query, headers=HA.headers) as r:
        return web.Response(status=r.status, body=await r.read(), content_type=r.content_type)


async def relay_still(req):
    eid = req.match_info["eid"]
    if not ENTITY.match(eid):
        raise web.HTTPNotFound()
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame"})
    started = False
    try:
        while True:
            async with HA.http.get(f"{CORE}/api/camera_proxy/{eid}", headers=HA.headers) as r:
                body = await r.read()
                good = r.status == 200 and r.content_type == "image/jpeg"
            if not started:
                if not good:
                    return web.Response(status=502)
                await resp.prepare(req)
                started = True
            if good:
                await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(body)
                                 + body + b"\r\n")
            await asyncio.sleep(1)
    except ConnectionError:  # plus personne ne regarde
        return resp


# ---------------------------------------------------------------- recherche de l'adresse
async def port_open(ip, port):
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), 2.5)
        w.close()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


async def check_host(host):
    """Refuse l'appareil lui-même et le réseau interne de Home Assistant : une caméra n'y est jamais."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise UserError("Cette adresse est introuvable sur le réseau.")
    for *_, addr in found:
        ip = ipaddress.ip_address(addr[0].split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback or ip.is_unspecified or ip.is_link_local or ip.is_multicast or (
                ip.version == 4 and ip in INTERNAL):
            raise UserError("Cette adresse n'est pas celle d'une caméra.")


def hide_login(message):
    """Retire « nom:motdepasse@ » des messages d'erreur."""
    return re.sub(r"//[^/\s]*@", "//", message)


def rtsp(ip, auth, path):
    return f"rtsp://{auth}{ip}:554{path}"


async def find_streams(brand, ip, user, password):
    """Renvoie (adresse principale, adresse légère ou None)."""
    auth = f"{quote(user, safe='')}:{quote(password, safe='')}@" if user or password else ""
    onvif_ports = [2020] if brand == "tapo" else [8899, 80, 8000, 8080, 5000]
    ports = [554, *onvif_ports]
    opened = {p for p, ok in zip(ports, await asyncio.gather(*(port_open(ip, p) for p in ports))) if ok}
    if not opened:
        raise UserError({
            "tapo": "Aucune réponse à cette adresse. Vérifiez l'adresse IP et que le « compte caméra » est créé dans "
                    "l'appli Tapo. Les Tapo à batterie n'offrent pas cette connexion.",
            "v380": "La caméra ne répond pas en RTSP/ONVIF. Vérifiez l'adresse IP, puis activez ONVIF (voir l'aide).",
            "360eyes": "La caméra ne répond pas en RTSP/ONVIF. Vérifiez l'adresse IP et activez ONVIF dans l'appli.",
        }.get(brand, "Aucune réponse à cette adresse IP."))

    if brand == "tapo":
        pairs = [(rtsp(ip, auth, "/stream1"), rtsp(ip, auth, "/stream2"))]
    else:
        paths = [("/live/ch00_0", "/live/ch00_1"), ("/live/ch0", "/live/ch1"), ("/onvif1", "/onvif2"),
                 ("/Onvif/live/1/1", None), ("/11", "/12"), ("/video.h264", None)]
        pairs = [(rtsp(ip, auth, a), rtsp(ip, auth, b) if b else None) for a, b in paths] if 554 in opened else []
    pairs += [(f"onvif://{auth}{ip}:{p}?subtype=0", f"onvif://{auth}{ip}:{p}?subtype=1")
              for p in onvif_ports if p in opened]

    last = ""
    for main, sub in pairs:
        ok, last = await ENGINE_.probe(main)
        if ok:
            if sub and not (await ENGINE_.probe(sub))[0]:
                sub = None
            return main, sub
        if "401" in last or "nauthorized" in last or "wrong user" in last:
            raise UserError("La caméra répond, mais refuse le nom d'utilisateur ou le mot de passe.")
    raise UserError("La caméra répond à cette adresse, mais aucune vidéo n'a été trouvée.")


# ---------------------------------------------------------------- API de l'écran
async def add_cam(name, brand, url, sub=None):
    cid = "c_" + secrets.token_hex(4)
    await ENGINE_.put(cid, url)
    if sub:
        await ENGINE_.put(cid + "_s", sub)
    STORE.data["cams"][cid] = {"name": name, "brand": brand, "url": url, "sub": sub, "auto": brand not in BATTERY}
    STORE.save()
    return cid


async def api_list(_):
    out = []
    for cid, c in STORE.data["cams"].items():
        out.append({"id": cid, "name": c["name"], "brand": c["brand"], "auto": c.get("auto", True),
                    "hidden": c.get("hidden", False), "online": True, "ha": False, "light": bool(c.get("sub"))})
    for eid, c in HA.cams.items():
        p = STORE.data["ha"].get(eid, {})
        out.append({"id": eid, "name": p.get("name") or c["name"], "brand": c["brand"],
                    "auto": p.get("auto", c["brand"] not in BATTERY), "hidden": p.get("hidden", False),
                    "online": c["online"], "ha": True, "light": False, "still": not c["stream"]})
    return web.json_response({"cams": out, "ha": HA.ok})


def text(d, key, limit=300):
    v = d.get(key, "")
    if not isinstance(v, str) or len(v) > limit:
        raise UserError("Formulaire invalide.")
    return v.strip() if key != "password" else v


async def api_add(req):
    d = await req.json()
    brand, name = text(d, "brand"), text(d, "name", 60)
    if not name:
        raise UserError("Donnez un nom à la caméra.")
    if brand == "other":
        url = text(d, "url", 1000)
        if not re.match(r"^(rtsps?|rtmp|https?|onvif)://\S+$", url):
            raise UserError("L'adresse doit commencer par rtsp://, http:// ou onvif://")
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        if not host:
            raise UserError("Adresse invalide.")
        await check_host(host)
        ok, why = await ENGINE_.probe(url)
        if not ok:
            raise UserError("Aucune vidéo à cette adresse. " + hide_login(why)[:150])
        return web.json_response({"id": await add_cam(name, brand, url)})
    if brand not in ("tapo", "v380", "360eyes"):
        raise UserError("Marque inconnue.")
    ip = text(d, "ip")
    if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
        raise UserError("L'adresse IP doit ressembler à 192.168.1.50")
    await check_host(ip)
    main, sub = await find_streams(brand, ip, text(d, "user"), text(d, "password"))
    return web.json_response({"id": await add_cam(name, brand, main, sub)})


async def api_ring(req):
    d = await req.json()
    params = {"email": text(d, "email"), "password": text(d, "password")}
    if text(d, "code"):
        params["code"] = text(d, "code")
    async with ENGINE_.http.get(f"{ENGINE}/api/ring", params=params, timeout=aiohttp.ClientTimeout(total=40)) as r:
        if r.status != 200:
            raise UserError("Ring a refusé la connexion. " + (await r.text()).strip()[:200])
        res = await r.json(content_type=None)
    if res.get("needs_2fa"):
        return web.json_response({"needs_code": True})
    known = {device_of(c["url"]) for c in STORE.data["cams"].values() if c["brand"] == "ring"}
    n = 0
    for s in res.get("sources") or []:
        if s["url"].endswith("&snapshot") or device_of(s["url"]) in known:
            continue
        await add_cam(s.get("name") or "Ring", "ring", s["url"])
        n += 1
    return web.json_response({"added": n})


def device_of(url):
    m = re.search(r"device_id=([^&]+)", url)
    return m and m.group(1)


async def api_discover(_):
    try:
        async with ENGINE_.http.get(f"{ENGINE}/api/onvif", timeout=aiohttp.ClientTimeout(total=20)) as r:
            res = await r.json(content_type=None) if r.status == 200 else {}
    except asyncio.TimeoutError:
        res = {}
    found = {}
    for s in res.get("sources") or []:
        m = re.search(r"@?(\d+\.\d+\.\d+\.\d+)", s.get("url", ""))
        if m:
            found[m.group(1)] = (s.get("info") or "").strip()
    return web.json_response([{"ip": ip, "info": i} for ip, i in sorted(found.items())])


async def api_update(req):
    cid, d = req.match_info["id"], await req.json()
    if cid in STORE.data["cams"]:
        target = STORE.data["cams"][cid]
    elif cid in HA.cams:
        target = STORE.data["ha"].setdefault(cid, {})
    else:
        raise web.HTTPNotFound()
    if text(d, "name", 60):
        target["name"] = text(d, "name", 60)
    for k in ("auto", "hidden"):
        if isinstance(d.get(k), bool):
            target[k] = d[k]
    STORE.save()
    return web.json_response({})


async def api_delete(req):
    cid = req.match_info["id"]
    if STORE.data["cams"].pop(cid, None) is None:
        raise web.HTTPNotFound()
    STORE.save()
    await ENGINE_.delete(cid)
    await ENGINE_.delete(cid + "_s")
    return web.json_response({})


def stream_name(req):
    cid = req.query.get("src", "")
    cam = STORE.data["cams"].get(cid)
    if not cam and cid not in HA.cams:
        raise web.HTTPNotFound()
    return cid + "_s" if cam and cam.get("sub") and req.query.get("light") else cid


async def ws_proxy(req):
    name = stream_name(req)
    client = web.WebSocketResponse(max_msg_size=1 << 20, heartbeat=30)
    await client.prepare(req)
    try:
        async with ENGINE_.http.ws_connect(f"{ENGINE}/api/ws", params={"src": name}, max_msg_size=0) as up:
            async def pump(a, b):
                async for m in a:
                    if m.type == aiohttp.WSMsgType.BINARY:
                        await b.send_bytes(m.data)
                    elif m.type == aiohttp.WSMsgType.TEXT:
                        await b.send_str(m.data)
            tasks = [asyncio.create_task(pump(client, up)), asyncio.create_task(pump(up, client))]
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except aiohttp.ClientError:
        pass
    await client.close()
    return client


async def index(_):
    return web.FileResponse(os.path.join(WWW, "index.html"), headers={"Cache-Control": "no-cache"})


@web.middleware
async def guard(req, handler):
    if req.remote not in ALLOWED:
        raise web.HTTPForbidden()
    try:
        return await handler(req)
    except UserError as e:
        return web.json_response({"error": str(e)}, status=400)
    except (json.JSONDecodeError, AttributeError):
        return web.json_response({"error": "Requête invalide."}, status=400)
    except aiohttp.ClientError:
        return web.json_response({"error": "Le moteur vidéo démarre. Réessayez dans quelques secondes."}, status=503)
    except asyncio.TimeoutError:
        return web.json_response({"error": "Délai dépassé. Réessayez."}, status=504)


STORE = Store()
ENGINE_ = Engine(STORE)
HA = HomeAssistant()


async def main():
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes([
        web.get("/", index), web.get("/api/cams", api_list), web.post("/api/cams", api_add),
        web.post("/api/ring", api_ring), web.get("/api/discover", api_discover),
        web.post("/api/cams/{id}", api_update), web.delete("/api/cams/{id}", api_delete),
        web.get("/ws", ws_proxy), web.static("/s", WWW),
    ])
    relay = web.Application()
    relay.add_routes([web.get(f"/{KEY}/hls/{{eid}}/index.m3u8", relay_hls),
                      web.get(f"/{KEY}/p/hls/{{path:.+}}", relay_pass),
                      web.get(f"/{KEY}/still/{{eid}}", relay_still)])
    async with aiohttp.ClientSession(headers=ENGINE_AUTH) as engine_http, aiohttp.ClientSession() as ha_http:
        ENGINE_.http, HA.http = engine_http, ha_http
        for a, host, port in ((app, "0.0.0.0", PORT), (relay, "127.0.0.1", RELAY_PORT)):
            runner = web.AppRunner(a, access_log=None)
            await runner.setup()
            await web.TCPSite(runner, host, port).start()
        print("Mes caméras : prêt")
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        jobs = [asyncio.create_task(ENGINE_.run()), asyncio.create_task(HA.run())]
        await asyncio.wait([asyncio.create_task(stop.wait()), *jobs], return_when=asyncio.FIRST_COMPLETED)
        for j in jobs:
            j.cancel()
        if ENGINE_.proc and ENGINE_.proc.returncode is None:
            ENGINE_.proc.terminate()


if __name__ == "__main__":
    asyncio.run(main())
