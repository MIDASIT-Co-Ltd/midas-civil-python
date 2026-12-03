# ----- IMPORTING MIDAS CIVIL LIBRARY ----- 
from midas_civil import *
Model.units('KN','M')
Model.type(1)


# A beam is simply supported by a hinge at the left end and a roller at the right end.  


Material.STEEL('Fe440','IS(S)','Fe440')
Section.DB('ISMB 350','H','IS','ISMB 350',)
Load_Case('USER','Beam Load')



# Model 1: uniformly distributed load 

Element.Beam.SE((0,0,0),(5,0,0),5,group='CON_Beam')
Boundary.Support(nodesInGroup("CON_Beam")[0],"1010100")

Load.Nodal(6,'Beam Load',FZ=-10)



# Model 2: concentrated load 

Element.Beam.SE((0,0,2),(5,0,2),5,group='UDL_Beam')
Boundary.Support(nodesInGroup("UDL_Beam")[0],"1010100")

Load.Beam(elemsInGroup('UDL_Beam'),'Beam Load',value=-1)




Model.create()