# -*- coding: utf-8 -*-
__title__ = "Model color"
__author__ = "NOVA Tools"
"""Model Color — Override element color by Category & Type
RadioButton category + Select All + CheckBox types + 50-color Pantone palette
Revit 2024-2026 (ElementId.Value only — no .IntegerValue)
"""

# ==============================================================================
# Imports
# ==============================================================================
import os
import random
from collections import OrderedDict

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script
from System.Collections.Generic import List

import System
from System.Windows.Controls import (
    CheckBox, TextBlock, Border as WpfBorder, StackPanel as WpfStackPanel,
    Primitives
)
from System.Windows import (
    Thickness, HorizontalAlignment, VerticalAlignment, CornerRadius,
    GridLength, GridUnitType
)
from System.Windows.Input import Cursors
from System.Windows.Media import (
    SolidColorBrush, Color as WpfColor, Colors
)
from System.Windows.Shapes import Ellipse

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
# 27 Pantone Colors of the Year (2000–2024)
# ==============================================================================
PANTONE_COLORS = [
    # ── Row 1: 2000–2008 ──
    "#9BB7D4",  # 2000 Cerulean
    "#C74375",  # 2001 Fuchsia Rose
    "#BF1932",  # 2002 True Red
    "#7BC4C4",  # 2003 Aqua Sky
    "#E2583E",  # 2004 Tigerlily
    "#53B0AE",  # 2005 Blue Turquoise
    "#DECDBE",  # 2006 Sand Dollar
    "#9B1B30",  # 2007 Chili Pepper
    "#5A5B9F",  # 2008 Blue Iris
    # ── Row 2: 2009–2016 (inc. dual) ──
    "#F0C05A",  # 2009 Mimosa
    "#45B5AA",  # 2010 Turquoise
    "#D94F70",  # 2011 Honeysuckle
    "#DD4124",  # 2012 Tangerine Tango
    "#009473",  # 2013 Emerald
    "#AD5E99",  # 2014 Radiant Orchid
    "#955251",  # 2015 Marsala
    "#F7CAC9",  # 2016 Rose Quartz
    "#92A8D1",  # 2016 Serenity
    # ── Row 3: 2017–2024 (inc. dual 2021) ──
    "#88B04B",  # 2017 Greenery
    "#5F4B8B",  # 2018 Ultra Violet
    "#FF6F61",  # 2019 Living Coral
    "#0F4C81",  # 2020 Classic Blue
    "#F5DF4D",  # 2021 Illuminating
    "#939597",  # 2021 Ultimate Gray
    "#6667AB",  # 2022 Very Peri
    "#BB2649",  # 2023 Viva Magenta
    "#FFBE98",  # 2024 Peach Fuzz
]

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
    """Holds type name, element IDs, assigned color, and UI references."""
    __slots__ = ["TypeName", "ElementIds", "CatKey",
                 "AssignedHex", "AssignedColorBrush", "Ellipse"]

    def __init__(self, tn, cat_key):
        self.TypeName   = tn
        self.CatKey     = cat_key
        self.ElementIds = []
        self.AssignedHex = None
        self.AssignedColorBrush = SolidColorBrush(
            WpfColor.FromRgb(210, 215, 220)       # light grey placeholder
        )
        self.Ellipse = None                        # set when UI is built


def collect_types(cat_key, bic):
    elems = (
        DB.FilteredElementCollector(doc)
        .OfCategory(bic)
        .WhereElementIsNotElementType()
        .ToElements()
    )

    type_map = OrderedDict()
    for el in elems:
        tn = el.Name or "N/A"
        if tn not in type_map:
            type_map[tn] = TypeInfo(tn, cat_key)
        type_map[tn].ElementIds.append(el.Id)

    return list(type_map.values())


# Pre-collect all types
all_types = {}
for key, bic in CATEGORIES.items():
    all_types[key] = collect_types(key, bic)


# ==============================================================================
# Helper: Find Solid Fill Pattern
# ==============================================================================
def get_solid_fill_pattern_id():
    """Return the ElementId of the <Solid fill> FillPatternElement."""
    collector = (
        DB.FilteredElementCollector(doc)
        .OfClass(DB.FillPatternElement)
        .ToElements()
    )
    for fpe in collector:
        fp = fpe.GetFillPattern()
        if fp and fp.IsSolidFill:
            return fpe.Id
    return None


def hex_to_db_color(hex_str):
    """Convert '#RRGGBB' to Autodesk.Revit.DB.Color(r, g, b)."""
    h = hex_str.lstrip("#")
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return DB.Color(r, g, b)


def hex_to_wpf_brush(hex_str):
    """Convert '#RRGGBB' to a WPF SolidColorBrush."""
    h = hex_str.lstrip("#")
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return SolidColorBrush(WpfColor.FromRgb(r, g, b))


def db_color_to_hex(c):
    """Convert Autodesk.Revit.DB.Color to '#RRGGBB'."""
    return "#{:02X}{:02X}{:02X}".format(c.Red, c.Green, c.Blue)


def is_valid_db_color(c):
    """Return True if a DB.Color is valid (not the invalid sentinel)."""
    try:
        return c is not None and c.IsValid
    except Exception:
        # Fallback: check if RGB are all 0 (could be valid black, but
        # combined with no pattern it usually means unset)
        return c is not None


# ==============================================================================
# WPF Window
# ==============================================================================
class ModelColorWindow(forms.WPFWindow):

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

        self._type_checkboxes = []      # list of (CheckBox, TypeInfo)
        self._selected_hex = None
        self._color_borders = []        # list of (outer_border, hex_str)
        self._used_colors = set()       # track hex strings that are in use
        self.current_selected_color = None   # DB.Color set by swatch click
        self._loading = True
        self._build_color_palette()
        self._restore_settings()
        self._loading = False

    # ------------------------------------------------------------------
    # Color Palette  (3×9 Pantone Colors of the Year)
    # ------------------------------------------------------------------
    def _build_color_palette(self):
        """Build 27 color swatch buttons inside pnl_colors UniformGrid."""
        self.pnl_colors.Children.Clear()
        self._color_borders = []

        for hex_color in PANTONE_COLORS:
            h = hex_color.lstrip("#")
            r = int(h[0:2], 16)
            g = int(h[2:4], 16)
            b = int(h[4:6], 16)

            # Outer border (selection ring)
            outer = WpfBorder()
            outer.Height = 28
            outer.Margin = Thickness(2, 2, 2, 2)
            outer.CornerRadius = CornerRadius(4)
            outer.BorderThickness = Thickness(2)
            outer.BorderBrush = SolidColorBrush(Colors.Transparent)
            outer.Cursor = Cursors.Hand
            outer.SnapsToDevicePixels = True

            # Inner color fill
            inner = WpfBorder()
            inner.CornerRadius = CornerRadius(3)
            inner.Background = SolidColorBrush(
                WpfColor.FromRgb(r, g, b)
            )

            outer.Child = inner
            outer.Tag = hex_color
            outer.MouseLeftButtonDown += self._color_clicked

            self.pnl_colors.Children.Add(outer)
            self._color_borders.append((outer, hex_color))

    def _color_clicked(self, sender, e):
        """Handle color swatch click — store as active DB.Color and update UI."""
        hex_color = sender.Tag
        self._selected_hex = hex_color
        self.current_selected_color = hex_to_db_color(hex_color)
        self._highlight_selected(hex_color)

        # Assign to all currently checked types (UI preview)
        brush = hex_to_wpf_brush(hex_color)
        for cb, ti in self._type_checkboxes:
            if cb.IsChecked:
                ti.AssignedHex = hex_color
                ti.AssignedColorBrush = brush
                if ti.Ellipse:
                    ti.Ellipse.Fill = brush

        # Mark used & refresh
        self._used_colors.add(hex_color)
        self._refresh_palette_used()
        self._update_apply_state()

        e.Handled = True  # prevent bubbling to clear_color_selection

    def _highlight_selected(self, hex_color):
        """Show a ring around the selected color swatch."""
        accent = SolidColorBrush(WpfColor.FromRgb(74, 127, 191))
        transparent = SolidColorBrush(Colors.Transparent)
        used_brush = SolidColorBrush(WpfColor.FromRgb(61, 79, 99))

        for border, bhex in self._color_borders:
            if bhex == hex_color:
                border.BorderBrush = accent
            elif bhex in self._used_colors:
                border.BorderBrush = used_brush
            else:
                border.BorderBrush = transparent

        self.txt_selected_color.Text = hex_color

    def _refresh_palette_used(self):
        """Update palette border highlights based on _used_colors set."""
        accent = SolidColorBrush(WpfColor.FromRgb(74, 127, 191))
        transparent = SolidColorBrush(Colors.Transparent)
        used_brush = SolidColorBrush(WpfColor.FromRgb(61, 79, 99))

        for border, bhex in self._color_borders:
            if bhex == self._selected_hex:
                border.BorderBrush = accent
            elif bhex in self._used_colors:
                border.BorderBrush = used_brush
            else:
                border.BorderBrush = transparent

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def _restore_settings(self):
        # Category
        saved_cat = getattr(cfg, "mc_selected_cat", "foundation")
        if saved_cat == "column":
            self.cat_column.IsChecked = True
        elif saved_cat == "beam":
            self.cat_beam.IsChecked = True
        elif saved_cat == "floor":
            self.cat_floor.IsChecked = True
        else:
            self.cat_foundation.IsChecked = True

        # Build types
        self._rebuild_type_list()

        # Restore checked types
        saved_types = _load_list("mc_checked_types")
        if saved_types:
            for cb, ti in self._type_checkboxes:
                if ti.TypeName in saved_types:
                    cb.IsChecked = True

        # Restore selected color
        saved_color = getattr(cfg, "mc_selected_color", "")
        if saved_color and saved_color in PANTONE_COLORS:
            self._selected_hex = saved_color
            self._highlight_selected(saved_color)

    def _save_settings(self):
        cfg.mc_selected_cat = self._active_cat()

        checked = []
        for cb, ti in self._type_checkboxes:
            if cb.IsChecked:
                checked.append(ti.TypeName)
        _save_list("mc_checked_types", checked)

        if self._selected_hex:
            cfg.mc_selected_color = self._selected_hex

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
        """Rebuild the type checkbox list with Ellipse color indicators.
        Also reads existing color overrides from Revit to restore ellipses."""
        self.pnl_types.Children.Clear()
        self._type_checkboxes = []

        cat_key = self._active_cat()
        types = all_types.get(cat_key, [])

        if not types:
            lbl = TextBlock()
            lbl.Text = "(No elements in this category)"
            lbl.FontSize = 11.5
            lbl.Foreground = SolidColorBrush(
                WpfColor.FromRgb(137, 153, 171)
            )
            lbl.Margin = Thickness(4, 4, 4, 4)
            self.pnl_types.Children.Add(lbl)
            self._update_apply_state()
            return

        view = doc.ActiveView

        for ti in types:
            # ── Read existing override color from Revit ──
            if ti.ElementIds:
                try:
                    ogs = view.GetElementOverrides(ti.ElementIds[0])
                    oc = ogs.SurfaceForegroundPatternColor
                    if is_valid_db_color(oc) and not (oc.Red == 0 and oc.Green == 0 and oc.Blue == 0
                            and ogs.SurfaceForegroundPatternId == DB.ElementId.InvalidElementId):
                        hex_c = db_color_to_hex(oc)
                        ti.AssignedHex = hex_c
                        ti.AssignedColorBrush = SolidColorBrush(
                            WpfColor.FromRgb(oc.Red, oc.Green, oc.Blue)
                        )
                        self._used_colors.add(hex_c)
                except Exception:
                    pass

            # Row: StackPanel(Horizontal) → Ellipse + CheckBox
            row = WpfStackPanel()
            row.Orientation = System.Windows.Controls.Orientation.Horizontal
            row.Margin = Thickness(2, 2, 2, 2)

            # Color indicator ellipse
            dot = Ellipse()
            dot.Width  = 14
            dot.Height = 14
            dot.Fill = ti.AssignedColorBrush
            dot.Margin = Thickness(0, 0, 6, 0)
            dot.VerticalAlignment = VerticalAlignment.Center
            ti.Ellipse = dot

            # Checkbox — type name only (no count)
            cb = CheckBox()
            cb.Content = ti.TypeName
            cb.FontSize = 12
            cb.Foreground = SolidColorBrush(
                WpfColor.FromRgb(61, 79, 99)
            )
            cb.VerticalAlignment = VerticalAlignment.Center

            row.Children.Add(dot)
            row.Children.Add(cb)
            self.pnl_types.Children.Add(row)
            self._type_checkboxes.append((cb, ti))

        # Refresh palette to show used colors
        self._refresh_palette_used()
        self._update_apply_state()

    def _get_checked_items(self):
        """Return list of (CheckBox, TypeInfo) that are checked."""
        return [(cb, ti) for cb, ti in self._type_checkboxes if cb.IsChecked]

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

    def _update_apply_state(self):
        """Enable Apply button if any type has an assigned color
        or a manual color is selected with checked types."""
        has_color = any(ti.AssignedHex for _, ti in self._type_checkboxes)
        has_manual = (self.current_selected_color is not None
                      and any(cb.IsChecked for cb, _ in self._type_checkboxes))
        try:
            self.btn_apply.IsEnabled = has_color or has_manual
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Apply helpers (shared by Apply & Random)
    # ------------------------------------------------------------------
    def _apply_color_to_ids(self, element_ids, hex_color):
        """Apply color override to a list of element IDs.
        🔥 CRITICAL: uses GetElementOverrides to preserve existing overrides
        (e.g. transparency set by other Add-ins).
        """
        solid_id = get_solid_fill_pattern_id()
        if not solid_id:
            forms.alert("Cannot find 'Solid fill' pattern in this project.",
                        title="Generate Color", warn_icon=True)
            return False

        color = hex_to_db_color(hex_color)
        view  = doc.ActiveView

        t = DB.Transaction(doc, "NOVA Model Color - Apply")
        t.Start()
        try:
            for eid in element_ids:
                # ── Get EXISTING overrides — never create blank ──
                override = view.GetElementOverrides(eid)
                override.SetSurfaceForegroundPatternId(solid_id)
                override.SetSurfaceForegroundPatternColor(color)
                override.SetCutForegroundPatternId(solid_id)
                override.SetCutForegroundPatternColor(color)
                view.SetElementOverrides(eid, override)
            t.Commit()
        except Exception:
            t.RollBack()
            return False
        return True

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------
    def cat_changed(self, sender, e):
        if self._loading:
            return
        self.chk_select_all.IsChecked = False

        # ── Clear palette & selection when switching category ──
        self._used_colors.clear()
        self._selected_hex = None
        self.current_selected_color = None
        self.txt_selected_color.Text = ""
        self._refresh_palette_used()

        self._rebuild_type_list()

    def select_all_changed(self, sender, e):
        """Toggle all type checkboxes."""
        if self._loading:
            return
        checked = (self.chk_select_all.IsChecked == True)
        for cb, ti in self._type_checkboxes:
            cb.IsChecked = checked

    # ── Apply Color ──
    def btn_apply_click(self, sender, e):
        """Apply color overrides to the Revit model.
        1. If a manual swatch color is active, apply it to ALL checked types.
        2. Otherwise, apply each type's AssignedHex (set by Random or prior click).
        """
        solid_id = get_solid_fill_pattern_id()
        if not solid_id:
            return

        view = doc.ActiveView

        # ── Build list: (element_ids, DB.Color) ──
        apply_pairs = []  # [(list_of_ids, DB.Color), ...]

        if self.current_selected_color is not None:
            # Manual swatch selection → apply to all checked types
            for cb, ti in self._type_checkboxes:
                if cb.IsChecked and ti.ElementIds:
                    apply_pairs.append((ti.ElementIds,
                                        self.current_selected_color))
        else:
            # Fallback: apply each type's individually assigned color
            for cb, ti in self._type_checkboxes:
                if ti.AssignedHex and ti.ElementIds:
                    apply_pairs.append((ti.ElementIds,
                                        hex_to_db_color(ti.AssignedHex)))

        if not apply_pairs:
            return  # nothing to apply

        t = DB.Transaction(doc, "NOVA Model Color - Apply")
        t.Start()
        try:
            for elem_ids, color in apply_pairs:
                for eid in elem_ids:
                    override = view.GetElementOverrides(eid)
                    override.SetSurfaceForegroundPatternId(solid_id)
                    override.SetSurfaceForegroundPatternColor(color)
                    view.SetElementOverrides(eid, override)
            t.Commit()
        except Exception:
            t.RollBack()

        self._save_settings()

    # ── Random Colors (UI-only — no Transaction) ──
    def btn_random_click(self, sender, e):
        """Assign distinct random colors to checked types on UI only."""
        checked_items = self._get_checked_items()
        if not checked_items:
            return  # pass silently

        n = len(checked_items)
        if n > len(PANTONE_COLORS):
            return  # pass silently

        # Clear old used-colors before re-randomizing
        self._used_colors.clear()
        self._selected_hex = None
        self.current_selected_color = None
        self.txt_selected_color.Text = ""

        # Pick N distinct random colors
        shuffled = list(PANTONE_COLORS)
        random.shuffle(shuffled)
        picked_colors = shuffled[:n]

        for idx, (cb, ti) in enumerate(checked_items):
            hex_color = picked_colors[idx]

            # Update UI model only
            ti.AssignedHex = hex_color
            brush = hex_to_wpf_brush(hex_color)
            ti.AssignedColorBrush = brush
            if ti.Ellipse:
                ti.Ellipse.Fill = brush

            # Mark used in palette
            self._used_colors.add(hex_color)

        # Refresh palette highlight & enable Apply
        self._refresh_palette_used()
        self._update_apply_state()

    # ── Reset View ──
    def btn_reset_click(self, sender, e):
        """Reset overrides for all types in the current category."""
        ids = self._get_all_ids()
        if not ids:
            return

        ogs = DB.OverrideGraphicSettings()
        t = DB.Transaction(doc, "NOVA Model Color - Reset")
        t.Start()
        try:
            view = doc.ActiveView
            for eid in ids:
                view.SetElementOverrides(eid, ogs)
            t.Commit()
        except Exception:
            t.RollBack()

        # Clear assigned colors on all type items
        cat_key = self._active_cat()
        for ti in all_types.get(cat_key, []):
            ti.AssignedHex = None
            ti.AssignedColorBrush = SolidColorBrush(
                WpfColor.FromRgb(210, 215, 220)
            )
            if ti.Ellipse:
                ti.Ellipse.Fill = ti.AssignedColorBrush

        # Clear used colors tracking & refresh palette
        self._used_colors.clear()
        self._refresh_palette_used()
        self._update_apply_state()

    # ── FIX #3: Clear color selection on click empty area ──
    def _clear_selection(self):
        """Clear selected color & refresh palette borders."""
        self._selected_hex = None
        self.current_selected_color = None
        self.txt_selected_color.Text = ""
        self._refresh_palette_used()

    def clear_color_selection(self, sender, e):
        """Called when user clicks empty area of the main panel."""
        self._clear_selection()

    def btn_close_click(self, sender, e):
        self.Close()


# ==============================================================================
# Main
# ==============================================================================
if __name__ == "__main__":
    window = ModelColorWindow()
    window.ShowDialog()