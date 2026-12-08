"""Phase 3a slice 1 - QGIS editing project for Kaurna (local only, gitignored output).

Builds gis/plans/kaurna/K_edit.qgz with PyQGIS (run with the Python of a QGIS install):

    "C:\\Program Files\\QGIS 4.4.0\\bin\\python-qgis.bat" scripts\\plans\\kaurna_qgis.py

One group per level (L02 / L03 / L04): the editing background K_L0n_bg.tif, rooms (filtered to the level,
transparent fill by area match ok / over / under / split, label "room_id area / printed"), walls, doors and the
K_edits.gpkg layers of the level (split_lines, door_points; L02 also outdoor_lines and the K_access.gpkg ramps /
step flights). Snapping on walls and split_lines: vertex and segment, 10 px. EPSG:7854, relative paths.
Reads K_plan.gpkg, K_edits.gpkg, K_access.gpkg and the backgrounds; writes only K_edit.qgz (rewritten each run).
"""
from pathlib import Path

from qgis.core import (Qgis, QgsApplication, QgsCategorizedSymbolRenderer, QgsCoordinateReferenceSystem,
                       QgsFillSymbol, QgsLineSymbol, QgsMarkerSymbol, QgsPalLayerSettings, QgsProject, QgsRasterLayer,
                       QgsRendererCategory, QgsSnappingConfig, QgsTextFormat, QgsTextBufferSettings,
                       QgsVectorLayer, QgsVectorLayerSimpleLabeling)
from qgis.PyQt.QtGui import QColor

DIR = Path(__file__).resolve().parents[2] / "gis" / "plans" / "kaurna"
PLAN, EDITS, ACCESS = DIR / "K_plan.gpkg", DIR / "K_edits.gpkg", DIR / "K_access.gpkg"
OUT = DIR / "K_edit.qgz"
LEVELS = (2, 3, 4)
MATCH = {"ok": "#2e7d32", "over": "#c62828", "under": "#1565c0", "split": "#ef6c00", "": "#9e9e9e"}
ROOM_LABEL = ("\"room_id\" || '  ' || coalesce(to_string(round(\"area_m2\", 1)), '') || ' / ' "
              "|| coalesce(to_string(\"printed_m2\"), '-')")


def vlayer(path, layer, name, subset=None):
    # opened read-only here, so building the project never writes to the GeoPackages (K_edits.gpkg is the
    # user's); forceReadOnly is not stored in the project: QGIS opens the layers editable
    opts = QgsVectorLayer.LayerOptions(QgsProject.instance().transformContext())
    opts.forceReadOnly = True
    lyr = QgsVectorLayer(f"{path}|layername={layer}", name, "ogr", opts)
    if not lyr.isValid():
        raise SystemExit(f"cannot open {path.name}|{layer}")
    if subset:
        lyr.setSubsetString(subset)
    return lyr


def rooms_style(lyr):
    cats = []
    for value, colour in MATCH.items():
        c = QColor(colour)
        fill = QColor(c)
        fill.setAlpha(60)
        sym = QgsFillSymbol.createSimple({"color": fill.name(QColor.NameFormat.HexArgb), "outline_color": colour,
                                          "outline_width": "0.4"})
        cats.append(QgsRendererCategory(value if value else None, sym, value or "no printed area"))
    lyr.setRenderer(QgsCategorizedSymbolRenderer("match", cats))
    pal = QgsPalLayerSettings()
    pal.fieldName = ROOM_LABEL
    pal.isExpression = True
    fmt = QgsTextFormat()
    fmt.setSize(8)
    fmt.setColor(QColor("#202020"))
    buf = QgsTextBufferSettings()
    buf.setEnabled(True)
    buf.setSize(0.8)
    buf.setColor(QColor("white"))
    fmt.setBuffer(buf)
    pal.setFormat(fmt)
    lyr.setLabeling(QgsVectorLayerSimpleLabeling(pal))
    lyr.setLabelsEnabled(True)


def line_style(lyr, colour, width):
    lyr.renderer().setSymbol(QgsLineSymbol.createSimple({"line_color": colour, "line_width": str(width)}))


def point_style(lyr, colour, size):
    lyr.renderer().setSymbol(QgsMarkerSymbol.createSimple({"color": colour, "size": str(size), "outline_color": "white"}))


def main():
    qgs = QgsApplication([], False)
    qgs.initQgis()
    prj = QgsProject.instance()
    prj.setCrs(QgsCoordinateReferenceSystem("EPSG:7854"))
    prj.setFileName(str(OUT))
    prj.writeEntryBool("Paths", "/Absolute", False)  # relative paths: the folder can move
    root = prj.layerTreeRoot()
    snap = prj.snappingConfig()
    snap.setEnabled(True)
    snap.setMode(Qgis.SnappingMode.AdvancedConfiguration)
    snap_types = Qgis.SnappingTypes(Qgis.SnappingType.Vertex | Qgis.SnappingType.Segment)
    for L in reversed(LEVELS):  # L02 on top of the layer tree
        g = root.insertGroup(0, f"L{L:02d}")
        sub = f"\"level\" = {L}"
        layers = []
        if L == 2 and ACCESS.exists():
            ramps = vlayer(ACCESS, "ramps", "L02 ramps (K_access)")
            line_style(ramps, "#7b1fa2", 0.8)
            flights = vlayer(ACCESS, "step_flights", "L02 step flights (K_access)")
            line_style(flights, "#e08a00", 0.8)
            layers += [ramps, flights]
        if L == 2:
            ol = vlayer(EDITS, "outdoor_lines", "L02 outdoor_lines (K_edits)")
            line_style(ol, "#2e7d32", 0.8)
            layers.append(ol)
        dp = vlayer(EDITS, "door_points", f"L{L:02d} door_points (K_edits)", sub)
        point_style(dp, "#d81b60", 3)
        sl = vlayer(EDITS, "split_lines", f"L{L:02d} split_lines (K_edits)", sub)
        line_style(sl, "#d81b60", 0.7)
        doors = vlayer(PLAN, "doors", f"L{L:02d} doors", sub)
        point_style(doors, "#6d4c41", 1.6)
        rooms = vlayer(PLAN, "rooms", f"L{L:02d} rooms (match)", sub)
        rooms_style(rooms)
        walls = vlayer(PLAN, "walls", f"L{L:02d} walls", sub)
        walls.renderer().setSymbol(QgsFillSymbol.createSimple({"color": "#99404040", "outline_style": "no"}))
        bg = QgsRasterLayer(str(DIR / f"K_L{L:02d}_bg.tif"), f"L{L:02d} background")
        layers += [dp, sl, doors, rooms, walls, bg]
        for lyr in layers:
            prj.addMapLayer(lyr, False)
            g.addLayer(lyr)
        for lyr in (walls, sl):
            snap.setIndividualLayerSettings(lyr, QgsSnappingConfig.IndividualLayerSettings(
                True, snap_types, 10, Qgis.MapToolUnit.Pixels))
        if L != LEVELS[0]:
            root.findGroup(f"L{L:02d}").setItemVisibilityChecked(False)  # one level visible at a time
    prj.setSnappingConfig(snap)
    prj.setTopologicalEditing(False)
    if not prj.write(str(OUT)):
        raise SystemExit(f"could not write {OUT}")
    print(f"wrote {OUT} ({len(prj.mapLayers())} layers)")
    qgs.exitQgis()


if __name__ == "__main__":
    main()
