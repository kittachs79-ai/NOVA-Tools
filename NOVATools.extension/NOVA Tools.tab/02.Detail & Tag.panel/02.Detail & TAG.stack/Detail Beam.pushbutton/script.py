# -*- coding: utf-8 -*-
__title__ = "Detail Beam"
__author__ = "NOVA Tools"
"""Detail Beam v6 — Persistent Modal Dialog Loop with Table-Style ListBox.
BB endpoint detection with cutback tolerance, revised A/A2/AS floor rules.
Revit 2026 (ElementId.Value only)

Architecture:
    The WPF window is a PURE UI shell — button handlers only set
    self.user_action and call self.Close().  NO Revit API calls happen
    inside the window class.  A while-loop in __main__ controls the
    SELECT → APPLY → RESET → CLOSE state machine.  Transactions run
    ONLY after the window is fully closed.

    APPLY no longer breaks the loop — it continues with updated status.
    Only CLOSE breaks the loop.
"""

# ==============================================================================
# Imports
# ==============================================================================
import os
import sys
import math
import tempfile

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms

from Autodesk.Revit.DB import (
    Transaction,
    FilteredElementCollector,
    BuiltInCategory,
    BuiltInParameter,
    BoundingBoxIntersectsFilter,
    Outline,
    XYZ,
    ElementId,
    CategorySet,
    ExternalDefinitionCreationOptions,
    ReferenceIntersector,
    FindReferenceTarget,
    ElementCategoryFilter,
    ViewType,
)
from Autodesk.Revit.UI.Selection import ISelectionFilter

import System
from System.Windows import (
    Thickness,
    HorizontalAlignment,
    Visibility,
)
from System.Windows.Controls import (
    Grid as WpfGrid,
    ColumnDefinition,
    TextBlock,
    ListBoxItem,
)
from System.Windows.Media import SolidColorBrush, Color as WpfColor

# ==============================================================================
# Data
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc
app   = doc.Application

PARAM_NAMES = [
    u"รหัส",
    u"DR/ติดเพลท",
    u"รหัสพิเศษ",
    u"ปลายคาน",
    u"เบอร์คาน",
    u"ความยาว",
    u"หมายเหตุ",
]

# All 7 parameters that MUST exist on OST_StructuralFraming
# (matches PARAM_NAMES — the complete master list)
REQUIRED_PARAMS = [
    u"รหัส",
    u"DR/ติดเพลท",
    u"รหัสพิเศษ",
    u"ปลายคาน",
    u"เบอร์คาน",
    u"ความยาว",
    u"หมายเหตุ",
]

# Cutback-proof endpoint search radius (feet) — ~15 cm
END_RADIUS = 0.5

# Floor BoundingBox expansion (feet) — ~3 cm per side (Tolerance 0.1)
FLOOR_EXPAND = 0.1

# Elevation comparison tolerance (feet) — ~1.5 cm
ELEV_TOL = 0.05

# Status definitions:  (symbol, hex_color)
STATUS_LOADED  = (u"●", "#005FB8")    # blue dot — loaded/selected
STATUS_APPLIED = (u"✔", "#28A745")    # green check — successfully applied
STATUS_RESET   = (u"↺", "#888888")    # gray arrow — params cleared
STATUS_DEFAULT = STATUS_LOADED        # default for new beams


def _hex_to_brush(hex_str):
    """Convert '#RRGGBB' string to SolidColorBrush."""
    hex_str = hex_str.lstrip("#")
    r = int(hex_str[0:2], 16)
    g = int(hex_str[2:4], 16)
    b = int(hex_str[4:6], 16)
    return SolidColorBrush(WpfColor.FromRgb(r, g, b))


# ==============================================================================
# Helpers — type name / code check
# ==============================================================================
def _get_type_name(beam):
    try:
        return beam.Name
    except Exception:
        pass
    try:
        sym = beam.Symbol
        if sym:
            p = sym.get_Parameter(BuiltInParameter.ALL_MODEL_TYPE_NAME)
            if p:
                return p.AsString() or ""
    except Exception:
        pass
    return ""


def _has_existing_code(beam):
    try:
        p = beam.LookupParameter(u"รหัส")
        if p:
            val = p.AsString()
            return bool(val and val.strip())
    except Exception:
        pass
    return False


# ==============================================================================
# Selection Filter — Beams Only
# ==============================================================================
class BeamSelectionFilter(ISelectionFilter):

    def AllowElement(self, elem):
        try:
            if elem.Category and elem.Category.Id.Value == int(
                BuiltInCategory.OST_StructuralFraming
            ):
                return True
        except Exception:
            pass
        return False

    def AllowReference(self, reference, position):
        return False


# ==============================================================================
# Ensure Project Parameters — Robust Shared Parameter Binding
# ==============================================================================
def ensure_project_parameters(doc, app):
    """Create and bind all 7 REQUIRED_PARAMS as Text instance parameters
    on OST_StructuralFraming, placed in the 'Data' (PG_DATA) group.

    Uses a temporary Shared Parameter File with valid Autodesk headers.
    NO broad try-except — any failure raises a visible exception.

    Architecture: Temp File (valid headers) → Definition → CategorySet →
                  InstanceBinding → Transaction → Insert → Cleanup.
    """

    # ==================================================================
    # Phase 1 — Deep Category Binding Validation
    # ==================================================================
    # Do NOT just check if the parameter name exists. We must verify that
    # each required parameter is bound specifically to OST_StructuralFraming.
    # A parameter can exist in the project database but be bound to other
    # categories only — that would leave beams without the parameters.
    binding_map = doc.ParameterBindings
    framing_cat_id = DB.Category.GetCategory(
        doc, BuiltInCategory.OST_StructuralFraming
    ).Id

    properly_bound = set()  # names that are confirmed bound to framing

    itr = binding_map.ForwardIterator()
    itr.Reset()
    while itr.MoveNext():
        d_name = itr.Key.Name
        if d_name in REQUIRED_PARAMS:
            # Check if OST_StructuralFraming is in the binding's CategorySet
            b = itr.Current
            if b is not None:
                cat_set = b.Categories
                for cat in cat_set:
                    if cat.Id.Value == framing_cat_id.Value:
                        properly_bound.add(d_name)
                        break

    missing = [n for n in REQUIRED_PARAMS if n not in properly_bound]
    if not missing:
        return True  # All 7 properly bound to OST_StructuralFraming

    # ==================================================================
    # Phase 2 — Temporary Shared Parameter File with VALID headers
    # ==================================================================
    original_spf = app.SharedParametersFilename or ""

    # Create a temporary text file using tempfile
    temp_fd, temp_sp_path = tempfile.mkstemp(suffix=".txt", prefix="NOVA_SP_")
    os.close(temp_fd)  # Close the OS-level file descriptor immediately

    # Write the official Autodesk Shared Parameter tab-separated headers.
    # An empty file causes OpenSharedParameterFile() to return None.
    with open(temp_sp_path, "w") as f:
        f.write("# This is a Revit shared parameter file.\n")
        f.write("# Do not edit manually.\n")
        f.write("*META\tVERSION\tMINVERSION\n")
        f.write("META\t2\t1\n")
        f.write("*GROUP\tID\tNAME\n")
        f.write("*PARAM\tGUID\tNAME\tDATATYPE\tDATACATEGORY\t"
                "GROUP\tVISIBLE\tDESCRIPTION\tUSERMODIFIABLE\n")

    # Point Revit to the temporary file
    app.SharedParametersFilename = temp_sp_path

    # Open the shared parameter file through the API
    sp_file = app.OpenSharedParameterFile()

    # STRICT NULL VALIDATION — do not swallow this
    if sp_file is None:
        app.SharedParametersFilename = original_spf
        raise Exception(
            "NOVA FATAL: Failed to initialize valid Shared Parameter file. "
            "Temp path: {}".format(temp_sp_path)
        )

    # Create the definition group "NOVA_Data"
    group = sp_file.Groups.Create("NOVA_Data")

    # ==================================================================
    # Phase 3 — Safe Cross-Version Type Definition + Definition Creation
    # ==================================================================
    # Strict version handling: try Revit 2022+ ForgeTypeId first,
    # then fall back to the pre-2022 ParameterType enum.
    try:
        # Revit 2022+
        param_type = DB.SpecTypeId.String.Text
    except AttributeError:
        # Revit 2021 and older
        param_type = DB.ParameterType.Text

    # Create ExternalDefinitions for each missing parameter
    definitions = []  # list of ExternalDefinition objects
    for param_name in missing:
        opts = ExternalDefinitionCreationOptions(param_name, param_type)
        opts.Visible = True
        def_obj = group.Definitions.Create(opts)
        definitions.append(def_obj)

    # ==================================================================
    # Phase 4 — The Crucial Transaction & Binding Phase
    # ==================================================================
    # Build the CategorySet targeting OST_StructuralFraming
    category_set = CategorySet()
    framing_cat = doc.Settings.Categories.get_Item(
        BuiltInCategory.OST_StructuralFraming
    )
    category_set.Insert(framing_cat)

    # Create an InstanceBinding through the Application.Create factory
    binding = app.Create.NewInstanceBinding(category_set)

    # Strict version handling for parameter group
    try:
        # Revit 2024+
        group_id = DB.GroupTypeId.Data
    except AttributeError:
        # Revit 2023 and older
        group_id = DB.BuiltInParameterGroup.PG_DATA

    # START TRANSACTION — binding MUST happen inside a transaction
    t = Transaction(doc, "Initialize Beam Parameters")
    t.Start()
    try:
        for def_obj in definitions:
            inserted = doc.ParameterBindings.Insert(def_obj, binding, group_id)
            if not inserted:
                # If Insert returns False, try ReInsert (partial binding)
                doc.ParameterBindings.ReInsert(def_obj, binding, group_id)
        t.Commit()
    except Exception:
        if t.HasStarted():
            t.RollBack()
        raise  # Re-raise — do NOT swallow

    # ==================================================================
    # Phase 5 — Cleanup: restore original Shared Parameter File
    # ==================================================================
    app.SharedParametersFilename = original_spf
    if os.path.exists(temp_sp_path):
        os.remove(temp_sp_path)

    return True


# ==============================================================================
# Geometry — Endpoint Detection (Cutback-proof)
# ==============================================================================
def _classify_endpoint(pt_end, pt_other, beam_id):
    """Classify what is at a beam endpoint using Solid Geometry Intersection."""
    try:
        vec_out = (pt_end - pt_other).Normalize()
        test_ray = DB.Line.CreateBound(pt_end, pt_end + vec_out * 1.0)
    except Exception:
        return "ACTV"

    outline = Outline(
        XYZ(pt_end.X - 0.5, pt_end.Y - 0.5, pt_end.Z - 0.5),
        XYZ(pt_end.X + 0.5, pt_end.Y + 0.5, pt_end.Z + 0.5),
    )

    try:
        bb_filter = BoundingBoxIntersectsFilter(outline)
        cols = list(
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_StructuralColumns)
            .WhereElementIsNotElementType()
            .WherePasses(bb_filter)
            .ToElements()
        )
        if cols:
            return "S5"

        search_radius = 20.0 / 30.48
        beam_outline = Outline(
            XYZ(pt_end.X - search_radius, pt_end.Y - search_radius, pt_end.Z - search_radius),
            XYZ(pt_end.X + search_radius, pt_end.Y + search_radius, pt_end.Z + search_radius),
        )
        beam_filter = BoundingBoxIntersectsFilter(beam_outline)
        beams = list(
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_StructuralFraming)
            .WhereElementIsNotElementType()
            .WherePasses(beam_filter)
            .ToElements()
        )

        geom_opt = DB.Options()
        inter_opt = DB.SolidCurveIntersectionOptions()

        for b in beams:
            if b.Id.Value != beam_id:
                geom_elem = b.get_Geometry(geom_opt)
                if not geom_elem:
                    continue

                for geom_obj in geom_elem:
                    solid = None
                    if isinstance(geom_obj, DB.Solid) and geom_obj.Faces.Size > 0:
                        solid = geom_obj
                    elif isinstance(geom_obj, DB.GeometryInstance):
                        inst_geom = geom_obj.GetInstanceGeometry()
                        for inst_obj in inst_geom:
                            if isinstance(inst_obj, DB.Solid) and inst_obj.Faces.Size > 0:
                                solid = inst_obj
                                break

                    if solid:
                        inter_res = solid.IntersectWithCurve(test_ray, inter_opt)
                        if inter_res.SegmentCount > 0:
                            return "I"

    except Exception:
        pass

    return "ACTV"


def compute_end_conditions(beam, beam_id):
    """Rule 4: ปลายคาน — Endpoint intersection analysis."""
    try:
        curve = beam.Location.Curve
        pt0 = curve.GetEndPoint(0)
        pt1 = curve.GetEndPoint(1)
    except Exception:
        return ""

    e0 = _classify_endpoint(pt0, pt1, beam_id)
    e1 = _classify_endpoint(pt1, pt0, beam_id)

    pair = (e0, e1)
    combo = frozenset(pair)

    if pair == ("I", "I"):
        return "2I"
    if pair == ("S5", "S5"):
        return "S5,S5"
    if combo == frozenset(["S5", "I"]):
        return "S5,I"
    if combo == frozenset(["S5", "ACTV"]):
        return "S5,ACTV"
    if combo == frozenset(["I", "ACTV"]):
        return "I,ACTV"
    if pair == ("ACTV", "ACTV"):
        return "ACTV,ACTV"
    return ""


# ==============================================================================
# Geometry — Floor Intersection (Expanded BB)
# ==============================================================================
def _get_beam_top_z(beam):
    bb = beam.get_BoundingBox(None)
    return bb.Max.Z if bb else 0.0


def _get_elem_top_z(elem):
    bb = elem.get_BoundingBox(None)
    return bb.Max.Z if bb else 0.0


def _find_intersecting_floors(beam):
    bb = beam.get_BoundingBox(None)
    if not bb:
        return []

    outline = Outline(
        XYZ(bb.Min.X - FLOOR_EXPAND, bb.Min.Y - FLOOR_EXPAND, bb.Min.Z - FLOOR_EXPAND),
        XYZ(bb.Max.X + FLOOR_EXPAND, bb.Max.Y + FLOOR_EXPAND, bb.Max.Z + FLOOR_EXPAND),
    )
    try:
        bb_filter = BoundingBoxIntersectsFilter(outline)
        floors = list(
            FilteredElementCollector(doc)
            .OfCategory(BuiltInCategory.OST_Floors)
            .WhereElementIsNotElementType()
            .WherePasses(bb_filter)
            .ToElements()
        )
        return floors
    except Exception:
        return []


def compute_special_code(beam):
    """Rule 3: รหัสพิเศษ — Floor intersection analysis."""
    floors = _find_intersecting_floors(beam)
    if not floors:
        return ""

    beam_top = _get_beam_top_z(beam)
    floor_tops = [_get_elem_top_z(f) for f in floors]

    all_as = all(abs(ft - beam_top) <= ELEV_TOL for ft in floor_tops)
    if all_as:
        return "AS"

    has_as = any(abs(ft - beam_top) <= ELEV_TOL for ft in floor_tops)
    has_not_as = any(abs(ft - beam_top) > ELEV_TOL for ft in floor_tops)
    if has_as and has_not_as:
        return "A"

    all_above = all(ft > beam_top + ELEV_TOL for ft in floor_tops)
    if len(floors) >= 2 and all_above:
        first_ft = floor_tops[0]
        all_equal = all(abs(ft - first_ft) < 1e-5 for ft in floor_tops)
        if all_equal:
            return "A2"

    return "A"


# ==============================================================================
# Other Rule Functions
# ==============================================================================
def compute_code(prefix, number):
    return "{}-{}".format(prefix, str(number).zfill(3))


def compute_type_name(beam):
    return _get_type_name(beam)


def compute_length(beam, end_cond):
    try:
        length_ft = beam.get_Parameter(
            BuiltInParameter.CURVE_ELEM_LENGTH
        ).AsDouble()
    except Exception:
        return ""

    length_cm = length_ft * 30.48

    if end_cond == "2I":
        length_cm -= 2.0
    elif "I" in end_cond:
        length_cm -= 1.0

    return str(int(round(length_cm)))


# ==============================================================================
# Sort helpers — Midpoint with float tolerance
# ==============================================================================
def _beam_midpoint(beam):
    """Calculate the geometric midpoint of a beam's LocationCurve."""
    curve = beam.Location.Curve
    p0 = curve.GetEndPoint(0)
    p1 = curve.GetEndPoint(1)
    return XYZ((p0.X + p1.X) / 2.0, (p0.Y + p1.Y) / 2.0, (p0.Z + p1.Z) / 2.0)


def sort_beams(beams):
    """Sort beam elements: Top→Bottom (Y desc), Left→Right (X asc).
    Uses midpoint with 1-decimal rounding for grid-line tolerance."""
    def key(b):
        try:
            mid = _beam_midpoint(b)
            return (-round(mid.Y, 1), round(mid.X, 1))
        except Exception:
            return (0, 0)
    return sorted(beams, key=key)


def _sort_beam_ids(elem_ids):
    """Sort ElementIds: Top→Bottom (Y desc), Left→Right (X asc).
    Uses midpoint with 1-decimal rounding for grid-line tolerance."""
    def key(eid):
        try:
            b = doc.GetElement(eid)
            mid = _beam_midpoint(b)
            return (-round(mid.Y, 1), round(mid.X, 1))
        except Exception:
            return (0, 0)
    return sorted(elem_ids, key=key)


# ==============================================================================
# Set Parameter Value
# ==============================================================================
def _set_param(beam, name, value):
    try:
        p = beam.LookupParameter(name)
        if p and not p.IsReadOnly:
            p.Set(value)
    except Exception:
        pass


# ==============================================================================
# Build grouped data from ElementIds  (used by both Window and main loop)
# ==============================================================================
def build_group_data(elem_ids):
    """Return list of dicts: [{ 'type_name': str, 'count': int, 'ids': [ElementId] }, ...]"""
    groups = {}   # type_name → list of ElementId
    for eid in elem_ids:
        elem = doc.GetElement(eid)
        if not elem:
            continue
        tname = _get_type_name(elem)
        groups.setdefault(tname, []).append(eid)

    result = []
    for tname in sorted(groups.keys()):
        result.append({
            "type_name": tname,
            "count": len(groups[tname]),
            "ids": groups[tname],
        })
    return result


# ==============================================================================
# WPF Window  (PURE UI SHELL — NO Revit API calls in handlers)
# ==============================================================================
class DetailBeamWindow(forms.WPFWindow):

    def __init__(self, selected_ids, previous_prefix, previous_start_num,
                 status_map, show_select_border=False):
        """
        Args:
            selected_ids:        list of ElementId objects
            previous_prefix:     str
            previous_start_num:  str
            status_map:          dict { type_name: (symbol, hex_color) }
            show_select_border:  bool — show DodgerBlue border on Select button
        """
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)

        # ── Icon ──
        try:
            icon_path = os.path.join(__commandpath__, "nova_icon.png")
            if not os.path.exists(icon_path):
                icon_path = os.path.join(__commandpath__, "nova_icon.png.png")
            if os.path.exists(icon_path):
                from System import Uri, UriKind
                from System.Windows.Media.Imaging import BitmapImage
                self.Icon = BitmapImage(Uri(icon_path, UriKind.Absolute))
        except Exception:
            pass

        # ── State ──
        self.user_action = "CLOSE"
        self.result_prefix = previous_prefix
        self.result_start_num = previous_start_num

        # ── Populate UI with persisted state ──
        self.PrefixInput.Text = previous_prefix
        self.StartNumInput.Text = previous_start_num

        # ── Build table-style list from grouped data ──
        self._group_data = build_group_data(selected_ids)
        self._status_map = dict(status_map)   # copy
        self._build_list()

        # ── Blue border ONLY when explicitly told (after SELECT success) ──
        if show_select_border:
            self.border_select_beams.BorderBrush = System.Windows.Media.Brushes.DodgerBlue
            self.border_select_beams.BorderThickness = Thickness(2)

        # ── Reset button visibility ──
        if len(selected_ids) > 0:
            self.btn_reset.Visibility = Visibility.Visible
        else:
            self.btn_reset.Visibility = Visibility.Collapsed

    # ------------------------------------------------------------------
    # Build Table-Style ListBox  (3-column grid rows)
    # ------------------------------------------------------------------
    def _build_list(self):
        self.lst_beams.Items.Clear()

        if not self._group_data:
            tb = TextBlock()
            tb.Text = u"(ไม่พบคานใน View นี้)"
            tb.FontSize = 11
            tb.Foreground = SolidColorBrush(WpfColor.FromRgb(137, 153, 171))
            tb.Margin = Thickness(4, 6, 4, 6)
            self.lst_beams.Items.Add(tb)
            return

        for gd in self._group_data:
            tname  = gd["type_name"]
            count  = gd["count"]

            # Resolve status tuple (symbol, hex_color)
            status_tuple = self._status_map.get(tname, STATUS_DEFAULT)
            status_text  = status_tuple[0]
            status_color = status_tuple[1]

            # 3-column grid row (matches header: 24 / * / 40)
            row = WpfGrid()
            row.Margin = Thickness(6, 0, 6, 0)

            col0 = ColumnDefinition()
            col0.Width = System.Windows.GridLength(24)
            col1 = ColumnDefinition()
            col1.Width = System.Windows.GridLength(1, System.Windows.GridUnitType.Star)
            col2 = ColumnDefinition()
            col2.Width = System.Windows.GridLength(40)
            row.ColumnDefinitions.Add(col0)
            row.ColumnDefinitions.Add(col1)
            row.ColumnDefinitions.Add(col2)

            # Col 0: Status icon with dynamic color
            tb_status = TextBlock()
            tb_status.Text = status_text
            tb_status.FontSize = 10
            tb_status.FontWeight = System.Windows.FontWeights.Bold
            tb_status.Foreground = _hex_to_brush(status_color)
            tb_status.HorizontalAlignment = HorizontalAlignment.Center
            tb_status.VerticalAlignment = System.Windows.VerticalAlignment.Center
            WpfGrid.SetColumn(tb_status, 0)
            row.Children.Add(tb_status)

            # Col 1: Beam group name
            tb_name = TextBlock()
            tb_name.Text = tname
            tb_name.FontSize = 11
            tb_name.FontWeight = System.Windows.FontWeights.SemiBold
            tb_name.Foreground = SolidColorBrush(WpfColor.FromRgb(61, 79, 99))
            WpfGrid.SetColumn(tb_name, 1)
            row.Children.Add(tb_name)

            # Col 2: Count (right-aligned)
            tb_count = TextBlock()
            tb_count.Text = str(count)
            tb_count.FontSize = 10
            tb_count.Foreground = SolidColorBrush(WpfColor.FromRgb(137, 153, 171))
            tb_count.HorizontalAlignment = HorizontalAlignment.Right
            WpfGrid.SetColumn(tb_count, 2)
            row.Children.Add(tb_count)

            self.lst_beams.Items.Add(row)

    # ------------------------------------------------------------------
    # Button Handlers — ONLY set intent + save state + Close()
    # ------------------------------------------------------------------
    def btn_select_click(self, sender, e):
        self.result_prefix = self.PrefixInput.Text.strip() or "B1"
        self.result_start_num = self.StartNumInput.Text.strip() or "001"
        self.user_action = "SELECT"
        self.Close()

    def btn_delete_click(self, sender, e):
        self.result_prefix = self.PrefixInput.Text.strip() or "B1"
        self.result_start_num = self.StartNumInput.Text.strip() or "001"
        self.user_action = "DELETE"
        self.Close()

    def btn_apply_click(self, sender, e):
        self.result_prefix = self.PrefixInput.Text.strip() or "B1"
        self.result_start_num = self.StartNumInput.Text.strip() or "001"
        self.user_action = "APPLY"
        self.Close()

    def btn_reset_click(self, sender, e):
        self.result_prefix = self.PrefixInput.Text.strip() or "B1"
        self.result_start_num = self.StartNumInput.Text.strip() or "001"
        self.user_action = "RESET"
        self.Close()

    def btn_close_click(self, sender, e):
        self.user_action = "CLOSE"
        self.Close()


# ==============================================================================
# Raycasting Engine — Floor Elevation Detection
# ==============================================================================
def _get_or_create_3d_view():
    """Acquire a valid 3D View for the ReferenceIntersector.
    Prefers the default '{3D}' view; falls back to any existing 3D view."""
    views_3d = (
        FilteredElementCollector(doc)
        .OfClass(DB.View3D)
        .ToElements()
    )
    # Prefer the default {3D} view (not a template)
    for v in views_3d:
        if not v.IsTemplate and v.Name == "{3D}":
            return v
    # Fall back to any non-template 3D view
    for v in views_3d:
        if not v.IsTemplate:
            return v
    return None


def _raycast_hit_z(ray_origin, intersector):
    """Shoot a single downward ray and return the hit Z coordinate, or None."""
    DOWN = XYZ(0, 0, -1)
    try:
        result = intersector.FindNearest(ray_origin, DOWN)
        if result is None:
            return None
        # hit_z = origin.Z - proximity (ray goes straight down)
        return ray_origin.Z - result.Proximity
    except Exception:
        return None


# ==============================================================================
# Apply Details (runs OUTSIDE WPF, in main script thread)
# ==============================================================================
def apply_details(elem_ids, prefix, start_num_str):
    """Execute the Transaction to write beam detail parameters.

    STRICT SCOPE: Only processes the given elem_ids.
    GLOBAL SORT: Flattens ALL beams into one list, sorts by midpoint
    (Top→Bottom, Left→Right) with 1-decimal rounding, then numbers
    sequentially across the entire list — NO per-type grouping.
    Returns True if transaction committed successfully.
    """
    if not elem_ids:
        return False

    try:
        pad_length = len(start_num_str) if len(start_num_str) > 0 else 1
        start_num = int(start_num_str)
    except (ValueError, TypeError):
        start_num = 1
        pad_length = 3

    ensure_project_parameters(doc, app)

    # ── Flatten: fetch ALL selected beams as a single list ──
    all_beams = []   # [(eid, beam)]
    for eid in elem_ids:
        beam = doc.GetElement(eid)
        if beam:
            all_beams.append((eid, beam))

    if not all_beams:
        return False

    # ── GLOBAL geometric sort: Top→Bottom (-Y), Left→Right (+X) ──
    # Midpoint with 1-decimal rounding for grid-line tolerance
    def _geo_key(pair):
        try:
            mid = _beam_midpoint(pair[1])
            return (-round(mid.Y, 1), round(mid.X, 1))
        except Exception:
            return (0, 0)

    all_beams.sort(key=_geo_key)

    # ── Initialize Raycasting Engine (once, before the loop) ──
    view_3d = _get_or_create_3d_view()
    floor_intersector = None
    if view_3d:
        try:
            floor_filter = ElementCategoryFilter(BuiltInCategory.OST_Floors)
            floor_intersector = ReferenceIntersector(
                floor_filter,
                FindReferenceTarget.Face,
                view_3d
            )
            floor_intersector.FindReferencesInRevitLinks = False
        except Exception:
            floor_intersector = None

    # ── Single numbering loop across ALL beams ──
    t = Transaction(doc, "NOVA Detail Beam")
    t.Start()
    try:
        num = start_num
        for eid, beam in all_beams:
            bid = eid.Value
            formatted_num = str(num).zfill(pad_length)
            generated_code = "{}-{}".format(prefix, formatted_num)

            # Custom params
            _set_param(beam, u"รหัส", generated_code)
            _set_param(beam, u"เบอร์คาน", compute_type_name(beam))

            # ── Multi-point raycasting for รหัสพิเศษ ──
            special_code = ""
            if floor_intersector:
                try:
                    curve = beam.Location.Curve

                    # Beam top Z from BoundingBox
                    beam_bbox = beam.get_BoundingBox(None)
                    beam_top_z = beam_bbox.Max.Z if beam_bbox else curve.Evaluate(0.5, True).Z

                    # Perpendicular normal (XY plane)
                    p0 = curve.GetEndPoint(0)
                    p1 = curve.GetEndPoint(1)
                    direction = (p1 - p0).Normalize()
                    normal = XYZ(-direction.Y, direction.X, 0).Normalize()

                    # 3 sample parameters along curve: 20%, 50%, 80%
                    t0 = curve.GetEndParameter(0)
                    t1 = curve.GetEndParameter(1)
                    sample_params = [
                        t0 + 0.2 * (t1 - t0),
                        t0 + 0.5 * (t1 - t0),
                        t0 + 0.8 * (t1 - t0),
                    ]

                    ray_z = beam_top_z + 10.0  # 10ft above beam top
                    ELEV_TOL = 0.01

                    # Scan LEFT side: shoot 3 rays, collect hit Z values
                    left_hits = []
                    for sp in sample_params:
                        pt_on_curve = curve.Evaluate(sp, False)
                        origin = XYZ(pt_on_curve.X + normal.X * 1.0,
                                     pt_on_curve.Y + normal.Y * 1.0, ray_z)
                        hz = _raycast_hit_z(origin, floor_intersector)
                        if hz is not None:
                            left_hits.append(hz)

                    # Scan RIGHT side: shoot 3 rays, collect hit Z values
                    right_hits = []
                    for sp in sample_params:
                        pt_on_curve = curve.Evaluate(sp, False)
                        origin = XYZ(pt_on_curve.X - normal.X * 1.0,
                                     pt_on_curve.Y - normal.Y * 1.0, ray_z)
                        hz = _raycast_hit_z(origin, floor_intersector)
                        if hz is not None:
                            right_hits.append(hz)

                    # Per-side state: highest Z wins, LOWER = NONE
                    def _eval_state(hits, btop):
                        if not hits:
                            return "NONE"
                        max_z = max(hits)
                        if max_z > btop + ELEV_TOL:
                            return "HIGHER"
                        elif abs(max_z - btop) <= ELEV_TOL:
                            return "EQUAL"
                        else:
                            return "NONE"  # LOWER treated as no floor

                    left_state  = _eval_state(left_hits, beam_top_z)
                    right_state = _eval_state(right_hits, beam_top_z)

                    # Foolproof list evaluation
                    states = [left_state, right_state]
                    if states.count("HIGHER") == 2:
                        special_code = "A2"
                    elif states.count("EQUAL") == 2:
                        special_code = "A2S"
                    elif "HIGHER" in states:
                        special_code = "A"
                    elif "EQUAL" in states:
                        special_code = "AS"
                except Exception:
                    special_code = ""
            _set_param(beam, u"รหัสพิเศษ", special_code)

            end_cond = compute_end_conditions(beam, bid)
            _set_param(beam, u"ปลายคาน", end_cond)
            _set_param(beam, u"ความยาว", compute_length(beam, end_cond))

            _set_param(beam, u"DR/ติดเพลท", "")
            _set_param(beam, u"หมายเหตุ", "")

            # ── Also write to standard Comments parameter ──
            try:
                comments_param = beam.get_Parameter(
                    BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS
                )
                if comments_param and not comments_param.IsReadOnly:
                    comments_param.Set(generated_code)
            except Exception:
                pass

            num += 1

        t.Commit()
        return True
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return False


# ==============================================================================
# Reset Details (clears all NOVA params for given ElementIds)
# ==============================================================================
def reset_details(elem_ids):
    """Clear/reset all generated detail parameters for given beams."""
    if not elem_ids:
        return False

    t = Transaction(doc, "NOVA Reset Beam Details")
    t.Start()
    try:
        for eid in elem_ids:
            beam = doc.GetElement(eid)
            if not beam:
                continue
            for pname in PARAM_NAMES:
                _set_param(beam, pname, "")

        t.Commit()
        return True
    except Exception:
        if t.HasStarted():
            t.RollBack()
        return False


# ==============================================================================
# Main — Persistent Modal Dialog Loop (State Machine)
# ==============================================================================
if __name__ == "__main__":

    from pyrevit import script as pyscript

    cfg = pyscript.get_config()

    # ── Persistent state across dialog iterations ──
    current_ids    = []       # list of ElementId objects
    current_prefix = "B1"
    current_start  = "001"
    status_map     = {}       # { type_name: (symbol, hex_color) }
    show_border    = False    # blue border on Select button

    # ── Auto-create custom parameters if missing (portable to new projects) ──
    try:
        ensure_project_parameters(doc, app)
    except Exception:
        pass

    # ── Restore saved IDs from config (if any) ──
    try:
        saved_id_values = cfg.get_option("saved_ids", [])
        if saved_id_values:
            for idv in saved_id_values:
                eid = ElementId(int(idv))
                elem = doc.GetElement(eid)
                if elem:   # only restore IDs that still exist
                    current_ids.append(eid)
            if current_ids:
                current_ids = _sort_beam_ids(current_ids)
                group_data = build_group_data(current_ids)
                for gd in group_data:
                    status_map[gd["type_name"]] = STATUS_LOADED
    except Exception:
        pass

    # ── NO auto-load from FilteredElementCollector ──
    # The list starts empty unless saved IDs were restored above.
    # The user MUST explicitly click "Select Beams" to populate.

    # ── Persistent State Machine Loop ──
    while True:
        # 1. Create & show modal dialog (blocks until user closes it)
        window = DetailBeamWindow(
            current_ids, current_prefix, current_start,
            status_map, show_select_border=show_border
        )
        window.ShowDialog()

        # 2. Read user intent & persisted text values
        action = window.user_action
        current_prefix = window.result_prefix
        current_start  = window.result_start_num

        # 3. Branch on action
        if action == "SELECT":
            # ── Rectangle selection (window is fully dead) ──
            try:
                beam_filter = BeamSelectionFilter()
                selected = uidoc.Selection.PickElementsByRectangle(
                    beam_filter,
                    u"ลากคลุมคานที่ต้องการเพิ่ม"
                )
                if selected:
                    existing_set = {eid.Value for eid in current_ids}
                    for elem in selected:
                        if elem.Id.Value not in existing_set:
                            current_ids.append(elem.Id)
                            existing_set.add(elem.Id.Value)
                    current_ids = _sort_beam_ids(current_ids)
                    # Set ● blue for any new groups
                    group_data = build_group_data(current_ids)
                    for gd in group_data:
                        if gd["type_name"] not in status_map:
                            status_map[gd["type_name"]] = STATUS_LOADED
                    # Show blue border on next window open
                    show_border = True
                    # ── Persist selected IDs to config ──
                    cfg.saved_ids = [eid.Value for eid in current_ids]
                    pyscript.save_config()
            except Exception:
                pass
            continue

        elif action == "DELETE":
            # ── Clear all beam IDs, statuses, and config ──
            current_ids = []
            status_map = {}
            show_border = False
            try:
                cfg.saved_ids = []
                pyscript.save_config()
            except Exception:
                pass
            continue

        elif action == "APPLY":
            # ── Execute transaction STRICTLY on current_ids only ──
            elements_to_process = [doc.GetElement(eid) for eid in current_ids]
            elements_to_process = [e for e in elements_to_process if e is not None]

            if elements_to_process:
                success = apply_details(current_ids, current_prefix, current_start)
                if success:
                    group_data = build_group_data(current_ids)
                    for gd in group_data:
                        status_map[gd["type_name"]] = STATUS_APPLIED
            # DO NOT break — reopen UI with updated status
            continue

        elif action == "RESET":
            # ── Clear parameters for current_ids ──
            reset_details(current_ids)
            # ── Update status to ↺ gray ──
            group_data = build_group_data(current_ids)
            for gd in group_data:
                status_map[gd["type_name"]] = STATUS_RESET
            # ── CRUCIAL: Wipe saved config so next launch starts fresh ──
            current_ids = []
            status_map = {}
            show_border = False
            try:
                cfg.saved_ids = []
                pyscript.save_config()
            except Exception:
                pass
            # Reopen UI with empty list
            continue

        else:
            # CLOSE — exit completely
            break

