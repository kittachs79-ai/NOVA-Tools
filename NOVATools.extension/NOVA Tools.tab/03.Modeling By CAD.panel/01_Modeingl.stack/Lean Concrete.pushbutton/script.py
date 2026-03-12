# -*- coding: utf-8 -*-
__title__ = "Auto Lean"
__author__ = "NOVA Tools"
"""Auto Lean — Generate Lean Concrete & Sand Bedding under foundations.
Native Floor.Create approach with explicit NOVA FloorTypes and
CompoundStructure thickness override from UI inputs.
Auto-clears previous NOVA elements before generating new ones.
Always processes ALL foundations in the active view.
"""

# ==============================================================================
# Imports
# ==============================================================================
import os
import traceback

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script

import System
from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    XYZ, ElementId,
    Transaction,
    BuiltInCategory, BuiltInParameter,
    CurveLoop, Line,
    Floor, FloorType,
    ElementTransformUtils,
    FilteredElementCollector,
    OverrideGraphicSettings, FillPatternElement, Color,
    FailureProcessingResult,
)

# ==============================================================================
# Context
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc

LEAN_TYPE_NAME = "NOVA_Lean Concrete"
SAND_TYPE_NAME = "NOVA_Sand Bedding"

LEAN_FLOOR_NAME = "NOVA Lean Concrete"
SAND_FLOOR_NAME = "NOVA Sand Bedding"

LEAN_COLOR = Color(192, 192, 192)
SAND_COLOR = Color(235, 195, 100)

PILE_KEYWORDS = ["pile", u"\u0e40\u0e2a\u0e32\u0e40\u0e02\u0e47\u0e21", "spun", "pipe"]


# ==============================================================================
# IFailuresPreprocessor
# ==============================================================================
class WarningSwallower(DB.IFailuresPreprocessor):
    def PreprocessFailures(self, failuresAccessor):
        try:
            for f in failuresAccessor.GetFailureMessages():
                try:
                    failuresAccessor.DeleteWarning(f)
                except Exception:
                    try:
                        failuresAccessor.ResolveFailure(f)
                    except Exception:
                        pass
        except Exception:
            pass
        return FailureProcessingResult.Continue


# ==============================================================================
# Pile Exclusion
# ==============================================================================
def _is_pile(element):
    try:
        names = []
        try:
            names.append(element.Symbol.Family.Name.lower())
        except Exception:
            pass
        try:
            names.append(element.Name.lower())
        except Exception:
            pass
        for n in names:
            for kw in PILE_KEYWORDS:
                if kw in n:
                    return True
    except Exception:
        pass
    return False


# ==============================================================================
# Collect foundation IDs in view (excluding piles)
# ==============================================================================
def collect_all_ids_in_view():
    ids = []
    try:
        elems = FilteredElementCollector(doc, doc.ActiveView.Id) \
            .OfCategory(BuiltInCategory.OST_StructuralFoundation) \
            .WhereElementIsNotElementType() \
            .ToElements()
        for e in elems:
            if not _is_pile(e):
                ids.append(e.Id)
    except Exception:
        pass
    return ids


# ==============================================================================
# Auto-Clear: delete ALL existing NOVA Lean/Sand Floor elements
# ==============================================================================
def auto_clear_nova_elements():
    """Delete all Floor elements tagged with NOVA names via Comments."""
    ids_to_delete = set()
    try:
        for fl in FilteredElementCollector(doc).OfClass(Floor):
            try:
                p = fl.LookupParameter("Comments")
                if p and p.AsString() in (LEAN_FLOOR_NAME, SAND_FLOOR_NAME):
                    ids_to_delete.add(fl.Id)
            except Exception:
                pass
    except Exception:
        pass

    deleted = 0
    for eid in ids_to_delete:
        try:
            doc.Delete(eid)
            deleted += 1
        except Exception:
            pass
    return deleted


# ==============================================================================
# Color Override
# ==============================================================================
def _apply_color(view, eid, color):
    try:
        ogs = OverrideGraphicSettings()
        ogs.SetSurfaceForegroundPatternColor(color)
        ogs.SetSurfaceBackgroundPatternColor(color)
        ogs.SetProjectionLineColor(color)
        ogs.SetCutForegroundPatternColor(color)
        ogs.SetCutBackgroundPatternColor(color)
        try:
            for fp in FilteredElementCollector(doc).OfClass(FillPatternElement):
                pat = fp.GetFillPattern()
                if pat and pat.IsSolidFill:
                    ogs.SetSurfaceForegroundPatternId(fp.Id)
                    ogs.SetSurfaceBackgroundPatternId(fp.Id)
                    ogs.SetCutForegroundPatternId(fp.Id)
                    ogs.SetCutBackgroundPatternId(fp.Id)
                    break
        except Exception:
            pass
        view.SetElementOverrides(eid, ogs)
    except Exception:
        pass


# ==============================================================================
# Get foundation's Level
# ==============================================================================
def _get_foundation_level(fnd):
    """Get the Level element associated with a foundation."""
    try:
        level_id = fnd.LevelId
        if level_id and level_id != ElementId.InvalidElementId:
            return doc.GetElement(level_id)
    except Exception:
        pass
    try:
        p = fnd.get_Parameter(BuiltInParameter.FAMILY_LEVEL_PARAM)
        if p:
            level_id = p.AsElementId()
            if level_id and level_id != ElementId.InvalidElementId:
                return doc.GetElement(level_id)
    except Exception:
        pass
    try:
        p = fnd.get_Parameter(BuiltInParameter.SCHEDULE_LEVEL_PARAM)
        if p:
            level_id = p.AsElementId()
            if level_id and level_id != ElementId.InvalidElementId:
                return doc.GetElement(level_id)
    except Exception:
        pass
    return None


# ==============================================================================
# Get or Create NOVA FloorTypes with CompoundStructure thickness override
# ==============================================================================
def _get_or_create_nova_floor_type(type_name, thickness_ft):
    """Find FloorType by exact name, or duplicate from a default.
    Then override its CompoundStructure core layer to match thickness_ft.

    Args:
        type_name:     Exact target name, e.g. 'NOVA_Lean Concrete'
        thickness_ft:  Desired thickness in feet

    Returns:
        FloorType element or None
    """
    target = None
    fallback = None

    # --- Search for existing type by exact name ---
    for ft in FilteredElementCollector(doc).OfClass(FloorType):
        try:
            name = ft.get_Parameter(BuiltInParameter.ALL_MODEL_TYPE_NAME) \
                     .AsString()
        except Exception:
            try:
                name = ft.Name
            except Exception:
                continue

        if name == type_name:
            target = ft
            break

        # Keep track of any valid FloorType as fallback for duplication
        if fallback is None:
            fallback = ft

    # --- Duplicate from fallback if not found ---
    if target is None:
        if fallback is None:
            return None
        try:
            target = fallback.Duplicate(type_name)
        except Exception:
            return None

    # --- Override CompoundStructure thickness ---
    try:
        cs = target.GetCompoundStructure()
        if cs is not None:
            # Set the first (core) layer width to the user's thickness
            cs.SetLayerWidth(0, thickness_ft)
            target.SetCompoundStructure(cs)
    except Exception:
        pass

    return target


# ==============================================================================
# Create native Floor slab with post-creation Z-offset
# ==============================================================================
def _create_floor_slab(bbox, offset_ft, floor_type, level,
                       z_offset_from_level, slab_name):
    """Create a native Floor element using Floor.Create.

    MEMORY-SAFE APPROACH:
      1. CurveLoop at Z = level.Elevation (strictly on the level plane)
      2. Floor.Create with the NOVA FloorType and the foundation's level
      3. Post-creation offset via FLOOR_HEIGHTABOVELEVEL_PARAM

    Returns (ElementId, error_string) — error is None on success.
    """
    try:
        # --- Calculate corners with offset ---
        x_min = bbox.Min.X - offset_ft
        y_min = bbox.Min.Y - offset_ft
        x_max = bbox.Max.X + offset_ft
        y_max = bbox.Max.Y + offset_ft

        dx = x_max - x_min
        dy = y_max - y_min
        if dx < 0.01 or dy < 0.01:
            return None, "Degenerate bbox ({:.3f}x{:.3f})".format(dx, dy)

        # --- STRICT: All Z-coordinates at level elevation ---
        level_z = level.Elevation

        pt1 = XYZ(x_min, y_min, level_z)
        pt2 = XYZ(x_max, y_min, level_z)
        pt3 = XYZ(x_max, y_max, level_z)
        pt4 = XYZ(x_min, y_max, level_z)

        loop = CurveLoop()
        loop.Append(Line.CreateBound(pt1, pt2))
        loop.Append(Line.CreateBound(pt2, pt3))
        loop.Append(Line.CreateBound(pt3, pt4))
        loop.Append(Line.CreateBound(pt4, pt1))

        # --- .NET IList<CurveLoop> ---
        profile = List[CurveLoop]()
        profile.Add(loop)

        # --- Floor.Create (native element) ---
        new_floor = Floor.Create(doc, profile, floor_type.Id, level.Id)

        # --- Tag with NOVA name via Comments parameter ---
        try:
            p = new_floor.LookupParameter("Comments")
            if p:
                p.Set(slab_name)
        except Exception:
            pass

        # --- Post-creation Z-offset ---
        try:
            offset_param = new_floor.get_Parameter(
                BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM
            )
            if offset_param:
                offset_param.Set(z_offset_from_level)
        except Exception:
            pass

        return new_floor.Id, None

    except Exception as ex:
        return None, str(ex)


# ==============================================================================
# Main Generate
# ==============================================================================
def generate(fnd_ids, offset_cm, lean_cm, sand_cm,
             do_lean, do_sand, do_color):
    """Generate native Floor lean/sand slabs under each foundation.

    STRICT UNIT CONVERSION:
      thickness_ft = float(cm_value) / 30.48

    FLOORTYPE:
      Uses explicit NOVA_Lean Concrete / NOVA_Sand Bedding types.
      CompoundStructure core layer updated to match UI thickness.

    Z-PLACEMENT (post-creation offset from Level):
      foundation_bottom = bbox.Min.Z
      level_z           = level.Elevation
      Lean  offset = foundation_bottom - level_z
      Sand  offset = foundation_bottom - level_z - lean_ft
    """
    offset_ft = float(offset_cm) / 30.48
    lean_ft   = float(lean_cm) / 30.48
    sand_ft   = float(sand_cm) / 30.48

    view = doc.ActiveView

    # --- Get or create NOVA FloorTypes with correct thickness ---
    lean_type = None
    sand_type = None

    if do_lean and lean_ft > 0.0001:
        lean_type = _get_or_create_nova_floor_type(LEAN_TYPE_NAME, lean_ft)
        if lean_type is None:
            return 0, len(fnd_ids), [], [], [
                ("ALL", "Cannot find or create FloorType '{}'".format(LEAN_TYPE_NAME))
            ]

    if do_sand and sand_ft > 0.0001:
        sand_type = _get_or_create_nova_floor_type(SAND_TYPE_NAME, sand_ft)
        if sand_type is None:
            return 0, len(fnd_ids), [], [], [
                ("ALL", "Cannot find or create FloorType '{}'".format(SAND_TYPE_NAME))
            ]

    # Regenerate after type modifications
    doc.Regenerate()

    ok   = 0
    fail = 0
    lean_ids = []
    sand_ids = []
    error_details = []

    for idx, eid in enumerate(fnd_ids):
        try:
            fnd = doc.GetElement(eid)
            if fnd is None:
                fail += 1
                error_details.append(("#{} id={}".format(idx, str(eid)),
                                      "Element not found"))
                continue

            bbox = fnd.get_BoundingBox(None)
            if bbox is None:
                fail += 1
                error_details.append(("#{} {}".format(idx, fnd.Name),
                                      "No BoundingBox"))
                continue

            # Get the foundation's level
            level = _get_foundation_level(fnd)
            if level is None:
                fail += 1
                error_details.append(("#{} {}".format(idx, fnd.Name),
                                      "No Level found"))
                continue

            foundation_bottom = bbox.Min.Z
            level_z = level.Elevation
            fnd_name = "#{} {}".format(idx, fnd.Name)
            made = False

            # --- Lean Concrete ---
            # Top of lean = foundation bottom
            # Offset from level = foundation_bottom - level_z
            if do_lean and lean_type is not None and lean_ft > 0.0001:
                lean_z_offset = foundation_bottom - level_z
                eid_result, err = _create_floor_slab(
                    bbox, offset_ft, lean_type, level,
                    lean_z_offset, LEAN_FLOOR_NAME
                )
                if eid_result is not None:
                    lean_ids.append(eid_result)
                    made = True
                elif err:
                    error_details.append((fnd_name + " [Lean]", err))

            # --- Sand Bedding ---
            # Top of sand = foundation bottom - lean thickness
            # Offset from level = foundation_bottom - level_z - lean_ft
            if do_sand and sand_type is not None and sand_ft > 0.0001:
                sand_z_offset = foundation_bottom - level_z - (lean_ft if do_lean else 0.0)
                eid_result, err = _create_floor_slab(
                    bbox, offset_ft, sand_type, level,
                    sand_z_offset, SAND_FLOOR_NAME
                )
                if eid_result is not None:
                    sand_ids.append(eid_result)
                    made = True
                elif err:
                    error_details.append((fnd_name + " [Sand]", err))

            if made:
                ok += 1
            else:
                fail += 1

        except Exception as ex:
            fail += 1
            error_details.append(
                ("#{} id={}".format(idx, str(eid)),
                 "Outer: {}".format(str(ex)))
            )

    # Color overrides
    if do_color:
        for eid in lean_ids:
            _apply_color(view, eid, LEAN_COLOR)
        for eid in sand_ids:
            _apply_color(view, eid, SAND_COLOR)

    return ok, fail, lean_ids, sand_ids, error_details


# ==============================================================================
# WPF Window
# ==============================================================================
class AutoLeanWindow(forms.WPFWindow):

    def __init__(self):
        forms.WPFWindow.__init__(
            self, os.path.join(os.path.dirname(__file__), "ui.xaml")
        )
        self._load_icon()

    def _load_icon(self):
        """Set window title bar icon programmatically."""
        try:
            icon_path = os.path.join(os.path.dirname(__file__), "nova_icon.png.png")
            if os.path.exists(icon_path):
                uri = System.Uri(icon_path, System.UriKind.Absolute)
                bmp = System.Windows.Media.Imaging.BitmapImage(uri)
                self.Icon = bmp
        except Exception:
            pass

    def _float(self, text, default):
        try:
            v = float(text.strip())
            return v if v > 0 else default
        except (ValueError, AttributeError):
            return default

    def _show_stats(self, processed=0, lean=0, sand=0, cleared=0, status=""):
        """Populate the 4-column stats grid and show the panel."""
        self.txt_stat_processed.Text = str(processed)
        self.txt_stat_lean.Text = str(lean)
        self.txt_stat_sand.Text = str(sand)
        self.txt_stat_cleared.Text = str(cleared)
        self.txt_summary.Text = status
        self.pnl_summary.Visibility = System.Windows.Visibility.Visible

    def _show_summary(self, txt):
        """Show summary panel with only a status message (stats zeroed)."""
        self._show_stats(status=txt)

    def _hide_summary(self):
        self.pnl_summary.Visibility = System.Windows.Visibility.Collapsed

    # --- Apply ---
    def btn_apply_click(self, sender, e):
        self._hide_summary()

        offset = self._float(self.txt_offset.Text, 15.0)
        lean   = self._float(self.txt_lean_thickness.Text, 5.0)
        sand   = self._float(self.txt_sand_thickness.Text, 10.0)

        do_lean  = (self.chk_lean.IsChecked == True)
        do_sand  = (self.chk_sand.IsChecked == True)
        do_color = (self.chk_color.IsChecked == True)

        if not do_lean and not do_sand:
            self._show_summary(u"\u26a0  Select at least one layer.")
            return

        # Collect foundation IDs BEFORE starting the transaction
        fnd_ids = collect_all_ids_in_view()

        if not fnd_ids:
            self._show_summary(
                u"\u26a0  No foundations found in the active view."
            )
            return

        # --- Transaction ---
        t = Transaction(doc, "NOVA Auto Lean")
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(WarningSwallower())
        opts.SetClearAfterRollback(True)
        t.SetFailureHandlingOptions(opts)
        t.Start()

        try:
            # STEP 1: Auto-clear old NOVA elements
            cleared = auto_clear_nova_elements()

            # STEP 2: Regenerate so all IDs are clean
            doc.Regenerate()

            # STEP 3: Generate new elements
            ok, fail, lids, sids, errors = generate(
                fnd_ids, offset, lean, sand,
                do_lean, do_sand, do_color
            )

            # STEP 4: Final regenerate + commit
            doc.Regenerate()
            t.Commit()

            # Build status line — clean grouped summary
            status = ""
            if fail > 0:
                err_groups = {}
                for _name, errmsg in errors:
                    key = errmsg.strip()
                    err_groups[key] = err_groups.get(key, 0) + 1
                detail_parts = []
                for msg, cnt in err_groups.items():
                    detail_parts.append(u"{} {}".format(cnt, msg.lower()))
                status = u"\u26a0 {} skipped  \u00b7  {}".format(
                    fail, "  \u00b7  ".join(detail_parts)
                )
            else:
                status = u"\u2713 All foundations processed successfully"

            self._show_stats(
                processed=ok,
                lean=len(lids),
                sand=len(sids),
                cleared=cleared,
                status=status
            )

        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            self._show_summary(
                u"\u2717  Error: {}".format(str(ex))
            )

    # --- Reset: delete NOVA elements + reset UI ---
    def btn_reset_click(self, sender, e):
        self._hide_summary()

        t = Transaction(doc, "Reset NOVA Lean/Sand")
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(WarningSwallower())
        opts.SetClearAfterRollback(True)
        t.SetFailureHandlingOptions(opts)
        t.Start()

        try:
            deleted = auto_clear_nova_elements()
            doc.Regenerate()
            t.Commit()

            self.txt_offset.Text = "15"
            self.txt_lean_thickness.Text = "5"
            self.txt_sand_thickness.Text = "10"
            self.chk_lean.IsChecked = True
            self.chk_sand.IsChecked = True
            self.chk_color.IsChecked = True

            if deleted > 0:
                self._show_stats(
                    cleared=deleted,
                    status=u"\u2713 Deleted {} element(s). UI reset.".format(deleted)
                )
            else:
                self._show_stats(
                    status=u"\u2713 No NOVA elements found. UI reset."
                )

        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            self._show_summary(
                u"\u2717  Reset error: {}".format(str(ex))
            )

    def btn_close_click(self, sender, e):
        self.Close()


# ==============================================================================
# Run
# ==============================================================================
if __name__ == "__main__":
    AutoLeanWindow().ShowDialog()
