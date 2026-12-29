from ._mapi import MidasAPI,NX,MAPI_KEY,MAPI_BASEURL,_sumit_req
from colorama import Fore,Style
import numpy as np
import math
from ._node import Node , NodeLocalAxis
from ._element import Element
from ._group import Group
from ._load import Load
from ._boundary import Boundary

from ._section import Section
from ._material import Material
from ._thickness import Thickness

from ._tendon import Tendon
from ._loadcomb import LoadCombination
from ._movingload import MovingLoad

from ._temperature import Temperature
from ._construction import CS
from._analysiscontrol import AnalysisControl
from ._responseSpectrum import RS
from ._heat_of_hydration import HoH
from ._timehistory import TH
from ._story import Story
from ._settlement import Settlement

from ._view import View

from collections import defaultdict
from typing import Literal


_forceUnit = Literal["KN", "N", "KGF", "TONF", "LBF", "KIPS"]
_lengthUnit = Literal["M", "CM", "MM", "FT", "IN"]
_heatUnit = Literal["CAL", "KCAL", "J", "KJ", "BTU"]
_tempUnit = Literal["C","F"]

_dbNames = Literal['NODE','ELEM','MATL','SECT','RIGD','ELNK','THIK']
_dbMapping = {
    "NODE" : "Node",
    "ELEM" : "Element",
    "MATL" : "Material",
    "SECT" : "Section",
    "THIK" : "Thickness",
    "ELNK" : "Elastic Link",
    "RIGD" : "Rigid Link",
    "SKEW" : "Node Local Axis",
    "STLD" : "Static Load Case",

}
_SelectOutput = Literal['NODE_ID','NODE','ELEM_ID','ELEM']
_SelectOutputElem = Literal['ELEM_ID','ELEM']
_getSelectOutput = Literal['ELEM_ID','NODE_ID']


def _returnCommonGrid_(gridStr:set,x1,x2,y1,y2,z1,z2):

    n_total_methodA = int(1+x2-x1)*int(1+y2-y1)*int(1+z2-z1)
    n_total_methodB = len(gridStr)



    if n_total_methodA < n_total_methodB:

    # ----------- OLD APPROACH -------------

        possible_gridStr = set()
        for i in np.arange(int(x1),int(x2)+1,1):
            for j in np.arange(int(y1),int(y2)+1,1):
                for k in np.arange(int(z1),int(z2)+1,1):
                    possible_gridStr.add(f"{i},{j},{k}")
        
        common_gridStr = list(gridStr.intersection(possible_gridStr))
        return common_gridStr

    # -------------- NEW APPROACH ----------
    else:
        x1,x2,y1,y2,z1,z2 = int(x1),int(x2),int(y1),int(y2),int(z1),int(z2)

        possible_gridStr = []

        for gridSt in gridStr:
            x,y,z = map(int,gridSt.split(","))
            if x1 <= x <= x2 and y1 <= y <= y2 and z1 <= z <= z2 :
                possible_gridStr.append(gridSt)

        common_gridStr = list(gridStr.intersection(set(possible_gridStr)))

        return common_gridStr

    

class Model:

    # NAME = 'UNTITLED'
    # SAVE_LOC = ''

    # _DATA = {}
    # _DATA[NAME] = {'NODE':Node}

    # def __init__(self,name:str,folder:str=None,mapiKey:str=None,baseURL:str=None):
    #     Model.clear()
    #     if name not in Model._DATA:
    #         # CREATE A NEW MODEL DATA ----------------------------
    #         Model._DATA[name] = {
    #                     'MAPIKEY' : str(mapiKey) if mapiKey else str(MAPI_KEY.data) ,
    #                     'BASEURL' : str(baseURL) if baseURL else str(MAPI_BASEURL.baseURL) ,
    #                     'PATH' : f'{folder}\\{name}.mcb'  ,
    #                     'NODE': {'OBJ':None,'IDS':None,'MAXID':None,'GRID':None,'DIC':None} , 
    #                     'ELEM': {'OBJ':None,'IDS':None,'MAXID':None,'GRID':None,'DIC':None} ,
    #             }
            

    #     else:
    #         # RETRIEVE OLD DATA ------------------------------------
    #         # NODE -------------------------------------------------

    #         Node.nodes = Model._DATA[name]['NODE']['OBJ']
    #         Node.ids = Model._DATA[name]['NODE']['IDS']
    #         Node.maxID = Model._DATA[name]['NODE']['MAXID']
    #         Node.Grid = Model._DATA[name]['NODE']['GRID']
    #         Node.__nodeDic__ = Model._DATA[name]['NODE']['DIC']

    #         # ELEMENT ----------------------------------------------

    #         Element.elements = Model._DATA[name]['ELEM']['OBJ']
    #         Element.ids = Model._DATA[name]['ELEM']['IDS']
    #         Element.maxID = Model._DATA[name]['ELEM']['MAXID']
    #         Element.__elemDIC__  = Model._DATA[name]['ELEM']['DIC']
    #         Element.Grid  = Model._DATA[name]['ELEM']['GRID']

    #     Model.NAME = name
    
    # @staticmethod
    # def SSYNCC(bModelDATA=False):
    #     ''' Stores current data into particular model'''
    #     name = Model.NAME

    #     if bModelDATA: 
    #         MAPI_KEY.data = Model._DATA[name]['MAPIKEY']
    #         MAPI_BASEURL.baseURL = Model._DATA[name]['BASEURL']
    #         Model.SAVE_LOC = Model._DATA[name]['PATH']


    #     Model._DATA[name]['NODE']['OBJ'] = Node.nodes
    #     Model._DATA[name]['NODE']['IDS'] = Node.ids
    #     Model._DATA[name]['NODE']['MAXID'] = Node.maxID
    #     Model._DATA[name]['NODE']['GRID'] = Node.Grid
    #     Model._DATA[name]['NODE']['DIC'] = Node.__nodeDic__

    #     Model._DATA[name]['ELEM']['OBJ'] = Element.elements
    #     Model._DATA[name]['ELEM']['IDS'] = Element.ids
    #     Model._DATA[name]['ELEM']['MAXID'] = Element.maxID
    #     Model._DATA[name]['ELEM']['DIC'] = Element.__elemDIC__
    #     Model._DATA[name]['ELEM']['GRID'] = Element.Grid


    @staticmethod
    def gravity():
        g_SI = 9.806
        if NX._isSyncUnit == False:
            Model.syncUnits()

        len_unit =NX.units['DIST']
        len_multi = {
            "M" : 1,
            "CM" : 100,
            "MM" : 1000,
            "IN" : 39.3701,
            "FT" : 3.28084
        }
        
        len_multiplier = len_multi[len_unit]

        return g_SI*len_multiplier

    bounds = {
        "X_min" : -1,
        "X_max" : 1,
        "Y_min" : -1,
        "Y_max" : 1,
        "Z_min" : -1,
        "Z_max" : 1,
    }

    @staticmethod
    def getBounds():
        '''Get the bounds of the model'''
        min_z = math.inf
        max_z = -math.inf
        min_x = math.inf
        max_x = -math.inf
        min_y = math.inf
        max_y = -math.inf
        for nd in Node.nodes:
            min_z = min(min_z,nd.Z)
            max_z = max(max_z,nd.Z)
            min_x = min(min_x,nd.X)
            max_x = max(max_x,nd.X)
            min_y = min(min_y,nd.Y)
            max_y = max(max_y,nd.Y)
        Model.bounds = {
            "X_min" : min_x,
            "X_max" : max_x,
            "Y_min" : min_y,
            "Y_max" : max_y,
            "Z_min" : min_z,
            "Z_max" : max_z,
        }

        return Model.bounds

    #4 Function to check analysis status & perform analysis if not analyzed
    @staticmethod
    def analyse(__quickTimeOut__ = False):
        """Checks whether a model is analyzed or not and then performs analysis if required.   
        *__quickTimeOut__* = True => The API request will timeout and next python code will run.
        when running large models, this prevent code stuck scenario.   
        
        """
        json_body = {
        "Argument": {
            "HEIGHT" : 2,
            "WIDTH" : 2,
            "SET_MODE": "post"
        }
        }
        _current_dispWarning = NX.dispWarning
        NX.dispWarning = False
        resp = MidasAPI('POST','/view/CAPTURE',json_body)
        NX.dispWarning = _current_dispWarning

        jsBody = {"Assign":{}}

        if 'message' in resp or 'error' in resp:
                if __quickTimeOut__:        # Run the analysis and timeout the http request , trying separate session for the timeout API command
                    import requests
                    mapi_key = MAPI_KEY.data
                    cmdURL = MAPI_BASEURL.baseURL + "/doc/ANAL"
                    headers = {
                                    "Content-Type": "application/json",
                                    "MAPI-Key": mapi_key
                                }

                    try:
                        if not NX.OFFLINE:
                            requests.post(url=cmdURL, headers=headers , json=jsBody,timeout=0.1)   # Excepting the timeout error
                    except:
                        pass
                else:
                    MidasAPI("POST","/doc/ANAL",jsBody)
        if NX.SHOW_OUPTUT_IN_TERMINAL: print(" 🔒   Model analysed. Switching to post-processing mode.")

    def analysisStatus():
        respJS = MidasAPI("POST","/OPE/ANALSTATUS",{"Argument":{}})

        if 'ANAL_STATUS' in respJS:
            for item in respJS['ANAL_STATUS']:
                if item['STAGE'] == 'Pre-Mode':
                    prog = item['PROGRESS']
                    return int(prog.strip()[:-2])
                elif item['STAGE'] == 'Post-Mode':
                    if item['STATUS']=='Done':
                        return True
                    else: return False
                else:
                    return False

    # @staticmethod
    # def merge_nodes(tolerance = 0):
    #     """This functions removes duplicate nodes defined in the Node Class and modifies Element class accordingly.  \nSample: remove_duplicate()"""
    #     a=[]
    #     b=[]
    #     node_json = Node.json()
    #     elem_json = Element.json()
    #     node_di = node_json["Assign"]
    #     elem_di = elem_json["Assign"]
    #     for i in list(node_di.keys()):
    #         for j in list(node_di.keys()):
    #             if list(node_di.keys()).index(j) > list(node_di.keys()).index(i):
    #                 if (node_di[i]["X"] >= node_di[j]["X"] - tolerance and node_di[i]["X"] <= node_di[j]["X"] + tolerance):
    #                     if (node_di[i]["Y"] >= node_di[j]["Y"] - tolerance and node_di[i]["Y"] <= node_di[j]["Y"] + tolerance):
    #                         if (node_di[i]["Z"] >= node_di[j]["Z"] - tolerance and node_di[i]["Z"] <= node_di[j]["Z"] + tolerance):
    #                             a.append(i)
    #                             b.append(j)
    #     for i in range(len(a)):
    #         for j in range(len(b)):
    #             if a[i] == b[j]: 
    #                 a[i] = a[j]
    #                 for k in elem_di.keys():
    #                     for i in range(len(a)):
    #                         if elem_di[k]['NODE'][0] == b[i]: elem_di[k]['NODE'][0] = a[i]
    #                         if elem_di[k]['NODE'][1] == b[i]: elem_di[k]['NODE'][1] = a[i]
    #                         try: 
    #                             if elem_di[k]['NODE'][3] == b[i]: elem_di[k]['NODE'][3] = a[i]
    #                         except: pass
    #                         try: 
    #                             if elem_di[k]['NODE'][4] == b[i]: elem_di[k]['NODE'][4] = a[i]
    #                         except: pass

    #     if len(b)>0:
    #         for i in range(len(b)):
    #             if b[i] in node_di: del node_di[b[i]]
    #         Node.nodes = []
    #         Node.ids = []
    #         for i in node_di.keys():
    #             Node(node_di[i]['X'], node_di[i]['Y'], node_di[i]['Z'], i)
    #         Element.elements = []
    #         Element.ids = []
    #         for i in elem_di.keys():
    #             Element(elem_di[i], i)

    
    @staticmethod
    def units(force:_forceUnit = None,length:_lengthUnit = None, heat:_heatUnit = None, temp:_tempUnit = None):
        """force --> KN, N, KFG, TONF, LFB, KIPS ||  
        \ndist --> M, CM, MM, FT, IN ||  
        \nheat --> CAL, KCAL, J, KJ, BTU ||  
        \ntemp --> C, F
        \nDefault --> KN, M, BTU, C"""

        if isinstance(force,dict):
            length = force['DIST']
            heat = force['HEAT']
            temp = force['TEMPER']
            force = force['FORCE']


        unitJS = {}

        if temp is not None:
            if temp not in ["C","F"]:
                temp="C"
            unitJS["TEMPER"] = temp
            NX.units["TEMPER"] = temp

        if force is not None:
            if force not in ["KN", "N", "KGF", "TONF", "LBF", "KIPS"]:
                force = "KN"
            unitJS["FORCE"] = force
            NX.units["FORCE"] = force
            

        if length is not None:  
            if length not in ["M", "CM", "MM", "FT", "IN"]:
                length = "M"
            unitJS["DIST"] = length
            NX.units["DIST"] = length

        if heat is not None:
            if heat not in ["CAL", "KCAL", "J", "KJ", "BTU"]:
                heat = "KJ"
            unitJS["HEAT"] = heat
            NX.units["HEAT"] = heat


        if all([force is None , length is None , heat is None , temp is None]):
            unitJS = {
                "FORCE":"KN",
                "DIST":"M",
                "HEAT":"KJ",
                "TEMPER":"C"
            }

        MidasAPI("PUT","/db/UNIT",{"Assign":{1:unitJS}})
        NX._isSyncUnit = True
        return NX.units


    @staticmethod
    def getUnits():
        resp = MidasAPI("GET","/db/UNIT")['UNIT']['1']
        # js = {'FORCE':resp['FORCE'],'DIST':resp['DIST'],'HEAT':resp['HEAT'],'TEMPER':resp['TEMPER']}
        return resp
    
    @staticmethod
    def syncUnits():
        resp = MidasAPI("GET","/db/UNIT")['UNIT']['1']
        # js = {'FORCE':resp['FORCE'],'DIST':resp['DIST'],'HEAT':resp['HEAT'],'TEMPER':resp['TEMPER']}
        NX.units = resp
        NX._isSyncUnit = True
        return NX.units

    @staticmethod
    def maxID(dbNAME:_dbNames = 'NODE' , fast:bool=False) -> int :
        ''' 
        Returns maximum ID of a DB in MIDAS CIVIL NX
        dbNAME - 'NODE' , 'ELEM' , 'THIK' , 'SECT' 
        fast - 'NODE' , 'ELEM' , 'THIK' , 'SECT' , 'MATL'
        If no data exist, 0 is returned
        '''

        if fast:
            
            resp = MidasAPI('GET','/ope/PROJECTSTATUS')
            NX.modelIDs = resp["PROJECTSTATUS"]["DATA"]
            NX.modelIDs += resp["PROJECTSTATUS"]["DATA_LOAD"]

            for data in NX.modelIDs:
                if data[0].lower() == _dbMapping[dbNAME].lower() :
                    _d2 = 0
                    try: _d2 = int(data[2])
                    except: pass
                    if _d2==0:
                        return int(data[1])
                    return _d2
            return 0
        
        else:
            dbJS = MidasAPI('GET',f'/db/{dbNAME}')
            if dbJS == {'message': ''}:
                return 0
            return max(map(int, list(dbJS[dbNAME].keys())))

    @ staticmethod
    def sync():
        resp = MidasAPI('GET','/ope/PROJECTSTATUS')
        DATA = resp["PROJECTSTATUS"]["DATA"]
        LOAD = resp["PROJECTSTATUS"]["DATA_LOAD"]

        from ._material import CreepShrinkage, CompStrength , TDMatLink
        from ._load import Load_Case
        


        MODEL = {}
        #---------------- P A R S I N G   D A T A  -----------------

        for item in DATA:
            MODEL[item[0]] = int(item[1])
        for item in LOAD:
            MODEL[item[0]] = int(item[1])

        function_mapper={
            'Group' : Group.Structure.sync, 
            'Boundary Group': Group.Boundary.sync, 
            'Load Group': Group.Load.sync,
            'Node':Node.sync, 
            'Element' : [Element.sync , Element.StiffnessScaleFactor.sync , Element.Wall_StiffnessScaleFactor.sync], 
            'Node Local Axis':NodeLocalAxis.sync,
            'Material':Material.sync, 
            'Time Dep. Material': [CreepShrinkage.sync,CompStrength.sync], 
            'Time Dep. Matl. Link' : TDMatLink.sync ,
            'Section' : Section.sync, 
            'Tapered Section Group' : Section.TaperedGroup.sync, 
            'Thickness' : Thickness.sync, 
            'Support' : Boundary.Support.sync, 
            'Point Spring' : Boundary.PointSpring.sync,
            'Elastic Link' : Boundary.ElasticLink.sync, 
            'Beam End Release' : Boundary.BeamEndRelease.sync, 
            'Rigid Link' : Boundary.RigidLink.sync, 

            'Static Load Case' : Load_Case.sync, 
            'Nodal Mass' : Load.NodalMass.sync, 
            'Loads to Mass' : Load.LoadToMass.sync, 
            'Self Weight' : Load.SW.sync, 
            'Nodal Load' : Load.Nodal.sync, 
            'Specified Displacement' : Load.SpDisp.sync, 
            'Beam Load' : Load.Beam.sync, 
            'Floor Load Type' : Load.FloorLoadDefine.sync, 
            'Floor Load' : Load.FloorLoadAssign.sync, 
            'Plane Load Type' : Load.PlaneLoad_Define.sync, 
            'Plane Load' : Load.PlaneLoad_Assign.sync,
            'Pressure': Load.Pressure.sync, 
            'System Temperature' : Temperature.System.sync, 
            'Nodal Temperature' : Temperature.Nodal.sync, 
            'Element Temperature' :Temperature.Element.sync, 
            'Beam Section Temperature' : Temperature.BeamSection.sync, 
            'Gradient Temperature' : Temperature.Gradient.sync, 

            'Tendon Property' : Tendon.Property.sync, 
            'Tendon Profile' : [Group.Tendon.sync, Tendon.Profile.sync], 
            'Tendon Prestress Loads' : Tendon.Prestress.sync, 

            'Time Loads' : CS.TimeLoad.sync, 
            'Creep Coefficient' : CS.CreepCoeff.sync,                
            'Spectrum Function' : RS.Function.sync, 
            'Spectrum Load' : RS.Case.sync,                 
            'Time History Function' : TH.Function.sync, 
            'Dynamic Nodal Load' : TH.DynamicNodalLoad.sync, 
            'Ground Acceleration' : TH.GroundAccel.sync, 
            'Time Varying Static Load' : TH.TimeVaryingStaticLoad.sync, 
            'Time History Load' : TH.Case.sync,
            'Multiple Support Excitation' : TH.MultipleSupportExcitation.sync,

            'Moving Load Code' : [MovingLoad.Code.sync, MovingLoad.LineLane.sync ,   MovingLoad.Vehicle.sync,  MovingLoad.Case.sync,],             
            # 'Traffic Line Lane' : MovingLoad.LineLane.sync, 
            # 'Vehicle' : MovingLoad.Vehicle.sync, 
            # 'Moving Load Case' : MovingLoad.Case.sync, 
            'Settlement Group' : Settlement.Group.sync, 
            'Settlement Load Case' : Settlement.Case.sync,
            'Ambient Temperature Func.' : HoH.Ambient_Temperature_Function.sync, 
            'Convection Coeff. Func.' : HoH.Convection.Coefficient_Function.sync, 
            'Element Convection Bndr.' : HoH.Convection.Boundary.sync, 
            'Prescribed Temperature' : HoH.PrescribedTemperature.sync, 
            'Heat Source Function' : HoH.HeatSource.Function.sync, 
            'Heat Source' : HoH.HeatSource.AssignHeatSource.sync, 
            'Pipe Cooling' : HoH.PipeCooling.sync, 
            'Const. Stage for Hydration' : HoH.CS.sync, 
            'Construction Stage' :CS.sync,
        }

        for key in function_mapper:
            if MODEL[key]:
                func = function_mapper.get(key,None)
                if func: 
                    if isinstance(func,list):
                        for each_fn in func:
                            each_fn()
                    else:
                        func()
                    

    @staticmethod
    def create():
        """Create Material, Section, Node, Elements, Groups and Boundary."""

        
        if NX.SHOW_OUPTUT_IN_TERMINAL: 
            from tqdm import tqdm
            pbar = tqdm(total=16,desc="Creating Model...")
            if Material.mats!=[]: Material.create()
            pbar.update(1)
            pbar.set_description_str("Creating Section...")
            if Section.sect!=[]: Section.create()
            pbar.update(1)
            pbar.set_description_str("Creating Thickness...")
            if Thickness.thick!=[]: Thickness.create()

            pbar.update(1)
            pbar.set_description_str("Creating Node...")

            if Node.nodes!=[]: Node.create()

            pbar.update(1)
            pbar.set_description_str("Creating Element...")

            if Element.elements!=[] : Element.create()

            pbar.update(1)
            pbar.set_description_str("Creating Tapered Group...")

            if NX.autoTaperGroup: Section.TaperedGroup.autoGenerate()
            if Section.TaperedGroup.data !=[] : Section.TaperedGroup.create()

            pbar.update(1)
            pbar.set_description_str("Creating Node Local Axis...")

            if NodeLocalAxis.skew!=[] : NodeLocalAxis.create()

            pbar.update(1)
            pbar.set_description_str("Creating Group...")

            Group.create()

            pbar.update(1)
            pbar.set_description_str("Creating Boundary...")

            if Element.StiffnessScaleFactor.data: Element.StiffnessScaleFactor.create()
            if Element.Wall_StiffnessScaleFactor.data: Element.Wall_StiffnessScaleFactor.create()
            Boundary.create()

            pbar.update(1)
            pbar.set_description_str("Creating Load...")

            Load.create()

            pbar.update(1)
            pbar.set_description_str("Creating Temperature...")

            Temperature.create()

            pbar.update(1)
            pbar.set_description_str("Creating Tendon...")

            Tendon.create()

            pbar.update(1)
            pbar.set_description_str("Creating Construction Stages...")

            CS.create()

            pbar.update(1)
            pbar.set_description_str("Creating Moving Load...")

            MovingLoad.create()

            # PLACING EIGEN VALUE CONTROL
            if 'Eigen' in AnalysisControl._Controls: AnalysisControl._Controls["Eigen"]._execute()
            RS.create()
            TH.create()

            pbar.update(1)

            HoH.create()

            pbar.update(1)
            pbar.set_description_str("Creating Load Combination...")

            LoadCombination.create()
            if Story.data: Story.create()
            Settlement.create()

            pbar.update(1)
            pbar.set_description_str(Fore.GREEN+"Model creation complete"+Style.RESET_ALL)
        else:
            if Material.mats!=[]: Material.create()
            if Section.sect!=[]: Section.create()
            if Thickness.thick!=[]: Thickness.create()
            if Node.nodes!=[]: Node.create()
            if Element.elements!=[] : Element.create()
            if NX.autoTaperGroup: Section.TaperedGroup.autoGenerate()
            if Section.TaperedGroup.data !=[] : Section.TaperedGroup.create()
            if NodeLocalAxis.skew!=[] : NodeLocalAxis.create()
            Group.create()
            if Element.StiffnessScaleFactor.data: Element.StiffnessScaleFactor.create()
            if Element.Wall_StiffnessScaleFactor.data: Element.Wall_StiffnessScaleFactor.create()
            Boundary.create()
            Load.create()
            Temperature.create()
            Tendon.create()
            CS.create()
            MovingLoad.create()
            # PLACING EIGEN VALUE CONTROL
            if 'Eigen' in AnalysisControl._Controls: AnalysisControl._Controls["Eigen"]._execute()
            RS.create()
            TH.create()
            HoH.create()
            LoadCombination.create()
            if Story.data: Story.create()
            Settlement.create()
        
        
    @staticmethod
    def clear():
        Material.clearAll()
        Section.clear()
        Thickness.clear()
        Node.clear()
        Element.clear()
        NodeLocalAxis.clear()
        Group.clear()
        Boundary.clear()
        Load.clear()
        Temperature.clear()
        Tendon.clear()
        Section.TaperedGroup.clear()
        LoadCombination.clear()
        CS.clear()
        MovingLoad.clear()
        RS.clear()
        TH.clear()
        HoH.clear()
        Story.clear()
        Settlement.clear()
        Element.StiffnessScaleFactor.clear()
        Element.Wall_StiffnessScaleFactor.clear()
        
        

    @staticmethod
    def type(strc_type=0,mass_type=1,gravity:float=0,mass_dir=1):
        """Structure Type option 
        --------------------------------
        
        Structure Type:
            0 = 3D
            1 = X-Z Plane
            2 = Y-Z Plane
            3 = X-Y Plane
            4 = Constraint RZ

        Mass Type:
            1 = Lumped Mass
            2 = Consistent Mass
        
        Gravity Acceleration (g) = 9.81 m/s^2
        
        Mass Direction(Structure Mass type):
            1 = Convert to X, Y, Z
            2 = Convert to X, Y
            3 = Convert to Z
        """

        js = {"Assign": {
              "1":{}}}
        

        js["Assign"]["1"]["STYP"] = strc_type

        js["Assign"]["1"]["MASS"] = mass_type

        if mass_dir==0:
            js["Assign"]["1"]["bSELFWEIGHT"] = False
        else:
            js["Assign"]["1"]["bSELFWEIGHT"] = True
            js["Assign"]["1"]["SMASS"] = mass_dir

        if gravity!=0:
            js["Assign"]["1"]["GRAV"] = gravity


        MidasAPI("PUT","/db/STYP",js)

    @staticmethod
    def save(location=""):
        """Saves the model\nFor the first save, provide location - \nModel.save("D:\\model2.mcb")"""
        if location=="":
            MidasAPI("POST","/doc/SAVE",{"Argument":{}})
        else:
            if location.lower().endswith(('.mcb','.mcbz','.mgb','.mgbx')):
                MidasAPI("POST","/doc/SAVEAS",{"Argument":str(location)})#Dumy location
            else:
                if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  File extension is missing')
                
    @staticmethod
    def saveAs(location):
        """Saves the model at location provided   
         Model.saveAs("D:\\model2.mcb")"""
        if location.lower().endswith(('.mcb','.mcbz','.mgb','.mgbx')):
            MidasAPI("POST","/doc/SAVEAS",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  File extension is missing')
    
    @staticmethod
    def open(location):
        """Open MIDAS CIVIL NX model file \n Model.open("D:\\model.mcb")"""
        if location.lower().endswith(('.mcb','.mcbz','.mgb','.mgbx')):
            return MidasAPI("POST","/doc/OPEN",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  File extension is missing')
            return 'File extension missing or incorrect.'
        
    @staticmethod
    def new():
        """Creates a new model"""
        MidasAPI("POST","/doc/NEW",{"Argument":{}})

    @staticmethod
    def close():
        """Closes the model"""
        MidasAPI("POST","/doc/CLOSE",{"Argument":{}})

    
    @staticmethod
    def saveStageAs(stageName="",filePath=""):
        """Save Construction Stage as separate model"""
        if filePath.lower().endswith(('.mcb','.mcbz','.mgb','.mgbx')):
            MidasAPI("POST","/doc/STAGAS",{"Argument":{"EXPORT_PATH":str(filePath), "STAGE_STEP":str(stageName)}})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  File extension is missing')
        

    @staticmethod
    def info(project_name="",revision="",user="",title="",comment =""):
        """Enter Project information"""

        js = {"Assign": {
              "1":{}}}
        
        if project_name+revision+user+title+comment=="":
            return MidasAPI("GET","/db/PJCF",{})
        else:
            if project_name!="":
                js["Assign"]["1"]["PROJECT"] = project_name
            if revision!="":
                js["Assign"]["1"]["REVISION"] = revision
            if user!="":
                js["Assign"]["1"]["USER"] = user
            if title!="":
                js["Assign"]["1"]["TITLE"] = title
            if comment != "" :
                js["Assign"]["1"]["COMMENT"] = comment


            MidasAPI("PUT","/db/PJCF",js)
    
    @staticmethod
    def exportJSON(location=""):
        """Export the model data as JSON file
        Model.exportJSON('D:\\model.json')"""
        if location.lower().endswith('.json'):
            MidasAPI("POST","/doc/EXPORT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in exportJSON is missing file extension')

    @staticmethod
    def exportMCT(location=""):
        """Export the model data as MCT file
        Model.exportMCT('D:\\model.mct')"""
        if location.lower().endswith(('.mct','.mgt','.mgtx')):
            MidasAPI("POST","/doc/EXPORTMXT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in exportMXT is missing file extension')

    @staticmethod
    def sendMCT(mctData=""):
        """Send MCT data (string) to MIDAS CIVIL NX
        mctData is MCT commands as string input"""
        MidasAPI('POST','/OPE/MXTCMDSHELL',{"Argument":mctData})

    @staticmethod
    def importMCT(location=""):
        """Import MCT data file in MIDAS CIVIL NX
        Model.importMCT('D:\\model.mct')"""
        if location.lower().endswith(('.mct','.mgt','.mgtx')):
            MidasAPI("POST","/doc/IMPORTMXT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in importMXT is missing file extension')

    @staticmethod
    def exportMGT(location=""):
        """Export the model data as MGT/MGTX file
        Model.exportMCT('D:\\model.mgt')"""
        if location.lower().endswith(('.mct','.mgt','.mgtx')):
            MidasAPI("POST","/doc/EXPORTMXT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in exportMXT is missing file extension')

    @staticmethod
    def sendMGT(mgtData=""):
        """Send MGT/MGTX data (string) to MIDAS CIVIL NX
        mgtData is MGT commands as string input"""
        MidasAPI('POST','/OPE/MXTCMDSHELL',{"Argument":mgtData})

    @staticmethod
    def importMGT(location=""):
        """Import MGT/MGTX data file in MIDAS CIVIL NX
        Model.importMCT('D:\\model.mgt')"""
        if location.lower().endswith(('.mct','.mgt','.mgtx')):
            MidasAPI("POST","/doc/IMPORTMXT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in importMXT is missing file extension')

    @staticmethod
    def importJSON(location=""):
        """Import JSON data file in MIDAS CIVIL NX
        Model.importJSON('D:\\model.json')"""
        if location.lower().endswith('.json'):
            MidasAPI("POST","/doc/IMPORT",{"Argument":str(location)})
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print('⚠️  Location data in importJSON is missing file extension')

    @staticmethod
    def get_element_connectivity():
        element_connectivity = {}
        for element in Element.elements:
            element_id = element.ID
            connected_nodes = element.NODE
            element_connectivity.update({element_id: connected_nodes})
        return element_connectivity

    @staticmethod
    def get_node_connectivity():
        element_connectivity = Model.get_element_connectivity()
        node_connectivity = defaultdict(list)
        for node in Node.nodes:
            node_connectivity[node.ID] = []

        for element_id, nodes in element_connectivity.items():
            for node in nodes:
                node_connectivity[node].append(element_id)
        node_connectivity = dict(node_connectivity)
        return node_connectivity

    # @staticmethod
    # def visualise():
    #     if NX.visualiser:
    #         try:
    #             from ._visualise import displayWindow
    #             displayWindow()
    #         except:
    #             pass

    # @staticmethod
    # def snap():
    #     if NX.visualiser:
    #         try:
    #             from ._visualise import take_snapshot
    #             take_snapshot()
    #         except:
    #             pass

    # @staticmethod
    # def stFigure(bGrid=True,bSupport=True,bPointSpring=False,bElink=False, bRigidLink=False,bNode=False,bNodeID=False,bElementID=True):
    #     # if NX.visualiser:
    #     try:
    #         from ._visualise import stVisual
    #         return stVisual(bGrid,bSupport,bPointSpring,bElink, bRigidLink,bNode,bNodeID,bElementID)
    #     except:
    #         print("   ⚠️   ERROR OCCURED WHILE GENERATING PLOTLY STRUCTURE ...")
    #         return None


    # @staticmethod
    # def visualise():
    #     try:
    #         from ._visualise import stVisual
    #         stVisual(True,True,True,True,True,True,True,True).show()
    #     except:
    #         print("   ⚠️   ERROR OCCURED WHILE GENERATING PLOTLY STRUCTURE ...")
    #         return None
        
    @staticmethod
    def visualise(id=None,bGrid=True,bNode=True,bNodeID=False,bElementID=False,bSupport=True,bPointSpring=True,bElink=True, bRigidLink=True):
        '''Shows the model as a 3D plotly graph in browser '''
        from ._visualise import _visualise,Snap
        # _visualise(_snapshot(),bGrid,bSupport,bPointSpring,bElink,bRigidLink,bNode,bNodeID,bElementID).show()
        # Snap()
        if id is None:

            Snap()
            _visualise(Snap.snapshots[Snap.n_snap].SNAP_DATA,bGrid,bNode,bNodeID,bElementID,bSupport,bPointSpring,bElink,bRigidLink).show()


        else:
            _visualise(Snap.snapshots[id].SNAP_DATA,bGrid,bNode,bNodeID,bElementID,bSupport,bPointSpring,bElink,bRigidLink).show()

        

    @staticmethod
    def goFigure(id=None,bGrid=True,bNode=True,bNodeID=True,bElementID=True,bSupport=True,bPointSpring=True,bElink=True, bRigidLink=True):
        '''Return a Plotly GO figure object'''
        from ._visualise import _visualise,Snap
        if id is None:
            Snap()
            return _visualise(Snap.snapshots[Snap.n_snap].SNAP_DATA,bGrid,bNode,bNodeID,bElementID,bSupport,bPointSpring,bElink,bRigidLink)
        else:

            return _visualise(Snap.snapshots[id].SNAP_DATA,bGrid,bNode,bNodeID,bElementID,bSupport,bPointSpring,bElink,bRigidLink)

        
    @staticmethod
    def snap(name=None):
        """
        Takes a snapshot of the current model state and stores it in memory.
        """
        try:
            from ._visualise import Snap
            Snap(name)
            return True
        except:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print("   ⚠️   ERROR OCCURRED WHILE TAKING SNAPSHOT ...")
            return None

    @staticmethod
    def preview(location:str="", bOpen:bool=True, title:str=None, bLive:bool=True) -> str:
        """Fast interactive 3D preview (three.js / WebGL) of the Python-side model in the web browser.
        Shows nodes, line / plate / solid elements, IDs, supports, springs, links, releases, loads,
        local axes and a tree of materials, sections, thicknesses, boundaries, loads and groups.

        location : HTML file to write (default: temp folder)   bOpen : open in the browser
        title    : page title
        bLive    : first call opens the browser, later calls refresh the open tab (keeps the view). False = plain file
        Returns the path of the HTML file.
        """
        from ._preview import preview as _preview
        return _preview(location, bOpen, title, None, bLive)
    

    # @staticmethod
    # def getSnap(ID=None):
    #     """Retrieves a specific snapshot by ID. If no ID is passed, returns the latest snapshot."""
    #     try:
    #         from ._visualise import _Snap
    #         return _Snap.get(ID)
    #     except:
    #         print("   ⚠️   ERROR OCCURRED WHILE RETRIEVING SNAPSHOT ...")
    #         return None

    # @staticmethod
    # def clearSnaps():
    #     """Clears all stored snapshots."""
    #     try:
    #         from ._visualise import _Snap
    #         _Snap.clear()
    #     except:
    #         pass

    @staticmethod
    def listSnapIDs():
        """Returns a list of all available snapshot IDs."""
        try:
            from ._visualise import Snap
            return Snap.ListIDs()
        except:
            return []




    class Select:

        @staticmethod
        def Line(point1:tuple = (0,0,0) , point2:tuple=(1,0,0) , output:_SelectOutput='NODE_ID',radius:float=0.001) -> set:
            final_output = []
            output_list = []    #Tuple (dist, nodeID)
            x1 = min(point1[0]-radius,point2[0]-radius)
            x2 = max(point1[0]+radius,point2[0]+radius)
            y1 = min(point1[1]-radius,point2[1]-radius)
            y2 = max(point1[1]+radius,point2[1]+radius)
            z1 = min(point1[2]-radius,point2[2]-radius)
            z2 = max(point1[2]+radius,point2[2]+radius)

            direction = np.subtract(point2,point1)

            bELEM = False
            bID = True
            
            if output == 'ELEM_ID': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,True
            elif output == 'ELEM': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,False
            elif output == 'NODE': 
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
                bID = False
            else:
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
            
            common_gridStr = _returnCommonGrid_(gridStr,x1,x2,y1,y2,z1,z2)

            for eachAvailGrid in common_gridStr:
                for elm in grid_complete[eachAvailGrid]:
                    point = elm.CENTER if bELEM else elm.LOC

                    if x1 <= point[0] <= x2 and y1 <= point[1] <= y2 and z1 <= point[2] <= z2 :
                        diff = np.subtract(point, point1)
                        cross = np.cross(diff, direction)
                        along_dist = np.linalg.norm(diff)
                        perp_dist = np.linalg.norm(cross) / np.linalg.norm(direction)
                        if perp_dist<radius:
                            output_list.append((along_dist,elm.ID if bID else elm))
            
            sorted_list = sorted(output_list)
            final_output = [elm for dist,elm in sorted_list]
            return final_output
        
        @staticmethod
        def __Line_along__(alongAxis = 'X',point:tuple = (0,0,0), output:_SelectOutput='NODE_ID',radius:float=0.001) -> set:
            Model.getBounds()
            final_output = []
            output_list = []    #Tuple (dist, nodeID)
            x1 = point[0]-radius
            x2 = point[0]+radius
            y1 = point[1]-radius
            y2 = point[1]+radius
            z1 = point[2]-radius
            z2 = point[2]+radius

            if alongAxis == 'Y':
                y1 = Model.bounds['Y_min']
                y2 = Model.bounds['Y_max']
            elif alongAxis == 'Z':
                z1 = Model.bounds['Z_min']
                z2 = Model.bounds['Z_max']
            else:
                x1 = Model.bounds['X_min']
                x2 = Model.bounds['X_max']
            bELEM = False
            bID = True
            
            if output == 'ELEM_ID': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,True
            elif output == 'ELEM': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,False
            elif output == 'NODE': 
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
                bID = False
            else:
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
            
            common_gridStr = _returnCommonGrid_(gridStr,x1,x2,y1,y2,z1,z2)


            for eachAvailGrid in common_gridStr:
                for elm in grid_complete[eachAvailGrid]:
                    point = elm.CENTER if bELEM else elm.LOC
                    

                    if x1 <= point[0] <= x2 and y1 <= point[1] <= y2 and z1 <= point[2] <= z2 :
                        diff = [np.subtract(point, (x1,y1,z1))]
                        along_dist = np.linalg.norm(diff)
                        output_list.append((along_dist,elm.ID if bID else elm))
            sorted_list = sorted(output_list)
            final_output = [elm for dist,elm in sorted_list]
            return final_output
        
        @staticmethod
        def Line_alongX(point:tuple = (0,0,0), output:_SelectOutput='NODE_ID',radius:float=0.001) -> set:
            return Model.Select.__Line_along__('X',point,output,radius)
        @staticmethod
        def Line_alongY(point:tuple = (0,0,0), output:_SelectOutput='NODE_ID',radius:float=0.001) -> set:
            return Model.Select.__Line_along__('Y',point,output,radius)
        @staticmethod
        def Line_alongZ(point:tuple = (0,0,0), output:_SelectOutput='NODE_ID',radius:float=0.001) -> set:
            return Model.Select.__Line_along__('Z',point,output,radius)
        

        @staticmethod
        def PolyLine(points:list=[(0,0,0),(1,0,0)], bClose:bool = False, output:_SelectOutput='NODE_ID',radius:float=0.001)-> set:

            if isinstance(points[0],int):   # NODE ID
                from ._node import nodeByID
                points = [nodeByID(nID).LOC for nID in points]


            if bClose: points.append(points[0])


            selected_elems = []
            for i in range(len(points)-1):
                selected_elems.append(Model.Select.Line(points[i],points[i+1],output,radius))

            return selected_elems




        @staticmethod
        def Box(point1:tuple = (0,0,0) , point2:tuple=(1,0,0) , output:_SelectOutput='NODE_ID') -> set:
            output_list = []

            tol:float=0.001
            x1 = min(point1[0]-tol,point2[0]-tol)
            x2 = max(point1[0]+tol,point2[0]+tol)
            y1 = min(point1[1]-tol,point2[1]-tol)
            y2 = max(point1[1]+tol,point2[1]+tol)
            z1 = min(point1[2]-tol,point2[2]-tol)
            z2 = max(point1[2]+tol,point2[2]+tol)

            bELEM = False
            bID = True
            
            if output == 'ELEM_ID': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,True
            elif output == 'ELEM': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,False
            elif output == 'NODE': 
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
                bID = False
            else:
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
            


            common_gridStr = _returnCommonGrid_(gridStr,x1,x2,y1,y2,z1,z2)



            for eachAvailGrid in common_gridStr:
                for elm in grid_complete[eachAvailGrid]:
                    point = elm.CENTER if bELEM else elm.LOC

                    if x1 <= point[0] <= x2 and y1 <= point[1] <= y2 and z1 <= point[2] <= z2 :
                        output_list.append(elm.ID if bID else elm)
            
            
            return set(output_list)
        
        @staticmethod
        def __Plane__(plane = 'XY' , point:tuple=(0,0,0) , output:_SelectOutput='NODE_ID') -> set:
            output_list = []
            Model.getBounds()

            radius:float=0.001

            x1 = Model.bounds['X_min']
            x2 = Model.bounds['X_max']
            y1 = Model.bounds['Y_min']
            y2 = Model.bounds['Y_max']
            z1 = Model.bounds['Z_min']
            z2 = Model.bounds['Z_max']

            if plane == 'YZ':
                x1 = point[0]-radius
                x2 = point[0]+radius
            elif plane == 'XZ':
                y1 = point[1]-radius
                y2 = point[1]+radius
            else:
                z1 = point[2]-radius
                z2 = point[2]+radius

            bELEM = False
            bID = True
            
            if output == 'ELEM_ID': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,True
            elif output == 'ELEM': 
                gridStr = set(Element.Grid.keys())
                grid_complete = Element.Grid
                bELEM,bID = True,False
            elif output == 'NODE': 
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
                bID = False
            else:
                gridStr = set(Node.Grid.keys())
                grid_complete = Node.Grid
            

            common_gridStr = _returnCommonGrid_(gridStr,x1,x2,y1,y2,z1,z2)


            for eachAvailGrid in common_gridStr:
                for elm in grid_complete[eachAvailGrid]:
                    point = elm.CENTER if bELEM else elm.LOC

                    if x1 <= point[0] <= x2 and y1 <= point[1] <= y2 and z1 <= point[2] <= z2 :
                        output_list.append(elm.ID if bID else elm)
            
            
            return set(output_list)
        
        @staticmethod
        def Plane_XY(point:tuple=(0,0,0) , output:_SelectOutput='NODE_ID') -> set:
            return Model.Select.__Plane__('XY',point,output)
        
        @staticmethod
        def Plane_YZ(point:tuple=(0,0,0) , output:_SelectOutput='NODE_ID') -> set:
            return Model.Select.__Plane__('YZ',point,output)
        
        @staticmethod
        def Plane_XZ(point:tuple=(0,0,0) , output:_SelectOutput='NODE_ID') -> set:
            return Model.Select.__Plane__('XZ',point,output)

        @staticmethod
        def Element(type=None,matID=None,secID=None,output:_SelectOutputElem='ELEM_ID') -> set:
            output_list = []
            if output == 'ELEM_ID':
                bID = True
            else:
                bID = False

            _mat_list = []
            _sec_list = []
            _type_list = []

            _temp_list = set()

            bMat = True if matID!=None else False
            bSec = True if secID!=None else False
            bType = True if type!=None else False

            from ._utils import _convItem2List
            matID = _convItem2List(matID)
            secID = _convItem2List(secID)
            type = _convItem2List(type)

            for elm in Element.elements:
                if elm.SECT in secID:
                    _sec_list.append(elm)
                if elm.MATL in matID:
                    _mat_list.append(elm)
                if elm.TYPE in type:
                    _type_list.append(elm)

            bListAssigned = False
            if bMat: 
                _temp_list = set(_mat_list)
                bListAssigned = True

            if not bListAssigned:
                if bSec: _temp_list = set(_sec_list)
                elif bType: _temp_list = set(_type_list)


            if bMat: _temp_list.intersection_update(set(_mat_list))
            if bSec: _temp_list.intersection_update(set(_sec_list))
            if bType: _temp_list.intersection_update(set(_type_list))

            if bID:
                output_list = {elm.ID for elm in _temp_list}
            else: output_list = _temp_list
                
            return output_list


        # -------- POLYGON SELECT METHOD --------
        @staticmethod
        def __point_in_polygon(px:float, py:float, poly:list, tol:float=0.001) -> bool:
            """
            Even-odd ray-casting test, INCLUSIVE of the boundary.
            Returns True if (px,py) is inside the polygon OR within `tol` of any edge.
            `poly` is a list of (u, v) vertices (not required to be closed).
            """
            n = len(poly)
            tol2 = tol * tol

            # --- boundary test: on/near any edge counts as inside
            j = n - 1
            for i in range(n):
                ui, vi = poly[i]
                uj, vj = poly[j]
                du, dv = uj - ui, vj - vi
                seg2 = du * du + dv * dv
                if seg2 == 0:                       # degenerate edge = a single point
                    if (px - ui) ** 2 + (py - vi) ** 2 <= tol2:
                        return True
                else:
                    t = ((px - ui) * du + (py - vi) * dv) / seg2
                    t = max(0.0, min(1.0, t))       # clamp to the segment
                    cu, cv = ui + t * du, vi + t * dv
                    if (px - cu) ** 2 + (py - cv) ** 2 <= tol2:
                        return True
                j = i

            # --- interior test: standard even-odd ray casting
            inside = False
            j = n - 1
            for i in range(n):
                ui, vi = poly[i]
                uj, vj = poly[j]
                if ((vi > py) != (vj > py)) and \
                (px < (uj - ui) * (py - vi) / (vj - vi) + ui):
                    inside = not inside
                j = i

            return inside
        
        @staticmethod
        def Polygon(points:list,
                    output:_SelectOutput='NODE_ID') -> set:
            """
            Select nodes/elements whose in-plane projection falls inside a polygon.

            points    : ordered list of boundary vertices, e.g. [(x,y,z), (x,y,z), ...]
                        (does not need to be closed; the last->first edge is implied)
            plane_tol : half-thickness of the out-of-plane band a point must lie within
            """
            plane_tol = 0.001
            output_list = []
            # --- bounding box of the polygon over ALL 3 axes (for grid pre-filtering)
            xs = [p[0] for p in points]
            ys = [p[1] for p in points]
            zs = [p[2] for p in points]

            x1, x2 = min(xs) - plane_tol, max(xs) + plane_tol
            y1, y2 = min(ys) - plane_tol, max(ys) + plane_tol
            z1, z2 = min(zs) - plane_tol, max(zs) + plane_tol


            # --- axis bookkeeping: which two indices are "in plane", which is "out"

            # FINDING THE PLANE
            xdif = x2-x1
            ydif = y2-y1
            zdif = z2-z1

            if xdif < min(ydif,zdif):
                plane = 'YZ'
            elif ydif < min(xdif,zdif):
                plane = 'XZ'
            else:
                plane = 'XY'

            axes = {'XY': (0, 1, 2), 'YZ': (1, 2, 0), 'XZ': (0, 2, 1)}


            a, b, c = axes[plane]            # a,b -> in-plane ; c -> out-of-plane


            # 2D polygon in the chosen plane
            poly = [(p[a], p[b]) for p in points]

            # out-of-plane band the points must sit inside
            c_vals = [p[c] for p in points]
            c1, c2 = min(c_vals) - plane_tol, max(c_vals) + plane_tol

            # --- output-mode selection (identical to Box)
            bELEM = False
            bID   = True
            if output == 'ELEM_ID':
                gridStr = set(Element.Grid.keys()); grid_complete = Element.Grid
                bELEM, bID = True, True
            elif output == 'ELEM':
                gridStr = set(Element.Grid.keys()); grid_complete = Element.Grid
                bELEM, bID = True, False
            elif output == 'NODE':
                gridStr = set(Node.Grid.keys()); grid_complete = Node.Grid
                bID = False
            else:
                gridStr = set(Node.Grid.keys()); grid_complete = Node.Grid

            common_gridStr = _returnCommonGrid_(gridStr,x1,x2,y1,y2,z1,z2)

            # --- exact test on the candidates
            for eachAvailGrid in common_gridStr:
                for elm in grid_complete[eachAvailGrid]:
                    point = elm.CENTER if bELEM else elm.LOC

                    # must lie within the out-of-plane band...
                    if not (c1 <= point[c] <= c2):
                        continue
                    # ...and inside the polygon in-plane
                    if Model.Select.__point_in_polygon(point[a], point[b], poly):
                        output_list.append(elm.ID if bID else elm)

            return set(output_list)




    @staticmethod
    def IMAGE(location:str='',image_size:tuple = None , view:str='pre',CS_StageName:str='',bOutputImage:bool=True):
        ''' 
        Capture the image in the viewport
            Location - image location
            Image Size =  width and height of image captured
            View - 'pre' or 'post'
            stage - CS name
        '''
        from base64 import b64decode
        if image_size==None: image_size=View.Image_Size
        json_body = {
                "Argument": {
                    "SET_MODE":"pre",
                    "SET_HIDDEN":View.Hidden,
                    "HEIGHT": image_size[1],
                    "WIDTH": image_size[0]
                }
            }
        
        if View.Angle.__newH__ == True or View.Angle.__newV__ == True:
            json_body['Argument']['ANGLE'] = View.Angle._json()

        if View.Active.__default__ ==False:
            json_body['Argument']['ACTIVE'] = View.Active._json()
        
        if view=='post':
            json_body['Argument']['SET_MODE'] = 'post'
        elif view=='pre':
            json_body['Argument']['SET_MODE'] = 'pre'

        if CS_StageName != '':
            json_body['Argument']['STAGE_NAME'] = CS_StageName

        resp = MidasAPI('POST','/view/CAPTURE',json_body)

        if 'base64String' in resp:
            bs64_img = b64decode(resp["base64String"])
            if location:
                __img_file = open(location, 'wb')  # Open image file to save.
                __img_file.write(bs64_img)  # Decode and write data.
                __img_file.close()

            if bOutputImage:
                from PIL import Image as ImagePIL
                from io import BytesIO
                # return bs64_img
                return ImagePIL.open(BytesIO(bs64_img))
        
        else:
            try:
                _ERROR_MSG = resp['error']['message']
            except:
                _ERROR_MSG = "CANNOT RETRIEVE IMAGE. ERROR UNKNOWN"

            
            from PIL import Image, ImageDraw, ImageFont
            image = Image.new("RGB", image_size, "white")
            draw = ImageDraw.Draw(image)

            font = ImageFont.load_default()


            # Get text bounding box for centering
            bbox = draw.textbbox((0, 0), _ERROR_MSG, font=font)
            text_width = bbox[2] - bbox[0]
            text_height = bbox[3] - bbox[1]

            # Calculate centered position
            x = (image_size[0] - text_width) // 2
            y = (image_size[1] - text_height) // 2

            # Draw the text in black
            draw.text((x, y-15), "ERROR", fill="red", font=font)
            draw.text((x, y), _ERROR_MSG, fill="black", font=font)


            _IMG_DEF = f"Model Image   |    Size  {image_size[0]}x{image_size[1]} px"

            draw.text((image_size[0]//2, image_size[1]-30), _IMG_DEF, fill="black", font=font,anchor='ms')

            if location:
                # Save the image
                image.save(location)
            
            if bOutputImage:
                return image 
        

        return resp
    
    @staticmethod
    def getSelected(item:_getSelectOutput = "ELEM_ID"):
        resp = MidasAPI("GET","/view/SELECT")

        if item == 'NODE_ID':
            return resp["SELECT"]["NODE_LIST"]
        elif item == 'ELEM_ID':
            return resp["SELECT"]["ELEM_LIST"]
        else:
            if NX.SHOW_OUPTUT_IN_TERMINAL: print("No item is selected...")
            return []

    class Check:
        def __call__(self, *args, **kwds):
            pass

        @staticmethod
        def Material():
            matIDs_defined = set(Material.ids)

            matIDs_used = set()
            for elm in Element.elements:
                matIDs_used.add(elm.MATL)

            matIDs_undefined = matIDs_used-matIDs_defined
            matIDs_unused = matIDs_defined-matIDs_used

            detail_json = {}
            def_msg = "All defined materials are used"

            if matIDs_undefined:
                detail_json["Un-defined Material"] = {
                                "Material IDs" : list(matIDs_undefined)
                                } 
                def_msg = " Un-defined materials are assigned to elements in the Model."

            if matIDs_unused:
                detail_json["Un-used Material"] = {
                                "Material IDs" : list(matIDs_unused)
                                } 
            
                def_msg = "Some defined materials are not assigned to elements in the Model."

                if matIDs_undefined:
                    def_msg = "Un-defined materials are assigned to elements in the Model and some defined materials are not assigned to elements in the Model." 


            if not matIDs_undefined and not matIDs_unused:
                return {"Message" : def_msg}
            else:
                return {"Message" : def_msg,
                        "Detail": detail_json ,
                    }



        @staticmethod
        def Node():
            free_nodes = []
            node_connection = Model.get_node_connectivity()
            for nID in node_connection:
                if node_connection[nID] == []:
                    free_nodes.append(nID)

            if free_nodes == []:
                return {"Message" : "No Free Nodes found"}
            else:
                return {"Message" : f"{len(free_nodes)} Free Nodes found",
                        "Detail": {
                            "Free Node IDs" : free_nodes
                            }
                    }