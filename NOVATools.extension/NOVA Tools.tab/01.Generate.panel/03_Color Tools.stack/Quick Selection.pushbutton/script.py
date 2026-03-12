# -*- coding: utf-8 -*-
__title__ = "Quick Select"
__author__ = "Your Name"
"""NOVA Quick Selection — Filter by Category & Type
TreeView with CheckBox hierarchy + Select / Isolate / Hide / Reset
Revit 2024-2026 (ElementId.Value only — no .IntegerValue)
Optimized: ElementMulticategoryFilter, no Transaction on Select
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

# ==============================================================================
# Constants
# ==============================================================================
CATEGORIES = OrderedDict([
    ("Floors",                   DB.BuiltInCategory.OST_Floors),
    ("Structural Columns",       DB.BuiltInCategory.OST_StructuralColumns),
    ("Structural Foundations",   DB.BuiltInCategory.OST_StructuralFoundation),
    ("Structural Framing",       DB.BuiltInCategory.OST_StructuralFraming),
    ("Walls",                    DB.BuiltInCategory.OST_Walls),
])


# ==============================================================================
# Data classes for TreeView
# ==============================================================================
class TypeNode(object):
    __slots__ = ["TypeName", "IsChecked", "ElementIds"]
    def __init__(self, type_name):
        self.TypeName   = type_name
        self.IsChecked  = False
        self.ElementIds = []


class CategoryNode(object):
    __slots__ = ["CatName", "IsChecked", "Types"]
    def __init__(self, cat_name):
        self.CatName   = cat_name
        self.IsChecked = False
        self.Types     = []


# ==============================================================================
# Data collection — single multi-category query (FAST)
# ==============================================================================
doc   = revit.doc
uidoc = revit.uidoc


def build_tree_data():
    """ดึง Element ทั้ง 5 หมวดด้วย ElementMulticategoryFilter ครั้งเดียว"""
    # สร้าง multi-category filter
    bic_list = List[DB.BuiltInCategory]()
    for bic in CATEGORIES.values():
        bic_list.Add(bic)

    multi_filter = DB.ElementMulticategoryFilter(bic_list)

    all_elems = DB.FilteredElementCollector(doc) \
        .WherePasses(multi_filter) \
        .WhereElementIsNotElementType() \
        .ToElements()

    # จัดกลุ่มตาม Category > Type
    cat_map = OrderedDict()
    for cat_name in CATEGORIES:
        cat_map[cat_name] = OrderedDict()

    # Map BuiltInCategory int → cat_name
    bic_to_name = {}
    for cat_name, bic in CATEGORIES.items():
        bic_to_name[int(bic)] = cat_name

    for el in all_elems:
        try:
            cat = el.Category
            if cat is None:
                continue
            bic_int = int(cat.Id.Value)
            cat_name = bic_to_name.get(bic_int)
            if cat_name is None:
                continue
        except Exception:
            continue

        tn = el.Name or "N/A"
        type_map = cat_map[cat_name]
        if tn not in type_map:
            type_map[tn] = TypeNode(tn)
        type_map[tn].ElementIds.append(el.Id)

    # Build tree
    tree = []
    for cat_name, type_map in cat_map.items():
        if not type_map:
            continue
        cat_node = CategoryNode(cat_name)
        cat_node.Types = list(type_map.values())
        tree.append(cat_node)

    return tree


tree_data = build_tree_data()


# ==============================================================================
# WPF helpers — build TreeView items (code-behind, no XAML templates)
# ==============================================================================
import System
from System.Windows.Controls import TreeViewItem, CheckBox, StackPanel, TextBlock
from System.Windows import Thickness


def _on_type_check(sender, e):
    cb = sender
    cb.Tag.IsChecked = (cb.IsChecked == True)


def _on_cat_check(sender, e):
    cb = sender
    checked = (cb.IsChecked == True)
    cb.Tag.IsChecked = checked
    tvi = cb.DataContext
    if tvi:
        for child_tvi in tvi.Items:
            child_cb = child_tvi.Header.Children[0]
            child_cb.IsChecked = checked
            child_cb.Tag.IsChecked = checked


def build_tree_view_items():
    items = []
    for cat_node in tree_data:
        cat_tvi = TreeViewItem()
        cat_tvi.IsExpanded = False
        cat_tvi.Margin = Thickness(0, 2, 0, 2)

        cat_sp = StackPanel()
        cat_sp.Orientation = System.Windows.Controls.Orientation.Horizontal

        cat_cb = CheckBox()
        cat_cb.Tag = cat_node
        cat_cb.Margin = Thickness(0, 0, 6, 0)
        cat_cb.VerticalAlignment = System.Windows.VerticalAlignment.Center
        cat_cb.Checked   += _on_cat_check
        cat_cb.Unchecked += _on_cat_check
        cat_cb.DataContext = cat_tvi

        cat_lbl = TextBlock()
        cat_lbl.Text = cat_node.CatName
        cat_lbl.FontWeight = System.Windows.FontWeights.SemiBold
        cat_lbl.FontSize = 13
        cat_lbl.VerticalAlignment = System.Windows.VerticalAlignment.Center

        cat_sp.Children.Add(cat_cb)
        cat_sp.Children.Add(cat_lbl)
        cat_tvi.Header = cat_sp

        for type_node in cat_node.Types:
            type_tvi = TreeViewItem()
            type_tvi.Margin = Thickness(0, 1, 0, 1)

            type_sp = StackPanel()
            type_sp.Orientation = System.Windows.Controls.Orientation.Horizontal

            type_cb = CheckBox()
            type_cb.Tag = type_node
            type_cb.Margin = Thickness(0, 0, 6, 0)
            type_cb.VerticalAlignment = System.Windows.VerticalAlignment.Center
            type_cb.Checked   += _on_type_check
            type_cb.Unchecked += _on_type_check

            type_lbl = TextBlock()
            type_lbl.Text = "{} ({})".format(type_node.TypeName, len(type_node.ElementIds))
            type_lbl.FontSize = 12.5
            type_lbl.VerticalAlignment = System.Windows.VerticalAlignment.Center

            type_sp.Children.Add(type_cb)
            type_sp.Children.Add(type_lbl)
            type_tvi.Header = type_sp

            cat_tvi.Items.Add(type_tvi)

        items.append(cat_tvi)
    return items


# ==============================================================================
# Collect checked element IDs
# ==============================================================================
def get_checked_ids():
    ids = []
    for cat_node in tree_data:
        for type_node in cat_node.Types:
            if type_node.IsChecked:
                ids.extend(type_node.ElementIds)
    return ids


# ==============================================================================
# WPF Window
# ==============================================================================
class NovaSelectionWindow(forms.WPFWindow):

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

        # Populate TreeView
        for item in build_tree_view_items():
            self.tree_categories.Items.Add(item)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def btn_select_click(self, sender, e):
        """Select — NO Transaction (uidoc.Selection works outside Transaction)"""
        ids = get_checked_ids()
        if not ids:
            forms.alert("Please check at least one Type.",
                        title="NOVA Quick Selection", warn_icon=True)
            return
        id_list = List[DB.ElementId](ids)
        uidoc.Selection.SetElementIds(id_list)
        self.Close()

    def btn_isolate_click(self, sender, e):
        """Isolate — requires Transaction"""
        ids = get_checked_ids()
        if not ids:
            forms.alert("Please check at least one Type.",
                        title="NOVA Quick Selection", warn_icon=True)
            return
        id_list = List[DB.ElementId](ids)
        t = DB.Transaction(doc, "NOVA Isolate")
        t.Start()
        try:
            doc.ActiveView.IsolateElementsTemporary(id_list)
            t.Commit()
        except Exception:
            t.RollBack()
        self.Close()

    def btn_hide_click(self, sender, e):
        """Hide — requires Transaction"""
        ids = get_checked_ids()
        if not ids:
            forms.alert("Please check at least one Type.",
                        title="NOVA Quick Selection", warn_icon=True)
            return
        id_list = List[DB.ElementId](ids)
        t = DB.Transaction(doc, "NOVA Hide")
        t.Start()
        try:
            doc.ActiveView.HideElementsTemporary(id_list)
            t.Commit()
        except Exception:
            t.RollBack()
        self.Close()

    def btn_reset_click(self, sender, e):
        """Reset view — requires Transaction"""
        t = DB.Transaction(doc, "NOVA Reset")
        t.Start()
        try:
            doc.ActiveView.DisableTemporaryViewMode(
                DB.TemporaryViewMode.TemporaryHideIsolate
            )
            t.Commit()
        except Exception:
            t.RollBack()

    def btn_close_click(self, sender, e):
        """Close — immediate, no delay"""
        self.Close()


# ==============================================================================
# Main
# ==============================================================================
if __name__ == "__main__":
    window = NovaSelectionWindow()
    window.ShowDialog()