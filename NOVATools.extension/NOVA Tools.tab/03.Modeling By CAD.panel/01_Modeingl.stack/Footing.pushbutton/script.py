# -*- coding: utf-8 -*-
__title__ = "Auto Footing"
__author__ = "NOVA Tools"
"""Auto Footing v7 — Generative Workflow.
NOVA Design | Revit 2026 | IronPython 2.7

Two-step: [Run] scans CAD → populates interactive grid.
          [Apply] duplicates types & places footings.
"""

import os
import math
import clr

clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

from pyrevit import revit, DB, forms, script

import System
from System.Windows.Controls import (
    ComboBoxItem, TextBlock, TextBox as WpfTextBox,
    StackPanel as WpfStackPanel, Border as WpfBorder, Orientation
)
from System.Windows import (
    Thickness, HorizontalAlignment, VerticalAlignment,
    Visibility, FontWeights
)
from System.Windows.Media import SolidColorBrush, Color as WpfColor

doc = revit.doc
uidoc = revit.uidoc

# --- Constants ---
METER_TO_FEET = 1.0 / 0.3048
FEET_TO_METER = 0.3048
TOLERANCE_FT = 5.0 / 304.8
OVERLAP_TOL = 0.05
SEARCH_RADIUS_FT = 150.0 / 304.8

# --- Colors ---
CLR_TEXT = WpfColor.FromRgb(61, 79, 99)
CLR_SOFT = WpfColor.FromRgb(137, 153, 171)
CLR_GREEN = WpfColor.FromRgb(39, 174, 96)
CLR_BLUE = WpfColor.FromRgb(44, 111, 172)
CLR_SEP = WpfColor.FromRgb(228, 233, 238)

# Pile keywords — never grab piles when updating footings
PILE_KW = [
    "Pile", "pile", "PILE",
    u"\u0e40\u0e02\u0e47\u0e21",
    u"\u0e40\u0e2a\u0e32\u0e40\u0e02\u0e47\u0e21",
    u"\u0e40\u0e2a\u0e32\u0e44\u0e2d",
]

# Depth/Thickness parameter candidates
DEPTH_NAMES = [
    "Thickness", "Foundation Thickness", "Depth", "h",
    u"\u0e04\u0e27\u0e32\u0e21\u0e2b\u0e19\u0e32",
    u"\u0e04\u0e27\u0e32\u0e21\u0e25\u0e36\u0e01",
]
WIDTH_NAMES = ["Width", "b", u"\u0e04\u0e27\u0e32\u0e21\u0e01\u0e27\u0e49\u0e32\u0e07"]
LENGTH_NAMES = ["Length", "h_foot", "l",
                u"\u0e04\u0e27\u0e32\u0e21\u0e22\u0e32\u0e27"]


# ======================================================================
# Config
# ======================================================================
_cfg = script.get_config()


def _save_cfg(**kw):
    for k, v in kw.items():
        setattr(_cfg, k, v)
    script.save_config()


def _get_cfg(key, default=""):
    return getattr(_cfg, key, default)


# ======================================================================
# CAD Layers
# ======================================================================
def collect_cad_layers(cad_link):
    counts = {}
    geo = cad_link.get_Geometry(DB.Options())
    if not geo:
        return []
    for obj in geo:
        if not isinstance(obj, DB.GeometryInstance):
            continue
        ig = obj.GetInstanceGeometry()
        if not ig:
            continue
        for g in ig:
            sty = doc.GetElement(g.GraphicsStyleId)
            if not sty:
                continue
            cat = None
            try:
                cat = sty.GraphicsStyleCategory
            except Exception:
                continue
            if not cat:
                continue
            counts[cat.Name] = counts.get(cat.Name, 0) + 1
    out = [(n, c) for n, c in counts.items() if c > 0]
    out.sort(key=lambda x: -x[1])
    return out


# ======================================================================
# Levels
# ======================================================================
def collect_levels():
    lvs = DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements()
    out = [(lv, lv.Name) for lv in lvs]
    out.sort(key=lambda x: x[0].Elevation)
    return out


# ======================================================================
# Foundation Families (for base template ComboBox)
# ======================================================================
def collect_foundation_families():
    """Returns [(FamilySymbol, display_name)] — one per family."""
    types = list(
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_StructuralFoundation)
        .WhereElementIsElementType()
        .ToElements()
    )
    seen = {}
    for t in types:
        try:
            fn = t.Family.Name if t.Family else ""
        except Exception:
            fn = ""
        # Skip pile families
        skip = False
        for kw in PILE_KW:
            if kw in fn:
                skip = True
                break
        if skip:
            continue
        if fn and fn not in seen:
            seen[fn] = t
    out = []
    for fn in sorted(seen.keys()):
        out.append((seen[fn], fn))
    return out


# ======================================================================
# Rectangle Extraction from CAD
# ======================================================================
def _rect_from_pts(pts):
    """Try to form a rectangle from 4-5 coplanar points.
    Returns (cx, cy, w_ft, l_ft) or None.
    """
    if len(pts) < 4:
        return None
    upts = []
    for p in pts:
        dup = False
        for u in upts:
            if abs(p.X - u.X) < 0.001 and abs(p.Y - u.Y) < 0.001:
                dup = True
                break
        if not dup:
            upts.append(p)
    if len(upts) != 4:
        return None
    xs = [p.X for p in upts]
    ys = [p.Y for p in upts]
    cx = sum(xs) / 4.0
    cy = sum(ys) / 4.0
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    if w < 0.01 or h < 0.01:
        return None
    area = w * h
    # Check if it's actually a rectangle (shoelace vs bbox)
    coords = sorted(upts, key=lambda p: math.atan2(p.Y - cy, p.X - cx))
    shoelace = 0.0
    n = len(coords)
    for i in range(n):
        j = (i + 1) % n
        shoelace += coords[i].X * coords[j].Y
        shoelace -= coords[j].X * coords[i].Y
    shoelace = abs(shoelace) / 2.0
    if abs(shoelace - area) / max(area, 0.001) > 0.02:
        return None
    return (cx, cy, min(w, h), max(w, h))


def extract_rects(cad_link, layer_name):
    """Extract ALL closed rectangles from a CAD layer.
    Returns [{"cx", "cy", "w_ft", "l_ft", "w_m", "l_m"}].
    """
    rects = []
    geo = cad_link.get_Geometry(DB.Options())
    if not geo:
        return []
    for obj in geo:
        if not isinstance(obj, DB.GeometryInstance):
            continue
        ig = obj.GetInstanceGeometry()
        if not ig:
            continue
        for g in ig:
            sty = doc.GetElement(g.GraphicsStyleId)
            if not sty:
                continue
            cat = None
            try:
                cat = sty.GraphicsStyleCategory
            except Exception:
                continue
            if not cat or cat.Name != layer_name:
                continue
            pts = []
            if isinstance(g, DB.PolyLine):
                for i in range(g.NumberOfCoordinates):
                    pts.append(g.GetCoordinate(i))
            elif isinstance(g, DB.Line):
                pts.append(g.GetEndPoint(0))
                pts.append(g.GetEndPoint(1))
                continue  # Lines need grouping — skip for now
            if len(pts) >= 4:
                r = _rect_from_pts(pts)
                if r:
                    cx, cy, w, l = r
                    rects.append({
                        "cx": cx, "cy": cy,
                        "w_ft": w, "l_ft": l,
                        "w_m": round(w * FEET_TO_METER, 2),
                        "l_m": round(l * FEET_TO_METER, 2),
                    })
    # Also try building rects from grouped lines
    line_segs = _collect_lines(cad_link, layer_name)
    line_rects = _lines_to_rects(line_segs)
    rects.extend(line_rects)
    return rects


def _collect_lines(cad_link, layer_name):
    """Collect all line segments from a layer."""
    segs = []
    geo = cad_link.get_Geometry(DB.Options())
    if not geo:
        return []
    for obj in geo:
        if not isinstance(obj, DB.GeometryInstance):
            continue
        ig = obj.GetInstanceGeometry()
        if not ig:
            continue
        for g in ig:
            sty = doc.GetElement(g.GraphicsStyleId)
            if not sty:
                continue
            cat = None
            try:
                cat = sty.GraphicsStyleCategory
            except Exception:
                continue
            if not cat or cat.Name != layer_name:
                continue
            if isinstance(g, DB.Line):
                segs.append((g.GetEndPoint(0), g.GetEndPoint(1)))
    return segs


def _lines_to_rects(segs):
    """Group connected line segments into closed rectangles."""
    rects = []
    used = [False] * len(segs)
    CONN = 0.01  # connection tolerance in ft

    for i in range(len(segs)):
        if used[i]:
            continue
        chain = [segs[i][0], segs[i][1]]
        used[i] = True
        changed = True
        while changed:
            changed = False
            for j in range(len(segs)):
                if used[j]:
                    continue
                a, b = segs[j]
                tail = chain[-1]
                if abs(a.X - tail.X) < CONN and abs(a.Y - tail.Y) < CONN:
                    chain.append(b)
                    used[j] = True
                    changed = True
                elif abs(b.X - tail.X) < CONN and abs(b.Y - tail.Y) < CONN:
                    chain.append(a)
                    used[j] = True
                    changed = True
        if len(chain) >= 4:
            head = chain[0]
            tail = chain[-1]
            if abs(head.X - tail.X) < CONN and abs(head.Y - tail.Y) < CONN:
                r = _rect_from_pts(chain)
                if r:
                    cx, cy, w, l = r
                    rects.append({
                        "cx": cx, "cy": cy,
                        "w_ft": w, "l_ft": l,
                        "w_m": round(w * FEET_TO_METER, 2),
                        "l_m": round(l * FEET_TO_METER, 2),
                    })
    return rects


# ======================================================================
# Group by Size
# ======================================================================
def group_rects(rects):
    """Group rects by rounded (w_m, l_m).
    Returns [{key, w_m, l_m, w_ft, l_ft, count, centers:[XYZ]}].
    """
    groups = {}
    for r in rects:
        k = u"{:.2f}x{:.2f}".format(r["w_m"], r["l_m"])
        if k not in groups:
            groups[k] = {
                "key": k,
                "w_m": r["w_m"], "l_m": r["l_m"],
                "w_ft": r["w_ft"], "l_ft": r["l_ft"],
                "count": 0,
                "centers": [],
            }
        groups[k]["count"] += 1
        groups[k]["centers"].append(DB.XYZ(r["cx"], r["cy"], 0))
    out = sorted(groups.values(), key=lambda g: (-g["count"], g["key"]))
    return out


# ======================================================================
# Parametric Helpers
# ======================================================================
def _set_par(el, name, val):
    try:
        p = el.LookupParameter(name)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            p.Set(val)
            return True
    except Exception:
        pass
    return False


def _force_set_all(el, names, val):
    ok = False
    for n in names:
        if _set_par(el, n, val):
            ok = True
    return ok


def _type_name(ft):
    try:
        p = ft.get_Parameter(DB.BuiltInParameter.ALL_MODEL_TYPE_NAME)
        if p and p.AsString():
            return p.AsString()
    except Exception:
        pass
    return "Footing"


def _find_type_by_name(name):
    types = list(
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_StructuralFoundation)
        .WhereElementIsElementType()
        .ToElements()
    )
    for t in types:
        if _type_name(t) == name:
            return t
    return None


# ======================================================================
# Duplicate & Set Dimensions
# ======================================================================
def get_or_create_footing_type(base_type, user_name, w_ft, l_ft, d_ft):
    """Duplicate base_type with user_name, set W x L x D."""
    # Check if already exists
    existing = _find_type_by_name(user_name)
    if existing:
        _force_set_all(existing, WIDTH_NAMES, min(w_ft, l_ft))
        _force_set_all(existing, LENGTH_NAMES, max(w_ft, l_ft))
        _force_set_all(existing, DEPTH_NAMES, d_ft)
        # Also try BuiltInParameter
        _try_bip_set(existing, DB.BuiltInParameter.FAMILY_WIDTH_PARAM, min(w_ft, l_ft))
        _try_bip_set(existing, DB.BuiltInParameter.FAMILY_HEIGHT_PARAM, max(w_ft, l_ft))
        return existing

    try:
        nt = base_type.Duplicate(user_name)
        _force_set_all(nt, WIDTH_NAMES, min(w_ft, l_ft))
        _force_set_all(nt, LENGTH_NAMES, max(w_ft, l_ft))
        _force_set_all(nt, DEPTH_NAMES, d_ft)
        _try_bip_set(nt, DB.BuiltInParameter.FAMILY_WIDTH_PARAM, min(w_ft, l_ft))
        _try_bip_set(nt, DB.BuiltInParameter.FAMILY_HEIGHT_PARAM, max(w_ft, l_ft))
        return nt
    except Exception:
        return None


def _try_bip_set(el, bip, val):
    try:
        p = el.get_Parameter(bip)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            p.Set(val)
    except Exception:
        pass


# ======================================================================
# Pile Check & Overlap Detection
# ======================================================================
def _is_pile(el):
    try:
        fam = el.Symbol.Family.Name if el.Symbol else ""
        tname = el.Name or ""
        combined = fam + " " + tname
        for kw in PILE_KW:
            if kw in combined:
                return True
    except Exception:
        pass
    return False


def find_existing_footing(pt):
    """Find footing at XY, ignoring piles."""
    mn = DB.XYZ(pt.X - OVERLAP_TOL, pt.Y - OVERLAP_TOL, pt.Z - 50)
    mx = DB.XYZ(pt.X + OVERLAP_TOL, pt.Y + OVERLAP_TOL, pt.Z + 50)
    try:
        bb = DB.BoundingBoxIntersectsFilter(DB.Outline(mn, mx))
        elems = (
            DB.FilteredElementCollector(doc)
            .OfCategory(DB.BuiltInCategory.OST_StructuralFoundation)
            .WhereElementIsNotElementType()
            .WherePasses(bb).ToElements()
        )
    except Exception:
        return None
    best, bd = None, float("inf")
    for e in elems:
        try:
            if _is_pile(e):
                continue
            loc = e.Location
            if isinstance(loc, DB.LocationPoint):
                d = math.sqrt((loc.Point.X - pt.X) ** 2 +
                              (loc.Point.Y - pt.Y) ** 2)
                if d < OVERLAP_TOL and d < bd:
                    best, bd = e, d
        except Exception:
            continue
    return best


# ======================================================================
# Set Z-Offset
# ======================================================================
def set_z_offset(inst, z_ft):
    bips = [
        DB.BuiltInParameter.FAMILY_BASE_LEVEL_OFFSET_PARAM,
        DB.BuiltInParameter.INSTANCE_FREE_HOST_OFFSET_PARAM,
        DB.BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM,
    ]
    for bip in bips:
        try:
            p = inst.get_Parameter(bip)
            if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
                p.Set(z_ft)
                return
        except Exception:
            continue


# ======================================================================
# Placement with Coordinate Tracking
# ======================================================================
def place_footings(centers, footing_type, level, z_ft, type_name):
    """Place/update footings with dedup + pile exclusion.
    Returns {"Created": n, "Updated": n}.
    """
    summary = {"Created": 0, "Updated": 0}

    if not footing_type.IsActive:
        footing_type.Activate()
        doc.Regenerate()

    processed = []

    for pt in centers:
        # Dedup check
        is_dup = False
        for pp in processed:
            dx = pt.X - pp.X
            dy = pt.Y - pp.Y
            if math.sqrt(dx * dx + dy * dy) < OVERLAP_TOL:
                is_dup = True
                break
        if is_dup:
            continue
        processed.append(pt)

        existing = find_existing_footing(pt)
        if existing:
            did = False
            try:
                if existing.GetTypeId() != footing_type.Id:
                    existing.ChangeTypeId(footing_type.Id)
                if existing.GetTypeId() == footing_type.Id:
                    did = True
            except Exception:
                did = False
            if did:
                set_z_offset(existing, z_ft)
                summary["Updated"] += 1
        else:
            try:
                inst = doc.Create.NewFamilyInstance(
                    pt, footing_type, level,
                    DB.Structure.StructuralType.Footing)
                if inst is not None and inst.Id != DB.ElementId.InvalidElementId:
                    set_z_offset(inst, z_ft)
                    summary["Created"] += 1
            except Exception:
                pass

    return summary


# ======================================================================
# Window
# ======================================================================
class AutoFootingWindow(forms.WPFWindow):

    def __init__(self):
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)
        self._load_icon()
        self._cad = None
        self._grid_data = []   # [{group_info, tb_name, tb_depth}]
        self._fill_levels()
        self._fill_base_families()
        self._load_config()

    def _load_icon(self):
        try:
            for name in ["nova_icon.png.png", "nova_icon.png",
                          "icon.png.png", "icon.png"]:
                ip = os.path.join(os.path.dirname(__file__), name)
                if os.path.exists(ip):
                    from System import Uri, UriKind
                    from System.Windows.Media.Imaging import BitmapImage
                    bmp = BitmapImage(Uri(ip, UriKind.Absolute))
                    self.Icon = bmp
                    break
        except Exception:
            pass

    # ── Populate ──
    def _fill_levels(self):
        lvs = collect_levels()
        self.cmb_level.Items.Clear()
        active_id = None
        try:
            lp = doc.ActiveView.get_Parameter(
                DB.BuiltInParameter.PLAN_VIEW_LEVEL)
            if lp and lp.HasValue:
                active_id = lp.AsElementId()
        except Exception:
            pass
        si = 0
        for i, (lv, nm) in enumerate(lvs):
            ci = ComboBoxItem()
            ci.Content = nm
            ci.Tag = lv
            self.cmb_level.Items.Add(ci)
            if active_id and lv.Id == active_id:
                si = i
        if self.cmb_level.Items.Count > 0:
            self.cmb_level.SelectedIndex = si

    def _fill_base_families(self):
        fams = collect_foundation_families()
        self.cmb_base_family.Items.Clear()
        for fs, fn in fams:
            ci = ComboBoxItem()
            ci.Content = fn
            ci.Tag = fs
            self.cmb_base_family.Items.Add(ci)
        if self.cmb_base_family.Items.Count > 0:
            self.cmb_base_family.SelectedIndex = 0

    def _fill_cad_layers(self, restore_name=None):
        layers = collect_cad_layers(self._cad)
        self.cmb_cad_layer.Items.Clear()
        sel_idx = 0
        for i, (name, cnt) in enumerate(layers):
            ci = ComboBoxItem()
            ci.Content = u"{} ({})".format(name, cnt)
            ci.Tag = name
            self.cmb_cad_layer.Items.Add(ci)
            if restore_name and name == restore_name:
                sel_idx = i
        if self.cmb_cad_layer.Items.Count > 0:
            self.cmb_cad_layer.SelectedIndex = sel_idx

    # ── Config ──
    def _save_config(self):
        try:
            _save_cfg(
                layer_name=self._sel_layer() or "",
                level_name=(self.cmb_level.SelectedItem.Content
                            if self.cmb_level.SelectedItem else ""),
                z_offset=self.txt_z_offset.Text,
                base_fam=(self.cmb_base_family.SelectedItem.Content
                          if self.cmb_base_family.SelectedItem else ""),
            )
        except Exception:
            pass

    def _load_config(self):
        try:
            v = _get_cfg("z_offset", "")
            if v:
                self.txt_z_offset.Text = str(v)
            saved_lvl = _get_cfg("level_name", "")
            if saved_lvl:
                for i in range(self.cmb_level.Items.Count):
                    if self.cmb_level.Items[i].Content == saved_lvl:
                        self.cmb_level.SelectedIndex = i
                        break
            saved_fam = _get_cfg("base_fam", "")
            if saved_fam:
                for i in range(self.cmb_base_family.Items.Count):
                    if self.cmb_base_family.Items[i].Content == saved_fam:
                        self.cmb_base_family.SelectedIndex = i
                        break
        except Exception:
            pass

    # ── Helpers ──
    def _sel_layer(self):
        s = self.cmb_cad_layer.SelectedItem
        return s.Tag if s and hasattr(s, "Tag") else None

    def _sel_level(self):
        s = self.cmb_level.SelectedItem
        return s.Tag if s and hasattr(s, "Tag") else None

    def _sel_base(self):
        s = self.cmb_base_family.SelectedItem
        return s.Tag if s and hasattr(s, "Tag") else None

    def _fval(self, tb, default=0.0):
        try:
            return float(tb.Text.strip())
        except Exception:
            return default

    def _warn(self, msg):
        self.WarningText.Text = msg
        self.WarningBar.Visibility = Visibility.Visible

    def _hide_warn(self):
        self.WarningBar.Visibility = Visibility.Collapsed

    # ── Interactive Grid ──
    def _build_grid(self, groups):
        self.pnl_grid.Children.Clear()
        self._grid_data = []
        idx = 0
        for g in groups:
            idx += 1
            row = self._make_grid_row(g, idx)
            self.pnl_grid.Children.Add(row["panel"])
            self._grid_data.append(row)
        self.GridArea.Visibility = Visibility.Visible

    def _make_grid_row(self, grp, idx):
        from System.Windows.Controls import (
            Grid as G, ColumnDefinition as CD, Button as WpfButton,
            Canvas as WpfCanvas
        )
        from System.Windows import GridLength, GridUnitType as GU
        from System.Windows.Shapes import Ellipse, Line as WpfLine

        CLR_GREY = WpfColor.FromRgb(105, 105, 105)     # DimGray for type name
        CLR_QTYG = WpfColor.FromRgb(46, 139, 87)       # SeaGreen for qty
        CLR_DEL = WpfColor.FromRgb(210, 77, 77)         # Delete red
        CLR_DEL_H = WpfColor.FromRgb(180, 55, 55)       # Delete hover

        g = G()
        g.Margin = Thickness(8, 2, 4, 2)
        # 5 cols: CAD Size(90) | Type Name(*) | Depth(55) | Qty(32) | Del(28)
        for spec in [(90, False), (1, True), (55, False), (32, False), (28, False)]:
            cd = CD()
            if spec[1]:
                cd.Width = GridLength(spec[0], GU.Star)
            else:
                cd.Width = GridLength(spec[0], GU.Pixel)
            g.ColumnDefinitions.Add(cd)

        # Col 0: CAD Size
        size_lbl = u"{} x {}".format(grp["w_m"], grp["l_m"])
        tb_size = TextBlock()
        tb_size.Text = size_lbl
        tb_size.FontSize = 10
        tb_size.Foreground = SolidColorBrush(CLR_TEXT)
        tb_size.VerticalAlignment = VerticalAlignment.Center
        tb_size.SetValue(G.ColumnProperty, 0)
        g.Children.Add(tb_size)

        # Col 1: Type Name (DimGray text)
        tb_name = WpfTextBox()
        tb_name.FontSize = 10
        tb_name.Height = 20
        tb_name.Padding = Thickness(3, 1, 3, 1)
        tb_name.Margin = Thickness(4, 0, 4, 0)
        tb_name.Foreground = SolidColorBrush(CLR_GREY)
        tb_name.BorderBrush = SolidColorBrush(CLR_SEP)
        tb_name.BorderThickness = Thickness(1)
        tb_name.VerticalContentAlignment = VerticalAlignment.Center
        tb_name.Text = u"F{}".format(idx)
        tb_name.SetValue(G.ColumnProperty, 1)
        g.Children.Add(tb_name)

        # Col 2: Depth input
        tb_depth = WpfTextBox()
        tb_depth.FontSize = 10
        tb_depth.Height = 20
        tb_depth.Padding = Thickness(3, 1, 3, 1)
        tb_depth.Foreground = SolidColorBrush(CLR_GREY)
        tb_depth.BorderBrush = SolidColorBrush(CLR_SEP)
        tb_depth.BorderThickness = Thickness(1)
        tb_depth.VerticalContentAlignment = VerticalAlignment.Center
        tb_depth.HorizontalAlignment = HorizontalAlignment.Center
        tb_depth.Width = 42
        tb_depth.Text = "0.25"
        tb_depth.SetValue(G.ColumnProperty, 2)
        g.Children.Add(tb_depth)

        # Col 3: Qty (SeaGreen)
        tb_cnt = TextBlock()
        tb_cnt.Text = str(grp["count"])
        tb_cnt.FontSize = 10
        tb_cnt.FontWeight = FontWeights.SemiBold
        tb_cnt.Foreground = SolidColorBrush(CLR_QTYG)
        tb_cnt.HorizontalAlignment = HorizontalAlignment.Center
        tb_cnt.VerticalAlignment = VerticalAlignment.Center
        tb_cnt.SetValue(G.ColumnProperty, 3)
        g.Children.Add(tb_cnt)

        # Col 4: Delete button — compact red icon
        del_canvas = WpfCanvas()
        del_canvas.Width = 14
        del_canvas.Height = 14

        # White circle bg
        circle = Ellipse()
        circle.Width = 9
        circle.Height = 9
        circle.Fill = SolidColorBrush(WpfColor.FromRgb(255, 255, 255))
        WpfCanvas.SetLeft(circle, 2.5)
        WpfCanvas.SetTop(circle, 2.5)
        del_canvas.Children.Add(circle)

        # Minus line
        minus = WpfLine()
        minus.X1 = 4.5
        minus.Y1 = 7
        minus.X2 = 9.5
        minus.Y2 = 7
        minus.Stroke = SolidColorBrush(CLR_DEL)
        minus.StrokeThickness = 1.5
        del_canvas.Children.Add(minus)

        # Style: red rounded border
        del_border = WpfBorder()
        del_border.CornerRadius = System.Windows.CornerRadius(3)
        del_border.Background = SolidColorBrush(CLR_DEL)
        del_border.Padding = Thickness(0)
        del_border.Child = del_canvas

        del_btn = WpfButton()
        del_btn.Content = del_border
        del_btn.Width = 16
        del_btn.Height = 16
        del_btn.Cursor = System.Windows.Input.Cursors.Hand
        del_btn.HorizontalAlignment = HorizontalAlignment.Center
        del_btn.VerticalAlignment = VerticalAlignment.Center
        del_btn.SetValue(G.ColumnProperty, 4)

        # Flat — remove default chrome
        del_btn.BorderThickness = Thickness(0)
        del_btn.Background = SolidColorBrush(
            WpfColor.FromArgb(0, 0, 0, 0))
        del_btn.Padding = Thickness(0)

        # Hover effect via events
        def _del_enter(s, a, b=del_border):
            b.Background = SolidColorBrush(CLR_DEL_H)

        def _del_leave(s, a, b=del_border):
            b.Background = SolidColorBrush(CLR_DEL)

        del_btn.MouseEnter += _del_enter
        del_btn.MouseLeave += _del_leave
        g.Children.Add(del_btn)

        # Row wrapper with highlight border
        row_border = WpfBorder()
        row_border.Background = SolidColorBrush(WpfColor.FromRgb(255, 255, 255))
        row_border.Child = g

        wrapper = WpfStackPanel()
        wrapper.Children.Add(row_border)
        sep = WpfBorder()
        sep.Height = 1
        sep.Background = SolidColorBrush(CLR_SEP)
        sep.Margin = Thickness(6, 0, 6, 0)
        wrapper.Children.Add(sep)

        # TextChanged → highlight row pale blue
        CLR_EDIT = SolidColorBrush(WpfColor.FromRgb(230, 242, 255))

        def _on_edit(sender, args, border=row_border, brush=CLR_EDIT):
            border.Background = brush

        tb_name.TextChanged += _on_edit
        tb_depth.TextChanged += _on_edit

        row_data = {
            "panel": wrapper,
            "group": grp,
            "tb_name": tb_name,
            "tb_depth": tb_depth,
            "row_border": row_border,
        }

        # Delete click → remove row from grid and data
        def _on_delete(sender, args, w=wrapper, rd=row_data, win=self):
            try:
                win.pnl_grid.Children.Remove(w)
                if rd in win._grid_data:
                    win._grid_data.remove(rd)
            except Exception:
                pass

        del_btn.Click += _on_delete

        return row_data

    # ── Report ──
    def _show_report(self, data):
        self.pnl_report.Children.Clear()
        if not data:
            self.pnl_report.Children.Add(
                self._rrow(u"No results", u"\u2014", u"\u2014", "0"))
        else:
            for e in data:
                scol = CLR_GREEN if e["status"] == "Created" else CLR_BLUE
                self.pnl_report.Children.Add(
                    self._rrow(e["name"], e["size"], e["status"],
                               str(e["count"]), scol))
        self.ReportArea.Visibility = Visibility.Visible

    def _rrow(self, name, size_txt, status, count, scol=None):
        from System.Windows.Controls import Grid as G, ColumnDefinition as CD
        from System.Windows import GridLength, GridUnitType as GU
        g = G()
        g.Margin = Thickness(10, 3, 10, 3)
        for spec in [(1, True), (60, False), (60, False), (38, False)]:
            cd = CD()
            if spec[1]:
                cd.Width = GridLength(spec[0], GU.Star)
            else:
                cd.Width = GridLength(spec[0], GU.Pixel)
            g.ColumnDefinitions.Add(cd)

        def _tb(txt, col, fg, fw=FontWeights.Normal, ha=None):
            t = TextBlock()
            t.Text = txt
            t.FontSize = 10.5
            t.Foreground = SolidColorBrush(fg)
            t.FontWeight = fw
            t.VerticalAlignment = VerticalAlignment.Center
            if ha:
                t.HorizontalAlignment = ha
            t.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
            t.SetValue(G.ColumnProperty, col)
            return t

        g.Children.Add(_tb(name, 0, CLR_TEXT))
        g.Children.Add(_tb(size_txt, 1, CLR_BLUE, FontWeights.Medium))
        g.Children.Add(_tb(status, 2, scol or CLR_SOFT, FontWeights.Medium))
        g.Children.Add(_tb(count, 3, CLR_TEXT, FontWeights.SemiBold,
                           HorizontalAlignment.Center))
        wrapper = WpfStackPanel()
        wrapper.Children.Add(g)
        sep = WpfBorder()
        sep.Height = 1
        sep.Background = SolidColorBrush(CLR_SEP)
        sep.Margin = Thickness(8, 2, 8, 0)
        wrapper.Children.Add(sep)
        return wrapper

    # ── Events ──
    def btn_pick_cad_click(self, sender, e):
        self._hide_warn()
        self.Hide()
        try:
            from Autodesk.Revit.UI.Selection import ObjectType
            ref = uidoc.Selection.PickObject(
                ObjectType.Element,
                "Select a linked CAD file")
            el = doc.GetElement(ref.ElementId)
            if isinstance(el, DB.ImportInstance):
                self._cad = el
                try:
                    cad_name = el.Category.Name if el.Category else "CAD Link"
                except Exception:
                    cad_name = "CAD Link"
                self.lbl_cad_status.Text = cad_name
                self.lbl_cad_status.FontStyle = System.Windows.FontStyles.Normal
                self._fill_cad_layers(
                    restore_name=_get_cfg("layer_name", ""))
            else:
                self._warn("Selected element is not a CAD link.")
        except Exception:
            pass
        self.ShowDialog()

    def btn_run_click(self, sender, e):
        """Step 1 — Scan CAD, group, populate interactive grid."""
        self._hide_warn()
        if not self._cad:
            self._warn("Please select a CAD Link first.")
            return
        layer = self._sel_layer()
        if not layer:
            self._warn("Please select a CAD Layer.")
            return

        rects = extract_rects(self._cad, layer)
        if not rects:
            self._warn(u"No rectangles found on layer '{}'.".format(layer))
            return

        self.ReportArea.Visibility = Visibility.Collapsed
        groups = group_rects(rects)
        self._build_grid(groups)

    def btn_reset_click(self, sender, e):
        self.pnl_grid.Children.Clear()
        self._grid_data = []
        self.GridArea.Visibility = Visibility.Collapsed
        self.ReportArea.Visibility = Visibility.Collapsed

    def btn_apply_click(self, sender, e):
        """Step 2 — Duplicate types, place footings."""
        self._hide_warn()
        base = self._sel_base()
        level = self._sel_level()

        if not base:
            self._warn("Please select a Base Footing Family.")
            return
        if not level:
            self._warn("Please select a Level.")
            return
        if not self._grid_data:
            self._warn("Please run CAD scan first.")
            return

        z_m = self._fval(self.txt_z_offset, -0.10)
        z_ft = z_m * METER_TO_FEET

        self._save_config()

        all_report = []
        t = DB.Transaction(doc, "NOVA Auto Footing")
        t.Start()
        try:
            for row in self._grid_data:
                user_name = row["tb_name"].Text.strip()
                if not user_name:
                    continue

                grp = row["group"]
                depth_m = self._fval(row["tb_depth"], 0.25)
                depth_ft = depth_m * METER_TO_FEET

                # Build display name
                display = u"{} {:.2f}x{:.2f}x{:.2f}".format(
                    user_name, grp["w_m"], grp["l_m"], depth_m)

                footing_type = get_or_create_footing_type(
                    base, display,
                    grp["w_ft"], grp["l_ft"], depth_ft)

                if not footing_type:
                    continue

                result = place_footings(
                    grp["centers"], footing_type, level, z_ft, display)

                size_txt = u"{:.2f}x{:.2f}".format(grp["w_m"], grp["l_m"])
                if result["Created"] > 0:
                    all_report.append({
                        "name": display, "size": size_txt,
                        "status": "Created", "count": result["Created"]})
                if result["Updated"] > 0:
                    all_report.append({
                        "name": display, "size": size_txt,
                        "status": "Updated", "count": result["Updated"]})

            t.Commit()
        except Exception as ex:
            if t.HasStarted():
                t.RollBack()
            self._warn(u"Error: {}".format(str(ex)))
            return

        self._show_report(all_report)

    def btn_close_click(self, sender, e):
        self.Close()


# ======================================================================
# Main
# ======================================================================
if __name__ == "__main__":
    AutoFootingWindow().ShowDialog()
