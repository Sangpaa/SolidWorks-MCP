# Modelling guide for the SolidWorks MCP server

How to get parts out of this server that are right the first time. Read the
short connect-time instructions first; this is the long version.

## 1. Coordinates and conventions

- All lengths are **millimetres**, angles **degrees**. The server converts to
  SolidWorks' metres and radians.
- New geometry starts on the **Front plane** (XY) and extrudes along **+Z** from
  z = 0: `add_box`, `add_extruded_profile`, `add_extruded_spline`, `add_disc`,
  `cut_profile` and the lofts all use this frame.
  - `add_box` spans x 0..width, y 0..height, z 0..depth (corner at the origin).
  - `add_disc` is centred on the origin, `add_cylinder` and
    `add_revolved_profile` revolve about the **Y** axis; give
    `add_revolved_profile` an `axis_mm` (two points) to turn [x, y] points about
    any line on the Front plane instead (Pappus still holds: area x 2 pi x
    the centroid's distance from that line).
  - Sweeps: the path lies on the Front plane. For `add_swept_profile` it **must
    start at the origin heading +X**, and the profile is drawn on the Right
    plane (u along -Z, v along +Y).
- Faces are selected by the direction they face: `+x`, `-z`, ... The `*_on_face`
  tools take **3D points on the face** and use the planar face facing that way
  **through the point**: the top, a pocket floor, a step in between. A point on
  no such face is refused instead of being projected, and the error lists the
  levels that do exist. `+z:outer` / `+z:inner` force the outermost / innermost
  face. Tools without a 3D point (`cut_profile`, `add_hole`, `cut_slot`) use
  the outermost +Z face.

## 2. Work in small, verified steps

- Every modelling call returns the measured volume, mass and bounding box.
  **Compare with your own hand calculation after every step** and stop at the
  first mismatch. A wrong feature under ten correct ones is expensive to find.
- Hand calculations that work: prism = area x depth; revolve = area x 2 pi x
  centroid radius (Pappus); sweep = profile area x path length; a helical
  thread groove = area x 2 pi x centroid radius / pitch per mm of thread.
- Look before you select: `list_faces` / `list_edges` give indices, normals,
  areas and axes; `screenshot` shows the shape, from any standard view
  (`view="front"`, `"top"`, ...) or any direction (`from_dir=[-1, 1, -1]` sees
  what iso hides underneath, behind), and zoomed onto a detail with
  `zoom_mm=[[x1, y1, z1], [x2, y2, z2]]`. A cylindrical face comes with
  its axis, radius and a point on the axis, so holes and hole circles can be
  measured; `list_faces(component=...)` does that for a part in an assembly,
  in the part's own frame.
- **Undo a step** with `delete_feature(name)`: the feature goes together with
  its sketch. It refuses while other features are built on it (a fillet on its
  edges, a sketch on its face) and names them, and what is built on those;
  `with_children=True` deletes them all, `dry_run=True` only lists them. A
  loft or rib keeps its hidden helper plane, as in SolidWorks itself: delete
  that plane as well (`list_features` shows it as a RefPlane).
  Equations that named its dimensions break and come back as
  `broken_equations`; `with_equations=True` deletes them.
  `suppress_feature` takes a feature out but keeps it and its
  dimensions, to try a variant; `suppress=False` brings it back together with
  what depends on it.
- **A boss fills the cuts made before it**: every tool adds its feature at the
  end of the history, so a plate drawn over earlier holes closes them, and
  only the volume shows it. `reorder_feature("Plate", before="Hole1")` moves
  it before the first of them, and they cut through it again.
- **Tools not on the list: `more_tools`.** It describes the tools for drawings,
  sheet metal, configurations, more shapes, component patterns and file work;
  ask for the few you need by name and run them with `batch`.
- **Steps you already know, in one call: `batch`.** Each tool call costs a
  round trip (the agent reads the result and writes the next call), which
  takes longer than most SolidWorks operations. Steps whose arguments do not
  depend on an earlier result go into one `batch`: open, change, save, close a
  part; a plane, a sketch on it and its extrusion; the same change on the L and
  R part. It stops at the first failed step (that step leaves the part as it
  was, earlier steps stay) and lists the documents still open, so close what
  the batch opened. Intermediate results come back as volume and bounding box:
  still check each against your hand calculation. Keep steps whose arguments
  depend on what an earlier step returns (a face index, a sketch dimension
  name you have not seen) as separate calls.
- A tool that cannot do what was asked returns `{ok: false, error}`. The error
  names the cause. Several SolidWorks calls fail silently (no feature, no
  error); the server checks for that and fails loud instead.

## 3. Dimensions: every sketch is fully defined

Every tool leaves its sketches fully defined, the way a designer would: a
relation only where the input is exactly horizontal, vertical or on the origin,
and one dimension from the origin for everything else. Nothing moves, and no
stray drag in SolidWorks can change the part.

- Tools return `dimensions`, `{role: name}`, and `fully_defined: true`. Change a
  dimension with `set_dimension(name, value)`; the new volume shows it worked.
  Roles follow the tool: box `width` `height` `depth`; disc `diameter`
  `thickness`; cylinder `radius` `height`; cone `bottom_radius` `top_radius`
  `height`; holes `diameter` `x` `y` (a counterbore also `clearance_diameter`,
  `cbore_diameter`, `cbore_x`, `cbore_y`, `cbore_depth`); slot `end1_x`
  `end1_y` `end2_x` `end2_y` `width`; loft `profile1_height`, `profile0_x1`, ...
- Polygons get `x<i>` / `y<i>`: the x or y of vertex i, measured from the
  origin, once per wall position (the vertices of one vertical wall share one
  `x`). On a face sketch these are that sketch's own horizontal and vertical
  directions, not the model axes. A coordinate of 0 is a relation, so it has no
  dimension.
- Rounded corners (`corner_radii_mm`) are sketch fillets: each corner keeps its
  `x<i>` / `y<i>` as a virtual sharp, and corners with the same radius share one
  dimension, `radius` when all rounded corners share it, else `r<i>` named after
  the first corner with that radius.
- Profiles with more than 24 points (typically traced from a mesh), sweep paths
  and splines are **fixed** instead: dimensioning them takes minutes and gives
  nobody a usable handle. Rebuild them to change them.
- `list_dimensions` names every dimension in the part with its value, e.g. for
  a part opened from disk.
- `list_features` gives a part's history in tree order (name, SolidWorks type,
  suppressed), flags features that fail to rebuild, and names the sketches that
  are not fully defined. A part drawn by hand may have those: their geometry
  can still move, so say so before you build on it.
- Drive several dimensions from one number with a global variable:
  `set_equation('"W" = 40')`, then `set_equation('"width@Sketch1" = "W"')`;
  `set_equation('"W" = 45')` changes it again. `set_equations([...])` sets a
  list with one rebuild, and every result names the features that fail to
  rebuild (`failing_features`): set a variable over a range to find where a
  part breaks. `list_equations` marks equations left broken by a deleted
  feature; `delete_equation` removes them. An
  equation-driven dimension refuses `set_dimension` and names its equation. An
  angle (a revolve's, an angle mate's) is set in degrees; `list_dimensions`
  shows each dimension's unit.
- **Make features follow each other.** Every sketch is dimensioned from the
  origin, so a hole stays where it was when its block grows. Tie it to the
  block with an equation: a hole centred on a 40 mm box,
  `set_equation('"x@Sketch2" = "width@Sketch1" / 2')`; one 5 mm in from the
  right edge, `set_equation('"x@Sketch2" = "width@Sketch1" - 5')`. Or
  measure a hole or boss from its face's edges when you make it:
  `add_hole_on_face(..., from_edges=True)`. Do this
  where the design means it (a hole that must stay centred, a slot at a
  fixed distance from an edge), so the part keeps working when a person
  changes its sizes.

## 4. Recipes

- **Holes**: `add_hole` (through, along Z), `add_counterbore_hole` (on +Z),
  `add_hole_on_face` (any planar face, through or blind with `depth_mm`: a
  heat-set insert hole, a screw pilot).
- **Standard holes**: `add_hole_wizard` sizes a hole from SolidWorks' own ISO
  tables: `clearance` (ISO 273; M3 is 3.2 / 3.4 / 3.6 for a close / normal /
  loose fit), `counterbore` (socket head cap screw), `countersink` (socket
  countersunk screw) and `tapped` (ISO tap drill plus a cosmetic thread). The
  sizes it used come back in `hole`, ready for your hand calculation. A blind
  hole ends in a 118 degree drill point; its depth counts from the surface.
  The Hole Wizard only makes *cosmetic* threads; `thread="modeled"` drills the
  ISO basic minor diameter and cuts a real, printable thread with the Thread
  feature, over the standard depth (2 x D) or all the way through.
- **Adding material to a part**: `add_boss_on_face` (a round boss: standoff,
  peg) and `add_extruded_profile_on_face` (a polygon pad or ledge) grow out of
  any planar face. A PCB standoff is a boss plus a blind hole in its top.
- **Pockets and slots**: `cut_profile` (+Z face), `cut_profile_on_face` (any
  face), `cut_slot` (obround on +Z). A rounded tab or lug between two points
  is `add_extruded_slot(start, end, width, depth)`: the round ends are centred
  on the points, so nothing needs working out. `cut_offset_pocket(face, x, y,
  z, rim_mm, depth_mm)` pockets a whole face and leaves a rim along its
  outline, whatever its shape: the recessed web of an I-beam along a curved
  link, a tray, or a frame when cut through. Hand calculation: the face's area
  shrunk by the rim (a corner of radius R keeps radius R - rim).
- **Rounded outlines**: give `corner_radii_mm` to `add_extruded_profile`,
  `cut_profile`, the `*_on_face` profile tools, `cut_profile_through_plane`,
  `add_revolved_profile` (rounded edges of a turned part; not corners on the
  axis) or `add_swept_profile`: one radius for every corner, or one per vertex
  (0 = sharp). Hand calculation: a right-angled corner of radius r loses
  r^2 (1 - pi/4) of area, a concave one gains it; in a revolve that area sits
  0.2234 r from the corner along both edges (Pappus). A radius too big for its
  edges is refused before anything is sketched, with the edge that is too
  short; so are arcs that would meet, as SolidWorks merges them: a circle is
  `add_disc`, round ends are `add_extruded_slot`, and any other outline is
  `add_sketch` with tangent arcs. Profiles over 24 points cannot be
  rounded (they are fixed, not dimensioned). For a plain rounded block,
  `add_box` plus `add_fillet(edges="z")` works as well.
- **Flowing outlines** (an S-bend in a leg, a hub running into a beam):
  `add_sketch(plane, start_mm, segments)` draws a chain on any plane:
  `{"line": [u, v]}`, `{"arc": [u, v], "through": [u, v]}`, `{"arc": [u, v],
  "center": [u, v]}` (the short way round), `{"arc": [u, v], "tangent": true}`
  (flowing on from the segment before) and `{"spline": [[u, v], ...]}`; end on
  the start to close it. A centre on the origin or on another arc's centre is
  tied to it, also when rounded points put it a hair beside it. Points are [u, v] in the plane's
  axes, which the result gives: front (x, y), top (x, -z), right (-z, y).
  Where segments flow into each other the sketch gets tangent relations, and
  the rest is dimensioned from the origin (`x<i>`/`y<i>` for the i-th point,
  `r<k>` for the radius of a free arc), so a changed dimension keeps the
  flow. Then `extrude_sketch` or `cut_sketch` the returned sketch. A tangent
  arc turns towards its end point: from (30, 0) heading +x, an arc to (50, 20)
  is a quarter circle round (30, 20).
- **Side-view shapes** (wedges, windows, symmetric recesses):
  `cut_profile_through_plane` on the Front/Top/Right plane or another plane by
  name, through all or a depth centred on the plane.
- **Planes at an angle**: `add_plane("front", angle_deg=30, about="y")` turns a
  default plane about a model axis it holds (right-hand rule: positive turns
  counterclockwise seen from the axis's positive end); `add_plane("Plane1", offset_mm=5)`
  moves any plane. Both return `origin_mm`, `x_axis` and `y_axis`: the point
  (u, v) on the plane is origin + u x_axis + v y_axis, which is what
  `add_extruded_profile_on_plane` and `cut_profile_through_plane` take. The
  angle or offset is a dimension, and what is built on the plane follows it.
- **Parts at an angle on the Front plane**: draw the profile straight and give
  `rotate_deg` and `about_mm` (the pivot) to `add_extruded_profile` or
  `cut_profile`; the turned points are dimensioned like any profile.
- **Tapered walls**: `draft_deg` on `add_extruded_profile` (and
  `add_extruded_profile_on_plane`) leans every wall inwards as it rises
  (negative: outwards); the angle is a dimension, `draft`. Hand calculation
  for a w x h rectangle extruded d with t = tan(draft): w h d - (w + h) t d^2
  + 4/3 t^2 d^3.
- **Organic shapes**: `add_lofted_solid` takes round sections,
  `{"center_mm": [x, y], "diameter_mm": d}`: a leg thick at the knee and thin
  at the foot, the centres free to wander. Two sections hold
  pi h (R^2 + Rr + r^2) / 3 wherever the centres lie (a steep slant comes out
  up to 1% fuller). Every profile starts at its first vertex (a round one on
  +x), so give polygons in the same vertex order. `add_swept_pipe(smooth=True)`
  runs a pipe along a spline through the points: pi r^2 x `path_length_mm`.
- **Several bodies**: `merge=False` keeps a new extrusion a body of its own;
  `list_bodies` names them, with volume and box. `combine_bodies("subtract",
  main, [tool])` cuts one out of another, `add` joins them and `common` keeps
  their overlap; `split_body(plane)` splits the part along a plane, such as
  one from `add_plane`. Faces, edges, fillets and the printability check see
  the first body only: combine the bodies before you work on their faces.
- **A shape from two views**: extrude the front view, then cut the side view
  with `cut_profile_through_plane(..., keep_inside=True)`: everything outside
  the side outline goes, and what is left matches both views.
- **Fillets and chamfers**: edges by axis (`x`/`y`/`z`), by index, `all`, or a
  face's outline (`+z:outline`: the outer edges of the top face, not the rims of
  holes in it), or every edge of one feature (`feature:Boss`: a boss's top and
  the edge where it meets the part, for a moulded look). On a big part,
  `list_edges(face="#5")`, `feature=`, `within_mm=` or `min_length_mm=` narrow
  the list; the indices stay those of the whole part. A refused fillet names
  the edges the radius does not fit, the largest round one that fails alone
  takes, and the ones that round together;
  `skip_shorter_mm` leaves out slivers. A chamfer is 45 degrees unless
  `angle_deg` says otherwise, measured from the face `from_face` names:
  `add_chamfer(1, "-z:outline", angle_deg=60, from_face="-z")` leaves the
  underside at 60 degrees, printable without support (1 mm in, tan 60 up).
  `radii_at_mm=[[x, y, z, r]]` lets the radius vary: r at the edge end at
  that point (`list_edges` gives the ends), `radius_mm` at the others, straight
  in between. Hand calculation for a right-angled edge of length L:
  (1 - pi/4) L (r1^2 + r1 r2 + r2^2) / 3 comes off.
  `add_full_round(face, x, y, z)` rounds a rib's top off completely: the point
  lies on the top, the round runs across the rib between its closest opposite
  sides, and a rib w wide and L long loses L w^2 (1/2 - pi/8).
  Round vertical edges **before** cutting slots: a slot adds tangent edges that
  an axis selector would catch too.
- **Ribs / gussets**: `add_rib` draws a straight rib in a plane parallel to the
  Front plane at `z_mm`; give `toward_mm` as a point on the side to fill (for an
  L-bracket: its inner corner).
- **Threads** (real, printable): `add_thread` with an ISO size as SolidWorks
  names it (`M10x1.5`, `M3x0.5`, `M10x1.0`). External: the rod must have the
  nominal diameter. Internal: drill the ISO basic minor diameter first,
  D - 1.0825 P (M10x1.5 -> 8.376 mm); the error tells you the value.
- **Patterns**: `add_linear_pattern`, `add_circular_pattern` (the axis is the
  cylindrical face nearest the centre you give).
- **Mirror**: `add_mirror(plane, offset_mm, features)` mirrors features about
  the Front/Top/Right plane moved `offset_mm` (z / y / x = offset). Put the
  plane where the copies land in material: a box spans x 0..w, so mirror about
  `offset_mm = w / 2`; a copy outside the part fails. The copies follow their
  seeds. To keep the plane in the middle when the part grows, tie it to the
  width: `set_equation('"<plane_offset>" = "<width>" / 2')` with the names the
  tools returned. Without `features` the whole body is mirrored and merged:
  model half of a symmetric part and mirror it about the face where the
  halves meet. `plane` may also name another plane of the part (`"Plane1"`),
  moved `offset_mm` along its normal.
- **Text**: `add_text_on_face(text, face, x, y, z, height_mm, depth_mm)`
  engraves a label into any planar face; `emboss=True` raises it instead. The
  point is the text's lower-left corner, and the text runs along the face
  sketch's horizontal axis. It reads upright on the top (+z) and front (-y)
  faces, along +x; SolidWorks turns it on the others (vertical on +x and -x,
  upside down on +y), so put labels on the top or front. Letters have no hand calculation:
  the result's `text_area_mm2` is what the next steps change by (area x depth).
  `font` must be an installed font; an unknown one is refused, because Windows
  would quietly draw another.
- **A supplier's model**: `open_part` imports a STEP (`.step`/`.stp`), IGES or
  Parasolid (`.x_t`/`.x_b`) file as a new part. The imported body has no
  history, but the tools work on it: holes, pockets and bosses on its faces,
  fillets. The result has `solid_bodies` and mass properties: read the bounding
  box to see where the model lies before you place anything. With several
  bodies the tools act on the first. A file holding an assembly opens with
  `open_assembly` instead: its parts come in as components at their places,
  ready for `list_components` and `add_mate`.
- **Drawings**: `make_drawing("part.pdf")` puts front, top and right views
  (first angle) and an isometric view on A4 with the model's own dimensions,
  each shown once, so a fully dimensioned part gives a complete sketch to
  print or send; `.slddrw` keeps it editable. Save the part first.
  For a gear with hundreds of spline dimensions, `include_dimensions=False`
  skips the model annotation import. A long drawing can yield `pending=true`.
  Collect the original call using `answer_dialog(wait_s=60)`. Check `stage`
  to see which native drawing operation is running.
- **Open documents**: `list_documents` lists what SolidWorks has open;
  `activate_document(title)` makes one current again, also a new part that was
  never saved (after `open_part` and `close_part` on another). At most 8
  documents may be open in windows (`SOLIDWORKS_MCP_MAX_OPEN_DOCUMENTS`, 0 = no
  limit): opening one more is refused with the list, so close one first. Parts
  an assembly loaded are hidden and do not count.
- **Assemblies**: `insert_component` puts a part's origin at a point; a
  `.sldasm` goes in whole as a sub-assembly (save an imported servo first).
  `delete_component` takes one out again, with its mates.
  `list_faces(component=...)` then lists every part's faces in the
  sub-assembly's own frame, naming the part, and `add_mate` takes them;
  transforms are read back, mates are measured back after the rebuild, and
  `check_interference` reports overlapping pairs with their volume.
  Component boxes are the parts' own extent, also when turned.
  `measure_distance` gives the clearance between two components (0 when
  they touch or overlap), or from a component to a point such as a pivot,
  with the nearest point; `inside: true` means the point lies in the material.
  `axis_mm=[[x, y, z], [dx, dy, dz]]` measures to an endless line instead,
  such as the axis of a bolt that is not modelled.
- **Colours**: `set_appearance(rgb=[30, 30, 30], component="Frame-1")` in an
  assembly (the part keeps its own colour), `set_appearance(transparency=0.6,
  component=...)` to see what lies behind a cover, `transparency=0` to make
  it solid again; without component, the current part itself.
- **Joints**: a hinge is a `concentric` mate between the two holes (pick a
  cylinder by its `list_faces(component=...)` index, `"#5"`), a `coincident`
  mate between the faces that slide on each other, and an `angle` mate between
  two side faces. The angle mate returns its `dimension`: `set_dimension`
  turns the joint, and `check_motion(dimension, [30, 60, 90, 120, 150],
  distances=[["Rod", "Bolt"]])` checks overlaps and clearances at every step
  and puts the joint back. The mate is made at 0..180 degrees, but its
  dimension turns the joint the whole way round: a hip of -35..115 steps as
  `[-35, 0, 60, 115]` from any pair of side faces (a negative angle is the
  turn the other way from 0). `flip` turns an angle mate the other way. A mate
  that contradicts the others is refused and removed, naming the one it
  fights; `list_components` lists the mates and their errors, in words.
  `check_motion` fails when nothing moves: then the mate lost a face, or is
  suppressed. `delete_mate` and `suppress_mate` take the name add_mate returns.
  What a moving part sweeps over, to keep another part clear of it:
  `swept_region(part, dimension, values, heights_mm, margin_mm=..., frame=
  "Cover-1")` outlines it in a plane, in the cover's coordinates, as points for
  an `add_sketch` spline to cut with.
- **A person's part**: `list_features` names their sketches and planes.
  `read_sketch` reads a sketch back in model coordinates, so you can check it
  against the points that must fit before building on it. `extrude_sketch` and
  `cut_sketch` build on it by name, and it keeps its own dimensions and
  relations. A cut goes against the sketch's normal: from a face that is into
  the part; from a plane with the part in front of it (a box standing on the
  Front plane) it needs `reverse=True`. A post or rib that must end in a
  curved wall: `extrude_sketch(up_to="next")` ends on the wall's shape and
  follows it, where no single depth fits; `up_to="@x,y,z"` ends on the face
  through that point instead, also where "next" fails because a side of the
  profile lies on a face. Change the person's dimensions with
  `set_dimension` (names from `read_sketch` or `list_dimensions`). Their
  planes work by name in `add_mirror` and `cut_profile_through_plane`.

### A working drawing

1. Save the part, then `new_drawing` (A3, first angle by default). It returns
   the view names; keep them.
2. `import_model_dimensions`, then `add_drawing_dimension` for what is missing.
   Point at edges with MODEL coordinates from `list_edges`, away from their ends.
3. `add_section_view` through holes and pockets, `add_detail_view` for small
   features. Leave room: `at_mm` is on the sheet, from its lower left.
4. Function first: `add_datum` on the locating face, `set_dimension_tolerance`
   with a fit on bearing seats and dowels, `add_geometric_tolerance` for hole
   positions, `add_surface_finish` on sealing and running faces.
5. `read_drawing` lists overlaps and dimensions that lost their edge.
   `save_drawing` to .png and look at it, then to .slddrw and .pdf.

The title block fills from the model's custom properties: `set_properties` on
the part. Write notes in Latin letters if the PDF loses lines (section 8).

### Sheet metal

`add_base_flange` with a closed outline (a plate) or an open line and
`width_mm` (a bent profile), then `add_edge_flange` on edges of the large face or
`add_sketched_bend` along a drawn line. Check the developed length by hand: a
90° bend takes pi/2 · (R + K·t). `flatten_sheet` measures the blank,
`export_flat_pattern` writes the DXF for the laser.

### A part from a 2D drawing

`import_dxf_sketch` one view (use `layers` to leave out dimensions, `origin_mm` to
lay its corner on the origin), `extrude_sketch` it, then import the other views
on their planes and `cut_sketch` what they show. Compare the volume and box with
the drawing's dimensions.

### Before a part or an assembly goes out

Through `more_tools` (group `design_checks`):

- `check_fasteners` first: it takes about a minute for some hundred screws.
- `check_assembly_order` one sub-assembly at a time (`inside`); the time grows
  with the pairs of parts. A stuck screw gives `screw_room_mm`: compare it with the
  screw and the short arm of the key before calling it a mistake.
- `check_machinability` on every part that is milled. Read a finding back on
  the part (`list_faces`, a screenshot): 3-axis from fixed sides is a strict view.
- `tolerance_stack` for the gaps that matter: bearing seats, axial play, dowels.
- `export_robot_model`: check `freedom` against a count by hand, and the names in
  `joints`, before trusting a simulation.

### Variants

`add_configuration` with its own dimensions and suppressed features keeps
sizes of one part in one file; `pack_and_go` freezes a whole assembly in a
folder before a large change.

## 5. 3D printing

- Leave a gap of about 0.2-0.4 mm between printed parts that slide together,
  more for ASA/ABS than for PLA. Print a small fit test of a critical interface
  before the whole part.
- Printed holes come out 0.1-0.2 mm small. A hole that a part is pushed through
  must pass the part's widest section, e.g. the diagonal of a flat blade (a
  6.35 x 0.81 mm spade tab needs more than 6.4 mm), not just its width.
- Heat-set inserts: follow the insert maker's hole size. For common M3 x 5.7 mm
  inserts that is about 4.0 mm, at least 0.5 mm deeper than the insert: the
  displaced plastic needs room, or it bulges at the mouth and the mating part no
  longer seats flat.
- Text prints best large and bold: as a rule of thumb at least 5 mm high, with
  strokes wider than the nozzle (0.4 mm), engraved 0.4-0.6 mm or embossed about
  1 mm. On a face that prints facing down, engrave rather than emboss.
- Before printing, `check_printability(up="+z", overhang_deg=45, min_wall_mm=0.8)`
  names the faces that need support for that build direction (worst lean,
  area, centre) and the walls thinner than the minimum (two nozzle widths is
  a common floor), with where they are thinnest. Try another `up` to find the
  orientation with the least overhang; the bed contact area tells how well it
  sticks.
- Export for slicing with `export(..., quality="fine")` as 3MF or STL. Both
  keep the model's own coordinates (`frame` in the result), so a mesh
  measures back where the part is; the slicer places it on the bed.

## 6. Reverse-engineering from a mesh (STL/3MF)

When a part must mate with something that only exists as a mesh, for example
a proven battery socket:

1. Slice the mesh with `slice_mesh` across the axis the parts slide along, at
   small steps, and note where the cross-section changes: those heights are
   your feature boundaries. For a slicer's 3MF, `frame='object'` gives the
   designer's modelling frame, `frame='build'` the print orientation.
2. Use the sections as polygon profiles; `slice_mesh` already drops only
   exactly collinear points. **Do not simplify them further**: mesh walls are
   rarely perfectly straight, so two sections of the same wall differ by a few
   micrometres. Profiles over 24 points are fixed rather than dimensioned.
3. **Build every section from one master**: take the master's points wherever a
   section shares its walls and keep the section's own points only where it
   really differs. Successive cuts along nearly (not exactly) coincident walls
   leave sliver faces, and the next cut then fails with `FeatureCut4 failed`.
4. Start each cut from the face it belongs to (give a point on it). Cut
   undercuts, such as latch recesses, from the floor of the narrower region
   above them.
5. Compare with `compare_with_mesh` at the same heights (`offset_mm` moves the
   mesh into your part's frame). Equal area with different extents means a
   shifted frame; a very different area means a misread feature, for example
   a solid wall where the reference is hollow; an unmatched loop is a pocket
   or hole only one of them has.

## 7. Large assemblies (hundreds to thousands of components)

Times below are from a 2033-component, 212-mate assembly on SOLIDWORKS 2021.

- Start with `list_components(boxes=False)`: names, state (resolved /
  lightweight / suppressed), hidden, placement, and every mate with its error,
  in about a second. Boxes cost several seconds more.
- `check_interference(components=[...])` filters the report to pairs inside
  the list; SolidWorks still checks the whole assembly (70 s), so it does not
  save time. Use `measure_distance` between the sub-assemblies you care about
  for a fast check.
- For anything no tool covers, use `run_python`. Keep what it builds in
  variables, which persist between calls, and reuse them. Walking all 2033
  components for names and transforms takes under 1 s. Examples:

  ```python
  # once: every component by its path, and where each one is
  asm = wrap(model, mod.IAssemblyDoc)
  comps = {c.Name2: c for c in (wrap(x, mod.IComponent2) for x in asm.GetComponents(False))}
  before = {n: list(c.Transform2.ArrayData)[:12] for n, c in comps.items()}
  sw.GetErrorMessages()  # empties SolidWorks' message list, so the next read holds only what follows
  ```
  ```python
  # after a change: which components moved (mm), and which mates fail
  model.EditRebuild3()
  moved = {n: round(max(abs(a - b) for a, b in zip(before[n][9:], list(c.Transform2.ArrayData)[9:12])) * 1000, 4)
           for n, c in comps.items() if c.Transform2 is not None}
  moved = {n: d for n, d in moved.items() if d > 1e-3}
  failing = [m.Name for m in session._mates() if m.GetErrorCode2()[0]]
  {"moved": moved, "failing": failing, "messages": sw.GetErrorMessages()}
  ```
  `sw.GetErrorMessages()` returns SolidWorks' own text, in the language of the
  installation, such as "This mate cannot be solved". The feature error codes
  (often 51) say much less. It returns every message since it was last read,
  from all open documents, and empties the list. So read it once before the
  change and once after the rebuild.
- Rebuild with `model.EditRebuild3()` (0.7 s), not `ForceRebuild3(False)`
  (20 s). The forced rebuild remakes every part of every component. Use it only
  when you have to.
- Components inside a sub-assembly: change them in the sub-assembly's own
  document (`sw.ActivateDoc3(title, False, 0, 0)`, select its component,
  `Extension.DeleteSelection2(0)`). Save only that document with
  `Save3(1, 0, 0)`, so that the hundreds of documents marked as changed by
  resolving lightweight components are not all written back.
- A dialog that SolidWorks raises halfway (a rebuild prompt, read-only or view
  mode, a performance notice) makes the call fail within seconds, naming it.
  Answer it with `answer_dialog`; the held call then finishes. A document
  opened read-only or as "view only" (its title ends in "[View Only]", or the
  same in the installation's language)
  cannot be closed through the API: ask the user to close it.

## 8. Limits and housekeeping

- Not available: importing meshes as bodies (slice them instead), sketches on
  arbitrary planes (a person's planes work in `add_mirror` and
  `cut_profile_through_plane`), free arcs inside polygon profiles (round corners with
  `corner_radii_mm`; other curves need revolves, splines, slots or holes).
- SolidWorks 2021 SP4.1 left out of PDF and PNG drawings all that is drawn
  after the first Korean, Japanese or Chinese note, with every font tried;
  .dxf and .slddrw were whole. `save_drawing` warns when a sheet has such notes.
- SolidWorks' heap grows over long sessions and is not given back. When the
  system's commit charge runs out, SolidWorks stops with "Windows resources
  are very low" (measured at such a warning: 34 GB committed by SolidWorks,
  2.6 GB of 49.8 GB left, GDI and USER objects near 2,000 of 10,000; closing
  documents freed 0.1-0.2 GB). `get_status` shows `memory`, and every result carries
  `memory_warning` before that point. When nothing is unsaved and SolidWorks
  holds the memory, the server restarts SolidWorks by itself after that tool
  call (the result carries `auto_restart`; at most once in 10 minutes;
  SOLIDWORKS_MCP_AUTO_RESTART=0 turns it off). Otherwise save your work and call
  `restart_solidworks`: it quits, starts SolidWorks again and reopens the
  documents that were open in windows. Measured 2026-12-18 on a 171-document
  assembly: opening it grew the commit 0.78 GB, closing gave back 0.35-0.43 GB,
  and each open/close cycle left about 0.09 GB (a small part 0.02 GB, a new
  part 0.04 GB); memory freed inside SolidWorks is reused, not returned. Never quit SolidWorks any other way
  during a run: the COM connection breaks and every later call fails.
- Close documents you no longer need; saving over a file that is still open in
  SolidWorks fails. With no current document, `close_part` refuses: make the
  one to close current with `activate_document` first (closing does not save).
- Tools failing in ways this guide does not explain? Ask the user to run
  `uvx solidworks-mcp --selftest` with SolidWorks open: it shows which tool
  areas work on their installation and ends with where to report it.

## 9. SOLIDWORKS Simulation

Use `get_simulation_status()` to load the installed add-in and check that
CosmosWorks is available. A successful connection does not establish solver
authorization. `run_static_study` works on the current saved part, with one
or several solid bodies (`body_materials` per body; touching bodies are
bonded unless they are bolted). It saves a new analysis copy under `output_dir/study_name`, keeps each
mesh in a separate linear static study and returns to the source. Choose a
new name for each run. Existing result directories are protected.

Example arguments for a saved 80 × 20 × 10 mm box extending from the origin:

```json
{
  "study_name": "Beam", "output_dir": "C:/temp/fea",
  "material": "6061-T6 (SS)", "fixed_faces": ["-x"],
  "loads": [{"faces": ["+x"], "point_mm": [80, 10, 5],
             "force_n": [0, 0, -100], "torque_nm": [1, 0, 0]}],
  "mesh_sizes_mm": [4, 2], "tolerance_ratio": 0.05
}
```

- Use part coordinates throughout. A face selector can be a direction
  (`+z`, `-x:inner`), a `list_faces` index (`#5`), a point `[x,y,z]` in mm
  on a planar or curved face, or `{"face":"+x","point_mm":[80,10,5]}`.
  Avoid edges. Inspect the resolved faces returned in `selection`.
- Each load is one distributed coupling. Its `point_mm` is the application
  point in the global part frame. The vectors are total force (N) and moment
  (N·m) about that point across all selected faces. Combine contributions
  on the same faces. A load at an offset introduces a moment. Verify the
  load path and the meaning of the fully fixed support for each case.
- Supply a library name and optionally a `.sldmat` path in `database`.
  The default minimum factor of safety uses library yield and the von Mises
  criterion. `yield_limit_mpa` passes a project-specific strength directly
  to Simulation's detailed factor-of-safety method. The library stays intact.
- Supply decreasing mesh sizes in mm. The tolerance equals size times
  `tolerance_ratio`. Read `summary.json`, `summary.csv` and the stress and
  displacement PNGs for each mesh. Changes are relative to the finer value.
  Check singularities and local convergence before drawing conclusions.
- Long add-in, mesh, solve and plot calls can return `pending=true`.
  Collect the original call with `answer_dialog(wait_s=60)` until
  `held_call_result` or an error arrives. Use `list_dialogs` for a modal.
  If a mesh fails, previous saved studies remain available. Review the
  stage, error text and solver log before choosing a new name for a retry.

### Multi-body parts and bolts

- `list_faces` and `'#k'` count faces over all bodies sorted by body name.
  SolidWorks' own body order flipped between two SaveAs copies of one part,
  so indices taken from it selected other faces; the name order does not.
- Bolted bodies: `contact="no_penetration"` and `bolts=[{"head_hole": "#268",
  "thread": "#122", "preload_n": 9000, "head_diameter_mm": 9.5,
  "shank_diameter_mm": 6}]` (a screw: clearance hole in one body, coaxial
  tapped hole in the other; the head sits on the hole end away from the
  thread). Planar faces of the two bodies that lie on each other get a local
  no-penetration contact; without it the solver stops ("contact is not
  defined for the bolt connector").
- Without `bolt_friction` that contact is frictionless and the preload
  carries no shear: on a 6-bolt titanium bar on an aluminium frame, 0 N and
  9 kN preload gave the same 5.5 mm, mu = 0.2 gave 1.8 mm (bonded 1.7 mm).
- Head imprints must not overlap: 10 mm heads on a 10 mm pitch stopped the
  solver ("source surface is not defined for the bolt connector").
- Each mesh reports the connector forces of every bolt as Simulation gives
  them: 16 values, read as shear (x, y, z, magnitude), axial, bending moment
  and torque in the same layout, SI.
- Solver time on a 400,000-DOF mesh: 6 s bonded (FFEPlus), 156 s bolted
  frictionless (Simulation chose Intel direct sparse), 6.3 min with friction
  (FFEPlus, 29 contact iterations of about 12 s each). `solver="ffeplus"` gave
  the same 6.3 min there: the contact iterations, not the solver, take the
  time. `solver` takes "auto", "ffeplus", "direct_sparse" or "intel".
- `mesh_controls=[{"faces": ["#122", "#121"], "size_mm": [2, 1], "ratio": 1.5}]`
  refines only near those faces (one size, or one per mesh_sizes_mm entry;
  never coarser than the global size). Check a hot spot's convergence this
  way instead of refining the whole part: on the bonded bar and frame,
  global 4 / 3.5 mm with 2 / 1 mm at six tapped holes gave 89,411 and
  134,147 elements instead of 253,336 at a global 2.5 mm.

### Speed

Measured 2026-12-21 on a 133,000-node bonded study (4 mm mesh), each call's
`timing` and each mesh's `timing` report the stages:
- A call that must restart SolidWorks spends ~26 s restarting and ~55 s
  loading the Simulation add-in. The analysis document is now kept in
  %TEMP%\solidworks_mcp_sim\_workspace and reused while the same SolidWorks
  runs and the source file is unchanged: no restart, no add-in load (146 s
  -> 61 s for the same study, same results). A copy with the results is
  still saved in each study folder (`analysis_part`).
- Several parts: `combine_parts` them 100-200 mm apart into one file and solve
  one study, each body with its own fixture and loads (`mesh_controls` for the
  small ones). Six parts gave the same stresses as one study each, with one
  restart instead of five. The ~50 s add-in load is SolidWorks waiting with
  no CPU use, connected to its licence server; it cannot be hurried here.
- The reaction check returns nine values for every node: 24 s at 130,000
  nodes, 529 s at 640,000. `check_reaction="auto"` (default) checks the first
  mesh up to 60,000 nodes. In any case each load's faces must carry stress.
- Reading stresses costs per call, not per face: 215 faces in groups of 25
  took 17 s, one by one 85 s. `plots="none"` saves ~40 s on a big model.
  With these three the 640,000-node study went from 871 s to 161 s (the
  latter also reusing the analysis document), same results.
- Solving took 12-15 s; meshing 4-5 s; plots ~6 s. With contact, the contact
  iterations dominate: use a coarser global mesh with `mesh_controls`.

### Where the peak is

Each study reports `stress_peak_face` and each body `peak_face`: the faces
(#k, list_faces order) whose nodes include the peak node. A fixture, load or
bonded/contact face there means a singular edge: its peak grows as that face
is refined (bar on the frame: 228 MPa at 4 mm, 263 at 3 mm, 308 at 2.5 mm)
and is not a stress to judge the part by. Refine the faces of real stress
raisers (fillets, holes, notches) with `mesh_controls`, keep the global
mesh coarse, and judge joints by bolt forces and bearing stress instead.

### Judging the member, not the joint edge

`member_stress` leaves out nodes on fixed, loaded and bolted faces and on
faces where two bodies touch, and gives per body the peak, the 99.9 % and
99 % surface stress and a face that holds the peak. Elements next to such a
face still carry part of the singularity, so look at `peak_face` and at the
99.9 % value too, and compare designs at one mesh size.

A bolted group: `combine_parts` (parts at their assembly transforms) then
`find_contact_faces` with the neighbours, then `run_static_study` with the
faces it names and `body_materials` for every body.

### Implementation notes

The following observations were made on Simulation 2021 (an education
licence), checked against beam theory. The static tool uses distributed
remote loads with component readback, avoiding the AddForce3 issue below.

- Load the add-in once: `sw.LoadAddIn(r"...\SOLIDWORKS\Simulation\cosworks.dll")`
  (the first load takes minutes), then `sw.GetAddInObject("SldWorks.Simulation").CosmosWorks`.
- The makepy wrapper of the Simulation type library
  (`{CE2939B1-605B-469F-A2E3-181C31CF4539}`) can be out of step with the
  installed add-in: properties read through it return the values of other
  properties (a mesh's `Quality` gave its element size, `ElementCount` 0 on a
  meshed study). Read and set properties by name instead:
  `i = ob.GetIDsOfNames("Value"); ob.Invoke(i, 0, pythoncom.DISPATCH_PROPERTYPUT, False, 1.1e6)`.
  Methods with out-parameters (`CreateNewStudy3`, `GetComponentAt`, ...) work
  on a late-bound object when the out-parameter is passed as
  `VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)`.
- `AddRestraint` and `AddPressure` work through the wrapper with the faces as a
  plain Python list. `AddForce3` returns no error but makes a force of zero:
  the solver then stops on "No load applied". Load a small pad face with a
  pressure (force / pad area) instead, set its `Value` between
  `PressureBeginEdit` and `PressureEndEdit`, and read it back.
- The first `CreateMesh` of a session can raise an "education version" notice;
  answer it with `answer_dialog`. Check the mesh (`ElementCount` read by name)
  before `RunAnalysis`: an analysis started without a mesh or a load does not
  return.
- The solver runs in `STAR.exe`. Its messages ("No load applied to the
  problem", ...) are message boxes of that process, not of SolidWorks:
  `list_dialogs` lists them with `process`, and `answer_dialog` presses their
  buttons. Its log is `<part>-<study>.OUT` next to the part.
- Results: `GetMinMaxStress(9, 0, 1, None, 3, err)` gives von Mises in N/mm^2,
  `GetMinMaxDisplacement(3, 1, None, 0, err)` the resultant displacement in mm,
  each as [node, min, node, max]. A fixed face gives a stress peak at its edge;
  compare the nominal section stress with a hand calculation.

