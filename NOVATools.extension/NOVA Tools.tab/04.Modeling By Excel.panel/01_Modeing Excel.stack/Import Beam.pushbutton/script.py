# -*- coding: utf-8 -*-
__title__ = "Import Beam"
__author__ = "NOVA Tools"
"""Import Beam v1 — CSV-based Structural Framing Workflow.
NOVA Design | Revit 2026 | IronPython 2.7

Two-step: [Run] parses CSV → populates interactive grid.
          [Apply] duplicates types & places beams.
"""

import os
import csv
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

# --- Colors ---
CLR_TEXT = WpfColor.FromRgb(61, 79, 99)
CLR_SOFT = WpfColor.FromRgb(137, 153, 171)
CLR_GREEN = WpfColor.FromRgb(39, 174, 96)
CLR_BLUE = WpfColor.FromRgb(44, 111, 172)
CLR_SEP = WpfColor.FromRgb(228, 233, 238)

# Dimension parameter candidates
WIDTH_NAMES = [
    "b", "Width",
    u"\u0e04\u0e27\u0e32\u0e21\u0e01\u0e27\u0e49\u0e32\u0e07",
]
DEPTH_NAMES = [
    "h", "Depth",
    u"\u0e04\u0e27\u0e32\u0e21\u0e25\u0e36\u0e01",
]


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
# Levels
# ======================================================================
def collect_levels():
    lvs = DB.FilteredElementCollector(doc).OfClass(DB.Level).ToElements()
    out = [(lv, lv.Name) for lv in lvs]
    out.sort(key=lambda x: x[0].Elevation)
    return out


# ======================================================================
# Structural Framing Families (for base template ComboBox)
# ======================================================================
def collect_beam_families():
    """Returns [(FamilySymbol, display_name)] — one per family."""
    types = list(
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_StructuralFraming)
        .WhereElementIsElementType()
        .ToElements()
    )
    seen = {}
    for t in types:
        try:
            fn = t.Family.Name if t.Family else ""
        except Exception:
            fn = ""
        if fn and fn not in seen:
            seen[fn] = t
    out = []
    for fn in sorted(seen.keys()):
        out.append((seen[fn], fn))
    return out


# ======================================================================
# CSV Parsing & Grouping
# ======================================================================
def parse_csv(filepath):
    """Parse CSV file. Skip header.
    Read Col B(1)=StartX, C(2)=StartY, E(4)=EndX, F(5)=EndY, H(7)=TypeName.
    Ignore columns G(6), I(8), J(9).
    Returns dict: {type_name: [((sx,sy),(ex,ey)), ...]}
    """
    groups = {}
    with open(filepath, "r") as f:
        reader = csv.reader(f)
        header_skipped = False
        for row in reader:
            if not header_skipped:
                header_skipped = True
                continue
            # Skip empty or too-short rows
            if not row or len(row) < 8:
                continue
            try:
                sx_str = row[1].strip()
                sy_str = row[2].strip()
                ex_str = row[4].strip()
                ey_str = row[5].strip()
                type_name = row[7].strip()
            except (IndexError, AttributeError):
                continue
            if not sx_str or not sy_str or not ex_str or not ey_str or not type_name:
                continue
            try:
                sx = float(sx_str)
                sy = float(sy_str)
                ex = float(ex_str)
                ey = float(ey_str)
            except ValueError:
                continue
            if type_name not in groups:
                groups[type_name] = []
            groups[type_name].append(((sx, sy), (ex, ey)))
    return groups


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
    return "Beam"


def _find_type_by_name(name):
    types = list(
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_StructuralFraming)
        .WhereElementIsElementType()
        .ToElements()
    )
    for t in types:
        if _type_name(t) == name:
            return t
    return None


def _try_bip_set(el, bip, val):
    try:
        p = el.get_Parameter(bip)
        if p and not p.IsReadOnly and p.StorageType == DB.StorageType.Double:
            p.Set(val)
    except Exception:
        pass


# ======================================================================
# Duplicate & Set Dimensions
# ======================================================================
def get_or_create_beam_type(base_type, user_name, w_ft, d_ft):
    """Duplicate base_type with user_name, set W x D."""
    # Check if already exists
    existing = _find_type_by_name(user_name)
    if existing:
        _force_set_all(existing, WIDTH_NAMES, w_ft)
        _force_set_all(existing, DEPTH_NAMES, d_ft)
        _try_bip_set(existing, DB.BuiltInParameter.FAMILY_WIDTH_PARAM, w_ft)
        _try_bip_set(existing, DB.BuiltInParameter.FAMILY_HEIGHT_PARAM, d_ft)
        return existing

    try:
        nt = base_type.Duplicate(user_name)
        _force_set_all(nt, WIDTH_NAMES, w_ft)
        _force_set_all(nt, DEPTH_NAMES, d_ft)
        _try_bip_set(nt, DB.BuiltInParameter.FAMILY_WIDTH_PARAM, w_ft)
        _try_bip_set(nt, DB.BuiltInParameter.FAMILY_HEIGHT_PARAM, d_ft)
        return nt
    except Exception:
        return None


# ======================================================================
# Beam Placement
# ======================================================================
def place_beams(coord_pairs, beam_type, level, z_ft):
    """Place beams from coordinate pairs.
    Returns {"Created": n, "Updated": n, "TotalLength_m": float}.
    """
    summary = {"Created": 0, "Updated": 0, "TotalLength_m": 0.0}

    if not beam_type.IsActive:
        beam_type.Activate()
        doc.Regenerate()

    for ((sx, sy), (ex, ey)) in coord_pairs:
        sx_ft = sx * METER_TO_FEET
        sy_ft = sy * METER_TO_FEET
        ex_ft = ex * METER_TO_FEET
        ey_ft = ey * METER_TO_FEET

        start_pt = DB.XYZ(sx_ft, sy_ft, z_ft)
        end_pt = DB.XYZ(ex_ft, ey_ft, z_ft)

        # Skip zero-length lines
        dx = ex_ft - sx_ft
        dy = ey_ft - sy_ft
        if math.sqrt(dx * dx + dy * dy) < TOLERANCE_FT:
            continue

        try:
            curve = DB.Line.CreateBound(start_pt, end_pt)
            inst = doc.Create.NewFamilyInstance(
                curve, beam_type, level,
                DB.Structure.StructuralType.Beam)

            if inst is not None and inst.Id != DB.ElementId.InvalidElementId:
                summary["Created"] += 1
                # Accumulate length in meters
                summary["TotalLength_m"] += curve.Length * FEET_TO_METER
        except Exception:
            pass

    return summary


# ======================================================================
# Window
# ======================================================================
class ImportBeamWindow(forms.WPFWindow):

    def __init__(self):
        xaml_path = os.path.join(os.path.dirname(__file__), "ui.xaml")
        forms.WPFWindow.__init__(self, xaml_path)
        self._load_icon()
        self._csv_path = None
        self._csv_groups = {}    # {type_name: [((sx,sy),(ex,ey)), ...]}
        self._grid_data = []     # [{csv_type, tb_width, tb_depth, coord_pairs}]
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
        fams = collect_beam_families()
        self.cmb_base_family.Items.Clear()
        for fs, fn in fams:
            ci = ComboBoxItem()
            ci.Content = fn
            ci.Tag = fs
            self.cmb_base_family.Items.Add(ci)
        if self.cmb_base_family.Items.Count > 0:
            self.cmb_base_family.SelectedIndex = 0

    # ── Config ──
    def _save_config(self):
        try:
            _save_cfg(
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
    def _build_grid(self, csv_groups):
        self.pnl_grid.Children.Clear()
        self._grid_data = []
        for type_name in sorted(csv_groups.keys()):
            coord_pairs = csv_groups[type_name]
            row = self._make_grid_row(type_name, coord_pairs)
            self.pnl_grid.Children.Add(row["panel"])
            self._grid_data.append(row)
        self.GridArea.Visibility = Visibility.Visible

    def _make_grid_row(self, type_name, coord_pairs):
        from System.Windows.Controls import (
            Grid as G, ColumnDefinition as CD, Button as WpfButton,
            Canvas as WpfCanvas
        )
        from System.Windows import GridLength, GridUnitType as GU
        from System.Windows.Shapes import Ellipse, Line as WpfLine

        CLR_GREY = WpfColor.FromRgb(105, 105, 105)     # DimGray
        CLR_QTYG = WpfColor.FromRgb(46, 139, 87)       # SeaGreen for qty
        CLR_DEL = WpfColor.FromRgb(210, 77, 77)         # Delete red
        CLR_DEL_H = WpfColor.FromRgb(180, 55, 55)       # Delete hover

        g = G()
        g.Margin = Thickness(8, 2, 4, 2)
        # 5 cols: CSV Type(2*) | Width(1*) | Depth(1*) | Qty(0.8*) | Del(40px)
        for spec in [(2, True), (1, True), (1, True),
                     (0.8, True), (40, False)]:
            cd = CD()
            if spec[1]:
                cd.Width = GridLength(spec[0], GU.Star)
            else:
                cd.Width = GridLength(spec[0], GU.Pixel)
            g.ColumnDefinitions.Add(cd)

        # Col 0: CSV Type (read-only TextBlock)
        tb_type = TextBlock()
        tb_type.Text = type_name
        tb_type.FontSize = 10
        tb_type.Foreground = SolidColorBrush(CLR_TEXT)
        tb_type.VerticalAlignment = VerticalAlignment.Center
        tb_type.SetValue(G.ColumnProperty, 0)
        g.Children.Add(tb_type)

        # Col 1: Width (m) — editable
        tb_width = WpfTextBox()
        tb_width.FontSize = 10
        tb_width.Height = 20
        tb_width.Padding = Thickness(3, 1, 3, 1)
        tb_width.Margin = Thickness(2, 0, 2, 0)
        tb_width.Foreground = SolidColorBrush(CLR_GREY)
        tb_width.BorderBrush = SolidColorBrush(CLR_SEP)
        tb_width.BorderThickness = Thickness(1)
        tb_width.VerticalContentAlignment = VerticalAlignment.Center
        tb_width.HorizontalAlignment = HorizontalAlignment.Stretch
        tb_width.Text = "0.20"
        tb_width.SetValue(G.ColumnProperty, 1)
        g.Children.Add(tb_width)

        # Col 2: Depth (m) — editable
        tb_depth = WpfTextBox()
        tb_depth.FontSize = 10
        tb_depth.Height = 20
        tb_depth.Padding = Thickness(3, 1, 3, 1)
        tb_depth.Margin = Thickness(2, 0, 2, 0)
        tb_depth.Foreground = SolidColorBrush(CLR_GREY)
        tb_depth.BorderBrush = SolidColorBrush(CLR_SEP)
        tb_depth.BorderThickness = Thickness(1)
        tb_depth.VerticalContentAlignment = VerticalAlignment.Center
        tb_depth.HorizontalAlignment = HorizontalAlignment.Stretch
        tb_depth.Text = "0.40"
        tb_depth.SetValue(G.ColumnProperty, 2)
        g.Children.Add(tb_depth)

        # Col 3: Qty (SeaGreen, read-only)
        tb_cnt = TextBlock()
        tb_cnt.Text = str(len(coord_pairs))
        tb_cnt.FontSize = 10
        tb_cnt.FontWeight = FontWeights.SemiBold
        tb_cnt.Foreground = SolidColorBrush(CLR_QTYG)
        tb_cnt.HorizontalAlignment = HorizontalAlignment.Center
        tb_cnt.VerticalAlignment = VerticalAlignment.Center
        tb_cnt.SetValue(G.ColumnProperty, 3)
        g.Children.Add(tb_cnt)

        # Col 4: Delete button — compact red icon (NOVA style)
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

        tb_width.TextChanged += _on_edit
        tb_depth.TextChanged += _on_edit

        row_data = {
            "panel": wrapper,
            "csv_type": type_name,
            "coord_pairs": coord_pairs,    # [((sx,sy),(ex,ey)), ...]
            "tb_width": tb_width,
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
                self._rrow(u"No results", u"\u2014", u"\u2014",
                           u"\u2014", "0"))
        else:
            for e in data:
                scol = CLR_GREEN if e["status"] == "Created" else CLR_BLUE
                self.pnl_report.Children.Add(
                    self._rrow(e["name"], e["size"], e["total_len"],
                               e["status"], str(e["count"]), scol))
        self.ReportArea.Visibility = Visibility.Visible

    def _rrow(self, name, size_txt, total_len_txt, status, count, scol=None):
        from System.Windows.Controls import Grid as G, ColumnDefinition as CD
        from System.Windows import GridLength, GridUnitType as GU
        g = G()
        g.Margin = Thickness(10, 3, 10, 3)
        # 5 cols: BeamType(*) | Size(60) | TotalLength(80) | Status(60) | Qty(36)
        for spec in [(1, True), (60, False), (80, False),
                     (60, False), (38, False)]:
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
        g.Children.Add(_tb(total_len_txt, 2, CLR_BLUE, FontWeights.Medium))
        g.Children.Add(_tb(status, 3, scol or CLR_SOFT, FontWeights.Medium))
        g.Children.Add(_tb(count, 4, CLR_TEXT, FontWeights.SemiBold,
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
    def btn_browse_csv_click(self, sender, e):
        self._hide_warn()
        picked = forms.pick_file(file_ext="csv")
        if picked:
            self._csv_path = picked
            fname = os.path.basename(picked)
            self.lbl_csv_status.Text = fname
            self.lbl_csv_status.FontStyle = System.Windows.FontStyles.Normal

    def btn_run_click(self, sender, e):
        """Step 1 — Parse CSV, group by type, populate interactive grid."""
        self._hide_warn()
        if not self._csv_path:
            self._warn("Please browse and select a CSV file first.")
            return
        if not os.path.exists(self._csv_path):
            self._warn("CSV file not found: {}".format(self._csv_path))
            return

        try:
            csv_groups = parse_csv(self._csv_path)
        except Exception as ex:
            self._warn(u"Error reading CSV: {}".format(str(ex)))
            return

        if not csv_groups:
            self._warn("No valid beam data found in CSV.")
            return

        self._csv_groups = csv_groups
        self.ReportArea.Visibility = Visibility.Collapsed
        self._build_grid(csv_groups)

    def btn_reset_click(self, sender, e):
        self.pnl_grid.Children.Clear()
        self._grid_data = []
        self.GridArea.Visibility = Visibility.Collapsed
        self.ReportArea.Visibility = Visibility.Collapsed

    def btn_apply_click(self, sender, e):
        """Step 2 — Duplicate types, place beams from CSV coordinates."""
        self._hide_warn()
        base = self._sel_base()
        level = self._sel_level()

        if not base:
            self._warn("Please select a Base Beam Family.")
            return
        if not level:
            self._warn("Please select a Level.")
            return
        if not self._grid_data:
            self._warn("Please parse CSV first (click Run).")
            return

        z_m = self._fval(self.txt_z_offset, -0.10)
        z_offset_ft = z_m * METER_TO_FEET
        z_ft = level.Elevation + z_offset_ft

        self._save_config()

        all_report = []
        t = DB.Transaction(doc, "NOVA Import Beam")
        t.Start()
        try:
            for row in self._grid_data:
                csv_type = row["csv_type"]
                if not csv_type:
                    continue

                width_m = self._fval(row["tb_width"], 0.20)
                depth_m = self._fval(row["tb_depth"], 0.40)

                width_ft = width_m * METER_TO_FEET
                depth_ft = depth_m * METER_TO_FEET

                # Build display name: e.g. "B1 0.20x0.40"
                display = u"{} {:.2f}x{:.2f}".format(
                    csv_type, width_m, depth_m)

                beam_type = get_or_create_beam_type(
                    base, display,
                    width_ft, depth_ft)

                if not beam_type:
                    continue

                result = place_beams(
                    row["coord_pairs"], beam_type, level, z_ft)

                size_txt = u"{:.2f}x{:.2f}".format(width_m, depth_m)
                total_len_txt = u"{:.2f} m".format(result["TotalLength_m"])

                if result["Created"] > 0:
                    all_report.append({
                        "name": display, "size": size_txt,
                        "total_len": total_len_txt,
                        "status": "Created", "count": result["Created"]})
                if result["Updated"] > 0:
                    all_report.append({
                        "name": display, "size": size_txt,
                        "total_len": total_len_txt,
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
    ImportBeamWindow().ShowDialog()
