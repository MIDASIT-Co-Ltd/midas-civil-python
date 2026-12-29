"""
Fast browser preview of the Python-side model  ->  Model.preview()

Collects nodes, elements (line / plate / solid), boundaries, loads, materials,
sections, thicknesses and groups from the library's in-memory database and writes
ONE self-contained HTML file that renders them with Three.js (WebGL).

Performance notes
    * geometry is sent as base64 binary (Float64 / Int32) - no per-item JSON parsing
    * all line elements are ONE draw call, all plates ONE, all solid skins ONE
    * solids draw only their outer skin (shared inner faces are removed)
    * node / element ID labels are GPU instanced glyphs (100k+ labels stay smooth)
    * the page renders on demand only (no idle CPU / GPU use)

Usage
    from midas_civil import *
    ...build model...
    Model.preview()                         # opens the default browser
    Model.preview("C:/temp/bridge.html")    # also keeps the file there
"""

import base64 as _b64
import datetime as _dt
import gzip as _gzip
import json as _json
import os as _os
import socket as _socket
import subprocess as _subprocess
import sys as _sys
import tempfile as _tempfile
import threading as _threading
import time as _time
import urllib.parse as _urlparse
import urllib.request as _urlreq
import uuid as _uuid
import webbrowser as _webbrowser

import numpy as _np

from ._node import Node
from ._element import Element
from ._boundary import Boundary
from ._load import Load, Load_Case
from ._material import Material
from ._section import Section
from ._thickness import Thickness
from ._group import Group


THREE_URL = "https://cdn.jsdelivr.net/npm/three@0.170.0"
"""CDN base URL of the three.js package, used with three_url="cdn" (build/ and examples/jsm/ are used)."""

_THREE_LOCAL = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "_preview_three.js")
"""Local three.js r170 + addons bundle (ES module). It is gzip + base64 embedded into every preview page,
so the page works offline and from file:// (browsers block module imports from file:// URLs)."""
_three_cache = {}


def _three_embedded():
    """gzip + base64 of the local three.js bundle (cached per session)."""
    if "b64" not in _three_cache:
        with open(_THREE_LOCAL, "rb") as fh:
            _three_cache["b64"] = _b64.b64encode(_gzip.compress(fh.read(), 9)).decode("ascii")
    return _three_cache["b64"]


_IMPORTS_CDN = """import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';"""

_IMPORTS_LOCAL = """const { THREE, OrbitControls, LineSegments2, LineSegmentsGeometry, LineMaterial } = await (async () => {
  const s = atob(document.getElementById("three-lib").textContent.trim()), n = s.length, u8 = new Uint8Array(n);
  for (let i = 0; i < n; i++) u8[i] = s.charCodeAt(i);
  const js = await new Response(new Blob([u8]).stream().pipeThrough(new DecompressionStream("gzip"))).blob();
  const url = URL.createObjectURL(new Blob([js], { type: "text/javascript" }));
  try { return await import(url); } finally { URL.revokeObjectURL(url); }
})();"""

_ELEM_TYPES = ["BEAM", "TRUSS", "TENSTR", "COMPTR", "PLATE", "WALL", "SOLID"]
_TYPE_CODE = {t: i for i, t in enumerate(_ELEM_TYPES)}

_GLOBAL_DIR = {"GX": (1.0, 0.0, 0.0), "GY": (0.0, 1.0, 0.0), "GZ": (0.0, 0.0, 1.0),
               "X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


# ------------------------------------------------------------------------------------------
#  helpers
# ------------------------------------------------------------------------------------------
class _Pack:
    """Collects typed arrays into one 8-byte aligned buffer -> gzip -> base64 (decoded with DecompressionStream)."""

    def __init__(self):
        self.parts, self.index, self.off = [], {}, 0

    def add(self, name, arr, dtype):
        a = _np.ascontiguousarray(_np.asarray(arr, dtype=_np.dtype(dtype).newbyteorder("<")))
        pad = (-self.off) % 8
        if pad:
            self.parts.append(b"\0" * pad)
            self.off += pad
        b = a.tobytes()
        self.index[name] = [self.off, len(b)]
        self.parts.append(b)
        self.off += len(b)
        return name

    def dump(self, level=6):
        raw = b"".join(self.parts)
        return {"gz": _b64.b64encode(_gzip.compress(raw, level)).decode("ascii"), "index": self.index, "raw": len(raw)}


def _f(v, default=0.0):
    try:
        x = float(v)
        return x if _np.isfinite(x) else default
    except Exception:
        return default


def _i(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _s(v):
    return "" if v is None else str(v)


def _vec3(v):
    try:
        a = [float(x) for x in v][:3]
        if len(a) == 3:
            return a
    except Exception:
        pass
    return None


def _unit(v):
    v = _vec3(v)
    if v is None:
        return None
    n = (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5
    return [v[0] / n, v[1] / n, v[2] / n] if n > 1e-12 else None


def _as_list(v):
    if isinstance(v, (list, tuple, set)):
        return list(v)
    if isinstance(v, _np.ndarray):
        return v.tolist()
    return [v]


def _ids(v):
    out = []
    for x in _as_list(v):
        if isinstance(x, (list, tuple, set, _np.ndarray)):
            out.extend(_ids(x))
        else:
            try:
                out.append(int(x))
            except Exception:
                pass
    return out


def _load_dir(elem, d, vector=None):
    """Global unit vector of a load direction string ('GZ', 'LY', 'VECTOR', ...)."""
    d = _s(d).upper()
    if d in _GLOBAL_DIR:
        return list(_GLOBAL_DIR[d])
    if d in ("LX", "LY", "LZ") and elem is not None:
        v = _unit(getattr(elem, "LOCAL" + d[1], None))
        if v is not None:
            return v
        if d == "LZ":
            v = _unit(getattr(elem, "NORMAL", None))
            if v is not None:
                return v
    if d == "VECTOR" and vector is not None:
        v = _unit(vector)
        if v is not None:
            return v
    return [0.0, 0.0, -1.0]


# ------------------------------------------------------------------------------------------
#  data collection
# ------------------------------------------------------------------------------------------
def _collect(title=None):
    warn = []

    # ---------------- nodes ----------------
    nodes = Node.nodes
    nN = len(nodes)
    nid = _np.fromiter((_i(n.ID) for n in nodes), dtype=_np.int32, count=nN)
    xyz = _np.array([(_f(n.X), _f(n.Y), _f(n.Z)) for n in nodes], dtype=_np.float64).reshape(-1, 3)
    nidx = {int(k): i for i, k in enumerate(nid)}

    # ---------------- elements ----------------
    e_id, e_type, e_mat, e_sec, e_off, e_con, e_ax = [], [], [], [], [0], [], []
    eidx = {}
    elem_obj = []
    skipped = 0
    for e in Element.elements:
        t = _TYPE_CODE.get(_s(getattr(e, "TYPE", "")).upper())
        if t is None:
            skipped += 1
            continue
        try:
            con = [nidx[int(n)] for n in _as_list(e.NODE) if int(n) != 0]
        except (KeyError, TypeError, ValueError):
            skipped += 1
            continue
        if len(con) < 2:
            skipped += 1
            continue
        eidx[_i(e.ID)] = len(e_id)
        elem_obj.append(e)
        e_id.append(_i(e.ID))
        e_type.append(t)
        e_mat.append(_i(getattr(e, "MATL", 0)))
        e_sec.append(_i(getattr(e, "SECT", 0)))
        e_con.extend(con)
        e_off.append(len(e_con))
        ax = []
        for k in ("LOCALX", "LOCALY", "LOCALZ"):
            v = _vec3(getattr(e, k, None))
            ax.extend(v if v is not None else (0.0, 0.0, 0.0))
        e_ax.extend(ax)
    if skipped:
        warn.append(f"{skipped} element(s) skipped (unknown type or missing nodes)")

    # ---------------- properties ----------------
    used_mat, used_sec, used_thk = {}, {}, {}
    for t, m, s in zip(e_type, e_mat, e_sec):
        used_mat[m] = used_mat.get(m, 0) + 1
        if t in (4, 5):
            used_thk[s] = used_thk.get(s, 0) + 1
        elif t != 6:
            used_sec[s] = used_sec.get(s, 0) + 1

    materials = []
    for m in Material.mats:
        data = getattr(m, "DATA", {}) or {}
        db = ""
        try:
            p = data.get("PARAM", [{}])[0]
            db = " ".join(_s(p.get(k, "")) for k in ("STANDARD", "DB") if p.get(k))
        except Exception:
            pass
        materials.append([_i(m.ID), _s(getattr(m, "NAME", "")), _s(getattr(m, "TYPE", "")), db])

    sections = []
    for s in Section.sect:
        sections.append([_i(s.ID), _s(getattr(s, "NAME", "")), _s(getattr(s, "TYPE", "")), _s(getattr(s, "SHAPE", ""))])

    thickness = []
    for t in Thickness.thick:
        thickness.append([_i(t.ID), _s(getattr(t, "NAME", "")), _f(getattr(t, "T_IN", 0))])

    # ---------------- groups ----------------
    sgroups = []
    for g in Group.Structure.Groups:
        sgroups.append([_s(g.NAME),
                        [nidx[i] for i in _ids(getattr(g, "NLIST", [])) if i in nidx],
                        [eidx[i] for i in _ids(getattr(g, "ELIST", [])) if i in eidx]])
    bgroups = [_s(getattr(g, "NAME", "")) for g in getattr(Group.Boundary, "Groups", [])]
    lgroups = [_s(getattr(g, "NAME", "")) for g in getattr(Group.Load, "Groups", [])]

    # ---------------- boundaries ----------------
    supports = []
    for s in Boundary.Support.sups:
        for n in _ids(s.NODE):
            if n in nidx:
                supports.append([nidx[n], _s(s.CONST), _s(getattr(s, "GROUP", ""))])

    springs = []
    for s in Boundary.PointSpring.springs:
        for n in _ids(s.NODE):
            if n in nidx:
                springs.append([nidx[n], _s(getattr(s, "TYPE", "")), _s(getattr(s, "GROUP_NAME", ""))])

    elinks = []
    for l in Boundary.ElasticLink.links:
        i, j = _i(l.I_NODE), _i(l.J_NODE)
        if i in nidx and j in nidx:
            elinks.append([nidx[i], nidx[j], _s(getattr(l, "LINK_TYPE", "")), _s(getattr(l, "GROUP_NAME", "")), _i(getattr(l, "ID", 0))])

    rlinks = []
    for l in Boundary.RigidLink.links:
        m = _i(l.M_NODE)
        sl = [nidx[s] for s in _ids(l.S_NODE) if s in nidx]
        if m in nidx and sl:
            rlinks.append([nidx[m], sl, _s(getattr(l, "GROUP_NAME", "")), _i(getattr(l, "ID", 0)), _s(getattr(l, "DOF", ""))])

    releases = []
    for r in Boundary.BeamEndRelease.releases:
        for e in _ids(r.ELEM_ID):
            if e in eidx:
                releases.append([eidx[e], _s(getattr(r, "FLAG_I", "")), _s(getattr(r, "FLAG_J", "")), _s(getattr(r, "GROUP_NAME", ""))])

    # ---------------- loads ----------------
    cases, cidx = [], {}

    def case(name):
        name = _s(name)
        if name not in cidx:
            cidx[name] = len(cases)
            cases.append([name, ""])
        return cidx[name]

    for c in Load_Case.cases:
        k = case(c.NAME)
        cases[k][1] = _s(getattr(c, "TYPE", ""))

    sw, nodal, beam, pres, spd = [], [], [], [], []
    for l in Load.SW.data:
        fv = _vec3(getattr(l, "FV", None)) or [0, 0, -1]
        sw.append([case(l.LC), fv[0], fv[1], fv[2], _s(getattr(l, "LG", ""))])

    for l in Load.Nodal.data:
        for n in _ids(l.NODE):
            if n in nidx:
                nodal.append([case(l.LCN), nidx[n], _f(l.FX), _f(l.FY), _f(l.FZ),
                              _f(l.MX), _f(l.MY), _f(l.MZ), _s(getattr(l, "LDGR", ""))])

    for l in Load.Beam.data:
        for e in _ids(l.ELEMENT):
            if e not in eidx:
                continue
            k = eidx[e]
            d = _load_dir(elem_obj[k], l.DIRECTION)
            D = [_f(x) for x in (list(getattr(l, "D", [0, 1, 0, 0])) + [0, 0, 0, 0])[:4]]
            P = [_f(x) for x in (list(getattr(l, "P", [0, 0, 0, 0])) + [0, 0, 0, 0])[:4]]
            beam.append([case(l.LCN), k, _s(l.TYPE), _s(l.DIRECTION), d[0], d[1], d[2], D, P, _s(getattr(l, "LDGR", ""))])

    for l in Load.Pressure.data:
        for e in _ids(l.ELEM):
            if e not in eidx:
                continue
            k = eidx[e]
            d = _load_dir(elem_obj[k], l.DIR, getattr(l, "VECTOR", None))
            p = [_f(x) for x in _as_list(getattr(l, "PRES", 0))] or [0.0]
            pres.append([case(l.LCN), k, _s(l.DIR), d[0], d[1], d[2], sum(p) / len(p), _s(getattr(l, "LDGR", ""))])

    for l in getattr(Load.SpDisp, "data", []):
        for n in _ids(getattr(l, "NODE", [])):
            if n in nidx:
                v = [_f(x) for x in (list(getattr(l, "VALUES", [])) + [0] * 6)[:6]]
                spd.append([case(l.LCN), nidx[n], v, _s(getattr(l, "LDGR", ""))])

    # ---------------- assemble ----------------
    pk = _Pack()
    pk.add("xyz", xyz, "f8"); pk.add("nid", nid, "i4")
    pk.add("eid", e_id, "i4"); pk.add("etype", e_type, "i4"); pk.add("emat", e_mat, "i4"); pk.add("esec", e_sec, "i4")
    pk.add("eoff", e_off, "i4"); pk.add("econ", e_con, "i4"); pk.add("eax", e_ax, "f4")
    if nN:
        lo, hi = xyz.min(axis=0), xyz.max(axis=0)
        center = ((lo + hi) / 2.0).tolist()
    else:
        center = [0.0, 0.0, 0.0]

    try:
        from . import _version_ as ver
    except Exception:
        ver = ""

    return {
        "meta": {"title": title or "MIDAS NX - Model preview", "build": "",
                 "version": ver,
                 "generated": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
        "center": center,
        "nodes": {"n": nN}, "elems": {"n": len(e_id)},
        "bin": pk.dump(),
        "types": _ELEM_TYPES,
        "materials": materials, "sections": sections, "thickness": thickness,
        "used": {"mat": used_mat, "sec": used_sec, "thk": used_thk},
        "groups": {"structure": sgroups, "boundary": bgroups, "load": lgroups},
        "supports": supports, "springs": springs, "elinks": elinks, "rlinks": rlinks, "releases": releases,
        "cases": cases,
        "loads": {"sw": sw, "nodal": nodal, "beam": beam, "pressure": pres, "spdisp": spd},
        "warnings": warn,
    }


# ------------------------------------------------------------------------------------------
#  public entry point
# ------------------------------------------------------------------------------------------
def preview(location: str = "", bOpen: bool = True, title: str = None, three_url: str = None, bLive: bool = True) -> str:
    """Write the interactive 3D preview of the current Python model to an HTML file
    and (optionally) open it in the default web browser.

    Live mode (default): the page is served by a small background server on 127.0.0.1.
    The first call opens a browser tab; every later call only refreshes the tab that is
    already open (camera, load case, selection and hidden elements are kept).

    Parameters:
        location : HTML file path. Default "" -> a file in the system temp folder.
        bOpen    : open a browser tab when no tab is showing this preview yet (default True).
        bLive    : serve the page with live refresh (default True). False -> plain file:// page.
        title    : page title (default "MIDAS CIVIL NX - Model preview").
        three_url: None  -> embed the local three.js copy (_preview_three.js): works offline (default)
                   "cdn" -> load three.js from jsDelivr (smaller HTML, needs internet)
                   other -> base URL of a three.js package served over http(s)

    Returns:
        Absolute path of the written HTML file.
    """
    data = _collect(title)
    payload = _json.dumps(data, separators=(",", ":"), default=lambda o: o.item() if hasattr(o, "item") else str(o))
    payload = payload.replace("</", "<\\/")          # never close the <script> early

    if three_url is None and _os.path.isfile(_THREE_LOCAL):
        importmap, imports, src = "", _IMPORTS_LOCAL, "the embedded local copy"
        lib = '<script id="three-lib" type="application/octet-stream">' + _three_embedded() + "</script>"
    else:
        base = (THREE_URL if three_url in (None, "", "cdn") else three_url).rstrip("/")
        importmap = ('<script type="importmap">{"imports":{"three":"%s/build/three.module.min.js",'
                     '"three/addons/":"%s/examples/jsm/"}}</script>' % (base, base))
        imports, src, lib = _IMPORTS_CDN, base, ""

    build = str(_time.time_ns())
    page = (_HTML
            .replace("__BUILD__", build)
            .replace("__TITLE__", _html_escape(data["meta"]["title"]))
            .replace("<!--__THREE_LIB__-->", lib + importmap)
            .replace("/*__THREE_IMPORTS__*/", imports)
            .replace("__THREE_SRC__", _html_escape(src))
            .replace("/*__MODEL_DATA__*/", payload.replace('"build":""', '"build":"%s"' % build, 1)))

    if not location:
        folder = _os.path.join(_tempfile.gettempdir(), "midas_preview")
        _os.makedirs(folder, exist_ok=True)
        location = _os.path.join(folder, "model_preview.html")
    else:
        location = _os.path.abspath(location)
        if _os.path.isdir(location):
            location = _os.path.join(location, "model_preview.html")
        if not location.lower().endswith((".html", ".htm")):
            location += ".html"
        _os.makedirs(_os.path.dirname(location) or ".", exist_ok=True)

    _write_atomic(location, page)

    url = None
    if bLive:
        try:
            port = _live_server(_os.path.dirname(location))
        except Exception:                                   # noqa: BLE001  - fall back to a plain file
            port = None
        if port:
            name = _os.path.basename(location)
            url = "http://127.0.0.1:%d/%s" % (port, _urlparse.quote(name))
            if _live_clients(port, name) > 0:              # a tab is open: it refreshes itself
                bOpen = False
                _say(" - - - - - - - - - - Preview updated in the browser tab - - - - - - - - - - ")
    if bOpen:
        try:
            _webbrowser.open(url or ("file:///" + location.replace("\\", "/").lstrip("/")))
        except Exception:                                   # noqa: BLE001
            pass
    return location


def _say(msg):
    try:
        from ._mapi import NX
        if NX.SHOW_OUPTUT_IN_TERMINAL:
            print(msg)
    except Exception:                                       # noqa: BLE001
        pass


def _write_atomic(path, text):
    """Write via a temp file + rename, so the live server never serves a half-written page.
    (Windows refuses the rename while the file is being read: retry, then write in place.)"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
    for _ in range(20):
        try:
            _os.replace(tmp, path)
            return
        except PermissionError:
            _time.sleep(0.05)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        _os.remove(tmp)
    except OSError:
        pass


# ------------------------------------------------------------------------------------------
#  live preview server  (stdlib only; runs detached so it outlives the Python script)
# ------------------------------------------------------------------------------------------
_LIVE_IDLE = 10 * 60          # server exits after 10 min with no open tab and no requests
_live_threads = {}            # in-process fallback servers: folder -> (port, token)
_no_proxy = _urlreq.build_opener(_urlreq.ProxyHandler({}))   # never send 127.0.0.1 through a proxy


def _live_get(port, path, timeout=0.6):
    with _no_proxy.open("http://127.0.0.1:%d%s" % (port, path), timeout=timeout) as r:
        return _json.loads(r.read().decode("utf-8"))


def _live_info_path(folder):
    key = _uuid.uuid5(_uuid.NAMESPACE_URL, _os.path.normcase(_os.path.abspath(folder))).hex[:16]
    d = _os.path.join(_tempfile.gettempdir(), "midas_preview", "servers")
    _os.makedirs(d, exist_ok=True)
    return _os.path.join(d, key + ".json")


def _live_alive(port, token):
    try:
        return _live_get(port, "/__ping").get("token") == token
    except Exception:                                       # noqa: BLE001
        return False


def _live_clients(port, name):
    try:
        return int(_live_get(port, "/__status?f=" + _urlparse.quote(name)).get("clients", 0))
    except Exception:                                       # noqa: BLE001
        return 0


def _free_port():
    s = _socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _live_server(folder):
    """Port of the live server for `folder` - reuses a running one, else starts it."""
    folder = _os.path.abspath(folder)
    info = _live_info_path(folder)
    try:
        with open(info, encoding="utf-8") as fh:
            j = _json.load(fh)
        if _live_alive(j["port"], j["token"]):
            return j["port"]
    except Exception:                                       # noqa: BLE001
        pass

    port, token = _free_port(), _uuid.uuid4().hex
    exe = _sys.executable or ""
    if _os.path.basename(exe).lower().startswith("python"):
        if _os.name == "nt":                                 # prefer pythonw.exe: no console window at all
            w = _os.path.join(_os.path.dirname(exe), "pythonw.exe")
            exe = w if _os.path.isfile(w) else exe
        kw = dict(stdin=_subprocess.DEVNULL, stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL, close_fds=True)
        if _os.name == "nt":
            kw["creationflags"] = 0x08000000 | 0x00000200   # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        _subprocess.Popen([exe, "-I", "-c", _SERVER_CODE, folder, str(port), token, str(_LIVE_IDLE)], **kw)
    else:
        # embedded Python (e.g. inside another program): run the server as a thread of this process
        ns = {"__name__": "midas_preview_server"}
        exec(_SERVER_CODE, ns)
        _threading.Thread(target=ns["run"], args=(folder, port, token, 0), daemon=True).start()

    for _ in range(100):                                     # wait up to ~5 s for it to answer
        if _live_alive(port, token):
            with open(info, "w", encoding="utf-8") as fh:
                _json.dump({"port": port, "token": token, "folder": folder}, fh)
            return port
        _time.sleep(0.05)
    return None


_SERVER_CODE = r'''
import json, os, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote


def run(root, port, token, idle):
    port, idle = int(port), float(idle)
    clients, last, lock = {}, [time.time()], threading.Lock()

    def build_of(path):                     # build id is in the first line:  <!--midas-build:123-->
        try:
            with open(path, "rb") as f:
                h = f.read(200).decode("ascii", "ignore")
        except OSError:
            return None
        i = h.find("midas-build:")
        return h[i + 12:h.find("-->", i)] if i >= 0 else ""

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            last[0] = time.time()
            u = urlparse(self.path)
            q = parse_qs(u.query)
            name = os.path.basename(unquote(q.get("f", [""])[0] if u.path.startswith("/__") else u.path))
            path = os.path.join(root, name)
            if u.path == "/__ping":
                return self.send(200, json.dumps({"token": token}))
            if u.path == "/__status":
                with lock:
                    n = clients.get(name, 0)
                return self.send(200, json.dumps({"clients": n}))
            if u.path == "/__events":
                return self.events(name, path, q.get("b", [""])[0])
            if name.lower().endswith((".html", ".htm")) and os.path.isfile(path):   # only the preview pages
                with open(path, "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            return self.send(404, b"not found", "text/plain")

        def events(self, name, path, build):          # server-sent events: 'reload' when the file changes
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.close_connection = True
            with lock:
                clients[name] = clients.get(name, 0) + 1
            try:
                mt, tick = -1, 0
                self.wfile.write(b"event: hello\ndata: 1\n\n"); self.wfile.flush()
                while True:
                    try:
                        m = os.stat(path).st_mtime_ns
                    except OSError:
                        m = None
                    if m != mt:
                        mt = m
                        b = build_of(path)
                        if b and b != build:
                            self.wfile.write(b"event: reload\ndata: " + b.encode() + b"\n\n"); self.wfile.flush()
                            build = b
                    tick += 1
                    if tick % 8 == 0:                    # keep-alive; also detects a closed tab
                        self.wfile.write(b": ping\n\n"); self.wfile.flush()
                    last[0] = time.time()
                    time.sleep(0.25)
            except (OSError, ValueError):
                pass
            finally:
                with lock:
                    clients[name] -= 1

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    if idle > 0:
        def watchdog():
            while True:
                time.sleep(5)
                with lock:
                    busy = sum(clients.values())
                if not busy and time.time() - last[0] > idle:
                    os._exit(0)
        threading.Thread(target=watchdog, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    run(*sys.argv[1:5])
'''


def _html_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


# ------------------------------------------------------------------------------------------
#  HTML / JS template
# ------------------------------------------------------------------------------------------
_HTML = r"""<!doctype html>
<!--midas-build:__BUILD__-->
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__TITLE__</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%231a73e8'/%3E%3Ctext x='8' y='12' font-size='10' text-anchor='middle' fill='white' font-family='Arial' font-weight='700'%3EM%3C/text%3E%3C/svg%3E" />
<style>
:root{
  color-scheme: light dark;
  --bg:#f4f6fa; --panel:#ffffff; --panel2:#f7f9fc; --text:#1f2430; --muted:#6a7280; --border:#dde2ea;
  --accent:#1a73e8; --accent-bg:rgba(26,115,232,.10); --hover:rgba(31,36,48,.06);
  --vp1:#eef2f8; --vp2:#cfd8e6; --sel:#ff9f1a;
}
:root[data-theme="dark"]{
  --bg:#0f131a; --panel:#161b24; --panel2:#1b2130; --text:#e9edf4; --muted:#8d97a8; --border:#2a3242;
  --accent:#5a9cf5; --accent-bg:rgba(90,156,245,.16); --hover:rgba(255,255,255,.06);
  --vp1:#2b3242; --vp2:#0d1016;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;background:var(--bg);color:var(--text);
  font:13px/1.4 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif;-webkit-font-smoothing:antialiased}
button,select,input{font:inherit;color:inherit}
.app{display:grid;grid-template-columns:var(--side,290px) 5px 1fr;grid-template-rows:44px 1fr 24px;height:100%}
header{grid-column:1/-1;display:flex;align-items:center;gap:6px;padding:0 8px;background:var(--panel);
  border-bottom:1px solid var(--border);min-width:0;overflow-x:auto;overflow-y:hidden;scrollbar-width:none}
header::-webkit-scrollbar{display:none}
header > *{flex:none} header > .grow{flex:1 1 0;min-width:8px}
.brand{display:flex;align-items:center;gap:8px;font-weight:700;white-space:nowrap;padding-right:6px}
.brand .logo{width:22px;height:22px;border-radius:5px;background:linear-gradient(135deg,#1a73e8,#7fb2f5);
  display:grid;place-items:center;color:#fff;font-size:12px;font-weight:800}
.sep{width:1px;height:22px;background:var(--border);flex:none;margin:0 3px}
.tb{display:flex;gap:2px;flex:none}
.btn{height:28px;min-width:28px;padding:0 8px;border:1px solid transparent;border-radius:6px;background:transparent;
  display:inline-flex;align-items:center;gap:5px;cursor:pointer;white-space:nowrap;color:var(--muted)}
.btn:hover{background:var(--hover);color:var(--text)}
.btn[aria-pressed="true"]{background:var(--accent-bg);color:var(--accent);border-color:transparent}
.btn svg{width:15px;height:15px;flex:none}
.btn .sw{width:10px;height:10px;border-radius:2px;flex:none}
select.sel{height:28px;border:1px solid var(--border);border-radius:6px;background:var(--panel);padding:0 6px;max-width:170px}
.lbl{color:var(--muted);font-size:12px;white-space:nowrap}
.grow{flex:1}
input[type=range]{width:80px;accent-color:var(--accent)}
@media (max-width:1880px){ #tb-show .btn span{display:none} #tb-show .btn{padding:0 6px} }
@media (max-width:1100px){ .brand span, header .lbl{display:none} }

/* sidebar */
aside{background:var(--panel);border-right:1px solid var(--border);display:flex;flex-direction:column;min-height:0;min-width:0}
.search{padding:8px;border-bottom:1px solid var(--border);display:flex;gap:6px}
.search input{flex:1;min-width:0;height:28px;border:1px solid var(--border);border-radius:6px;background:var(--panel2);padding:0 8px;outline:none}
.search input:focus{border-color:var(--accent)}
.tree{flex:1;overflow:auto;padding:4px 0 10px;user-select:none}
.tn{display:flex;align-items:center;gap:4px;height:24px;padding-right:8px;cursor:pointer;white-space:nowrap}
.tn:hover{background:var(--hover)}
.tn.active{background:var(--accent-bg)}
.tn .tw{width:16px;height:16px;flex:none;display:grid;place-items:center;color:var(--muted);transition:transform .12s}
.tn.open > .tw{transform:rotate(90deg)}
.tn .tw.leaf{visibility:hidden}
.tn input[type=checkbox]{margin:0 2px 0 0;accent-color:var(--accent);flex:none}
.tn .sw{width:10px;height:10px;border-radius:2px;flex:none;border:1px solid rgba(0,0,0,.15)}
.tn .nm{overflow:hidden;text-overflow:ellipsis;flex:1;min-width:0}
.tn .nm small{color:var(--muted)}
.tn .ct{color:var(--muted);font-size:11.5px;font-variant-numeric:tabular-nums}
.tn.hd{font-weight:600}
.tn .act{display:none;color:var(--muted);padding:0 3px;border-radius:4px}
.tn:hover .act{display:inline-block}
.tn .act:hover{color:var(--accent);background:var(--accent-bg)}
.kids{display:none}
.kids.open{display:block}
.vsplit{cursor:col-resize;background:transparent}
.vsplit:hover{background:var(--accent-bg)}

/* viewport */
.vp{position:relative;min-width:0;min-height:0;background:radial-gradient(ellipse at 50% 35%,var(--vp1),var(--vp2))}
#cv{position:absolute;inset:0;width:100%;height:100%;display:block;outline:none}
.tip{position:absolute;pointer-events:none;padding:3px 7px;border-radius:5px;background:rgba(20,24,32,.88);color:#fff;
  font-size:12px;white-space:nowrap;transform:translate(12px,12px);display:none;z-index:5}
.card{position:absolute;right:10px;bottom:10px;width:290px;max-height:55%;overflow:auto;background:var(--panel);
  border:1px solid var(--border);border-radius:10px;box-shadow:0 8px 28px rgba(0,0,0,.18);display:none;z-index:4}
.card h4{margin:0;padding:8px 10px;font-size:13px;border-bottom:1px solid var(--border);display:flex;align-items:center;gap:6px}
.card h4 .x{margin-left:auto;cursor:pointer;color:var(--muted);padding:0 4px}
.card table{width:100%;border-collapse:collapse;font-size:12.5px}
.card td{padding:3px 10px;border-bottom:1px solid var(--border);vertical-align:top}
.card td:first-child{color:var(--muted);width:42%;white-space:nowrap}
.card .acts{display:flex;gap:4px;padding:8px 10px;flex-wrap:wrap}
.card .acts .btn{border:1px solid var(--border);color:var(--text)}
.legend{position:absolute;left:10px;top:10px;background:var(--panel);border:1px solid var(--border);border-radius:8px;
  padding:6px 8px;font-size:12px;max-height:45%;overflow:auto;display:none;z-index:3;box-shadow:0 4px 14px rgba(0,0,0,.1)}
.legend div{display:flex;align-items:center;gap:6px;white-space:nowrap;line-height:18px}
.legend .sw{width:10px;height:10px;border-radius:2px}
.overlay{position:absolute;inset:0;display:grid;place-items:center;text-align:center;color:var(--muted);z-index:6}
.overlay b{display:block;font-size:16px;color:var(--text);margin-bottom:4px}
.pop{position:absolute;top:46px;background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:10px;z-index:20;
  box-shadow:0 8px 24px rgba(0,0,0,.18);display:none;min-width:230px}
.pop .row{display:flex;align-items:center;gap:8px;justify-content:space-between;margin:4px 0}
.pop .row span{color:var(--muted);font-size:12px}
.pop .row input[type=range]{width:120px}
footer{grid-column:1/-1;display:flex;align-items:center;gap:14px;padding:0 10px;background:var(--panel);border-top:1px solid var(--border);
  color:var(--muted);font-size:11.5px;white-space:nowrap;overflow:hidden}
footer .warn{color:#c77700}
#f-live{display:none;align-items:center;gap:5px}
#f-live i{width:7px;height:7px;border-radius:50%;background:#2fb344;display:inline-block}
#f-live.off i{background:#a0a7b4}
.kbd{display:inline-block;border:1px solid var(--border);border-radius:3px;padding:0 4px;font-size:11px;margin:0 1px}
</style>
</head>
<body>
<div class="app" id="app">
  <header>
    <div class="brand"><div class="logo">M</div><span id="title-text"></span></div>
    <div class="sep"></div>
    <div class="tb" id="tb-show"></div>
    <div class="sep"></div>
    <span class="lbl">Color</span>
    <select class="sel" id="color-by" title="Colour elements by">
      <option value="sect">Section / Thickness</option><option value="mat">Material</option><option value="type">Element type</option>
      <option value="mono">Single colour</option>
    </select>
    <span class="lbl">Load case</span>
    <select class="sel" id="lc-sel" title="Load case shown"></select>
    <div class="sep"></div>
    <div class="tb">
      <button class="btn" id="v-iso" title="Isometric view (0)">Iso</button>
      <button class="btn" id="v-top" title="Top view, XY (7)">Top</button>
      <button class="btn" id="v-front" title="Front view, XZ (1)">Front</button>
      <button class="btn" id="v-side" title="Side view, YZ (3)">Side</button>
      <button class="btn" id="v-fit" title="Fit all / selection (F)"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M2 6V2h4M10 2h4v4M14 10v4h-4M6 14H2v-4"/></svg>Fit</button>
      <button class="btn" id="v-persp" aria-pressed="false" title="Perspective camera (P)">Persp</button>
    </div>
    <div class="grow"></div>
    <button class="btn" id="b-settings" title="Display settings"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2 4h7M12 4h2M2 12h3M8 12h6"/><circle cx="10.5" cy="4" r="1.6"/><circle cx="6.5" cy="12" r="1.6"/></svg>Display</button>
    <button class="btn" id="b-shot" title="Save a PNG screenshot"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="2" y="4.5" width="12" height="9" rx="1.5"/><circle cx="8" cy="9" r="2.4"/><path d="M5.5 4.5 6.5 2.5h3l1 2"/></svg></button>
    <button class="btn" id="b-theme" title="Light / dark"><svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M13.5 9.5A5.5 5.5 0 1 1 6.5 2.5a4.5 4.5 0 0 0 7 7z"/></svg></button>
  </header>

  <aside id="side">
    <div class="search">
      <input id="find" placeholder="Find:  n12   e305   g Girder" title="n<ID> node · e<ID> element · g<name> group · plain number = element, then node" />
      <button class="btn" id="b-showall" title="Show all hidden elements (Shift+H)">Show all</button>
    </div>
    <div class="tree" id="tree"></div>
  </aside>
  <div class="vsplit" id="vsplit"></div>

  <div class="vp" id="vp">
    <canvas id="cv" tabindex="0"></canvas>
    <div class="tip" id="tip"></div>
    <div class="legend" id="legend"></div>
    <div class="card" id="card"><h4><span id="card-title"></span><span class="x" id="card-x" title="Clear selection (Esc)">✕</span></h4>
      <table id="card-tbl"></table><div class="acts" id="card-acts"></div></div>
    <div class="overlay" id="overlay"><div><b>Loading 3D viewer…</b><span id="overlay-msg">three.js is loaded from the internet the first time.</span></div></div>
    <div class="pop" id="settings" style="right:80px">
      <div class="row"><span>Label size</span><input type="range" id="s-label" min="0.6" max="3" step="0.1" value="1"></div>
      <div class="row"><span>Node size</span><input type="range" id="s-node" min="2" max="14" step="1" value="5"></div>
      <div class="row"><span>Line width</span><input type="range" id="s-line" min="1" max="8" step="0.5" value="2.5"></div>
      <div class="row"><span>Symbol size</span><input type="range" id="s-sym" min="6" max="30" step="1" value="13"></div>
      <div class="row"><span>Load scale</span><input type="range" id="s-load" min="0.2" max="4" step="0.1" value="1"></div>
      <div class="row"><span>Plate opacity</span><input type="range" id="s-op" min="0.15" max="1" step="0.05" value="1"></div>
      <div class="row"><span>Shrink elements</span><input type="range" id="s-shrink" min="0" max="0.4" step="0.02" value="0"></div>
      <div class="row"><span>Hide labels that don't fit</span><input type="checkbox" id="s-lod" checked></div>
    </div>
  </div>
  <footer><span id="f-counts"></span><span id="f-hover"></span><span class="grow"></span><span id="f-warn" class="warn"></span><span id="f-live" title="Re-run Model.preview() in Python to update this page"><i></i><span>Live</span></span>
    <span><span class="kbd">LMB</span> rotate <span class="kbd">RMB</span>/<span class="kbd">MMB</span> pan <span class="kbd">Wheel</span> zoom · <span class="kbd">F</span> fit <span class="kbd">H</span> hide <span class="kbd">I</span> isolate <span class="kbd">Esc</span> clear</span>
    <span id="f-meta"></span></footer>
</div>

<script id="model-data" type="application/json">/*__MODEL_DATA__*/</script>
<!--__THREE_LIB__-->
<script>
  // shown if the module below never starts (no internet / blocked CDN)
  window.__viewerStarted = false;
  setTimeout(function(){ if(!window.__viewerStarted){ var m=document.getElementById('overlay-msg');
    if(m) m.innerHTML='Could not start the 3D viewer (three.js from __THREE_SRC__).<br>Use a current Chrome / Edge / Firefox, or try <code>Model.preview(three_url="cdn")</code>.'; } }, 12000);
</script>
<script type="module">
/*__THREE_IMPORTS__*/
window.__viewerStarted = true;

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const store = { get(k, d) { try { const v = localStorage.getItem("midas-preview:" + k); return v === null ? d : JSON.parse(v); } catch (e) { return d; } },
                set(k, v) { try { localStorage.setItem("midas-preview:" + k, JSON.stringify(v)); } catch (e) {} } };
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);

// =====================================================================================
//  data
// =====================================================================================
const D = JSON.parse($("model-data").textContent);
const BIN = await (async () => {
  const s = atob(D.bin.gz), n = s.length, u8 = new Uint8Array(n);
  for (let i = 0; i < n; i++) u8[i] = s.charCodeAt(i);
  const stream = new Blob([u8]).stream().pipeThrough(new DecompressionStream("gzip"));
  return await new Response(stream).arrayBuffer();
})();
const arr = (name, T) => { const [o, len] = D.bin.index[name]; return new T(BIN, o, len / T.BYTES_PER_ELEMENT); };
const C0 = D.center;
const NN = D.nodes.n, NE = D.elems.n;
const nodeId = arr("nid", Int32Array), nodeXYZ64 = arr("xyz", Float64Array);
const P = new Float32Array(NN * 3);                      // node positions relative to the model centre
for (let i = 0; i < NN; i++) { P[3*i] = nodeXYZ64[3*i] - C0[0]; P[3*i+1] = nodeXYZ64[3*i+1] - C0[1]; P[3*i+2] = nodeXYZ64[3*i+2] - C0[2]; }
const eId = arr("eid", Int32Array), eType = arr("etype", Int32Array), eMat = arr("emat", Int32Array),
      eSec = arr("esec", Int32Array), eOff = arr("eoff", Int32Array), eCon = arr("econ", Int32Array),
      eAx = arr("eax", Float32Array);
const TYPES = D.types;                                     // BEAM TRUSS TENSTR COMPTR PLATE WALL SOLID
const isLine = (t) => t <= 3, isPlate = (t) => t === 4 || t === 5, isSolid = (t) => t === 6;
const nodeIndex = new Map(); for (let i = 0; i < NN; i++) nodeIndex.set(nodeId[i], i);
const elemIndex = new Map(); for (let i = 0; i < NE; i++) elemIndex.set(eId[i], i);
const matName = new Map(D.materials.map((m) => [m[0], m])), secName = new Map(D.sections.map((s) => [s[0], s])),
      thkName = new Map(D.thickness.map((t) => [t[0], t]));
const propKey = (e) => (isPlate(eType[e]) ? "T" : isSolid(eType[e]) ? "M" : "S") + (isSolid(eType[e]) ? eMat[e] : eSec[e]);

// model size
let R = 1;
{ let lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < NN; i++) for (let k = 0; k < 3; k++) { const v = P[3*i+k]; if (v < lo[k]) lo[k] = v; if (v > hi[k]) hi[k] = v; }
  if (NN) R = Math.max(1e-3, 0.5 * Math.hypot(hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2])); }
let zMin = 0; if (NN) { zMin = Infinity; for (let i = 0; i < NN; i++) if (P[3*i+2] < zMin) zMin = P[3*i+2]; }

// node -> elements adjacency (for node info + filtering)
const nodeElemCount = new Int32Array(NN);
for (let e = 0; e < NE; e++) for (let k = eOff[e]; k < eOff[e+1]; k++) nodeElemCount[eCon[k]]++;

// =====================================================================================
//  colours
// =====================================================================================
const PALETTE = ["#0BAEEE", "#3D5AFF", "#8344F8", "#D858FF", "#3FBE50", "#CC4848", "#F28C28", "#14A39A", "#C9A227", "#5C7CFA",
                 "#E64980", "#2F9E44", "#845EF7", "#1098AD", "#F76707", "#7048E8", "#0CA678", "#D6336C", "#4C6EF5", "#AE3EC9"];
const PLATE_PAL = ["#8ec5ff", "#ffc078", "#8ce99a", "#ffa8a8", "#d0bfff", "#63e6be", "#ffd43b", "#a5d8ff", "#e599f7", "#c0eb75", "#ffb8a0", "#99e9f2"];
const SOLID_PAL = ["#c9b28f", "#a9bfa0", "#c4a3a8", "#a7b4d6", "#d8c37a", "#b0a3d4", "#9fc9c0", "#d6a98c"];
const MAT_PAL = ["#4dabf7", "#ff922b", "#51cf66", "#f06595", "#9775fa", "#20c997", "#fcc419", "#ff6b6b", "#748ffc", "#a9e34b", "#e599f7", "#3bc9db"];
const TYPE_COL = ["#1f77d0", "#18a058", "#c2410c", "#9333ea", "#7fb0f0", "#e0b84a", "#b9aa94"];
const pal = (arr, k) => arr[((k % arr.length) + arr.length) % arr.length];
const palColor = (k) => pal(PALETTE, k);
function colorKey(e, mode) {
  if (mode === "mat") return "m" + eMat[e];
  if (mode === "type") return "t" + eType[e];
  if (mode === "mono") return "x";
  return propKey(e);
}
function colorOfKey(key) {
  const c = key[0], n = parseInt(key.slice(1)) || 0;
  if (c === "t") return TYPE_COL[n] || "#888";
  if (c === "x") return "#3d7be0";
  if (c === "m") return pal(MAT_PAL, n - 1);
  if (c === "T") return pal(PLATE_PAL, n - 1);
  if (c === "M") return pal(SOLID_PAL, n - 1);
  return palColor(n - 1);
}

// =====================================================================================
//  renderer / cameras / controls
// =====================================================================================
const canvas = $("cv"), vp = $("vp");
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.setClearColor(0x000000, 0);
const scene = new THREE.Scene();
const R0 = R * 1.2;
const ortho = new THREE.OrthographicCamera(-R0, R0, R0, -R0, -R * 200, R * 200);
const persp = new THREE.PerspectiveCamera(40, 1, R * 0.002, R * 400);
let camera = ortho;
const hemi = new THREE.HemisphereLight(0xffffff, 0x8890a0, 1.6); scene.add(hemi);
const dirLight = new THREE.DirectionalLight(0xffffff, 1.4);
let controls;
function makeControls() {
  if (controls) controls.dispose();
  controls = new OrbitControls(camera, canvas);
  controls.enableDamping = false;
  controls.zoomToCursor = true;
  controls.screenSpacePanning = true;
  controls.rotateSpeed = 0.9;
  controls.mouseButtons = { LEFT: THREE.MOUSE.ROTATE, MIDDLE: THREE.MOUSE.PAN, RIGHT: THREE.MOUSE.PAN };
  controls.addEventListener("change", onCamChange);
  controls.addEventListener("start", () => { dragging = true; hideTip(); });
  controls.addEventListener("end", () => { dragging = false; });
}
let dragging = false;
camera.add(dirLight); dirLight.position.set(0.3, 0.6, 1); scene.add(camera);

let W = 1, H = 1;
const lineMats = [];                     // LineMaterials need the viewport size
const sizeUniforms = { uRes: { value: new THREE.Vector2(1, 1) }, uDpr: { value: renderer.getPixelRatio() } };
function resize() {
  const r = vp.getBoundingClientRect();
  W = Math.max(1, r.width); H = Math.max(1, r.height);
  renderer.setSize(W, H, false);
  const a = W / H;
  ortho.left = -R0 * a; ortho.right = R0 * a; ortho.top = R0; ortho.bottom = -R0; ortho.updateProjectionMatrix();
  persp.aspect = a; persp.updateProjectionMatrix();
  sizeUniforms.uRes.value.set(W, H);
  for (const m of lineMats) m.resolution.set(W, H);
  requestRender();
}

// render on demand
let needRender = false;
function requestRender() { if (!needRender) { needRender = true; requestAnimationFrame(render); } }
function render() {
  needRender = false;
  renderer.setScissorTest(false);
  renderer.setViewport(0, 0, W, H);
  renderer.render(scene, camera);
  renderTriad();
}
function onCamChange() { updateWpp(); edgeLod(); requestRender(); }
let meanEdge = { plate: 0, solid: 0, all: 0 };
{ let sum = 0, m = 0; const step = Math.max(1, Math.floor(NE / 20000)); for (let e = 0; e < NE; e += step) { sum += elemSize(e); m++; } meanEdge.all = m ? sum / m : R; }
function edgeLod() {
  const wpp = camera.isOrthographicCamera ? (camera.top - camera.bottom) / camera.zoom / H
                                          : camera.position.distanceTo(controls.target) * 2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / H;
  const op = (L) => Math.max(0, Math.min(1, (L / wpp - 3) / 9));      // 3 px -> invisible, 12 px -> full
  for (const [o, L, base] of [[layers.plateEdges, meanEdge.plate, 0.55], [layers.solidEdges, meanEdge.solid, 0.6]]) {
    if (!o) continue; const a = op(L) * base; o.material.opacity = a; o.visible = a > 0.02;
  }
  if (layers.nodes) {                                                  // node dots shrink / vanish on dense meshes
    const px = meanEdge.all / wpp, sz = Math.min(settings.node, px * 0.3);
    layers.nodes.material.uniforms.uSize.value = Math.max(sz, 2);
    layers.nodes.visible = show.nodes && (px > 7 || NN < 3000);
  }
}

// =====================================================================================
//  shaders: round / symbol points  +  instanced glyph labels
// =====================================================================================
const POINT_VS = `
uniform float uSize; uniform vec2 uRes; uniform float uDpr; uniform vec2 uOff;
attribute vec3 color; attribute float shape;
varying vec3 vColor; varying float vShape;
void main(){
  vec4 c = projectionMatrix * modelViewMatrix * vec4(position,1.0);
  c.xy += uOff * 2.0 / uRes * c.w;
  gl_Position = c; gl_PointSize = uSize * uDpr; vColor = color; vShape = shape;
}`;
const POINT_FS = `
varying vec3 vColor; varying float vShape;
void main(){
  vec2 p = gl_PointCoord * 2.0 - 1.0; p.y = -p.y;
  float inside, edge; int s = int(vShape + 0.5);
  if (s == 1) {            // triangle, apex up  (pinned support)
    float w = (1.0 - p.y) * 0.5;  inside = step(abs(p.x), w) * step(-0.95, p.y) * step(p.y, 1.0);
    edge = inside * (1.0 - step(abs(p.x), w - 0.22) * step(-0.72, p.y) * step(p.y, 0.62));
  } else if (s == 2) {     // square (fixed support)
    inside = step(abs(p.x), 0.86) * step(abs(p.y), 0.86);
    edge = inside * (1.0 - step(abs(p.x), 0.62) * step(abs(p.y), 0.62));
  } else if (s == 3) {     // ring (partial support / release)
    float r = length(p); inside = step(r, 0.95) * step(0.45, r); edge = 0.0;
  } else if (s == 4) {     // diamond (spring)
    float d = abs(p.x) + abs(p.y); inside = step(d, 1.0); edge = inside * step(0.66, d);
  } else {                 // round dot
    float r = length(p); inside = step(r, 1.0); edge = inside * step(0.7, r);
  }
  if (inside < 0.5) discard;
  gl_FragColor = vec4(mix(vColor, vColor * 0.45, edge), 1.0);
}`;
function pointsMaterial(size, opts = {}) {
  return new THREE.ShaderMaterial({
    uniforms: { uSize: { value: size }, uOff: { value: new THREE.Vector2(...(opts.off || [0, 0])) }, uRes: sizeUniforms.uRes, uDpr: sizeUniforms.uDpr },
    vertexShader: POINT_VS, fragmentShader: POINT_FS,
    depthTest: opts.depthTest !== false, depthWrite: opts.depthTest !== false, transparent: false,
  });
}
function makePoints(pos, colors, shapes, mat) {
  const g = new THREE.BufferGeometry();
  g.setAttribute("position", new THREE.BufferAttribute(pos, 3));
  g.setAttribute("color", new THREE.BufferAttribute(colors, 3));
  g.setAttribute("shape", new THREE.BufferAttribute(shapes, 1));
  g.computeBoundingSphere();
  return new THREE.Points(g, mat);
}

// ---- glyph atlas for labels (digits + a few symbols) ----
const GLYPHS = "0123456789-.+e";
const GL_N = GLYPHS.length, GL_W = 40, GL_H = 56;
const atlas = (() => {
  const c = document.createElement("canvas"); c.width = GL_W * GL_N; c.height = GL_H;
  const x = c.getContext("2d");
  x.font = "700 42px 'Segoe UI', Arial, sans-serif"; x.textAlign = "center"; x.textBaseline = "middle";
  x.lineJoin = "round"; x.lineWidth = 10; x.strokeStyle = "rgb(0,255,0)"; x.fillStyle = "rgb(255,0,0)";
  for (let i = 0; i < GL_N; i++) x.strokeText(GLYPHS[i], GL_W * (i + 0.5), GL_H * 0.54);
  for (let i = 0; i < GL_N; i++) x.fillText(GLYPHS[i], GL_W * (i + 0.5), GL_H * 0.54);
  const t = new THREE.CanvasTexture(c); t.minFilter = THREE.LinearMipmapLinearFilter; t.generateMipmaps = true; t.anisotropy = 4;
  return t;
})();
const LABEL_VS = `
uniform vec2 uRes; uniform float uSize; uniform vec2 uOff; uniform float uAlign; uniform vec3 uWpp; // ortho wpp, persp k, isOrtho
attribute vec3 aPos; attribute vec4 aInfo;     // glyph, index in string, string length, world span (room for the label)
varying vec2 vUv;
void main(){
  vec4 c = projectionMatrix * modelViewMatrix * vec4(aPos, 1.0);
  float cw = uSize * 0.62;
  float wpp = uWpp.z > 0.5 ? uWpp.x : c.w * uWpp.y;            // world units per screen pixel here
  if (aInfo.w < wpp * (aInfo.z * cw * 0.95 + 4.0)) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); return; }   // no room: hide
  vec2 px = vec2((aInfo.y - aInfo.z * uAlign) * cw + position.x * cw, (position.y - 0.5) * uSize * 1.15) + uOff;
  c.xy += px * 2.0 / uRes * c.w;
  gl_Position = c;
  vUv = vec2((aInfo.x + 0.08 + position.x * 0.84) / ${GL_N}.0, position.y);
}`;
const LABEL_FS = `
uniform sampler2D uTex; uniform vec3 uColor; uniform vec3 uOutline;
varying vec2 vUv;
void main(){ vec4 t = texture2D(uTex, vUv); float a = max(t.r, t.g); if (a < 0.06) discard;
  gl_FragColor = vec4(mix(uOutline, uColor, smoothstep(0.25, 0.75, t.r)), a); }`;
const labelUniforms = { uSize: { value: 11 }, uOutline: { value: new THREE.Color(1, 1, 1) }, uWpp: { value: new THREE.Vector3(0, 0, 1) } };
function updateWpp() {
  const u = labelUniforms.uWpp.value;
  if (!settings.lod) { u.set(0, 0, 1); return; }                 // wpp = 0 -> every label fits
  if (camera.isOrthographicCamera) u.set((camera.top - camera.bottom) / camera.zoom / H, 0, 1);
  else u.set(0, 2 * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / H, 0);
}
const quadPos = new Float32Array([0, 0, 0, 1, 0, 0, 1, 1, 0, 0, 1, 0]);
function makeLabels(anchors /*Float32Array xyz*/, texts /*string[]*/, color, align, off, spans /*world room per label, optional*/) {
  let n = 0; for (const t of texts) n += t.length;
  if (!n) return null;
  const aPos = new Float32Array(n * 3), aInfo = new Float32Array(n * 4);
  let k = 0;
  for (let i = 0; i < texts.length; i++) {
    const t = texts[i], L = t.length;
    for (let j = 0; j < L; j++, k++) {
      aPos[3*k] = anchors[3*i]; aPos[3*k+1] = anchors[3*i+1]; aPos[3*k+2] = anchors[3*i+2];
      const gi = GLYPHS.indexOf(t[j]);
      aInfo[4*k] = gi < 0 ? 10 : gi; aInfo[4*k+1] = j; aInfo[4*k+2] = L; aInfo[4*k+3] = spans ? spans[i] : 1e30;
    }
  }
  const g = new THREE.InstancedBufferGeometry();
  g.setAttribute("position", new THREE.BufferAttribute(quadPos, 3));
  g.setIndex([0, 1, 2, 0, 2, 3]);
  g.setAttribute("aPos", new THREE.InstancedBufferAttribute(aPos, 3));
  g.setAttribute("aInfo", new THREE.InstancedBufferAttribute(aInfo, 4));
  g.instanceCount = n;
  const m = new THREE.ShaderMaterial({
    uniforms: { uTex: { value: atlas }, uColor: { value: new THREE.Color(color) }, uOutline: labelUniforms.uOutline,
                uSize: labelUniforms.uSize, uWpp: labelUniforms.uWpp, uRes: sizeUniforms.uRes, uAlign: { value: align }, uOff: { value: new THREE.Vector2(...off) } },
    vertexShader: LABEL_VS, fragmentShader: LABEL_FS, transparent: true, depthTest: false, depthWrite: false,
  });
  const mesh = new THREE.Mesh(g, m); mesh.frustumCulled = false; mesh.renderOrder = 20;
  return mesh;
}

// ---- fat lines ----
function makeFatLines(pos, colors, width, opts = {}) {
  if (!pos.length) return null;
  const g = new LineSegmentsGeometry(); g.setPositions(pos); if (colors) g.setColors(colors);
  const m = new LineMaterial({ color: opts.color ?? 0xffffff, vertexColors: !!colors, linewidth: width, worldUnits: false,
    dashed: !!opts.dashed, dashSize: opts.dash || 1, gapSize: opts.gap || 1, depthTest: opts.depthTest !== false,
    transparent: !!opts.transparent, opacity: opts.opacity ?? 1 });
  m.resolution.set(W, H); lineMats.push(m);
  const l = new LineSegments2(g, m);
  if (opts.dashed) l.computeLineDistances();
  return l;
}
function disposeObj(o) {
  if (!o) return;
  o.parent && o.parent.remove(o);
  o.traverse((c) => { c.geometry && c.geometry.dispose();
    if (c.material) { const i = lineMats.indexOf(c.material); if (i >= 0) lineMats.splice(i, 1); c.material.dispose(); } });
}

// =====================================================================================
//  state
// =====================================================================================
const show = Object.assign({ nodes: true, nid: false, eid: false, plates: true, supports: true, springs: true,
  elinks: true, rlinks: true, releases: false, loads: true, values: false, axes: false, grid: true },
  store.get("show", {}));
let colorBy = store.get("colorBy", "sect");
const settings = Object.assign({ label: 1, node: 5, line: 2.5, sym: 13, load: 1, op: 1, shrink: 0, lod: true }, store.get("settings", {}));
const hiddenElem = new Uint8Array(NE);                 // per element: hidden by user (H / isolate)
const catOff = { type: new Set(), mat: new Set(), prop: new Set() };   // categories switched off in the tree
let activeCase = D.cases.length ? 0 : -1;              // -1 = none, -2 = all
const sel = { nodes: new Set(), elems: new Set() };
const visElem = new Uint8Array(NE), visNode = new Uint8Array(NN);
const layers = {};                                      // name -> Object3D
const pick = { lineSeg2Elem: null, tri2Elem: null, solidTri2Elem: null, lineObj: null, plateObj: null, solidObj: null, nodeObj: null };

function computeVisibility() {
  let anyHidden = false;
  for (let e = 0; e < NE; e++) {
    const v = !hiddenElem[e] && !catOff.type.has(eType[e]) && !catOff.mat.has(eMat[e]) && !catOff.prop.has(propKey(e));
    visElem[e] = v ? 1 : 0; if (!v) anyHidden = true;
  }
  if (!anyHidden) { visNode.fill(1); return; }
  visNode.fill(0);
  for (let e = 0; e < NE; e++) if (visElem[e]) for (let k = eOff[e]; k < eOff[e+1]; k++) visNode[eCon[k]] = 1;
}

// element centroid, characteristic length
function centroid(e, out) {
  out[0] = out[1] = out[2] = 0; const a = eOff[e], b = eOff[e+1], n = b - a;
  for (let k = a; k < b; k++) { const i = eCon[k]; out[0] += P[3*i]; out[1] += P[3*i+1]; out[2] += P[3*i+2]; }
  out[0] /= n; out[1] /= n; out[2] /= n; return out;
}
function elemSize(e) {
  const a = eOff[e], i = eCon[a], j = eCon[a + 1];
  let L = Math.hypot(P[3*j]-P[3*i], P[3*j+1]-P[3*i+1], P[3*j+2]-P[3*i+2]);
  if (eOff[e+1] - a > 2) { const k = eCon[a + 2]; L = Math.max(L, Math.hypot(P[3*k]-P[3*j], P[3*k+1]-P[3*j+1], P[3*k+2]-P[3*j+2])); }
  return L;
}

// =====================================================================================
//  geometry builders
// =====================================================================================
const SOLID_FACES = {
  4: [[0, 2, 1], [0, 1, 3], [1, 2, 3], [2, 0, 3]],
  6: [[0, 2, 1], [3, 4, 5], [0, 1, 4, 3], [1, 2, 5, 4], [2, 0, 3, 5]],
  8: [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]],
};
const tmpC = [0, 0, 0];
function vtx(i, e, out, o) {          // node position with optional shrink toward the element centroid
  const s = settings.shrink;
  if (s > 0) { centroid(e, tmpC); out[o] = P[3*i] + (tmpC[0] - P[3*i]) * s; out[o+1] = P[3*i+1] + (tmpC[1] - P[3*i+1]) * s; out[o+2] = P[3*i+2] + (tmpC[2] - P[3*i+2]) * s; }
  else { out[o] = P[3*i]; out[o+1] = P[3*i+1]; out[o+2] = P[3*i+2]; }
}

function buildElements() {
  for (const k of ["lines", "plates", "plateEdges", "solids", "solidEdges"]) { disposeObj(layers[k]); layers[k] = null; }
  const col = new THREE.Color();
  const cache = new Map();
  const rgb = (e) => { const k = colorKey(e, colorBy); let c = cache.get(k); if (!c) { col.set(colorOfKey(k)); c = [col.r, col.g, col.b]; cache.set(k, c); } return c; };

  // ---------- line elements: one fat-line draw call ----------
  let nl = 0; for (let e = 0; e < NE; e++) if (visElem[e] && isLine(eType[e])) nl++;
  const lp = new Float32Array(nl * 6), lc = new Float32Array(nl * 6), l2e = new Int32Array(nl);
  let q = 0;
  for (let e = 0; e < NE; e++) {
    if (!visElem[e] || !isLine(eType[e])) continue;
    const a = eOff[e]; vtx(eCon[a], e, lp, 6*q); vtx(eCon[a+1], e, lp, 6*q + 3);
    const c = rgb(e); lc.set(c, 6*q); lc.set(c, 6*q + 3); l2e[q] = e; q++;
  }
  layers.lines = makeFatLines(lp, lc, settings.line);
  if (layers.lines) scene.add(layers.lines);
  pick.lineObj = layers.lines; pick.lineSeg2Elem = l2e;

  // ---------- plates: one mesh + one edge set ----------
  let nt = 0, ne = 0;
  for (let e = 0; e < NE; e++) if (visElem[e] && isPlate(eType[e])) { const n = eOff[e+1] - eOff[e]; nt += n - 2; ne += n; }
  const pp = new Float32Array(nt * 9), pc = new Float32Array(nt * 9), t2e = new Int32Array(nt), ep = new Float32Array(ne * 6);
  let t = 0, g = 0; const v = new Float32Array(12);
  for (let e = 0; e < NE; e++) {
    if (!visElem[e] || !isPlate(eType[e])) continue;
    const a = eOff[e], n = eOff[e+1] - a;
    for (let k = 0; k < n; k++) vtx(eCon[a + k], e, v, 3*k);
    const c = rgb(e);
    for (let k = 1; k < n - 1; k++) {
      pp.set(v.subarray(0, 3), 9*t); pp.set(v.subarray(3*k, 3*k + 3), 9*t + 3); pp.set(v.subarray(3*k + 3, 3*k + 6), 9*t + 6);
      for (let m = 0; m < 3; m++) pc.set(c, 9*t + 3*m); t2e[t++] = e;
    }
    for (let k = 0; k < n; k++) { ep.set(v.subarray(3*k, 3*k + 3), 6*g); ep.set(v.subarray(3*((k+1)%n), 3*((k+1)%n) + 3), 6*g + 3); g++; }
  }
  if (nt) {
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(pp, 3)); geo.setAttribute("color", new THREE.BufferAttribute(pc, 3));
    geo.computeVertexNormals(); geo.computeBoundingSphere();
    const m = new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1,
      transparent: settings.op < 1, opacity: settings.op, depthWrite: settings.op >= 1 });
    layers.plates = new THREE.Mesh(geo, m); layers.plates.visible = show.plates; scene.add(layers.plates);
    const eg = new THREE.BufferGeometry(); eg.setAttribute("position", new THREE.BufferAttribute(ep, 3));
    layers.plateEdges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: 0x2b3445, transparent: true, opacity: 0.55 }));
    { let sum = 0; const m = Math.min(g, 20000); for (let k = 0; k < m; k++) sum += Math.hypot(ep[6*k+3]-ep[6*k], ep[6*k+4]-ep[6*k+1], ep[6*k+5]-ep[6*k+2]); meanEdge.plate = sum / Math.max(1, m); }
    scene.add(layers.plateEdges);
  }
  pick.plateObj = layers.plates; pick.tri2Elem = t2e;

  // ---------- solids: outer skin only ----------
  const faceMap = new Map();
  for (let e = 0; e < NE; e++) {
    if (!visElem[e] || !isSolid(eType[e])) continue;
    const a = eOff[e], n = eOff[e+1] - a, F = SOLID_FACES[n]; if (!F) continue;
    for (const f of F) {
      const ids = f.map((k) => eCon[a + k]);
      const key = ids.slice().sort((x, y) => x - y).join(",");
      if (faceMap.has(key) && settings.shrink === 0) faceMap.delete(key); else faceMap.set(key + (settings.shrink ? "#" + e : ""), [e, ids]);
    }
  }
  if (faceMap.size) {
    let ntri = 0, nedge = 0; for (const [, [, ids]] of faceMap) { ntri += ids.length - 2; nedge += ids.length; }
    const sp = new Float32Array(ntri * 9), sc = new Float32Array(ntri * 9), s2e = new Int32Array(ntri), se = new Float32Array(nedge * 6);
    const edgeSeen = new Set(); let ti = 0, gi = 0;
    for (const [, [e, ids]] of faceMap) {
      const n = ids.length; for (let k = 0; k < n; k++) vtx(ids[k], e, v, 3*k);
      const c = rgb(e);
      for (let k = 1; k < n - 1; k++) {
        sp.set(v.subarray(0, 3), 9*ti); sp.set(v.subarray(3*k, 3*k + 3), 9*ti + 3); sp.set(v.subarray(3*k + 3, 3*k + 6), 9*ti + 6);
        for (let m = 0; m < 3; m++) sc.set(c, 9*ti + 3*m); s2e[ti++] = e;
      }
      for (let k = 0; k < n; k++) {
        const i = ids[k], j = ids[(k+1) % n], key = settings.shrink ? e + ":" + i + ":" + j : (i < j ? i * 4294967296 + j : j * 4294967296 + i);
        if (edgeSeen.has(key)) continue; edgeSeen.add(key);
        se.set(v.subarray(3*k, 3*k + 3), 6*gi); se.set(v.subarray(3*((k+1)%n), 3*((k+1)%n) + 3), 6*gi + 3); gi++;
      }
    }
    const geo = new THREE.BufferGeometry();
    geo.setAttribute("position", new THREE.BufferAttribute(sp, 3)); geo.setAttribute("color", new THREE.BufferAttribute(sc, 3));
    geo.computeVertexNormals(); geo.computeBoundingSphere();
    layers.solids = new THREE.Mesh(geo, new THREE.MeshLambertMaterial({ vertexColors: true, side: THREE.DoubleSide,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, transparent: settings.op < 1, opacity: settings.op, depthWrite: settings.op >= 1 }));
    layers.solids.visible = show.plates; scene.add(layers.solids);
    const eg = new THREE.BufferGeometry(); eg.setAttribute("position", new THREE.BufferAttribute(se.subarray(0, gi * 6), 3));
    layers.solidEdges = new THREE.LineSegments(eg, new THREE.LineBasicMaterial({ color: 0x2b3445, transparent: true, opacity: 0.6 }));
    { let sum = 0; const m = Math.min(gi, 20000); for (let k = 0; k < m; k++) sum += Math.hypot(se[6*k+3]-se[6*k], se[6*k+4]-se[6*k+1], se[6*k+5]-se[6*k+2]); meanEdge.solid = sum / Math.max(1, m); }
    scene.add(layers.solidEdges);
    pick.solidTri2Elem = s2e;
  } else pick.solidTri2Elem = null;
  pick.solidObj = layers.solids;
}

function buildNodes() {
  disposeObj(layers.nodes); layers.nodes = null;
  let n = 0; for (let i = 0; i < NN; i++) if (visNode[i]) n++;
  const pos = new Float32Array(n * 3), col = new Float32Array(n * 3), shp = new Float32Array(n), map = new Int32Array(n);
  const c = new THREE.Color(0x1296e2); let k = 0;
  for (let i = 0; i < NN; i++) if (visNode[i]) { pos.set(P.subarray(3*i, 3*i + 3), 3*k); col[3*k] = c.r; col[3*k+1] = c.g; col[3*k+2] = c.b; map[k++] = i; }
  layers.nodes = makePoints(pos, col, shp, pointsMaterial(settings.node));
  layers.nodes.userData.map = map; layers.nodes.visible = show.nodes; layers.nodes.renderOrder = 2;
  scene.add(layers.nodes); pick.nodeObj = layers.nodes;
}

let _nodeSpan = null;
function nodeSpan() {        // shortest element edge at each node = room for its label
  if (_nodeSpan) return _nodeSpan;
  _nodeSpan = new Float32Array(NN).fill(1e30);
  for (let e = 0; e < NE; e++) {
    const a = eOff[e], n = eOff[e+1] - a;
    for (let k = 0; k < n; k++) {
      const i = eCon[a + k], j = eCon[a + (k + 1) % n];
      const L = Math.hypot(P[3*j]-P[3*i], P[3*j+1]-P[3*i+1], P[3*j+2]-P[3*i+2]) * 0.8;
      if (L > 0) { if (L < _nodeSpan[i]) _nodeSpan[i] = L; if (L < _nodeSpan[j]) _nodeSpan[j] = L; }
    }
  }
  return _nodeSpan;
}
function buildLabels() {
  disposeObj(layers.nid); disposeObj(layers.eid); layers.nid = layers.eid = null;
  if (show.nid) {
    const idx = []; for (let i = 0; i < NN; i++) if (visNode[i]) idx.push(i);
    const a = new Float32Array(idx.length * 3); idx.forEach((i, k) => a.set(P.subarray(3*i, 3*i + 3), 3*k));
    const ns = nodeSpan();
    layers.nid = makeLabels(a, idx.map((i) => String(nodeId[i])), document.documentElement.dataset.theme === "dark" ? "#7fc0ff" : "#0b5cc9", 0, [5, 7],
      idx.map((i) => ns[i]));
    layers.nid && scene.add(layers.nid);
  }
  if (show.eid) {
    const idx = []; for (let e = 0; e < NE; e++) if (visElem[e]) idx.push(e);
    const a = new Float32Array(idx.length * 3); idx.forEach((e, k) => { centroid(e, tmpC); a.set(tmpC, 3*k); });
    layers.eid = makeLabels(a, idx.map((e) => String(eId[e])), document.documentElement.dataset.theme === "dark" ? "#ffb070" : "#c2410c", 0.5, [0, 0],
      idx.map((e) => elemSize(e) * (isLine(eType[e]) ? 0.9 : 0.75)));
    layers.eid && scene.add(layers.eid);
  }
}

function buildBoundary() {
  for (const k of ["supports", "springs", "elinks", "rlinks", "releases"]) { disposeObj(layers[k]); layers[k] = null; }
  const c = new THREE.Color();
  // supports: fixed = square, pinned = triangle, partial = ring
  const sups = D.supports.filter((s) => visNode[s[0]]);
  if (sups.length) {
    const pos = new Float32Array(sups.length * 3), col = new Float32Array(sups.length * 3), shp = new Float32Array(sups.length);
    sups.forEach((s, k) => {
      pos.set(P.subarray(3*s[0], 3*s[0] + 3), 3*k);
      const cs = s[1] || "", tr = cs.slice(0, 3), rot = cs.slice(3, 6);
      shp[k] = tr === "111" && rot === "111" ? 2 : tr === "111" ? 1 : 3;
      c.set(shp[k] === 2 ? "#2f9e44" : shp[k] === 1 ? "#5cb82a" : "#94c11f"); col.set([c.r, c.g, c.b], 3*k);
    });
    layers.supports = makePoints(pos, col, shp, pointsMaterial(settings.sym, { off: [0, -settings.sym * 0.45] }));
    layers.supports.userData.list = sups; layers.supports.renderOrder = 3; scene.add(layers.supports);
  }
  const spr = D.springs.filter((s) => visNode[s[0]]);
  if (spr.length) {
    const pos = new Float32Array(spr.length * 3), col = new Float32Array(spr.length * 3), shp = new Float32Array(spr.length).fill(4);
    c.set("#e21284"); spr.forEach((s, k) => { pos.set(P.subarray(3*s[0], 3*s[0] + 3), 3*k); col.set([c.r, c.g, c.b], 3*k); });
    layers.springs = makePoints(pos, col, shp, pointsMaterial(settings.sym * 0.9, { off: [0, -settings.sym * 0.45] }));
    layers.springs.renderOrder = 3; scene.add(layers.springs);
  }
  const dash = R * 0.012;
  const el = D.elinks.filter((l) => visNode[l[0]] || visNode[l[1]]);
  if (el.length) {
    const p = new Float32Array(el.length * 6); el.forEach((l, k) => { p.set(P.subarray(3*l[0], 3*l[0] + 3), 6*k); p.set(P.subarray(3*l[1], 3*l[1] + 3), 6*k + 3); });
    layers.elinks = makeFatLines(p, null, 2.2, { color: 0xff5a5a, dashed: true, dash, gap: dash * 0.6 }); scene.add(layers.elinks);
  }
  const rl = D.rlinks.filter((l) => visNode[l[0]]);
  if (rl.length) {
    let n = 0; rl.forEach((l) => (n += l[1].length));
    const p = new Float32Array(n * 6); let k = 0;
    rl.forEach((l) => l[1].forEach((s) => { p.set(P.subarray(3*l[0], 3*l[0] + 3), 6*k); p.set(P.subarray(3*s, 3*s + 3), 6*k + 3); k++; }));
    layers.rlinks = makeFatLines(p, null, 2.2, { color: 0x10b981, dashed: true, dash: dash * 0.35, gap: dash * 0.5 }); scene.add(layers.rlinks);
  }
  const rel = D.releases.filter((r) => visElem[r[0]]);
  if (rel.length) {
    const pts = [];
    for (const [e, fi, fj] of rel) {
      const a = eOff[e], i = eCon[a], j = eCon[a + 1];
      for (const [flag, from, to] of [[fi, i, j], [fj, j, i]]) if (flag && flag.includes("1"))
        pts.push(P[3*from] + (P[3*to] - P[3*from]) * 0.12, P[3*from+1] + (P[3*to+1] - P[3*from+1]) * 0.12, P[3*from+2] + (P[3*to+2] - P[3*from+2]) * 0.12);
    }
    const n = pts.length / 3, col = new Float32Array(n * 3), shp = new Float32Array(n).fill(3);
    c.set("#f08c00"); for (let k = 0; k < n; k++) col.set([c.r, c.g, c.b], 3*k);
    layers.releases = makePoints(new Float32Array(pts), col, shp, pointsMaterial(settings.sym * 0.75)); layers.releases.renderOrder = 3; scene.add(layers.releases);
  }
  applyShow();
}

function buildAxes() {
  disposeObj(layers.axes); layers.axes = null;
  if (!show.axes) return;
  const pos = [], col = [];
  const X = [0.9, 0.15, 0.15], Y = [0.15, 0.7, 0.2], Z = [0.15, 0.35, 0.95];
  for (let e = 0; e < NE; e++) {
    if (!visElem[e] || isSolid(eType[e])) continue;
    const L = elemSize(e) * 0.3; centroid(e, tmpC);
    for (let k = 0; k < 3; k++) {
      const ax = eAx.subarray(9*e + 3*k, 9*e + 3*k + 3); if (!ax[0] && !ax[1] && !ax[2]) continue;
      pos.push(tmpC[0], tmpC[1], tmpC[2], tmpC[0] + ax[0] * L, tmpC[1] + ax[1] * L, tmpC[2] + ax[2] * L);
      const c = k === 0 ? X : k === 1 ? Y : Z; col.push(...c, ...c);
    }
  }
  layers.axes = makeFatLines(new Float32Array(pos), new Float32Array(col), 1.8);
  layers.axes && scene.add(layers.axes);
}

function buildGrid() {
  disposeObj(layers.grid); layers.grid = null;
  if (!NN) return;
  const size = R * 3, div = 20;
  const dark = document.documentElement.dataset.theme === "dark";
  const g = new THREE.GridHelper(size, div, dark ? 0x46506a : 0xaab4c4, dark ? 0x2c3445 : 0xc8d0dc);
  g.rotation.x = Math.PI / 2; g.position.z = zMin - R * 0.002;
  g.material.transparent = true; g.material.opacity = 0.7; g.material.depthWrite = false; g.renderOrder = -1;
  layers.grid = g; g.visible = show.grid; scene.add(g);
}

// ---------------- loads ----------------
function caseMatch(c) { return activeCase === -2 || c === activeCase; }
function buildLoads() {
  disposeObj(layers.loads); layers.loads = null;
  if (activeCase === -1) { updateLoadInfo(); return; }
  const grp = new THREE.Group(); layers.loads = grp;
  const L0 = R * 0.12 * settings.load;                    // reference arrow length
  const segF = [], colF = [], heads = [], vals = [], valPos = [];
  const fill = [], fillCol = [];
  const cF = new THREE.Color("#e8590c"), cM = new THREE.Color("#ae3ec9"), cB = new THREE.Color("#d6336c"), cP = new THREE.Color("#1c7ed6"), cD = new THREE.Color("#0ca678");
  const fmt = (x) => { const a = Math.abs(x); return a !== 0 && (a < 1e-2 || a >= 1e5) ? x.toExponential(1).replace("e+", "e") : String(+x.toPrecision(3)); };
  function arrow(tx, ty, tz, hx, hy, hz, c, dbl) {   // tail -> head
    segF.push(tx, ty, tz, hx, hy, hz); colF.push(c.r, c.g, c.b, c.r, c.g, c.b);
    heads.push([hx, hy, hz, hx - tx, hy - ty, hz - tz, c]);
    if (dbl) { const f = 0.78; heads.push([tx + (hx - tx) * f, ty + (hy - ty) * f, tz + (hz - tz) * f, hx - tx, hy - ty, hz - tz, c]); }
  }
  const L = D.loads;
  // --- nodal forces / moments
  let maxF = 0, maxM = 0;
  for (const l of L.nodal) if (caseMatch(l[0])) { maxF = Math.max(maxF, Math.hypot(l[2], l[3], l[4])); maxM = Math.max(maxM, Math.hypot(l[5], l[6], l[7])); }
  for (const l of L.nodal) {
    if (!caseMatch(l[0]) || !visNode[l[1]]) continue;
    const i = l[1], x = P[3*i], y = P[3*i+1], z = P[3*i+2];
    const F = Math.hypot(l[2], l[3], l[4]);
    const one = (a, b, c) => { const nz = [a, b, c].filter((v) => v !== 0); return nz.length === 1 ? nz[0] : null; };
    if (F > 0) { const s = (L0 * (0.35 + 0.65 * F / maxF)) / F; arrow(x - l[2]*s, y - l[3]*s, z - l[4]*s, x, y, z, cF);
      vals.push(fmt(one(l[2], l[3], l[4]) ?? F)); valPos.push(x - l[2]*s, y - l[3]*s, z - l[4]*s); }
    const M = Math.hypot(l[5], l[6], l[7]);
    if (M > 0) { const s = (L0 * 0.8 * (0.35 + 0.65 * M / maxM)) / M; arrow(x, y, z, x + l[5]*s, y + l[6]*s, z + l[7]*s, cM, true);
      vals.push(fmt(one(l[5], l[6], l[7]) ?? M)); valPos.push(x + l[5]*s, y + l[6]*s, z + l[7]*s); }
  }
  // --- beam loads
  let maxW = 0, maxPc = 0;
  for (const l of L.beam) if (caseMatch(l[0])) for (const p of l[8]) { if (/^UNI/.test(l[2])) maxW = Math.max(maxW, Math.abs(p)); else maxPc = Math.max(maxPc, Math.abs(p)); }
  for (const l of L.beam) {
    if (!caseMatch(l[0]) || !visElem[l[1]]) continue;
    const e = l[1], a = eOff[e], i = eCon[a], j = eCon[a + 1];
    const pi = [P[3*i], P[3*i+1], P[3*i+2]], pj = [P[3*j], P[3*j+1], P[3*j+2]];
    const len = Math.hypot(pj[0]-pi[0], pj[1]-pi[1], pj[2]-pi[2]) || 1;
    let Dd = l[7].slice(); if (Math.max(...Dd) > 1.0001) Dd = Dd.map((d) => d / len);      // absolute distances -> relative
    const at = (r) => [pi[0] + (pj[0]-pi[0]) * r, pi[1] + (pj[1]-pi[1]) * r, pi[2] + (pj[2]-pi[2]) * r];
    const dv = [l[4], l[5], l[6]], typ = l[2], mom = /MOMENT/.test(typ);
    if (/^UNI/.test(typ)) {
      const r1 = Dd[0], r2 = Dd[1] > Dd[0] ? Dd[1] : 1, w1 = l[8][0], w2 = l[8][1];
      const k = L0 * 0.7 / (maxW || 1);
      const A = at(r1), B = at(r2), tA = A.map((v, m) => v - dv[m] * w1 * k), tB = B.map((v, m) => v - dv[m] * w2 * k);
      const c = mom ? cM : cB;
      segF.push(...tA, ...tB); colF.push(c.r, c.g, c.b, c.r, c.g, c.b);
      fill.push(...A, ...B, ...tB, ...A, ...tB, ...tA); for (let m = 0; m < 6; m++) fillCol.push(c.r, c.g, c.b);
      const nA = Math.max(2, Math.min(12, Math.round(len * (r2 - r1) / (R * 0.06)) + 1));
      for (let s = 0; s < nA; s++) {
        const f = s / (nA - 1), w = w1 + (w2 - w1) * f, H = at(r1 + (r2 - r1) * f), T = H.map((v, m) => v - dv[m] * w * k);
        if (Math.abs(w) > 1e-12) arrow(...T, ...H, c, mom);
      }
      vals.push(fmt(w1)); valPos.push(...tA);
      if (w2 !== w1) { vals.push(fmt(w2)); valPos.push(...tB); }
    } else {
      const c = mom ? cM : cB, k = L0 / (maxPc || 1);
      for (let s = 0; s < 4; s++) {
        const p = l[8][s]; if (!p) continue;
        const H = at(Math.min(1, Math.max(0, Dd[s]))), T = H.map((v, m) => v - dv[m] * p * k * (mom ? -1 : 1));
        if (mom) arrow(...H, ...T, c, true); else arrow(...T, ...H, c);
        vals.push(fmt(p)); valPos.push(...T);
      }
    }
  }
  // --- pressure on plates
  let maxP = 0; for (const l of L.pressure) if (caseMatch(l[0])) maxP = Math.max(maxP, Math.abs(l[6]));
  for (const l of L.pressure) {
    if (!caseMatch(l[0]) || !visElem[l[1]]) continue;
    centroid(l[1], tmpC); const s = L0 * 0.6 * (0.4 + 0.6 * Math.abs(l[6]) / (maxP || 1)) * Math.sign(l[6] || 1);
    const sz = Math.sign(s) * Math.min(Math.abs(s), elemSize(l[1]) * 1.2);
    const T = [tmpC[0] - l[3]*sz, tmpC[1] - l[4]*sz, tmpC[2] - l[5]*sz];
    arrow(...T, ...tmpC, cP); vals.push(fmt(l[6])); valPos.push(...T);
  }
  // --- specified displacements
  for (const l of L.spdisp) {
    if (!caseMatch(l[0]) || !visNode[l[1]]) continue;
    const i = l[1], v = l[2], m = Math.hypot(v[0], v[1], v[2]); if (!m) continue;
    const s = L0 * 0.6 / m; arrow(P[3*i], P[3*i+1], P[3*i+2], P[3*i] + v[0]*s, P[3*i+1] + v[1]*s, P[3*i+2] + v[2]*s, cD);
  }
  // --- build
  const lines = makeFatLines(new Float32Array(segF), new Float32Array(colF), 1.8);
  lines && grp.add(lines);
  if (fill.length) {
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(fill, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(fillCol, 3));
    grp.add(new THREE.Mesh(g, new THREE.MeshBasicMaterial({ vertexColors: true, transparent: true, opacity: 0.18, side: THREE.DoubleSide, depthWrite: false })));
  }
  if (heads.length) {
    const cone = new THREE.ConeGeometry(0.33, 1, 10); cone.translate(0, -0.5, 0);            // tip at origin, pointing +Y
    const im = new THREE.InstancedMesh(cone, new THREE.MeshLambertMaterial(), heads.length);
    const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), up = new THREE.Vector3(0, 1, 0), d = new THREE.Vector3(), sc = new THREE.Vector3();
    heads.forEach(([x, y, z, dx, dy, dz, c], k) => {
      const len = Math.hypot(dx, dy, dz) || 1; d.set(dx / len, dy / len, dz / len); q.setFromUnitVectors(up, d);
      const h = Math.min(len * 0.35, L0 * 0.16); sc.set(h, h, h); m4.compose(new THREE.Vector3(x, y, z), q, sc);
      im.setMatrixAt(k, m4); im.setColorAt(k, c);
    });
    grp.add(im);
  }
  if (show.values && vals.length) {
    const lab = makeLabels(new Float32Array(valPos), vals, document.documentElement.dataset.theme === "dark" ? "#ffc9de" : "#a61e4d", 0.5, [0, 9]);
    lab && grp.add(lab);
  }
  grp.visible = show.loads; scene.add(grp);
  updateLoadInfo();
}

// =====================================================================================
//  selection highlight
// =====================================================================================
function buildSelection() {
  disposeObj(layers.sel); layers.sel = null;
  if (!sel.nodes.size && !sel.elems.size) return;
  const g = new THREE.Group(); layers.sel = g;
  const hc = new THREE.Color(0xff9f1a);
  const lp = [], tp = [];
  for (const e of sel.elems) {
    const a = eOff[e], n = eOff[e+1] - a, t = eType[e];
    if (isLine(t)) { const i = eCon[a], j = eCon[a+1]; lp.push(P[3*i], P[3*i+1], P[3*i+2], P[3*j], P[3*j+1], P[3*j+2]); continue; }
    const faces = isSolid(t) ? (SOLID_FACES[n] || []).map((f) => f.map((k) => eCon[a + k])) : [Array.from(eCon.subarray(a, a + n))];
    for (const f of faces) {
      for (let k = 1; k < f.length - 1; k++) for (const v of [f[0], f[k], f[k+1]]) tp.push(P[3*v], P[3*v+1], P[3*v+2]);
      for (let k = 0; k < f.length; k++) { const i = f[k], j = f[(k+1) % f.length]; lp.push(P[3*i], P[3*i+1], P[3*i+2], P[3*j], P[3*j+1], P[3*j+2]); }
    }
  }
  const l = makeFatLines(new Float32Array(lp), null, Math.max(3.5, settings.line + 2), { color: hc.getHex(), depthTest: false });
  if (l) { l.renderOrder = 10; g.add(l); }
  if (tp.length) {
    const geo = new THREE.BufferGeometry(); geo.setAttribute("position", new THREE.Float32BufferAttribute(tp, 3));
    const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: hc, transparent: true, opacity: 0.45, side: THREE.DoubleSide, depthTest: false, depthWrite: false }));
    m.renderOrder = 9; g.add(m);
  }
  if (sel.nodes.size) {
    const n = sel.nodes.size, pos = new Float32Array(n * 3), col = new Float32Array(n * 3), shp = new Float32Array(n); let k = 0;
    for (const i of sel.nodes) { pos.set(P.subarray(3*i, 3*i + 3), 3*k); col.set([hc.r, hc.g, hc.b], 3*k); k++; }
    const p = makePoints(pos, col, shp, pointsMaterial(settings.node + 5, { depthTest: false })); p.renderOrder = 11; g.add(p);
  }
  scene.add(g);
}

// =====================================================================================
//  orientation triad (bottom-left)
// =====================================================================================
const triScene = new THREE.Scene(), triCam = new THREE.OrthographicCamera(-1.6, 1.6, 1.6, -1.6, -10, 10);
{
  const mk = (dir, color, label) => {
    const a = new THREE.ArrowHelper(new THREE.Vector3(...dir), new THREE.Vector3(), 1, color, 0.28, 0.14); triScene.add(a);
    const c = document.createElement("canvas"); c.width = c.height = 64; const x = c.getContext("2d");
    x.font = "700 44px Segoe UI, Arial"; x.fillStyle = "#" + new THREE.Color(color).getHexString(); x.textAlign = "center"; x.textBaseline = "middle"; x.fillText(label, 32, 34);
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false })); s.scale.set(0.5, 0.5, 1);
    s.position.set(...dir.map((v) => v * 1.3)); triScene.add(s);
  };
  mk([1, 0, 0], 0xe03131, "X"); mk([0, 1, 0], 0x2f9e44, "Y"); mk([0, 0, 1], 0x1c7ed6, "Z");
}
function renderTriad() {
  const s = 96;
  triCam.position.copy(camera.position).sub(controls.target).normalize().multiplyScalar(5);
  triCam.up.copy(camera.up); triCam.lookAt(0, 0, 0);
  renderer.setScissorTest(true); renderer.setScissor(6, 6, s, s); renderer.setViewport(6, 6, s, s);
  renderer.autoClear = false; renderer.clearDepth(); renderer.render(triScene, triCam); renderer.autoClear = true;
  renderer.setScissorTest(false);
}

// =====================================================================================
//  camera helpers
// =====================================================================================
function boundsOf(nodesSet) {
  const lo = [Infinity, Infinity, Infinity], hi = [-Infinity, -Infinity, -Infinity]; let n = 0;
  const add = (i) => { n++; for (let k = 0; k < 3; k++) { const v = P[3*i+k]; if (v < lo[k]) lo[k] = v; if (v > hi[k]) hi[k] = v; } };
  if (nodesSet) for (const i of nodesSet) add(i); else for (let i = 0; i < NN; i++) if (visNode[i]) add(i);
  if (!n) return null;
  const c = new THREE.Vector3((lo[0]+hi[0])/2, (lo[1]+hi[1])/2, (lo[2]+hi[2])/2);
  return { c, r: Math.max(R * 0.01, 0.5 * Math.hypot(hi[0]-lo[0], hi[1]-lo[1], hi[2]-lo[2])) };
}
function selectionNodes() {
  if (!sel.nodes.size && !sel.elems.size) return null;
  const s = new Set(sel.nodes); for (const e of sel.elems) for (let k = eOff[e]; k < eOff[e+1]; k++) s.add(eCon[k]); return s;
}
function fit(dir) {
  const b = boundsOf(selectionNodes()) || boundsOf(null) || { c: new THREE.Vector3(), r: R };
  const d = dir ? new THREE.Vector3(...dir).normalize() : camera.position.clone().sub(controls.target).normalize();
  controls.target.copy(b.c);
  if (camera.isOrthographicCamera) {
    camera.position.copy(b.c).addScaledVector(d, R * 4);
    camera.zoom = Math.min(1e6, (R0 * Math.min(1, W / H)) / (b.r * 1.12)); camera.updateProjectionMatrix();
  } else {
    const dist = b.r / Math.sin(THREE.MathUtils.degToRad(persp.fov / 2)) * 1.08 / Math.min(1, W / H);
    camera.position.copy(b.c).addScaledVector(d, dist);
  }
  camera.lookAt(b.c); controls.update(); updateWpp(); edgeLod(); requestRender();
}
const VIEWS = { iso: [-1, -1.15, 0.9], top: [0, -1e-4, 1], front: [0, -1, 0], side: [1, 0, 0] };
function setPersp(on) {
  const pos = camera.position.clone(), tgt = controls.target.clone();
  camera.remove(dirLight);
  camera = on ? persp : ortho;
  camera.position.copy(pos); camera.add(dirLight); scene.add(camera);
  makeControls(); controls.target.copy(tgt);
  $("v-persp").setAttribute("aria-pressed", String(on));
  fit();
}

// =====================================================================================
//  picking
// =====================================================================================
const ray = new THREE.Raycaster(), mouse = new THREE.Vector2();
function worldPerPixel(pt) {
  if (camera.isOrthographicCamera) return (camera.top - camera.bottom) / camera.zoom / H;
  const d = camera.position.distanceTo(pt || controls.target);
  return 2 * d * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) / H;
}
function doPick(cx, cy, full) {
  const r = canvas.getBoundingClientRect();
  mouse.set(((cx - r.left) / r.width) * 2 - 1, -((cy - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(mouse, camera);
  const wpp = worldPerPixel();
  // 1. surfaces (plates / solids) - nearest hit, also used to occlude nodes behind them
  let surf = null;
  for (const [obj, map] of [[pick.plateObj, pick.tri2Elem], [pick.solidObj, pick.solidTri2Elem]]) {
    if (!obj || !obj.visible || !map) continue;
    if (!full && map.length > 300000) continue;                  // very big meshes: pick on click only
    const h = ray.intersectObject(obj, false);
    if (h.length && (!surf || h[0].distance < surf.d)) surf = { kind: "elem", i: map[h[0].faceIndex], d: h[0].distance, p: h[0].point };
  }
  const tol = wpp * 3;
  // 2. nodes: closest to the cursor among those not hidden behind a surface
  if (pick.nodeObj && (pick.nodeObj.visible || show.nid)) {
    ray.params.Points.threshold = wpp * Math.max(5, settings.node);
    let h = ray.intersectObject(pick.nodeObj, false);
    if (surf) h = h.filter((x) => x.distance <= surf.d + tol);
    if (h.length) { h.sort((a, b) => a.distanceToRay - b.distanceToRay || a.distance - b.distance); return { kind: "node", i: pick.nodeObj.userData.map[h[0].index], p: h[0].point }; }
  }
  // 3. line elements (in front of the surface hit)
  let best = surf;
  if (pick.lineObj) {
    ray.params.Line2 = { threshold: 4 };
    const h = ray.intersectObject(pick.lineObj, false);
    if (h.length && (!surf || h[0].distance <= surf.d + tol)) best = { kind: "elem", i: pick.lineSeg2Elem[h[0].faceIndex], d: h[0].distance, p: h[0].point };
  }
  return best;
}
const tip = $("tip");
function hideTip() { tip.style.display = "none"; }
let hoverXY = null, hoverTimer = 0;
canvas.addEventListener("pointermove", (ev) => {
  if (dragging || ev.buttons) return;
  hoverXY = [ev.clientX, ev.clientY];
  if (hoverTimer) return;
  hoverTimer = setTimeout(() => {
    hoverTimer = 0; if (!hoverXY || dragging) return; const [x, y] = hoverXY;
    const h = doPick(x, y, false); const r = vp.getBoundingClientRect();
    if (!h) { hideTip(); $("f-hover").textContent = ""; canvas.style.cursor = "default"; return; }
    const txt = h.kind === "node" ? `Node ${nodeId[h.i]}` : `${TYPES[eType[h.i]]} ${eId[h.i]}`;
    tip.textContent = txt; tip.style.left = (x - r.left) + "px"; tip.style.top = (y - r.top) + "px"; tip.style.display = "block";
    canvas.style.cursor = "pointer";
    const g = [h.p.x + C0[0], h.p.y + C0[1], h.p.z + C0[2]].map((v) => +v.toFixed(4));
    $("f-hover").textContent = `${txt}   ·   (${g.join(", ")})`;
  }, 40);
});
canvas.addEventListener("pointerleave", hideTip);
let downAt = null;
canvas.addEventListener("pointerdown", (ev) => { downAt = [ev.clientX, ev.clientY, ev.button]; });
canvas.addEventListener("pointerup", (ev) => {
  if (!downAt || downAt[2] !== 0 || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4) return;
  const h = doPick(ev.clientX, ev.clientY, true);
  const add = ev.shiftKey || ev.ctrlKey || ev.metaKey;
  if (!add) { sel.nodes.clear(); sel.elems.clear(); }
  if (h) { const s = h.kind === "node" ? sel.nodes : sel.elems; if (add && s.has(h.i)) s.delete(h.i); else s.add(h.i); }
  selectionChanged(h ? (h.kind === "node" ? "Node" : "Element") : null);
});
canvas.addEventListener("dblclick", () => { if (sel.nodes.size || sel.elems.size) fit(); });

// =====================================================================================
//  selection info card
// =====================================================================================
const fmtN = (v) => (Math.abs(v) >= 1e5 || (Math.abs(v) < 1e-3 && v !== 0) ? v.toExponential(3) : +v.toFixed(4));
function selectionChanged(title) {
  buildSelection(); requestRender();
  const card = $("card"), tbl = $("card-tbl"), acts = $("card-acts");
  const nN = sel.nodes.size, nE = sel.elems.size;
  if (!nN && !nE) { card.style.display = "none"; markTree(); return; }
  card.style.display = "block";
  let rows = [];
  if (nN === 1 && !nE) {
    const i = [...sel.nodes][0];
    $("card-title").textContent = `Node ${nodeId[i]}`;
    rows.push(["X", fmtN(nodeXYZ64[3*i])], ["Y", fmtN(nodeXYZ64[3*i+1])], ["Z", fmtN(nodeXYZ64[3*i+2])], ["Connected elements", nodeElemCount[i]]);
    for (const s of D.supports) if (s[0] === i) rows.push(["Support", `${s[1]}${s[2] ? " · " + s[2] : ""}`]);
    for (const s of D.springs) if (s[0] === i) rows.push(["Point spring", `${s[1]}${s[2] ? " · " + s[2] : ""}`]);
    for (const l of D.elinks) if (l[0] === i || l[1] === i) rows.push(["Elastic link", `${l[2]} ${nodeId[l[0]]}→${nodeId[l[1]]}`]);
    for (const l of D.rlinks) if (l[0] === i || l[1].includes(i)) rows.push(["Rigid link", `master ${nodeId[l[0]]} · ${l[1].length} slave(s)`]);
    for (const l of D.loads.nodal) if (l[1] === i) rows.push([`Load · ${D.cases[l[0]][0]}`, ["FX", "FY", "FZ", "MX", "MY", "MZ"].map((k, m) => (l[2+m] ? `${k}=${fmtN(l[2+m])}` : "")).filter(Boolean).join(" ")]);
  } else if (nE === 1 && !nN) {
    const e = [...sel.elems][0], t = eType[e], a = eOff[e], n = eOff[e+1] - a;
    $("card-title").textContent = `${TYPES[t]} ${eId[e]}`;
    const mm = matName.get(eMat[e]);
    rows.push(["Material", mm ? `${mm[0]} · ${mm[1]}` : eMat[e]]);
    if (isLine(t)) { const s = secName.get(eSec[e]); rows.push(["Section", s ? `${s[0]} · ${s[1]} (${s[3] || s[2]})` : eSec[e]]); }
    if (isPlate(t)) { const s = thkName.get(eSec[e]); rows.push(["Thickness", s ? `${s[0]} · ${s[1]} (t=${fmtN(s[2])})` : eSec[e]]); }
    rows.push(["Nodes", Array.from(eCon.subarray(a, a + n)).map((i) => nodeId[i]).join(", ")]);
    if (isLine(t)) rows.push(["Length", fmtN(elemSize(e))]);
    for (const r of D.releases) if (r[0] === e) rows.push(["End release", `i ${r[1]} · j ${r[2]}`]);
    for (const l of D.loads.beam) if (l[1] === e) rows.push([`Beam load · ${D.cases[l[0]][0]}`, `${l[2]} ${l[3]}  P=${l[8].filter((x) => x).map(fmtN).join(", ")}`]);
    for (const l of D.loads.pressure) if (l[1] === e) rows.push([`Pressure · ${D.cases[l[0]][0]}`, `${l[2]}  ${fmtN(l[6])}`]);
    for (const g of D.groups.structure) if (g[2].includes(e)) rows.push(["Group", g[0]]);
  } else {
    $("card-title").textContent = title && typeof title === "string" && !["Node", "Element"].includes(title) ? title : "Selection";
    rows.push(["Nodes", nN], ["Elements", nE]);
    const byType = {}; for (const e of sel.elems) byType[TYPES[eType[e]]] = (byType[TYPES[eType[e]]] || 0) + 1;
    for (const k in byType) rows.push([k, byType[k]]);
  }
  tbl.innerHTML = rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`).join("");
  acts.innerHTML = "";
  const btn = (label, fn, ttl) => { const b = document.createElement("button"); b.className = "btn"; b.textContent = label; b.title = ttl || ""; b.onclick = fn; acts.appendChild(b); };
  btn("Zoom to", () => fit(), "F");
  if (nE) { btn("Hide", hideSelected, "H"); btn("Isolate", isolateSelected, "I"); }
  btn("Copy IDs", () => {
    const t = (nE ? "Elements: " + [...sel.elems].map((e) => eId[e]).sort((a, b) => a - b).join(",") : "") + (nN ? (nE ? "\n" : "") + "Nodes: " + [...sel.nodes].map((i) => nodeId[i]).sort((a, b) => a - b).join(",") : "");
    navigator.clipboard && navigator.clipboard.writeText(t);
  });
  markTree();
}
function clearSel() { sel.nodes.clear(); sel.elems.clear(); selectionChanged(); }
function hideSelected() { for (const e of sel.elems) hiddenElem[e] = 1; sel.elems.clear(); sel.nodes.clear(); rebuildAll(); selectionChanged(); }
function isolateSelected() { if (!sel.elems.size) return; hiddenElem.fill(1); for (const e of sel.elems) hiddenElem[e] = 0; rebuildAll(); selectionChanged(); fit(); }
function showAll() { hiddenElem.fill(0); catOff.type.clear(); catOff.mat.clear(); catOff.prop.clear(); buildTree(); rebuildAll(); }
$("card-x").onclick = clearSel;

// =====================================================================================
//  tree
// =====================================================================================
const tree = $("tree");
const openState = store.get("open", { model: true, mat: true, sec: true, bnd: true, load: true });
let treeItems = [];   // {el, test()}
function tnode(parent, o) {
  // o: {label, count, swatch, check:{get,set}, onClick, kids:fn(container), key, header, act:[[label,fn,title]], selTest}
  const row = document.createElement("div"); row.className = "tn" + (o.header ? " hd" : "");
  row.style.paddingLeft = (o.depth || 0) * 14 + 4 + "px";
  const tw = document.createElement("span"); tw.className = "tw" + (o.kids ? "" : " leaf");
  tw.innerHTML = '<svg width="9" height="9" viewBox="0 0 10 10"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>';
  row.appendChild(tw);
  if (o.check) {
    const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = o.check.get(); cb.title = "Show / hide";
    cb.addEventListener("click", (ev) => { ev.stopPropagation(); o.check.set(cb.checked); });
    row.appendChild(cb);
  }
  if (o.swatch) { const s = document.createElement("span"); s.className = "sw"; s.style.background = o.swatch; row.appendChild(s); }
  const nm = document.createElement("span"); nm.className = "nm"; nm.innerHTML = o.label; nm.title = nm.textContent; row.appendChild(nm);
  for (const [lbl, fn, ttl] of o.act || []) {
    const a = document.createElement("span"); a.className = "act"; a.textContent = lbl; a.title = ttl || "";
    a.addEventListener("click", (ev) => { ev.stopPropagation(); fn(); }); row.appendChild(a);
  }
  if (o.count !== undefined) { const c = document.createElement("span"); c.className = "ct"; c.textContent = o.count; row.appendChild(c); }
  parent.appendChild(row);
  let kids = null;
  if (o.kids) {
    kids = document.createElement("div"); kids.className = "kids"; parent.appendChild(kids);
    let built = false;
    const setOpen = (v) => { row.classList.toggle("open", v); kids.classList.toggle("open", v); if (v && !built) { built = true; o.kids(kids, (o.depth || 0) + 1); }
      if (o.key) { openState[o.key] = v; store.set("open", openState); } };
    tw.addEventListener("click", (ev) => { ev.stopPropagation(); setOpen(!kids.classList.contains("open")); });
    if (o.key && openState[o.key]) setOpen(true);
    if (!o.onClick) row.addEventListener("click", () => setOpen(!kids.classList.contains("open")));
  }
  if (o.onClick) row.addEventListener("click", (ev) => o.onClick(ev));
  if (o.selTest) treeItems.push({ el: row, test: o.selTest });
  return row;
}
function selectSet(elems, nodes, title, ev) {
  const add = ev && (ev.shiftKey || ev.ctrlKey || ev.metaKey);
  if (!add) { sel.nodes.clear(); sel.elems.clear(); }
  for (const e of elems || []) sel.elems.add(e);
  for (const n of nodes || []) sel.nodes.add(n);
  selectionChanged(title);
}
function elemsWhere(fn) { const out = []; for (let e = 0; e < NE; e++) if (fn(e)) out.push(e); return out; }
function markTree() { for (const t of treeItems) t.el.classList.toggle("active", !!t.test()); }
const swIf = (mode, key) => (colorBy === mode ? colorOfKey(key) : null);
const toggleCat = (set, key) => (on) => { if (on) set.delete(key); else set.add(key); rebuildAll(); };

function buildTree() {
  const keepScroll = tree.scrollTop;
  tree.innerHTML = ""; treeItems = [];
  const typeCount = new Array(TYPES.length).fill(0); for (let e = 0; e < NE; e++) typeCount[eType[e]]++;
  // ---- model
  tnode(tree, { label: "Model", header: true, key: "model", kids: (k, d) => {
    tnode(k, { depth: d, label: "Nodes", count: NN.toLocaleString(), onClick: (ev) => selectSet([], Array.from({ length: NN }, (_, i) => i), "All nodes", ev) });
    tnode(k, { depth: d, label: "Elements", count: NE.toLocaleString(), key: "types", kids: (k2, d2) => {
      TYPES.forEach((t, ti) => { if (!typeCount[ti]) return;
        tnode(k2, { depth: d2, label: t, count: typeCount[ti].toLocaleString(), swatch: swIf("type", "t" + ti),
          check: { get: () => !catOff.type.has(ti), set: toggleCat(catOff.type, ti) },
          onClick: (ev) => selectSet(elemsWhere((e) => eType[e] === ti), [], t + " elements", ev) }); });
    } });
  } });
  // ---- materials
  const um = D.used.mat;
  tnode(tree, { label: "Materials", header: true, key: "mat", count: D.materials.length || "", kids: (k, d) => {
    const ids = new Set([...D.materials.map((m) => m[0]), ...Object.keys(um).map(Number)]);
    if (!ids.size) tnode(k, { depth: d, label: "<small>none defined</small>" });
    for (const id of [...ids].sort((a, b) => a - b)) {
      const m = matName.get(id) || [id, "(undefined)", "", ""];
      tnode(k, { depth: d, label: `${id} · ${esc(m[1])} <small>${esc(m[2])}${m[3] ? " · " + esc(m[3]) : ""}</small>`, count: um[id] || 0,
        swatch: colorBy === "mat" ? colorOfKey("m" + id) : null, check: { get: () => !catOff.mat.has(id), set: toggleCat(catOff.mat, id) },
        onClick: (ev) => selectSet(elemsWhere((e) => eMat[e] === id), [], `Material ${m[1]}`, ev) });
    }
  } });
  // ---- sections / thickness
  const us = D.used.sec, ut = D.used.thk;
  tnode(tree, { label: "Sections", header: true, key: "sec", count: D.sections.length || "", kids: (k, d) => {
    const ids = new Set([...D.sections.map((s) => s[0]), ...Object.keys(us).map(Number)]);
    if (!ids.size) tnode(k, { depth: d, label: "<small>none defined</small>" });
    for (const id of [...ids].sort((a, b) => a - b)) {
      const s = secName.get(id) || [id, "(undefined)", "", ""];
      tnode(k, { depth: d, label: `${id} · ${esc(s[1])} <small>${esc(s[2])}${s[3] ? " · " + esc(s[3]) : ""}</small>`, count: us[id] || 0,
        swatch: swIf("sect", "S" + id), check: { get: () => !catOff.prop.has("S" + id), set: toggleCat(catOff.prop, "S" + id) },
        onClick: (ev) => selectSet(elemsWhere((e) => isLine(eType[e]) && eSec[e] === id), [], `Section ${s[1]}`, ev) });
    }
  } });
  if (D.thickness.length || Object.keys(ut).length) tnode(tree, { label: "Thickness", header: true, key: "thk", count: D.thickness.length || "", kids: (k, d) => {
    const ids = new Set([...D.thickness.map((s) => s[0]), ...Object.keys(ut).map(Number)]);
    for (const id of [...ids].sort((a, b) => a - b)) {
      const s = thkName.get(id) || [id, "(undefined)", 0];
      tnode(k, { depth: d, label: `${id} · ${esc(s[1])} <small>t = ${fmtN(s[2])}</small>`, count: ut[id] || 0,
        swatch: swIf("sect", "T" + id), check: { get: () => !catOff.prop.has("T" + id), set: toggleCat(catOff.prop, "T" + id) },
        onClick: (ev) => selectSet(elemsWhere((e) => isPlate(eType[e]) && eSec[e] === id), [], `Thickness ${s[1]}`, ev) });
    }
  } });
  // ---- boundaries
  const nB = D.supports.length + D.springs.length + D.elinks.length + D.rlinks.length + D.releases.length;
  tnode(tree, { label: "Boundaries", header: true, key: "bnd", count: nB || "", kids: (k, d) => {
    if (!nB) tnode(k, { depth: d, label: "<small>none defined</small>" });
    if (D.supports.length) tnode(k, { depth: d, label: "Supports", count: D.supports.length, key: "sup",
      check: { get: () => show.supports, set: (v) => setShow("supports", v) },
      onClick: (ev) => selectSet([], D.supports.map((s) => s[0]), "Supports", ev), kids: (k2, d2) => {
        const by = new Map(); for (const s of D.supports) { if (!by.has(s[1])) by.set(s[1], []); by.get(s[1]).push(s[0]); }
        const nameOf = (c) => (c.startsWith("111111") ? "fixed" : c.startsWith("111000") ? "pinned" : c === "0010000" ? "roller (Dz)" : "");
        for (const [c, ns] of by) tnode(k2, { depth: d2, label: `<span class="mono">${esc(c)}</span> <small>${nameOf(c)}</small>`, count: ns.length,
          onClick: (ev) => selectSet([], ns, `Support ${c}`, ev) });
      } });
    if (D.springs.length) tnode(k, { depth: d, label: "Point springs", count: D.springs.length, check: { get: () => show.springs, set: (v) => setShow("springs", v) },
      onClick: (ev) => selectSet([], D.springs.map((s) => s[0]), "Point springs", ev) });
    if (D.elinks.length) tnode(k, { depth: d, label: "Elastic links", count: D.elinks.length, key: "el", check: { get: () => show.elinks, set: (v) => setShow("elinks", v) },
      onClick: (ev) => selectSet([], D.elinks.flatMap((l) => [l[0], l[1]]), "Elastic links", ev), kids: (k2, d2) => {
        const by = new Map(); for (const l of D.elinks) { if (!by.has(l[2])) by.set(l[2], []); by.get(l[2]).push(l); }
        for (const [t, ls] of by) tnode(k2, { depth: d2, label: esc(t), count: ls.length, onClick: (ev) => selectSet([], ls.flatMap((l) => [l[0], l[1]]), `Elastic links ${t}`, ev) });
      } });
    if (D.rlinks.length) tnode(k, { depth: d, label: "Rigid links", count: D.rlinks.length, check: { get: () => show.rlinks, set: (v) => setShow("rlinks", v) },
      onClick: (ev) => selectSet([], D.rlinks.flatMap((l) => [l[0], ...l[1]]), "Rigid links", ev) });
    if (D.releases.length) tnode(k, { depth: d, label: "Beam end releases", count: D.releases.length, check: { get: () => show.releases, set: (v) => setShow("releases", v) },
      onClick: (ev) => selectSet(D.releases.map((r) => r[0]), [], "Beam end releases", ev) });
  } });
  // ---- loads
  const L = D.loads;
  tnode(tree, { label: "Loads", header: true, key: "load", count: D.cases.length ? D.cases.length + " LC" : "", kids: (k, d) => {
    if (!D.cases.length) tnode(k, { depth: d, label: "<small>no load cases</small>" });
    D.cases.forEach(([name, type], ci) => {
      const items = { sw: L.sw.filter((l) => l[0] === ci), nodal: L.nodal.filter((l) => l[0] === ci), beam: L.beam.filter((l) => l[0] === ci),
                      pressure: L.pressure.filter((l) => l[0] === ci), spdisp: L.spdisp.filter((l) => l[0] === ci) };
      const n = Object.values(items).reduce((a, v) => a + v.length, 0);
      tnode(k, { depth: d, label: `${esc(name)} <small>${esc(type)}</small>`, count: n, key: "lc" + ci,
        selTest: () => activeCase === ci, onClick: () => setCase(ci), kids: (k2, d2) => {
          if (items.sw.length) items.sw.forEach((l) => tnode(k2, { depth: d2, label: `Self weight <small>(${l[1]}, ${l[2]}, ${l[3]})</small>` }));
          if (items.nodal.length) tnode(k2, { depth: d2, label: "Nodal loads", count: items.nodal.length, onClick: (ev) => selectSet([], items.nodal.map((l) => l[1]), `${name} · nodal loads`, ev) });
          if (items.beam.length) tnode(k2, { depth: d2, label: "Beam loads", count: items.beam.length, onClick: (ev) => selectSet(items.beam.map((l) => l[1]), [], `${name} · beam loads`, ev) });
          if (items.pressure.length) tnode(k2, { depth: d2, label: "Pressure loads", count: items.pressure.length, onClick: (ev) => selectSet(items.pressure.map((l) => l[1]), [], `${name} · pressure`, ev) });
          if (items.spdisp.length) tnode(k2, { depth: d2, label: "Specified displacements", count: items.spdisp.length, onClick: (ev) => selectSet([], items.spdisp.map((l) => l[1]), `${name} · sp. displacement`, ev) });
          if (!n) tnode(k2, { depth: d2, label: "<small>no loads</small>" });
        } });
    });
  } });
  // ---- groups
  const G = D.groups;
  if (G.structure.length || G.boundary.length || G.load.length) tnode(tree, { label: "Groups", header: true, key: "grp", kids: (k, d) => {
    if (G.structure.length) tnode(k, { depth: d, label: "Structure groups", count: G.structure.length, key: "sg", kids: (k2, d2) => {
      for (const [name, ns, es] of G.structure) tnode(k2, { depth: d2, label: esc(name), count: `${es.length}e ${ns.length}n`,
        act: [["isolate", () => { selectSet(es, ns); isolateSelected(); }, "Isolate this group"]],
        onClick: (ev) => selectSet(es, ns, `Group ${name}`, ev) });
    } });
    if (G.boundary.length) tnode(k, { depth: d, label: "Boundary groups", count: G.boundary.length, key: "bg", kids: (k2, d2) => {
      for (const name of G.boundary) {
        const ns = [...D.supports.filter((s) => s[2] === name).map((s) => s[0]), ...D.springs.filter((s) => s[2] === name).map((s) => s[0]),
          ...D.elinks.filter((l) => l[3] === name).flatMap((l) => [l[0], l[1]]), ...D.rlinks.filter((l) => l[2] === name).flatMap((l) => [l[0], ...l[1]])];
        const es = D.releases.filter((r) => r[3] === name).map((r) => r[0]);
        tnode(k2, { depth: d2, label: esc(name), count: ns.length + es.length, onClick: (ev) => selectSet(es, ns, `Boundary group ${name}`, ev) });
      }
    } });
    if (G.load.length) tnode(k, { depth: d, label: "Load groups", count: G.load.length, key: "lg", kids: (k2, d2) => {
      for (const name of G.load) {
        const ns = [...L.nodal.filter((l) => l[8] === name).map((l) => l[1]), ...L.spdisp.filter((l) => l[3] === name).map((l) => l[1])];
        const es = [...L.beam.filter((l) => l[9] === name).map((l) => l[1]), ...L.pressure.filter((l) => l[7] === name).map((l) => l[1])];
        tnode(k2, { depth: d2, label: esc(name), count: ns.length + es.length, onClick: (ev) => selectSet(es, ns, `Load group ${name}`, ev) });
      }
    } });
  } });
  markTree(); tree.scrollTop = keepScroll;
}

// =====================================================================================
//  toolbar
// =====================================================================================
const SHOW_BTNS = [
  ["nodes", "Nodes", '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="3.2" fill="#1296e2"/></svg>'],
  ["nid", "Node ID", '<svg viewBox="0 0 16 16"><text x="8" y="12.5" text-anchor="middle" font-size="12" font-weight="700" fill="#0b5cc9">N</text></svg>'],
  ["eid", "Elem ID", '<svg viewBox="0 0 16 16"><text x="8" y="12.5" text-anchor="middle" font-size="12" font-weight="700" fill="#c2410c">E</text></svg>'],
  ["plates", "Fill", '<svg viewBox="0 0 16 16"><path d="M2 5l6-3 6 3v6l-6 3-6-3z" fill="#6b8fd6" opacity=".8"/></svg>'],
  ["supports", "Supports", '<svg viewBox="0 0 16 16"><path d="M8 3l5 9H3z" fill="#5cb82a"/></svg>'],
  ["springs", "Springs", '<svg viewBox="0 0 16 16"><path d="M8 2l5 6-5 6-5-6z" fill="#e21284"/></svg>'],
  ["elinks", "E-links", '<svg viewBox="0 0 16 16"><path d="M1 8h4M7 8h3M12 8h3" stroke="#ff5a5a" stroke-width="2.4"/></svg>'],
  ["rlinks", "R-links", '<svg viewBox="0 0 16 16"><path d="M2 8h1.5M6 8h1.5M10 8h1.5M14 8h1" stroke="#10b981" stroke-width="2.4" stroke-linecap="round"/></svg>'],
  ["releases", "Releases", '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="4.5" fill="none" stroke="#f08c00" stroke-width="2.4"/></svg>'],
  ["loads", "Loads", '<svg viewBox="0 0 16 16"><path d="M8 1v10M4.5 7.5 8 12l3.5-4.5" fill="none" stroke="#e8590c" stroke-width="2"/><path d="M2 14.5h12" stroke="#e8590c" stroke-width="1.6"/></svg>'],
  ["values", "Values", '<svg viewBox="0 0 16 16"><text x="8" y="12" text-anchor="middle" font-size="10" font-weight="700" fill="#9c2b05">1.5</text></svg>'],
  ["axes", "Axes", '<svg viewBox="0 0 16 16"><path d="M3 13h9M3 13V4M3 13l6-4" stroke-width="1.8" fill="none" stroke="#e03131"/><path d="M3 13V4" stroke="#2f9e44" stroke-width="1.8"/><path d="M3 13l6-4" stroke="#1c7ed6" stroke-width="1.8"/></svg>'],
  ["grid", "Grid", '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.2"><path d="M2 5h12M2 8h12M2 11h12M5 2v12M8 2v12M11 2v12"/></svg>'],
];
$("tb-show").innerHTML = SHOW_BTNS.map(([k, l, ic]) => `<button class="btn" data-k="${k}" aria-pressed="${!!show[k]}" title="${l}">${ic}<span>${l}</span></button>`).join("");
$("tb-show").addEventListener("click", (ev) => { const b = ev.target.closest(".btn"); if (b) setShow(b.dataset.k, !show[b.dataset.k]); });
function setShow(k, v) {
  show[k] = v; store.set("show", show);
  const b = document.querySelector(`#tb-show .btn[data-k="${k}"]`); b && b.setAttribute("aria-pressed", String(v));
  if (k === "nid" || k === "eid") buildLabels();
  else if (k === "axes") buildAxes();
  else if (k === "values") buildLoads();
  applyShow(); edgeLod(); requestRender();
  if (["supports", "springs", "elinks", "rlinks", "releases"].includes(k)) buildTree();
}
function applyShow() {
  const vis = (o, v) => { if (o) o.visible = v; };
  vis(layers.nodes, show.nodes); vis(layers.plates, show.plates); vis(layers.solids, show.plates);
  for (const k of ["supports", "springs", "elinks", "rlinks", "releases", "loads", "grid"]) vis(layers[k], show[k]);
}
$("color-by").value = colorBy;
$("color-by").addEventListener("change", (ev) => { colorBy = ev.target.value; store.set("colorBy", colorBy); buildElements(); edgeLod(); buildTree(); updateLegend(); requestRender(); });
function fillCaseSelect() {
  const s = $("lc-sel");
  s.innerHTML = `<option value="-1">— none —</option>` + (D.cases.length > 1 ? `<option value="-2">All cases</option>` : "") +
    D.cases.map(([n], i) => `<option value="${i}">${esc(n)}</option>`).join("");
  s.value = String(activeCase); s.disabled = !D.cases.length;
}
$("lc-sel").addEventListener("change", (ev) => setCase(+ev.target.value));
function setCase(c) { activeCase = c; $("lc-sel").value = String(c); if (c !== -1 && !show.loads) setShow("loads", true); buildLoads(); markTree(); requestRender(); }
function updateLoadInfo() { /* reserved for a future load legend */ }
function updateLegend() {
  const lg = $("legend");
  if (colorBy === "mono") { lg.style.display = "none"; return; }
  const keys = new Map(); for (let e = 0; e < NE; e++) if (visElem[e]) { const k = colorKey(e, colorBy); keys.set(k, (keys.get(k) || 0) + 1); }
  if (keys.size < 2 || keys.size > 40) { lg.style.display = "none"; return; }
  const name = (k) => { const c = k[0], n = parseInt(k.slice(1));
    if (c === "t") return TYPES[n]; if (c === "m" || c === "M") return "Mat " + n + " · " + ((matName.get(n) || [])[1] || "");
    if (c === "T") return "Thk " + n + " · " + ((thkName.get(n) || [])[1] || ""); return "Sec " + n + " · " + ((secName.get(n) || [])[1] || ""); };
  lg.innerHTML = [...keys].sort().map(([k, n]) => `<div><span class="sw" style="background:${colorOfKey(k)}"></span>${esc(name(k))} <small style="color:var(--muted)">${n}</small></div>`).join("");
  lg.style.display = "block";
}

for (const [id, v] of [["v-iso", "iso"], ["v-top", "top"], ["v-front", "front"], ["v-side", "side"]]) $(id).onclick = () => fit(VIEWS[v]);
$("v-fit").onclick = () => fit();
$("v-persp").onclick = () => setPersp(camera === ortho);
$("b-showall").onclick = showAll;
$("b-theme").onclick = () => { const d = document.documentElement; d.dataset.theme = d.dataset.theme === "dark" ? "light" : "dark"; store.set("theme", d.dataset.theme); applyTheme(); };
$("b-settings").onclick = (ev) => { const p = $("settings"); p.style.display = p.style.display === "block" ? "none" : "block"; ev.stopPropagation(); };
document.addEventListener("pointerdown", (ev) => { if (!ev.target.closest("#settings") && !ev.target.closest("#b-settings")) $("settings").style.display = "none"; });
$("b-shot").onclick = () => {
  render(); const a = document.createElement("a"); a.download = "midas_preview.png";
  // composite the CSS background behind the transparent canvas
  const c = document.createElement("canvas"); c.width = canvas.width; c.height = canvas.height; const x = c.getContext("2d");
  const st = getComputedStyle(document.documentElement); const gr = x.createRadialGradient(c.width/2, c.height*0.35, 0, c.width/2, c.height*0.35, Math.max(c.width, c.height)*0.75);
  gr.addColorStop(0, st.getPropertyValue("--vp1").trim() || "#eef2f8"); gr.addColorStop(1, st.getPropertyValue("--vp2").trim() || "#cfd8e6");
  x.fillStyle = gr; x.fillRect(0, 0, c.width, c.height); x.drawImage(canvas, 0, 0); a.href = c.toDataURL("image/png"); a.click();
};
// settings sliders
const SL = { label: "s-label", node: "s-node", line: "s-line", sym: "s-sym", load: "s-load", op: "s-op", shrink: "s-shrink" };
for (const [k, id] of Object.entries(SL)) {
  const el = $(id); el.value = settings[k];
  let raf = 0;
  el.addEventListener("input", () => {
    settings[k] = +el.value; store.set("settings", settings);
    if (raf) return; raf = requestAnimationFrame(() => { raf = 0;
      if (k === "label") labelUniforms.uSize.value = 11 * settings.label;
      else if (k === "node") { edgeLod(); buildSelection(); }
      else if (k === "line") { layers.lines && (layers.lines.material.linewidth = settings.line); buildSelection(); }
      else if (k === "sym") buildBoundary();
      else if (k === "load") buildLoads();
      else if (k === "op") { for (const o of [layers.plates, layers.solids]) if (o) { o.material.opacity = settings.op; o.material.transparent = settings.op < 1; o.material.depthWrite = settings.op >= 1; o.material.needsUpdate = true; } }
      else if (k === "shrink") { buildElements(); edgeLod(); }
      requestRender(); });
  });
}
labelUniforms.uSize.value = 11 * settings.label;
$("s-lod").checked = settings.lod;
$("s-lod").addEventListener("change", (ev) => { settings.lod = ev.target.checked; store.set("settings", settings); updateWpp(); requestRender(); });

// find box
$("find").addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter") return;
  const q = ev.target.value.trim(); if (!q) return;
  let m;
  const ok = () => { ev.target.style.borderColor = ""; fit(); };
  if ((m = q.match(/^g\s*(.+)$/i))) {
    const g = D.groups.structure.find((x) => x[0].toLowerCase() === m[1].trim().toLowerCase()); if (g) { selectSet(g[2], g[1], "Group " + g[0]); return ok(); }
  } else {
    const ids = q.replace(/^[ne]\s*/i, "").split(/[\s,;]+/).flatMap((t) => { const r = t.match(/^(\d+)(?:to|-|~)(\d+)$/); if (r) { const o = []; for (let i = +r[1]; i <= +r[2] && o.length < 100000; i++) o.push(i); return o; } return /^\d+$/.test(t) ? [+t] : []; });
    const wantN = /^n/i.test(q), wantE = /^e/i.test(q);
    const es = wantN ? [] : ids.map((i) => elemIndex.get(i)).filter((x) => x !== undefined);
    const ns = wantE || (!wantN && es.length) ? [] : ids.map((i) => nodeIndex.get(i)).filter((x) => x !== undefined);
    if (es.length || ns.length) { selectSet(es, ns); return ok(); }
  }
  ev.target.style.borderColor = "#e03131";
});

// keyboard
window.addEventListener("keydown", (ev) => {
  if (ev.target.tagName === "INPUT" || ev.target.tagName === "SELECT") return;
  const k = ev.key.toLowerCase();
  if (k === "escape") clearSel();
  else if (k === "f") fit();
  else if (k === "h" && ev.shiftKey) showAll();
  else if (k === "h") hideSelected();
  else if (k === "i") isolateSelected();
  else if (k === "p") setPersp(camera === ortho);
  else if (k === "0") fit(VIEWS.iso); else if (k === "7") fit(VIEWS.top); else if (k === "1") fit(VIEWS.front); else if (k === "3") fit(VIEWS.side);
  else return;
  ev.preventDefault();
});

// sidebar splitter
{ const app = $("app"), sp = $("vsplit"); const w = store.get("side", 290); app.style.setProperty("--side", w + "px");
  sp.addEventListener("pointerdown", (ev) => { sp.setPointerCapture(ev.pointerId);
    const mv = (e) => { const x = Math.max(180, Math.min(560, e.clientX)); app.style.setProperty("--side", x + "px"); store.set("side", x); };
    const up = () => { sp.removeEventListener("pointermove", mv); sp.removeEventListener("pointerup", up); };
    sp.addEventListener("pointermove", mv); sp.addEventListener("pointerup", up); }); }

function applyTheme() {
  const dark = document.documentElement.dataset.theme === "dark";
  labelUniforms.uOutline.value.set(dark ? 0x0d1016 : 0xffffff);
  buildGrid(); buildLabels(); buildLoads();
  for (const o of [layers.plateEdges, layers.solidEdges]) if (o) o.material.color.set(dark ? 0x0b0e14 : 0x2b3445);
  requestRender();
}

// =====================================================================================
//  start
// =====================================================================================
// ---------------- live refresh: keep the view across reloads ----------------
const STATE_KEY = "midas-preview:state:" + location.pathname;
function saveState() {
  try {
    const hid = []; for (let e = 0; e < NE && hid.length < 500000; e++) if (hiddenElem[e]) hid.push(eId[e]);
    sessionStorage.setItem(STATE_KEY, JSON.stringify({
      persp: camera === persp,
      pos: camera.position.toArray().map((v, k) => v + C0[k]), tgt: controls.target.toArray().map((v, k) => v + C0[k]),
      half: camera.isOrthographicCamera ? R0 / camera.zoom : null,
      lc: activeCase >= 0 ? D.cases[activeCase][0] : activeCase,
      selN: [...sel.nodes].map((i) => nodeId[i]), selE: [...sel.elems].map((e) => eId[e]),
      hid, scroll: tree.scrollTop }));
  } catch (e) {}
}
function restoreState() {
  let st = null;
  try { st = JSON.parse(sessionStorage.getItem(STATE_KEY)); sessionStorage.removeItem(STATE_KEY); } catch (e) {}
  if (!st || !NN) return;
  if (st.persp && camera !== persp) setPersp(true);
  camera.position.set(...st.pos.map((v, k) => v - C0[k])); controls.target.set(...st.tgt.map((v, k) => v - C0[k]));
  if (st.half && camera.isOrthographicCamera) { camera.zoom = R0 / st.half; camera.updateProjectionMatrix(); }
  camera.lookAt(controls.target); controls.update();
  if (typeof st.lc === "number") setCase(st.lc);
  else { const i = D.cases.findIndex((c) => c[0] === st.lc); if (i >= 0) setCase(i); }
  let anyHid = false;
  for (const id of st.hid || []) { const e = elemIndex.get(id); if (e !== undefined) { hiddenElem[e] = 1; anyHid = true; } }
  if (anyHid) rebuildAll();
  const ns = (st.selN || []).map((i) => nodeIndex.get(i)).filter((x) => x !== undefined), es = (st.selE || []).map((i) => elemIndex.get(i)).filter((x) => x !== undefined);
  if (ns.length || es.length) selectSet(es, ns);
  tree.scrollTop = st.scroll || 0;
  updateWpp(); edgeLod(); requestRender();
}
function startLive() {
  if (!/^https?:$/.test(location.protocol) || !window.EventSource) return;
  const badge = $("f-live"); badge.style.display = "inline-flex";
  const name = decodeURIComponent(location.pathname.split("/").pop());
  const es = new EventSource("/__events?f=" + encodeURIComponent(name) + "&b=" + encodeURIComponent(D.meta.build));
  es.addEventListener("hello", () => { badge.classList.remove("off"); badge.lastChild.textContent = "Live"; });
  es.addEventListener("reload", () => { es.close(); saveState(); location.reload(); });
  es.onerror = () => { badge.classList.add("off"); badge.lastChild.textContent = "Live link lost - run Model.preview() again"; };
}

function rebuildAll() {
  computeVisibility();
  buildElements(); buildNodes(); edgeLod(); buildLabels(); buildBoundary(); buildAxes(); buildLoads(); buildSelection();
  updateLegend(); updateCounts(); requestRender();
}
function updateCounts() {
  let ve = 0; for (let e = 0; e < NE; e++) ve += visElem[e];
  $("f-counts").textContent = `${NN.toLocaleString()} nodes · ${NE.toLocaleString()} elements` + (ve < NE ? ` (${ve.toLocaleString()} shown)` : "");
}
{
  const t0 = performance.now();
  document.documentElement.dataset.theme = store.get("theme", matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  $("title-text").textContent = D.meta.title;
  $("f-meta").textContent = `midas_civil ${D.meta.version} · ${D.meta.generated}`;
  if (D.warnings.length) $("f-warn").textContent = "⚠ " + D.warnings.join(" · ");
  makeControls();
  resize(); new ResizeObserver(resize).observe(vp);
  labelUniforms.uOutline.value.set(document.documentElement.dataset.theme === "dark" ? 0x0d1016 : 0xffffff);
  computeVisibility();
  buildGrid(); buildElements(); buildNodes(); buildLabels(); buildBoundary(); buildAxes(); buildLoads();
  fillCaseSelect(); buildTree(); updateLegend(); updateCounts();
  fit(VIEWS.iso); updateWpp(); edgeLod();
  restoreState(); startLive();
  if (!NN) { $("overlay").innerHTML = "<div><b>The model is empty</b>Create nodes and elements in Python, then call Model.preview()</div>"; }
  else $("overlay").style.display = "none";
  window.__previewReady = { ms: Math.round(performance.now() - t0) };
  console.log("midas preview built in", window.__previewReady.ms, "ms");
}
</script>
</body>
</html>
"""
