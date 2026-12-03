# ----- IMPORTING MIDAS CIVIL LIBRARY ----- 
from midas_civil import *
Model.units('KN','M')
Model.type(1)


# A beam is simply supported by a hinge at the left end and a roller at the right end.  


Material.STEEL('Fe440','IS(S)','Fe540')


Section.DB('Rib and Girder','H','IS','ISWB 550',)
Section.DBUSER('Arch','B',[1,1,0.02,0.02,0,0])



Load_Case('USER','Uniform',)



SPAN = 50


# Model 1: uniformly distributed load 
HEIGHT = 12.5

Element.Beam.PLine([(0,0,0),(SPAN/2,0,HEIGHT),(SPAN,0,0)],10,2,group='Arch_1',sect=2)

for nID in nodesInGroup('Arch_1')[1:-1]:
    x,y,z = nodeByID(nID).LOC
    Element.Beam.SE((x,y,z),(x,y,0),angle=90,group='Hangers')

baseNodeIDs = Model.Select.Line_alongX((0,0,0))
for i in range(len(baseNodeIDs)-1):
    Element.Beam(baseNodeIDs[i],baseNodeIDs[i+1],group='Rib')


# Model 2: uniformly distributed load 
HEIGHT = 10

Element.Beam.PLine([(0,0,-14),(SPAN/2,0,HEIGHT-14),(SPAN,0,-14)],10,2,group='Arch_2',sect=2)

for nID in nodesInGroup('Arch_2')[1:-1]:
    x,y,z = nodeByID(nID).LOC
    Element.Beam.SE((x,y,z),(x,y,-14),angle=90,group='Hangers')

baseNodeIDs = Model.Select.Line_alongX((0,0,0-14))
for i in range(len(baseNodeIDs)-1):
    Element.Beam(baseNodeIDs[i],baseNodeIDs[i+1],group='Rib')


# Model 3: uniformly distributed load 

HEIGHT = 7.143

Element.Beam.PLine([(0,0,14),(SPAN/2,0,HEIGHT+14),(SPAN,0,0+14)],10,2,group='Arch_3',sect=2)

for nID in nodesInGroup('Arch_3')[1:-1]:
    x,y,z = nodeByID(nID).LOC
    Element.Beam.SE((x,y,z),(x,y,14),angle=90,group='Hangers')

baseNodeIDs = Model.Select.Line_alongX((0,0,14))
for i in range(len(baseNodeIDs)-1):
    Element.Beam(baseNodeIDs[i],baseNodeIDs[i+1],group='Rib')   




Boundary.Support(Model.Select.Line_alongZ((0,0,0)),"1010000")
Boundary.Support(Model.Select.Line_alongZ((SPAN,0,0)),"0010000")

for eID in elemsInGroup('Hangers'):
    Boundary.BeamEndRelease(eID,My_I=0,Mz_I=0,My_J=0,Mz_J=0)

Load.Beam(elemsInGroup('Rib'),'Uniform',value=-100,direction='GZ')




Model.create()