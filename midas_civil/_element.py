from ._mapi import MidasAPI,NX
from ._node import Node,nodeByID,nodesInGroup
from ._group import _add_node_2_stGroup,Group, _add_elem_2_stGroup
import numpy as np
# from scipy.interpolate import splev, splprep , interp1d , Akima1DInterpolator
from math import hypot,ceil
from ._utils import _convItem2List , _longestList,sFlatten
from colorama import Fore,Style
from typing import Literal
from ._material import Material
from ._section import Section
_meshType = Literal['Quad','Tri','SS_T','SS_Q','SS_T+Q']
_extrudeInp = Literal['XYZ','NODE_ID']
_order = Literal['ID','XYZ','XZY','YXZ','YZX','ZXY','ZYX']
_elmDivide1D = Literal['N_Div','Distance','Ratio','M_Size']


_location2Index = {
    'XYZ' : (0,1,2),
    'XZY' : (0,2,1),
    'YXZ' : (1,0,2),
    'YZX' : (1,2,0),
    'ZXY' : (2,0,1),
    'ZYX' : (2,1,0),
}

def _cell(point): #SIZE OF GRID - string format
    # return str(f"{int(point.X//size)},{int(point.Y//size)},{int(point.Z//size)}")
    return str(f"{int(point[0])},{int(point[1])},{int(point[2])}")


def line_intersection_ts(A, B):
    tol=1e-12
    p1, p2 = np.asarray(A[0], float), np.asarray(A[1], float)
    p3, p4 = np.asarray(B[0], float), np.asarray(B[1], float)

    d1, d2, w = p2 - p1, p4 - p3, p3 - p1
    eps = tol * max(1.0, np.abs([p1, p2, p3, p4]).max())

    n = np.cross(d1, d2)
    n2 = n @ n

    # parallel (or zero-length) segments: ignore
    if n2 < tol**2 * (d1 @ d1) * (d2 @ d2) or n2 == 0.0:
        return None

    # skew lines
    if abs(w @ n) / np.sqrt(n2) > eps:
        return None

    t = np.cross(w, d2) @ n / n2
    s = np.cross(w, d1) @ n / n2
    if -tol <= t <= 1 + tol and -tol <= s <= 1 + tol:
        return t, s
    return None

def _createSurface(points,mSize,tagID,bDivide=True):
    import gmsh
    final_points, num_points = _dividePoints(points,mSize,bDivide=bDivide)
    
    point_tags = []
    for pt in final_points:
        # print(pt)
        point_tags.append(gmsh.model.occ.addPoint(pt[0],pt[1],pt[2],mSize))

    line_tags = []
    for i in range(num_points):
        start = point_tags[i]  
        end = point_tags[(i+1) % num_points]
        line_tags.append(gmsh.model.occ.addLine(start, end))
    loop = gmsh.model.occ.addCurveLoop(line_tags)
    # surface = gmsh.model.occ.addPlaneSurface([loop],tag=tagID)
    surface = gmsh.model.occ.addSurfaceFilling(loop, tag=tagID)
    gmsh.model.occ.synchronize()
    return surface

def _dividePoints(points,mSize,bDivide):
    num_points = len(points)
    finer_points = [[points[0]]]
    if bDivide:
        for q in range(num_points):
            s_node = points[q]
            e_node = points[(q+1)% num_points]

            dist_node = hypot(e_node[0]-s_node[0],e_node[1]-s_node[1],e_node[2]-s_node[2])
            n_div = max(int(round(dist_node/mSize)),1)

            int_nodes = np.linspace(s_node,e_node,n_div+1)
            finer_points.append(int_nodes[1:])

        final_points = sFlatten(finer_points)[:-1]
    else:
        final_points = points

    num_points = len(final_points)

    return final_points,num_points

def _SInterp(angle,num_points):
    ''' Angle -> Input list | Num Points -> Output length'''
    from scipy.interpolate import interp1d , Akima1DInterpolator
    num_points = max(1,num_points)
    angle = _convItem2List(angle)
    if len(angle) == 1 : 
        angle.append(angle[0])
        angle.append(angle[0])
    if len(angle) == 2 : 
        angle.append(angle[-1])
        angle[1] = (angle[0]+angle[2])*0.5

    num_angle = len(angle)
    angle_intrp_x = [0]
    angle_intrp_y = [angle[0]]
    for a in range(num_angle-1):
        angle_intrp_x.append((a+1)*(num_points-1)/(num_angle-1))
        angle_intrp_y.append(angle[a+1])

    _alignment = Akima1DInterpolator(angle_intrp_x, angle_intrp_y,method='makima')
    angle_intrp_func = interp1d(angle_intrp_x, angle_intrp_y)

    angle_intrp_finalY = []
    for i in range(num_points):
        angle_intrp_finalY.append(_alignment(i))

    return angle_intrp_finalY

def _interpolateAlignment(pointsArray,n_seg=10,deg=1,mSize=0,includePoint:bool=True,div_axis="L") -> list:
    ''' Returns point list and beta angle list'''
    from scipy.interpolate import splev, splprep
    pointsArray = np.array(pointsArray)
    x_p, y_p , z_p  = pointsArray[:,0] , pointsArray[:,1] , pointsArray[:,2]

    if deg < 1 :
        deg = 1
    if deg > len(pointsArray)-1:
        deg = len(pointsArray)-1

    #-- Actual length ----

    tck, u = splprep([x_p, y_p, z_p], s=0, k=deg)

    u_fine = np.linspace(0, 1, 500)
    x_den, y_den, z_den = splev(u_fine, tck)

    dx = np.diff(x_den)
    dy = np.diff(y_den)
    dz = np.diff(z_den)
    dl=[]
    for i in range(len(dx)):
        dl.append(hypot(dx[i],dy[i],dz[i]))

    cum_l = np.insert(np.cumsum(dl),0,0)
    total_l = cum_l[-1]


    if n_seg==0 or mSize!=0:
        n_seg=int(total_l/mSize)


    if div_axis == "X":
        eq_x = np.linspace(x_p[0],x_p[-1],n_seg+1)
        interp_u = np.interp(eq_x,x_den,u_fine)
    elif div_axis == "Y":
        eq_y = np.linspace(y_p[0],y_p[-1],n_seg+1)
        interp_u = np.interp(eq_y,y_den,u_fine)
    elif div_axis == "Z":
        eq_z = np.linspace(z_p[0],z_p[-1],n_seg+1)
        interp_u = np.interp(eq_z,z_den,u_fine)
    else :
        eq_len = np.linspace(0,total_l,n_seg+1)
        interp_u = np.interp(eq_len,cum_l,u_fine)


    if includePoint:
        interp_u = np.sort(np.append(interp_u,u[1:-1])).tolist()

        eq_u = 1/n_seg # for filtering close points
    
        new_u = []
        skip=0
        for i in range(len(interp_u)-1):
            if skip == 1:
                skip = 0 
                continue
            if interp_u[i+1]-interp_u[i] < 0.2*eq_u:
                if interp_u[i] in u:
                    new_u.append(interp_u[i])
                    skip=1
                else:
                    new_u.append(interp_u[i+1])
                    skip=1
            else:
                new_u.append(interp_u[i])
        new_u.append(interp_u[-1])
    else:
        new_u = interp_u


    interp_x, interp_y , interp_z = splev(new_u, tck)


    align_fine_points  = [ [round(x,9), round(y,9), round(z,9)] for x, y, z in zip(interp_x, interp_y , interp_z) ]

    return align_fine_points


def _interpolateAlignmentBySpan(pointsArray, n_seg=2, deg=3, mSize=0, div_axis="L",) -> list:
    """
    Smooth spline through all points, then divide EACH span (point i -> point i+1)
    separately, so every input point is kept exactly.

    pointsArray : [(x, y), ...] or [(x, y, z), ...]
    n_seg       : segments per span (used when mSize == 0)
    deg         : spline degree (clamped to 1 .. len(points)-1)
    mSize       : target segment size; if > 0, each span gets ceil(span_length / mSize) segments
    div_axis    : "L" equal arc length, "X"/"Y"/"Z" equal steps along that axis
    n_fine      : dense samples per span used to measure length / invert the axis
    Returns     : [[x, y, z], ...]
    """
    from scipy.interpolate import splev, splprep
    import math

    n_fine=1000

    pts = np.asarray(pointsArray, dtype=float)
    if pts.shape[1] == 2:                                   # allow 2D input
        pts = np.column_stack([pts, np.zeros(len(pts))])
    x_p, y_p, z_p = pts[:, 0], pts[:, 1], pts[:, 2]

    deg = max(1, min(deg, len(pts) - 1))
    tck, u = splprep([x_p, y_p, z_p], s=0, k=deg)           # u[i] = parameter of input point i

    axis = {"X": 0, "Y": 1, "Z": 2}.get(div_axis.upper())
    out_u = [u[0]]

    for i in range(len(u) - 1):
        u0, u1 = u[i], u[i + 1]
        u_f = np.linspace(u0, u1, n_fine + 1)               # dense samples inside this span only
        P = np.array(splev(u_f, tck))                       # shape (3, n_fine+1)

        seg_len = np.sqrt((np.diff(P, axis=1) ** 2).sum(axis=0))
        cum_l = np.insert(np.cumsum(seg_len), 0, 0.0)
        span_l = cum_l[-1]

        n = math.ceil(span_l / mSize) if mSize > 0 else n_seg
        n = max(1, n)

        if axis is None:                                    # equal arc length
            target, ref = np.linspace(0.0, span_l, n + 1), cum_l
        else:                                               # equal coordinate steps
            ref = P[axis]
            target = np.linspace(ref[0], ref[-1], n + 1)
            if ref[-1] < ref[0]:                            # np.interp needs increasing x
                ref, u_f, target = ref[::-1], u_f[::-1], target
        u_span = np.interp(target, ref, u_f)
        u_span[0], u_span[-1] = u0, u1                      # snap ends to the exact input points
        out_u.extend(u_span[1:])

    xs, ys, zs = splev(out_u, tck)
    return [[round(float(a), 9), round(float(b), 9), round(float(c), 9)] for a, b, c in zip(xs, ys, zs)]


def _nodeDIST(a:Node,b:Node):
    return round(hypot((a.X-b.X),(a.Y-b.Y),(a.Z-b.Z)),9)

def _nodeAngleVector(b:Node,a:Node):

    Z_new = np.array([0.000001,0,1])
    X_new = np.array([(a.X-b.X),(a.Y-b.Y),(a.Z-b.Z)])
    Y_new = np.cross(Z_new, X_new)

    Z_new = np.cross(X_new, Y_new) # Recomputing

    X_new = X_new / (np.linalg.norm(X_new)+0.000001)
    Y_new = Y_new / (np.linalg.norm(Y_new)+0.000001)
    Z_new = Z_new / (np.linalg.norm(Z_new)+0.000001)


    return [X_new,Y_new,Z_new]


def _triangleAREA(a:Node,b:Node,c:Node):
    v1 = np.array([a.X-b.X,a.Y-b.Y,a.Z-b.Z])
    v2 = np.array([b.X-c.X,b.Y-c.Y,b.Z-c.Z])
    mag = np.linalg.norm(np.cross(v1, v2))
    return float(0.5 * mag) , np.cross(v1, v2)/mag

def _calcVector(deltaLocation,angle=0): # Returns normalised local X,Y,Z for line
    Z_new = np.array([0.000001,0,1])
    X_new = np.array(deltaLocation)
    Y_new = np.cross(Z_new, X_new)

    Z_new = np.cross(X_new, Y_new) # Recomputing

    X_new = X_new / (np.linalg.norm(X_new)+0.000001)
    Y_new = Y_new / (np.linalg.norm(Y_new)+0.000001)
    Z_new = Z_new / (np.linalg.norm(Z_new)+0.000001)

    from scipy.spatial.transform import Rotation as R
    p_y = np.array(Y_new)
    p_z = np.array(Z_new)

    axis = np.array(X_new)
    theta = np.deg2rad(angle)               # or radians directly
    rot = R.from_rotvec(axis * theta)           # axis-angle as rotation vector
    
    rt_y = rot.apply(p_y)                         # rotated point around axis through origin
    rt_z = rot.apply(p_z)  
    
    return [X_new,rt_y,rt_z]

def _rotatePT(pt,axis,deg):
    from scipy.spatial.transform import Rotation as R
    p = np.array(pt)
    axis = np.array(axis)
    theta = np.deg2rad(deg)               # or radians directly
    rot = R.from_rotvec(axis * theta)           # axis-angle as rotation vector
    return rot.apply(p)                         # rotated point around axis through origin

def _pointOffset(pts,yEcc=0,zEcc=0,angle=0):
    from ._utils import _matchArray

    angle2 = _matchArray(pts,angle)
    yEcc2 = _matchArray(pts,yEcc)
    zEcc2 = _matchArray(pts,zEcc)

    norm = []
    norm.append(_calcVector(np.subtract(pts[1],pts[0]),angle2[0]))    # first X- along vector

    for i in range(len(pts)-2): # Averaged X- along vector for middle points
        X_new1 = np.array(np.subtract(pts[i+1],pts[i]))
        X_new2 = np.array(np.subtract(pts[i+2],pts[i+1]))

        X_new1 = X_new1 / (np.linalg.norm(X_new1)+0.000001)
        X_new2 = X_new2 / (np.linalg.norm(X_new2)+0.000001)

        norm.append(_calcVector(np.add(X_new1,X_new2),angle2[i+1]))

    norm.append(_calcVector(np.subtract(pts[-1],pts[-2]),angle2[-1])) # last X- along vector

    # print(norm)

    pt_new = []
    for i in range(len(pts)):
        pt_new.append(pts[i]+yEcc2[i]*norm[i][1]+zEcc2[i]*norm[i][2])

    return pt_new


def _ADD_ELEM(self):
    """
    Adds an element to the main list. If the ID is 0, it auto-increments.
    If the ID already exists, it replaces the existing element.
    """

    # ------------  ID assignment -----------------------
    if NX.onlyNode == False :
        id = int(self.ID)

        count = Element.maxID+1
        if id == 0:
            self.ID = count
            Element.elements.append(self)
            Element.ids.add(int(self.ID))
            Element.maxID+= 1
        elif id in Element.ids:
            Element._deleteElem(id)
            if NX.SHOW_OUPTUT_IN_TERMINAL: print(f'⚠️  Element with ID {id} already exists! It will be overwritten.')
            # index = Element.ids.index(id)
            # Element.elements[index] = self
            Element.elements.append(self)
            Element.ids.add(id)
        else:
            self.ID = id
            Element.elements.append(self)
            Element.ids.add(int(self.ID))
            if id > Element.maxID:
                Element.maxID = id
        Element.__elemDIC__[str(self.ID)] = self
        cell_loc = _cell(self.CENTER)
        
        if cell_loc in Element.Grid:
            Element.Grid[cell_loc].append(self)
        else:
            Element.Grid[cell_loc]=[]
            Element.Grid[cell_loc].append(self)
        
        # ------------  Group assignment -----------------------
        if self._GROUP == "" :
            pass
        elif isinstance(self._GROUP, list):
            for gpName in self._GROUP:
                _add_elem_2_stGroup(self.ID,gpName)
                # for nd in self.NODE:
                _add_node_2_stGroup(self.NODE,gpName)
        elif isinstance(self._GROUP, str):
            _add_elem_2_stGroup(self.ID,self._GROUP)
            # for nd in self.NODE:
            _add_node_2_stGroup(self.NODE,self._GROUP)

        
        if isinstance(self.MATL,str):
            self.MATL = Material._dic.get(self.MATL,99)

        if isinstance(self.SECT,str):
            self.SECT = Section._dic.get(self.SECT,99)


    else:
        if self._GROUP == "" :
            pass
        elif isinstance(self._GROUP, list):
            for gpName in self._GROUP:
                for nd in self.NODE:
                    _add_node_2_stGroup(nd,gpName)
        elif isinstance(self._GROUP, str):
            for nd in self.NODE:
                _add_node_2_stGroup(nd,self._GROUP)
            





def _updateElem(self):
    """Sends a PUT request to update a single element in Midas."""
    js2s = {'Assign': {self.ID: _Obj2JS(self)}}
    MidasAPI('PUT', '/db/elem', js2s)
    return js2s

def _Obj2JS(obj):
    """Converts a Python element object to its JSON dictionary representation."""
    # Base attributes common to many elements
    js = {
        "TYPE": obj.TYPE,
        "MATL": obj.MATL,
        "SECT": obj.SECT,
        "NODE": obj.NODE,
    }
    
    # Add optional attributes if they exist on the object
    if hasattr(obj, 'ANGLE'): js["ANGLE"] = obj.ANGLE
    if hasattr(obj, 'STYPE'): js["STYPE"] = obj.STYPE
    
    # Handle type-specific and subtype-specific attributes
    if obj.TYPE == 'TENSTR': # Tension/Hook/Cable
        # Tension-only (stype=1) - can have TENS parameter
        if obj.STYPE == 1:
            if hasattr(obj, 'TENS'): js["TENS"] = obj.TENS
            if hasattr(obj, 'T_LIMIT'): js["T_LIMIT"] = obj.T_LIMIT
            if hasattr(obj, 'T_bLMT'): js["T_bLMT"] = obj.T_bLMT
        
        # Hook (stype=2) - has NON_LEN parameter
        elif obj.STYPE == 2:
            if hasattr(obj, 'NON_LEN'): js["NON_LEN"] = obj.NON_LEN
        
        # Cable (stype=3) - has CABLE, NON_LEN, and TENS parameters
        elif obj.STYPE == 3:
            if hasattr(obj, 'CABLE'): js["CABLE"] = obj.CABLE
            if hasattr(obj, 'NON_LEN'): js["NON_LEN"] = obj.NON_LEN
            if hasattr(obj, 'TENS'): js["TENS"] = obj.TENS

    elif obj.TYPE == 'COMPTR': # Compression/Gap
        # Compression-only (stype=1) - can have TENS, T_LIMIT, T_bLMT
        if obj.STYPE == 1:
            if hasattr(obj, 'TENS'): js["TENS"] = obj.TENS
            if hasattr(obj, 'T_LIMIT'): js["T_LIMIT"] = obj.T_LIMIT
            if hasattr(obj, 'T_bLMT'): js["T_bLMT"] = obj.T_bLMT
        
        # Gap (stype=2) - has NON_LEN parameter
        elif obj.STYPE == 2:
            if hasattr(obj, 'NON_LEN'): js["NON_LEN"] = obj.NON_LEN

    elif obj.TYPE == 'WALL': # Wall
            js["WALL"] = obj.WID
            js["W_TYPE"] = obj.WTYPE
            js["W_CON"] = 0


    return js

def _JS2Obj(id, js):
    """Converts a JSON dictionary back into a Python element object during sync."""
    elem_type = js.get('TYPE')
    
    # Prepare arguments for constructors
    args = {
        'id': int(id),
        'mat': js.get('MATL'),
        'sect': js.get('SECT'),
        'node': js.get('NODE'),
        'angle': js.get('ANGLE'),
        'stype': js.get('STYPE')
    }

    args['node'] = [x for x in args['node'] if x != 0]
    nNodes = len(args['node'])
    # Prepare individual parameters for optional/subtype-specific parameters
    non_len = js.get('NON_LEN')
    cable_type = js.get('CABLE')
    tens = js.get('TENS')
    t_limit = js.get('T_LIMIT')

    #Wall type
    w_type = js.get('W_TYPE')
    w_id = js.get('WALL')

    if elem_type == 'BEAM':
        Element.Beam(args['node'][0], args['node'][1], args['mat'], args['sect'], args['angle'], '', args['id'])
    elif elem_type == 'TRUSS':
        Element.Truss(args['node'][0], args['node'][1], args['mat'], args['sect'], args['angle'],'',  args['id'])
    elif elem_type == 'PLATE':
        Element.Plate(args['node'][:nNodes], args['stype'], args['mat'], args['sect'], args['angle'], '', args['id'])
    elif elem_type == 'WALL':
        Element.Wall(args['node'][:nNodes], args['stype'],w_type,w_id, args['mat'], args['sect'], '', args['id'])
    elif elem_type == 'TENSTR':
        Element.Tension(args['node'][0], args['node'][1], args['stype'], args['mat'], args['sect'], args['angle'], '', args['id'], non_len, cable_type, tens, t_limit)
    elif elem_type == 'COMPTR':
        Element.Compression(args['node'][0], args['node'][1], args['stype'], args['mat'], args['sect'], args['angle'], '', args['id'], tens, t_limit, non_len)
    elif elem_type == 'SOLID':
        Element.Solid(nodes=args['node'][:nNodes], mat=args['mat'],group='', id=args['id'])


class _helperELEM:
    ID, TYPE, MATL,SECT,NODE,ANGLE,LENGTH,STYPE,AREA,NORMAL,CENTER,LOCALX,LOCALY,LOCALZ = 0,0,0,0,0,0,0,0,0,0,0,0,0,0
class _common:
    """Common base class for all element types."""
    def __str__(self):
        return str(f'ID = {self.ID} \nJSON : {_Obj2JS(self)}\n')

    def update(self):
        return _updateElem(self)

# --- Main Element Class ---
class Element():
    """
    Main class to create and manage structural elements like Beams, Trusses,
    Plates, Tension/Compression-only elements, and Solids.
    """
    elements:list[_helperELEM] = []
    ids:set[int] = set()
    maxID:int = 0
    __elemDIC__ = {}
    Grid ={}    # Node object in cube grid

    
    lastLoc = (0,0,0) #Last Location created using Beam element
    '''Last Node Location created by Beam / Truss element - (x,y,z)'''

    @staticmethod
    def _deleteElem(eID):
        if int(eID) in Element.ids:
            eObj = elemByID(eID)
            cell_loc = _cell(eObj.CENTER)
            Element.elements.remove(eObj)
            Element.ids.remove(eID)
            Element.__elemDIC__.pop(str(eID))
            Element.Grid[cell_loc].remove(eObj)
            
            

    @classmethod
    def json(cls):
        # if _quadShape.shapes!=[]: Element.Plate.__meshShapes()
        json_data = {"Assign": {}}
        for elem in cls.elements:
            js = _Obj2JS(elem)
            json_data["Assign"][elem.ID] = js
        return json_data

    @classmethod
    def create(cls):
        if cls.elements:
            MidasAPI("PUT", "/db/ELEM", Element.json())
            # __maxNos__ = 20_000  #20_000 elements can be sent in a single request
            # __numItem__ = len(cls.elements)
            # __nTime__ = int(__numItem__/__maxNos__)+1

            # if __nTime__ == 1:
            #     MidasAPI("PUT", "/db/ELEM", Element.json())
            # else:
            #     __remainItem__ = __numItem__
            #     for n in range(__nTime__):
            #         json = {"Assign":{}}
            #         __nElem_c__ = min(__maxNos__,__remainItem__)
            #         for q in range(__nElem_c__):
            #             elem=cls.elements[n*__maxNos__+q]
            #             js = _Obj2JS(elem)
            #             json["Assign"][elem.ID] = js
            #         MidasAPI("PUT","/db/ELEM",json)
            #         __remainItem__ -= __maxNos__
        

    @staticmethod
    def get():
        return MidasAPI("GET", "/db/ELEM")

    @staticmethod
    def sync():
        if Node.nodes == []:
            Node.sync()
        a = Element.get()
        if a and 'ELEM' in a and a['ELEM']:
            Element.clear()
            for elem_id, data in a['ELEM'].items():
                _JS2Obj(elem_id, data)

        NX._isSyncNodeElem = True

    @staticmethod
    def delete(ids:list=None):
        if ids is None:
            MidasAPI("DELETE", "/db/ELEM")
            Element.clear()
        else:
            nIDSSTR = [str(nID) for nID in ids]
            de = [Element._deleteElem(nID) for nID in ids]
            listofids = ",".join(nIDSSTR)
            MidasAPI('DELETE',f'/db/ELEM/{listofids}')
                    
    
    @staticmethod
    def clear():
        Element.elements = []
        Element.ids = set()
        Element.__elemDIC__={}
        Element.maxID = 0
        Element.Grid = {}
        # _curve.curves = []
        # _quadShape.shapes = []

    # ----------  ELEMENT RELATED OPERATION  ---------------
    @staticmethod
    def divide_1D(elmID,div_type:_elmDivide1D='N_Div',div_input=2,group=None):
        '''
        div_type = 'N_Div','Distance','Ratio'
        div_input = int if N_Div , float if M_Size , list if Distance or Ratio ,
        '''
        #
        # 
        elmObj = elemByID(elmID)
        _dividedElems = []
        # print("DIVIDE RATIO - ",div_input)


        # Finding structure groups
        elm_strGroups = []
        for gp in Group.Structure.Groups:
            if elmID in gp.ELIST:
                elm_strGroups.append(gp.NAME)
        if group is not None:
            if isinstance(group,str):
                elm_strGroups.append(group)
            if isinstance(group,(list,tuple,set)):
                for gp in group:
                    elm_strGroups.append(gp)


        start_loc = nodeByID(elmObj.NODE[0]).LOC
        end_loc = nodeByID(elmObj.NODE[1]).LOC
        elm_mat = elmObj.MATL
        elm_sect = elmObj.SECT
        elm_angle = elmObj.ANGLE
        elm_type = elmObj.TYPE
        elm_localX = elmObj.LOCALX
        elm_length = elmObj.LENGTH
        s_locc = np.array(start_loc) 
        unit_vec = np.array(elm_localX)


        
        

        if div_type == 'Ratio':
            div_input = [ratio*elm_length for ratio in div_input if ratio not in (0, 1)]
            div_type = 'Distance'
            # print("ELEM LEN - ",elm_length)
            # print("DIVIDE LENGTH - ",div_input)
            

        if div_type == 'M_Size':
            div_input = round(elm_length/div_input)
            div_type = 'N_Div'


        # Create nodes and then elements
        if div_type == 'N_Div':
            
            div_input = max(int(div_input),1)
            nodes = Node.SE(start_loc,end_loc,div_input,group=elm_strGroups)   # list of node objects

        elif div_type == 'Distance':
            
            distance = []

            for dist in div_input:
                if dist < 0: dist = elm_length+dist
                distance.append(round(dist,8))

            distance = sorted(set(distance))
            distance = [x for x in distance if x not in (0, round(elm_length,8))]
            # print(div_input)
            # print(distance)
            # print("-- -- "*5)

            if distance == [] :
                return [elmObj]

            if distance[-1] > elm_length or distance[0] < 0:
                print("Error: Distance input is incorrect. It is more than element length")
                return [elmObj]

            nodes = [Node(*(s_locc+unit_vec*dist),group=elm_strGroups) for dist in distance]
            nodes.insert(0,nodeByID(elmObj.NODE[0]))
            nodes.append(nodeByID(elmObj.NODE[-1]))
                

    

        # Delete Current element            
        Element._deleteElem(elmID)        
              
        if elm_type == 'BEAM':
            _dividedElems.append(Element.Beam(nodes[0].ID,nodes[1].ID,elm_mat,elm_sect,elm_angle,elm_strGroups,elmID))
            for i in range(len(nodes)-2):
                _dividedElems.append(Element.Beam(nodes[i+1].ID,nodes[i+2].ID,elm_mat,elm_sect,elm_angle,elm_strGroups))

        elif elm_type == 'TRUSS':
            _dividedElems.append(Element.Truss(nodes[0].ID,nodes[1].ID,elm_mat,elm_sect,elm_angle,elm_strGroups,elmID))
            for i in range(len(nodes)-2):
                _dividedElems.append(Element.Truss(nodes[i+1].ID,nodes[i+2].ID,elm_mat,elm_sect,elm_angle,elm_strGroups))

        else:
            print("Only Beam and Truss are supported right now.")
            return False
        
        return _dividedElems


    @staticmethod
    def translate(elmID):
        pass

    @staticmethod
    def intersect_1D(elmIDs,nodeGroup=None):
        elm_div_ratio = {}
        n_elems = len(elmIDs)


        for i in range(n_elems):
            elm_div_ratio[elmIDs[i]] = []

        for i in range(n_elems-1):
            for j in range(n_elems-1-i):
                # print(f"{elmIDs[i]} --> {elmIDs[i+j+1]}")
                elem_1 = elemByID(elmIDs[i])
                elem_2 = elemByID(elmIDs[i+j+1])


                line_1 = (nodeByID(elem_1.NODE[0]).LOC,nodeByID(elem_1.NODE[1]).LOC)
                line_2 = (nodeByID(elem_2.NODE[0]).LOC,nodeByID(elem_2.NODE[1]).LOC)

                res_int = line_intersection_ts(line_1,line_2)

                if res_int is None:
                    res_int = None,None

                t,s = res_int

                if t is not None: elm_div_ratio[elem_1.ID].append(t)
                if s is not None: elm_div_ratio[elem_2.ID].append(s)

                

        # print(elm_div_ratio)
        output_elms = []
        divided_nIDs = []
        for elmID,dist_rat in elm_div_ratio.items():
            if dist_rat != []:
                _tempElems = Element.divide_1D(elmID,'Ratio',dist_rat)
                for i in range(len(_tempElems)-1):
                    divided_nIDs.append(_tempElems[i].NODE[1])
                output_elms.append(_tempElems)


        nID_intersect = list(set(divided_nIDs))
        if nodeGroup is not None:
            if isinstance(nodeGroup, list):
                for gpName in nodeGroup:
                    _add_node_2_stGroup(nID_intersect,gpName)
            elif isinstance(nodeGroup, str):
                _add_node_2_stGroup(nID_intersect,nodeGroup)
  
        return output_elms
    
    # --- Element Type Subclasses ---
    class Wall(_common):
        def __init__(self, nodes: list, stype: int = 2, wtype:int = 0, wID:int = 1,mat: int = 1, sect: int = 1, group = "" , id: int = None):
            """
            Creates a WALL element.
            
            Parameters:
                nodes: List of node IDs [n1, n2, n3, n4]
                stype: Element subtype (1=Membrane, 2=Plate) (default 2)
                wtype: Wall type (0=Plate Base, 1=CRB-Pin , 2=CRB-Fixed) (default 0)
                wID: Wall ID (default 1)
                mat: Material property number (default 1)
                sect: Section (thickness) property number (default 1)
                angle: Material angle for orthotropic materials in degrees (default 0.0)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default None for auto-increment)
            
            Examples:
                ```python
                # Plate type Wall element
                Element.Wall([1, 2, 3, 4], stype=2, mat=2, sect=1)
  
                ```
            """
            if id == None: id =0
            self.ID = id
            self.TYPE = 'WALL'
            self.MATL = mat
            self.SECT = sect
            
            self.STYPE = stype  #  1. Membrane or  2. Plate
            self.WTYPE = wtype  #  0. Plate Base,  1. CRB-Pin ,  2. CRB-Fix
            self.WID = wID  
            self._GROUP = group


            self.NODE = nodes
            _n1 = nodeByID(nodes[0])
            _n2 = nodeByID(nodes[1])
            _n3 = nodeByID(nodes[2])
            _n4 = nodeByID(nodes[3])
            a1 , n1 = _triangleAREA(_n1,_n2,_n3)
            a2 , n2 = _triangleAREA(_n3,_n4,_n1)
            self.AREA = a1+a2
            self.NORMAL = (n1+n2)/np.linalg.norm((n1+n2+0.000001))
            self.CENTER = np.average([_n1.LOC,_n2.LOC,_n3.LOC,_n4.LOC],0)
                

            _ADD_ELEM(self)


    class Beam(_common):

        def __init__(self, i: int, j: int, mat: int = 1, sect: int = 1, angle: float = 0, group:str = "" , id: int = None,bLocalAxis:bool=False):
            """
            Creates a BEAM element for frame analysis.
            
            Parameters:
                i: Start node ID
                j: End node ID  
                mat: Material property number (default 1)
                sect: Section property number (default 1)
                angle: Beta angle for section orientation in degrees (default 0.0)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default None for auto-increment)
                
            
            Examples:
                ```python
                # Simple beam with default properties
                Element.Beam(1, 2)
                
                # Beam with specific material and section
                Element.Beam(1, 2, mat=2, sect=3)
                
                # Beam with 90° rotation (strong axis vertical)
                Element.Beam(1, 2, mat=1, sect=1, angle=90.0)
                
                # Beam with specific ID
                Element.Beam(1, 2, mat=1, sect=1, angle=0.0, id=100)
                ```
            """
            if id == None: id =0
            self.ID = id
            self.TYPE = 'BEAM'
            self.MATL = mat
            self.SECT = sect
            self.NODE = [i, j]
            self.ANGLE = angle
            self._GROUP = group
            
            _n1 = nodeByID(i)
            _n2 = nodeByID(j)
            self.LENGTH = _nodeDIST(_n1,_n2)
            self.CENTER = np.average([_n1.LOC,_n2.LOC],0)
            _dirVect = np.subtract(_n2.LOC,_n1.LOC)
            self.LOCALX = np.round(_dirVect/(np.linalg.norm(_dirVect)),9)
            _tempZ = (0.00001,0,1)
            _LOCALY = np.cross(_tempZ,self.LOCALX)
            _ROTLY = _rotatePT(_LOCALY,self.LOCALX,angle)

            self.LOCALY = np.round(_ROTLY / np.linalg.norm(_ROTLY),9)

            _LOCALZ = np.cross(self.LOCALX, self.LOCALY)
            self.LOCALZ = np.round(_LOCALZ / np.linalg.norm(_LOCALZ),9)

            if bLocalAxis:
                _tempAngle = _nodeAngleVector(_n1,_n2)
                _n1.AXIS = np.add(_n1.AXIS,_tempAngle)
                _n2.AXIS = np.add(_n2.AXIS,_tempAngle)

                _norm1 = np.linalg.norm(_n1.AXIS ,axis=1,keepdims=True)
                _n1.AXIS = _n1.AXIS /_norm1

                _norm2 = np.linalg.norm(_n2.AXIS ,axis=1,keepdims=True)
                _n2.AXIS = _n2.AXIS /_norm2

            Element.lastLoc = (_n2.X,_n2.Y,_n2.Z)

            _ADD_ELEM(self)

        @staticmethod
        def SDL(s_loc:list,dir:list,l:float,n:int=1,mat:int=1,sect:int=1,angle:float=0, group:str = "" , id: int = None,bLocalAxis:bool=False): #CHANGE TO TUPLE
                if id == None: id =0
                if isinstance(s_loc,Node):
                    s_loc = (s_loc.X,s_loc.Y,s_loc.Z)

                beam_nodes =[]
                beam_obj = []
                s_locc = np.array(s_loc)
                unit_vec = np.array(dir)/np.linalg.norm(dir)

                for i in range(n+1):
                    locc = s_locc+i*l*unit_vec/n
                    Enode=Node(locc[0].item(),locc[1].item(),locc[2].item())
                    beam_nodes.append(Enode.ID)
                Element.lastLoc = (locc[0].item(),locc[1].item(),locc[2].item())
                for i in range(n):
                    if id == 0 : id_new = 0
                    else: id_new = id+i
                    beam_obj.append(Element.Beam(beam_nodes[i],beam_nodes[i+1],mat,sect,angle,group,id_new,bLocalAxis))
                
                return beam_obj
                    

        @staticmethod
        def SE(s_loc:list,e_loc:list,n:int=1,mat:int=1,sect:int=1,angle:float=0, group:str = "" , id: int = None,bLocalAxis:bool=False):
                if id == None: id =0
                if isinstance(s_loc,Node):
                    s_loc = (s_loc.X,s_loc.Y,s_loc.Z)
                if isinstance(e_loc,Node):
                    e_loc = (e_loc.X,e_loc.Y,e_loc.Z)

                beam_nodes =[]
                beam_obj = []
                i_loc = np.linspace(s_loc,e_loc,n+1)
                for i in range(n+1):
                    Enode=Node(i_loc[i][0].item(),i_loc[i][1].item(),i_loc[i][2].item())
                    beam_nodes.append(Enode.ID)
                for i in range(n):
                    if id == 0 : id_new = 0
                    else: id_new = id+i
                    beam_obj.append(Element.Beam(beam_nodes[i],beam_nodes[i+1],mat,sect,angle,group,id_new,bLocalAxis))
                
                return beam_obj
        
        @staticmethod
        def PLine(points_loc: list, n_div: int = 0, deg: int = 1, includePoint: bool = False,
                  mat: int = 1, sect: int = 1, angle: list[float] = 0,
                  group: str = "", id: int = None, bLocalAxis: bool = False,
                  div_axis: Literal['X','Y','Z','L'] = "L"):
            """Create beam elements along a polyline through multiple points.

            Points are optionally interpolated along a spline of degree ``deg``
            before elements are created. The beta angle is MAKIMA-interpolated
            across elements when a list is supplied.

            Args:
                points_loc (list[list[float]]): Control points ``[[x,y,z], ...]``
                    defining the polyline path.
                n_div (int): Number of divisions along the spline. ``0`` uses
                    the raw points without interpolation.
                deg (int): Spline degree for interpolation (1 = linear,
                    2 = quadratic, 3 = cubic). Clamped to
                    ``[1, len(points_loc)-1]``.
                includePoint (bool): When ``True``, the original control points
                    are forced into the interpolated output even if they fall
                    between two division points.
                mat (int): Material property number. Default ``1``.
                sect (int): Section property number. Default ``1``.
                angle (float | list[float]): Beta angle(s) in degrees for
                    section orientation.

                    - Single value → constant angle along all elements.
                    - Two values ``[start, end]`` → linearly interpolated.
                    - Three or more values → MAKIMA-interpolated; values are
                      placed at equally spaced positions along the polyline,
                      e.g. ``[0, 10, 0]`` means 0° at start, 10° at mid,
                      0° at end.

                group (str | list[str]): Structure group(s) to assign each
                    element and its nodes to.
                id (int | None): Starting element ID. Subsequent elements
                    receive ``id+1``, ``id+2``, … Auto-assigned when ``None``.
                bLocalAxis (bool): If ``True``, accumulates the local axis
                    vectors onto the end nodes (used for skew angle display).
                div_axis (Literal['X','Y','Z','L']): Axis along which equal
                    spacing is measured during interpolation.
                    ``'L'`` = arc length (default).

            Returns:
                list[Element.Beam]: Created beam element objects, in order
                from start to end.

            Example::

                # Straight line, 5 divisions
                Element.Beam.PLine([[0,0,0],[10,0,0]], n_div=5, mat=1, sect=2)

                # Curved girder, angle varies from 0° to 30° to 0°
                pts = [[0,0,0],[5,1,0],[10,0,0]]
                Element.Beam.PLine(pts, n_div=10, deg=2, angle=[0, 30, 0])
            """
            if id == None: id = 0
            beam_nodes = []
            beam_obj = []
            if n_div == 0:
                i_loc = points_loc
            else:
                i_loc = _interpolateAlignment(points_loc, n_div, deg, 0, includePoint, div_axis)

            num_points = len(i_loc)
            if num_points < 3:
                angle_intrp_finalY = [np.array(angle)]
            else:
                angle_intrp_finalY = _SInterp(angle, num_points - 1)  # Beta Angle applied to Elements, so n-1
            for i in i_loc:
                Enode = Node(i[0], i[1], i[2])
                beam_nodes.append(Enode.ID)
            for i in range(len(i_loc) - 1):
                if id == 0: id_new = 0
                else: id_new = id + i
                beam_obj.append(Element.Beam(beam_nodes[i], beam_nodes[i+1], mat, sect, angle_intrp_finalY[i].item(), group, id_new, bLocalAxis))

            return beam_obj
        
        @staticmethod
        def PLine2(points_loc: list, n_div: int = 0, deg: int = 1, includePoint: bool = False,
                   mat: int = 1, sect: int = 1, angle: list[float] = 0,
                   group: str = "", id: int = None, bLocalAxis: bool = False,
                   div_axis: Literal['X','Y','Z','L'] = "L",
                   yEcc: list[float] = 0, zEcc: list[float] = 0,
                   bAngleInEcc: bool = True):
            """Create beam elements along a polyline with cross-section eccentricity offsets.

            Extends :meth:`PLine` by offsetting node positions perpendicular to
            the element axis before creating elements. Useful for modelling
            elements whose centroid is eccentric to the reference line (e.g.
            deck slabs offset from a spine beam).

            Args:
                points_loc (list[list[float]]): Control points ``[[x,y,z], ...]``.
                n_div (int): Number of spline divisions. ``0`` = use raw points.
                deg (int): Spline interpolation degree.
                includePoint (bool): Force control points into the output.
                mat (int): Material property number. Default ``1``.
                sect (int): Section property number. Default ``1``.
                angle (float | list[float]): Beta angle(s) in degrees.
                    Accepts a single value, or a list of 2–N values that are
                    MAKIMA-interpolated across the element count:

                    - ``[0, 10]`` → 0° at start, 10° at end.
                    - ``[0, 10, 0]`` → 0° at start, 10° at mid, 0° at end.

                group (str | list[str]): Structure group(s) for elements/nodes.
                id (int | None): Starting element ID. Auto-assigned when ``None``.
                bLocalAxis (bool): Accumulate local axis vectors onto end nodes.
                div_axis (Literal['X','Y','Z','L']): Equal-spacing axis for
                    interpolation. ``'L'`` = arc length (default).
                yEcc (float | list[float]): Eccentricity offset(s) in the local
                    Y direction (horizontal). Same interpolation rules as ``angle``.
                zEcc (float | list[float]): Eccentricity offset(s) in the local
                    Z direction (vertical). Same interpolation rules as ``angle``.
                bAngleInEcc (bool): If ``True``, the beta angle is applied when
                    computing the offset direction so the eccentricity follows
                    the rotated section axes. Default ``True``.

            Returns:
                list[Element.Beam]: Created beam element objects, in order.

            Example::

                pts = [[0,0,0],[10,0,0],[20,0,0]]
                # Offset 0.5 m upward (Z) at mid-span, 0 at ends
                Element.Beam.PLine2(pts, n_div=10, deg=2, zEcc=[0, 0.5, 0])
            """
            from ._utils import _matchArray
            if id == None: id = 0
            beam_nodes = []
            beam_obj = []
            if n_div == 0:
                i_loc = points_loc
            else:
                i_loc = _interpolateAlignment(points_loc, n_div, deg, 0, includePoint, div_axis)

            num_points = len(i_loc)
            if bAngleInEcc:
                angle_intrp_Ecc = _SInterp(angle, num_points)
            else:
                angle_intrp_Ecc = _matchArray(i_loc, [0])

            if num_points < 3:
                angle_intrp_finalY = [np.array(angle)]
            else:
                angle_intrp_finalY = _SInterp(angle, num_points - 1)  # Beta Angle applied to Elements, so n-1

            yEcc_intrp = _SInterp(yEcc, num_points)
            zEcc_intrp = _SInterp(zEcc, num_points)

            i_loc2 = _pointOffset(i_loc, yEcc_intrp, zEcc_intrp, angle_intrp_Ecc)
            for i in i_loc2:
                Enode = Node(i[0], i[1], i[2])
                beam_nodes.append(Enode.ID)

            for i in range(len(i_loc2) - 1):
                if id == 0: id_new = 0
                else: id_new = id + i
                beam_obj.append(Element.Beam(beam_nodes[i], beam_nodes[i+1], mat, sect, angle_intrp_finalY[i].item(), group, id_new, bLocalAxis))

            return beam_obj

    class Truss(_common):
        def __init__(self, i: int, j: int, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None):
            """
            Creates a TRUSS element
            
            Parameters:
                i: Start node ID
                j: End node ID
                mat: Material property number (default 1)
                sect: Section property number (default 1)
                angle: Beta angle for section orientation in degrees (default 0.0)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default 0 for auto-increment)
            
            Examples:
                ```python
                # Simple truss member
                Element.Truss(1, 2)
                
                # Truss with specific material and section
                Element.Truss(1, 2, mat=3, sect=2)
                
                # Diagonal truss member
                Element.Truss(3, 4, mat=1, sect=1, id=50)
                ```
            """
            if id == None: id =0
            self.ID = id
            self.TYPE = 'TRUSS'
            self.MATL = mat
            self.SECT = sect
            self.NODE = [i, j]
            self.ANGLE = angle
            self._GROUP = group
            _n1 = nodeByID(i)
            _n2 = nodeByID(j)
            self.LENGTH = _nodeDIST(_n1,_n2)
            self.CENTER = np.average([_n1.LOC,_n2.LOC],0)
            _dirVect = np.subtract(_n2.LOC,_n1.LOC)
            self.LOCALX = np.round(_dirVect/(np.linalg.norm(_dirVect)),9)
            _tempZ = (0.00001,0,1)
            _LOCALY = np.cross(_tempZ,self.LOCALX)
            _ROTLY = _rotatePT(_LOCALY,self.LOCALX,angle)

            self.LOCALY = np.round(_ROTLY / np.linalg.norm(_ROTLY),9)

            _LOCALZ = np.cross(self.LOCALX, self.LOCALY)
            self.LOCALZ = np.round(_LOCALZ / np.linalg.norm(_LOCALZ),9)

            Element.lastLoc = (_n2.X,_n2.Y,_n2.Z)
            _ADD_ELEM(self)

        @staticmethod
        def SDL(s_loc:list,dir:list,l:float,n:int=1,mat:int=1,sect:int=1,angle:float=0, group = "" , id: int = None):
            if id == None: id =0
            if isinstance(s_loc,Node):
                    s_loc = (s_loc.X,s_loc.Y,s_loc.Z)

            beam_nodes =[]
            beam_obj =[]
            s_locc = np.array(s_loc)
            unit_vec = np.array(dir)/np.linalg.norm(dir)

            for i in range(n+1):
                locc = s_locc+i*l*unit_vec/n
                Enode=Node(locc[0].item(),locc[1].item(),locc[2].item())
                beam_nodes.append(Enode.ID)
            
            for i in range(n):
                if id == 0 : id_new = 0
                else: id_new = id+i
                beam_obj.append(Element.Truss(beam_nodes[i],beam_nodes[i+1],mat,sect,angle,group,id_new))
            
            return beam_obj
                

        @staticmethod
        def SE(s_loc:list,e_loc:list,n:int=1,mat:int=1,sect:int=1,angle:float=0, group = "" , id: int = None):
            if id == None: id =0
            if isinstance(s_loc,Node):
                s_loc = (s_loc.X,s_loc.Y,s_loc.Z)
            if isinstance(e_loc,Node):
                e_loc = (e_loc.X,e_loc.Y,e_loc.Z)

            beam_nodes =[]
            beam_obj = []
            i_loc = np.linspace(s_loc,e_loc,n+1)
            for i in range(n+1):
                Enode=Node(i_loc[i][0].item(),i_loc[i][1].item(),i_loc[i][2].item())
                beam_nodes.append(Enode.ID)
            
            for i in range(n):
                if id == 0 : id_new = 0
                else: id_new = id+i
                beam_obj.append(Element.Truss(beam_nodes[i],beam_nodes[i+1],mat,sect,angle,group,id_new))
            
            return beam_obj 
          
    class Plate(_common):
        def __init__(self, nodes: list, stype: int = 1, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None):
            """
            Creates a PLATE element.
            
            Parameters:
                nodes: List of node IDs [n1, n2, n3] for triangular or [n1, n2, n3, n4] for quadrilateral
                stype: Plate subtype (1=Thick plate, 2=Thin plate, 3=With drilling DOF) (default 1)
                mat: Material property number (default 1)
                sect: Section (thickness) property number (default 1)
                angle: Material angle for orthotropic materials in degrees (default 0.0)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default 0 for auto-increment)
            
            Examples:
                ```python
                # Triangular thick plate
                Element.Plate([1, 2, 3], stype=1, mat=1, sect=1)
                
                # Quadrilateral thin plate
                Element.Plate([1, 2, 3, 4], stype=2, mat=2, sect=1)
                
                # Plate with drilling DOF for shell analysis
                Element.Plate([5, 6, 7, 8], stype=3, mat=1, sect=2, angle=45.0)
                ```
            """
            if id == None: id =0
            self.ID = id
            self.TYPE = 'PLATE'
            self.MATL = mat
            self.SECT = sect
            
            self.ANGLE = angle
            self.STYPE = stype
            self._GROUP = group

            uniq_nodes = list(dict.fromkeys(nodes))
            self._NPOINT=len(uniq_nodes)
            if len(uniq_nodes)==3:
                self.NODE = uniq_nodes
                _n1 = nodeByID(uniq_nodes[0])
                _n2 = nodeByID(uniq_nodes[1])
                _n3 = nodeByID(uniq_nodes[2])
                self.CENTER = np.average([_n1.LOC,_n2.LOC,_n3.LOC],0)
                self.AREA,self.NORMAL = _triangleAREA(_n1,_n2,_n3)

                # NEW CODE FOR LOCAL AXIS OF PLATES
                self.LOCALZ = np.round(self.NORMAL,9)

                _dirVect = np.subtract(_n2.LOC,_n1.LOC)
                _LOCALX = _dirVect/(np.linalg.norm(_dirVect))
                self.LOCALX = np.round(_rotatePT(_LOCALX,self.LOCALZ,angle),9)
                self.LOCALY = np.round(np.cross(self.LOCALZ , self.LOCALX),9)

            elif len(uniq_nodes)==4:
                self.NODE = uniq_nodes
                _n1 = nodeByID(uniq_nodes[0])
                _n2 = nodeByID(uniq_nodes[1])
                _n3 = nodeByID(uniq_nodes[2])
                _n4 = nodeByID(uniq_nodes[3])
                a1 , n1 = _triangleAREA(_n1,_n2,_n3)
                a2 , n2 = _triangleAREA(_n3,_n4,_n1)

                # Additional check if nodes are in correct order
                if np.dot(n1, n2) < 0:
                    # opposite direction , issue with node numbers
                    _n1 = nodeByID(uniq_nodes[0])
                    _n2 = nodeByID(uniq_nodes[1])
                    _n3 = nodeByID(uniq_nodes[3])
                    _n4 = nodeByID(uniq_nodes[2])
                    a1 , n1 = _triangleAREA(_n1,_n2,_n3)
                    a2 , n2 = _triangleAREA(_n3,_n4,_n1)
                    self.NODE = [uniq_nodes[0],uniq_nodes[1],uniq_nodes[3],uniq_nodes[2]]

                self.AREA = a1+a2
                self.NORMAL = np.round((n1+n2)/np.linalg.norm((n1+n2+0.000001)),9)
                self.CENTER = np.average([_n1.LOC,_n2.LOC,_n3.LOC,_n4.LOC],0)

                # NEW CODE FOR LOCAL AXIS OF PLATES
                self.LOCALZ = self.NORMAL

                _dirVect1 = np.subtract(_n2.LOC,_n1.LOC)
                _dirVect2 = np.subtract(_n3.LOC,_n4.LOC)
                _LOCALX = np.round((_dirVect1+_dirVect2)/np.linalg.norm((_dirVect1+_dirVect2)),9)
                self.LOCALX = np.round(_rotatePT(_LOCALX,self.LOCALZ,angle),9)
                self.LOCALY = np.round(np.cross(self.LOCALZ , self.LOCALX),9)
                


            _ADD_ELEM(self)

        @staticmethod
        def fromPoints(points: list, meshSize:float=1.0,meshType:_meshType='Tri', innerPoints:list=None,stype: int = 1, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None , imprintPoints=[]): #CHANGE TO TUPLE
            # INPUTS POINTS and create a triangular/quad meshing with given mesh size  |  If meshSize = 0 , half of shortest length will be taken as mesh size
            id_new = None
            bHole = False
            _divideSurface = False if meshType in ('SS_Q','Quad')  else True
            import gmsh
            gmsh.initialize(["-no_sig_handler", "-nopopup"],interruptible=False)
            gmsh.option.setNumber("General.Terminal", 0)

            surface_Main = _createSurface(points,meshSize,1,_divideSurface)
            if innerPoints: 
                bHole = True
                if not isinstance(innerPoints[0][0],(int,float)):
                    # MULTIPLE HOLE
                    _holes_tag = []
                    for i,holePTs in enumerate(innerPoints):
                        surface_Hole = _createSurface(holePTs,meshSize,2,_divideSurface)
                        surface_Final = gmsh.model.occ.cut([(2,1)], [(2,2)], removeObject=True, removeTool=True,)
                
                else:
                    # SINGLE HOLE
                    surface_Hole = _createSurface(innerPoints,meshSize,2,_divideSurface)
                    surface_Final = gmsh.model.occ.cut([(2,1)], [(2,2)], removeObject=True, removeTool=True,)

            gmsh.model.occ.synchronize()

            # MESHING STARTS ----------------------------

            #  --- GMSH MESHING LOGIC ----------------------------
            if meshType in ('Tri','Quad'):  # GMSH meshing options

                if meshType == 'Quad':
                    if not bHole:
                        gmsh.option.setNumber("Mesh.Algorithm", 11)      # WITHOUT HOLE
                        gmsh.option.setNumber("Mesh.MeshSizeMin", 1.05*meshSize)
                    
                    else:
                        gmsh.option.setNumber("Mesh.Algorithm", 8)      # WITH HOLE
                        # gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 2)
                        gmsh.option.setNumber("Mesh.RecombineAll", 1)
                        gmsh.option.setNumber("Mesh.MeshSizeMin", 1.05*meshSize)
                else:
                    gmsh.option.setNumber("Mesh.Algorithm", 1) 
                    gmsh.option.setNumber("Mesh.MeshSizeMin", 1.5*meshSize)

                
                gmsh.option.setNumber("Mesh.Smoothing", 3)
                gmsh.model.mesh.generate(2)
                # gmsh.fltk.run()

                _, node_coords, _ = gmsh.model.mesh.getNodes()
                nodes = np.array(node_coords).reshape(-1, 3)  # (N, 3) array

                _, _, elemNodeTags = gmsh.model.mesh.getElements(2)
                
                if meshType == 'Quad':
                    if len(elemNodeTags)==2:
                        elemNODE_T = np.array(elemNodeTags[0],).reshape(-1, 3) 
                        elemNODE_Q = np.array(elemNodeTags[1]).reshape(-1, 4) 
                        elemNODE = elemNODE_T.tolist() + elemNODE_Q.tolist()
                    else:
                        elemNODE = np.array(elemNodeTags).reshape(-1, 4) 
                else:
                    elemNODE = np.array(elemNodeTags).reshape(-1, 3) 

                

            else:
                from ._utilsFunc._ssMesher import mesh_surface, extract_mesh
                if meshType == 'SS_Q':
                    res = mesh_surface(surface_tag=1, size=meshSize, elem_type="quad", points=imprintPoints)   # "tri" | "quad" | "triquad"
                elif meshType == 'SS_T+Q':
                    res = mesh_surface(surface_tag=1, size=meshSize, elem_type="triquad", points=imprintPoints)   # "tri" | "quad" | "triquad"
                else:
                    res = mesh_surface(surface_tag=1, size=meshSize, elem_type="tri", points=imprintPoints)   # "tri" | "quad" | "triquad"


                _ , nodes, elemNODE = extract_mesh(res)            # start_id=0 for 0-based, use_gmsh_tags=True for gmsh tags


            # MESHING DONE ------------------------
            
            gmsh.finalize()     # Finalise and close GMSH
            
            nID_list = []
            for nd in nodes:
                nID_list.append(Node(nd[0],nd[1],nd[2]).ID)

            plate_obj = []
            for i,elmNd in enumerate(elemNODE):
                if id is not None : id_new = id+i
                plate_obj.append(Element.Plate([nID_list[int(x)-1] for x in elmNd],stype,mat,sect,angle,group,id_new))

            return plate_obj
        
        @staticmethod
        def loftGroups(strGroups: list, stype: int = 1, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None,nDiv:int=1,bClose:bool=False,deg=1): #CHANGE TO TUPLE
                # INPUTS 2 or more structure groups to create rectangular plates between the nodes | No. of nodes should be same in the Str Group
            """
            INPUTS 2 or more structure groups to create rectangular plates between the nodes  
            No. of nodes should be same in the Str Groups
            """
            id_new = None
            n_groups = len(strGroups)
            if n_groups < 2 :
                if NX.SHOW_OUPTUT_IN_TERMINAL: print("⚠️ No. of structure groups in Plate.loftGroups in less than 2")
                return False
            plate_obj = []
            k=0
            nID_strGps = {}

            deg = min(deg,n_groups-1)

            for i in range(n_groups):
                __nID_A = nodesInGroup(strGroups[i])

                if len(__nID_A) < 3 : 
                    if NX.SHOW_OUPTUT_IN_TERMINAL: print("⚠️ No. of nodes in Plate.loftGroups in less than 2")
                    return False 
                
                nID_strGps[i] = __nID_A
                if bClose: nID_strGps[i].append(__nID_A[0])

            _idx_of_new_pts = []
            for r in range(n_groups-1):
                for q in range(nDiv-1):
                    idx = q+1+r*nDiv
                    _idx_of_new_pts.append(idx)

            _allNodeIDs = {}

            n_nodes_in_SG = len(nID_strGps[0])
            for i in range(n_nodes_in_SG):
                pts_at_idx_loc = [nodeByID(nID_strGps[strGID][i]).LOC for strGID in range(n_groups)]
                _total_pts = _interpolateAlignmentBySpan(pts_at_idx_loc,nDiv,deg)
                _allNodeIDs[i] = [Node(*_total_pts[n_indx],group=group).ID for n_indx in _idx_of_new_pts]
                for j in range(n_groups):
                    _allNodeIDs[i].insert(j*nDiv,nID_strGps[j][i])
                    

            for s in range((n_groups-1)*nDiv):
                for i in range(n_nodes_in_SG-1):
                    if id is not None : id_new = id+k
                    pt_array = [_allNodeIDs[i][s],_allNodeIDs[i][s+1],_allNodeIDs[i+1][s+1],_allNodeIDs[i+1][s] ]
                    plate_obj.append(Element.Plate(pt_array,stype,mat,sect,angle,group,id_new))
                    k+=1

        
        @staticmethod
        def extrude(inpType:_extrudeInp,input: list,dir:list,nDiv:int=1,bClose:bool=False, stype: int = 1, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None): #CHANGE TO TUPLE
                # INPUTS 2 or more structure groups to create rectangular plates between the nodes | No. of nodes should be same in the Str Group
            """
            Enter node id list to extrude along a vector
            inpType ->  'XYZ' -> points = ((x,y,z),(x,y,z))
                        'NODE_ID' -> points = (1,2,3,..) Node IDs
            """
            nDiv = int(nDiv)
            nID_A = []
            nID_B = []

            def _createPlateExtrude(nID_A,nID_B,nDiv,id):
                max_len = len(nID_B)
                id_new = None
                plate_obj = []
                if nDiv == 1 :
                    for i in range(max_len-1):
                        if id is not None : id_new = id+i
                        pt_array = [nID_A[i],nID_B[i],nID_B[i+1],nID_A[i+1]]
                        plate_obj.append(Element.Plate(pt_array,stype,mat,sect,angle,group,id_new))
                if nDiv > 1 :
                    nID_dic = {}
                    for j in range(nDiv+1):
                        nID_dic[j] = []
                    nID_dic[0] = nID_A
                    nID_dic[nDiv] = nID_B
                    for i in range(max_len):
                        loc0= nodeByID(nID_A[i]).LOC
                        loc1 = nodeByID(nID_B[i]).LOC
                        int_points = np.linspace(loc0,loc1,nDiv+1)

                        for j in range(nDiv-1):
                            nID_dic[j+1].append(Node(int_points[j+1][0],int_points[j+1][1],int_points[j+1][2]).ID)
                    j=0
                    for q in range(nDiv):
                        for i in range(max_len-1):
                            if id is not None : id_new = id+j
                            pt_array = [nID_dic[q][i],nID_dic[q+1][i],nID_dic[q+1][i+1],nID_dic[q][i+1]]
                            plate_obj.append(Element.Plate(pt_array,stype,mat,sect,angle,group,id_new))
                            j+=1

                return plate_obj


            if inpType == 'XYZ':
                points = input

                f_pt = np.add(points,dir)

                for i,pt in enumerate(points):
                    nID_A.append(Node(pt[0],pt[1],pt[2]).ID)
                    nID_B.append(Node(f_pt[i][0],f_pt[i][1],f_pt[i][2]).ID)

                if bClose:
                    nID_A.append(nID_A[0])
                    nID_B.append(nID_B[0])

                return _createPlateExtrude(nID_A,nID_B,nDiv,id)

            elif inpType == 'NODE_ID':
                points = input
                nID_A = list(points)
                pts_loc = [nodeByID(pt).LOC for pt in points]

                f_pt = np.add(pts_loc,dir)

                for i in range(len(points)):
                    nID_B.append(Node(f_pt[i][0],f_pt[i][1],f_pt[i][2]).ID)

                if bClose:
                    nID_A.append(nID_A[0])
                    nID_B.append(nID_B[0])

                return _createPlateExtrude(nID_A,nID_B,nDiv,id)
            
            
            # if inpType in ('NODE_ID','XYZ'):
            #     return _createPlateExtrude(nID_A,nID_B,nDiv,id)
            
        @staticmethod
        def extrudeLine(elmIDs: list,dir:list,nDiv:int=1,bDeleteLine:bool=False, stype: int = 1, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None): #CHANGE TO TUPLE
                # INPUTS 2 or more structure groups to create rectangular plates between the nodes | No. of nodes should be same in the Str Group
            """
            """
            nDiv = int(nDiv)
            nID_A = []
            nID_B = []

            def _createPlateExtrude(nID_A,nID_B,nDiv,id):
                max_len = len(nID_B)
                id_new = None
                plate_obj = []
                if nDiv == 1 :
                    for i in range(max_len-1):
                        if id is not None : id_new = id+i
                        pt_array = [nID_A[i],nID_B[i],nID_B[i+1],nID_A[i+1]]
                        plate_obj.append(Element.Plate(pt_array,stype,mat,sect,angle,group,id_new))
                if nDiv > 1 :
                    nID_dic = {}
                    for j in range(nDiv+1):
                        nID_dic[j] = []
                    nID_dic[0] = nID_A
                    nID_dic[nDiv] = nID_B
                    for i in range(max_len):
                        loc0= nodeByID(nID_A[i]).LOC
                        loc1 = nodeByID(nID_B[i]).LOC
                        int_points = np.linspace(loc0,loc1,nDiv+1)

                        for j in range(nDiv-1):
                            nID_dic[j+1].append(Node(int_points[j+1][0],int_points[j+1][1],int_points[j+1][2]).ID)
                    j=0
                    for q in range(nDiv):
                        for i in range(max_len-1):
                            if id is not None : id_new = id+j
                            pt_array = [nID_dic[q][i],nID_dic[q+1][i],nID_dic[q+1][i+1],nID_dic[q][i+1]]
                            plate_obj.append(Element.Plate(pt_array,stype,mat,sect,angle,group,id_new))
                            j+=1

                return plate_obj

            finalPlateObj = []
            for eID in elmIDs:
                nID_A = []
                nID_B = []
                eObj = elemByID(eID)
                if eObj.TYPE in ('BEAM','TRUSS','TENSTR','COMPTR'):
                    nID_A = eObj.NODE[:2]
                
                    pts_loc = [nodeByID(nID).LOC for nID in nID_A]


                    f_pt = np.add(pts_loc,dir)

                    for i in range(len(nID_A)):
                        nID_B.append(Node(f_pt[i][0],f_pt[i][1],f_pt[i][2]).ID)

                    finalPlateObj+=_createPlateExtrude(nID_A,nID_B,nDiv,id)
                    if id is not None: id+=nDiv

            if bDeleteLine:
                # for eID in elmIDs:
                #     Element._deleteElem(eID)        # FROM LIBRARY
                nIDSSTR = [str(eID) for eID in elmIDs]
                de = [Element._deleteElem(eID) for eID in elmIDs]
                listofids = ",".join(nIDSSTR)
                if NX._isSyncNodeElem:                          # Only delete if data is synced
                    MidasAPI('DELETE',f'/db/ELEM/{listofids}')
                                    

            return finalPlateObj
            



            
            
            # if inpType in ('NODE_ID','XYZ'):
            #     return _createPlateExtrude(nID_A,nID_B,nDiv,id)
            

        # @staticmethod
        # def quad(points:list,meshSize:float=1):
        #     if len(points)!=4:
        #         print("Enter 4 points !!")
        #         return 0
            
        #     _n1 = Node(points[0][0],points[0][1],points[0][2])
        #     _n2 = Node(points[1][0],points[1][1],points[1][2])
        #     _n3 = Node(points[2][0],points[2][1],points[2][2])
        #     _n4 = Node(points[3][0],points[3][1],points[3][2])

        #     _c1 = _createCurve(_n1.ID,_n2.ID,meshSize)
        #     _c2 = _createCurve(_n2.ID,_n3.ID,meshSize)
        #     _c3 = _createCurve(_n3.ID,_n4.ID,meshSize)
        #     _c4 = _createCurve(_n4.ID,_n1.ID,meshSize)

        #     _shape = _quadShape([_c1,_c2,_c3,_c4])

        #     return _shape

        # @staticmethod
        # def __meshShapes():
        #     for shape in _quadShape.shapes:
        #         shape.mesh()

    class Tension(_common):
     def __init__(self, i: int, j: int, stype: int, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None, non_len: float = None, cable_type: int = None, tens: float = None, t_limit: float = None):
        """
        Creates a TENSTR (Tension-only) element.
        
        Parameters:
            i: Start node ID
            j: End node ID
            stype: Tension element subtype (1=Tension-only, 2=Hook, 3=Cable)
            mat: Material property number (default 1)
            sect: Section property number (default 1)
            angle: Beta angle for section orientation in degrees (default 0.0)
            group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
            id: Element ID (default 0 for auto-increment)
            non_len: Non-linear length parameter for Hook/Cable (default None)
            cable_type: Cable type for stype=3 (1=Pretension, 2=Horizontal, 3=Lu) (default None)
            tens: Initial tension force or allowable compression (default None)
            t_limit: Tension limit value. If provided, the tension limit flag is set to True. (default None)
        
        Examples:
            ```python
            # Simple tension-only member
            Element.Tension(1, 2, stype=1)
            
            # Tension-only with allowable compression and a tension limit
            Element.Tension(1, 2, stype=1, tens=0.5, t_limit=-15)
            
            # Hook element with slack length
            Element.Tension(3, 4, stype=2, non_len=0.5)
            
            # Cable with initial tension and catenary effects
            Element.Tension(5, 6, stype=3, cable_type=3, tens=1000.0, non_len=0.1)
            ```
        """
        if id == None: id =0
        self.ID = id
        self.TYPE = 'TENSTR'
        self.MATL = mat
        self.SECT = sect
        self.NODE = [i, j]
        self.ANGLE = angle
        self.STYPE = stype
        self._GROUP = group
        _n1 = nodeByID(i)
        _n2 = nodeByID(j)
        self.CENTER = np.average([_n1.LOC,_n2.LOC],0)
        self.LENGTH = _nodeDIST(_n1,_n2)
        _dirVect = np.subtract(_n2.LOC,_n1.LOC)
        self.LOCALX = np.round(_dirVect/(np.linalg.norm(_dirVect)),9)
        _tempZ = (0.00001,0,1)
        _LOCALY = np.cross(_tempZ,self.LOCALX)
        _ROTLY = _rotatePT(_LOCALY,self.LOCALX,angle)

        self.LOCALY = np.round(_ROTLY / np.linalg.norm(_ROTLY),9)

        _LOCALZ = np.cross(self.LOCALX, self.LOCALY)
        self.LOCALZ = np.round(_LOCALZ / np.linalg.norm(_LOCALZ),9)
        Element.lastLoc = (_n2.X,_n2.Y,_n2.Z)
        
        # Handle subtype-specific parameters
        if stype == 1:  # Tension-only specific
            if tens is not None:
                self.TENS = tens
            if t_limit is not None:
                self.T_LIMIT = t_limit
                self.T_bLMT = True
                
        elif stype == 2:  # Hook specific
            if non_len is not None:
                self.NON_LEN = non_len
                
        elif stype == 3:  # Cable specific
            if cable_type is not None:
                self.CABLE = cable_type
            if non_len is not None:
                self.NON_LEN = non_len
            if tens is not None:
                self.TENS = tens
        _ADD_ELEM(self)

    class Compression(_common):
        def __init__(self, i: int, j: int, stype: int, mat: int = 1, sect: int = 1, angle: float = 0, group = "" , id: int = None, tens: float = None, t_limit: float = None, non_len: float = None):
            """
            Creates a COMPTR (Compression-only) element.
            
            Parameters:
                i: Start node ID
                j: End node ID
                stype: Compression element subtype (1=Compression-only, 2=Gap)
                mat: Material property number (default 1)
                sect: Section property number (default 1)
                angle: Beta angle for section orientation in degrees (default 0.0)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default 0 for auto-increment)
                tens: Allowable tension or initial compression force (default None)
                t_limit: Compression limit value. If provided, the compression limit flag is set to True. (default None)
                non_len: Non-linear length parameter for gap (default None)
            
            Examples:
                ```python
                # Simple compression-only member
                Element.Compression(1, 2, stype=1)
                
                # Compression-only with tension limit and buckling limit
                Element.Compression(1, 2, stype=1, tens=27, t_limit=-15)
                
                # Gap element with initial gap
                Element.Compression(3, 4, stype=2, non_len=0.25)
                ```
            """
            if id == None: id =0
            self.ID = id
            self.TYPE = 'COMPTR'
            self.MATL = mat
            self.SECT = sect
            self.NODE = [i, j]
            self.ANGLE = angle
            self.STYPE = stype
            self._GROUP = group
            _n1 = nodeByID(i)
            _n2 = nodeByID(j)
            self.CENTER = np.average([_n1.LOC,_n2.LOC],0)
            self.LENGTH = _nodeDIST(_n1,_n2)
            _dirVect = np.subtract(_n2.LOC,_n1.LOC)
            self.LOCALX = np.round(_dirVect/(np.linalg.norm(_dirVect)),9)
            _tempZ = (0.00001,0,1)
            _LOCALY = np.cross(_tempZ,self.LOCALX)
            _ROTLY = _rotatePT(_LOCALY,self.LOCALX,angle)

            self.LOCALY = np.round(_ROTLY / np.linalg.norm(_ROTLY),9)

            _LOCALZ = np.cross(self.LOCALX, self.LOCALY)
            self.LOCALZ = np.round(_LOCALZ / np.linalg.norm(_LOCALZ),9)
            Element.lastLoc = (_n2.X,_n2.Y,_n2.Z)
            
            # Handle subtype-specific parameters
            if stype == 1:  # Compression-only specific
                if tens is not None:
                    self.TENS = tens
                if t_limit is not None:
                    self.T_LIMIT = t_limit
                    self.T_bLMT = True
                    
            elif stype == 2:  # Gap specific
                if non_len is not None:
                    self.NON_LEN = non_len
            _ADD_ELEM(self)

    class Solid(_common):
        def __init__(self, nodes: list, mat: int = 1, group = "" , id: int = None):
            """
            Creates a SOLID element for 3D analysis.
            
            Parameters:
                nodes: List of node IDs defining the solid element
                       - 4 nodes: Tetrahedral element
                       - 6 nodes: Pentahedral element  
                       - 8 nodes: Hexahedral element
                mat: Material property number (default 1)
                group: Structure group of the element (str or list; 'SG1' or ['SG1','SG2'])
                id: Element ID (default 0 for auto-increment)
            
            Examples:
                ```python
                # Tetrahedral solid element
                Element.Solid([1, 2, 3, 4], mat=1)
                
                # Wedge solid element
                Element.Solid([1, 2, 3, 4, 5, 6], mat=2)
                
                # Hexahedral solid element
                Element.Solid([1, 2, 3, 4, 5, 6, 7, 8], mat=1, id=200)
                ```
            """
            if id == None: id =0
            if len(nodes) not in [4, 6, 8]:
                raise ValueError("Solid element must have 4, 6, or 8 nodes.")
            self.ID = id
            self.TYPE = 'SOLID'
            self.MATL = mat
            self.SECT = 0 # Solid elements don't use section properties
            _nodesObj = [nodeByID(nId) for nId in nodes]
            _nodesLoc = [node.LOC for node in _nodesObj]
            self.CENTER = np.average(_nodesLoc,0)

            z_Base = np.cross(np.subtract(_nodesObj[1].LOC,_nodesObj[0].LOC),np.subtract(_nodesObj[2].LOC,_nodesObj[1].LOC))

            if len(nodes) == 4:
                # TETRAHEDRAL
                pointTop = np.subtract(_nodesObj[3].LOC,self.CENTER)
                dotP = np.dot(pointTop,z_Base)
                if dotP < 0:
                    # Incorrect direction
                    nodes[:3] = nodes[:3][::-1]
            elif len(nodes) == 6:
                # PRISM
                pointTop = np.subtract(_nodesObj[3].LOC,self.CENTER)
                dotP = np.dot(pointTop,z_Base)
                if dotP < 0:
                    # Incorrect direction
                    nodes = nodes[3:] + nodes[:3]
            elif len(nodes) == 8:
                # HEXA
                pointTop = np.subtract(_nodesObj[4].LOC,self.CENTER)
                dotP = np.dot(pointTop,z_Base)
                if dotP < 0:
                    # Incorrect direction
                    nodes = nodes[4:] + nodes[:4]

            self.NODE = nodes
            

            self._GROUP = group
            _ADD_ELEM(self)

        @staticmethod
        def extrudeFromPlates(elmIDs,dir=[0,0,1],nDiv = 1, mat=1, group="", id=None, bDeletePlate=False):
            extrusion = [dir[0]/nDiv , dir[1]/nDiv , dir[2]/nDiv]
            id_new = None
            if id is not None: id_new = id-1

            plateElmIDs= [id for id in elmIDs if elemByID(id).TYPE in ['PLATE','WALL']]
            nPlates = len(plateElmIDs)

                    

            for i,eID in enumerate(plateElmIDs):
                eObj = elemByID(eID)
                nID_A = eObj.NODE

                for q in range(nDiv):
                    if id is not None : id_new = id_new+1
                    nLOC_A = [nodeByID(pt).LOC for pt in nID_A]

                    nLOC_B = np.add(nLOC_A,extrusion)
                    nID_B = [Node(nLOC_B[i][0],nLOC_B[i][1],nLOC_B[i][2]).ID for i in range(len(nID_A))]

                    _fNIDs = nID_A+nID_B
                    Element.Solid(_fNIDs,mat,group,id_new)

                    nID_A = nID_B
            
            if bDeletePlate:
                nIDSSTR = [str(eID) for eID in plateElmIDs]
                de = [Element._deleteElem(eID) for eID in plateElmIDs]
                listofids = ",".join(nIDSSTR)
                if NX._isSyncNodeElem:                          # Only delete if data is synced
                    MidasAPI('DELETE',f'/db/ELEM/{listofids}')
                                    

        @staticmethod
        def fromPoints(facePts:list,meshSize:float=None,mat:int=1,group='',id:int=None):
            import gmsh
            gmsh.initialize(["-no_sig_handler", "-nopopup"],interruptible=False)
            # gmsh.initialize()
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("loft")

            id_new = None
            if meshSize == None: 
                meshSize = 0
            else:
                gmsh.option.setNumber("Mesh.MeshSizeMin", meshSize)
                gmsh.option.setNumber("Mesh.MeshSizeMax", meshSize)

            MESH_SIZE = float(meshSize)

            def make_wire(points):
                p_tags = [gmsh.model.occ.addPoint(*p,MESH_SIZE) for p in points]

                lines = []
                n = len(p_tags)
                for i in range(n):
                    lines.append(
                        gmsh.model.occ.addLine(
                            p_tags[i],
                            p_tags[(i + 1) % n]
                        )
                    )

                return gmsh.model.occ.addWire(lines)

            facePTs_wire = []
            for pts in facePts:
                facePTs_wire.append(make_wire(pts))

            # Create solid loft
            volumes = gmsh.model.occ.addThruSections(
                facePTs_wire,
                makeSolid=True,
                makeRuled=True
            )

            gmsh.model.occ.synchronize()
            gmsh.model.mesh.generate(3)
            

            _, node_coords, _ = gmsh.model.mesh.getNodes()
            nodes = np.array(node_coords).reshape(-1, 3)  # (N, 3) array
            _, _, elemNodeTags = gmsh.model.mesh.getElements(3)
            gmsh.finalize()

            elemNODE = np.array(elemNodeTags).reshape(-1, 4) 
            nID_list = []
            for nd in nodes:
                nID_list.append(Node(nd[0],nd[1],nd[2]).ID)


            solid_obj = []
            for i,elmNd in enumerate(elemNODE):
                if id is not None: id_new=id+i
                solid_obj.append(Element.Solid([nID_list[int(x)-1] for x in elmNd],mat,group,id_new))

            

            return solid_obj

        @staticmethod
        def fromMSHfile(fileLoc:str,mat:int=1,group='',id:int=None):
            import gmsh
            gmsh.initialize(["-no_sig_handler", "-nopopup"],interruptible=False)
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(fileLoc)

            id_new = None

            _, node_coords, _ = gmsh.model.mesh.getNodes()
            nodes = np.array(node_coords).reshape(-1, 3)  # (N, 3) array
            _, _, elemNodeTags = gmsh.model.mesh.getElements(3) # ONLY SOLID
            gmsh.finalize()

            elemNODE = np.array(elemNodeTags).reshape(-1, 4) 
            nID_list = []
            for nd in nodes:
                nID_list.append(Node(nd[0],nd[1],nd[2]).ID)

            solid_obj = []
            for i,elmNd in enumerate(elemNODE):
                if id is not None: id_new=id+i
                solid_obj.append(Element.Solid([nID_list[int(x)-1] for x in elmNd],mat,group,id_new))

            return solid_obj

# class _quadShape():
#     shapes = []
#     def __init__(self,curves):
#         self.CURVE = curves
#         _quadShape.shapes.append(self)
#     def __str__(self):
#         nIds = []
#         mSize = []
#         for crv in self.CURVE:
#             nIds.append(crv.ONODE)
#             mSize.append(crv.MESH_SIZE)
#         return str(f"QUAD SHAPE\nNODES = {nIds}\nSIZE = {mSize}")
#     def mesh(self):
#         nX = max(self.CURVE[0].NUM,self.CURVE[2].NUM)
#         nY = max(self.CURVE[1].NUM,self.CURVE[3].NUM)
#         # print(nX,nY)
#         loc0= nodeByID(self.CURVE[0].ONODE[0]).LOC
#         loc1= nodeByID(self.CURVE[1].ONODE[0]).LOC
#         loc2= nodeByID(self.CURVE[2].ONODE[0]).LOC
#         loc3= nodeByID(self.CURVE[3].ONODE[0]).LOC
#         # print(loc0,loc1,loc2,loc3)
#         c1_points = np.linspace(loc0,loc1,nX+1)
#         # c2_points = np.linspace(loc1,loc2,nY+1)
#         c3_points = np.linspace(loc3,loc2,nX+1)
#         # c4_points = np.linspace(loc0,loc3,nY+1)
#         nIDList = {}
#         for i in range(nX+1):
#             nIDList[i] = []
#             ndY = np.linspace(c1_points[i],c3_points[i],nY+1)
#             for j in range(nY+1):
#                 nIDList[i].append(Node(ndY[j][0],ndY[j][1],ndY[j][2]).ID)

#         for q in range(nX):
#             for i in range(nY):
#                 pt_array = [nIDList[q][i],nIDList[q+1][i],nIDList[q+1][i+1],nIDList[q][i+1]]
#                 Element.Plate(pt_array)



#         # Element.Plate([self.CURVE[0].ONODE[0],self.CURVE[1].ONODE[0],self.CURVE[2].ONODE[0],self.CURVE[3].ONODE[0]])
        

# class _curve():
#     curves = []
#     def __init__(self,iNodeID,jNodeID,meshSize):
#         _nodes = sorted([iNodeID,jNodeID])  
#         self.NODE = _nodes
#         self.ONODE = [iNodeID,jNodeID]
#         self.MESH_SIZE = meshSize
#         self.LENGTH = _nodeDIST(nodeByID(iNodeID),nodeByID(jNodeID))
#     @property
#     def NUM(self):
#         return ceil(self.LENGTH/self.MESH_SIZE)

# def _createCurve(iNodeID,jNodeID,meshSize)-> _curve:
#     _nodes = sorted([iNodeID,jNodeID])
#     for crv in _curve.curves:
#         if _nodes == crv.NODE:
#             meshSize = min(crv.MESH_SIZE,meshSize)
#             crv.MESH_SIZE = meshSize
#     newcrv = _curve(iNodeID,jNodeID,meshSize)
#     _curve.curves.append(newcrv)
#     return newcrv


# #-----------------------------------------------Stiffness Scale Factor------------------------------

    class StiffnessScaleFactor:
    
        data = []
        
        def __init__(self, 
                    element_id,
                    area_sf: float = 1.0,
                    asy_sf: float = 1.0,
                    asz_sf: float = 1.0,
                    ixx_sf: float = 1.0,
                    iyy_sf: float = 1.0,
                    izz_sf: float = 1.0,
                    wgt_sf: float = 1.0,
                    group: str = "",
                    id: int = None):
            """
                element_id: Element ID(s) where scale factor is applied (can be int or list)
                area_sf: Cross-sectional area scale factor
                asy_sf: Effective Shear Area scale factor (y-axis)
                asz_sf: Effective Shear Area scale factor (z-axis)
                ixx_sf: Torsional Resistance scale factor (x-axis)
                iyy_sf: Area Moment of Inertia scale factor (y-axis)
                izz_sf: Area Moment of Inertia scale factor (z-axis)
                wgt_sf: Weight scale factor
                group: Group name (default "")
                id: Scale factor ID (optional, auto-assigned if None)
            
            Examples:
                StiffnessScaleFactor(908, area_sf=0.5, asy_sf=0.6, asz_sf=0.7, 
                                ixx_sf=0.8, iyy_sf=0.8, izz_sf=0.9, wgt_sf=0.95)
                
            """
            
            # Check if group exists, create if not
            if group != "":
                chk = 0
                a = [v['NAME'] for v in Group.Boundary.json()["Assign"].values()]
                if group in a:
                    chk = 1
                if chk == 0:
                    Group.Boundary(group)
            
            # Handle element_id as single int or list
            if isinstance(element_id, (list, tuple)):
                self.ELEMENT_IDS = list(element_id)
            else:
                self.ELEMENT_IDS = [element_id]
            
            self.AREA_SF = area_sf
            self.ASY_SF = asy_sf
            self.ASZ_SF = asz_sf
            self.IXX_SF = ixx_sf
            self.IYY_SF = iyy_sf
            self.IZZ_SF = izz_sf
            self.WGT_SF = wgt_sf
            self.GROUP_NAME = group
            
            # Auto-assign ID if not provided
            if id is None:
                self.ID = len(Element.StiffnessScaleFactor.data) + 1
            else:
                self.ID = id
            
            # Add to static list
            Element.StiffnessScaleFactor.data.append(self)
        
        @classmethod
        def json(cls):
            """
            Converts StiffnessScaleFactor data to JSON format
            """
            json_data = {"Assign": {}}
            
            for scale_factor in cls.data:
                # Create scale factor item
                scale_factor_item = {
                    "ID": scale_factor.ID,
                    "AREA_SF": scale_factor.AREA_SF,
                    "ASY_SF": scale_factor.ASY_SF,
                    "ASZ_SF": scale_factor.ASZ_SF,
                    "IXX_SF": scale_factor.IXX_SF,
                    "IYY_SF": scale_factor.IYY_SF,
                    "IZZ_SF": scale_factor.IZZ_SF,
                    "WGT_SF": scale_factor.WGT_SF,
                    "GROUP_NAME": scale_factor.GROUP_NAME
                }
                
                # Assign to each element ID
                for element_id in scale_factor.ELEMENT_IDS:
                    if str(element_id) not in json_data["Assign"]:
                        json_data["Assign"][str(element_id)] = {"ITEMS": []}
                    
                    json_data["Assign"][str(element_id)]["ITEMS"].append(scale_factor_item)
            
            return json_data
        
        @classmethod
        def create(cls):
            """
            Sends all StiffnessScaleFactor data to the API
            """
            MidasAPI("PUT", "/db/ESSF", cls.json())
        
        @classmethod
        def get(cls):
            """
            Retrieves StiffnessScaleFactor data from the API
            """
            return MidasAPI("GET", "/db/ESSF")

        @classmethod
        def clear(cls):
            '''Clears all Stiffness scale data from Python'''
            cls.data = []

        @classmethod
        def sync(cls):
            """
            Updates the StiffnessScaleFactor class with data from the API
            """
            cls.clear()
            response = cls.get()
            
            if response != {'message': ''}:
                # Find all elements with the same scale factor ID
                element_ids = []
                for eid, edata in response.get("ESSF", {}).items():
                    for eitem in edata.get("ITEMS", []):                
                        # Create StiffnessScaleFactor object
                        Element.StiffnessScaleFactor(
                            element_id=eid,
                            area_sf=eitem.get("AREA_SF", 1.0),
                            asy_sf=eitem.get("ASY_SF", 1.0),
                            asz_sf=eitem.get("ASZ_SF", 1.0),
                            ixx_sf=eitem.get("IXX_SF", 1.0),
                            iyy_sf=eitem.get("IYY_SF", 1.0),
                            izz_sf=eitem.get("IZZ_SF", 1.0),
                            wgt_sf=eitem.get("WGT_SF", 1.0),
                            group=eitem.get("GROUP_NAME", ""),
                            id=eitem.get("ID", 1),
                        )
            
        @classmethod
        def delete(cls):
            """
            Deletes all stiffness scale factors from the database and resets the class.
            """
            cls.data = []
            return MidasAPI("DELETE", "/db/ESSF")


    class Wall_StiffnessScaleFactor:
    
        data = []
        
        def __init__(self, 
                    element_id,
                    shear_sf = 1,
                    bending_sf = 1,
                    axial_sf = None,
                    torsion_outplane_sf = None,
                    shear_outplane_sf = None,
                    bending_outplane_sf = None,
                    group: str = "",
                    id: int = None):
            """
                element_id: Element ID(s) where scale factor is applied (can be int or list)
                shear_sf: Inplane Shear scale factor
                bending_sf: Inplane Bending and Axial scale factor
                group: Group name (default "")
                id: Scale factor ID (optional, auto-assigned if None)
            
            Examples:
                StiffnessScaleFactor(908, area_sf=0.5, asy_sf=0.6, asz_sf=0.7, 
                                ixx_sf=0.8, iyy_sf=0.8, izz_sf=0.9, wgt_sf=0.95)
                
            """
            
            # Check if group exists, create if not
            if group != "":
                chk = 0
                a = [v['NAME'] for v in Group.Boundary.json()["Assign"].values()]
                if group in a:
                    chk = 1
                if chk == 0:
                    Group.Boundary(group)
            
            # Handle element_id as single int or list
            if isinstance(element_id, (list, tuple)):
                self.ELEMENT_IDS = list(element_id)
            else:
                self.ELEMENT_IDS = [element_id]
            
            self.SHEAR_SF = shear_sf
            self.BENDING_SF = bending_sf

            self.AXIAL_SF = axial_sf
            self.OUT_TORSION_SF = torsion_outplane_sf
            self.OUT_SHEAR_SF = shear_outplane_sf
            self.OUT_BENDING_SF = bending_outplane_sf


            self.GROUP_NAME = group
            
            # Auto-assign ID if not provided
            if id is None:
                self.ID = len(Element.Wall_StiffnessScaleFactor.data) + 1
            else:
                self.ID = id
            
            # Add to static list
            Element.Wall_StiffnessScaleFactor.data.append(self)
        
        @classmethod
        def json(cls):
            """
            Converts StiffnessScaleFactor data to JSON format
            """
            json_data = {"Assign": {}}
            
            for scale_factor in cls.data:
                # Create scale factor item

                if scale_factor.OUT_TORSION_SF is None or scale_factor.OUT_SHEAR_SF is None or scale_factor.OUT_BENDING_SF is None:
                    # Data incomplete
                    scale_factor_item = {
                        "ID": scale_factor.ID,
                        "SHEAR": scale_factor.SHEAR_SF,
                        "BENDING": scale_factor.BENDING_SF,
                        "GROUP_NAME": scale_factor.GROUP_NAME
                    }
                else:
                    scale_factor_item = {
                        "ID": scale_factor.ID,
                        "SHEAR": scale_factor.SHEAR_SF,
                        "BENDING": scale_factor.BENDING_SF,
                        "AXIAL": scale_factor.AXIAL_SF,
                        "OUT_TORSION": scale_factor.OUT_TORSION_SF,
                        "OUT_SHEAR": scale_factor.OUT_SHEAR_SF,
                        "OUT_BENDING": scale_factor.OUT_BENDING_SF,
                        "GROUP_NAME": scale_factor.GROUP_NAME
                    }

                
                # Assign to each element ID
                for element_id in scale_factor.ELEMENT_IDS:
                    if str(element_id) not in json_data["Assign"]:
                        json_data["Assign"][str(element_id)] = {"ITEMS": []}
                    
                    json_data["Assign"][str(element_id)]["ITEMS"].append(scale_factor_item)
            
            return json_data
        
        @classmethod
        def clear(cls):
            """
            Clear all StiffnessScaleFactor data
            """
            cls.data = []
        
        @classmethod
        def create(cls):
            """
            Sends all StiffnessScaleFactor data to the API
            """
            MidasAPI("PUT", "/db/WSSF", cls.json())
        
        @classmethod
        def get(cls):
            """
            Retrieves StiffnessScaleFactor data from the API
            """
            return MidasAPI("GET", "/db/WSSF")
        
        @classmethod
        def sync(cls):
            """
            Updates the StiffnessScaleFactor class with data from the API
            """
            cls.clear()
            a = cls.get()

            if a != {'message': ''}:
                for i in a['WSSF'].keys():
                    for j in range(len(a['WSSF'][i]['ITEMS'])):

                        if 'OUT_TORSION' in a['WSSF'][i]['ITEMS'][j]:
                            # print("CRB PLATE")
                            Element.Wall_StiffnessScaleFactor(int(i),
                                                            a['WSSF'][i]['ITEMS'][j]['SHEAR'],
                                                            a['WSSF'][i]['ITEMS'][j]['BENDING'],
                                                            a['WSSF'][i]['ITEMS'][j]['AXIAL'],
                                                            a['WSSF'][i]['ITEMS'][j]['OUT_TORSION'],
                                                            a['WSSF'][i]['ITEMS'][j]['OUT_SHEAR'],
                                                            a['WSSF'][i]['ITEMS'][j]['OUT_BENDING'],
                                                            a['WSSF'][i]['ITEMS'][j]['GROUP_NAME'],
                                                            a['WSSF'][i]['ITEMS'][j]['ID'])
                        else:
                            # print("NORMAL PLATE")
                            Element.Wall_StiffnessScaleFactor(int(i),
                                                            a['WSSF'][i]['ITEMS'][j]['SHEAR'],
                                                            a['WSSF'][i]['ITEMS'][j]['BENDING'],
                                                            None,
                                                            None,
                                                            None,
                                                            None,
                                                            a['WSSF'][i]['ITEMS'][j]['GROUP_NAME'],
                                                            a['WSSF'][i]['ITEMS'][j]['ID'])
            
                        
        
        @classmethod
        def delete(cls):
            """
            Deletes all stiffness scale factors from the database and resets the class.
            """
            cls.data = []
            return MidasAPI("DELETE", "/db/WSSF")




# ---- GET ELEMENT OBJECT FROM ID ----------

# def elemByID2(elemID:int) -> Element:
#     ''' Return Element object with the input ID '''
#     for elem in Element.elements:
#         if elem.ID == elemID:
#             return elem
        
#     print(f'There is no element with ID {elemID}')
#     return None

def elemByID(elemID:int) -> _helperELEM:
    ''' Return Element object with the input ID '''
    try:
        return (Element.__elemDIC__[str(elemID)])
    except:
        if NX.SHOW_OUPTUT_IN_TERMINAL: print(Fore.RED +f'There is no element with ID {elemID}'+Style.RESET_ALL)
        return None
    
def elemsInGroup(groupName:str,unique:bool=True,reverse:bool=False,output:Literal['ID','ELEM']='ID',order:_order=None) -> list[_helperELEM]:
    ''' Returns Element ID list or Element object list in a Structure Group '''
    groupNames = _convItem2List(groupName)
    elist = []
    for gName in groupNames:
        chk=1
        for i in Group.Structure.Groups:
                if i.NAME == gName:
                    chk=0
                    eIDlist = i.ELIST
                    elist.append(eIDlist)
        if chk:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print(f'⚠️   "{gName}" - Structure group not found !')
    if unique:
        finalElistID = list(dict.fromkeys(sFlatten(elist)))
    else:
        finalElistID = sFlatten(elist)
  

    if order == None:
        pass
    elif order == 'ID':
        finalElistID.sort()
    else:
        _locationDic = {}
        _a,_b,_c = _location2Index[order]
        for elmID in finalElistID:
            _elmLOC = elemByID(elmID).CENTER
            _locationDic[elmID] = (_elmLOC[_a],_elmLOC[_b],_elmLOC[_c])
        finalElistID = [k for k, v in sorted(_locationDic.items(), key=lambda item: item[1])]

    if reverse: finalElistID = list(reversed(finalElistID))

    if output == 'ELEM':
        finalElistElem = [elemByID(elmID) for elmID in finalElistID]
        return finalElistElem
    
    return finalElistID