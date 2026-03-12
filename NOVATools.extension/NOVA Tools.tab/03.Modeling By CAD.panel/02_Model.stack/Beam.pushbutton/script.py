# -*- coding: utf-8 -*-
__title__ = "Auto Dimension"
__author__ = "NOVA Tools"
"""Auto Dimension v2 — Automated grid-to-grid dimensioning for floor plans
2-column UI, DimensionType selector, Pick Position, Delete dimensions.
Revit 2024-2026 (ElementId.Value only — no .IntegerValue)
"""

# ==============================================================================
# Imports
# ==============================================================================
import os
import math

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script
from Autodesk.Revit.UI.Selection import ObjectSnapTypes

import System
from System.Windows.Controls import (
    CheckBox, TextBlock, StackPanel as WpfStackPanel, ComboBoxItem
)
from System.Windows import (
    Thickness, HorizontalAlignment, VerticalAlignment
)
from System.Windows.Media import SolidColorBrush, Color as WpfColor

# ==============================================================================
# Data
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc

# Offset distances (feet) for dimension lines from grid bounding box
INDIVIDUAL_OFFSET = 3.0
OVERALL_OFFSET    = 5.5


# ==============================================================================
# ViewItem — data class for each floor plan view
# ==============================================================================
class ViewItem(object):
    """Holds view info plus UI state."""
    __slots__ = ["Name", "ViewElement", "IsSelected", "HasDimensions",
                 "CheckBox", "StatusText"]

    def __init__(self, view_element):
        self.ViewElement   = view_element
        self.Name          = view_element.Name
        self.IsSelected    = False
        self.HasDimensions = False
        self.CheckBox      = None
        self.StatusText    = None


# ==============================================================================
# Collect Floor Plan Views
# ==============================================================================
def collect_plan_views():
    """Return list of ViewItem for all non-template ViewPlans."""
    collector = (
        DB.FilteredElementCollector(doc)
        .OfClass(DB.ViewPlan)
        .ToElements()
    )
    items = []
    for v in collector:
        if v.IsTemplate:
            continue
        vi = ViewItem(v)
        vi.HasDimensions = _check_has_dimensions(v)
        items.append(vi)

    items.sort(key=lambda x: x.Name)
    return items


def _check_has_dimensions(view):
    """Return True if the view already contains at least one Dimension."""
    try:
        dims = (
            DB.FilteredElementCollector(doc, view.Id)
            .OfCategory(DB.BuiltInCategory.OST_Dimensions)
            .WhereElementIsNotElementType()
            .FirstElement()
        )
        return dims is not None
    except Exception:
        return False


# ==============================================================================
# Collect Linear DimensionTypes
# ==============================================================================
def collect_linear_dim_types():
    """Return list of (DimensionType element, name) for Linear style."""
    collector = (
        DB.FilteredElementCollector(doc)
        .OfClass(DB.DimensionType)
        .ToElements()
    )
    result = []
    for dt in collector:
        try:
            if dt.StyleType == DB.DimensionStyleType.Linear:
                name = dt.get_Parameter(
                    DB.BuiltInParameter.ALL_MODEL_TYPE_NAME
                ).AsString()
                if not name:
                    name = "Unnamed"
                result.append((dt, name))
        except Exception:
            continue

    result.sort(key=lambda x: x[1])
    return result


# ==============================================================================
# Grid helpers
# ==============================================================================
def _get_grids(view):
    """Collect all Grid elements visible in the given view."""
    return list(
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Grids)
        .WhereElementIsNotElementType()
        .ToElements()
    )


def _classify_grids(grids):
    """Separate grids into X-direction and Y-direction groups.

    X-direction grids: horizontal lines → dimensioned vertically
    Y-direction grids: vertical lines   → dimensioned horizontally

    Returns (x_grids, y_grids) — each item is (grid, curve, midpoint).
    """
    x_grids = []
    y_grids = []

    for grid in grids:
        curve = grid.Curve
        if curve is None:
            continue

        start = curve.GetEndPoint(0)
        end   = curve.GetEndPoint(1)
        dx = abs(end.X - start.X)
        dy = abs(end.Y - start.Y)
        mid = DB.XYZ((start.X + end.X) / 2.0,
                     (start.Y + end.Y) / 2.0,
                     (start.Z + end.Z) / 2.0)

        if dx >= dy:
            x_grids.append((grid, curve, mid))
        else:
            y_grids.append((grid, curve, mid))

    # Sort X-grids by Y coordinate (bottom to top)
    x_grids.sort(key=lambda g: g[2].Y)
    # Sort Y-grids by X coordinate (left to right)
    y_grids.sort(key=lambda g: g[2].X)

    return x_grids, y_grids


def _compute_grid_bbox(grids_info):
    """Compute bounding box from a list of (grid, curve, midpoint)."""
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")

    for _, curve, _ in grids_info:
        for i in range(2):
            pt = curve.GetEndPoint(i)
            if pt.X < min_x:
                min_x = pt.X
            if pt.X > max_x:
                max_x = pt.X
            if pt.Y < min_y:
                min_y = pt.Y
            if pt.Y > max_y:
                max_y = pt.Y

    return min_x, min_y, max_x, max_y


# ==============================================================================
# Create Dimensions
# ==============================================================================
def _create_grid_dimensions(view, dim_type, picked_point):
    """Create individual + overall grid dimensions for the given view.

    dim_type:     DimensionType element or None (use default)
    picked_point: XYZ from Pick Position or None (use auto offset)

    Horizontal dims placed ABOVE the grids (max_y + offset).
    Vertical dims placed to the LEFT of the grids (min_x - offset).
    """
    grids = _get_grids(view)
    if not grids:
        return False

    x_grids, y_grids = _classify_grids(grids)

    if not x_grids and not y_grids:
        return False

    # Get overall bounding box of ALL grids
    all_info = x_grids + y_grids
    min_x, min_y, max_x, max_y = _compute_grid_bbox(all_info)

    # Determine offsets from picked point or use defaults
    if picked_point:
        # Use picked point Y for horizontal dim offset (above)
        horiz_dim_y = picked_point.Y
        # Use picked point X for vertical dim offset (left)
        vert_dim_x = picked_point.X
        horiz_overall_y = horiz_dim_y + (OVERALL_OFFSET - INDIVIDUAL_OFFSET)
        vert_overall_x  = vert_dim_x - (OVERALL_OFFSET - INDIVIDUAL_OFFSET)
    else:
        horiz_dim_y     = max_y + INDIVIDUAL_OFFSET
        horiz_overall_y = max_y + OVERALL_OFFSET
        vert_dim_x      = min_x - INDIVIDUAL_OFFSET
        vert_overall_x  = min_x - OVERALL_OFFSET

    created = False

    # ── Y-direction grids (vertical lines) → horizontal dimension ABOVE ──
    if len(y_grids) >= 2:
        ref_array = DB.ReferenceArray()
        for grid, curve, mid in y_grids:
            ref_array.Append(DB.Reference(grid))

        line_start = DB.XYZ(y_grids[0][2].X, horiz_dim_y, 0)
        line_end   = DB.XYZ(y_grids[-1][2].X, horiz_dim_y, 0)
        dim_line   = DB.Line.CreateBound(line_start, line_end)

        try:
            if dim_type:
                doc.Create.NewDimension(view, dim_line, ref_array, dim_type)
            else:
                doc.Create.NewDimension(view, dim_line, ref_array)
            created = True
        except Exception:
            pass

        # Overall dimension (first to last — further offset)
        if len(y_grids) >= 3:
            overall_ref = DB.ReferenceArray()
            overall_ref.Append(DB.Reference(y_grids[0][0]))
            overall_ref.Append(DB.Reference(y_grids[-1][0]))

            ov_start = DB.XYZ(y_grids[0][2].X, horiz_overall_y, 0)
            ov_end   = DB.XYZ(y_grids[-1][2].X, horiz_overall_y, 0)
            ov_line  = DB.Line.CreateBound(ov_start, ov_end)

            try:
                if dim_type:
                    doc.Create.NewDimension(view, ov_line, overall_ref, dim_type)
                else:
                    doc.Create.NewDimension(view, ov_line, overall_ref)
            except Exception:
                pass

    # ── X-direction grids (horizontal lines) → vertical dimension LEFT ──
    if len(x_grids) >= 2:
        ref_array = DB.ReferenceArray()
        for grid, curve, mid in x_grids:
            ref_array.Append(DB.Reference(grid))

        line_start = DB.XYZ(vert_dim_x, x_grids[0][2].Y, 0)
        line_end   = DB.XYZ(vert_dim_x, x_grids[-1][2].Y, 0)
        dim_line   = DB.Line.CreateBound(line_start, line_end)

        try:
            if dim_type:
                doc.Create.NewDimension(view, dim_line, ref_array, dim_type)
            else:
                doc.Create.NewDimension(view, dim_line, ref_array)
            created = True
        except Exception:
            pass

        # Overall dimension (first to last — further offset)
        if len(x_grids) >= 3:
            overall_ref = DB.ReferenceArray()
            overall_ref.Append(DB.Reference(x_grids[0][0]))
            overall_ref.Append(DB.Reference(x_grids[-1][0]))

            ov_start = DB.XYZ(vert_overall_x, x_grids[0][2].Y, 0)
            ov_end   = DB.XYZ(vert_overall_x, x_grids[-1][2].Y, 0)
            ov_line  = DB.Line.CreateBound(ov_start, ov_end)

            try:
                if dim_type:
                    doc.Create.NewDimension(view, ov_line, overall_ref, dim_type)
                else:
                    doc.Create.NewDimension(view, ov_line, overall_ref)
            except Exception:
                pass

    return created


# ==============================================================================
# Delete Dimensions in View
# ==============================================================================
def _delete_dimensions_in_view(view):
    """Delete ALL dimensions in the given view. Returns True if any deleted."""
    dims = (
        DB.FilteredElementCollector(doc, view.Id)
        .OfCategory(DB.BuiltInCategory.OST_Dimensions)
        .WhereElementIsNotElementType()
        .ToElementIds()
    )
    if not dims or dims.Count == 0:
        return False

    for dim_id in dims:
        try:
            doc.Delete(dim_id)
        except Exception:
            pass
    return True


# ==============================================================================
# WPF Window
# ==============================================================================
class AutoDimensionWindow(forms.WPFWindow):

    def __init__(self):
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)

        # Icon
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

        self._view_items = []
        self._dim_types  = []        # list of (DimensionType, name)
        self._picked_point = None    # XYZ from Pick Position
        self._loading = True

        self._build_dim_type_combo()
        self._build_view_list()

        self._loading = False

    # ------------------------------------------------------------------
    # Build DimensionType ComboBox
    # ------------------------------------------------------------------
    def _build_dim_type_combo(self):
        """Populate cmb_dim_type with linear DimensionTypes."""
        self._dim_types = collect_linear_dim_types()
        self.cmb_dim_type.Items.Clear()

        for dt, name in self._dim_types:
            item = ComboBoxItem()
            item.Content = name
            item.Tag = dt
            self.cmb_dim_type.Items.Add(item)

        # Select the first one by default
        if self.cmb_dim_type.Items.Count > 0:
            self.cmb_dim_type.SelectedIndex = 0

    # ------------------------------------------------------------------
    # Build view list UI
    # ------------------------------------------------------------------
    def _build_view_list(self):
        """Populate pnl_views with checkboxes for each floor plan."""
        self.pnl_views.Children.Clear()
        self._view_items = collect_plan_views()

        if not self._view_items:
            lbl = TextBlock()
            lbl.Text = "(No floor plan views found)"
            lbl.FontSize = 11.5
            lbl.Foreground = SolidColorBrush(
                WpfColor.FromRgb(137, 153, 171)
            )
            lbl.Margin = Thickness(4, 4, 4, 4)
            self.pnl_views.Children.Add(lbl)
            return

        for vi in self._view_items:
            row = WpfStackPanel()
            row.Orientation = System.Windows.Controls.Orientation.Horizontal
            row.Margin = Thickness(2, 2, 2, 2)

            # CheckBox with view name
            cb = CheckBox()
            cb.Content = vi.Name
            cb.FontSize = 12
            cb.Foreground = SolidColorBrush(
                WpfColor.FromRgb(61, 79, 99)
            )
            cb.VerticalAlignment = VerticalAlignment.Center
            cb.Width = 300
            vi.CheckBox = cb

            # Status indicator "✓"
            status = TextBlock()
            status.FontSize = 12
            status.FontWeight = System.Windows.FontWeights.SemiBold
            status.VerticalAlignment = VerticalAlignment.Center
            status.Margin = Thickness(6, 0, 0, 0)
            status.Foreground = SolidColorBrush(
                WpfColor.FromRgb(39, 174, 96)   # StatusGreen
            )
            status.Text = u"✓" if vi.HasDimensions else ""
            vi.StatusText = status

            row.Children.Add(cb)
            row.Children.Add(status)
            self.pnl_views.Children.Add(row)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _get_selected_dim_type(self):
        """Return the selected DimensionType element, or None."""
        sel = self.cmb_dim_type.SelectedItem
        if sel and hasattr(sel, "Tag"):
            return sel.Tag
        return None

    def _get_selected_views(self):
        """Return list of ViewItem where the checkbox is checked."""
        return [vi for vi in self._view_items
                if vi.CheckBox and vi.CheckBox.IsChecked]


    def _refresh_view_status(self, vi):
        """Re-check HasDimensions and update the UI indicator."""
        vi.HasDimensions = _check_has_dimensions(vi.ViewElement)
        if vi.StatusText:
            vi.StatusText.Text = u"✓" if vi.HasDimensions else ""

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def select_all_changed(self, sender, e):
        """Toggle all view checkboxes."""
        if self._loading:
            return
        checked = (self.chk_select_all.IsChecked == True)
        for vi in self._view_items:
            if vi.CheckBox:
                vi.CheckBox.IsChecked = checked

    def btn_pick_click(self, sender, e):
        """Pick a reference point in the active view for dimension offset."""
        try:
            self.Hide()
            picked = uidoc.Selection.PickPoint(
                ObjectSnapTypes.None,
                u"คลิก 1 ครั้งบนพื้นที่ว่าง ด้านบนของโมเดล เพื่อกำหนดระยะห่างของเส้น Dimension"
            )
            self._picked_point = picked
        except Exception:
            # User cancelled or error — keep previous point
            pass
        finally:
            self.ShowDialog()

    def btn_apply_click(self, sender, e):
        """Apply grid dimensions to all selected views (silent)."""
        selected = self._get_selected_views()
        if not selected:
            return

        dim_type = self._get_selected_dim_type()

        for vi in selected:
            view = vi.ViewElement
            t = DB.Transaction(doc, "NOVA Auto Dimension")
            t.Start()
            try:
                _create_grid_dimensions(
                    view, dim_type, self._picked_point
                )
                t.Commit()
                self._refresh_view_status(vi)
            except Exception:
                if t.HasStarted():
                    t.RollBack()

    def btn_delete_click(self, sender, e):
        """Delete all dimensions in selected views (silent)."""
        selected = self._get_selected_views()
        if not selected:
            return

        for vi in selected:
            view = vi.ViewElement
            t = DB.Transaction(doc, "NOVA Auto Dimension - Delete")
            t.Start()
            try:
                _delete_dimensions_in_view(view)
                t.Commit()
                self._refresh_view_status(vi)
            except Exception:
                if t.HasStarted():
                    t.RollBack()

    def btn_reset_click(self, sender, e):
        """Uncheck all view checkboxes and clear picked point."""
        self.chk_select_all.IsChecked = False
        for vi in self._view_items:
            if vi.CheckBox:
                vi.CheckBox.IsChecked = False
        self._picked_point = None

    def btn_close_click(self, sender, e):
        self.Close()


# ==============================================================================
# Main
# ==============================================================================
if __name__ == "__main__":
    window = AutoDimensionWindow()
    window.ShowDialog()
