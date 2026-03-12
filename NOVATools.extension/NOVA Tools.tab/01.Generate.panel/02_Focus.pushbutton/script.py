# -*- coding: utf-8 -*-
__title__ = "Focus"
__author__ = "Your Name"
"""Focus Model — Override transparency by Category & Type
RadioButton category + Select All + CheckBox types + Transparency slider
Settings persist between sessions via pyrevit config
Revit 2024-2026 (ElementId.Value only — no .IntegerValue)
"""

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

import System
from System.Windows.Controls import CheckBox, TextBlock
from System.Windows import Thickness

# ==============================================================================
# Config (persistent)
# ==============================================================================
cfg = script.get_config()


def _load_list(key):
    try:
        raw = getattr(cfg, key, "")
        if raw:
            return [s.strip() for s in raw.split(",") if s.strip()]
    except Exception:
        pass
    return []


def _save_list(key, items):
    setattr(cfg, key, ",".join(items))


# ==============================================================================
# Constants
# ==============================================================================
CATEGORIES = OrderedDict([
    ("foundation", DB.BuiltInCategory.OST_StructuralFoundation),
    ("column",     DB.BuiltInCategory.OST_StructuralColumns),
    ("beam",       DB.BuiltInCategory.OST_StructuralFraming),
    ("floor",      DB.BuiltInCategory.OST_Floors),
])

# ==============================================================================
# Data
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc


class TypeInfo(object):
    __slots__ = ["TypeName", "ElementIds", "CatKey"]
    def __init__(self, tn, cat_key):
        self.TypeName   = tn
        self.CatKey     = cat_key
        self.ElementIds = []


def collect_types(cat_key, bic):
    elems = DB.FilteredElementCollector(doc) \
        .OfCategory(bic) \
        .WhereElementIsNotElementType() \
        .ToElements()

    type_map = OrderedDict()
    for el in elems:
        tn = el.Name or "N/A"
        if tn not in type_map:
            type_map[tn] = TypeInfo(tn, cat_key)
        type_map[tn].ElementIds.append(el.Id)

    return list(type_map.values())


# Pre-collect
all_types = {}
for key, bic in CATEGORIES.items():
    all_types[key] = collect_types(key, bic)


# ==============================================================================
# WPF Window
# ==============================================================================
class FocusWindow(forms.WPFWindow):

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

        self._type_checkboxes = []
        self._loading = True
        self._restore_settings()
        self._loading = False

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _restore_settings(self):
        # Category
        saved_cat = getattr(cfg, "selected_cat", "foundation")
        if saved_cat == "column":
            self.cat_column.IsChecked = True
        elif saved_cat == "beam":
            self.cat_beam.IsChecked = True
        elif saved_cat == "floor":
            self.cat_floor.IsChecked = True
        else:
            self.cat_foundation.IsChecked = True

        # Transparency
        try:
            self.sld_transparency.Value = int(getattr(cfg, "transparency", 50))
        except Exception:
            self.sld_transparency.Value = 50

        # Build types
        self._rebuild_type_list()

        # Restore checked types
        saved_types = _load_list("checked_types")
        if saved_types:
            for cb, ti in self._type_checkboxes:
                if ti.TypeName in saved_types:
                    cb.IsChecked = True

    def _save_settings(self):
        cfg.selected_cat = self._active_cat()

        checked = []
        for cb, ti in self._type_checkboxes:
            if cb.IsChecked:
                checked.append(ti.TypeName)
        _save_list("checked_types", checked)

        cfg.transparency = int(self.sld_transparency.Value)
        script.save_config()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _active_cat(self):
        if self.cat_foundation.IsChecked:
            return "foundation"
        if self.cat_column.IsChecked:
            return "column"
        if self.cat_beam.IsChecked:
            return "beam"
        if self.cat_floor.IsChecked:
            return "floor"
        return "foundation"

    def _rebuild_type_list(self):
        self.pnl_types.Children.Clear()
        self._type_checkboxes = []

        cat_key = self._active_cat()
        types = all_types.get(cat_key, [])

        if not types:
            lbl = TextBlock()
            lbl.Text = "(No elements in this category)"
            lbl.FontSize = 11.5
            lbl.Foreground = System.Windows.Media.SolidColorBrush(
                System.Windows.Media.Color.FromRgb(137, 153, 171)
            )
            lbl.Margin = Thickness(4, 4, 4, 4)
            self.pnl_types.Children.Add(lbl)
            return

        for ti in types:
            cb = CheckBox()
            cb.Content = "  {} ({})".format(ti.TypeName, len(ti.ElementIds))
            cb.FontSize = 12
            cb.Margin = Thickness(2, 2, 2, 2)
            cb.Foreground = System.Windows.Media.SolidColorBrush(
                System.Windows.Media.Color.FromRgb(61, 79, 99)
            )
            self.pnl_types.Children.Add(cb)
            self._type_checkboxes.append((cb, ti))

    def _get_checked_ids(self):
        ids = []
        for cb, ti in self._type_checkboxes:
            if cb.IsChecked:
                ids.extend(ti.ElementIds)
        return ids

    def _get_all_ids(self):
        ids = []
        for cb, ti in self._type_checkboxes:
            ids.extend(ti.ElementIds)
        return ids

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def cat_changed(self, sender, e):
        if self._loading:
            return
        self.chk_select_all.IsChecked = False
        self._rebuild_type_list()

    def select_all_changed(self, sender, e):
        """Toggle all type checkboxes."""
        if self._loading:
            return
        checked = (self.chk_select_all.IsChecked == True)
        for cb, ti in self._type_checkboxes:
            cb.IsChecked = checked

    def sld_changed(self, sender, e):
        try:
            val = int(self.sld_transparency.Value)
            self.txt_transparency_val.Text = "{} %".format(val)
        except Exception:
            pass

    def btn_apply_click(self, sender, e):
        ids = self._get_checked_ids()
        if not ids:
            return

        transparency = int(self.sld_transparency.Value)

        t = DB.Transaction(doc, "NOVA Focus - Apply")
        t.Start()
        try:
            view = doc.ActiveView
            for eid in ids:
                override = view.GetElementOverrides(eid)
                override.SetSurfaceTransparency(transparency)
                view.SetElementOverrides(eid, override)
            t.Commit()
        except Exception:
            t.RollBack()

        self._save_settings()

    def btn_reset_click(self, sender, e):
        ids = self._get_all_ids()
        if not ids:
            return

        t = DB.Transaction(doc, "NOVA Focus - Reset")
        t.Start()
        try:
            view = doc.ActiveView
            for eid in ids:
                override = view.GetElementOverrides(eid)
                override.SetSurfaceTransparency(0)
                view.SetElementOverrides(eid, override)
            t.Commit()
        except Exception:
            t.RollBack()

        self.sld_transparency.Value = 0

    def btn_close_click(self, sender, e):
        self.Close()


# ==============================================================================
# Main
# ==============================================================================
if __name__ == "__main__":
    window = FocusWindow()
    window.ShowDialog()