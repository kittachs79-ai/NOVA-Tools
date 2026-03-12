# -*- coding: utf-8 -*-
__title__ = "Plate Snap"
__author__ = "NOVA Tools"
"""Plate Snap — Auto-place Generic Model embed plates at beam ends.

Architecture:
    The WPF window is a PURE UI shell — button handlers only set
    self.user_action and call self.Close().  NO Revit API calls happen
    inside the window class.  A while-loop in __main__ controls the
    SELECT → APPLY → RESET → CLOSE state machine.  Transactions run
    ONLY after the window is fully closed.
"""

# ==============================================================================
# Imports
# ==============================================================================
import os
import math

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms

from Autodesk.Revit.DB import (
    Transaction,
    FilteredElementCollector,
    BuiltInCategory,
    BuiltInParameter,
    XYZ,
    ElementId,
    ElementTransformUtils,
    FamilySymbol,
    FamilyInstance,
)
from Autodesk.Revit.DB.Structure import StructuralType
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

import System
from System.Windows import (
    Thickness,
    HorizontalAlignment,
)
from System.Windows.Controls import (
    Grid as WpfGrid,
    ColumnDefinition,
    TextBlock,
)
from System.Windows.Media import SolidColorBrush, Color as WpfColor

# ==============================================================================
# Data
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc
app   = doc.Application

# 1 meter = 3.28084 feet (Revit internal units)
ONE_METER_FT = 3.28084

# Spatial cleanup radius (feet) — delete existing plates within this range
CLEANUP_RADIUS_FT = 1.0

# Dynamic UI colors
COLOR_ACTIVE = "#1E90FF"   # DodgerBlue — plate will be placed
COLOR_SKIP   = "#B0BCCA"   # Gray       — skipped / no plate
COLOR_STATUS_OK   = "#27AE60"  # Green  — success
COLOR_STATUS_WARN = "#E6A817"  # Yellow — warning


# ==============================================================================
# Helpers
# ==============================================================================
def _hex_to_brush(hex_str):
    """Convert '#RRGGBB' string to SolidColorBrush."""
    hex_str = hex_str.lstrip("#")
    r = int(hex_str[0:2], 16)
    g = int(hex_str[2:4], 16)
    b = int(hex_str[4:6], 16)
    return SolidColorBrush(WpfColor.FromRgb(r, g, b))


def _get_type_name(beam):
    """Retrieve the beam's type name."""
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
# Collect Generic Model FamilySymbols
# ==============================================================================
def collect_generic_model_symbols():
    """Return a sorted list of (display_name, FamilySymbol) tuples for all
    Generic Model family types in the project."""
    collector = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_GenericModel)
        .OfClass(FamilySymbol)
        .ToElements()
    )
    result = []
    for sym in collector:
        try:
            family_name = sym.Family.Name
            type_name = sym.get_Parameter(
                BuiltInParameter.ALL_MODEL_TYPE_NAME
            ).AsString() or sym.Name
            display = u"{} : {}".format(family_name, type_name)
            result.append((display, sym))
        except Exception:
            continue
    result.sort(key=lambda x: x[0])
    return result


# ==============================================================================
# ปลายคาน Parameter Parsing — Returns raw substrings + placement booleans
# ==============================================================================
def parse_end_condition(beam):
    """Parse the 'ปลายคาน' parameter.

    Returns (place_start, place_end, start_text, end_text).

    Logic:
        - If value contains "2I": both ends = True, both texts = "2I"
        - Else split by comma:
            parts[0] == "I" → place_start = True
            parts[1] == "I" → place_end   = True
            Raw substrings are preserved for UI display.
    """
    place_start = False
    place_end = False
    start_text = u"—"
    end_text = u"—"

    try:
        p = beam.LookupParameter(u"ปลายคาน")
        if not p:
            return (place_start, place_end, start_text, end_text)
        val = p.AsString()
        if not val or not val.strip():
            return (place_start, place_end, start_text, end_text)
        val = val.strip()
    except Exception:
        return (place_start, place_end, start_text, end_text)

    if "2I" in val:
        place_start = True
        place_end = True
        start_text = "2I"
        end_text = "2I"
    else:
        parts = [pt.strip() for pt in val.split(",")]
        # Start side
        start_text = parts[0] if parts[0] else u"—"
        if parts[0] == "I":
            place_start = True
        # End side
        if len(parts) > 1:
            end_text = parts[1] if parts[1] else u"—"
            if parts[1] == "I":
                place_end = True

    return (place_start, place_end, start_text, end_text)


# ==============================================================================
# Spatial Cleanup — Delete existing plates near a target point
# ==============================================================================
def _cleanup_existing_plates(target_pt, symbol):
    """Delete any existing FamilyInstance of the same FamilySymbol
    whose LocationPoint is within CLEANUP_RADIUS_FT of target_pt."""
    sym_id = symbol.Id
    existing = (
        FilteredElementCollector(doc)
        .OfCategory(BuiltInCategory.OST_GenericModel)
        .OfClass(FamilyInstance)
        .ToElements()
    )
    for inst in existing:
        try:
            if inst.Symbol.Id.Value != sym_id.Value:
                continue
            loc = inst.Location
            if not loc:
                continue
            inst_pt = loc.Point
            dist = math.sqrt(
                (inst_pt.X - target_pt.X) ** 2 +
                (inst_pt.Y - target_pt.Y) ** 2 +
                (inst_pt.Z - target_pt.Z) ** 2
            )
            if dist <= CLEANUP_RADIUS_FT:
                doc.Delete(inst.Id)
        except Exception:
            pass


# ==============================================================================
# Placement & Rotation Engine — INWARD leg orientation, exact endpoint
# ==============================================================================
def place_and_rotate_plate(target_pt, reference_pt, symbol, top_z):
    """Place a Generic Model instance at the exact beam endpoint
    (target_pt at top_z elevation) and rotate it so the embed legs
    point INWARD into the beam's body.

    The family's internal origin is already offset to align with the
    beam edge, so NO additional inward shift is applied.

    Before placement, any existing plate of the same symbol within
    CLEANUP_RADIUS_FT is deleted (auto-replace).

    Args:
        target_pt:     XYZ — the beam endpoint where the plate goes
        reference_pt:  XYZ — the OTHER beam endpoint (defines inward direction)
        symbol:        FamilySymbol — activated plate family symbol
        top_z:         float — top Z elevation of the beam's BoundingBox

    Returns:
        FamilyInstance or None
    """
    # ── Exact insertion point at beam endpoint, at top Z ──
    insert_pt = XYZ(target_pt.X, target_pt.Y, top_z)

    # ── Auto-replace: delete existing plates at this location ──
    _cleanup_existing_plates(insert_pt, symbol)

    # ── Compute strictly INWARD vector (XY plane only) ──
    # Inward = from target_pt toward reference_pt (into beam body)
    dx = reference_pt.X - target_pt.X
    dy = reference_pt.Y - target_pt.Y
    length_2d = math.sqrt(dx * dx + dy * dy)

    # ── Create the instance ──
    inst = doc.Create.NewFamilyInstance(
        insert_pt, symbol, StructuralType.NonStructural
    )

    if length_2d < 1e-9:
        # Degenerate: zero-length beam in plan — skip rotation
        return inst

    # ── Calculate rotation angle from BasisX to inward vector ──
    inward_x = dx / length_2d
    inward_y = dy / length_2d
    # BasisX = (1, 0, 0) — default family forward direction
    # Rotate to align BasisX with the inward vector (legs into beam)
    angle = math.atan2(inward_y, inward_x)

    if abs(angle) > 1e-9:
        # Rotation axis: vertical line through the insertion point
        axis = DB.Line.CreateBound(
            insert_pt,
            insert_pt + XYZ.BasisZ
        )
        ElementTransformUtils.RotateElement(doc, inst.Id, axis, angle)

    return inst


# ==============================================================================
# Build beam display data for ListBox — raw text binding
# ==============================================================================
def build_beam_display_data(elem_ids):
    """Return list of dicts for ListBox display:
    [{ 'name': str, 'start_text': str, 'end_text': str,
       'start_active': bool, 'end_active': bool, 'id': ElementId }, ...]
    """
    result = []
    for eid in elem_ids:
        beam = doc.GetElement(eid)
        if not beam:
            continue

        tname = _get_type_name(beam)
        place_s, place_e, s_text, e_text = parse_end_condition(beam)

        result.append({
            "name": tname,
            "start_text": s_text,
            "end_text": e_text,
            "start_active": place_s,
            "end_active": place_e,
            "id": eid,
        })
    return result


# ==============================================================================
# WPF Window  (PURE UI SHELL — NO Revit API calls in handlers)
# ==============================================================================
class PlateSnapWindow(forms.WPFWindow):

    def __init__(self, selected_ids, family_data, status_msg="",
                 prev_combo_idx=0):
        """
        Args:
            selected_ids:   list of ElementId objects (selected beams)
            family_data:    list of (display_name, FamilySymbol) tuples
            status_msg:     str — previous status message to display
            prev_combo_idx: int — previously selected combo index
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
        self._family_data = family_data
        self._selected_ids = list(selected_ids)
        self.selected_symbol = None   # Will be set on Apply

        # ── Populate ComboBox ──
        for display_name, _sym in family_data:
            self.cmb_plate_family.Items.Add(display_name)
        if self.cmb_plate_family.Items.Count > 0:
            safe_idx = min(prev_combo_idx, self.cmb_plate_family.Items.Count - 1)
            self.cmb_plate_family.SelectedIndex = max(0, safe_idx)

        # ── Status message persistence ──
        if status_msg:
            self.txt_status.Text = status_msg
            self.txt_status.Foreground = _hex_to_brush(COLOR_STATUS_OK)

        # ── Build beam list ──
        self._build_beam_list()

    # ------------------------------------------------------------------
    # Build Beam ListBox (3-column: Name / Start raw text / End raw text)
    # ------------------------------------------------------------------
    def _build_beam_list(self):
        self.lst_beams.Items.Clear()

        if not self._selected_ids:
            tb = TextBlock()
            tb.Text = u"(ยังไม่ได้เลือกคาน — กด Select Beams)"
            tb.FontSize = 11
            tb.Foreground = SolidColorBrush(WpfColor.FromRgb(137, 153, 171))
            tb.Margin = Thickness(4, 6, 4, 6)
            self.lst_beams.Items.Add(tb)
            return

        data = build_beam_display_data(self._selected_ids)

        for item in data:
            row = WpfGrid()
            row.Margin = Thickness(2, 0, 2, 0)

            col0 = ColumnDefinition()
            col0.Width = System.Windows.GridLength(
                1, System.Windows.GridUnitType.Star
            )
            col1 = ColumnDefinition()
            col1.Width = System.Windows.GridLength(60)
            col2 = ColumnDefinition()
            col2.Width = System.Windows.GridLength(60)
            row.ColumnDefinitions.Add(col0)
            row.ColumnDefinitions.Add(col1)
            row.ColumnDefinitions.Add(col2)

            # Col 0: Beam name
            tb_name = TextBlock()
            tb_name.Text = item["name"]
            tb_name.FontSize = 11
            tb_name.FontWeight = System.Windows.FontWeights.SemiBold
            tb_name.Foreground = SolidColorBrush(
                WpfColor.FromRgb(61, 79, 99)
            )
            tb_name.VerticalAlignment = System.Windows.VerticalAlignment.Center
            WpfGrid.SetColumn(tb_name, 0)
            row.Children.Add(tb_name)

            # Col 1: Start — raw parameter text with dynamic color
            tb_start = TextBlock()
            tb_start.Text = item["start_text"]
            tb_start.FontSize = 10
            tb_start.FontWeight = System.Windows.FontWeights.SemiBold
            tb_start.Foreground = (
                _hex_to_brush(COLOR_ACTIVE)
                if item["start_active"]
                else _hex_to_brush(COLOR_SKIP)
            )
            tb_start.HorizontalAlignment = HorizontalAlignment.Center
            tb_start.VerticalAlignment = System.Windows.VerticalAlignment.Center
            WpfGrid.SetColumn(tb_start, 1)
            row.Children.Add(tb_start)

            # Col 2: End — raw parameter text with dynamic color
            tb_end = TextBlock()
            tb_end.Text = item["end_text"]
            tb_end.FontSize = 10
            tb_end.FontWeight = System.Windows.FontWeights.SemiBold
            tb_end.Foreground = (
                _hex_to_brush(COLOR_ACTIVE)
                if item["end_active"]
                else _hex_to_brush(COLOR_SKIP)
            )
            tb_end.HorizontalAlignment = HorizontalAlignment.Center
            tb_end.VerticalAlignment = System.Windows.VerticalAlignment.Center
            WpfGrid.SetColumn(tb_end, 2)
            row.Children.Add(tb_end)

            self.lst_beams.Items.Add(row)

    # ------------------------------------------------------------------
    # Button Handlers — ONLY set intent + Close()
    # ------------------------------------------------------------------
    def btn_select_click(self, sender, e):
        self.user_action = "SELECT"
        self.Close()

    def btn_apply_click(self, sender, e):
        # Resolve the selected FamilySymbol before closing
        idx = self.cmb_plate_family.SelectedIndex
        if idx >= 0 and idx < len(self._family_data):
            self.selected_symbol = self._family_data[idx][1]
        self.user_action = "APPLY"
        self.Close()

    def btn_reset_click(self, sender, e):
        self.user_action = "RESET"
        self.Close()

    def btn_close_click(self, sender, e):
        self.user_action = "CLOSE"
        self.Close()


# ==============================================================================
# Main Execution Engine
# ==============================================================================
def apply_plates(elem_ids, symbol):
    """Place embed plates at qualifying beam ends.

    Workflow per beam:
        1. Get LocationCurve → skip if curve.Length < 1 meter (3.28084 ft)
        2. Parse 'ปลายคาน' → determine place_start / place_end
        3. Get top_z from BoundingBox.Max.Z
        4. Place & rotate plates at the appropriate endpoints

    Returns (placed_count, skipped_count, list_of_placed_ids).
    """
    placed_ids = []

    if not elem_ids or not symbol:
        return (0, 0, placed_ids)

    # Ensure the symbol is activated
    if not symbol.IsActive:
        symbol.Activate()
        doc.Regenerate()

    placed = 0
    skipped = 0

    for eid in elem_ids:
        beam = doc.GetElement(eid)
        if not beam:
            skipped += 1
            continue

        # ── Extract LocationCurve ──
        loc = beam.Location
        if not loc:
            skipped += 1
            continue

        try:
            curve = loc.Curve
        except Exception:
            skipped += 1
            continue

        # ── CRITICAL FILTER: Skip beams shorter than 1 meter ──
        if curve.Length < ONE_METER_FT:
            skipped += 1
            continue

        # ── Parse end conditions ──
        place_start, place_end, _, _ = parse_end_condition(beam)

        if not place_start and not place_end:
            skipped += 1
            continue

        # ── Get beam top Z elevation ──
        bb = beam.get_BoundingBox(None)
        if not bb:
            skipped += 1
            continue
        top_z = bb.Max.Z

        # ── Extract endpoints ──
        pt0 = curve.GetEndPoint(0)
        pt1 = curve.GetEndPoint(1)

        # ── Place plates ──
        if place_start:
            inst = place_and_rotate_plate(pt0, pt1, symbol, top_z)
            if inst:
                placed += 1
                placed_ids.append(inst.Id)

        if place_end:
            inst = place_and_rotate_plate(pt1, pt0, symbol, top_z)
            if inst:
                placed += 1
                placed_ids.append(inst.Id)

    return (placed, skipped, placed_ids)


# ==============================================================================
# __main__ — Persistent Dialog Loop
# ==============================================================================
if __name__ == "__main__":

    # ── Collect available Generic Model symbols ──
    family_data = collect_generic_model_symbols()

    if not family_data:
        forms.alert(
            "No Generic Model families found in the project.\n"
            "Please load a plate family first.",
            title="Plate Snap"
        )
        import sys
        sys.exit()

    # ── Session State ──
    current_ids = []           # list of ElementId (selected beams)
    placed_plate_ids = []      # list of ElementId (plates placed this session)
    status_msg = ""            # persistent status text
    combo_idx = 0              # remember ComboBox selection

    # ── Dialog Loop ──
    while True:
        win = PlateSnapWindow(current_ids, family_data, status_msg, combo_idx)
        win.ShowDialog()

        action = win.user_action
        combo_idx = win.cmb_plate_family.SelectedIndex

        # ── CLOSE ──
        if action == "CLOSE":
            break

        # ── SELECT BEAMS ──
        elif action == "SELECT":
            try:
                sel_filter = BeamSelectionFilter()
                refs = uidoc.Selection.PickObjects(
                    ObjectType.Element,
                    sel_filter,
                    "Select beams for plate placement"
                )
                current_ids = [r.ElementId for r in refs]
                status_msg = ""  # clear status on new selection
            except Exception:
                # User cancelled selection — keep previous selection
                pass

        # ── APPLY PLATES ──
        elif action == "APPLY":
            if not current_ids:
                status_msg = u"⚠ No beams selected — click 'Select Beams' first"
                continue

            symbol = win.selected_symbol
            if not symbol:
                status_msg = u"⚠ No plate family selected"
                continue

            # Execute placement inside a Transaction
            t = Transaction(doc, "Plate Snap — Place Embed Plates")
            t.Start()
            try:
                placed, skipped, new_ids = apply_plates(current_ids, symbol)
                t.Commit()
                placed_plate_ids.extend(new_ids)
                status_msg = u"✔ Plates placed: {}  |  Beams skipped: {}".format(
                    placed, skipped
                )
            except Exception as ex:
                if t.HasStarted():
                    t.RollBack()
                status_msg = u"✖ Transaction failed: {}".format(str(ex))

        # ── RESET — Delete all placed plates + clear UI ──
        elif action == "RESET":
            if not placed_plate_ids:
                # Even with no plates, clear the beam list UI
                current_ids = []
                status_msg = u"↺ Nothing to reset"
                continue

            t = Transaction(doc, "Plate Snap — Reset (Delete Plates)")
            t.Start()
            try:
                deleted = 0
                for pid in placed_plate_ids:
                    try:
                        # Validate the ElementId still exists in the document
                        elem = doc.GetElement(pid)
                        if elem is not None:
                            doc.Delete(pid)
                            deleted += 1
                    except Exception:
                        pass
                t.Commit()
                placed_plate_ids = []
                current_ids = []  # Clear beam selection → UI shows placeholder
                status_msg = u"↺ Reset complete — {} plates deleted".format(deleted)
            except Exception as ex:
                if t.HasStarted():
                    t.RollBack()
                status_msg = u"✖ Reset failed: {}".format(str(ex))
