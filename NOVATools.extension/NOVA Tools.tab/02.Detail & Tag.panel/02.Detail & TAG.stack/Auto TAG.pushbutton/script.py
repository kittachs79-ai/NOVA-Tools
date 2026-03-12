# -*- coding: utf-8 -*-
__title__ = "Auto TAG"
__author__ = "NOVA Tools"
"""Auto TAG v6 — Simplified (no preview).
Beam geometry: direction-standardized normals + edge offset (DO NOT MODIFY).
Column/Foundation/Floor: Top-Right with 1.5ft text buffer.
"""

import os, math, clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script
from Autodesk.Revit.DB import (
    Transaction, FilteredElementCollector, BuiltInCategory,
    IndependentTag, TagMode, TagOrientation, XYZ, ElementId, Reference,
    ViewPlan, FamilySymbol, LocationCurve,
)
import System
from System.Windows import Thickness
from System.Windows.Controls import CheckBox, TextBlock
from System.Windows.Media import SolidColorBrush, Color as WpfColor

doc   = revit.doc
uidoc = revit.uidoc
NONE_OPTION = u"(None)"
TAG_TEXT_BUFFER_FT = 1.5

TARGET_ELEM_CATS = [
    BuiltInCategory.OST_StructuralFraming,
    BuiltInCategory.OST_StructuralColumns,
    BuiltInCategory.OST_StructuralFoundation,
    BuiltInCategory.OST_Floors,
]

TAG_CONFIG = [
    {"tag_cat": BuiltInCategory.OST_StructuralFramingTags,
     "elem_cat": BuiltInCategory.OST_StructuralFraming,
     "combo": "cmb_beam_tag", "offset": "txt_beam_offset",
     "geo_mode": "BEAM"},
    {"tag_cat": BuiltInCategory.OST_StructuralColumnTags,
     "elem_cat": BuiltInCategory.OST_StructuralColumns,
     "combo": "cmb_col_tag", "offset": "txt_col_offset",
     "geo_mode": "TOPRIGHT"},
    {"tag_cat": BuiltInCategory.OST_StructuralFoundationTags,
     "elem_cat": BuiltInCategory.OST_StructuralFoundation,
     "combo": "cmb_fnd_tag", "offset": "txt_fnd_offset",
     "geo_mode": "TOPRIGHT"},
    {"tag_cat": BuiltInCategory.OST_FloorTags,
     "elem_cat": BuiltInCategory.OST_Floors,
     "combo": "cmb_floor_tag", "offset": "txt_floor_offset",
     "geo_mode": "TOPRIGHT"},
]

CFG_COMBO_KEYS  = ["cfg_beam_tag", "cfg_col_tag", "cfg_fnd_tag", "cfg_floor_tag"]
CFG_OFFSET_KEYS = ["cfg_beam_off", "cfg_col_off", "cfg_fnd_off", "cfg_floor_off"]


# ── Beam Width (DO NOT MODIFY) ──
def _get_beam_width_ft(elem, direction_vec):
    for pname in ["b", "Width", "w", "B", "bf"]:
        try:
            p = elem.LookupParameter(pname)
            if p and p.HasValue: return p.AsDouble()
        except: pass
    try:
        et = doc.GetElement(elem.GetTypeId())
        if et:
            for pname in ["b", "Width", "w", "B", "bf"]:
                try:
                    p = et.LookupParameter(pname)
                    if p and p.HasValue: return p.AsDouble()
                except: pass
    except: pass
    try:
        bb = elem.get_BoundingBox(None)
        if bb:
            dx = bb.Max.X - bb.Min.X; dy = bb.Max.Y - bb.Min.Y
            return dy if abs(direction_vec.X) > abs(direction_vec.Y) else dx
    except: pass
    return 0.0


class AutoTagWindow(forms.WPFWindow):
    def __init__(self):
        forms.WPFWindow.__init__(self, os.path.join(os.path.dirname(__file__), "ui.xaml"))
        try:
            ip = os.path.join(__commandpath__, "nova_icon.png")
            if not os.path.exists(ip): ip = os.path.join(__commandpath__, "nova_icon.png.png")
            if os.path.exists(ip):
                from System import Uri, UriKind
                from System.Windows.Media.Imaging import BitmapImage
                self.Icon = BitmapImage(Uri(ip, UriKind.Absolute))
        except: pass
        self._session_tag_ids = set()
        self._tag_symbols = {}
        self._view_checkboxes = []
        self._cfg = script.get_config()
        self.Loaded += self.window_loaded

    # ── Init ──
    def window_loaded(self, s, e):
        self._populate_tag_combos()
        self._populate_view_list()
        self._restore_config()

    def _populate_tag_combos(self):
        for cfg in TAG_CONFIG:
            combo = getattr(self, cfg["combo"], None)
            if not combo: continue
            try:
                tags = list(FilteredElementCollector(doc)
                    .OfCategory(cfg["tag_cat"])
                    .WhereElementIsElementType().ToElements())
            except: tags = []
            sym_dict = {}; names = []
            for tag in tags:
                try:
                    fn = ""; sn = ""
                    try: fn = str(tag.FamilyName)
                    except: pass
                    try: sn = str(tag.Name)
                    except:
                        try: sn = str(tag.get_Name())
                        except: pass
                    if not fn and not sn: continue
                    d = u"{} - {}".format(fn, sn)
                    sym_dict[d] = tag; names.append(d)
                except: continue
            names.sort()
            self._tag_symbols[cfg["combo"]] = sym_dict
            combo.Items.Clear()
            combo.Items.Add(NONE_OPTION)
            for n in names: combo.Items.Add(n)
            combo.SelectedIndex = 0

    def _populate_view_list(self):
        self.pnl_views.Children.Clear()
        self._view_checkboxes = []
        try:
            views = list(FilteredElementCollector(doc).OfClass(ViewPlan)
                .WhereElementIsNotElementType().ToElements())
        except: views = []
        valid = [v for v in views if not v.IsTemplate]
        valid.sort(key=lambda v: v.Name or "")
        if not valid:
            t = TextBlock(); t.Text = u"(No valid ViewPlans found)"
            t.FontSize = 11; t.Foreground = SolidColorBrush(WpfColor.FromRgb(137,153,171))
            t.Margin = Thickness(4,4,4,4); self.pnl_views.Children.Add(t); return
        for v in valid:
            c = CheckBox(); c.Content = v.Name; c.Tag = v.Id
            c.FontSize = 10.5; c.Foreground = SolidColorBrush(WpfColor.FromRgb(61,79,99))
            c.Margin = Thickness(2,1,2,1)
            self.pnl_views.Children.Add(c); self._view_checkboxes.append(c)

    # ── Config ──
    def _save_config(self):
        try:
            for i, cfg in enumerate(TAG_CONFIG):
                cb = getattr(self, cfg["combo"], None)
                tb = getattr(self, cfg["offset"], None)
                if cb and cb.SelectedItem is not None:
                    setattr(self._cfg, CFG_COMBO_KEYS[i], str(cb.SelectedItem))
                if tb: setattr(self._cfg, CFG_OFFSET_KEYS[i], tb.Text.strip())
            script.save_config()
        except: pass

    def _restore_config(self):
        for i, cfg in enumerate(TAG_CONFIG):
            cb = getattr(self, cfg["combo"], None)
            tb = getattr(self, cfg["offset"], None)
            if cb:
                try:
                    sv = self._cfg.get_option(CFG_COMBO_KEYS[i], "")
                    if sv:
                        for idx in range(cb.Items.Count):
                            if str(cb.Items[idx]) == sv: cb.SelectedIndex = idx; break
                except: pass
            if tb:
                try:
                    sv = self._cfg.get_option(CFG_OFFSET_KEYS[i], "")
                    if sv: tb.Text = sv
                except: pass

    # ── Helpers ──
    def _get_selected_views(self):
        r = []
        for c in self._view_checkboxes:
            try:
                if c.IsChecked:
                    v = doc.GetElement(c.Tag)
                    if v: r.append(v)
            except: continue
        return r

    def _get_active_configs(self):
        configs = []
        for cfg in TAG_CONFIG:
            cb = getattr(self, cfg["combo"], None)
            tb = getattr(self, cfg["offset"], None)
            if not cb or cb.SelectedItem is None: continue
            st = str(cb.SelectedItem)
            if st == NONE_OPTION: continue
            sym = self._tag_symbols.get(cfg["combo"], {}).get(st)
            if not sym: continue
            omm = 0.0
            if tb:
                try: omm = float(tb.Text.strip())
                except: omm = 0.0
            configs.append({"elem_cat": cfg["elem_cat"], "tag_symbol": sym,
                            "offset_ft": omm / 304.8, "geo_mode": cfg["geo_mode"]})
        return configs

    # ── Tagging Engine (DO NOT MODIFY geometry) ──
    def _tag_category_in_view(self, view, config):
        ec = config["elem_cat"]; ts = config["tag_symbol"]
        oft = config["offset_ft"]; gm = config["geo_mode"]
        try:
            elems = list(FilteredElementCollector(doc, view.Id)
                .OfCategory(ec).WhereElementIsNotElementType().ToElements())
        except: return
        if not elems: return
        etm = {}
        try:
            at = list(FilteredElementCollector(doc, view.Id)
                .OfClass(IndependentTag).ToElements())
            for tg in at:
                try:
                    for tid in tg.GetTaggedLocalElementIds():
                        iv = tid.Value
                        if iv not in etm: etm[iv] = []
                        etm[iv].append(tg)
                except: continue
        except: pass
        for elem in elems:
            try:
                eiv = elem.Id.Value
                if eiv in etm:
                    for ot in etm[eiv]:
                        try: doc.Delete(ot.Id); self._session_tag_ids.discard(ot.Id.Value)
                        except: pass
                th = None
                if gm == "BEAM":
                    loc = elem.Location
                    if not isinstance(loc, LocationCurve): continue
                    crv = loc.Curve; mid = crv.Evaluate(0.5, True)
                    d = (crv.GetEndPoint(1) - crv.GetEndPoint(0)).Normalize()
                    if abs(d.X) > abs(d.Y): n = XYZ(0, 1, 0)
                    else: n = XYZ(-1, 0, 0)
                    bw = _get_beam_width_ft(elem, d)
                    to = (bw / 2.0) + oft
                    th = XYZ(mid.X + n.X * to, mid.Y + n.Y * to, mid.Z)
                elif gm == "TOPRIGHT":
                    bb = elem.get_BoundingBox(view)
                    if not bb: bb = elem.get_BoundingBox(None)
                    if not bb: continue
                    th = XYZ(bb.Max.X + TAG_TEXT_BUFFER_FT + oft, bb.Max.Y, 0)
                if th is None: continue
                ref = Reference(elem)
                nt = IndependentTag.Create(doc, view.Id, ref, False,
                    TagMode.TM_ADDBY_CATEGORY, TagOrientation.Horizontal, th)
                if nt:
                    nt.ChangeTypeId(ts.Id); nt.TagHeadPosition = th
                    self._session_tag_ids.add(nt.Id.Value)
            except: continue

    # ── Events ──
    def chk_select_all_click(self, s, e):
        ic = self.chk_select_all.IsChecked
        if ic is None: ic = False
        for c in self._view_checkboxes: c.IsChecked = ic

    def btn_delete_click(self, s, e):
        sv = self._get_selected_views()
        if not sv:
            forms.alert("Please select at least one view.", title="Auto TAG"); return
        cat_ids = set()
        for ce in TARGET_ELEM_CATS:
            try:
                c = doc.Settings.Categories.get_Item(ce)
                if c: cat_ids.add(c.Id.Value)
            except: pass
        t = Transaction(doc, "NOVA Auto TAG Delete"); t.Start()
        try:
            dids = set()
            for v in sv:
                try:
                    for tg in FilteredElementCollector(doc, v.Id).OfClass(IndependentTag).ToElements():
                        try:
                            for tid in tg.GetTaggedLocalElementIds():
                                te = doc.GetElement(tid)
                                if te and te.Category and te.Category.Id.Value in cat_ids:
                                    dids.add(tg.Id.Value); break
                        except: continue
                except: continue
            for iv in dids:
                try: doc.Delete(ElementId(iv)); self._session_tag_ids.discard(iv)
                except: pass
            t.Commit()
        except:
            if t.HasStarted(): t.RollBack()

    def btn_reset_click(self, s, e):
        if self._session_tag_ids:
            t = Transaction(doc, "NOVA Auto TAG Reset"); t.Start()
            try:
                for iv in set(self._session_tag_ids):
                    try: doc.Delete(ElementId(iv))
                    except: pass
                t.Commit()
            except:
                if t.HasStarted(): t.RollBack()
            self._session_tag_ids.clear()
        for cfg in TAG_CONFIG:
            cb = getattr(self, cfg["combo"], None)
            tb = getattr(self, cfg["offset"], None)
            if cb and cb.Items.Count > 0: cb.SelectedIndex = 0
            if tb: tb.Text = "0"
        for c in self._view_checkboxes: c.IsChecked = False
        if self.chk_select_all: self.chk_select_all.IsChecked = False

    def btn_apply_click(self, s, e):
        sv = self._get_selected_views()
        if not sv:
            forms.alert("Please select at least one view.", title="Auto TAG"); return
        ac = self._get_active_configs()
        if not ac:
            forms.alert("All categories set to (None).", title="Auto TAG"); return
        t = Transaction(doc, "NOVA Auto TAG Apply"); t.Start()
        try:
            for v in sv:
                for c in ac: self._tag_category_in_view(v, c)
            t.Commit()
        except Exception as ex:
            if t.HasStarted(): t.RollBack()
            forms.alert("Error:\n{}".format(str(ex)), title="Auto TAG")
        self._save_config()

    def btn_close_click(self, s, e):
        self._save_config(); self.Close()

AutoTagWindow().ShowDialog()
