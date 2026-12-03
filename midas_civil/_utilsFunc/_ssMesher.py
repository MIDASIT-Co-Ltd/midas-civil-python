"""
gmsh_mesher2d - 2D mesher for planar gmsh (OCC) surfaces with imprinted points.

Python port of the GhMesher 2D engine:
  * boundary curves discretised once by arc length (shared curves stay conforming),
  * structured (transfinite / Coons) quad grid on four-sided surfaces,
  * otherwise constrained Delaunay + boundary-aligned lattice node insertion,
    quality edge swaps, constrained smoothing, tri-pair recombination,
    all-quad by "mesh at 2h, recombine, split",
  * hard points: a node is created exactly at every given (x, y, z) point
    (snapped onto a curve / vertex when close, otherwise inside the surface).

Usage
-----
    import gmsh
    from gmsh_mesher2d import mesh_surface

    gmsh.initialize()
    ...  # build geometry with gmsh.model.occ, e.g. addPlaneSurface([loop], tag=tagID)
    gmsh.model.occ.synchronize()
    res = mesh_surface(tagID, size=0.5, elem_type="quad",
                       points=[(1, 2, 0), (3, 1.5, 0)])
    print(res.info)
    gmsh.write("plate.msh")          # the mesh was written into the gmsh model

Dependencies: gmsh (Python API). Pure Python otherwise.
"""
import math
import random
import time
from collections import deque

__all__ = ["mesh_surface", "extract_mesh", "extract_mesh_from_gmsh", "GmshMesher2D", "SurfaceMesh", "Domain", "mesh_domain"]

SQRT3 = math.sqrt(3.0)


# ============================================================================ predicates
def _orient(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _incircle(a, b, c, d):
    adx, ady = a[0] - d[0], a[1] - d[1]
    bdx, bdy = b[0] - d[0], b[1] - d[1]
    cdx, cdy = c[0] - d[0], c[1] - d[1]
    ad = adx * adx + ady * ady
    bd = bdx * bdx + bdy * bdy
    cd = cdx * cdx + cdy * cdy
    return adx * (bdy * cd - bd * cdy) - ady * (bdx * cd - bd * cdx) + ad * (bdx * cdy - bdy * cdx)


def _cross_proper(a, b, c, d):
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    return ((o1 > 0 and o2 < 0) or (o1 < 0 and o2 > 0)) and ((o3 > 0 and o4 < 0) or (o3 < 0 and o4 > 0))


def _dist_seg(p, a, b):
    abx, aby = b[0] - a[0], b[1] - a[1]
    l2 = abx * abx + aby * aby
    if l2 <= 0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = max(0.0, min(1.0, ((p[0] - a[0]) * abx + (p[1] - a[1]) * aby) / l2))
    return math.hypot(p[0] - a[0] - abx * t, p[1] - a[1] - aby * t)


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


# ============================================================================ constrained Delaunay
class _CDT:
    """Incremental constrained Delaunay triangulation.
    Edge i of triangle t is (V[t,i+1], V[t,i+2]); N[t,i] is the neighbour across it."""

    def __init__(self, mn, mx):
        d = max(mx[0] - mn[0], mx[1] - mn[1]) or 1.0
        cx, cy = (mn[0] + mx[0]) * 0.5, (mn[1] + mx[1]) * 0.5
        self.P = [(cx - 20 * d, cy - 10 * d), (cx + 20 * d, cy - 10 * d), (cx, cy + 20 * d)]
        self.V, self.N, self.C = [], [], []
        self.alive, self.region = [], []
        self.VT = [0, 0, 0]
        self._new(0, 1, 2, -1, -1, -1, False, False, False, -1)
        self.last = 0
        self.rnd = random.Random(12345)

    def is_super(self, v):
        return v < 3

    def _new(self, a, b, c, na, nb, nc, ca, cb, cc, reg):
        t = len(self.alive)
        self.V += (a, b, c)
        self.N += (na, nb, nc)
        self.C += (ca, cb, cc)
        self.alive.append(True)
        self.region.append(reg)
        self.VT[a] = self.VT[b] = self.VT[c] = t
        return t

    def _nidx(self, t, nb):
        N = self.N
        for i in range(3):
            if N[3 * t + i] == nb:
                return i
        return -1

    def _vidx(self, t, v):
        V = self.V
        for i in range(3):
            if V[3 * t + i] == v:
                return i
        return -1

    def locate(self, p):
        V, N, P = self.V, self.N, self.P
        t = self.last
        if not self.alive[t]:
            t = max(k for k in range(len(self.alive)) if self.alive[k])
        for _ in range(4 * len(self.alive) + 100):
            r = self.rnd.randrange(3)
            moved = False
            for k in range(3):
                i = (r + k) % 3
                a = V[3 * t + (i + 1) % 3]
                b = V[3 * t + (i + 2) % 3]
                if _orient(P[a], P[b], p) < 0:
                    nb = N[3 * t + i]
                    if nb < 0:
                        return t
                    t = nb
                    moved = True
                    break
            if not moved:
                return t
        for k in range(len(self.alive)):  # fallback
            if self.alive[k]:
                a, b, c = P[V[3 * k]], P[V[3 * k + 1]], P[V[3 * k + 2]]
                if _orient(a, b, p) >= 0 and _orient(b, c, p) >= 0 and _orient(c, a, p) >= 0:
                    return k
        return t

    def insert(self, p, tol=1e-12):
        V, N, C, P = self.V, self.N, self.C, self.P
        t = self.locate(p)
        for i in range(3):
            v = V[3 * t + i]
            if (P[v][0] - p[0]) ** 2 + (P[v][1] - p[1]) ** 2 <= tol * tol:
                return v
        pi = len(P)
        P.append((p[0], p[1]))
        self.VT.append(t)
        cav, incav = [t], {t}
        st = [t]
        while st:
            c = st.pop()
            for i in range(3):
                nb = N[3 * c + i]
                if nb < 0 or nb in incav or C[3 * c + i]:
                    continue
                if _incircle(P[V[3 * nb]], P[V[3 * nb + 1]], P[V[3 * nb + 2]], p) > 0:
                    incav.add(nb)
                    cav.append(nb)
                    st.append(nb)
        # star-shapedness repair
        for _ in range(50):
            changed = False
            for ci in range(len(cav) - 1, -1, -1):
                c = cav[ci]
                for i in range(3):
                    nb = N[3 * c + i]
                    if nb >= 0 and nb in incav:
                        continue
                    a, b = V[3 * c + (i + 1) % 3], V[3 * c + (i + 2) % 3]
                    if _orient(P[a], P[b], p) <= 0:
                        if nb >= 0 and not C[3 * c + i]:
                            incav.add(nb)
                            cav.append(nb)
                            changed = True
                        elif len(cav) > 1 and c != t:
                            incav.discard(c)
                            cav.pop(ci)
                            changed = True
                            break
                if changed:
                    break
            if not changed:
                break
        reg = self.region[t]
        by_start, by_end, created = {}, {}, []
        for c in cav:
            for i in range(3):
                nb = N[3 * c + i]
                if nb >= 0 and nb in incav:
                    continue
                a, b = V[3 * c + (i + 1) % 3], V[3 * c + (i + 2) % 3]
                nt = self._new(pi, a, b, nb, -1, -1, C[3 * c + i], False, False, reg)
                if nb >= 0:
                    j = self._nidx(nb, c)
                    if j >= 0:
                        N[3 * nb + j] = nt
                by_start[a] = nt
                by_end[b] = nt
                created.append(nt)
        for c in cav:
            self.alive[c] = False
        for nt in created:
            a, b = V[3 * nt + 1], V[3 * nt + 2]
            if b in by_start:
                N[3 * nt + 1] = by_start[b]
            if a in by_end:
                N[3 * nt + 2] = by_end[a]
        if created:
            self.last = created[0]
        return pi

    def _any_tri(self, v):
        for t in range(len(self.alive)):
            if self.alive[t] and self._vidx(t, v) >= 0:
                self.VT[v] = t
                return t
        return -1

    def find_edge(self, a, b):
        V, N = self.V, self.N
        t0 = self.VT[a]
        if t0 < 0 or not self.alive[t0] or self._vidx(t0, a) < 0:
            t0 = self._any_tri(a)
        if t0 < 0:
            return None
        for d in (0, 1):
            t = t0
            for _ in range(1000):
                k = self._vidx(t, a)
                if k < 0:
                    break
                v1, v2 = V[3 * t + (k + 1) % 3], V[3 * t + (k + 2) % 3]
                if v1 == b:
                    return t, (k + 2) % 3
                if v2 == b:
                    return t, (k + 1) % 3
                nt = N[3 * t + ((k + 1) % 3 if d == 0 else (k + 2) % 3)]
                if nt == t0 or nt < 0:
                    break
                t = nt
        return None

    def flip(self, t, i):
        V, N, C = self.V, self.N, self.C
        u = N[3 * t + i]
        if u < 0:
            return False
        j = self._nidx(u, t)
        if j < 0:
            return False
        a, b, c = V[3 * t + i], V[3 * t + (i + 1) % 3], V[3 * t + (i + 2) % 3]
        d = V[3 * u + j]
        nAB, cAB = N[3 * t + (i + 2) % 3], C[3 * t + (i + 2) % 3]
        nCA, cCA = N[3 * t + (i + 1) % 3], C[3 * t + (i + 1) % 3]
        if V[3 * u + (j + 1) % 3] != c:
            return False
        nUB, cUB = N[3 * u + (j + 1) % 3], C[3 * u + (j + 1) % 3]
        nUC, cUC = N[3 * u + (j + 2) % 3], C[3 * u + (j + 2) % 3]
        V[3 * t:3 * t + 3] = [a, b, d]
        N[3 * t:3 * t + 3] = [nUB, u, nAB]
        C[3 * t:3 * t + 3] = [cUB, False, cAB]
        V[3 * u:3 * u + 3] = [a, d, c]
        N[3 * u:3 * u + 3] = [nUC, nCA, t]
        C[3 * u:3 * u + 3] = [cUC, cCA, False]
        self.region[u] = self.region[t]
        if nUB >= 0:
            k = self._nidx(nUB, u)
            if k >= 0:
                N[3 * nUB + k] = t
        if nCA >= 0:
            k = self._nidx(nCA, t)
            if k >= 0:
                N[3 * nCA + k] = u
        self.VT[a] = self.VT[b] = self.VT[d] = t
        self.VT[c] = u
        self.last = t
        return True

    def _mark(self, t, e):
        self.C[3 * t + e] = True
        nb = self.N[3 * t + e]
        if nb >= 0:
            k = self._nidx(nb, t)
            if k >= 0:
                self.C[3 * nb + k] = True

    def insert_segment(self, a, b):
        if a == b:
            return False
        fe = self.find_edge(a, b)
        if fe:
            self._mark(*fe)
            return True
        V, N, C, P = self.V, self.N, self.C, self.P
        q = deque(self._crossing(a, b))
        max_iter = 20 * (len(q) + 10) + 1000
        it = 0
        while q and it < max_iter:
            it += 1
            u, v = q.popleft()
            fe = self.find_edge(u, v)
            if not fe:
                continue
            tt, ee = fe
            nb = N[3 * tt + ee]
            if nb < 0:
                continue
            j = self._nidx(nb, tt)
            w1, w2 = V[3 * tt + ee], V[3 * nb + j]
            if C[3 * tt + ee] or not _cross_proper(P[u], P[v], P[w1], P[w2]):
                q.append((u, v))
                continue
            self.flip(tt, ee)
            if {w1, w2} == {a, b}:
                continue
            if w1 not in (a, b) and w2 not in (a, b) and _cross_proper(P[a], P[b], P[w1], P[w2]):
                q.append((w1, w2))
        fe = self.find_edge(a, b)
        if fe:
            self._mark(*fe)
            return True
        return False

    def _crossing(self, a, b):
        V, N, P = self.V, self.N, self.P
        pa, pb = P[a], P[b]
        out, seen = [], set()
        t0 = self.VT[a]
        if t0 < 0 or not self.alive[t0] or self._vidx(t0, a) < 0:
            t0 = self._any_tri(a)
        start, t = -1, t0
        for _ in range(1000):
            k = self._vidx(t, a)
            v1, v2 = V[3 * t + (k + 1) % 3], V[3 * t + (k + 2) % 3]
            if _cross_proper(pa, pb, P[v1], P[v2]):
                start = t
                break
            t = N[3 * t + (k + 1) % 3]
            if t < 0 or t == t0:
                break
        if start < 0:  # brute force fallback
            for k in range(len(self.alive)):
                if not self.alive[k]:
                    continue
                for i in range(3):
                    u, v = V[3 * k + (i + 1) % 3], V[3 * k + (i + 2) % 3]
                    if u in (a, b) or v in (a, b):
                        continue
                    if _cross_proper(pa, pb, P[u], P[v]):
                        key = (min(u, v), max(u, v))
                        if key not in seen:
                            seen.add(key)
                            out.append((u, v))
            return out
        t, prev = start, -1
        for _ in range(100000):
            exit_e = -1
            for i in range(3):
                if prev >= 0 and N[3 * t + i] == prev:
                    continue
                u, v = V[3 * t + (i + 1) % 3], V[3 * t + (i + 2) % 3]
                if u in (a, b) or v in (a, b):
                    continue
                if _cross_proper(pa, pb, P[u], P[v]):
                    exit_e = i
                    break
            if exit_e < 0:
                break
            u, v = V[3 * t + (exit_e + 1) % 3], V[3 * t + (exit_e + 2) % 3]
            key = (min(u, v), max(u, v))
            if key not in seen:
                seen.add(key)
                out.append((u, v))
            prev, t = t, N[3 * t + exit_e]
            if t < 0 or self._vidx(t, b) >= 0:
                break
        return out

    def classify(self):
        V, N, C = self.V, self.N, self.C
        n = len(self.alive)
        depth = [-1] * n
        seed = next((t for t in range(n) if self.alive[t] and
                     (V[3 * t] < 3 or V[3 * t + 1] < 3 or V[3 * t + 2] < 3)), -1)
        if seed < 0:
            return
        depth[seed] = 0
        cur, d = deque([seed]), 0
        while cur:
            layer = []
            while cur:
                t = cur.popleft()
                layer.append(t)
                for i in range(3):
                    nb = N[3 * t + i]
                    if nb < 0 or not self.alive[nb] or depth[nb] >= 0 or C[3 * t + i]:
                        continue
                    depth[nb] = d
                    cur.append(nb)
            nxt = deque()
            for t in layer:
                for i in range(3):
                    nb = N[3 * t + i]
                    if nb < 0 or not self.alive[nb] or depth[nb] >= 0 or not C[3 * t + i]:
                        continue
                    depth[nb] = d + 1
                    nxt.append(nb)
            d += 1
            cur = nxt
        for t in range(n):
            if not self.alive[t]:
                continue
            sup = V[3 * t] < 3 or V[3 * t + 1] < 3 or V[3 * t + 2] < 3
            self.region[t] = 1 if (not sup and depth[t] >= 0 and depth[t] % 2 == 1) else 0

    def inside_triangle(self, p):
        t = self.locate(p)
        if t < 0 or not self.alive[t]:
            return -1
        V, P = self.V, self.P
        a, b, c = P[V[3 * t]], P[V[3 * t + 1]], P[V[3 * t + 2]]
        if _orient(a, b, p) < 0 or _orient(b, c, p) < 0 or _orient(c, a, p) < 0:
            return -1
        return t if self.region[t] == 1 else -1

    def inside_triangles(self):
        V = self.V
        return [(V[3 * t], V[3 * t + 1], V[3 * t + 2])
                for t in range(len(self.alive)) if self.alive[t] and self.region[t] == 1]


# ============================================================================ spatial helpers
class _Grid2:
    def __init__(self, cell):
        self.cell = cell
        self.cells = {}

    def _k(self, x, y):
        return (math.floor(x / self.cell), math.floor(y / self.cell))

    def add_point(self, p):
        self.cells.setdefault(self._k(*p), []).append(p)

    def any_point_within(self, p, r):
        n = int(math.ceil(r / self.cell))
        i0, j0 = self._k(*p)
        r2 = r * r
        for i in range(i0 - n, i0 + n + 1):
            for j in range(j0 - n, j0 + n + 1):
                for q in self.cells.get((i, j), ()):
                    if (q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2 < r2:
                        return True
        return False

    def add_segment(self, a, b):
        i0, i1 = sorted((math.floor(a[0] / self.cell), math.floor(b[0] / self.cell)))
        j0, j1 = sorted((math.floor(a[1] / self.cell), math.floor(b[1] / self.cell)))
        for i in range(i0, min(i1, i0 + 99) + 1):
            for j in range(j0, min(j1, j0 + 99) + 1):
                self.cells.setdefault((i, j), []).append((a, b))

    def min_seg_dist(self, p, r):
        n = int(math.ceil(r / self.cell))
        i0, j0 = self._k(*p)
        best = float("inf")
        for i in range(i0 - n, i0 + n + 1):
            for j in range(j0 - n, j0 + n + 1):
                for a, b in self.cells.get((i, j), ()):
                    best = min(best, _dist_seg(p, a, b))
        return best


# ============================================================================ quality
def tri_quality(a, b, c):
    """Normalised mean ratio: 1 = equilateral, 0 = degenerate (negative if inverted)."""
    area = 0.5 * _orient(a, b, c)
    s = (_dist(a, b) ** 2 + _dist(b, c) ** 2 + _dist(c, a) ** 2)
    return 4 * SQRT3 * area / s if s > 0 else 0.0


def quad_quality(a, b, c, d):
    """Minimum scaled Jacobian (sine of corner angles): 1 = square, <= 0 = invalid."""
    p = (a, b, c, d)
    q = 1.0
    for i in range(4):
        o, n, pr = p[i], p[(i + 1) % 4], p[(i + 3) % 4]
        e1 = (n[0] - o[0], n[1] - o[1])
        e2 = (pr[0] - o[0], pr[1] - o[1])
        l = math.hypot(*e1) * math.hypot(*e2)
        if l <= 0:
            return -1.0
        q = min(q, (e1[0] * e2[1] - e1[1] * e2[0]) / l)
    return q


def element_quality(P, e):
    return tri_quality(P[e[0]], P[e[1]], P[e[2]]) if len(e) == 3 else quad_quality(P[e[0]], P[e[1]], P[e[2]], P[e[3]])


def _merge_quality(a, b, c, d):
    p = (a, b, c, d)
    max_dev, emin, emax = 0.0, float("inf"), 0.0
    for i in range(4):
        o, n, pr = p[i], p[(i + 1) % 4], p[(i + 3) % 4]
        e1 = (n[0] - o[0], n[1] - o[1])
        e2 = (pr[0] - o[0], pr[1] - o[1])
        l1, l2 = math.hypot(*e1), math.hypot(*e2)
        if l1 <= 0 or l2 <= 0:
            return 0.0
        emin, emax = min(emin, l1), max(emax, l1)
        if (e1[0] * e2[1] - e1[1] * e2[0]) / (l1 * l2) <= 0.05:
            return 0.0
        cs = max(-1.0, min(1.0, (e1[0] * e2[0] + e1[1] * e2[1]) / (l1 * l2)))
        max_dev = max(max_dev, abs(math.acos(cs) - math.pi / 2))
    return (1 - max_dev / (math.pi / 2)) * math.sqrt(emin / emax)


# ============================================================================ 2D domain + mesher
class Domain:
    """Planar meshing domain: closed loops of fixed boundary points + isolated hard points.
    Boundary points are never moved or split (so neighbouring surfaces stay conforming)."""

    def __init__(self):
        self.pts = []        # 2D coordinates
        self.primary = []    # all-quad mode: boundary points alternate primary / secondary
        self.loops = []      # lists of point indices (closed, any orientation; holes allowed)
        self.hard = []       # indices of isolated hard points
        self.corners = set() # loop points that are geometric vertices (mapped meshing)

    def add(self, p, primary=True):
        self.pts.append((float(p[0]), float(p[1])))
        self.primary.append(primary)
        return len(self.pts) - 1


def _ekey(a, b):
    return (a, b) if a < b else (b, a)


def mesh_domain(dom, size, elem_type="tri", optimize=3, min_quad_quality=0.35, structured=True):
    """Mesh a Domain.  Returns (points2d, elements, mapped, warnings).
    The first len(dom.pts) entries of points2d are the domain points (same indices)."""
    etype = _etype(elem_type)
    warnings = []
    if size <= 0:
        raise ValueError("size must be > 0")
    if structured and etype != "tri":
        r = _mapped(dom)
        if r is not None:
            return r[0], r[1], True, warnings
    all_quad = etype == "quad"
    hc = 2 * size if all_quad else size

    xs = [p[0] for p in dom.pts]
    ys = [p[1] for p in dom.pts]
    mn, mx = (min(xs), min(ys)), (max(xs), max(ys))
    cdt = _CDT(mn, mx)
    tol = 1e-9 * max(math.hypot(mx[0] - mn[0], mx[1] - mn[1]), 1e-9)

    d2c = [-1] * len(dom.pts)
    hard = set(dom.hard)
    loops_used = []
    for loop in dom.loops:
        used = [i for i in loop if not all_quad or dom.primary[i] or i in hard]
        loops_used.append(used)
        for i in used:
            if d2c[i] < 0:
                d2c[i] = cdt.insert(dom.pts[i], tol)
    for i in dom.hard:
        if d2c[i] < 0:
            d2c[i] = cdt.insert(dom.pts[i], tol)
    segs, failed = [], 0
    for used in loops_used:
        for k in range(len(used)):
            a, b = used[k], used[(k + 1) % len(used)]
            if d2c[a] == d2c[b]:
                continue
            segs.append((a, b))
            if not cdt.insert_segment(d2c[a], d2c[b]):
                failed += 1
    if failed:
        warnings.append(f"{failed} boundary segment(s) could not be recovered")
    cdt.classify()
    on_loop = set(i for l in dom.loops for i in l)
    for i in dom.hard:
        if i not in on_loop and cdt.inside_triangle(dom.pts[i]) < 0:
            warnings.append(f"hard point {dom.pts[i]} lies outside the surface and was ignored")

    # interior nodes on a boundary-aligned lattice
    sgrid = _Grid2(hc)
    for a, b in segs:
        sgrid.add_segment(dom.pts[a], dom.pts[b])
    pgrid = _Grid2(hc)
    for i, p in enumerate(dom.pts):
        if d2c[i] >= 0:
            pgrid.add_point(p)
    square = etype != "tri"
    period = math.pi / 2 if square else math.pi / 3
    ang = _dominant_angle(dom, segs, period)
    anchor = dom.pts[dom.loops[0][0]] if dom.loops and dom.loops[0] else ((mn[0] + mx[0]) / 2, (mn[1] + mx[1]) / 2)
    for q in _lattice(mn, mx, anchor, hc, ang, square):
        if sgrid.min_seg_dist(q, 0.55 * hc) < 0.55 * hc:
            continue
        if cdt.inside_triangle(q) < 0:
            continue
        if pgrid.any_point_within(q, 0.6 * hc):
            continue
        cdt.insert(q, tol)
        pgrid.add_point(q)

    _refine(cdt, hc, tol)

    # extract
    P = list(dom.pts)
    c2r = {}
    for i in range(len(dom.pts)):
        if d2c[i] >= 0 and d2c[i] not in c2r:
            c2r[d2c[i]] = i
    tris = []
    for t in cdt.inside_triangles():
        e = []
        for cv in t:
            r = c2r.get(cv)
            if r is None:
                r = len(P)
                c2r[cv] = r
                P.append(cdt.P[cv])
            e.append(r)
        tris.append(e)
    nfixed = len(dom.pts)
    passes = max(0, min(10, int(optimize)))

    _flip_improve(P, tris)
    if etype == "tri":
        for _ in range(passes):
            _smooth(P, tris, nfixed, 2)
            _flip_improve(P, tris)
        return P, [tuple(e) for e in tris], False, warnings

    elems = _recombine(P, tris, min_quad_quality)
    if passes:
        _smooth(P, elems, nfixed, passes)
    if all_quad:
        elems = _subdivide(P, elems, dom)
        _smooth(P, elems, nfixed, max(2, 2 * passes))
    return P, [tuple(e) for e in elems], False, warnings


def _etype(t):
    m = {0: "tri", 1: "quad", 2: "triquad", "tri": "tri", "quad": "quad", "triquad": "triquad",
         "tri-quad": "triquad", "quad-dominant": "triquad"}
    key = t.lower() if isinstance(t, str) else t
    if key not in m:
        raise ValueError("elem_type must be 'tri', 'quad' or 'triquad' (or 0, 1, 2)")
    return m[key]


def _dominant_angle(dom, segs, period):
    k = 2 * math.pi / period
    sx = sy = 0.0
    for a, b in segs:
        dx, dy = dom.pts[b][0] - dom.pts[a][0], dom.pts[b][1] - dom.pts[a][1]
        w = math.hypot(dx, dy)
        if w <= 0:
            continue
        th = math.atan2(dy, dx)
        sx += w * math.cos(k * th)
        sy += w * math.sin(k * th)
    return 0.0 if sx * sx + sy * sy < 1e-30 else math.atan2(sy, sx) / k


def _lattice(mn, mx, ctr, h, ang, square):
    c, s = math.cos(ang), math.sin(ang)
    corners = [(mn[0], mn[1]), (mx[0], mx[1]), (mn[0], mx[1]), (mx[0], mn[1])]
    R = max(_dist(ctr, q) for q in corners) + h
    dy = h if square else h * SQRT3 / 2
    ny, nx = int(math.ceil(R / dy)), int(math.ceil(R / h)) + 1
    for j in range(-ny, ny + 1):
        off = 0.5 * h if (not square and j % 2) else 0.0
        for i in range(-nx, nx + 1):
            lx, ly = i * h + off, j * dy
            x, y = ctr[0] + c * lx - s * ly, ctr[1] + s * lx + c * ly
            if mn[0] - h <= x <= mx[0] + h and mn[1] - h <= y <= mx[1] + h:
                yield (x, y)


def _refine(cdt, h, tol):
    V, P = cdt.V, cdt.P
    for _ in range(12):
        mids, seen = [], set()
        for t in range(len(cdt.alive)):
            if not cdt.alive[t] or cdt.region[t] != 1:
                continue
            best, bl = -1, 0.0
            for i in range(3):
                if cdt.C[3 * t + i]:
                    continue
                a, b = V[3 * t + (i + 1) % 3], V[3 * t + (i + 2) % 3]
                l = _dist(P[a], P[b])
                if l > bl:
                    bl, best = l, i
            if best < 0 or bl < 1.5 * h:
                continue
            a, b = V[3 * t + (best + 1) % 3], V[3 * t + (best + 2) % 3]
            if _ekey(a, b) in seen:
                continue
            seen.add(_ekey(a, b))
            mids.append(((P[a][0] + P[b][0]) / 2, (P[a][1] + P[b][1]) / 2))
        if not mids:
            break
        for m in mids:
            if cdt.inside_triangle(m) >= 0:
                cdt.insert(m, tol)


def _edge_map(elems):
    em = {}
    for t, e in enumerate(elems):
        k = len(e)
        for i in range(k):
            em.setdefault(_ekey(e[i], e[(i + 1) % k]), []).append(t)
    return em


def _flip_improve(P, tris):
    for _ in range(8):
        em = _edge_map(tris)
        dirty = [False] * len(tris)
        flips = 0
        for (u, v), lst in em.items():
            if len(lst) != 2:
                continue
            t1, t2 = lst
            if dirty[t1] or dirty[t2]:
                continue
            A, B = tris[t1], tris[t2]
            a = next(x for x in A if x != u and x != v)
            d = next(x for x in B if x != u and x != v)
            ia = A.index(a)
            p, q = A[(ia + 1) % 3], A[(ia + 2) % 3]
            if _orient(P[a], P[p], P[d]) <= 0 or _orient(P[a], P[d], P[q]) <= 0:
                continue
            q_old = min(tri_quality(P[a], P[p], P[q]), tri_quality(P[d], P[q], P[p]))
            q_new = min(tri_quality(P[a], P[p], P[d]), tri_quality(P[a], P[d], P[q]))
            if q_new > q_old + 1e-6:
                tris[t1], tris[t2] = [a, p, d], [a, d, q]
                dirty[t1] = dirty[t2] = True
                flips += 1
        if not flips:
            break


def _smooth(P, elems, nfixed, iters):
    n = len(P)
    nbrs = [set() for _ in range(n)]
    inc = [[] for _ in range(n)]
    for ei, e in enumerate(elems):
        k = len(e)
        for i in range(k):
            a, b = e[i], e[(i + 1) % k]
            nbrs[a].add(b)
            nbrs[b].add(a)
            inc[a].append(ei)

    def valid(lst):
        for ei in lst:
            e = elems[ei]
            k = len(e)
            for i in range(k):
                if _orient(P[e[i]], P[e[(i + 1) % k]], P[e[(i + 2) % k]]) <= 0:
                    return False
        return True

    def minq(lst):
        return min(element_quality(P, elems[ei]) for ei in lst)

    for _ in range(iters):
        for i in range(nfixed, n):
            if not nbrs[i]:
                continue
            sx = sum(P[j][0] for j in nbrs[i]) / len(nbrs[i])
            sy = sum(P[j][1] for j in nbrs[i]) / len(nbrs[i])
            old = P[i]
            q_old = minq(inc[i])
            ok = False
            for w in (1.0, 0.5, 0.25):
                P[i] = (old[0] + (sx - old[0]) * w, old[1] + (sy - old[1]) * w)
                if valid(inc[i]) and minq(inc[i]) >= min(q_old, 0.6) - 1e-9:
                    ok = True
                    break
            if not ok:
                P[i] = old


def _recombine(P, tris, min_q):
    em = _edge_map(tris)
    cands = []
    for (u, v), lst in em.items():
        if len(lst) != 2:
            continue
        t1, t2 = lst
        A, B = tris[t1], tris[t2]
        a = next(x for x in A if x != u and x != v)
        d = next(x for x in B if x != u and x != v)
        ia = A.index(a)
        p, q = A[(ia + 1) % 3], A[(ia + 2) % 3]
        quad = [a, p, d, q]
        if any(_orient(P[quad[i]], P[quad[(i + 1) % 4]], P[quad[(i + 2) % 4]]) <= 0 for i in range(4)):
            continue
        qq = _merge_quality(P[a], P[p], P[d], P[q])
        if qq >= min_q:
            cands.append((qq, t1, t2, quad))
    cands.sort(key=lambda c: -c[0])
    used = [False] * len(tris)
    res = []
    for _, t1, t2, quad in cands:
        if used[t1] or used[t2]:
            continue
        used[t1] = used[t2] = True
        res.append(quad)
    res += [list(t) for i, t in enumerate(tris) if not used[i]]
    return res


def _subdivide(P, elems, dom):
    hard = set(dom.hard)
    mid = {}
    for loop in dom.loops:
        n = len(loop)
        for k in range(n):
            a = loop[k]
            if not (dom.primary[a] or a in hard):
                continue
            between, j = [], (k + 1) % n
            for _ in range(n):
                if dom.primary[loop[j]] or loop[j] in hard:
                    break
                between.append(loop[j])
                j = (j + 1) % n
            if len(between) == 1:
                mid[_ekey(a, loop[j])] = between[0]

    def get_mid(a, b):
        k = _ekey(a, b)
        r = mid.get(k)
        if r is None:
            r = len(P)
            P.append(((P[a][0] + P[b][0]) / 2, (P[a][1] + P[b][1]) / 2))
            mid[k] = r
        return r

    res = []
    for e in elems:
        k = len(e)
        g = len(P)
        P.append((sum(P[i][0] for i in e) / k, sum(P[i][1] for i in e) / k))
        mids = [get_mid(e[i], e[(i + 1) % k]) for i in range(k)]
        for i in range(k):
            res.append([e[i], mids[i], g, mids[(i + k - 1) % k]])
    return res


def _mapped(dom):
    """Structured quad grid (discrete transfinite interpolation) for four-sided domains."""
    if len(dom.loops) != 1:
        return None
    loop = dom.loops[0]
    n = len(loop)
    if n < 4:
        return None
    on_loop = set(loop)
    if any(h not in on_loop for h in dom.hard):
        return None
    P = dom.pts

    def turn(k):
        a, b, c = P[loop[(k - 1) % n]], P[loop[k]], P[loop[(k + 1) % n]]
        d1 = (b[0] - a[0], b[1] - a[1])
        d2 = (c[0] - b[0], c[1] - b[1])
        if d1 == (0, 0) or d2 == (0, 0):
            return 0.0
        return abs(math.atan2(d1[0] * d2[1] - d1[1] * d2[0], d1[0] * d2[0] + d1[1] * d2[1]))

    cand = [(k, turn(k)) for k in range(n) if not dom.corners or loop[k] in dom.corners]
    sharp = sorted([c for c in cand if c[1] > math.pi / 6], key=lambda c: -c[1])
    if len(sharp) < 4 or (len(sharp) > 4 and sharp[4][1] > math.pi / 4):
        return None
    cs = sorted(c[0] for c in sharp[:4])
    sides = []
    for s in range(4):
        a, b = cs[s], cs[(s + 1) % 4]
        side, k = [], a
        while True:
            side.append(loop[k])
            if k == b:
                break
            k = (k + 1) % n
        sides.append(side)
    ni, nj = len(sides[0]) - 1, len(sides[1]) - 1
    if ni < 1 or nj < 1 or len(sides[2]) - 1 != ni or len(sides[3]) - 1 != nj:
        return None
    B, R = sides[0], sides[1]
    T = [sides[2][ni - i] for i in range(ni + 1)]
    L = [sides[3][nj - j] for j in range(nj + 1)]

    def frac(ch):
        f = [0.0]
        for k in range(1, len(ch)):
            f.append(f[-1] + _dist(P[ch[k]], P[ch[k - 1]]))
        tot = f[-1]
        f = [x / tot if tot > 0 else k / (len(ch) - 1) for k, x in enumerate(f)]
        f[-1] = 1.0
        return f

    sB, sT, tL, tR = frac(B), frac(T), frac(L), frac(R)
    P00, P10, P01, P11 = P[B[0]], P[B[ni]], P[T[0]], P[T[ni]]
    out = list(P)
    gid = [[0] * (nj + 1) for _ in range(ni + 1)]
    for i in range(ni + 1):
        gid[i][0], gid[i][nj] = B[i], T[i]
    for j in range(nj + 1):
        gid[0][j], gid[ni][j] = L[j], R[j]
    for i in range(1, ni):
        for j in range(1, nj):
            db, dl = sT[i] - sB[i], tR[j] - tL[j]
            xi = (sB[i] + db * tL[j]) / (1 - db * dl)
            eta = tL[j] + dl * xi
            pt = []
            for c in (0, 1):
                pt.append((1 - eta) * P[B[i]][c] + eta * P[T[i]][c] + (1 - xi) * P[L[j]][c] + xi * P[R[j]][c]
                          - ((1 - xi) * (1 - eta) * P00[c] + xi * (1 - eta) * P10[c]
                             + (1 - xi) * eta * P01[c] + xi * eta * P11[c]))
            gid[i][j] = len(out)
            out.append((pt[0], pt[1]))
    area = sum(P[loop[k]][0] * P[loop[(k + 1) % n]][1] - P[loop[(k + 1) % n]][0] * P[loop[k]][1] for k in range(n))
    elems = []
    for i in range(ni):
        for j in range(nj):
            q = [gid[i][j], gid[i + 1][j], gid[i + 1][j + 1], gid[i][j + 1]]
            if area < 0:
                q.reverse()
            if any(_orient(out[q[k]], out[q[(k + 1) % 4]], out[q[(k + 2) % 4]]) <= 0 for k in range(4)):
                return None
            elems.append(tuple(q))
    return out, elems


# ============================================================================ gmsh adapter
class SurfaceMesh:
    """Result of meshing one gmsh surface."""

    def __init__(self):
        self.surface = None
        self.nodes = []          # [(x, y, z)] of the nodes used by this surface (local indexing)
        self.elements = []       # tuples of local node indices (3 = tri, 4 = quad), CCW about surface normal
        self.node_ids = []       # local index -> mesher-global node id
        self.node_tags = []      # local index -> gmsh node tag (when written to the model)
        self.hard_nodes = []     # per input point: local node index (-1 if ignored)
        self.mapped = False      # structured (transfinite) grid used
        self.quality = []
        self.warnings = []
        self.info = ""


class GmshMesher2D:
    """Meshes planar gmsh surfaces. Keep one instance per model so that curves shared by several
    surfaces are discretised once (conforming meshes) and nodes are written to gmsh only once."""

    def __init__(self):
        self.nodes = []        # global node coordinates (x, y, z)
        self.owner = []        # (dim, tag, param or None)
        self.point_node = {}   # gmsh point tag -> node id
        self.curves = {}       # curve tag -> dict(start, end, nodes, primary)
        self.tag_base = None
        self.written_nodes = set()
        self.written_curves = set()
        self.written_points = set()

    # ----------------------------------------------------------------- helpers
    def _add_node(self, xyz, owner):
        self.nodes.append(tuple(float(c) for c in xyz))
        self.owner.append(owner)
        return len(self.nodes) - 1

    def _point_node(self, gmsh, ptag):
        if ptag not in self.point_node:
            xyz = gmsh.model.getValue(0, ptag, [])
            self.point_node[ptag] = self._add_node(xyz, (0, ptag, None))
        return self.point_node[ptag]

    @staticmethod
    def _curve_table(gmsh, c, size):
        t0, t1 = gmsh.model.getParametrizationBounds(1, c)
        t0, t1 = t0[0], t1[0]

        def sample(m):
            ts = [t0 + (t1 - t0) * k / m for k in range(m + 1)]
            xyz = gmsh.model.getValue(1, c, ts)
            pts = [tuple(xyz[3 * k:3 * k + 3]) for k in range(m + 1)]
            cum = [0.0]
            for k in range(1, m + 1):
                cum.append(cum[-1] + math.dist(pts[k], pts[k - 1]))
            return ts, pts, cum

        ts, pts, cum = sample(64)
        m = max(64, min(20000, int(20 * cum[-1] / max(size, 1e-12))))
        if m > 64:
            ts, pts, cum = sample(m)
        return ts, pts, cum

    @staticmethod
    def _param_at_length(ts, cum, s):
        import bisect
        k = min(max(bisect.bisect_left(cum, s), 1), len(cum) - 1)
        span = cum[k] - cum[k - 1]
        f = (s - cum[k - 1]) / span if span > 0 else 0.0
        return ts[k - 1] + f * (ts[k] - ts[k - 1])

    @staticmethod
    def _length_at_param(ts, cum, t):
        import bisect
        k = min(max(bisect.bisect_left(ts, t), 1), len(ts) - 1)
        span = ts[k] - ts[k - 1]
        f = (t - ts[k - 1]) / span if span else 0.0
        return cum[k - 1] + f * (cum[k] - cum[k - 1])

    # ----------------------------------------------------------------- main
    def mesh_surface(self, surface_tag, size, elem_type="quad", points=None, optimize=3,
                     structured=True, write_to_gmsh=True, min_quad_quality=0.35):
        """Mesh a planar gmsh surface.

        surface_tag : tag of the (OCC) plane surface, e.g. from occ.addPlaneSurface([loop], tag=tagID)
        size        : target element size
        elem_type   : 'tri' | 'quad' (all-quad) | 'triquad' (quad-dominant)   (or 0, 1, 2)
        points      : [(x, y, z), ...] to imprint - a mesh node is created exactly at each point
                      (points within max(10*tol, 0.02*size) of a curve / vertex are snapped onto it)
        optimize    : 0..10 smoothing / swapping passes
        structured  : quad types use a structured grid on four-sided surfaces
        write_to_gmsh : add nodes and elements to the gmsh model (then gmsh.write(...) works)
        """
        import gmsh
        t_start = time.time()
        etype = _etype(elem_type)
        all_quad = etype == "quad"
        res = SurfaceMesh()
        res.surface = surface_tag
        points = [tuple(map(float, p)) for p in (points or [])]
        res.hard_nodes = [-1] * len(points)

        try:
            gmsh.model.occ.synchronize()
        except Exception:
            pass
        bnd = gmsh.model.getBoundary([(2, surface_tag)], combined=False, oriented=False, recursive=False)
        curves = []
        for d, c in bnd:
            if abs(c) not in curves:
                curves.append(abs(c))
        if not curves:
            raise ValueError(f"surface {surface_tag} has no boundary curves")

        # plane frame from the surface normal
        lo, hi = gmsh.model.getParametrizationBounds(2, surface_tag)
        nrm = gmsh.model.getNormal(surface_tag, [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2])
        nz = _unit(nrm)
        bbox = gmsh.model.getBoundingBox(2, surface_tag)
        diag = math.dist(bbox[:3], bbox[3:])
        tol = max(1e-9, 1e-7 * diag)
        snap = max(10 * tol, 0.02 * size)

        # curve end points -> gmsh point entities
        cinfo = {}
        for c in curves:
            pb = gmsh.model.getBoundary([(1, c)], combined=False, oriented=False)
            ptags = [abs(t) for _, t in pb]
            t0, t1 = gmsh.model.getParametrizationBounds(1, c)
            ps, pe = gmsh.model.getValue(1, c, [t0[0]]), gmsh.model.getValue(1, c, [t1[0]])

            def nearest(xyz):
                best, bd = None, float("inf")
                for p in ptags:
                    dd = math.dist(gmsh.model.getValue(0, p, []), xyz)
                    if dd < bd:
                        best, bd = p, dd
                return best

            if ptags:
                cinfo[c] = (nearest(ps), nearest(pe))
            else:  # closed curve without vertex: create one at its start
                cinfo[c] = (None, None)
        origin = gmsh.model.getValue(1, curves[0], [gmsh.model.getParametrizationBounds(1, curves[0])[0][0]])
        xax = _unit(_sub(gmsh.model.getValue(1, curves[0], [gmsh.model.getParametrizationBounds(1, curves[0])[1][0]]), origin))
        if abs(_dot(xax, nz)) > 0.9 or _norm(xax) == 0:
            xax = (1.0, 0.0, 0.0) if abs(nz[0]) < 0.9 else (0.0, 1.0, 0.0)
        xax = _unit(_sub(xax, _scale(nz, _dot(xax, nz))))
        yax = _cross(nz, xax)

        def to2d(p):
            d = _sub(p, origin)
            return (_dot(d, xax), _dot(d, yax))

        def to3d(q):
            return tuple(origin[k] + xax[k] * q[0] + yax[k] * q[1] for k in range(3))

        # classify imprint points: vertex / curve / interior
        all_ptags = set(p for pr in cinfo.values() for p in pr if p is not None)
        curve_hard, interior = {}, []
        for k, p in enumerate(points):
            dpl = abs(_dot(_sub(p, origin), nz))
            if dpl > snap:
                res.warnings.append(f"point {k} {p} is {dpl:.3g} off the surface plane - projected")
            best_v, bdv = None, snap
            for pt in all_ptags:
                dd = math.dist(gmsh.model.getValue(0, pt, []), p)
                if dd <= bdv:
                    best_v, bdv = pt, dd
            if best_v is not None:
                res.hard_nodes[k] = ("node", self._point_node(gmsh, best_v))
                continue
            best_c, bdc, bt = None, snap, None
            for c in curves:
                cp, _ = gmsh.model.getClosestPoint(1, c, list(p))
                dd = math.dist(cp, p)
                if dd <= bdc:
                    # getClosestPoint's parametric output is unreliable for curves -> ask explicitly
                    best_c, bdc, bt = c, dd, gmsh.model.getParametrization(1, c, list(cp))[0]
            if best_c is not None:
                if best_c in self.curves:  # curve already discretised by another surface
                    nd = min(self.curves[best_c]["nodes"], key=lambda i: math.dist(self.nodes[i], p))
                    if math.dist(self.nodes[nd], p) > snap:
                        res.warnings.append(f"point {k} lies on curve {best_c}, which was already meshed by another "
                                            f"surface without it - snapped to the nearest node")
                    res.hard_nodes[k] = ("node", nd)
                else:
                    curve_hard.setdefault(best_c, []).append((k, bt))
                continue
            interior.append(k)

        # segment counts (+ equal counts on opposite sides of a four-sided surface)
        def base_count(L):
            return max(2, 2 * round(L / (2 * size))) if all_quad else max(1, round(L / size))

        tables = {c: self._curve_table(gmsh, c, size) for c in curves if c not in self.curves}
        count = {c: base_count(tables[c][2][-1]) for c in tables}
        if etype != "tri" and len(curves) == 4 and not interior and all(c in tables and c not in curve_hard for c in curves):
            loops_tmp = self._chain_loops(curves, cinfo)
            if len(loops_tmp) == 1 and len(loops_tmp[0]) == 4:
                order = [c for c, _ in loops_tmp[0]]
                for a, b in ((order[0], order[2]), (order[1], order[3])):
                    count[a] = count[b] = max(count[a], count[b])

        # discretise new curves
        for c in curves:
            if c in self.curves:
                continue
            ts, pts, cum = tables[c]
            L = cum[-1]
            ps, pe = cinfo[c]
            if ps is None:  # closed curve without a vertex
                n0 = self._add_node(pts[0], (1, c, ts[0]))
                start = end = n0
            else:
                start, end = self._point_node(gmsh, ps), self._point_node(gmsh, pe)
            bps = [(0.0, ts[0], start), (L, ts[-1], end)]
            for k, t in curve_hard.get(c, []):
                s = self._length_at_param(ts, cum, t)
                dup = next((b for b in bps if abs(b[0] - s) < tol), None)
                if dup:
                    res.hard_nodes[k] = ("node", dup[2])
                    continue
                xyz = gmsh.model.getValue(1, c, [t])
                nd = self._add_node(xyz, (1, c, t))
                res.hard_nodes[k] = ("node", nd)
                bps.append((s, t, nd))
            bps.sort()
            nodes, prim = [], []
            for s_i in range(len(bps) - 1):
                s0, t0_, n0_ = bps[s_i]
                s1 = bps[s_i + 1][0]
                nodes.append(n0_)
                prim.append(True)
                nseg = count[c] if len(bps) == 2 else base_count(s1 - s0)
                for i in range(1, nseg):
                    t = self._param_at_length(ts, cum, s0 + (s1 - s0) * i / nseg)
                    xyz = gmsh.model.getValue(1, c, [t])
                    nodes.append(self._add_node(xyz, (1, c, t)))
                    prim.append(i % 2 == 0)
            nodes.append(bps[-1][2])
            prim.append(True)
            self.curves[c] = {"start": start, "end": end, "nodes": nodes, "primary": prim}

        # build loops and the 2D domain
        dom = Domain()
        dom_global = []
        vertex_nodes = set(self.point_node.values())
        for loop in self._chain_loops(curves, cinfo):
            li = []
            for c, fwd in loop:
                cd = self.curves[c]
                seq = list(zip(cd["nodes"], cd["primary"]))
                if not fwd:
                    seq.reverse()
                for nd, pr in seq[:-1]:
                    di = dom.add(to2d(self.nodes[nd]), pr)
                    li.append(di)
                    dom_global.append(nd)
                    if nd in vertex_nodes:
                        dom.corners.add(di)
            if len(li) >= 2:
                dom.loops.append(li)
        hard_dom = {}
        for k in interior:
            nd = self._add_node(to3d(to2d(points[k])), (2, surface_tag, None))
            di = dom.add(to2d(points[k]), True)
            dom.hard.append(di)
            dom_global.append(nd)
            hard_dom[k] = nd
            res.hard_nodes[k] = ("node", nd)

        P2, elems, mapped, w = mesh_domain(dom, size, etype, optimize, min_quad_quality, structured)
        res.warnings += w
        res.mapped = mapped
        g = list(dom_global)
        for i in range(len(dom.pts), len(P2)):
            g.append(self._add_node(to3d(P2[i]), (2, surface_tag, None)))
        # drop unused interior hard points (outside the surface)
        used = set(i for e in elems for i in e)
        gel = [tuple(g[i] for i in e) for e in elems]

        # local indexing
        loc = {}
        for e in gel:
            for nd in e:
                if nd not in loc:
                    loc[nd] = len(loc)
        for k, hn in enumerate(res.hard_nodes):
            if hn != -1 and hn[1] not in loc:
                if hn[1] in hard_dom.values() and dom_global.index(hn[1]) not in used:
                    res.hard_nodes[k] = -1
                    continue
                loc[hn[1]] = len(loc)
        res.node_ids = [0] * len(loc)
        for nd, li in loc.items():
            res.node_ids[li] = nd
        res.nodes = [self.nodes[nd] for nd in res.node_ids]
        res.elements = [tuple(loc[nd] for nd in e) for e in gel]
        res.hard_nodes = [loc[h[1]] if h != -1 else -1 for h in res.hard_nodes]
        res.quality = [element_quality(P2, e) for e in elems]

        if write_to_gmsh:
            self._write(gmsh, surface_tag, curves, gel)
            res.node_tags = [self.tag_base + nd + 1 for nd in res.node_ids]

        ntri = sum(1 for e in res.elements if len(e) == 3)
        q = res.quality
        res.info = (f"surface {surface_tag}: {len(res.nodes)} nodes, {len(res.elements)} elements "
                    f"({len(res.elements) - ntri} quads, {ntri} triangles)"
                    + (f"; quality min {min(q):.3f}, avg {sum(q) / len(q):.3f}" if q else "")
                    + ("; structured grid" if mapped else "")
                    + f"; {1000 * (time.time() - t_start):.0f} ms")
        if points:
            res.info += "\nhard node index per point: " + ", ".join(str(h) for h in res.hard_nodes)
        if res.warnings:
            res.info += "\n" + "\n".join("warning: " + s for s in res.warnings)
        return res

    def _chain_loops(self, curves, cinfo):
        """Group curves into closed loops: [[(curve, forward), ...], ...]."""
        unused = list(curves)
        loops = []
        while unused:
            c = unused.pop(0)
            s, e = cinfo[c]
            loop = [(c, True)]
            if s is None or s == e:
                loops.append(loop)
                continue
            start, cur = s, e
            guard = 0
            while cur != start and guard < len(curves) + 2:
                guard += 1
                nxt = None
                for d in unused:
                    ds, de = cinfo[d]
                    if ds == cur:
                        nxt, fwd, cur = d, True, de
                        break
                    if de == cur:
                        nxt, fwd, cur = d, False, ds
                        break
                if nxt is None:
                    break
                unused.remove(nxt)
                loop.append((nxt, fwd))
            loops.append(loop)
        return loops

    def _write(self, gmsh, surf, curves, gel):
        if self.tag_base is None:
            self.tag_base = int(gmsh.model.mesh.getMaxNodeTag())
        tag = lambda nd: self.tag_base + nd + 1
        # points
        for c in curves:
            for nd in (self.curves[c]["start"], self.curves[c]["end"]):
                dim, etag, _ = self.owner[nd]
                if dim == 0 and nd not in self.written_nodes:
                    gmsh.model.mesh.addNodes(0, etag, [tag(nd)], list(self.nodes[nd]))
                    gmsh.model.mesh.addElementsByType(etag, 15, [], [tag(nd)])
                    self.written_nodes.add(nd)
        # curves (interior nodes + line elements)
        for c in curves:
            if c in self.written_curves:
                continue
            cd = self.curves[c]
            inner = [nd for nd in cd["nodes"] if self.owner[nd][0] == 1 and nd not in self.written_nodes]
            if inner:
                gmsh.model.mesh.addNodes(1, c, [tag(nd) for nd in inner],
                                         [x for nd in inner for x in self.nodes[nd]],
                                         [self.owner[nd][2] for nd in inner])
                self.written_nodes.update(inner)
            seg = []
            for a, b in zip(cd["nodes"][:-1], cd["nodes"][1:]):
                seg += [tag(a), tag(b)]
            gmsh.model.mesh.addElementsByType(c, 1, [], seg)
            self.written_curves.add(c)
        # surface nodes + elements
        inner = sorted(set(nd for e in gel for nd in e if self.owner[nd][0] == 2 and nd not in self.written_nodes))
        if inner:
            gmsh.model.mesh.addNodes(2, surf, [tag(nd) for nd in inner], [x for nd in inner for x in self.nodes[nd]])
            self.written_nodes.update(inner)
        tris = [tag(nd) for e in gel if len(e) == 3 for nd in e]
        quads = [tag(nd) for e in gel if len(e) == 4 for nd in e]
        if tris:
            gmsh.model.mesh.addElementsByType(surf, 2, [], tris)
        if quads:
            gmsh.model.mesh.addElementsByType(surf, 3, [], quads)


def mesh_surface(surface_tag, size, elem_type="quad", points=None, optimize=3, structured=True,
                 write_to_gmsh=False, mesher=None):
    """Convenience wrapper. Pass the same `mesher` (GmshMesher2D) for several surfaces that share curves."""
    mesher = mesher or GmshMesher2D()
    return mesher.mesh_surface(surface_tag, size, elem_type, points, optimize, structured, write_to_gmsh)


def extract_mesh(results, start_id=1, use_gmsh_tags=False):
    """Nodes and element connectivity of one or several meshed surfaces.

    results       : a SurfaceMesh, or a list of SurfaceMesh from the same GmshMesher2D
                    (nodes shared by several surfaces appear only once)
    start_id      : id of the first node (1 = one-based like gmsh / FE solvers, 0 = zero-based)
    use_gmsh_tags : use the gmsh node tags as ids (requires write_to_gmsh=True); start_id is then ignored

    Returns (node_ids, nodes, elements):
        node_ids : [id, ...]
        nodes    : [(x, y, z), ...]                 nodes[k] has id node_ids[k]
        elements : [[id1, id2, id3], [id1, id2, id3, id4], ...]   triangles / quads,
                   counter-clockwise about the surface normal

    Example
    -------
        ids, nodes, elems = extract_mesh(res)
        for nid, (x, y, z) in zip(ids, nodes): ...
        for e in elems: print(e)        # e.g. [1, 2, 3, 4]
    """
    if isinstance(results, SurfaceMesh):
        results = [results]
    gid_to_id, node_ids, nodes, elements = {}, [], [], []
    for r in results:
        if use_gmsh_tags and not r.node_tags:
            raise ValueError("use_gmsh_tags=True needs meshes created with write_to_gmsh=True")
        for li, gid in enumerate(r.node_ids):
            if gid not in gid_to_id:
                nid = r.node_tags[li] if use_gmsh_tags else start_id + len(nodes)
                gid_to_id[gid] = nid
                node_ids.append(nid)
                nodes.append(tuple(r.nodes[li]))
        for e in r.elements:
            elements.append([gid_to_id[r.node_ids[li]] for li in e])
    return node_ids, nodes, elements


def extract_mesh_from_gmsh(surface_tags=None):
    """Nodes and 2D elements as stored in the gmsh model (any 2D mesh, not only ours).

    surface_tags : list of surface tags (None = all surfaces)
    Returns (node_ids, nodes, elements) with gmsh node tags as ids - same layout as extract_mesh.
    """
    import gmsh
    tags = surface_tags if surface_tags is not None else [t for _, t in gmsh.model.getEntities(2)]
    elements, used = [], set()
    for s in tags:
        etypes, _, enodes = gmsh.model.mesh.getElements(2, s)
        for et, nn in zip(etypes, enodes):
            k = gmsh.model.mesh.getElementProperties(et)[3]  # nodes per element
            nn = [int(x) for x in nn]
            for i in range(0, len(nn), k):
                elements.append(nn[i:i + k])
                used.update(nn[i:i + k])
    all_tags, coords, _ = gmsh.model.mesh.getNodes()
    xyz = {int(t): (float(coords[3 * i]), float(coords[3 * i + 1]), float(coords[3 * i + 2]))
           for i, t in enumerate(all_tags)}
    node_ids = sorted(used)
    return node_ids, [xyz[t] for t in node_ids], elements


# ---------------------------------------------------------------- small vector helpers
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 0 else (0.0, 0.0, 1.0)