# ----- IMPORTING MIDAS CIVIL LIBRARY ----- 
from midas_civil import *
Model.units('KN','M')
Model.type(1)


# A beam is simply supported by a hinge at the left end and a roller at the right end.  


Material.CONC('Concrete','IS(RC)','M25')
Section.DBUSER('Beam','SB',[0.8,1],useShear=False)
Load_Case('USER','Beam Load')



# Model 1: uniformly distributed load 

Element.Beam.SE((0,0,0),(10,0,0),10,group='CON_Beam')
Boundary.Support(nodesInGroup("CON_Beam")[0],"1010000")
Boundary.Support(nodesInGroup("CON_Beam")[-1],"0010000")

Load.Nodal(6,'Beam Load',FZ=-10)



# Model 2: concentrated load 

Element.Beam.SE((0,0,3),(10,0,3),10,group='UDL_Beam')
Boundary.Support(nodesInGroup("UDL_Beam")[0],"1010000")
Boundary.Support(nodesInGroup("UDL_Beam")[-1],"0010000")

Load.Beam(elemsInGroup('UDL_Beam'),'Beam Load',value=-1)




Model.create()