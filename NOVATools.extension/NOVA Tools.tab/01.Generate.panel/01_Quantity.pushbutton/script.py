# -*- coding: utf-8 -*-
"""NOVA Quantity — Structural Quantity Takeoff
ดึงข้อมูล 4 หมวดโครงสร้าง (Foundation, Column, Beam, Floor)
สรุปปริมาณตาม Type พร้อม Select ชิ้นงานใน Revit
ใช้งานบน Revit 2024-2026 (ElementId.Value — ห้ามใช้ .IntegerValue)
"""
__title__ = "Quantity"
__author__ = "Your Name"

# ==============================================================================
# Imports
# ==============================================================================
import os
from collections import OrderedDict

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script
from System.Collections.Generic import List

# ==============================================================================
# Constants
# ==============================================================================
FT_TO_M   = 0.3048
FT3_TO_M3 = FT_TO_M ** 3

CATEGORIES = OrderedDict([
    ("foundation", DB.BuiltInCategory.OST_StructuralFoundation),
    ("column",     DB.BuiltInCategory.OST_StructuralColumns),
    ("beam",       DB.BuiltInCategory.OST_StructuralFraming),
    ("floor",      DB.BuiltInCategory.OST_Floors),
])


# ==============================================================================
# Data class
# ==============================================================================
class TypeGroup(object):
    __slots__ = ["TypeName", "Count", "TotalVolM3", "ThicknessM", "ElementIds"]
    def __init__(self, type_name):
        self.TypeName    = type_name
        self.Count       = 0
        self.TotalVolM3  = 0.0
        self.ThicknessM  = 0.0
        self.ElementIds  = []


# ==============================================================================
# Data collection (optimized)
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc

BIP_VOL       = DB.BuiltInParameter.HOST_VOLUME_COMPUTED
BIP_THICKNESS = DB.BuiltInParameter.FLOOR_ATTR_THICKNESS_PARAM


def collect_category(bic):
    elems = DB.FilteredElementCollector(doc) \
        .OfCategory(bic) \
        .WhereElementIsNotElementType() \
        .ToElements()

    group_map = OrderedDict()

    for el in elems:
        tn = el.Name or "N/A"
        if tn not in group_map:
            group_map[tn] = TypeGroup(tn)

        g = group_map[tn]
        g.Count += 1
        g.ElementIds.append(el.Id)

        # Volume
        try:
            vp = el.get_Parameter(BIP_VOL)
            if vp and vp.HasValue:
                g.TotalVolM3 += vp.AsDouble() * FT3_TO_M3
        except Exception:
            pass

        # Floor thickness (same for all instances of same type)
        if g.ThicknessM == 0.0:
            try:
                tp = el.get_Parameter(BIP_THICKNESS)
                if tp and tp.HasValue:
                    g.ThicknessM = tp.AsDouble() * FT_TO_M
            except Exception:
                pass

    groups = list(group_map.values())
    total_count = sum(g.Count for g in groups)
    total_vol   = sum(g.TotalVolM3 for g in groups)
    return total_count, total_vol, groups


# Pre-collect all at once
all_data = {}
for cat_key, bic in CATEGORIES.items():
    all_data[cat_key] = collect_category(bic)


# ==============================================================================
# WPF Window
# ==============================================================================
class NovaQuantityWindow(forms.WPFWindow):

    def __init__(self):
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)

        # Icon (safe)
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

        self._current_cat = "foundation"
        self._current_groups = []
        self._refresh_view()

    # ------------------------------------------------------------------
    def _active_cat_key(self):
        if self.tab_foundation.IsChecked:
            return "foundation"
        if self.tab_column.IsChecked:
            return "column"
        if self.tab_beam.IsChecked:
            return "beam"
        if self.tab_floor.IsChecked:
            return "floor"
        return "foundation"

    def _refresh_view(self):
        self._current_cat = self._active_cat_key()
        count, vol, groups = all_data[self._current_cat]
        self._current_groups = groups

        # Summary
        self.txt_total_count.Text  = str(count)
        self.txt_total_volume.Text = "{:.2f} m\xb3".format(vol)

        # ComboBox - pre-built list
        if groups:
            self.cmb_type.ItemsSource = [g.TypeName for g in groups]
            self.cmb_type.SelectedIndex = 0
        else:
            self.cmb_type.ItemsSource = ["(No elements found)"]
            self.cmb_type.SelectedIndex = 0
            self._clear_details()

        # Thickness row
        if self._current_cat == "floor":
            self.txt_dt_extra_label.Text = "Thickness"
        else:
            self.txt_dt_extra_label.Text = ""
            self.txt_dt_extra_value.Text = ""

    def _clear_details(self):
        self.txt_dt_type.Text        = u"\u2014"
        self.txt_dt_count.Text       = u"\u2014"
        self.txt_dt_volume.Text      = u"\u2014"
        self.txt_dt_extra_value.Text = u"\u2014"
        self.txt_dt_ids_info.Text    = ""

    def _show_type_detail(self, g):
        self.txt_dt_type.Text   = g.TypeName
        self.txt_dt_count.Text  = str(g.Count)
        self.txt_dt_volume.Text = "{:.2f} m\xb3".format(g.TotalVolM3)

        if self._current_cat == "floor":
            self.txt_dt_extra_value.Text = "{:.2f} m".format(g.ThicknessM)

        self.txt_dt_ids_info.Text = "{} elements available for selection".format(g.Count)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def tab_changed(self, sender, e):
        self._refresh_view()

    def cmb_type_changed(self, sender, e):
        idx = self.cmb_type.SelectedIndex
        if idx < 0 or idx >= len(self._current_groups):
            self._clear_details()
            return
        self._show_type_detail(self._current_groups[idx])

    def btn_select_click(self, sender, e):
        idx = self.cmb_type.SelectedIndex
        if idx < 0 or idx >= len(self._current_groups):
            forms.alert("Please select a Type first.",
                        title="NOVA Quantity", warn_icon=True)
            return

        g = self._current_groups[idx]
        if not g.ElementIds:
            forms.alert("No elements found for this Type.",
                        title="NOVA Quantity", warn_icon=True)
            return

        id_list = List[DB.ElementId](g.ElementIds)
        uidoc.Selection.SetElementIds(id_list)
        self.Close()

    def btn_close_click(self, sender, e):
        self.Close()


# ==============================================================================
# Main
# ==============================================================================
if __name__ == "__main__":
    window = NovaQuantityWindow()
    window.ShowDialog()