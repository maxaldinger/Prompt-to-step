from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeCylinder
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCC.Core.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_MakeFace, BRepBuilderAPI_Transform,
)
from OCC.Core.gp import gp_Pnt, gp_Dir, gp_Ax1, gp_Trsf, gp_Vec
import math

# ---------------------------------------------------------------
# Axisymmetric profile (r, z), traversed CCW in the XZ half-plane
# Reflects: 58mm flange OD, 49.5mm body OD, internal step from
# 48.5mm upper bore down to 42mm coffee chamber, 0.8mm floor,
# 0.5mm side wall, 24.5mm overall height.
# ---------------------------------------------------------------
pts = [
    (0.00,  0.00),   # center bottom (exterior)
    (24.75, 0.00),   # outer bottom corner (body OD 49.5)
    (24.75, 23.50),  # up outer body wall
    (29.00, 23.50),  # flange underside (overhang to 58mm OD)
    (29.00, 24.50),  # flange outer face
    (24.25, 24.50),  # flange top -> upper bore (ID 48.5)
    (24.25, 18.50),  # down upper chamber wall
    (21.00, 18.50),  # internal step: 48.5 -> 42
    (21.00, 0.80),   # down coffee-chamber wall (ID 42)
    (0.00,  0.80),   # interior floor (0.8 mm bottom plate)
]

wb = BRepBuilderAPI_MakeWire()
for i in range(len(pts)):
    a = pts[i]
    b = pts[(i + 1) % len(pts)]
    e = BRepBuilderAPI_MakeEdge(
        gp_Pnt(a[0], 0.0, a[1]), gp_Pnt(b[0], 0.0, b[1])
    ).Edge()
    wb.Add(e)
profile_wire = wb.Wire()
profile_face = BRepBuilderAPI_MakeFace(profile_wire, True).Face()

axis_z = gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1))
basket_body = BRepPrimAPI_MakeRevol(profile_face, axis_z).Shape()

# ---------------------------------------------------------------
# Representative hex hole pattern on bottom plate.
# Pitch is enlarged vs. a real basket (~1 mm) so that the model
# stays within a manageable boolean budget while still reading as
# a perforated filter.  Trimmed to ≤40 holes (closest to center).
# ---------------------------------------------------------------
pitch = 6.5
row_h = pitch * math.sin(math.pi / 3.0)
max_r = 19.5            # keep 1.5 mm wet edge inside r=21 bore
hole_r = 1.0
hole_h = 1.4            # > 0.8 mm floor for clean through-cut

positions = []
n_rows = int(max_r / row_h) + 2
n_cols = int(max_r / pitch) + 2
for j in range(-n_rows, n_rows + 1):
    y = j * row_h
    x_off = (pitch / 2.0) if (j % 2) else 0.0
    for i in range(-n_cols, n_cols + 1):
        x = i * pitch + x_off
        if math.hypot(x, y) <= (max_r - hole_r):
            positions.append((x, y))

positions.sort(key=lambda p: p[0] * p[0] + p[1] * p[1])
positions = positions[:40]

# Fuse all hole cylinders, then a single subtraction (much faster
# and more robust than 40 sequential cuts).
tool = None
for (x, y) in positions:
    cyl = BRepPrimAPI_MakeCylinder(hole_r, hole_h).Shape()
    tr = gp_Trsf()
    tr.SetTranslation(gp_Vec(x, y, -0.2))
    cyl = BRepBuilderAPI_Transform(cyl, tr, True).Shape()
    tool = cyl if tool is None else BRepAlgoAPI_Fuse(tool, cyl).Shape()

result = BRepAlgoAPI_Cut(basket_body, tool).Shape()