# ----- IMPORTING MIDAS CIVIL LIBRARY ----- 
from midas_civil import *
Model.units('KN','M')
Model.type(1)


# A beam is simply supported by a hinge at the left end and a roller at the right end.  


Material.STEEL('Fe440','IS(S)','Fe540')
Section.DB('ISMB 350','H','IS','ISMB 350',)
Load_Case('USER','Nodal Load',)



# Model 1

Node(0,0,0,1)
Node(6,0,0,2)
Node(12,0,0,3)
Node(18,0,0,4)

Element.Truss(1,2)
Element.Truss(2,3)
Element.Truss(3,4)

Node(6,0,8,5)
Node(12,0,8,6)

Element.Truss(5,6)

Element.Truss(1,5)
Element.Truss(2,5)
Element.Truss(2,6)
Element.Truss(3,5)
Element.Truss(3,6)
Element.Truss(4,6)


Boundary.Support(1,"1010000")
Boundary.Support(4,"1010000")

Load.Nodal(2,'Nodal Load',FZ=-500)

# Model 2

Node(0,0,-14,11)
Node(6,0,-14,12)
Node(12,0,-14,13)
Node(18,0,-14,14)

Element.Truss(11,12)
Element.Truss(12,13)
Element.Truss(13,14)

Node(6,0,8-14,15)
Node(12,0,8-14,16)

Element.Truss(15,16)

Element.Truss(11,15)
Element.Truss(12,15)
Element.Truss(12,16)
Element.Truss(13,15)
Element.Truss(13,16)
Element.Truss(14,16)


Boundary.Support(11,"1010000")
Boundary.Support(14,"0010000")

Load.Nodal(12,'Nodal Load',FZ=-500)



Model.create()